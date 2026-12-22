/**
 * @file ClickHouseWriter.hpp
 * @brief ClickHouse database writer for schema-aware measurement data
 *
 * Handles all ClickHouse operations using SQL VALUES syntax
 * for measurement data insertion.
 ***********************************************/

#pragma once

#include <string>
#include <vector>
#include <map>
#include <variant>
#include <sstream>
#include <type_traits>
#include <chrono>
#include <cstdio>
#include <ctime>
#include <iomanip>
#include <limits>
#include <stdexcept>

#include "CQueue.hpp"
#include "definitions.hpp"
#include "external/clickhouse-cpp/clickhouse/client.h"

/**
 * @brief ClickHouse database writer class
 *
 * Provides functionality to write measurement data from schema-aware queues
 * to ClickHouse database using SQL text format for async inserts.
 */
class ClickHouseWriter
{
public:
    /**
     * @brief Main database writer function
     *
     * Continuously reads measurement data from the schema queue every 10 seconds
     * and inserts it immediately into ClickHouse tables using SQL text format.
     *
     * @param dataQueue Schema-aware queue with results
     * @param config Configuration map containing database connection parameters
     */
    static void writeToDb(CQueue &dataQueue, config_map &config);

private:
    /**
     * @brief Templated function to insert any measurement type using SQL text format.
     *
     * Async insertion require SQL text format and are not compatible with ClickHouse's block/column approach.
     *
     * @param client ClickHouse client connection
     * @param measurements Vector of measurements of any type
     * @param jobId Job identifier
     * @param hostname Node hostname
     */
    template <typename T>
    static void insertMeasurements(clickhouse::Client &client,
                                   const std::vector<T> &measurements,
                                   uint32_t jobId,
                                   const std::string &hostname)
    {
        if (measurements.empty())
            return;

        // Group by table name
        std::map<std::string, std::vector<std::string>> table_values;

        for (const auto &m : measurements)
        {
            const std::string ts = formatTimestamp(m.ts);

            std::ostringstream value;
            // preserve round-trip precision for floating-point measurements.
            value << std::setprecision(std::numeric_limits<double>::max_digits10);
            value << "(";

            // Common fields for all measurement types
            value << jobId << ",'" << escapeString(hostname) << "','" << escapeString(m.level) << "'";

            // Type-specific fields
            if constexpr (std::is_same_v<T, CQueue::BasicMeasurement<int64_t>> ||
                          std::is_same_v<T, CQueue::BasicMeasurement<double>>)
            {
                // Basic measurements: (job_id, node, level, value, ts)
                value << "," << m.value << "," << ts;
            }
            else if constexpr (std::is_same_v<T, CQueue::DeviceMeasurement<int64_t>> ||
                               std::is_same_v<T, CQueue::DeviceMeasurement<double>>)
            {
                // Device measurements: (job_id, node, level, device, value, ts)
                value << ",'" << escapeString(m.device) << "'," << m.value << "," << ts;
            }
            else if constexpr (std::is_same_v<T, CQueue::TopologyMeasurement<int64_t>> ||
                               std::is_same_v<T, CQueue::TopologyMeasurement<double>>)
            {
                // Topology measurements: (job_id, node, level, thread, core, numa, socket, value, ts)
                value << "," << m.thread << "," << m.core << "," << m.numa << "," << m.socket
                      << "," << m.value << "," << ts;
            }

            value << ")";
            table_values[m.measurement].push_back(value.str());
        }

        // Execute inserts for each table
        for (const auto &[tableName, values] : table_values)
        {
            if (!isValidIdentifier(tableName))
                continue;
            std::ostringstream query;
            query << "INSERT INTO " << tableName << " VALUES ";
            for (size_t i = 0; i < values.size(); ++i)
            {
                if (i > 0)
                    query << ",";
                query << values[i];
            }

            executeQuery(client, query.str());
        }
    }
    /**
     * @brief Format a timestamp as quoted UTC date and time with milliseconds ('YYYY-MM-DD hh:mm:ss.mmm')
     *
     * A number is ambiguous: ClickHouse before 26.8 reads an integer as milliseconds (the precision of the
     * column), later versions read it as seconds. The textual form is read identically by all versions.
     * All timestamp columns are defined as DateTime64(3, 'UTC').
     */
    static std::string formatTimestamp(
        const std::chrono::time_point<std::chrono::system_clock> &ts)
    {

        const auto millis =
            std::chrono::floor<std::chrono::milliseconds>(
                ts.time_since_epoch());

        const auto seconds =
            std::chrono::floor<std::chrono::seconds>(millis);

        const auto subsecond_ms =
            std::chrono::duration_cast<std::chrono::milliseconds>(
                millis - seconds)
                .count();

        const std::time_t unix_seconds =
            static_cast<std::time_t>(seconds.count());

        std::tm utc{};

        if (::gmtime_r(&unix_seconds, &utc) == nullptr)
        {
            throw std::runtime_error("Failed to convert timestamp to UTC");
        }

        char buffer[32];

        const int written = std::snprintf(
            buffer,
            sizeof(buffer),
            "'%04d-%02d-%02d %02d:%02d:%02d.%03d'",
            utc.tm_year + 1900,
            utc.tm_mon + 1,
            utc.tm_mday,
            utc.tm_hour,
            utc.tm_min,
            utc.tm_sec,
            static_cast<int>(subsecond_ms));

        if (written < 0 ||
            static_cast<std::size_t>(written) >= sizeof(buffer))
        {
            throw std::runtime_error("Failed to format timestamp");
        }

        return buffer;
    }

    /**
     * @brief Escape a value for usage within a quoted SQL string
     */
    static std::string escapeString(const std::string &input)
    {
        std::string output;
        output.reserve(input.size());
        for (const char c : input)
        {
            if (c == '\\' || c == '\'')
                output.push_back('\\');
            output.push_back(c);
        }
        return output;
    }

    /**
     * @brief Check that a table name only consists of alphanumeric characters and underscores
     */
    static bool isValidIdentifier(const std::string &name)
    {
        if (name.empty())
            return false;
        for (const char c : name)
        {
            const bool valid = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_';
            if (!valid)
                return false;
        }
        return true;
    }

    /**
     * @brief Execute SQL query without retry (non-blocking)
     *
     * @param client ClickHouse client connection
     * @param query SQL query to execute
     */
    static void executeQuery(clickhouse::Client &client,
                             const std::string &query);

    /**
     * @brief Send all measurement data to ClickHouse using templated insert
     *
     * @param client ClickHouse client connection
     * @param data Schema entries with all measurement types
     * @param jobId Job identifier
     * @param hostname Node hostname
     */
    static void sendData(clickhouse::Client &client,
                         const CQueue::SchemaEntries &data,
                         uint32_t jobId,
                         const std::string &hostname);

    static constexpr int QUEUE_POLL_INTERVAL = 10; ///< Poll queue every 10 seconds
};
