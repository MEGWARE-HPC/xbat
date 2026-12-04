from datetime import datetime, timedelta, timezone

BENCHMARK_STATE_MAPPING = {
    "COMPLETED": "done",
    "DEADLINE": "deadline",
    "TIMEOUT": "timeout",
    "CANCELLED": "cancelled",
    "FAILED": "failed",
    "BOOT_FAIL": "failed",
    "NODE_FAIL": "failed",
    "OUT_OF_MEMORY": "failed",
    "PREEMPTED": "failed",
}

BENCHMARK_STATE_PRIORITY = {
    "done": 0,
    "deadline": 1,
    "timeout": 2,
    "cancelled": 3,
    "failed": 4,
}

# Allow for differences in timestamp precision and minor clock skew.
CLOCK_SKEW = timedelta(seconds=5)

# CLI registration may occur shortly before or after the job ends.
CLI_REGISTRATION_GRACE = timedelta(seconds=15)


def normalize_job_states(states):
    """
    Normalize Slurm job states while preserving their original meaning.

    Older Slurm versions return a string, whereas newer versions may
    return a list of base states and state flags.
    """

    if isinstance(states, str):
        states = [states]

    if not isinstance(states, (list, tuple)):
        return []

    normalized = []

    for state in states:
        if not isinstance(state, str):
            continue

        state = state.strip().upper()

        # sacct may return "CANCELLED by <uid>".
        if state.startswith("CANCELLED BY "):
            state = "CANCELLED"

        if state and state not in normalized:
            normalized.append(state)

    return normalized


def get_terminal_state(states, allow_preempted=False):
    """
    Return the XBAT benchmark state for a confirmed terminal Slurm state.

    A job with additional state flags is not considered terminal until
    these flags have been cleared.

    PREEMPTED requires additional reconciliation because a preempted
    job may subsequently be requeued.
    """

    states = normalize_job_states(states)

    if len(states) != 1:
        return None

    state = states[0]

    if state == "PREEMPTED" and not allow_preempted:
        return None

    return BENCHMARK_STATE_MAPPING.get(state)


def is_terminal_state(states, allow_preempted=False):
    return get_terminal_state(states,
                              allow_preempted=allow_preempted) is not None


def get_benchmark_state(job_states):
    """
    Return the most critical terminal state of all jobs.

    Return None if at least one job has no confirmed terminal state.
    """

    states = [
        get_terminal_state(state, allow_preempted=True) for state in job_states
    ]

    if not states or any(state is None for state in states):
        return None

    return max(states, key=BENCHMARK_STATE_PRIORITY.__getitem__)


def parse_job_time(value):
    """
    Convert Slurm and MongoDB timestamps to timezone-aware UTC datetimes.

    Missing or invalid timestamps are represented by None.
    """

    if isinstance(value, datetime):
        result = value

    elif isinstance(value, str):
        try:
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None

    else:
        return None

    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)

    return result.astimezone(timezone.utc)


def matches_registered_job(benchmark, job, job_info):
    """
    Check whether a Slurm record belongs to the registered XBAT job.

    Job IDs alone are insufficient because Slurm may reuse them.
    """

    if not job_info:
        return False

    if job_info.get("jobId") != job.get("jobId"):
        return False

    # Accounting records may carry an additional constraint check.
    if job_info.get("_xbat") is False:
        return False

    previous_info = job.get("jobInfo") or {}

    username = job_info.get("userName")
    cluster = job_info.get("cluster")

    if not username or not cluster:
        return False

    expected_user = (previous_info.get("userName") or benchmark.get("issuer"))

    if expected_user and username != expected_user:
        return False

    expected_cluster = previous_info.get("cluster")

    if expected_cluster and cluster != expected_cluster:
        return False

    submit_time = parse_job_time(job_info.get("submitTime"))

    if submit_time is None:
        return False

    previous_submit_time = parse_job_time(previous_info.get("submitTime"))

    # Do not silently associate a different allocation with an
    # already known job identity.
    if (previous_submit_time is not None
            and previous_submit_time != submit_time):
        return False

    benchmark_start = parse_job_time(benchmark.get("startTime"))

    if benchmark_start is None:
        return False

    if benchmark.get("cli"):
        # For an unfinished CLI benchmark, startTime initially
        # contains the registration timestamp.
        start_time = parse_job_time(job_info.get("startTime"))

        end_time = parse_job_time(job_info.get("endTime"))

        if submit_time > benchmark_start + CLOCK_SKEW:
            return False

        if (start_time is None or start_time > benchmark_start + CLOCK_SKEW):
            return False

        if is_terminal_state(job_info.get("jobState"), allow_preempted=True):
            if end_time is None:
                return False

            if (end_time < benchmark_start - CLI_REGISTRATION_GRACE):
                return False

    else:
        # GUI benchmarks are created before their jobs are submitted.
        if submit_time < benchmark_start - CLOCK_SKEW:
            return False

        # The MongoDB job document is created after sbatch returns.
        job_created = parse_job_time(
            getattr(job.get("_id"), "generation_time", None))

        if (job_created is not None
                and submit_time > job_created + CLOCK_SKEW):
            return False

    return True


def select_accounting_record(benchmark, job, records):
    """
    Select the newest unambiguous accounting record for a job.

    Do not accidentally select a previous allocation when the same
    Slurm job ID appears multiple times.
    """

    if not records:
        return None

    timestamps = [
        parse_job_time(record.get("submitTime")) for record in records
    ]

    if any(timestamp is None for timestamp in timestamps):
        return None

    latest_submit = max(timestamps)

    latest_records = [
        record for record, timestamp in zip(records, timestamps)
        if timestamp == latest_submit
    ]

    candidate = latest_records[0]

    # Identical duplicate rows are harmless. Conflicting rows are not.
    if any(record != candidate for record in latest_records):
        return None

    if not matches_registered_job(benchmark, job, candidate):
        return None

    return candidate
