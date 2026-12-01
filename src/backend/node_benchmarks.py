LEGACY_BENCHMARK_VERSION = 1
BENCHMARK_VERSION = 2

_LEGACY_BANDWIDTH_FACTOR = 1_000_000 / 2**20
_BANDWIDTH_KEYS = ("bandwidth_l1", "bandwidth_l2", "bandwidth_l3",
                   "bandwidth_mem")


def normalize_node_benchmarks(node):
    """Expose bytes/s for legacy peaks without modifying the stored benchmark."""
    benchmarks = node.get("benchmarks")
    version = node.get("benchmarkVersion", LEGACY_BENCHMARK_VERSION)
    if not benchmarks or version != LEGACY_BENCHMARK_VERSION:
        return node

    normalized = dict(benchmarks)
    for key in _BANDWIDTH_KEYS:
        value = normalized.get(key)
        if isinstance(value, (int, float)):
            normalized[key] = value * _LEGACY_BANDWIDTH_FACTOR
    return {**node, "benchmarks": normalized}


def needs_node_benchmark(node, daemon_version):
    benchmarks = node.get("benchmarks") or {}
    has_required_peaks = all(
        benchmarks.get(key) is not None
        for key in ("bandwidth_mem", "peakflops", "peakflops_sp"))
    stored_version = node.get("benchmarkVersion", LEGACY_BENCHMARK_VERSION)
    return (not has_required_peaks or (daemon_version == BENCHMARK_VERSION
                                       and stored_version < BENCHMARK_VERSION))
