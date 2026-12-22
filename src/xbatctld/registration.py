import logging
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import timedelta

from shared.mongodb import MongoDB
from shared.date import get_current_datetime
from xbatctld.processing import Observation, process
from xbatctld.slurm import SlurmConnector, LookupStatus, LookupResult, REFRESH_TIMER
from xbatctld.job_states import get_terminal_state, normalize_job_states, parse_job_time
from xbatctld.job_identity import resolve_identity, latest_accounting_record, attempt_changed

logger = logging.getLogger("xbatctld")
db = MongoDB()

PROCESSING_INTERVAL = REFRESH_TIMER
MAX_RECONCILIATION_JOBS = 8
MAX_RETRY_INTERVAL = 300
FINALIZATION_GRACE = timedelta(seconds=15)
MAX_RESULT_AGE = 3 * REFRESH_TIMER
LOOKUP_BATCH_BUDGET = 20  # soft: stop starting controller calls, finish one accounting batch


@dataclass(frozen=True)
class Request:
    key: tuple
    benchmark: dict
    job: dict
    live: bool


@dataclass(frozen=True)
class Result:
    job_document_id: object
    controller: LookupResult | None = None
    accounting: LookupResult | None = None
    controller_at: float | None = None
    accounting_at: float | None = None


@dataclass(frozen=True)
class Batch:
    results: dict
    finished_at: float


def _load_candidates():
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
            "startTime": True
        }))
    if not benchmarks:
        return []
    jobs = db.getMany("jobs", {
        "runNr": {
            "$in": [b["runNr"] for b in benchmarks]
        }
    }, {
        key: True
        for key in ("_id", "runNr", "jobId", "jobInfo", "userJobscriptFile",
                    "processingIdentity", "processingFinalized", "runtime",
                    "runtimeSeconds", "capturetime", "capturetimeSeconds",
                    "captureStart", "captureEnd", "startTime", "endTime")
    })
    by_run = {}
    for job in jobs:
        by_run.setdefault(job["runNr"], {}).setdefault(job["jobId"],
                                                       []).append(job)
    candidates = []
    for benchmark in benchmarks:
        ids = benchmark.get("jobIds") or []
        if not ids or any(
                not isinstance(i, int) or isinstance(i, bool) or i <= 0
                for i in ids):
            continue
        if len(set(ids)) != len(ids):
            logger.warning("Duplicate job IDs in benchmark #%d",
                           benchmark["runNr"])
            continue
        run_jobs = by_run.get(benchmark["runNr"], {})
        if any(len(run_jobs.get(i, [])) != 1 for i in ids):
            continue  # Registration/submission may not yet be complete.
        candidates.append((benchmark, {i: run_jobs[i][0] for i in ids}))
    return candidates


def _terminal_ready(info, now, allow_preempted=False):
    if get_terminal_state(info.get("jobState"), allow_preempted) is None:
        return False
    end = parse_job_time(info.get("endTime"))
    submitted = parse_job_time(info.get("submitTime"))
    start = parse_job_time(info.get("startTime"))
    return (end is not None and submitted is not None and submitted <= end
            and (start is None or start <= end)
            and end <= now - FINALIZATION_GRACE)


def _preempted_ready(info, now):
    """Check whether a preempted attempt is ready for accounting confirmation."""

    return (normalize_job_states(info.get("jobState")) == ["PREEMPTED"]
            and _terminal_ready(info, now, allow_preempted=True))


def _controller_observation(benchmark, job, info, now, history=()):
    identity = resolve_identity(benchmark, job, info, history, controller=True)
    if identity is None:
        return None
    if get_terminal_state(info.get("jobState"),
                          allow_preempted=True) is not None:
        # Do not publish a terminal state before cleanup grace.
        # PREEMPTED requires accounting confirmation after the job
        # leaves the live queue, even if the controller retains its record.
        if not _terminal_ready(info, now):
            return Observation(info, identity, False)
        return Observation(info, identity, True)
    return Observation(info, identity, False)


def _fingerprint(info, identity):
    return (info["jobId"], identity["cluster"], identity["userName"],
            identity["submitTime"], identity["restartCount"],
            parse_job_time(info.get("endTime")),
            tuple(info.get("jobState") or []))


def _run_lookup_batch(slurm, requests, cancelled):
    """Read-only worker; stop issuing controller calls at the soft deadline."""
    started_at = time.monotonic()
    controllers, timestamps, needs_accounting = {}, {}, []
    executed = []
    for request in requests:
        if cancelled.is_set(
        ) or time.monotonic() - started_at >= LOOKUP_BATCH_BUDGET:
            break
        executed.append(request)
        if request.live:
            needs_accounting.append(request.key[1])
            continue
        timestamps[request.key] = time.monotonic()
        try:
            result = slurm.get_job_scontrol(request.key[1])
        except Exception:
            logger.exception("scontrol query failed for job %d",
                             request.key[1])
            result = LookupResult(LookupStatus.UNAVAILABLE)
        logger.debug("scontrol lookup for job %d: %s", request.key[1],
                     result.status.name)
        controllers[request.key] = result
        if result.status is LookupStatus.NOT_FOUND or (
                result.status is LookupStatus.FOUND and
            (_preempted_ready(result.data, get_current_datetime())
             or resolve_identity(
                 request.benchmark, request.job, result.data, controller=True)
             is None)):
            needs_accounting.append(request.key[1])
    accounting = {}
    accounting_at = None
    # Finish one batched accounting call for work already started even if
    # the soft deadline was crossed. Host transport bounds each RPC.
    if needs_accounting and not cancelled.is_set():
        accounting_at = time.monotonic()
        try:
            logger.debug("Accounting fallback for jobs %s", needs_accounting)
            accounting = slurm.get_jobs_sacct(needs_accounting)
        except Exception:
            logger.exception("Accounting batch failed")
        for job_id in needs_accounting:
            accounting.setdefault(job_id,
                                  LookupResult(LookupStatus.UNAVAILABLE))
    results = {
        r.key:
        Result(r.job["_id"], controllers.get(r.key), accounting.get(r.key[1]),
               timestamps.get(r.key),
               accounting_at if r.key[1] in accounting else None)
        for r in executed
    }
    return Batch(results, time.monotonic())


class ProcessingCoordinator:

    def __init__(self, slurm, executor, cancelled):
        self.slurm = slurm
        self.executor = executor
        self.cancelled = cancelled
        self.pending = None
        self.retries = {}
        self.accounting_seen = {}
        self.invalidated = set()
        self.pending_keys = set()
        # Verification phase for multi-job benchmarks. Only retain terminal
        # fingerprints actually persisted after a fresh observation.
        self.closing = {}

    def _retry(self, key, now, failed=True):
        attempts, _ = self.retries.get(key, (0, now))
        attempts = attempts + 1 if failed else 0
        delay = min(PROCESSING_INTERVAL * (2**min(max(attempts - 1, 0), 4)),
                    MAX_RETRY_INTERVAL)
        self.retries[key] = (attempts, now + delay)
        if failed and (attempts == 1 or attempts & (attempts - 1) == 0):
            logger.warning(
                "Could not reconcile job %d of benchmark #%d (attempt %d, retry in %d seconds)",
                key[1], key[0], attempts, delay)

    def _invalidate(self, job):
        key = (job["runNr"], job["jobId"])
        if not job.get("processingFinalized"):
            self.invalidated.discard(key)
            return
        self.invalidated.add(key)
        try:
            updated = db.updateOne("jobs", {
                "_id": job["_id"],
                "runNr": job["runNr"],
                "jobId": job["jobId"]
            }, {"$set": {
                "processingFinalized": False
            }})
            if updated is None:
                return
        except Exception:
            logger.exception("Could not invalidate finalization for job %d",
                             job["jobId"])
            return
        job["processingFinalized"] = False
        self.invalidated.discard(key)

    def _completed_results(self, snapshot, now):
        if self.pending is None or not self.pending.done():
            return {}
        try:
            batch = self.pending.result()
        except Exception:
            logger.exception("Slurm reconciliation worker failed")
            self.pending = None
            for key in self.pending_keys:
                self.accounting_seen.pop(key, None)
                self._retry(key, now)
            self.pending_keys.clear()
            return {}
        if now - batch.finished_at <= MAX_RESULT_AGE and snapshot.observed_at < batch.finished_at:
            return {
            }  # wait for a queue observation newer than the completed batch
        self.pending = None
        self.pending_keys.clear()
        usable = {}
        for key, result in batch.results.items():
            times = [
                t for t in (result.controller_at, result.accounting_at)
                if t is not None
            ]
            # Both absence and accounting evidence must still be fresh.
            if now - min(times or [batch.finished_at]) > MAX_RESULT_AGE:
                self.accounting_seen.pop(key, None)
                self._retry(key, now)
            else:
                usable[key] = result
        return usable

    @staticmethod
    def _history(result):
        if result and result.accounting and result.accounting.status is LookupStatus.FOUND:
            return result.accounting.data
        return []

    def _missing_observation(self, key, benchmark, job, result, now, clock):
        """Evaluate fallback observations against a newer valid queue snapshot."""
        controller = result.controller

        if controller is None:
            # Request was an identity lookup for a live job.
            self.accounting_seen.pop(key, None)
            return None

        history = self._history(result)
        observation = None

        if controller.status is LookupStatus.FOUND:

            observation = _controller_observation(benchmark, job,
                                                  controller.data, now,
                                                  history)
            # Preserve normal controller processing. Only a sufficiently old
            # PREEMPTED observation requires additional terminal confirmation.
            if (observation is None
                    or not _preempted_ready(controller.data, now)):
                self.accounting_seen.pop(key, None)
                self._retry(key, clock, failed=observation is None)
                return observation
        elif controller.status is not LookupStatus.NOT_FOUND:
            # Unavailable or invalid controller responses are not proof
            # that the job has disappeared.
            self.accounting_seen.pop(key, None)
            self._retry(key, clock)
            return None

        # No new terminal evidence is required for an already confirmed attempt
        # when the controller confirms absence and accounting has no usable record.
        if (controller.status is LookupStatus.NOT_FOUND
                and result.accounting is not None and result.accounting.status
                in (LookupStatus.NOT_FOUND, LookupStatus.UNAVAILABLE)
                and key not in self.invalidated
                and job.get("processingFinalized") is True):

            previous = job.get("jobInfo") or {}
            previous_identity = resolve_identity(benchmark, job, previous)

            if previous_identity is not None and _terminal_ready(
                    previous, now, allow_preempted=True):

                self.accounting_seen.pop(key, None)
                self.retries.pop(key, None)

                return Observation(previous, previous_identity, True)

        # Retain the fingerprint of an already finalized attempt to distinguish
        # repeated observations from conflicting accounting evidence.
        previous_fingerprint = None

        if job.get("processingFinalized") is True:
            previous = job.get("jobInfo") or {}
            previous_identity = resolve_identity(benchmark, job, previous)

            if previous_identity is not None:
                previous_fingerprint = _fingerprint(previous,
                                                    previous_identity)

        candidate = latest_accounting_record(history)
        identity = (resolve_identity(benchmark, job, candidate, history)
                    if candidate else None)

        changed_attempt = (identity is not None
                           and attempt_changed(job, identity))

        if identity is None or not _terminal_ready(
                candidate, now, allow_preempted=True):
            self.accounting_seen.pop(key, None)
            self._retry(key, clock)

            # A validated new attempt invalidates the previously finalized
            # attempt even when its terminal state is not yet confirmed.
            if (controller.status is LookupStatus.NOT_FOUND
                    and changed_attempt):
                return Observation(candidate, identity, False)

            # Missing accounting evidence is not a new execution attempt.
            # Keep the existing terminal marker, but require a fresh recheck.
            if (not history and observation is not None
                    and previous_fingerprint == _fingerprint(
                        observation.info, observation.identity)):
                return None

            return observation
        # A retained PREEMPTED controller record may only be finalized
        # when accounting confirms the same execution attempt and state.
        if observation is not None and (not _preempted_ready(candidate, now)
                                        or identity != observation.identity):
            self.accounting_seen.pop(key, None)
            self._retry(key, clock)
            return observation

        fingerprint = _fingerprint(candidate, identity)

        if self.accounting_seen.get(key) == fingerprint:
            self.accounting_seen.pop(key, None)
            self.retries.pop(key, None)

            logger.debug("Confirmed terminal accounting state for job %d",
                         key[1])

            return Observation(candidate, identity, True)

        logger.debug(
            "Waiting for a second terminal accounting observation for job %d",
            key[1])

        self.accounting_seen[key] = fingerprint
        self._retry(key, clock, failed=False)

        # Rechecking an already finalized PREEMPTED attempt must not
        # invalidate its persisted terminal state or restart closing verification.
        if observation is not None and previous_fingerprint == fingerprint:
            return None

        # Persist newly identified attempts and conflicting terminal evidence
        # without bypassing the second accounting confirmation.
        if (controller.status is LookupStatus.NOT_FOUND and
            (changed_attempt or (previous_fingerprint is not None
                                 and previous_fingerprint != fingerprint))):
            return Observation(candidate, identity, False)

        return observation

    def cycle(self):
        candidates = _load_candidates()
        active = {(b["runNr"], i) for b, jobs in candidates for i in jobs}
        active_runs = {b["runNr"] for b, _ in candidates}
        for storage in (self.retries, self.accounting_seen):
            for key in list(storage):
                if key not in active:
                    storage.pop(key)
        for run in list(self.closing):
            if run not in active_runs:
                self.closing.pop(run)
        self.invalidated.intersection_update(active)
        if not candidates:
            if self.pending is not None and self.pending.done():
                self.pending = None
                self.pending_keys.clear()
            return
        snapshot = self.slurm.get_queue_snapshot()
        if snapshot is None:
            self.accounting_seen.clear()
            self.closing.clear()
            logger.warning("Skipping reconciliation: squeue unavailable")
            return
        now = get_current_datetime()
        clock = time.monotonic()
        completed = self._completed_results(snapshot, clock)
        counts = Counter(i for _, jobs in candidates for i in jobs)
        requests = []

        # Share resolved host identities within this cycle only.
        owner_cache = {}

        for benchmark, jobs in candidates:
            run = benchmark["runNr"]
            verification = self.closing.get(run)
            observations, cached, fresh = {}, set(), set()
            interrupted = False
            for job_id, job in jobs.items():
                key = (run, job_id)
                if key in self.invalidated:
                    self._invalidate(job)
                if counts[job_id] != 1 or job_id in snapshot.blocked_ids:
                    self.accounting_seen.pop(key, None)
                    self._invalidate(job)
                    interrupted = True
                    _, due = self.retries.get(key, (0, clock))
                    if clock >= due:
                        self._retry(key, clock)
                    continue
                result = completed.get(key)
                if result and result.job_document_id != job.get("_id"):
                    result = None
                live = snapshot.jobs.get(job_id)
                observation = None
                if live is not None:
                    self.accounting_seen.pop(key, None)
                    observation = _controller_observation(
                        benchmark, job, live, now, self._history(result))
                    if observation is not None:
                        self.retries.pop(key, None)
                    else:
                        self._invalidate(job)
                        interrupted = True
                        if result is not None:
                            self._retry(key, clock)
                else:
                    if result is not None:
                        observation = self._missing_observation(
                            key, benchmark, job, result, now, clock)
                    if result is None:
                        previous = job.get("jobInfo") or {}
                        identity = resolve_identity(benchmark, job, previous)
                        if (key not in self.invalidated
                                and job.get("processingFinalized")
                                and identity is not None and _terminal_ready(
                                    previous, now, allow_preempted=True)):
                            signature = (job["_id"],
                                         _fingerprint(previous, identity))
                            # During closing, cached records are reusable only
                            # after this phase has verified their exact attempt.
                            if verification is None or verification.get(
                                    job_id) == signature:
                                observations[job_id] = Observation(
                                    previous, identity, True)
                                cached.add(job_id)
                                self.retries.pop(key, None)
                                self.accounting_seen.pop(key, None)
                                continue
                if observation is not None:
                    if not observation.finalized:
                        interrupted = True
                        self._invalidate(job)
                    else:
                        fresh.add(job_id)
                    observations[job_id] = observation
                    continue
                _, due = self.retries.setdefault(key, (0, clock))
                if clock >= due:
                    requests.append(
                        (due, Request(key, benchmark, job, live is not None)))
            if interrupted:
                self.closing.pop(run, None)
                verification = None
            all_terminal = len(observations) == len(jobs) and all(
                o.finalized for o in observations.values())
            if all_terminal and cached and verification is None:
                # Start exactly one verification phase. Recheck only previously
                # cached terminal jobs, not newly observed terminal jobs.
                verification = self.closing[run] = {}
            allow_finalize = all_terminal and (
                not cached or (verification is not None and all(
                    verification.get(i) ==
                    (jobs[i]["_id"],
                     _fingerprint(observations[i].info,
                                  observations[i].identity)) for i in cached)))
            if observations:
                try:
                    persisted_terminal = process(benchmark,
                                                 jobs,
                                                 observations,
                                                 allow_finalize=allow_finalize,
                                                 owner_cache=owner_cache)
                    for job_id, observation in persisted_terminal.items():
                        self.slurm.remember_terminal_job(observation.info)
                        if verification is not None and job_id in fresh:
                            verification[job_id] = (jobs[job_id]["_id"],
                                                    _fingerprint(
                                                        observation.info,
                                                        observation.identity))
                except Exception:
                    logger.exception(
                        "Processing of benchmark #%d failed; will retry", run)
        if self.pending is None and requests and not self.cancelled.is_set():
            requests.sort(key=lambda pair: pair[0])
            batch = [r for _, r in requests[:MAX_RECONCILIATION_JOBS]]
            self.pending_keys = {r.key for r in batch}
            self.pending = self.executor.submit(_run_lookup_batch, self.slurm,
                                                batch, self.cancelled)


def registration_handler(cancelled):
    logger.debug("Registration-Thread initialised")
    with ThreadPoolExecutor(max_workers=1,
                            thread_name_prefix="slurm-reconcile") as executor:
        coordinator = ProcessingCoordinator(SlurmConnector(), executor,
                                            cancelled)
        while not cancelled.is_set():
            started = time.monotonic()
            try:
                coordinator.cycle()
            except Exception:
                logger.exception("Error during benchmark processing cycle")
            cancelled.wait(
                max(0, PROCESSING_INTERVAL - (time.monotonic() - started)))
    logger.debug("Registration-Thread shut down")
