import datetime
import json
import logging
import re
import shlex
import threading
import time
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path, PurePosixPath

from xbatctld.pipe import execute_on_host
from shared import configuration as app_configuration, exc
from shared.helpers import keys_exist, Singleton, to_camel_case
from shared.files import read_file_to_str
from shared.date import unix_ts_to_datetime_str, get_current_datetime
from xbatctld.job_states import normalize_job_states, is_terminal_state, parse_job_time

logger = logging.getLogger("xbatctld")

TESTDATA_PATH = Path(__file__).parent.resolve() / "testdata"

REFRESH_TIMER = 30

queue_lock = threading.Lock()
node_lock = threading.Lock()

VALID_USERNAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.@-]{0,63}$")
VALID_NODELIST = re.compile(r"^[A-Za-z0-9_.,\[\]-]+$")
VALID_VARIABLE_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# control characters are never valid, a comma would split the --export list
INVALID_VARIABLE_VALUE = re.compile(r"[\x00-\x1f\x7f,]")


class LookupStatus(Enum):
    FOUND = auto()
    NOT_FOUND = auto()
    UNAVAILABLE = auto()
    INVALID = auto()


@dataclass(frozen=True)
class LookupResult:
    status: LookupStatus
    data: dict | list | None = None


@dataclass(frozen=True)
class QueueSnapshot:
    jobs: dict
    blocked_ids: frozenset
    observed_at: float


ACCOUNTING_FIELDS = (
    ("JobIDRaw", None),
    ("State%40", None),
    ("JobName%256", "name"),
    ("User%128", "userName"),
    ("Submit", "submitTime"),
    ("Start", "startTime"),
    ("End", "endTime"),
    ("Partition%128", "partition"),
    ("NodeList%1024", "nodes"),
    ("Cluster%128", "cluster"),
    ("Constraints%256", None),
)

OPTIONAL_ACCOUNTING_FIELDS = (
    ("Restarts", "_restartCount"),
    ("WorkDir%4096", "currentWorkingDirectory"),
    ("StdOut%4096", "standardOutput"),
    ("StdErr%4096", "standardError"),
)


def use_testdata():
    return app_configuration.get_build(
    ) == "dev" or app_configuration.get_demo()


def _number(value):
    if isinstance(value, dict):
        if value.get("set") is False or value.get("infinite") is True:
            return None

        value = value.get("number")

    if isinstance(value, bool):
        return None

    if isinstance(value, int) and value >= 0:
        return value

    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)

    return None


def _has_xbat(features):
    if isinstance(features, (list, tuple)):
        return any(_has_xbat(f) for f in features)

    return isinstance(features, str) and bool(
        re.search(r"(?<![\w.-])xbat(?![\w.-])", features))


def _accounting_constraint(value):
    if not value or value.lower() in {"(null)", "unknown", "n/a", "none", "-"}:
        return None

    return _has_xbat(value)


def _public_job(job):
    return {
        k: list(v) if isinstance(v, list) else v
        for k, v in job.items() if not k.startswith("_")
    }


def _copy_job(job):
    return {k: list(v) if isinstance(v, list) else v for k, v in job.items()}


class SlurmConnector(object, metaclass=Singleton):
    """Stateful Slurm CLI interface. Only the queue refresh publishes snapshots."""

    def __init__(self):
        # __init__.py imports the gRPC service before configuring BUILD/DEMO.
        # Do not query or cache the Slurm version at import time.
        self.last_update = None
        self.last_nodes_update = None
        self.jobs = {}
        self.queue_snapshot = None
        self.nodes = {}
        self.partitions = {}
        self.version = {}
        self._accounting_fields = None
        self._accounting_capability_lock = threading.Lock()

    def _refresh_queue(self, force_refresh=False):
        # Caller holds queue_lock. Node queries have a separate cache/lock.
        if force_refresh or self.last_update is None or time.monotonic(
        ) - self.last_update >= REFRESH_TIMER:
            started = time.monotonic()

            self._get_squeue()

            self.last_update = started

    def _refresh_nodes(self, force_refresh=False):
        # Caller holds node_lock.
        if force_refresh or self.last_nodes_update is None or time.monotonic(
        ) - self.last_nodes_update >= REFRESH_TIMER:
            started = time.monotonic()

            try:
                self._get_sinfo()
            except Exception:
                logger.exception("Could not refresh Slurm node information")

            self.last_nodes_update = started

    def force_refresh(self):
        with queue_lock:
            self.last_update = None

    def get_jobs(self, force_refresh=False):
        with queue_lock:
            self._refresh_queue(force_refresh)

            return {
                job_id: _public_job(info)
                for job_id, info in self.jobs.items()
            }

    def get_queue_snapshot(self, force_refresh=False):
        with queue_lock:
            self._refresh_queue(force_refresh)

            snapshot = self.queue_snapshot

            if snapshot is None:
                return None

            return QueueSnapshot(
                {
                    k: _copy_job(v)
                    for k, v in snapshot.jobs.items()
                }, snapshot.blocked_ids, snapshot.observed_at)

    def get_nodes(self, force_refresh=False):
        with node_lock:
            self._refresh_nodes(force_refresh)
            return self.nodes

    def get_partitions(self, force_refresh=False):
        with node_lock:
            self._refresh_nodes(force_refresh)
            return self.partitions

    def get_slurm_version(self):
        if use_testdata():
            self.version = {"major": 22, "micro": 6, "minor": 5}
            return

        ret, output = execute_on_host("sinfo --json")

        if ret != 0:
            logger.error("[%s] Error calling sinfo %s", ret, output)
            return

        output = json.loads(output)

        if keys_exist(output, "meta", "slurm", "version"):
            self.version = output["meta"]["slurm"]["version"]

        elif keys_exist(output, "meta", "Slurm", "version"):
            self.version = output["meta"]["Slurm"]["version"]

        else:
            logger.error("Could not determine Slurm version")

    @staticmethod
    def _expand_output_path(value, job):
        """Expand simple Slurm patterns; never guess unsupported patterns."""

        if not isinstance(value, str) or not value or value in {
                "(null)", "Unknown", "N/A", "None"
        }:
            return None

        patterns = {
            "j": str(job.get("jobId", "")),
            "u": job.get("userName"),
            "x": job.get("name"),
            "%": "%"
        }

        def substitute(match):
            replacement = patterns.get(match.group(1))

            if not replacement:
                raise ValueError("Unsupported Slurm filename pattern")

            return replacement

        try:
            if value.endswith("%") and not value.endswith("%%"):
                return None

            value = re.sub(r"%(.)", substitute, value)

        except ValueError:
            return None

        path = PurePosixPath(value)

        if not path.is_absolute():
            cwd = job.get("currentWorkingDirectory")

            if not isinstance(cwd,
                              str) or not PurePosixPath(cwd).is_absolute():
                return None

            path = PurePosixPath(cwd) / path

        return str(path)

    def _parse_job(self, job):
        if not _has_xbat(job.get("features")):
            return {}

        job_id = _number(job.get("job_id"))
        states = normalize_job_states(job.get("job_state"))

        if not job_id or not states:
            return {}

        keys = ("batch_host", "cluster", "command",
                "current_working_directory", "name", "nodes", "partition",
                "user_name")

        info = {"jobId": job_id, "jobState": states, "_xbat": True}

        for key in keys:
            value = job.get(key)

            if isinstance(value, str):
                info[to_camel_case(key)] = value

        for key in ("submit_time", "start_time", "end_time"):
            number = _number(job.get(key))

            info[to_camel_case(key)] = unix_ts_to_datetime_str(
                number) if number else None

        count = _number(job.get("restart_cnt"))

        if count is not None:
            info["_restartCount"] = count

        for field in ("standard_output", "standard_error"):
            if field in job:
                path = self._expand_output_path(job[field], info)

                if path is not None:
                    info[to_camel_case(field)] = path

        return info

    def _get_squeue(self):
        observed_at = time.monotonic()

        if use_testdata():
            output = read_file_to_str(TESTDATA_PATH / "squeue --json v22")

        else:
            ret, output = execute_on_host("squeue --json --all")

            if ret != 0:
                logger.error("[%s] Error calling squeue: %s", ret, output)

                self.queue_snapshot = None
                return

        try:
            response = json.loads(output or "{}")
            records = response.get("jobs")

            if response.get("errors") or not isinstance(records, list):
                raise ValueError("Invalid squeue response")

            jobs, blocked, seen = {}, set(), set()

            for record in records:
                if not isinstance(record, dict):
                    raise ValueError("Unidentifiable squeue record")

                job_id = _number(record.get("job_id"))

                if not job_id:
                    raise ValueError("Unidentifiable squeue job ID")

                if job_id in seen:
                    blocked.add(job_id)
                    jobs.pop(job_id, None)
                    continue

                seen.add(job_id)

                if not _has_xbat(record.get("features")):
                    # Even a non-XBAT live job prevents fallback for that ID.
                    blocked.add(job_id)
                    continue

                try:
                    info = self._parse_job(record)

                    if (not info or not info.get("submitTime")
                            or not info.get("cluster")
                            or not info.get("userName")):
                        raise ValueError("Incomplete XBAT job record")

                    jobs[job_id] = info

                except (ValueError, TypeError, KeyError, OverflowError,
                        OSError):
                    blocked.add(job_id)

                    logger.warning("Invalid squeue record for job %d",
                                   job_id,
                                   exc_info=True)

        except (ValueError, TypeError, AttributeError):
            logger.exception("Could not parse squeue response")

            self.queue_snapshot = None
            return

        self.queue_snapshot = QueueSnapshot(jobs, frozenset(blocked),
                                            observed_at)

        cutoff = get_current_datetime() - datetime.timedelta(days=7)

        self.jobs = {
            k: v
            for k, v in self.jobs.items() if k not in seen
            and is_terminal_state(v.get("jobState"), allow_preempted=True) and
            (end := parse_job_time(v.get("endTime"))) is not None
            and end >= cutoff
        }

        self.jobs.update(jobs)

    def get_job_scontrol(self, job_id):
        if use_testdata():
            return LookupResult(LookupStatus.UNAVAILABLE)

        job_id = int(job_id)

        ret, output = execute_on_host(
            f"LC_ALL=C scontrol show job {job_id} --json")

        if ret != 0:
            if ret > 0 and "invalid job id specified" in output.lower():
                return LookupResult(LookupStatus.NOT_FOUND)

            logger.warning("scontrol unavailable for job %d: %s", job_id,
                           output)

            return LookupResult(LookupStatus.UNAVAILABLE)

        try:
            response = json.loads(output or "{}")

            errors = response.get("errors") or []
            records = response.get("jobs")

            if errors:
                if (not records and isinstance(errors, list) and all(
                        "invalid job id specified" in str(error).lower()
                        for error in errors)):
                    return LookupResult(LookupStatus.NOT_FOUND)

                return LookupResult(LookupStatus.UNAVAILABLE)

            if not isinstance(records, list):
                return LookupResult(LookupStatus.INVALID)

            if not records:
                return LookupResult(LookupStatus.NOT_FOUND)

            matches = [
                r for r in records
                if isinstance(r, dict) and _number(r.get("job_id")) == job_id
            ]

            if len(matches) != 1:
                return LookupResult(LookupStatus.INVALID)

            info = self._parse_job(matches[0])

            if not info or not info.get("submitTime"):
                return LookupResult(LookupStatus.INVALID)

            return LookupResult(LookupStatus.FOUND, info)

        except (ValueError, TypeError, AttributeError, KeyError, OverflowError,
                OSError):
            logger.exception("Invalid scontrol response for job %d", job_id)

            return LookupResult(LookupStatus.INVALID)

    def _get_accounting_fields(self):
        with self._accounting_capability_lock:
            if self._accounting_fields is not None:
                return self._accounting_fields

            ret, output = execute_on_host("LC_ALL=C sacct --helpformat")

            if ret != 0:
                # Try baseline fields now, retry capability detection later.
                return ACCOUNTING_FIELDS

            supported = {field.lower() for field in output.split()}

            if not all(
                    name.split("%")[0].lower() in supported
                    for name, _ in ACCOUNTING_FIELDS):
                logger.warning(
                    "Slurm accounting does not expose all required fields")

                return ACCOUNTING_FIELDS

            self._accounting_fields = ACCOUNTING_FIELDS + tuple(
                (name, key) for name, key in OPTIONAL_ACCOUNTING_FIELDS
                if name.split("%")[0].lower() in supported)

            return self._accounting_fields

    @classmethod
    def _parse_sacct_jobs(cls, output, job_ids, fields=ACCOUNTING_FIELDS):
        requested = set(job_ids)

        records = {job_id: [] for job_id in requested}

        invalid = set()

        for line in output.splitlines():
            if not line.strip():
                continue

            values = [value.strip() for value in line.split("|")]

            raw_id = values[0]
            job_id = _number(raw_id)

            if job_id is None:
                # Allocation-only query should not contain steps, but ignore
                # clearly identifiable step rows; unknown rows are unsafe.
                if re.fullmatch(r"\d+\.[\w.-]+", raw_id):
                    continue

                return {
                    k: LookupResult(LookupStatus.INVALID)
                    for k in requested
                }

            if job_id not in requested:
                continue

            if len(values) != len(fields):
                invalid.add(job_id)
                continue

            info = {
                "jobId": job_id,
                "jobState": normalize_job_states(values[1]),
                "_xbat": _accounting_constraint(values[10])
            }

            for (_, key), value in zip(fields, values):
                if key is None:
                    continue

                if key in {"submitTime", "startTime", "endTime"}:
                    timestamp = parse_job_time(value)

                    # These fields were explicitly queried. Unknown must not
                    # retain a predicted timestamp from a prior queue record.
                    info[key] = timestamp.isoformat(
                    ) if timestamp is not None else None

                elif key == "_restartCount":
                    count = _number(value)

                    if count is not None:
                        info[key] = count

                elif value and value not in {
                        "(null)", "Unknown", "N/A", "None"
                }:
                    info[key] = value

            if not info.get("submitTime") or not info["jobState"]:
                invalid.add(job_id)
                continue

            for key in ("standardOutput", "standardError"):
                value = info.pop(key, None)
                path = cls._expand_output_path(value, info)

                if path is not None:
                    info[key] = path

            # sacct documents an empty StdErr as sharing StdOut. Unknown
            # values (or unsupported fields) must not erase known paths.
            if info.get("standardOutput") and any(
                    name.split("%")[0] == "StdErr" and value == ""
                    for (name, _), value in zip(fields, values)):
                info["standardError"] = info["standardOutput"]

            records[job_id].append(info)

        return {
            k:
            LookupResult(LookupStatus.INVALID)
            if k in invalid else LookupResult(LookupStatus.FOUND, v)
            if v else LookupResult(LookupStatus.NOT_FOUND)
            for k, v in records.items()
        }

    def get_jobs_sacct(self, job_ids):
        ids = sorted({int(job_id) for job_id in job_ids})

        if not ids:
            return {}

        unavailable = {k: LookupResult(LookupStatus.UNAVAILABLE) for k in ids}

        if use_testdata():
            return unavailable

        fields = self._get_accounting_fields()

        command = (
            "LC_ALL=C TZ=UTC SLURM_TIME_FORMAT=standard sacct "
            "--noheader --parsable2 --allocations --allusers --local --duplicates "
            f"--jobs={','.join(map(str, ids))} "
            f"--format={','.join(name for name, _ in fields)}")

        ret, output = execute_on_host(command)

        if ret != 0:
            logger.warning("sacct unavailable for %d jobs: %s", len(ids),
                           output)

            return unavailable

        return self._parse_sacct_jobs(output, ids, fields)

    def remember_terminal_job(self, job_info):
        if not is_terminal_state(job_info.get("jobState"),
                                 allow_preempted=True):
            return

        end = parse_job_time(job_info.get("endTime"))

        if end is None or end < get_current_datetime() - datetime.timedelta(
                days=7):
            return

        with queue_lock:
            snapshot = self.queue_snapshot
            job_id = job_info["jobId"]

            if (snapshot is None or job_id in snapshot.jobs
                    or job_id in snapshot.blocked_ids):
                return

            self.jobs[job_id] = _public_job(job_info)

    def _get_sinfo(self):
        """Retrieve nodes and partitions; preserve the existing public schema."""

        if use_testdata():
            output = read_file_to_str(TESTDATA_PATH / "sinfo --json v22")

        else:
            if not self.version:
                self.get_slurm_version()

            if not self.version:
                return

            ret, output = execute_on_host("scontrol show nodes --json" if int(
                self.version["major"]) > 22 else "sinfo --json")

            if ret != 0:
                logger.error("[%s] Error calling sinfo %s", ret, output)
                return

        output = json.loads(output or "{}")

        if "nodes" not in output:
            return

        nodes, partitions = {}, {}

        keys = [
            "hostname", "cpus", "cores", "threads", "state", "state_flags",
            "partitions", "sockets", "real_memory"
        ]

        for node in output["nodes"]:
            hostname = node["hostname"]

            nodes[hostname] = {
                to_camel_case(k): v
                for k, v in node.items() if k in keys
            }

            if "partitions" in node:
                for partition in node["partitions"]:
                    partitions.setdefault(partition, []).append(hostname)

        self.nodes = nodes
        self.partitions = partitions

    @classmethod
    def cancel_jobs(cls, ids=[]):
        if use_testdata():
            return True

        ret, _ = execute_on_host("scancel {}".format(" ".join(
            str(int(i)) for i in ids)))

        if ret != 0:
            logger.error("Could not cancel jobs %s", ids)
            return False

        cls().force_refresh()

        return True

    @classmethod
    def submit(cls,
               username,
               jobscript_path,
               homedir,
               configuration,
               variables={}):
        """Class method to submit job to Slurm and return the job ID."""

        if not VALID_USERNAME.match(str(username)):
            raise exc.SubmissionError(
                "Submission of job failed - invalid user")

        nodelist = configuration.get("nodelist") or ""

        if len(nodelist) and not VALID_NODELIST.match(nodelist):
            raise exc.SubmissionError(
                "Submission of job failed - invalid nodelist")

        exports = []

        for key, value in variables.items():
            value = str(value)

            if (not VALID_VARIABLE_KEY.match(str(key))
                    or INVALID_VARIABLE_VALUE.search(value)):
                raise exc.SubmissionError(
                    f"Submission of job failed - invalid variable '{key}'")

            exports.append("{}={}".format(key, value))

        args = [
            "sbatch", "--constraint", "xbat", "--chdir={}".format(homedir),
            "--exclusive", "--wait-all-nodes=1"
        ]

        if len(exports):
            args.append("--export={}".format(",".join(exports)))

        if len(nodelist):
            args.append("--nodelist={}".format(nodelist))

        args.append(str(jobscript_path))

        # quote every argument for the user's shell and the whole command
        # for the host's shell
        user_wrapped_command = "su - {} -c {}".format(
            shlex.quote(str(username)), shlex.quote(shlex.join(args)))

        ret, output = execute_on_host(user_wrapped_command)

        if ret != 0:
            logger.error("[%s] Error submitting jobscript %s", ret, output)

            raise exc.SubmissionError(f"Submission of job failed - {output}")

        submitted = re.findall(r'\d+', output)

        if not len(submitted) or submitted[0] == "":
            logger.error("Could not determine job ID from submission")
            return None

        job_id = int(submitted[0])

        logger.debug("Submitted job %d", job_id)

        return job_id
