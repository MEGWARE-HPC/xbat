#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <locale>
#include <optional>
#include <sstream>
#include <string>
#include <string_view>

namespace LikwidUnits
{

    inline constexpr double mega = 1'000'000.0;

    // Part of the system information hash. Increase whenever benchmarkSystem()
    // changes in a way that makes previously stored benchmarks incomparable, so
    // that all nodes are benchmarked again.
    //   2: canonical units (bytes/s, FLOP/s)
    //   3: DRAM bandwidth with a converging working set on physical cores
    inline constexpr int benchmarkVersion = 3;

    inline constexpr uint64_t gibibyte = 1024ULL * 1024ULL * 1024ULL;

    // Accepted relative error of the DRAM bandwidth caused by cache hits.
    inline constexpr double memoryBenchmarkTolerance = 0.05;

    // Upper bound for the number of likwid-bench runs of the DRAM benchmark.
    inline constexpr int memoryBenchmarkMaxRuns = 4;

    inline constexpr bool endsWith(
        std::string_view value,
        std::string_view suffix)
    {
        return value.size() >= suffix.size() &&
               value.substr(value.size() - suffix.size()) == suffix;
    }

    /**
     * Convert a LIKWID byte metric...
     *
     * Supported target units:
     *   B   - data volume
     *   B/s - bandwidth
     *
     * Returns std::nullopt for unknown units or incompatible dimensions.
     */
    inline constexpr std::optional<double> byteScale(
        std::string_view metric,
        std::string_view target)
    {
        const auto begin = metric.rfind('[');
        const auto end = metric.rfind(']');

        if (begin == std::string_view::npos ||
            end == std::string_view::npos ||
            end <= begin)
        {
            return std::nullopt;
        }

        auto unit = metric.substr(begin + 1, end - begin - 1);

        const bool rate = endsWith(unit, "/s");

        if (target != (rate ? "B/s" : "B"))
            return std::nullopt;

        if (rate)
            unit.remove_suffix(2);

        if (endsWith(unit, "Bytes"))
            unit.remove_suffix(5);
        else if (endsWith(unit, "Byte"))
            unit.remove_suffix(4);
        else if (endsWith(unit, "B"))
            unit.remove_suffix(1);
        else
            return std::nullopt;

        if (unit.empty())
            return 1.0;

        constexpr std::string_view prefixes = "KMGTPEZY";

        const char first = unit.front() == 'k'
                               ? 'K'
                               : unit.front();

        const auto pos = prefixes.find(first);

        if (pos == std::string_view::npos)
            return std::nullopt;

        const bool binary = unit.size() == 2 && unit[1] == 'i';

        if (!binary && unit.size() != 1)
            return std::nullopt;

        double scale = 1.0;

        for (std::size_t n = 0; n <= pos; ++n)
            scale *= binary ? 1024.0 : 1000.0;

        return scale;
    }

    // likwid-bench reports rates in decimal mega units. Parse only the
    // requested output line, and never register a missing or invalid rate.
    inline std::optional<double> parseBenchmarkRate(
        std::string_view output,
        std::string_view label)
    {
        std::istringstream lines{std::string(output)};
        std::string line;
        while (std::getline(lines, line))
        {
            const auto start = line.find_first_not_of(" \t\r");
            if (start == std::string::npos ||
                std::string_view(line).substr(start, label.size()) != label)
                continue;

            std::istringstream number{line.substr(start + label.size())};
            number.imbue(std::locale::classic());
            double value;
            if (!(number >> value))
                return std::nullopt;
            number >> std::ws;
            const double rate = value * mega;
            if (!number.eof() || !std::isfinite(rate) || rate <= 0.0)
                return std::nullopt;
            return rate;
        }
        return std::nullopt;
    }

    // With a stride greater than one only every stride-th hardware thread of
    // the node is used. LIKWID lists the hardware threads of a core next to
    // each other, so a stride of threads-per-core selects one thread per core.
    inline std::string benchmarkWorkgroup(
        uint64_t bytes,
        int threads,
        int stride = 1)
    {
        std::string workgroup = "-W N:" + std::to_string(bytes) +
                                "B:" + std::to_string(threads);
        if (stride > 1)
            workgroup += ":1:" + std::to_string(stride);
        return workgroup;
    }

    /**
     * Working set at which cache hits distort a DRAM bandwidth measurement by
     * at most the given tolerance.
     *
     * At most cacheBytes of a working set W can be served from the caches per
     * sweep, which bounds the overestimation by W / (W - cacheBytes). Solving
     * for the tolerance gives W >= cacheBytes * (1 + tolerance) / tolerance.
     * At least 1 GiB is used. Returns 0 if the cache size is unknown.
     */
    inline uint64_t memoryWorkingSet(
        uint64_t cacheBytes,
        double tolerance = memoryBenchmarkTolerance)
    {
        if (cacheBytes == 0 || !(tolerance > 0.0))
            return 0;

        const double size =
            static_cast<double>(cacheBytes) * (1.0 + tolerance) / tolerance;

        if (!std::isfinite(size) || size >= 9.0e18)
            return 0;

        return std::max(static_cast<uint64_t>(std::ceil(size)), gibibyte);
    }

    struct MemoryBandwidth
    {
        std::optional<double> rate; // bytes/s
        uint64_t workingSet = 0;    // bytes
        bool converged = false;
    };

    /**
     * Measure the DRAM bandwidth with a growing working set.
     *
     * The working set is doubled until two consecutive results differ by at
     * most the tolerance. This guards against a cache size that is larger than
     * the topology reports. The sweep ends early when the limit or the maximum
     * number of runs is reached; the result of the largest working set is
     * returned.
     *
     * @param measure callable (uint64_t bytes) -> std::optional<double>
     */
    template <typename Measure>
    MemoryBandwidth sweepMemoryBandwidth(
        uint64_t start,
        uint64_t limit,
        Measure &&measure,
        double tolerance = memoryBenchmarkTolerance,
        int maxRuns = memoryBenchmarkMaxRuns)
    {
        MemoryBandwidth result;

        if (start == 0 || limit == 0)
            return result;

        uint64_t size = std::min(start, limit);

        for (int run = 0; run < maxRuns; ++run)
        {
            const std::optional<double> rate = measure(size);
            if (!rate)
                break;

            const bool converged =
                result.rate &&
                std::abs(*result.rate - *rate) <= tolerance * *result.rate;

            result.rate = rate;
            result.workingSet = size;

            if (converged)
            {
                result.converged = true;
                break;
            }

            if (size > limit / 2)
                break;
            size *= 2;
        }

        return result;
    }

} // namespace LikwidUnits