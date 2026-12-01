from datetime import datetime, timezone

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


def normalize_job_states(states):
    if isinstance(states, str):
        states = [states]
    if not isinstance(states, (list, tuple)):
        return []

    if any(not isinstance(state, str) or not state.strip()
           for state in states):
        return []
    result = []
    for state in states:
        state = state.strip().upper()
        if state.startswith("CANCELLED BY "):
            state = "CANCELLED"
        if state and state not in result:
            result.append(state)
    return result


def get_terminal_state(states, allow_preempted=False):
    states = normalize_job_states(states)
    if len(states) != 1:
        return None
    if states[0] == "PREEMPTED" and not allow_preempted:
        return None
    return BENCHMARK_STATE_MAPPING.get(states[0])


def is_terminal_state(states, allow_preempted=False):
    return get_terminal_state(states, allow_preempted) is not None


def get_benchmark_state(job_states):
    # Call only with independently confirmed terminal observations
    states = [get_terminal_state(s, allow_preempted=True) for s in job_states]
    if not states or any(s is None for s in states):
        return None
    return max(states, key=BENCHMARK_STATE_PRIORITY.__getitem__)


def parse_job_time(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
