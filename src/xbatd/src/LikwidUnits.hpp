#pragma once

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

    inline constexpr int benchmarkVersion = 2;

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

    inline std::string benchmarkWorkgroup(
        uint64_t bytes,
        int threads)
    {
        return "-W N:" + std::to_string(bytes) +
               "B:" + std::to_string(threads);
    }

} // namespace LikwidUnits