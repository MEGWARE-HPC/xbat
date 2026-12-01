import unittest

from backend.node_benchmarks import (
    BENCHMARK_VERSION,
    LEGACY_BENCHMARK_VERSION,
    needs_node_benchmark,
    normalize_node_benchmarks,
)

from shared.size import (
    byte_volume_factor,
    select_byte_unit,
)


class SelectByteUnitTests(unittest.TestCase):

    def test_si_prefix_boundaries(self):
        self.assertEqual(select_byte_unit(999, system="si"), ("B", 1))

        self.assertEqual(select_byte_unit(1000, system="si"), ("kB", 1000))

        self.assertEqual(
            select_byte_unit(1_000_000_000, system="si", per_second=True),
            ("GB/s", 1_000_000_000))

    def test_iec_prefix_boundaries(self):
        self.assertEqual(select_byte_unit(1023, system="iec"), ("B", 1))

        self.assertEqual(select_byte_unit(1024, system="iec"), ("KiB", 1024))

        self.assertEqual(select_byte_unit(1024**3, system="iec"),
                         ("GiB", 1024**3))

    def test_negative_values(self):
        self.assertEqual(select_byte_unit(-1_000_000, system="si"),
                         ("MB", 1_000_000))


class ByteVolumeFactorTests(unittest.TestCase):

    def test_si_and_iec_are_distinct(self):
        self.assertEqual(byte_volume_factor("GB"), 1_000_000_000)

        self.assertEqual(byte_volume_factor("GiB"), 1_073_741_824)

        self.assertNotEqual(byte_volume_factor("GB"),
                            byte_volume_factor("GiB"))

    def test_base_units_and_unknown_units(self):
        self.assertEqual(byte_volume_factor("B"), 1)
        self.assertEqual(byte_volume_factor("bytes"), 1)

        self.assertIsNone(byte_volume_factor("GB/s"))
        self.assertIsNone(byte_volume_factor("unknown"))


class LegacyNodeBenchmarkTests(unittest.TestCase):

    def _legacy_node(self):
        return {
            "hash": "node-hash",
            "benchmarkVersion": LEGACY_BENCHMARK_VERSION,
            "benchmarks": {
                "bandwidth_l1": 1_048_576,
                "bandwidth_l2": 2_097_152,
                "bandwidth_l3": 3_145_728,
                "bandwidth_mem": 4_194_304,
                "peakflops": 123.0,
                "peakflops_sp": 456.0,
            },
        }

    def test_legacy_bandwidth_normalization(self):
        node = self._legacy_node()

        normalized = normalize_node_benchmarks(node)

        self.assertAlmostEqual(normalized["benchmarks"]["bandwidth_l1"],
                               1_000_000)

        self.assertAlmostEqual(normalized["benchmarks"]["bandwidth_mem"],
                               4_000_000)

        # FLOPS must remain unchanged.
        self.assertEqual(normalized["benchmarks"]["peakflops"], 123.0)

    def test_normalization_does_not_mutate_database_data(self):
        node = self._legacy_node()

        original = dict(node["benchmarks"])

        first = normalize_node_benchmarks(node)
        second = normalize_node_benchmarks(node)

        # Original MongoDB document must remain unchanged.
        self.assertEqual(node["benchmarks"], original)

        # Repeated API reads must produce the same result.
        self.assertEqual(first["benchmarks"], second["benchmarks"])

        self.assertAlmostEqual(first["benchmarks"]["bandwidth_l1"], 1_000_000)

    def test_missing_version_is_legacy(self):
        node = self._legacy_node()
        node.pop("benchmarkVersion")

        normalized = normalize_node_benchmarks(node)

        self.assertAlmostEqual(normalized["benchmarks"]["bandwidth_l1"],
                               1_000_000)

    def test_current_version_is_not_rescaled(self):
        node = self._legacy_node()
        node["benchmarkVersion"] = BENCHMARK_VERSION

        normalized = normalize_node_benchmarks(node)

        self.assertEqual(normalized["benchmarks"], node["benchmarks"])

    def test_rebenchmark_decision(self):
        node = self._legacy_node()

        # Old daemon + complete old benchmarks:
        self.assertFalse(needs_node_benchmark(node, LEGACY_BENCHMARK_VERSION))

        # New daemon + old benchmark format:
        self.assertTrue(needs_node_benchmark(node, BENCHMARK_VERSION))

        # New daemon + new benchmark format:
        node["benchmarkVersion"] = BENCHMARK_VERSION

        self.assertFalse(needs_node_benchmark(node, BENCHMARK_VERSION))

    def test_incomplete_benchmark_requires_remeasurement(self):
        node = {
            "benchmarkVersion": BENCHMARK_VERSION,
            "benchmarks": {
                "bandwidth_mem": 1.0,
                "peakflops": 2.0,
            },
        }

        self.assertTrue(needs_node_benchmark(node, BENCHMARK_VERSION))


if __name__ == "__main__":
    unittest.main()
