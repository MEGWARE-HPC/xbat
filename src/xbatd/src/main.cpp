/**
 * @file main.cpp
 * @brief xbatd measurement daemon
 *
 ***********************************************/

#include "main.hpp"

#include <limits.h>
#include <signal.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <boost/exception/diagnostic_information.hpp>
#include <boost/property_tree/ini_parser.hpp>
#include <boost/property_tree/ptree.hpp>
#include <cstdlib>
#include <iostream>
#include <list>
#include <map>
#include <thread>
#include <variant>

#include "CLikwidPerfctr.hpp"
#include "CLogging.hpp"
#include "CQueue.hpp"
#include "ClickHouseWriter.hpp"
#include "CurlClient.hpp"
#include "LikwidUnits.hpp"
#include "external/clipp/include/clipp.h"
#include "external/nlohmann-json/include/nlohmann/json.hpp"
#include "helper.hpp"
#include "threadhelper.hpp"

#define WATCHDOGSLEEP 3
#define JOB_INFO_PATH "/run/xbatd/job"
#define BENCHMARK_STATUS_FILE_PATH "/run/xbatd/benchmarkInProgress"

using namespace std::literals::string_view_literals;

bool daemonMode = false;
std::string outputPath = "";
std::atomic<bool> canceled(false); /**< Daemon receives SIGINT from CTRL+C or SIGTERM from systemctl stop */

std::condition_variable measurementsCanceledCV;
std::mutex measurementsCanceledMutex;

/**
 * @brief Handle caught signal
 *
 * This function is called when either SIGINT or SIGTERM are caught.
 * It will initialize the shutdown of all threads on the first call.
 * The second call forcefully terminates the whole application.
 *
 * @param signal Number of signal
 */
void sigHandler(int signal)
{
    CLogging::log("SignalHandler", CLogging::debug, "Caught signal " + std::to_string(signal));
    if (canceled)
        exit(EXIT_FAILURE);
    canceled = true;
}

statusInfo::~statusInfo()
{
    for (auto i = classList.begin(); i != classList.end(); ++i)
        if (*i != nullptr)
            delete *i;
}

/**
 * @brief Periodically checks and manages all measurement threads.
 *
 * @param statusList List of statusInfo
 */
void watchdog(std::unique_ptr<statusInfo> &statusList)
{
    do
    {
        time_t currentTime = Helper::getSecondsSinceEpoch();
        for (const auto &entry : statusList->classList)
        {
            /* Check whether thread is hung and forcefully terminate it if this is the case.
             * Restart thread on next watchdog execution.
             */
            bool timedOut = (currentTime - entry->getLastHeartbeat() > 2 * entry->getInterval());
            int threadStatus = entry->getThreadStatus();
            // /* Assume that thread is hung if it does not return after grace period of two intervals*/
            if (timedOut && threadStatus == THREAD_RUNNING)
            {
                entry->forceStop();
            }
            else if (threadStatus == THREAD_FORCEFULLY_TERMINATED)
            {
                /* Thread is not running but job has not yet ended.
                 * Only revive forcefully killed threads since it is an accepted behaviour
                 * for a thread to terminate if measurements could not be executed (e.g. certain tool missing on system).
                 */
                entry->startMeasurement();
            }
        }
        sleep(WATCHDOGSLEEP);

    } while (!canceled);
}

int measure(config_map &config, Topology::cpuTopology &topology)
{
    std::unique_ptr<statusInfo> statusList(new statusInfo);

    CQueue dataQueue = CQueue();

    std::thread watchdogThread(&watchdog, std::ref(statusList));
    std::thread writeThread(&ClickHouseWriter::writeToDb, std::ref(dataQueue), std::ref(config));

    ThreadHelper::init(statusList, &dataQueue, config, topology);

    writeThread.join();

    ThreadHelper::stop(statusList);
    watchdogThread.join();

    while (!ThreadHelper::terminated(statusList))
    {
        sleep(1);
    }

    return 0;
}

std::map<std::string, double> benchmarkSystem(Topology::cpuTopology &topology)
{
    std::map<std::string, double> values;
    if (Helper::writeToFile(BENCHMARK_STATUS_FILE_PATH, "") != 0)
        return values;

    auto generateBenchmarkCommand = [](const std::string &benchmark, int threads, uint64_t sizeInBytes, int stride = 1)
    {
        const std::string path = "/usr/local/share/xbatd/bin/likwid-bench";
        return path + " -t " + benchmark + " " + LikwidUnits::benchmarkWorkgroup(sizeInBytes, threads, stride);
    };

    auto benchmarkAvailable = [](std::string &available, std::string benchmark)
    {
        // available benchmarks are suffixed with " -"
        return available.find(benchmark + " -") != std::string::npos;
    };

    std::string available;
    if (Helper::getCommandOutput("/usr/local/share/xbatd/bin/likwid-bench -a", available) != 0)
    {
        Helper::deleteFile(BENCHMARK_STATUS_FILE_PATH);
        return values;
    }

    const uint64_t threadCount = static_cast<uint64_t>(topology.coresPerSocket) *
                                 topology.threadsPerCore * topology.sockets;
    if (threadCount == 0 || threadCount > INT_MAX)
    {
        Helper::deleteFile(BENCHMARK_STATUS_FILE_PATH);
        return values;
    }
    const int threads = static_cast<int>(threadCount);

    std::string output;
    for (auto &benchmark : flopBenchmarks)
    {
        if (topology.l1CacheTotal == 0 || !benchmarkAvailable(available, benchmark))
            continue;
        if (Helper::getCommandOutput(generateBenchmarkCommand(benchmark, threads, topology.l1CacheTotal), output) != 0)
            continue;
        // Store FLOP/s in canonical units.
        if (const auto rate = LikwidUnits::parseBenchmarkRate(output, "MFlops/s:"))
            values[benchmark] = *rate;
    }

    std::vector<std::string> stream = {"l1", "l2", "l3", "mem"};

    for (auto &variant : stream)
    {
        std::string benchmark = "load";
        if (!benchmarkAvailable(available, benchmark))
            continue;
        uint64_t cacheSize = 0;

        if (variant == "l1")
            cacheSize = topology.l1CacheTotal;
        else if (variant == "l2")
            cacheSize = topology.l2CacheTotal;
        else if (variant == "l3")
            cacheSize = topology.l3CacheTotal;
        else if (variant == "mem")
        {
            /* The working set must be far larger than all data caches, otherwise a part of each sweep is served
             * from the caches and the result exceeds the DRAM bandwidth. Start at the size that bounds this error
             * and grow until the result is stable. Use one thread per physical core as SMT threads do not add
             * memory bandwidth. */
            const uint64_t start = LikwidUnits::memoryWorkingSet(topology.cacheTotal);
            const long freePages = sysconf(_SC_AVPHYS_PAGES);
            const long pageSize = sysconf(_SC_PAGESIZE);
            const uint64_t limit = (freePages > 0 && pageSize > 0)
                                       ? static_cast<uint64_t>(freePages) * static_cast<uint64_t>(pageSize) / 2
                                       : 0;
            const int stride = topology.threadsPerCore > 1 ? static_cast<int>(topology.threadsPerCore) : 1;
            const int cores = threads / stride;

            const auto result = LikwidUnits::sweepMemoryBandwidth(
                start, limit,
                [&](uint64_t size) -> std::optional<double>
                {
                    if (Helper::getCommandOutput(generateBenchmarkCommand(benchmark, cores, size, stride), output) != 0)
                        return std::nullopt;
                    return LikwidUnits::parseBenchmarkRate(output, "MByte/s:");
                });

            if (result.rate)
            {
                values["bandwidth_mem"] = *result.rate;
                if (!result.converged)
                    CLogging::log("Benchmark", CLogging::warning,
                                  "DRAM bandwidth did not converge up to a working set of " +
                                      std::to_string(result.workingSet) + " bytes; the result may be too high");
            }
            continue;
        }

        if (cacheSize == 0)
            continue;
        if (Helper::getCommandOutput(generateBenchmarkCommand(benchmark, threads, cacheSize), output) != 0)
            continue;
        // Store bytes/s in canonical units.
        if (const auto rate = LikwidUnits::parseBenchmarkRate(output, "MByte/s:"))
            values["bandwidth_" + variant] = *rate;
    }

    Helper::deleteFile(BENCHMARK_STATUS_FILE_PATH);

    return values;
}

/**
 * @brief xbat daemon.
 *
 * Collects system information and conducts measurements during runtime.
 *
 * @param argc Number of arguments
 * @param argv arguments
 * @return int Exit status
 */
int main(int argc, char *argv[])
{
    bool help = false;
    std::string confPath = "/etc/xbatd/xbatd.conf";
    uint jobId = 0;
    auto cli_help = clipp::option("-h", "--help").set(help) % "Shows this help message";
    auto cli_conf = (clipp::option("-c", "--config") & clipp::value("path", confPath)) % ("Path to configuration file (default " + confPath + ")");
    auto cli_jobId = (clipp::option("-j", "--job") & clipp::value("jobId", jobId)) % ("ID of current job (overwrites /run/xbatd/job for local testing)");
    auto cli = (cli_help, cli_conf, cli_jobId);

    if (!clipp::parse(argc, argv, cli) || help)
    {
        std::cout << "USAGE:\n"
                  << clipp::usage_lines(cli, argv[0]) << "\n\n\n"
                  << "PARAMETERS:\n\n"
                  << clipp::documentation(cli) << std::endl;
        return EXIT_FAILURE;
    }

    struct sigaction sigIntHandler;

    sigIntHandler.sa_handler = sigHandler;
    sigemptyset(&sigIntHandler.sa_mask);
    sigIntHandler.sa_flags = 0;

    sigaction(SIGINT, &sigIntHandler, NULL);  /* for CTRL+C */
    sigaction(SIGTERM, &sigIntHandler, NULL); /* for SIGTERM via systemctl stop */

    /* the configuration contains credentials and must only be accessible by its owner */
    struct stat confStat;
    if (stat(confPath.c_str(), &confStat) == 0 && (confStat.st_mode & (S_IRWXG | S_IRWXO)) != 0) {
        if (chmod(confPath.c_str(), S_IRUSR | S_IWUSR) != 0)
            std::cerr << "Warning: " << confPath << " is accessible by other users and permissions could not be restricted" << std::endl;
    }

    std::string configString;
    if (Helper::readFileToString(confPath, configString) != 0)
    {
        std::cerr << "Failed to read configuration file" << std::endl;
        return EXIT_FAILURE;
    }

    config_map config;
    try
    {
        std::istringstream isConfig(configString);
        boost::property_tree::ptree pt;
        boost::property_tree::ini_parser::read_ini(isConfig, pt);
        config = {
            {"log_level", pt.get<std::string>("general.log_level")},
            {"log_level_file", pt.get<std::string>("general.log_level_file")},
            {"restapi_host", pt.get<std::string>("restapi.host")},
            {"restapi_port", pt.get<uint>("restapi.port")},
            {"restapi_client_id", pt.get<std::string>("restapi.client_id")},
            {"restapi_client_secret", pt.get<std::string>("restapi.client_secret")},
            {"clickhouse_host", pt.get<std::string>("clickhouse.host")},
            {"clickhouse_port", pt.get<uint>("clickhouse.port")},
            {"clickhouse_database", pt.get<std::string>("clickhouse.database")},
            {"clickhouse_user", pt.get<std::string>("clickhouse.user")},
            {"clickhouse_password", pt.get<std::string>("clickhouse.password")},
            {"clickhouse_ssl", pt.get<bool>("clickhouse.ssl", true)}};
    }
    catch (boost::property_tree::ptree_bad_path const &)
    {
        std::cerr << "Invalid configuration at " << confPath << "\n"
                  << boost::current_exception_diagnostic_information();
        return EXIT_FAILURE;
    }

    CLogging::initLogging(config);

    /* read jobId from JOB_INFO_PATH if not provided by cli */
    if (jobId == 0)
    {
        std::string jobIdStr;
        if (Helper::readFileToString(JOB_INFO_PATH, jobIdStr) != 0)
        {
            std::cerr << "Failed to read job ID from file" << std::endl;
            return EXIT_FAILURE;
        }
        jobId = static_cast<uint>(std::stoi(Helper::trimWhitespaces(jobIdStr)));
    }
    config["jobId"] = jobId;

    CLogging logger;

    logger.log(CLogging::debug, "Monitoring for JobID " + std::to_string(jobId));

    /* use short hostname (if available) instead of FQDN as the latter is normally not known to slurm */
    std::string hostname;
    if (Helper::getCommandOutput("hostname -s", hostname) != 0)
    {
        logger.log(CLogging::error, "Failed to get hostname");
        return EXIT_FAILURE;
    }

    hostname = Helper::trimWhitespaces(hostname);
    config["hostname"] = hostname;

    /* gather system info of this node to check whether a identical system was already benchmarked*/
    nlohmann::json systemInfo = Helper::gatherSystemInfo();
    systemInfo["os"]["hostname"] = hostname;
    // Invalidate benchmarks generated with the previous scaling rules.
    systemInfo["benchmarkVersion"] = LikwidUnits::benchmarkVersion;

    /* create copy of systeminfo and remove topology/hostname as it contains volatile information like free memory which
     * interferes with the hash calculation */
    nlohmann::json hashableSystemInfo = systemInfo;
    if (hashableSystemInfo["cpu"].contains("topology"))
        hashableSystemInfo["cpu"].erase("topology");

    if (hashableSystemInfo["os"].contains("hostname"))
        hashableSystemInfo["os"].erase("hostname");

    std::string systeminfoHash = Helper::md5(hashableSystemInfo.dump());
    logger.log(CLogging::debug, "Hash: " + systeminfoHash);

    CurlClient curlClient("https://" + std::get<std::string>(config["restapi_host"]) + ":" +
                              std::to_string(std::get<uint>(config["restapi_port"])),
                          std::get<std::string>(config["restapi_client_id"]), std::get<std::string>(config["restapi_client_secret"]));

    curlClient.login();
    nlohmann::json jobConfig = curlClient.registerJob(jobId, hostname, systeminfoHash);

    logger.log(CLogging::debug, "Job settings: " + jobConfig.dump(4));

    config["interval"] = jobConfig["interval"].get<uint>();
    config["enableMonitoring"] = jobConfig["enableMonitoring"].get<bool>();
    config["enableLikwid"] = jobConfig["enableLikwid"].get<bool>();

    Topology::cpuTopology topology;
    if (Topology::getCpuTopology(topology) != 0)
    {
        curlClient.logout();
        return EXIT_FAILURE;
    }

    if (jobConfig["benchmarkRequired"].get<bool>())
    {
        logger.log(CLogging::info, "Benchmarking system...");

        std::map<std::string, double> benchmarkValues = benchmarkSystem(topology);

        // Preserve usable partial results; the backend retries missing required
        // benchmarks after the existing benchmarking window expires.
        if (!benchmarkValues.count("bandwidth_mem") ||
            !benchmarkValues.count("peakflops") ||
            !benchmarkValues.count("peakflops_sp"))
            logger.log(CLogging::warning, "Incomplete benchmark results; missing benchmarks will be retried");

        for (const auto &v : benchmarkValues)
        {
            systemInfo["benchmarks"][v.first] = v.second;
        }
        const auto registered = curlClient.registerNode(systeminfoHash, systemInfo);
        if (registered.is_object() && registered.contains("hash") && registered["hash"] == systeminfoHash)
            logger.log(CLogging::info, "Node successfully registered");
        else
            logger.log(CLogging::warning, "Node registration failed");
    }

    curlClient.logout();

    if (!std::get<bool>(config["enableMonitoring"]))
    {
        logger.log(CLogging::info, "Monitoring is disabled for this job - returning");
        return EXIT_SUCCESS;
    }

    std::thread measurementThread = std::thread(&measure, std::ref(config), std::ref(topology));
    measurementThread.join();

    return EXIT_SUCCESS;
}
