#include "LikwidUnits.hpp"

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <iostream>
#include <string>
#include <string_view>

namespace
{

    void expectNear(std::string_view label, double actual, double expected)
    {
        constexpr double epsilon = 1e-9;

        if (std::abs(actual - expected) >
            epsilon * std::max(1.0, std::abs(expected)))
        {
            std::cerr << "FAIL: " << label
                      << ": expected " << expected
                      << ", got " << actual << '\n';
            std::exit(EXIT_FAILURE);
        }
    }

    void expectEqual(
        std::string_view label,
        const std::string &actual,
        const std::string &expected)
    {
        if (actual != expected)
        {
            std::cerr << "FAIL: " << label
                      << ": expected '" << expected
                      << "', got '" << actual << "'\n";
            std::exit(EXIT_FAILURE);
        }
    }

}

int main()
{
    using LikwidUnits::byteScale;

    // 1. LIKWID SI units: base 1000

    expectNear(
        "MBytes/s -> B/s",
        byteScale("Memory bandwidth [MBytes/s]", "B/s"),
        1'000'000.0);

    expectNear(
        "MByte/s -> B/s",
        byteScale("Memory bandwidth [MByte/s]", "B/s"),
        1'000'000.0);

    expectNear(
        "GBytes/s -> B/s",
        byteScale("Memory bandwidth [GBytes/s]", "B/s"),
        1'000'000'000.0);

    expectNear(
        "GBytes -> B",
        byteScale("Memory data volume [GBytes]", "B"),
        1'000'000'000.0);

    expectNear(
        "kB/s -> B/s",
        byteScale("Bandwidth [kB/s]", "B/s"),
        1'000.0);

    // 2. IEC units: base 1024

    expectNear(
        "MiB/s -> B/s",
        byteScale("Bandwidth [MiB/s]", "B/s"),
        1'048'576.0);

    expectNear(
        "GiB -> B",
        byteScale("Data volume [GiB]", "B"),
        1'073'741'824.0);

    // 3. Base units

    expectNear(
        "B/s -> B/s",
        byteScale("Bandwidth [B/s]", "B/s"),
        1.0);

    expectNear(
        "Bytes -> B",
        byteScale("Data volume [Bytes]", "B"),
        1.0);

    // 4. Invalid units and mismatches

    expectNear(
        "rate/volume mismatch",
        byteScale("Bandwidth [MBytes/s]", "B"),
        0.0);

    expectNear(
        "volume/rate mismatch",
        byteScale("Data volume [GBytes]", "B/s"),
        0.0);

    expectNear(
        "unknown unit",
        byteScale("Metric [widgets/s]", "B/s"),
        0.0);

    expectNear(
        "missing unit",
        byteScale("Metric without a unit", "B/s"),
        0.0);

    // 5. Benchmark working-set generation

    expectEqual(
        "64 MiB workgroup",
        LikwidUnits::benchmarkWorkgroup(67'108'864ULL, 16),
        "-W N:67108864B:16");

    expectEqual(
        "Large workgroup",
        LikwidUnits::benchmarkWorkgroup(4'294'967'296ULL, 8),
        "-W N:4294967296B:8");

    // 6. FLOPS conversion remains decimal

    expectNear(
        "MFlops/s multiplier",
        LikwidUnits::kMega,
        1'000'000.0);

    std::cout << "All LIKWID unit tests passed.\n";

    return EXIT_SUCCESS;
}