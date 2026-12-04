import logging

from pathlib import Path

from shared.mongodb import MongoDB
from shared.files import parse_to_json
from shared.date import seconds_to_time, get_current_datetime, unix_ts_to_datetime
from xbatctld.paths import get_xbat_directories, HOME_MOUNT_PREFIX
from xbatctld.job_states import get_benchmark_state, parse_job_time

logger = logging.getLogger("xbatctld")
db = MongoDB()


def _get_directories(benchmark):
    """
    Resolve the XBAT directories for a non-CLI benchmark.

    Missing user directories must not prevent scheduler state
    reconciliation.
    """

    if benchmark.get("cli"):
        return None

    user = db.getOne("users", {"user_name": benchmark.get("issuer")})

    home = (user.get("homedirectory") if user else None)

    if not isinstance(home, str) or not home:
        logger.warning("Could not resolve home directory for benchmark #%d",
                       benchmark["runNr"])
        return None

    home = Path(home)

    if not home.is_absolute():
        logger.warning("Invalid home directory for benchmark #%d",
                       benchmark["runNr"])
        return None

    return get_xbat_directories(home)


def _external_path(value):
    """
    Resolve a host path inside the mounted external directory.
    """

    if not isinstance(value, str) or not value:
        return None

    if not Path(value).is_absolute():
        return None

    try:
        root = HOME_MOUNT_PREFIX.resolve()

        path = (root / value.lstrip("/")).resolve()

        if not path.is_relative_to(root):
            return None

        return path

    except (OSError, RuntimeError, ValueError):
        return None


def _read_optional_file(path):
    """
    Read an optional output or jobscript file.

    None means that the file could not be read.
    An empty string represents a successfully read empty file.
    """

    if path is None:
        return None

    try:
        if not path.is_file():
            return None

        return path.read_text(errors="replace")

    except (OSError, UnicodeError):
        logger.debug("Could not read optional file %s", path, exc_info=True)

        return None


def _merge_job_info(previous_info, current_info):
    """
    Merge available job information without discarding previously
    collected metadata when accounting returns only a subset.
    """

    merged = dict(previous_info or {})

    for key, value in current_info.items():
        # Internal reconciliation metadata must not become part
        # of the public jobInfo object.
        if key.startswith("_"):
            continue

        if value is not None and value != "":
            merged[key] = value

    return merged


def _update_gui_timestamps(updates, directories, job_id):
    """
    Read runtime and capture timestamps from the XBAT time log.
    """

    if directories is None:
        return

    time_log_path = (directories["internal"]["logs"] / f"{job_id}.time.log")

    try:
        if not time_log_path.is_file():
            return

        timestamps = parse_to_json(time_log_path)

        start = timestamps.get("start")
        end = timestamps.get("end")

        if (isinstance(start, (int, float)) and isinstance(end, (int, float))
                and end >= start):
            runtime = end - start

            updates["runtime"] = seconds_to_time(runtime)

            updates["runtimeSeconds"] = runtime

        capture_start = timestamps.get("captureStart")

        capture_end = timestamps.get("captureEnd")

        if (isinstance(capture_start, (int, float)) and capture_start > 0):
            updates["captureStart"] = (unix_ts_to_datetime(capture_start))

        if (isinstance(capture_end, (int, float)) and capture_end > 0):
            updates["captureEnd"] = (unix_ts_to_datetime(capture_end))

        if (isinstance(capture_start,
                       (int, float)) and isinstance(capture_end, (int, float))
                and capture_start > 0 and capture_end >= capture_start):
            capturetime = capture_end - capture_start

            updates["capturetime"] = (seconds_to_time(capturetime))

            updates["capturetimeSeconds"] = (capturetime)

    except (OSError, ValueError, TypeError, OverflowError):
        logger.warning("Could not process time log for job %d",
                       job_id,
                       exc_info=True)


def _update_cli_timestamps(updates, job_info, finalized):
    """
    Update CLI timestamps using confirmed Slurm information.

    For active jobs, Slurm endTime may represent the expected
    end of the allocation rather than its actual termination.
    """

    start_time = parse_job_time(job_info.get("startTime"))

    if start_time is not None:
        updates["startTime"] = start_time

    if not finalized:
        return

    end_time = parse_job_time(job_info.get("endTime"))

    if end_time is not None:
        updates["endTime"] = end_time

    if (start_time is not None and end_time is not None
            and end_time >= start_time):
        runtime = (end_time - start_time).total_seconds()

        updates["runtime"] = seconds_to_time(runtime)

        updates["runtimeSeconds"] = runtime


def _update_output(job, directories, job_info, cli):
    """
    Persist available output without replacing previously
    collected output with missing data.
    """

    job_id = job["jobId"]

    updates = {}

    if cli:
        stdout_path = job_info.get("standardOutput")

        stderr_path = job_info.get("standardError")

        stdout = _read_optional_file(_external_path(stdout_path))

        if stdout is not None:
            updates["standardOutput"] = stdout

        # Avoid storing the same file twice.
        if stderr_path and stderr_path != stdout_path:
            stderr = _read_optional_file(_external_path(stderr_path))

            if stderr is not None:
                updates["standardError"] = stderr

    elif directories is not None:
        output_path = (directories["internal"]["outputs"] / f"{job_id}.out")

        stdout = _read_optional_file(output_path)

        if stdout is not None:
            updates["standardOutput"] = stdout

    if not updates:
        return

    updates["lastUpdate"] = get_current_datetime()

    db.updateOne("outputs", {
        "jobId": job_id,
        "runNr": job["runNr"],
    }, {"$set": updates},
                 upsert=True)


def _process_job(job, directories, job_info, cli, finalized):
    """
    Process a single validated job observation.
    """

    merged_info = _merge_job_info(job.get("jobInfo"), job_info)

    updates = {
        "jobInfo": merged_info,
        "processingFinalized": finalized,
    }

    if cli:
        _update_cli_timestamps(updates, merged_info, finalized)

        # If a previously terminal job becomes active again,
        # invalidate the previously stored completion information.
        if (job.get("processingFinalized") and not finalized):
            updates.update({
                "endTime": None,
                "runtime": None,
                "runtimeSeconds": None,
            })

            merged_info["endTime"] = (job_info.get("endTime"))

        if not job.get("userJobscriptFile"):
            command_path = _external_path(merged_info.get("command"))

            script = _read_optional_file(command_path)

            if script is not None:
                updates["userJobscriptFile"] = script

    else:
        _update_gui_timestamps(updates, directories, job["jobId"])

    # Optional files are processed before setting the finalization
    # marker. Missing files must not prevent state reconciliation.
    _update_output(job, directories, merged_info, cli)

    # Only update fields owned by the processing mechanism.
    # Do not overwrite nodes or other concurrently updated fields.
    updated_job = db.updateOne("jobs", {
        "_id": job["_id"],
        "runNr": job["runNr"],
        "jobId": job["jobId"],
    }, {"$set": updates})

    return updated_job is not None


def _update_cli_metadata(benchmark, job_info):
    """
    Set the issuer and name of a CLI benchmark when first available.

    Do not overwrite a benchmark name that the user has changed.
    """

    run_nr = benchmark["runNr"]

    for field, value in (
        ("issuer", job_info.get("userName")),
        ("name", job_info.get("name")),
    ):
        if not value:
            continue

        if benchmark.get(field):
            continue

        db.updateOne("benchmarks", {
            "runNr": run_nr,
            "state": "running",
            field: {
                "$in": [None, ""]
            }
        }, {"$set": {
            field: value
        }})


def process(benchmark, jobs, observations):
    """
    Process one reconciliation cycle for a benchmark.

    A benchmark is finalized only when every registered job has
    a confirmed terminal state.
    """

    run_nr = benchmark["runNr"]

    job_ids = benchmark.get("jobIds") or []

    cli = bool(benchmark.get("cli"))

    if not job_ids:
        return

    directories = _get_directories(benchmark)

    final_job_infos = []

    all_confirmed = all(job_id in observations and observations[job_id][1]
                        for job_id in job_ids)

    for job_id in job_ids:
        observation = observations.get(job_id)

        if observation is None:
            continue

        job_info, finalized = observation

        job = jobs[job_id]

        # Avoid repeatedly reading output files for jobs which
        # have already been finalized while other jobs are running.
        already_processed = (job.get("processingFinalized") and finalized
                             and job.get("jobInfo") == job_info)

        if not already_processed or all_confirmed:
            persisted = _process_job(job, directories, job_info, cli,
                                     finalized)

            if not persisted:
                logger.warning("Job %d no longer exists in benchmark #%d",
                               job_id, run_nr)

                continue

        if cli:
            _update_cli_metadata(benchmark, job_info)

        if finalized:
            final_job_infos.append(job_info)

    # Missing or non-terminal jobs prevent benchmark finalization.
    if len(final_job_infos) != len(job_ids):
        return

    state = get_benchmark_state(
        [job_info.get("jobState") for job_info in final_job_infos])

    if state is None:
        return

    benchmark_update = {
        "state": state,
        "endTime": get_current_datetime(),
    }

    if cli:
        submit_times = [
            timestamp for job_info in final_job_infos
            if (timestamp := parse_job_time(job_info.get("submitTime"))
                ) is not None
        ]

        end_times = [
            timestamp for job_info in final_job_infos
            if (timestamp := parse_job_time(job_info.get("endTime"))
                ) is not None
        ]

        if submit_times:
            benchmark_update["startTime"] = min(submit_times)

        if end_times:
            benchmark_update["endTime"] = max(end_times)

    updated_benchmark = db.updateOne("benchmarks", {
        "runNr": run_nr,
        "state": "running",
    }, {"$set": benchmark_update})

    if updated_benchmark is not None:
        logger.debug("Finalized benchmark #%d with state '%s'", run_nr, state)
