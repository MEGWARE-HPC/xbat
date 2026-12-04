import logging
import time

from collections import Counter

from shared.mongodb import MongoDB
from shared.date import get_current_datetime

from xbatctld.processing import process
from xbatctld.slurm import SlurmConnector, REFRESH_TIMER
from xbatctld.job_states import get_terminal_state, matches_registered_job, parse_job_time, select_accounting_record

from datetime import timedelta

db = MongoDB()

logger = logging.getLogger("xbatctld")

PROCESSING_INTERVAL = REFRESH_TIMER

# Limit additional Slurm controller requests per processing cycle.
MAX_RECONCILIATION_JOBS = 8

# Missing or unavailable records are retried with bounded backoff.
MAX_RETRY_INTERVAL = 300

# Allow Slurm epilog execution and output files to settle.
FINALIZATION_GRACE = timedelta(seconds=15)


def _load_candidates():
    """
    Retrieve unfinished benchmarks and their registered jobs.

    MongoDB is the source of truth for deciding which benchmarks
    require processing.
    """

    benchmarks = list(
        db.getMany("benchmarks", {
            "state": "running",
            "jobIds.0": {
                "$exists": True
            }
        }, {
            "_id": False,
            "runNr": True,
            "jobIds": True,
            "cli": True,
            "issuer": True,
            "name": True,
            "startTime": True,
        }))

    if not benchmarks:
        return []

    run_nrs = [benchmark["runNr"] for benchmark in benchmarks]

    jobs_by_run = {}

    jobs = db.getMany("jobs", {"runNr": {
        "$in": run_nrs
    }}, {
        "_id": True,
        "runNr": True,
        "jobId": True,
        "jobInfo": True,
        "userJobscriptFile": True,
        "processingFinalized": True,
    })

    for job in jobs:
        run_jobs = jobs_by_run.setdefault(job["runNr"], {})

        run_jobs.setdefault(job["jobId"], []).append(job)

    candidates = []

    for benchmark in benchmarks:
        run_nr = benchmark["runNr"]
        job_ids = benchmark.get("jobIds") or []

        if not job_ids:
            continue

        if any(not isinstance(job_id, int) or job_id <= 0
               for job_id in job_ids):
            continue

        if len(set(job_ids)) != len(job_ids):
            logger.warning("Duplicate job IDs in benchmark #%d", run_nr)
            continue

        run_jobs = jobs_by_run.get(run_nr, {})

        # CLI registration creates the benchmark before inserting
        # the corresponding job document. Wait until both exist.
        if any(len(run_jobs.get(job_id, [])) != 1 for job_id in job_ids):
            continue

        registered_jobs = {job_id: run_jobs[job_id][0] for job_id in job_ids}

        candidates.append((benchmark, registered_jobs))

    return candidates


def _terminal_ready(job_info, now, allow_preempted=False):
    """
    Check whether terminal state information is sufficiently complete
    for finalization.
    """

    if get_terminal_state(job_info.get("jobState"),
                          allow_preempted=allow_preempted) is None:
        return False

    end_time = parse_job_time(job_info.get("endTime"))

    if end_time is None:
        return False

    return end_time <= now - FINALIZATION_GRACE


def _controller_observation(benchmark, job, job_info, now):
    """
    Evaluate a fresh squeue or scontrol observation.

    Return (job_info, finalized), or None if the observation
    cannot be safely used.
    """

    if not matches_registered_job(benchmark, job, job_info):
        return None

    states = job_info.get("jobState")

    terminal_state = get_terminal_state(states, allow_preempted=True)

    if terminal_state is not None:
        # PREEMPTED requires accounting reconciliation.
        if not _terminal_ready(job_info, now):
            return None

        return job_info, True

    return job_info, False


def _accounting_fingerprint(job_info):
    """
    Identify a terminal accounting observation.

    Two identical observations are required before finalization.
    """

    return (
        job_info.get("jobId"),
        job_info.get("cluster"),
        job_info.get("userName"),
        job_info.get("submitTime"),
        job_info.get("endTime"),
        tuple(job_info.get("jobState") or []),
    )


def _schedule_retry(retries, key, now, failed=True):
    """
    Schedule another reconciliation attempt.

    Temporary failures use exponential backoff.
    Normal state transitions are checked at the regular interval.
    """

    attempts, _ = retries.get(key, (0, now))

    if failed:
        attempts += 1

        delay = min(PROCESSING_INTERVAL * (2**min(attempts - 1, 4)),
                    MAX_RETRY_INTERVAL)

        # Avoid flooding logs with persistent unresolved jobs.
        if (attempts == 1 or attempts & (attempts - 1) == 0):
            logger.warning(
                "Could not reconcile job %d of benchmark #%d "
                "(attempt %d, retry in %d seconds)", key[1], key[0], attempts,
                delay)

    else:
        attempts = 0
        delay = PROCESSING_INTERVAL

    retries[key] = (attempts, now + delay)


def _invalidate_finalization(job):
    """
    Invalidate a previously finalized job if a newer controller
    observation prevents safe finalization.
    """

    if not job.get("processingFinalized"):
        return

    db.updateOne("jobs", {
        "_id": job["_id"],
        "runNr": job["runNr"],
    }, {"$set": {
        "processingFinalized": False
    }})

    job["processingFinalized"] = False


def _process_cycle(slurm, retries, accounting_seen):
    """
    Discover and reconcile unfinished benchmarks once.
    """

    candidates = _load_candidates()

    active_keys = {(benchmark["runNr"], job_id)
                   for benchmark, jobs in candidates
                   for job_id in jobs}

    # Remove retry information for benchmarks which have finished
    # or have been deleted.
    for storage in (retries, accounting_seen):
        for key in list(storage):
            if key not in active_keys:
                del storage[key]

    if not candidates:
        return

    queue_jobs = slurm.get_queue_jobs()

    # A failed queue query is not equivalent to an empty queue.
    if queue_jobs is None:
        accounting_seen.clear()
        logger.warning(
            "Skipping job reconciliation because squeue is unavailable")
        return

    now = get_current_datetime()
    monotonic_now = time.monotonic()

    observations = {benchmark["runNr"]: {} for benchmark, _ in candidates}

    missing_jobs = []

    # The current database model assumes globally unique Slurm job IDs.
    # Do not reconcile ambiguous IDs belonging to different benchmarks.
    job_id_counts = Counter(job_id for _, jobs in candidates
                            for job_id in jobs)

    for benchmark, jobs in candidates:
        run_nr = benchmark["runNr"]

        for job_id, job in jobs.items():
            key = (run_nr, job_id)

            if job_id_counts[job_id] != 1:
                continue

            # First priority: a fresh queue observation.
            if job_id in queue_jobs:
                accounting_seen.pop(key, None)

                job_info = queue_jobs[job_id]

                observation = _controller_observation(benchmark, job, job_info,
                                                      now)

                if observation is not None:
                    observations[run_nr][job_id] = observation
                    retries.pop(key, None)

                else:
                    _invalidate_finalization(job)

                    if not matches_registered_job(benchmark, job, job_info):
                        _, next_retry = retries.get(key, (0, monotonic_now))

                        if monotonic_now >= next_retry:
                            _schedule_retry(retries, key, monotonic_now)

                continue

            # A previously confirmed terminal job does not require
            # repeated accounting queries while other benchmark jobs
            # are still running.
            previous_info = job.get("jobInfo") or {}

            if (job.get("processingFinalized")
                    and matches_registered_job(benchmark, job, previous_info)
                    and _terminal_ready(
                        previous_info, now, allow_preempted=True)):
                observations[run_nr][job_id] = (previous_info, True)

                retries.pop(key, None)
                accounting_seen.pop(key, None)
                continue

            attempts, next_retry = retries.setdefault(key, (0, monotonic_now))

            if monotonic_now >= next_retry:
                missing_jobs.append((next_retry, benchmark, job))

    # Process overdue requests first so that a continuous stream of
    # new jobs does not starve older unresolved jobs.
    missing_jobs.sort(key=lambda item: item[0])

    missing_jobs = missing_jobs[:MAX_RECONCILIATION_JOBS]

    accounting_candidates = []

    # Second priority: direct controller lookup.
    for _, benchmark, job in missing_jobs:
        run_nr = benchmark["runNr"]
        job_id = job["jobId"]
        key = (run_nr, job_id)

        job_info = slurm.get_job_scontrol(job_id)

        if job_info is None:
            accounting_candidates.append((benchmark, job))
            continue

        # A controller record exists. Do not use potentially older
        # accounting records instead of this controller observation.
        accounting_seen.pop(key, None)

        observation = _controller_observation(benchmark, job, job_info, now)

        if observation is not None:
            observations[run_nr][job_id] = observation

            _schedule_retry(retries, key, monotonic_now, failed=False)

        else:
            _invalidate_finalization(job)

            _schedule_retry(
                retries,
                key,
                monotonic_now,
                failed=not matches_registered_job(benchmark, job, job_info))

    # Third priority: one batched accounting query.
    if accounting_candidates:
        accounting_records = slurm.get_jobs_sacct(
            [job["jobId"] for _, job in accounting_candidates])

        for benchmark, job in accounting_candidates:
            run_nr = benchmark["runNr"]
            job_id = job["jobId"]
            key = (run_nr, job_id)

            job_info = select_accounting_record(
                benchmark, job, accounting_records.get(job_id, []))

            if (job_info is None or
                    not _terminal_ready(job_info, now, allow_preempted=True)):
                accounting_seen.pop(key, None)

                _schedule_retry(retries, key, monotonic_now)

                continue

            fingerprint = _accounting_fingerprint(job_info)

            if accounting_seen.get(key) == fingerprint:
                # The same terminal accounting record was observed
                # in two separate reconciliation cycles.
                observations[run_nr][job_id] = (job_info, True)

                accounting_seen.pop(key, None)
                retries.pop(key, None)

            else:
                accounting_seen[key] = fingerprint

                _schedule_retry(retries, key, monotonic_now, failed=False)

    # Persist all available observations.
    for benchmark, jobs in candidates:
        run_nr = benchmark["runNr"]

        benchmark_observations = observations[run_nr]

        if not benchmark_observations:
            continue

        try:
            process(benchmark, jobs, benchmark_observations)

            for job_info, finalized in (benchmark_observations.values()):
                if finalized:
                    slurm.remember_terminal_job(job_info)

        except Exception:
            logger.exception(
                "Processing of benchmark #%d failed; "
                "will retry in the next cycle", run_nr)


def registration_handler(cancelled):
    """
    Periodically discover registered benchmarks and reconcile
    their Slurm job states.
    """

    logger.debug("Registration-Thread initialised")

    slurm = SlurmConnector()

    retries = {}
    accounting_seen = {}

    while not cancelled.is_set():
        try:
            _process_cycle(slurm, retries, accounting_seen)

        except Exception:
            logger.exception("Error during benchmark processing cycle")

        cancelled.wait(PROCESSING_INTERVAL)

    logger.debug("Registration-Thread shut down")
