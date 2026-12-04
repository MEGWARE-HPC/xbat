import threading
import datetime
import logging
import json
import re
from pathlib import Path
from xbatctld.pipe import execute_on_host
from shared import configuration as app_configuration, exc
from shared.helpers import keys_exist, Singleton, to_camel_case
from shared.files import read_file_to_str
from shared.date import get_current_timestamp, unix_ts_to_datetime_str, get_current_datetime
from xbatctld.job_states import normalize_job_states, is_terminal_state, parse_job_time

logger = logging.getLogger("xbatctld")

TESTDATA_PATH = Path(__file__).parent.resolve() / "testdata"

REFRESH_TIMER = 30

lock = threading.Lock()


def use_testdata():
    return app_configuration.get_build(
    ) == "dev" or app_configuration.get_demo()


class SlurmConnector(object, metaclass=Singleton):
    """SlurmConnector is a stateful interface to the Slurm commandline."""
    last_update = None

    jobs = {}

    # Most recent successful squeue snapshot.
    # None means that the queue could not be retrieved.
    queue_jobs = None

    nodes = {}
    partitions = {}

    _sinfo = {}
    _squeue = {}
    version = {}

    def __init__(self):
        self.get_slurm_version()

    def _validate_data(func):
        """Decorator refreshing data if older than REFRESH_TIMER seconds"""

        def check(self, *args, **kwargs):
            with lock:
                if "force_refresh" in kwargs and kwargs["force_refresh"]:
                    self.last_update = None

                if self.last_update is None or (
                        get_current_timestamp() -
                        self.last_update) >= REFRESH_TIMER:
                    logger.debug("Refreshing data")
                    self._get_squeue()
                    self._get_sinfo()
                    self._set_last_update()

            return func(self, *args, **kwargs)

        return check

    def _replace_patterns(self, input, job):
        return input.replace("%j", str(job["jobId"])).replace(
            "%u", job["userName"]).replace("%x", job["name"])

    def _set_last_update(self):
        """Set last_update as current timestamp."""
        self.last_update = get_current_timestamp()

    def force_refresh(self):
        """Reset last_update to force refresh of data upon next request - usefull after job submission to not be stuck with old data."""
        with lock:
            self.last_update = None

    @_validate_data
    def get_jobs(self, force_refresh=False):
        """
        Return cached Slurm job information.

        Historical terminal records are retained for existing API consumers.
        """
        with lock:
            return {
                job_id: dict(job_info)
                for job_id, job_info in self.jobs.items()
            }

    @_validate_data
    def get_queue_jobs(self, force_refresh=False):
        """
        Return the most recent squeue snapshot.

        None indicates that the queue could not be retrieved.
        An empty dictionary represents a successful but empty queue.
        """
        with lock:
            if self.queue_jobs is None:
                return None

            return {
                job_id: dict(job_info)
                for job_id, job_info in self.queue_jobs.items()
            }

    @_validate_data
    def get_active_jobs(self, force_refresh=False):
        """
        Return non-terminal jobs from the current queue snapshot.

        Historical cached jobs must not be treated as active jobs.
        """
        with lock:
            return {
                job_id: dict(job_info)
                for job_id, job_info in (self.queue_jobs or {}).items()
                if not is_terminal_state(job_info.get("jobState"))
            }

    @_validate_data
    def get_nodes(self, force_refresh=False):
        """Returns all nodes.
        
        :param force_refresh: instruct validation decorator to force refresh of data
        """
        with lock:
            return self.nodes

    @_validate_data
    def get_partitions(self, force_refresh=False):
        """Returns parsed partitions.
        
        :param force_refresh: instruct validation decorator to force refresh of data
        """
        with lock:
            return self.partitions

    def get_slurm_version(self):
        """Detects slurm version."""
        if use_testdata():
            self.version = {"major": 22, "micro": 6, "minor": 5}
        else:
            [ret, output] = execute_on_host("sinfo --json")
            if ret != 0:
                logger.error("[%s] Error calling sinfo %s", ret, output)
                return

            output = json.loads(output)

            # TODO refactor
            if keys_exist(output, "meta", "slurm", "version"):
                self.version = output["meta"]["slurm"]["version"]
            elif keys_exist(output, "meta", "Slurm", "version"):
                self.version = output["meta"]["Slurm"]["version"]
            else:
                logger.error("Could not determine Slurm version")

    def get_job_scontrol(self, job_id):
        """
        Retrieve job information directly from the Slurm controller.

        Return values:
            dict: Successfully retrieved job information.
            {}: A record exists but cannot be safely interpreted.
            None: No usable record could be retrieved.
        """
        if use_testdata():
            return None

        job_id = int(job_id)

        ret, output = execute_on_host(f"scontrol show job {job_id} --json")

        if ret != 0:
            logger.debug("Could not retrieve job %d via scontrol: %s", job_id,
                         output)
            return None

        try:
            response = json.loads(output or "{}")

            records = response.get("jobs", [])

            if not isinstance(records, list):
                return {}

            if not records:
                return None

            matches = []

            for record in records:
                record_id = record.get("job_id")

                if isinstance(record_id, dict):
                    record_id = record_id.get("number")

                if record_id is None:
                    continue

                if int(record_id) == job_id:
                    matches.append(record)

            if len(matches) != 1:
                return {}

            return self._parse_job(matches[0])

        except (ValueError, TypeError, KeyError, AttributeError):
            logger.exception("Could not parse scontrol response for job %d",
                             job_id)
            return {}

    @staticmethod
    def _parse_sacct_jobs(output, job_ids):
        """
        Parse allocation-level sacct output.

        Multiple records may exist for the same job ID due to requeueing
        or job ID reuse.
        """

        result = {}
        requested_ids = set(job_ids)

        for line in output.splitlines():
            if not line.strip():
                continue

            fields = line.split("|")

            if len(fields) != 11:
                raise ValueError(
                    f"Unexpected sacct field count: {len(fields)}")

            (
                raw_job_id,
                raw_state,
                name,
                username,
                submit_time,
                start_time,
                end_time,
                partition,
                nodes,
                cluster,
                constraints,
            ) = [field.strip() for field in fields]

            # Ignore individual job steps and unsupported compound IDs.
            if not raw_job_id.isdecimal():
                continue

            job_id = int(raw_job_id)

            if job_id not in requested_ids:
                continue

            job_info = {
                "jobId": job_id,
                "jobState": normalize_job_states(raw_state),
                "name": name,
                "userName": username,
                "partition": partition,
                "nodes": nodes,
                "cluster": cluster,

                # Internal metadata; never included in the gRPC response.
                "_xbat": "xbat" in constraints,
            }

            for key, value in (
                ("submitTime", submit_time),
                ("startTime", start_time),
                ("endTime", end_time),
            ):
                timestamp = parse_job_time(value)

                if timestamp is not None:
                    job_info[key] = timestamp.isoformat()

            result.setdefault(job_id, []).append(job_info)

        return result

    def get_jobs_sacct(self, job_ids):
        """
        Retrieve historical Slurm allocation records in a single request.

        This method is intended as a fallback when a registered job
        can no longer be retrieved from the Slurm controller.
        """

        if use_testdata() or not job_ids:
            return {}

        job_ids = sorted({int(job_id) for job_id in job_ids})

        ids = ",".join(str(job_id) for job_id in job_ids)

        fields = ("JobIDRaw,"
                  "State%40,"
                  "JobName%256,"
                  "User%128,"
                  "Submit,"
                  "Start,"
                  "End,"
                  "Partition%128,"
                  "NodeList%1024,"
                  "Cluster%128,"
                  "Constraints%256")

        command = ("TZ=UTC SLURM_TIME_FORMAT=standard "
                   "sacct "
                   "--noheader "
                   "--parsable2 "
                   "--allocations "
                   "--allusers "
                   "--local "
                   "--duplicates "
                   f"--jobs={ids} "
                   f"--format={fields}")

        ret, output = execute_on_host(command)

        if ret != 0:
            logger.warning(
                "Could not retrieve accounting records for %d jobs: %s",
                len(job_ids), output)
            return {}

        try:
            return self._parse_sacct_jobs(output, job_ids)

        except ValueError:
            logger.exception("Could not parse sacct response")
            return {}

    def _parse_job(self, job):
        """
        Normalize a Slurm job record from squeue or scontrol.
        """

        keys = [
            "batch_host",
            "cluster",
            "command",
            "current_working_directory",
            "job_id",
            "job_state",
            "name",
            "nodes",
            "partition",
            "standard_error",
            "standard_output",
            "user_name",
        ]

        time_keys = [
            "end_time",
            "start_time",
            "submit_time",
        ]

        all_keys = [*keys, *time_keys]

        # Only capture jobs using the XBAT constraint.
        if "xbat" not in (job.get("features") or ""):
            return {}

        job_info = {}

        for key, value in job.items():
            if key not in all_keys:
                continue

            if isinstance(value, dict) and "number" in value:
                if key in time_keys and (value.get("set") is False
                                         or value.get("infinite") is True):
                    value = None
                else:
                    value = value["number"]

            if key in time_keys:
                value = (unix_ts_to_datetime_str(value) if value else None)

            job_info[to_camel_case(key)] = value

        if job_info.get("jobId") is None:
            return {}

        job_info["jobId"] = int(job_info["jobId"])

        job_info["jobState"] = normalize_job_states(job_info.get("jobState"))

        if not job_info["jobState"]:
            return {}

        for field in ("standardOutput", "standardError"):
            value = job_info.get(field)

            if (isinstance(value, str) and value and job_info.get("userName")
                    and job_info.get("name")):
                job_info[field] = self._replace_patterns(value, job_info)

        return job_info

    def _get_squeue(self):
        """
        Retrieve the current Slurm queue.

        Keep current queue information separate from historical job data.
        This method is called while the refresh lock is held.
        """

        if use_testdata():
            output = read_file_to_str(TESTDATA_PATH / "squeue --json v22")

        else:
            ret, output = execute_on_host("squeue --json --all")

            if ret != 0:
                logger.error("[%s] Error calling squeue: %s", ret, output)

                self.queue_jobs = None
                return

        try:
            response = json.loads(output or "{}")
            records = response.get("jobs")

            if not isinstance(records, list):
                raise ValueError("Missing jobs list in squeue response")

            current_jobs = {}

            for record in records:
                if "xbat" not in (record.get("features") or ""):
                    continue

                job_info = self._parse_job(record)

                if not job_info:
                    raise ValueError("Could not parse XBAT job record")

                job_id = job_info["jobId"]

                if (job_id in current_jobs
                        and current_jobs[job_id] != job_info):
                    raise ValueError(
                        f"Ambiguous queue records for job {job_id}")

                current_jobs[job_id] = job_info

        except (ValueError, TypeError, KeyError, AttributeError):
            logger.exception("Could not parse squeue response")

            self.queue_jobs = None
            return

        self.queue_jobs = current_jobs

        # Retain recent terminal records for existing API consumers.
        # Stale non-terminal records are deliberately not retained.
        max_time = (get_current_datetime() - datetime.timedelta(days=7))

        historical_jobs = {}

        for job_id, job_info in self.jobs.items():
            if job_id in current_jobs:
                continue

            if not is_terminal_state(job_info.get("jobState"),
                                     allow_preempted=True):
                continue

            end_time = parse_job_time(job_info.get("endTime"))

            if end_time is not None and end_time >= max_time:
                historical_jobs[job_id] = job_info

        self.jobs = {
            **historical_jobs,
            **current_jobs,
        }

    def remember_terminal_job(self, job_info):
        """
        Cache verified terminal information without overwriting a newer
        live queue record.
        """

        if not is_terminal_state(job_info.get("jobState"),
                                 allow_preempted=True):
            return

        job_id = job_info["jobId"]

        with lock:
            if job_id in (self.queue_jobs or {}):
                return

            self.jobs[job_id] = {
                key: value
                for key, value in job_info.items() if not key.startswith("_")
            }

    def _get_sinfo(self):
        """Retrieves and processes node/partition information from Slurm sinfo - returns camelCase."""

        output = ""
        if use_testdata():
            output = read_file_to_str(TESTDATA_PATH / "sinfo --json v22")
        else:

            if not bool(self.version):
                return

            # slurm v23 changed output of "sinfo --json" -> use scontrol for legacy output
            [ret,
             output] = execute_on_host("scontrol show nodes --json" if int(
                 self.version["major"]) > 22 else "sinfo --json")
            if ret != 0:
                logger.error("[%s] Error calling sinfo %s", ret, output)
                output = ""

        output = json.loads(output or "{}")

        nodes = {}
        partitions = {}

        if not ("nodes" in output):
            return

        keys = [
            "hostname",
            "cpus",
            "cores",
            "threads",
            "state",
            "state_flags",
            "partitions",
            "sockets",
            "real_memory",
        ]

        for node in output["nodes"]:
            hostname = node["hostname"]
            nodes[hostname] = {
                to_camel_case(k): v
                for k, v in node.items() if k in keys
            }
            if "partitions" in node:
                for partition in node["partitions"]:
                    if not (partition in partitions):
                        partitions[partition] = []
                    partitions[partition].append(hostname)

        self.nodes = nodes
        self.partitions = partitions

    @classmethod
    def cancel_jobs(cls, ids=[]):
        """
        Class method canceling all provided jobs.
        
        :param ids: list of job ids
        :return: success or failure of operation
        """

        if use_testdata():
            return True

        [ret, _] = execute_on_host("scancel {}".format(" ".join(
            [str(i) for i in ids])))
        if ret != 0:
            logging.error("Could not cancel jobs %s", ids)
            return False

        # force refresh
        cls.last_update = None

        return True

    @classmethod
    def submit(cls,
               username,
               jobscript_path,
               homedir,
               configuration,
               variables={}):
        """Class method to submit job to Slurm and return the job ID."""

        exports = ""
        for key in variables:
            if len(exports):
                exports += ","
            exports += "{}={}".format(key, variables[key])

        command = "sbatch --constraint xbat --chdir={} --exclusive --wait-all-nodes=1".format(
            homedir)

        if len(exports):
            command += " --export={}".format(exports)

        if ("nodelist" in configuration and len(configuration["nodelist"])):
            command += " --nodelist={}".format(configuration["nodelist"])

        command += " {}".format(jobscript_path)

        # TODO move wrapping to execute_on_host
        user_wrapped_command = 'su - {} -c "{}"'.format(username, command)

        [ret, output] = execute_on_host(user_wrapped_command)
        if ret != 0:
            logger.error("[%s] Error submitting jobscript %s", ret, output)
            raise exc.SubmissionError(f"Submission of job failed - {output}")

        submitted = re.findall(r'\d+', output)

        if not len(submitted) or submitted[0] == "":
            logger.error("Could not determine job ID from submission")
            return None

        jobId = int(submitted[0])
        logger.debug("Submitted job %d", jobId)

        return jobId
