#ifndef XBAT_LIKWID_UNITS_HPP
#define XBAT_LIKWID_UNITS_HPP

#include <cstdint>
#include <string>
#include <string_view>

namespace LikwidUnits
{
    inline constexpr int kBenchmarkVersion = 2;
    inline constexpr double kMega = 1'000'000;

    // Returns zero for an unknown unit or a rate/volume mismatch.
    inline constexpr double byteScale(std::string_view metric, std::string_view target)
    {
        auto open = metric.rfind('[');
        auto close = metric.rfind(']');
        if (open == std::string_view::npos || close == std::string_view::npos || close <= open)
            return 0;
        auto unit = metric.substr(open + 1, close - open - 1);
        bool rate = unit.size() >= 2 && unit.substr(unit.size() - 2) == "/s";
        if (target != (rate ? "B/s" : "B"))
            return 0;
        if (rate)
            unit.remove_suffix(2);

        std::size_t pos = 0;
        unsigned exponent = 0;
        constexpr std::string_view prefixes = "KMGTPEZY";
        if (!unit.empty())
        {
            auto prefix = prefixes.find(unit.front() == 'k' ? 'K' : unit.front());
            if (prefix != std::string_view::npos)
            {
                exponent = prefix + 1;
                ++pos;
            }
        }

        double base = 1000;
        if (exponent && unit.size() > pos && unit[pos] == 'i')
        {
            base = 1024;
            ++pos;
        }
        auto bytes = unit.substr(pos);
        if (bytes != "B" && bytes != "Byte" && bytes != "Bytes")
            return 0;

        double scale = 1;
        for (unsigned i = 0; i < exponent; ++i)
            scale *= base;
        return scale;
    }

    inline std::string benchmarkWorkgroup(uint64_t sizeInBytes, int threads)
    {
        return "-W N:" + std::to_string(sizeInBytes) + "B:" + std::to_string(threads);
    }
} // namespace LikwidUnits

#endif