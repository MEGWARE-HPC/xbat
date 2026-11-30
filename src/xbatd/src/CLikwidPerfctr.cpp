/**
 * @file CLikwidPerfctr.cpp
 * @brief Class for measurement via LIKWID
 *
 ***********************************************/

#include "CLikwidPerfctr.hpp"
#include "LikwidUnits.hpp"

#include <likwid.h>
#include <math.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <iostream>
#include <numeric>
#include <regex>
#include <thread>
#include <utility>

#include "external/nlohmann-json/include/nlohmann/json.hpp"

namespace
{

    std::string normalizeMetricName(std::string name)
    {
        const auto pos = name.find_first_of("[(");
        if (pos != std::string::npos)
            name.resize(pos);

        return Helper::trimWhitespaces(name);
    }

} // namespace

/**
 * @brief Construct a new CLikwidPerfctr::CLikwidPerfctr object and initialize
 * parameters
 *
 * @param dataQueue Pointer to queue for data
 * @param timestamp Starting timestamp
 * @param interval Interval duration in seconds
 */
CLikwidPerfctr::CLikwidPerfctr(
    CQueue *dataQueue,
    std::chrono::time_point<std::chrono::system_clock> startTime,
    uint64_t interval, const Topology::cpuTopology &topology)
{
    this->dataQueue = dataQueue;
    this->interval = interval;
    this->topology = topology;
    intervalStart = startTime;
    moduleName = "LIKWID";
    launchMutex.unlock();
}

/**
 * @brief Destroy the CLikwidPerfctr::CLikwidPerfctr object but only after
 * measurement is completed
 *
 * TODO improve termination behaviour in respect to LIKWID!
 */
CLikwidPerfctr::~CLikwidPerfctr(void)
{
    /* Destruct only if measure() already returned */
    cleanUpMutex.lock();
    cleanUpMutex.unlock();
}

/**
 * @brief Measure via LIKWID
 *
 * Overwrite measure() of the base class, collect the usage data based on the
 * LIKWID sets during the interval and push it to the data queue.
 *
 * @return 0 Success
 * @return 1 Error
 */
int CLikwidPerfctr::measure()
{
    logger.setModule(moduleName);
    // TODO check for failure
    parseMetrics();

    if (prepareMeasurements() != 0)
        return 1;

    while (!terminate)
    {
        synchronizeMeasurement();

        if (terminate)
        {
            perfmon_finalize();
            return 0;
        }

        if (measureSets() != 0)
            return 1;

        intervalCleanup();
    }
    return 0;
}

void CLikwidPerfctr::AddHPMThread(int cpu)
{
    if (HPMaddThread(cpu) != 0)
        CLogging::log("LIKWID", CLogging::error,
                      "HPMaddThread failed for cpu " + cpu);
}

void CLikwidPerfctr::parseMetrics()
{
    std::string metricStr;
    Helper::readFileToString("/usr/local/share/xbatd/metrics.json", metricStr);

    const auto metricInfo = nlohmann::json::parse(metricStr);

    for (const auto &set : metricInfo.items())
    {
        std::map<std::string, LikwidMetricMeta> metricMapping;

        for (const auto &metric : set.value().items())
        {
            const auto &details = metric.value();

            LikwidMetricMeta meta{"likwid_" + details.value("name", metric.key()),
                                  details.value("scale", 1.0),
                                  details.value("level", std::string{}),
                                  details.value("byteUnit", std::string{})};

            metricMapping.emplace(metric.key(), std::move(meta));
        }

        metrics[set.key()] = std::move(metricMapping);
    }
}

/**
 * @brief Retrieve available sets
 *
 * @param availableGroups Reference to vector to contain all groups upon
 * returning
 * @return 0 Success
 * @return 1 Error
 */
int CLikwidPerfctr::getAvailableGroups(
    std::vector<std::string> &availableGroups)
{
    char **groupList = NULL;
    char **shortInfoList = NULL;
    char **longInfoList = NULL;
    int groupCount;
    if ((groupCount =
             perfmon_getGroups(&groupList, &shortInfoList, &longInfoList)) < 0)
    {
        logger.log(CLogging::error, "Error collecting available LIKWID eventsets");
        return 1;
    }

    for (int i = 0; i < groupCount; i++)
    {
        if (groupList[i])
        {
            availableGroups.push_back(groupList[i]);
        }
    }

    perfmon_returnGroups(groupCount, groupList, shortInfoList, longInfoList);

    return groupCount;
}

/**
 * @brief Carry out measurements via LIKWID-API
 *
 * Retrieves topology information to know which cpu/core/thread to monitor.
 * Registers eventsets after initialization and starts measurements by switching
 * between the different sets and sleeping while measuring.
 *
 * @return 0 Success
 * @return 1 Error
 */
int CLikwidPerfctr::measureSets()
{
    logger.log(CLogging::debug,
               "expected overhead: " + std::to_string(cycleOverhead) +
                   " | timeleft: " + std::to_string(timeLeft));

    /* cancel measurements as soon as they can no longer be conducted within the
     * required timeframe */
    if (cycleOverhead > timeLeft)
        return 1;

    uint64_t predictedAvailableInterval = timeLeft - cycleOverhead;

    int64_t setTime =
        floor((predictedAvailableInterval / gids.size())); /* milliseconds */
    auto start = std::chrono::high_resolution_clock::now();
    if (!gids.size())
    {
        logger.log(CLogging::warning,
                   "No GroupIds available. Stopping measurements");
        perfmon_finalize();
        return 1;
    }

    /* Gather information about the overhead of each run to adjust available time
     * for measurements */
    std::vector<uint64_t> currentCycleOverheads;
    uint64_t overhead;
    // TODO gather multiple times per interval for better distribution on higher
    // sampling rates
    for (size_t i = 0; i < gids.size(); i++)
    {
        if (terminate)
        {
            perfmon_finalize();
            return 0;
        }

        start = std::chrono::high_resolution_clock::now();
        if (perfmon_setupCounters(gids[i]) != 0)
        {
            logger.log(CLogging::error,
                       "Error setting up counter for gid " + gids[i]);
            perfmon_finalize();
            return 1;
        }
        if (perfmon_startCounters() != 0)
        {
            logger.log(CLogging::error, "Error starting counter for gid " + gids[i]);
            perfmon_finalize();
            return 1;
        }
        overhead = std::chrono::duration_cast<std::chrono::microseconds>(
                       std::chrono::high_resolution_clock::now() - start)
                       .count();
        currentCycleOverheads.push_back(overhead);

        sleepMillisecondsAndCheck(setTime);

        start = std::chrono::high_resolution_clock::now();
        if (perfmon_stopCounters() != 0)
        {
            logger.log(CLogging::error, "Error stopping counter for gid " + gids[i]);
            perfmon_finalize();
            return 1;
        }
        overhead = std::chrono::duration_cast<std::chrono::microseconds>(
                       std::chrono::high_resolution_clock::now() - start)
                       .count();
        currentCycleOverheads.push_back(overhead);
    }

    std::vector<int> channelBasedMemorySets = {};
    for (size_t i = 0; i < gids.size(); i++)
    {
        std::string setName = setList[i];
        if (std::regex_match(setName, std::regex("MEM\\d+")))
            channelBasedMemorySets.push_back(i);
    }

    start = std::chrono::high_resolution_clock::now();

    int metricCount;
    size_t cpusCount = cpus.size();
    std::string collection_level = topology.smt ? "thread" : "core";
    for (size_t i = 0; i < gids.size(); i++)
    {
        metricCount = perfmon_getNumberOfMetrics(gids[i]);
        std::string setName = setList[i];

        // for zen3
        bool multiSetMemory =
            Helper::vectorContains(channelBasedMemorySets, static_cast<int>(i));

        // aggregate all channels on first set and skip others
        if (multiSetMemory)
        {
            if (setName != "MEM1")
                continue;
            setName = "MEM";
        }

        for (int k = 0; k < metricCount; k++)
        {
            const char *rawName = perfmon_getMetricName(gids[i], k);
            if (!rawName)
                continue;

            const std::string sourceMetric = rawName;
            const std::string metricName = normalizeMetricName(sourceMetric);

            const auto setIt = metrics.find(setName);
            if (setIt == metrics.end())
                continue;

            const auto metricIt = setIt->second.find(metricName);
            if (metricIt == setIt->second.end())
                continue;

            const auto &meta = metricIt->second;

            const std::string level =
                meta.level.empty() ? collection_level : meta.level;

            auto resolveScale =
                [&](const std::string &name) -> std::optional<double>
            {
                if (meta.canonicalUnit.empty())
                    return meta.scale;

                return LikwidUnits::byteScale(
                    name,
                    meta.canonicalUnit);
            };

            auto warnUnsupported =
                [&](const std::string &group, const std::string &reason)
            {
                const std::string key =
                    group + ":" + metricName + ":" + reason;

                if (unsupportedMetrics.emplace(key).second)
                    logger.log(
                        CLogging::warning,
                        "Skipping LIKWID metric '" +
                            metricName + "' in " + group + ": " + reason);
            };

            // Normalize each source before aggregation.
            std::vector<std::pair<int, double>> sources;

            if (!multiSetMemory)
            {
                const auto scale = resolveScale(sourceMetric);

                if (!scale)
                {
                    warnUnsupported(
                        setName,
                        "cannot convert " +
                            sourceMetric + " to " + meta.canonicalUnit);
                    continue;
                }

                sources.emplace_back(gids[i], *scale);
            }
            else
            {
                bool valid = true;

                for (const auto m : channelBasedMemorySets)
                {
                    const int channelGid = gids[m];

                    if (k >= perfmon_getNumberOfMetrics(channelGid))
                    {
                        warnUnsupported(
                            setList[m],
                            "metric index is unavailable");
                        valid = false;
                        break;
                    }

                    const char *channelRawName =
                        perfmon_getMetricName(channelGid, k);

                    if (!channelRawName ||
                        normalizeMetricName(channelRawName) != metricName)
                    {
                        warnUnsupported(
                            setList[m],
                            "inconsistent channel metric");
                        valid = false;
                        break;
                    }

                    const auto scale = resolveScale(channelRawName);

                    if (!scale)
                    {
                        warnUnsupported(
                            setList[m],
                            "cannot convert " +
                                std::string(channelRawName) +
                                " to " + meta.canonicalUnit);

                        valid = false;
                        break;
                    }

                    sources.emplace_back(channelGid, *scale);
                }

                if (!valid)
                    continue;
            }

            // Preserve the existing topology-level selection.
            for (size_t l = 0; l < cpusCount; l++)
            {
                if (level == "socket" &&
                    (l % topology.coresPerSocket != 0 ||
                     topology.hwThreads[l].thread != 0))
                    continue;

                if (level == "node" && l != 0)
                    break;

                double scaledValue = 0.0;

                for (const auto &[gid, scale] : sources)
                {
                    const double value =
                        perfmon_getLastMetric(gid, k, l);

                    if (std::isfinite(value))
                        scaledValue += value * scale;
                }

                if (!std::isfinite(scaledValue))
                    scaledValue = 0.0;

                dataQueue->push(
                    CQueue::TopologyMeasurement<double>{
                        meta.label,
                        level,
                        topology.hwThreads[l].hwThread,
                        topology.hwThreads[l].core,
                        topology.hwThreads[l].numa,
                        topology.hwThreads[l].socket,
                        scaledValue,
                        intervalEnd});
            }
        }
    }

    overhead = std::chrono::duration_cast<std::chrono::microseconds>(
                   std::chrono::high_resolution_clock::now() - start)
                   .count();
    currentCycleOverheads.push_back(overhead);

    overhead = std::accumulate(currentCycleOverheads.begin(),
                               currentCycleOverheads.end(), 0.0);
    logger.log(CLogging::debug,
               "Current Cycle: " + std::to_string(overhead / 1000) + " (ms)");
    /* account for old overhead when calculating next overhad - current overhead
     * has more weight overhead converted from microseconds to milliseconds
     */
    cycleOverhead = (cycleOverhead + 3 * (overhead / 1000)) / 4;
    logger.log(CLogging::debug,
               "Next Predicted Cycle (ms): " + std::to_string(cycleOverhead));
    return 0;
}

int CLikwidPerfctr::prepareMeasurements()
{
    // perfmon_setVerbosity(3);
    auto start = std::chrono::high_resolution_clock::now();
    if (topology_init() != 0)
    {
        logger.log(CLogging::error, "Error initialising topology");
        return 1;
    }
    // TODO use topology module
    start = std::chrono::high_resolution_clock::now();
    CpuTopology_t topology = get_cpuTopology();
    for (uint32_t i = 0; i < topology->numHWThreads; i++)
    {
        if (topology->threadPool[i].inCpuSet)
        {
            cpus.push_back(topology->threadPool[i].apicId);
        }
    }
    start = std::chrono::high_resolution_clock::now();
    topology_finalize();

    // set direct access mode
    HPMmode(ACCESSMODE_DIRECT);
    if (HPMinit() != 0)
    {
        logger.log(CLogging::error, "Could not initialize HPM module");
        return 1;
    }

    /*
     * USE ONLY WITH ACCESSMODE_DAEMON
     * LIKWIDs overhead increases with large core counts as the single
     * likwid-accessD must switch between all cores to perform the required
     * actions. Therefore cpus.size() likwid-accessDs are created. Adding a new
     * likwid-accessD requires that the calling threads TID is different than the
     * previous ones, therefore each HPMaddThread() must be called from a new
     * thread.
     */
    // std::vector<std::thread> threadHandles;
    // start = std::chrono::high_resolution_clock::now();
    // for (size_t i = 0; i < cpus.size(); i++) {
    //     threadHandles.push_back(std::thread(AddHPMThread, cpus[i]));
    // }

    // for (size_t i = 0; i < threadHandles.size(); i++) {
    //     threadHandles[i].join();
    // }
    // std::cout << "[TIME] HPMaddThreads: " <<
    // std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::high_resolution_clock::now()
    // - start).count() << std::endl;

    start = std::chrono::high_resolution_clock::now();
    if (perfmon_init(cpus.size(), &cpus[0]) != 0)
    {
        logger.log(
            CLogging::error,
            "Error - Failed to initialize performance monitoring.\nThis may happen "
            "due to missing access to MSR files.\nTry 'sudo modprobe msr'");
        return 1;
    }

    std::vector<std::string> availableGroups;
    start = std::chrono::high_resolution_clock::now();
    getAvailableGroups(availableGroups);

    setList = defaultSets;
    std::vector<std::string> tmpSets = defaultSets;
    for (auto set : tmpSets)
    {
        const auto posIt =
            std::find(availableGroups.begin(), availableGroups.end(), set);
        if (posIt == availableGroups.end())
        {
            logger.log(
                CLogging::debug,
                "Set " + set +
                    " is not available! Measurement will proceed without this set");
            setList.erase(std::remove(setList.begin(), setList.end(), set),
                          setList.end());
        }
    }

    if (setList.size() < 1)
    {
        logger.log(CLogging::warning, "No event sets left to measure");
        perfmon_finalize();
        return 1;
    }

    int gid;
    for (size_t i = 0; i < setList.size(); i++)
    {
        start = std::chrono::high_resolution_clock::now();
        gid = perfmon_addEventSet(setList[i].c_str());
        if (gid < 0)
        {
            logger.log(CLogging::error,
                       "Error adding '" + setList[i] + "' to eventset");
            perfmon_finalize();
            return 1;
        }
        gids.push_back(gid);
    }

    return 0;
}
