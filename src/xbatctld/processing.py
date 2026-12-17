import logging
import math
from dataclasses import dataclass
from pathlib import Path

from shared.mongodb import MongoDB
from shared.files import parse_text_to_json
from shared.date import seconds_to_time, get_current_datetime, unix_ts_to_datetime
from xbatctld import userfs
from xbatctld.users import resolve_user
from xbatctld.paths import get_xbat_directories, HOME_MOUNT_PREFIX
from xbatctld.job_states import get_benchmark_state, parse_job_time
from xbatctld.job_identity import attempt_changed, CLOCK_SKEW

logger = logging.getLogger("xbatctld")

db = MongoDB()

# Protect processing against files which cannot fit into a MongoDB document.
# Do not silently truncate or overwrite previously stored output.
MAX_ARTIFACT_BYTES = 16 * 1024 * 1024 - 4096


@dataclass(frozen=True)
class Observation:
    info: dict
    identity: dict
    finalized: bool


def _get_directories(benchmark, user_identity):
    if benchmark.get("cli"):
        return None

    home = (user_identity.get("homedirectory") if user_identity else None)

    if (not isinstance(home, str) or not home or not Path(home).is_absolute()
            or ".." in Path(home).parts):
        logger.warning("Invalid home directory for benchmark #%d",
                       benchmark["runNr"])

        return None

    return get_xbat_directories(Path(home))


def _external_path(value):
    if not isinstance(value, str) or not value:
        return None

    path = Path(value)

    if not path.is_absolute() or ".." in path.parts:
        return None

    # Resolve and validate filesystem paths only after dropping privileges.
    return HOME_MOUNT_PREFIX / value.lstrip("/")


def _read_optional_file(path, owner, *, not_before=None):
    if path is None or owner is None:
        return None

    try:
        return userfs.read_regular_file(
            path,
            owner[0],
            owner[1],
            not_before=(not_before.timestamp()
                        if not_before is not None else None),
            root=HOME_MOUNT_PREFIX)

    except (OSError, ValueError):
        logger.warning("Could not read optional artifact %s",
                       path,
                       exc_info=True)

        return None


def _job_filter(job):
    return {"_id": job["_id"], "runNr": job["runNr"], "jobId": job["jobId"]}


def _merge_job_info(previous, current, changed):
    # Metadata from an earlier attempt must not be used for a new attempt.
    merged = {} if changed else dict(previous or {})

    dynamic = {
        "jobState", "submitTime", "startTime", "endTime", "nodes", "batchHost"
    }

    for key, value in current.items():
        if key.startswith("_"):
            continue

        if key in dynamic or (value is not None and value != ""):
            merged[key] = value

    return merged


def _update_cli_timestamps(updates, job_info, finalized):
    start = parse_job_time(job_info.get("startTime"))
    end = parse_job_time(job_info.get("endTime")) if finalized else None

    updates["startTime"] = start
    updates["endTime"] = end

    if start is not None and end is not None and end >= start:
        seconds = (end - start).total_seconds()

        updates.update(runtime=seconds_to_time(seconds),
                       runtimeSeconds=seconds)

    else:
        updates.update(runtime=None, runtimeSeconds=None)


def _update_gui_timestamps(updates, directories, job_id, info, owner):
    if directories is None:
        return

    path = directories["internal"]["logs"] / f"{job_id}.time.log"

    time_log = _read_optional_file(path, owner)

    if time_log is None:
        return

    timestamps = parse_text_to_json(time_log)

    # Values originate from a user-writable file.
    timestamps = {
        key: value
        for key, value in timestamps.items()
        if (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))
    }

    start = timestamps.get("start")
    end = timestamps.get("end")

    submitted = parse_job_time(info.get("submitTime"))

    # Requeued GUI jobs reuse the same log filename. Ignore a stale log.
    if submitted is not None and (not isinstance(start, (int, float))
                                  or unix_ts_to_datetime(start)
                                  < submitted - CLOCK_SKEW):
        return

    if (isinstance(start, (int, float)) and isinstance(end, (int, float))
            and end >= start):
        runtime = end - start

        updates.update(runtime=seconds_to_time(runtime),
                       runtimeSeconds=runtime)

    start = timestamps.get("captureStart")
    end = timestamps.get("captureEnd")

    if isinstance(start, (int, float)) and start > 0:
        updates["captureStart"] = unix_ts_to_datetime(start)

    if isinstance(end, (int, float)) and end > 0:
        updates["captureEnd"] = unix_ts_to_datetime(end)

    if (isinstance(start, (int, float)) and isinstance(end, (int, float))
            and start > 0 and end >= start):
        capturetime = end - start

        updates.update(capturetime=seconds_to_time(capturetime),
                       capturetimeSeconds=capturetime)


def _changed_fields(job, updates):
    result = {}

    for key, value in updates.items():
        old = job.get(key)

        # MongoDB may return naive UTC timestamps.
        if key in {"startTime", "endTime", "captureStart", "captureEnd"}:
            if parse_job_time(old) != parse_job_time(value):
                result[key] = value

        elif old != value:
            result[key] = value

    return result


def _persist_job(job, observation, cli):
    info, identity = observation.info, observation.identity

    changed = attempt_changed(job, identity)

    merged = _merge_job_info(job.get("jobInfo"), info, changed)

    updates = {
        "jobInfo":
        merged,
        "processingIdentity":
        identity,
        "processingFinalized":
        (observation.finalized and job.get("processingFinalized") is True
         and not changed)
    }

    if changed:
        if cli:
            updates["userJobscriptFile"] = None

        updates.update(runtime=None,
                       runtimeSeconds=None,
                       capturetime=None,
                       capturetimeSeconds=None,
                       captureStart=None,
                       captureEnd=None,
                       startTime=None,
                       endTime=None)

    if cli:
        _update_cli_timestamps(updates, merged, observation.finalized)

    updates = _changed_fields(job, updates)

    if updates and db.updateOne("jobs", _job_filter(job),
                                {"$set": updates}) is None:
        return None

    return merged, changed


def _publish_finalized(job, observation):
    """Publish finalization only for the execution attempt just processed."""

    query = _job_filter(job)

    query.update({
        f"processingIdentity.{key}": value
        for key, value in observation.identity.items()
    })

    return db.updateOne("jobs", query, {"$set": {
        "processingFinalized": True
    }}) is not None


def _update_cli_metadata(benchmark, info):
    for field, value in (("issuer", info.get("userName")), ("name",
                                                            info.get("name"))):
        if value and not benchmark.get(field):
            db.updateOne(
                "benchmarks", {
                    "runNr": benchmark["runNr"],
                    "state": "running",
                    field: {
                        "$in": [None, ""]
                    }
                }, {"$set": {
                    field: value
                }})


def _output_attempt(identity):
    return {
        "submitTime": identity.get("submitTime"),
        "restartCount": identity.get("restartCount")
    }


def _same_output_attempt(a, b):
    return (a == b or (isinstance(a, dict) and isinstance(b, dict)
                       and a.get("submitTime") == b.get("submitTime")
                       and a.get("restartCount") in (None, 0)
                       and b.get("restartCount") in (None, 0)))


def _requeued(identity):
    return (identity.get("firstSubmitTime") != identity.get("submitTime")
            or (identity.get("restartCount") or 0) > 0)


def _update_output(job, directories, info, cli, identity=None, *, owner):
    identity = identity or job.get("processingIdentity") or {}

    attempt = _output_attempt(identity)

    cutoff = (parse_job_time(identity.get("submitTime"))
              if _requeued(identity) else None)

    # Preserve master/REST's single-jobId output key, including older
    # documents lacking runNr. Never overwrite another known run.
    query = {"jobId": job["jobId"]}

    previous = db.getOne("outputs", query, {
        "outputAttempt": True,
        "runNr": True
    }) or {}

    if previous.get("runNr") not in (None, job["runNr"]):
        logger.warning("Conflicting output run for job %d", job["jobId"])

        return

    old_attempt = previous.get("outputAttempt")

    reset = ((old_attempt is not None
              and not _same_output_attempt(old_attempt, attempt))
             or (old_attempt is None and _requeued(identity)))

    updates = {}

    if cli:
        stdout_path = info.get("standardOutput")
        stderr_path = info.get("standardError")

        stdout = _read_optional_file(_external_path(stdout_path),
                                     owner,
                                     not_before=cutoff)

        if stdout is not None:
            updates["standardOutput"] = stdout

        # A known shared output path explicitly means no separate stderr.
        if stdout_path and stderr_path == stdout_path:
            updates["standardError"] = None

        if stderr_path and stderr_path != stdout_path:
            stderr = _read_optional_file(_external_path(stderr_path),
                                         owner,
                                         not_before=cutoff)

            if stderr is not None:
                updates["standardError"] = stderr

    elif directories is not None:
        stdout = _read_optional_file(directories["internal"]["outputs"] /
                                     f"{job['jobId']}.out",
                                     owner,
                                     not_before=cutoff)

        if stdout is not None:
            updates.update(standardOutput=stdout, standardError=None)

    if sum(
            len(value.encode("utf-8")) for value in updates.values()
            if isinstance(value, str)) > MAX_ARTIFACT_BYTES:
        logger.warning("Combined job output exceeds size limit for job %d",
                       job["jobId"])

        # Preserve previous output of this attempt.
        updates = {}

    if reset:
        updates = {"standardOutput": None, "standardError": None, **updates}

    if updates:
        updates["lastUpdate"] = get_current_datetime()
        updates["runNr"] = job["runNr"]
        updates["outputAttempt"] = attempt

        payload = {"$set": updates}

        if "standardOutput" in updates:
            payload["$unset"] = {"output": ""}

        db.updateOne("outputs", query, payload, upsert=True)


def _collect_optional_artifacts(job,
                                directories,
                                info,
                                cli,
                                changed,
                                finalized,
                                identity=None,
                                *,
                                owner):
    # Keep failures local to each optional artifact. A failed output write
    # (including DocumentTooLarge) must not prevent a terminal state update.
    if cli and (changed or not job.get("userJobscriptFile")):
        try:
            script = _read_optional_file(_external_path(info.get("command")),
                                         owner)

            if script is not None:
                db.updateOne("jobs", _job_filter(job),
                             {"$set": {
                                 "userJobscriptFile": script
                             }})

        except Exception:
            logger.warning("Could not persist jobscript for job %d",
                           job["jobId"],
                           exc_info=True)

    if not cli and not (changed and not finalized):
        try:
            updates = {}

            _update_gui_timestamps(updates, directories, job["jobId"], info,
                                   owner)

            if not changed:
                updates = _changed_fields(job, updates)

            if updates:
                db.updateOne("jobs", _job_filter(job), {"$set": updates})

        except Exception:
            logger.warning("Could not persist time log for job %d",
                           job["jobId"],
                           exc_info=True)

    try:
        _update_output(job, directories, info, cli, identity, owner=owner)

    except Exception:
        logger.warning("Could not persist output for job %d",
                       job["jobId"],
                       exc_info=True)


def process(benchmark,
            jobs,
            observations,
            *,
            allow_finalize=True,
            owner_cache=None):
    """Persist core observations, collect optional artifacts, finalize benchmark.

    Return only terminal observations successfully persisted to MongoDB.
    """

    run_nr = benchmark["runNr"]
    job_ids = benchmark.get("jobIds") or []
    cli = bool(benchmark.get("cli"))

    if owner_cache is None:
        owner_cache = {}

    terminal = {}
    pending_finalization = []
    artifact_work = []

    if not job_ids:
        return terminal

    all_confirmed = all(
        job_id in observations and observations[job_id].finalized
        for job_id in job_ids)

    for job_id in job_ids:
        observation = observations.get(job_id)

        if observation is None:
            continue

        job = jobs[job_id]

        # Persist core fields before optional filesystem/DB operations.
        try:
            persisted = _persist_job(job, observation, cli)

            if persisted is None:
                logger.warning("Job %d no longer exists in benchmark #%d",
                               job_id, run_nr)

                continue

            merged, changed = persisted

            if cli:
                _update_cli_metadata(benchmark, merged)

        except Exception:
            logger.exception(
                "Could not persist core data for job %d; will retry", job_id)

            continue

        if observation.finalized:
            if job.get("processingFinalized") is True and not changed:
                terminal[job_id] = observation
            else:
                pending_finalization.append((job, observation))

        if (not job.get("processingFinalized") or not observation.finalized
                or changed or (all_confirmed and allow_finalize)
                or job.get("jobInfo") != merged):
            artifact_work.append((job, merged, changed, observation.finalized,
                                  observation.identity))

    if artifact_work:
        # Resolve the current host identity instead of trusting stored
        # MongoDB UID/GID or home directory information.

        for job, info, changed, finalized, identity in artifact_work:
            try:
                user_name = identity.get("userName")

                if not user_name:
                    continue

                # GUI jobs must belong to the benchmark issuer.
                if not cli and user_name != benchmark.get("issuer"):
                    logger.warning("Conflicting job owner for job %d",
                                   job["jobId"])

                    continue

                if user_name not in owner_cache:
                    owner_cache[user_name] = resolve_user(user_name)

                user_identity = owner_cache[user_name]

                if user_identity is None:
                    logger.warning("Could not resolve owner of job %d",
                                   job["jobId"])

                    continue

                owner = (user_identity["uidnumber"],
                         user_identity["gidnumber"])

                directories = _get_directories(benchmark, user_identity)

                if not cli and directories is None:
                    continue

                _collect_optional_artifacts(job,
                                            directories,
                                            info,
                                            cli,
                                            changed,
                                            finalized,
                                            identity,
                                            owner=owner)

            except Exception:
                logger.warning(
                    "Could not collect optional artifacts for job %d",
                    job["jobId"],
                    exc_info=True)

    for job, observation in pending_finalization:
        try:
            if _publish_finalized(job, observation):
                terminal[job["jobId"]] = observation
            else:
                logger.warning(
                    "Could not publish finalization for job %d; will retry",
                    job["jobId"])

        except Exception:
            logger.exception(
                "Could not publish finalization for job %d; will retry",
                job["jobId"])

    if not allow_finalize or len(terminal) != len(job_ids):
        return terminal

    state = get_benchmark_state([
        observation.info.get("jobState") for observation in terminal.values()
    ])

    if state is None:
        return terminal

    updates = {"state": state, "endTime": get_current_datetime()}

    if cli:
        starts = [
            parse_job_time(o.identity.get("firstSubmitTime"))
            for o in terminal.values()
        ]

        ends = [
            parse_job_time(o.info.get("endTime")) for o in terminal.values()
        ]

        starts = [s for s in starts if s is not None]

        ends = [e for e in ends if e is not None]

        if starts:
            updates["startTime"] = min(starts)

        if ends:
            updates["endTime"] = max(ends)

    if db.updateOne("benchmarks", {
            "runNr": run_nr,
            "state": "running",
            "jobIds": job_ids
    }, {"$set": updates}) is not None:
        logger.debug("Finalized benchmark #%d with state '%s'", run_nr, state)

    return terminal
