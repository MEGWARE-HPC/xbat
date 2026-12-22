from datetime import timedelta

from xbatctld.job_states import normalize_job_states, parse_job_time, is_terminal_state

CLOCK_SKEW = timedelta(seconds=5)
CLI_REGISTRATION_GRACE = timedelta(seconds=15)
REQUEUE_STATES = {"REQUEUED", "REQUEUE_FED", "REQUEUE_HOLD"}


def restart_count(info):
    value = info.get("_restartCount")
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _valid_text(value):
    return isinstance(value, str) and bool(
        value.strip()) and value not in {"(null)", "Unknown", "N/A", "None"}


def _matches_owner(benchmark, job, info):
    if not info or info.get("jobId") != job.get("jobId"):
        return False
    if info.get("_xbat") is False:
        return False
    if not all(_valid_text(info.get(k)) for k in ("cluster", "userName")):
        return False
    previous = job.get("processingIdentity") or job.get("jobInfo") or {}
    owner = previous.get("userName") or benchmark.get("issuer")
    cluster = previous.get("cluster")
    return (not owner or owner == info["userName"]) and (not cluster or cluster
                                                         == info["cluster"])


def _matches_initial_time(benchmark, job, info):
    registered = parse_job_time(benchmark.get("startTime"))
    submitted = parse_job_time(info.get("submitTime"))
    if registered is None or submitted is None:
        return False
    # Missing constraints are not positive evidence for an unobserved job.
    if info.get("_xbat") is not True:
        return False
    if benchmark.get("cli"):
        if submitted > registered + CLOCK_SKEW:
            return False
        # For a real (not predicted pending) start, validate chronology.
        start = parse_job_time(info.get("startTime"))
        states = normalize_job_states(info.get("jobState"))
        if (start is not None and not set(states).intersection(
            {"PENDING", "CONFIGURING", *REQUEUE_STATES})
                and start < submitted - CLOCK_SKEW):
            return False
        # A terminal record which ended well before registration is not ours.
        if is_terminal_state(info.get("jobState"), allow_preempted=True):
            end = parse_job_time(info.get("endTime"))
            if end is not None and (end < registered - CLI_REGISTRATION_GRACE
                                    or end < submitted - CLOCK_SKEW or
                                    (start is not None
                                     and end < start - CLOCK_SKEW)):
                return False
        # StartTime is not an identity requirement: prolog, pending/requeue
        # and predicted start times can differ from registration time.
        return True
    if submitted < registered - CLOCK_SKEW:
        return False
    created = parse_job_time(getattr(job.get("_id"), "generation_time", None))
    return created is None or submitted <= created + CLOCK_SKEW


def _same_attempt(left, right):
    if parse_job_time(left.get("submitTime")) != parse_job_time(
            right.get("submitTime")):
        return False
    if any(
            left.get(k) != right.get(k)
            for k in ("jobId", "cluster", "userName")):
        return False
    a, b = restart_count(left), restart_count(right)
    return a is None or b is None or a == b


def ordered_accounting_records(records):
    """Reject ambiguous equal-time records; never silently select an old row."""
    if not records:
        return []
    unique = []
    for record in records:
        if parse_job_time(record.get("submitTime")) is None:
            return []
        if record not in unique:
            unique.append(record)
    unique.sort(key=lambda r: (parse_job_time(r["submitTime"]), restart_count(
        r) if restart_count(r) is not None else -1))
    for left, right in zip(unique, unique[1:]):
        if parse_job_time(left["submitTime"]) == parse_job_time(
                right["submitTime"]):
            a, b = restart_count(left), restart_count(right)
            if a is None or b is None or a == b:
                return []
    return unique


def latest_accounting_record(records):
    ordered = ordered_accounting_records(records)
    return ordered[-1] if ordered else None


def _identity(info, first_submit, count):
    return {
        "cluster": info["cluster"],
        "userName": info["userName"],
        "submitTime": parse_job_time(info["submitTime"]).isoformat(),
        "firstSubmitTime": first_submit.isoformat(),
        "restartCount": count,
    }


def resolve_identity(benchmark, job, info, history=(), *, controller=False):
    """Return the accepted execution identity, or None if evidence is insufficient.

    Direct observations of an already known attempt need no accounting RPC.
    A trusted controller can advance an already known identity using a
    monotonic restart counter. Accounting alone requires anchored history.
    This is not a general solution to Slurm job-ID reuse.
    """
    if not _matches_owner(benchmark, job, info):
        return None
    submitted = parse_job_time(info.get("submitTime"))
    if submitted is None:
        return None
    stored = job.get("processingIdentity") or {}
    previous = job.get("jobInfo") or {}
    previous_submit = parse_job_time(
        stored.get("submitTime") or previous.get("submitTime"))
    first_submit = parse_job_time(
        stored.get("firstSubmitTime")) or previous_submit
    previous_count = stored.get("restartCount")
    if not isinstance(previous_count, int) or isinstance(
            previous_count, bool) or previous_count < 0:
        previous_count = None
    current_count = restart_count(info)

    if previous_submit is not None:
        if submitted < previous_submit:
            return None
        if (previous_count is not None and current_count is not None
                and current_count < previous_count):
            return None
        if submitted == previous_submit and (previous_count is None
                                             or current_count is None or
                                             current_count == previous_count):
            return _identity(
                info, first_submit,
                current_count if current_count is not None else previous_count)
        # Normal live requeue does not depend on slurmdbd history. Require
        # both persisted owner/cluster and positive controller constraint.
        # Conflicting supplied history is never ignored.
        if (controller and not history and info.get("_xbat") is True
                and stored.get("cluster") == info["cluster"]
                and stored.get("userName") == info["userName"]
                and previous_count is not None and current_count is not None
                and current_count > previous_count):
            return _identity(info, first_submit, current_count)
    elif _matches_initial_time(benchmark, job, info):
        # If accounting exposes older attempts in the registration window, do
        # not treat a newer execution as initial without checking its history.
        if not history:
            return _identity(info, submitted, current_count)
        earlier = [
            r for r in history
            if parse_job_time(r.get("submitTime")) != submitted
            and _matches_owner(benchmark, job, r) and _matches_initial_time(
                benchmark, job, r) and r.get("cluster") == info["cluster"]
            and r.get("userName") == info["userName"]
        ]
        if not earlier:
            return _identity(info, submitted, current_count)

    ordered = ordered_accounting_records(history)
    if not ordered or not _same_attempt(ordered[-1], info):
        return None
    if previous_submit is not None:
        anchors = [
            i for i, record in enumerate(ordered)
            if parse_job_time(record.get("submitTime")) == previous_submit
            and _matches_owner(benchmark, job, record) and (
                previous_count is None or restart_count(record) is None
                or restart_count(record) == previous_count)
        ]
    else:
        anchors = [
            i for i, record in enumerate(ordered[:-1])
            if _matches_owner(benchmark, job, record)
            and _matches_initial_time(benchmark, job, record)
        ]
    if len(anchors) != 1:
        return None
    chain = ordered[anchors[0]:]
    if len(chain) < 2:
        return None
    if any(not _matches_owner(benchmark, job, r) or r["cluster"] !=
           info["cluster"] or r["userName"] != info["userName"]
           for r in chain):
        return None
    for left, right in zip(chain, chain[1:]):
        end = parse_job_time(left.get("endTime"))
        next_submit = parse_job_time(right["submitTime"])
        if end is None or end > next_submit + CLOCK_SKEW:
            return None
    counts = [restart_count(r) for r in chain]
    if current_count is not None:
        if counts[-1] is not None and counts[-1] != current_count:
            return None
        counts[-1] = current_count
    if previous_count is not None:
        if counts[0] is not None and counts[0] != previous_count:
            return None
        counts[0] = previous_count
    known_counts = [(i, count) for i, count in enumerate(counts)
                    if count is not None]
    if any(b - a != j - i
           for (i, a), (j, b) in zip(known_counts, known_counts[1:])):
        return None
    anchored_counter = (counts[0] is not None and counts[-1] is not None
                        and counts[-1] - counts[0] == len(chain) - 1)
    explicit_requeue = all(
        REQUEUE_STATES.intersection(normalize_job_states(r.get("jobState")))
        for r in chain[:-1])
    if not (anchored_counter or explicit_requeue):
        return None
    return _identity(info, first_submit
                     or parse_job_time(chain[0]["submitTime"]), counts[-1])


def attempt_changed(job, identity):
    old = job.get("processingIdentity") or {}
    old_submit = parse_job_time(
        old.get("submitTime") or (job.get("jobInfo") or {}).get("submitTime"))
    new_submit = parse_job_time(identity.get("submitTime"))
    if old_submit is None:
        return False
    if old_submit != new_submit:
        return True
    a, b = old.get("restartCount"), identity.get("restartCount")
    return a is not None and b is not None and a != b
