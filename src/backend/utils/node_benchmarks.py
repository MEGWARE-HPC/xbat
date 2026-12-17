import math

# Only assigned to invalid stored versions; missing versions are legacy.
UNKNOWN_BENCHMARK_VERSION = 0
LEGACY_BENCHMARK_VERSION = 1
# First version that stores bandwidths in canonical units (bytes/s). Later
# versions only change how the benchmarks are measured (see benchmarkVersion
# in xbatd's LikwidUnits.hpp), not the stored format.
CANONICAL_BENCHMARK_VERSION = 2

LEGACY_BANDWIDTH_FACTOR = 1_000_000 / 2**20

BANDWIDTH_BENCHMARKS = (
    "bandwidth_l1",
    "bandwidth_l2",
    "bandwidth_l3",
    "bandwidth_mem",
)

REQUIRED_BENCHMARKS = ("bandwidth_mem", "peakflops", "peakflops_sp")


def _valid_rate(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False

    try:
        return math.isfinite(value) and value > 0
    except OverflowError:
        return False


def has_valid_benchmarks(benchmarks):
    """The required rates must be finite, positive numeric values."""
    return isinstance(benchmarks, dict) and all(
        _valid_rate(benchmarks.get(key)) for key in REQUIRED_BENCHMARKS)


def normalize_node_benchmarks(node):
    """Build an API view from a raw MongoDB node document, exactly once.

    benchmarkVersion describes the stored format, not the returned view.
    Never persist this view or feed it back into this conversion. Repeated
    reads of the raw document are non-mutating and give the same result.
    """
    # Documents without a version were written by xbatd before the benchmark
    # format was versioned (binary MiB/s bandwidths).
    version = node.get("benchmarkVersion", LEGACY_BENCHMARK_VERSION)

    if type(version) is not int or version < 0:
        version = UNKNOWN_BENCHMARK_VERSION

    result = {**node, "benchmarkVersion": version}
    benchmarks = node.get("benchmarks")

    if not isinstance(benchmarks, dict):
        if "benchmarks" in node:
            result["benchmarks"] = {}
        return result

    normalized = {
        key: value
        for key, value in benchmarks.items() if _valid_rate(value)
    }

    if version == LEGACY_BENCHMARK_VERSION:
        for key in BANDWIDTH_BENCHMARKS:
            if key in normalized:
                normalized[key] *= LEGACY_BANDWIDTH_FACTOR

    elif version < CANONICAL_BENCHMARK_VERSION:
        # No guessing of bandwidth units for unknown formats.
        for key in BANDWIDTH_BENCHMARKS:
            normalized.pop(key, None)

    result["benchmarks"] = normalized

    return result
