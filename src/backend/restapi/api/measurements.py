import itertools
import math
import csv
import re
import logging
import asyncio
import numpy as np
from io import StringIO
from datetime import datetime
from decimal import Decimal
from flask import request, Response, jsonify
from pathlib import Path
from shared import httpErrors
from shared import clickhouse as cdb
from shared.mongodb import MongoDB
from shared.configuration import get_logger
from shared.date import iso8601_to_datetime
from shared.files import read_file_to_dict
from shared.helpers import dict_get_key
from shared.measurement_units import get_base_values, select_display_unit
from backend.restapi.valkey import Valkey
from backend.utils.legacy_units import get_canonical_nodes, value_expression
from backend.restapi.access_control import check_read_access

clickhouse = cdb.ClickHouse()
mongodb = MongoDB()
valkey = Valkey()

logger = logging.getLogger(get_logger())

METRICS_PATH = Path().absolute() / "restapi" / "metrics.json"
METRICS = read_file_to_dict(METRICS_PATH)
MAX_QUERY_COUNT = 8

LEVEL_MAPPING = {
    "thread": 0,
    "core": 1,
    "numa": 2,
    "socket": 3,
    "device": 4,
    "node": 5,
    "job": 6
}

# Bump whenever the meaning of cached metric responses changes.
METRIC_UNIT_CACHE_VERSION = "likwid-units-v4"

VALID_NODE = re.compile(r"^[A-Za-z0-9._-]{1,255}$")


def get_metric_tables():
    tables = []
    for group in METRICS:
        for metric in METRICS[group]:
            for table in METRICS[group][metric]["metrics"]:
                tables.append(table)
    return list(set(tables))


METRIC_TABLES = get_metric_tables()


def next_lower_aggregate(aggregates, level):
    """
    Highest stored level below the requested one. The stored levels come from
    an unordered query, so the first match would depend on the database.
    """
    lower = [
        aggregate for aggregate in aggregates if aggregate in LEVEL_MAPPING
        and LEVEL_MAPPING[aggregate] < LEVEL_MAPPING[level]
    ]
    return max(lower, key=LEVEL_MAPPING.get) if lower else None


def get_hightest_level(levels):
    maxLevel = max([LEVEL_MAPPING[l] for l in levels])
    return list(LEVEL_MAPPING.keys())[list(
        LEVEL_MAPPING.values()).index(maxLevel)]


def calculate_interval(records):
    if len(records) < 2: return 5.0
    start = records[0]["ts"]
    # Parse timestamps if they're strings (from ClickHouse)
    if isinstance(start, str):
        start = datetime.fromisoformat(start)
    for entry in records:
        ts = entry["ts"]
        if isinstance(ts, str):
            ts = datetime.fromisoformat(ts)
        if ts > start:
            return (ts - start).total_seconds()

    return 5.0


def filter_interval(records, capture_start, capture_end):
    """
    Filters out all records that are not within the specified timestamps.

    :param records: measurement records
    :param capture_start: starting timestamp
    :param capture_end: end timestamp
    :return: filtered list
    """

    if not len(records):
        return []

    filtered = []
    capture_start = capture_start.replace(
        tzinfo=None) if capture_start is not None else None
    capture_end = capture_end.replace(
        tzinfo=None) if capture_end is not None else None

    for entry in records:
        ts = entry["ts"]
        if isinstance(ts, str):
            ts = datetime.fromisoformat(ts)

        if capture_start is not None and ts < capture_start:
            continue
        if capture_end is not None and ts > capture_end:
            continue
        filtered.append(entry)

    if not len(filtered):
        logger.debug("No records left after filtering for capture timeframe")
    return filtered


def aggregate(records, level, type):
    """
    Aggregates all records on the specified level as sum or average.

    :param records: measurement records
    :param level: aggregation level
    :param type: sum or average
    :return: aggregated values
    """

    aggregates = {}
    for entry in records:
        aggregate_by = entry[level] if level in entry else None

        if aggregate_by is None and level != "job": continue

        if aggregate_by is None:
            aggregate_by = "job"

        if not (aggregate_by in aggregates):
            aggregates[aggregate_by] = {}

        ts = entry["ts"].isoformat()

        if not (ts in aggregates[aggregate_by]):
            aggregates[aggregate_by][ts] = []

        if entry["value"] is not None:
            aggregates[aggregate_by][ts].append(entry["value"])

    # calculate averages
    for entry in aggregates:
        for interval in aggregates[entry]:

            # filter zero values to not distort average
            # this is required as LIKWID sometimes reports NaN values on unused (inactive) cores which we substitute with 0
            filtered = [v for v in aggregates[entry][interval] if v != 0]

            data_points = len(filtered)
            value = sum(filtered)

            aggregates[entry][
                interval] = value if type == "sum" or data_points == 0 else value / data_points

    return aggregates


def calculate_statistics(values):
    return {
        "min": float(np.min(values)),
        "max": float(np.max(values)),
        "std": float(np.std(values)),
        "avg": float(np.mean(values)),
        "var": float(np.var(values)),
        "median": float(np.median(values)),
        "sum": float(np.sum(values))
    }


def _getDeciles(values):
    values.sort()
    return list(
        [round(np.percentile(values, dec), 2) for dec in range(0, 101, 10)])


def _create_query(jobId: int,
                  metric_table: str,
                  level: str,
                  filter_level: str,
                  node: str | None = None,
                  type: str = "avg",
                  capture_start=None,
                  capture_end=None,
                  value: str = "value",
                  average_zeros: bool = False) -> str:
    """
    :param value: SQL expression of the measured value, see legacy_units
    :param average_zeros: include zero values in averages
    """

    value_calculation = f"SUM({value})"

    if type == "avg" and average_zeros:
        value_calculation = f"AVG({value})"
    elif type == "avg":
        # filter zero values to not distort average  (e.g. for cpu frequency)
        # this is required as LIKWID sometimes reports NaN values on unused (inactive) cores which we substitute with 0
        value_calculation = f"COALESCE(AVG(CASE WHEN value != 0 THEN {value} END), 0)"

    filters = [f"job_id='{jobId}'", f"level='{filter_level}'"]
    if level != "job" and node:
        filters.append(f"node='{node}'")
    if capture_start:
        filters.append(
            f"ts >= '{capture_start.replace(tzinfo=None).isoformat()}'")
    if capture_end:
        filters.append(
            f"ts <= '{capture_end.replace(tzinfo=None).isoformat()}'")

    columns = [f"{value_calculation} as val", "ts"]
    groups = ["ts"]

    if level != "job":
        columns.insert(0, level)
        groups.insert(0, level)

    query = f"SELECT {', '.join(columns)} FROM {metric_table} WHERE {' and '.join(filters)} GROUP BY {', '.join(groups)} ORDER BY ts"

    return query


def _transform_query_result(result, level):
    values = {}
    for entry in result:
        key = entry[level] if level != "job" else "job"
        if not key in values:
            values[key] = []
        # Normalize to float: ClickHouse may return strings, and UInt64 columns
        # arrive as NUMERIC over the Postgres protocol, i.e. as Decimal
        val = entry["val"]
        if isinstance(val, (str, Decimal)):
            val = float(val)
        values[key].append(val)
    return values


def _sanitize_uid(s):
    return re.sub(r'[\s\[\]/\(\)]', '_', s).lower()


async def calculate_metrics(jobId, group, metric, level, node, deciles):
    """
    Retrieves and calculates metrics based on the provided parameters.

    :param jobId: ID of job
    :param group: group of metric
    :param metric: metric name
    :param level: aggregation level
    :param node: node name
    :param deciles: apply deciles

    :return: list of all measurements for specified metric
    """
    if not jobId or not (group in METRICS) or not (metric in METRICS[group]):
        raise httpErrors.BadRequest()

    # level and node are part of the database query and must be well-formed
    if not (level in LEVEL_MAPPING):
        raise httpErrors.BadRequest("Invalid level")

    if node and not VALID_NODE.match(node):
        raise httpErrors.BadRequest("Invalid node")

    jobId = int(jobId)

    # retrieve capture interval for job
    job = mongodb.getOne("jobs", {"jobId": jobId})

    if job is None:
        raise httpErrors.NotFound()

    capture_start = job["captureStart"] if "captureStart" in job else None
    capture_end = job["captureEnd"] if "captureEnd" in job else None

    # backwards compatibility
    capture_start = iso8601_to_datetime(capture_start) if isinstance(
        capture_start, str) else capture_start
    capture_end = iso8601_to_datetime(capture_end) if isinstance(
        capture_end, str) else capture_end

    metricMeta = METRICS[group][metric]

    traces = []

    # TODO check that requested level is not smaller than minimum level!

    metric_tables = metricMeta["metrics"].keys()

    # LIKWID groups are measured one after another within each interval, so
    # absolute values such as data volumes only cover the group's own time slot.
    # Rates are normalised to that slot and therefore representative for the
    # whole interval. Metrics listed in rateSources are derived from their rate
    # (value = rate * interval) instead of reading the stored absolute value.
    rate_sources = metricMeta.get("rateSources", {})

    # nodes of this job measured by an xbatd that stores canonical units,
    # values of all other nodes are corrected when queried
    node_hashes = [
        info["hash"] for info in (job.get("nodes") or {}).values()
        if isinstance(info, dict) and "hash" in info
    ]
    canonical_nodes = get_canonical_nodes(
        job,
        mongodb.getMany("nodes", {"hash": {
            "$in": node_hashes
        }}) if node_hashes else [])

    queries = []
    # check which aggregation levels are available
    for metric_table in metric_tables:
        source_table = rate_sources.get(metric_table, metric_table)

        parts = [
            f"SELECT DISTINCT level FROM {source_table} WHERE job_id='{jobId}'"
        ]
        if level != "job" and node:
            parts.append(f"AND node='{node}'")
        if capture_start:
            parts.append(
                f"AND ts >= '{capture_start.replace(tzinfo=None).isoformat()}'"
            )
        if capture_end:
            parts.append(
                f"AND ts <= '{capture_end.replace(tzinfo=None).isoformat()}'")
        queries.append(" ".join(parts))

    all_levels = await clickhouse.execute_queries(queries)

    queries = []
    available_metric_tables = []

    # build query based on aggregation levels
    # use separate list for available metric tables to prevent result mismatch on missing tables/entries
    for idx, metric_table in enumerate(metric_tables):
        # TODO check for x validity
        preaggregated_levels = [x["level"] for x in all_levels[idx]]
        if not len(preaggregated_levels):
            continue

        filter_level = level
        if not (level in preaggregated_levels):
            # get next lower preaggregated level
            filter_level = next_lower_aggregate(preaggregated_levels, level)

        aggregation_type = metricMeta[
            "aggregation"] if "aggregation" in metricMeta else "avg"

        source_table = rate_sources.get(metric_table, metric_table)

        queries.append(
            _create_query(jobId, source_table, level, filter_level, node,
                          aggregation_type, capture_start, capture_end,
                          value_expression(source_table, canonical_nodes),
                          metricMeta.get("averageZeros", False)))

        available_metric_tables.append(metric_table)

    if not len(queries):
        logger.debug("Unable to find entries for %s", metric)
        return {"traces": [], "statistics": {}}

    all_records = await clickhouse.execute_queries(queries)

    unit = metricMeta["unit"] if "unit" in metricMeta else ""

    variant_name = job["configuration"]["jobscript"]["variantName"] if not (
        "cli" in job) or not job["cli"] else None

    # calculate metrics
    for idx, metric_table in enumerate(available_metric_tables):

        records = all_records[idx]

        records = filter_interval(records, capture_start, capture_end)

        if not len(records):
            continue

        aggregation_type = metricMeta[
            "aggregation"] if "aggregation" in metricMeta else "avg"

        interval = calculate_interval(records)
        aggregates = _transform_query_result(records, level)

        if metric_table in rate_sources:
            aggregates = {
                key: [value * interval for value in values]
                for key, values in aggregates.items()
            }

        # Parse timestamps if they're strings (from ClickHouse)
        timestamps = []
        for x in records:
            ts = x["ts"]
            if isinstance(ts, str):
                ts = datetime.fromisoformat(ts)
            timestamps.append(ts)
        start = min(timestamps)
        stop = max(timestamps)

        stacked = False
        if "stacked" in metricMeta and metricMeta["stacked"]:
            if "stack_min_level" in metricMeta:
                stacked = LEVEL_MAPPING[level] >= LEVEL_MAPPING[
                    metricMeta["stack_min_level"]]
            else:
                stacked = True

        metricEntry = metricMeta["metrics"][metric_table]

        # Values that are counted once per instance on lower levels may
        # overlap when summed up, e.g. UPI traffic is counted by both the
        # sending and the receiving socket. levelScale corrects the
        # aggregate on the affected levels.
        level_scale = metricEntry.get("levelScale", {}).get(
            level, 1) if isinstance(metricEntry, dict) else 1
        if level_scale != 1:
            aggregates = {
                key: [value * level_scale for value in values]
                for key, values in aggregates.items()
            }

        raw_name = metricEntry["name"] if isinstance(
            metricEntry, dict) and "name" in metricEntry else metricEntry

        description = metricEntry["description"] if isinstance(
            metricEntry, dict) else metricEntry,

        is_deciles = deciles and (level == 'thread' or level == 'core')

        trace_base = {
            "jobId": jobId,
            "group": group,
            "description": description,
            "metric": metric,
            "level": level,
            "node": node,
            "start": start,
            "stop": stop,
            "interval": interval,
            "unit": unit,
            "rawUnit": unit,
            "stacked": False,
            "table": metric_table,
            "variant": variant_name,
            "iteration": job["iteration"],
            "deciles": False
        }

        if is_deciles:
            combined_values = list(zip(*aggregates.values()))
            decile_values = []
            for ts in combined_values:
                decile_values.append(_getDeciles(list(ts)))

            for dec in range(1, 11):
                values = [v[dec] for v in decile_values]

                name = f"Decile {dec} {raw_name}"

                traces.append({
                    **trace_base, "name":
                    name,
                    "rawName":
                    raw_name,
                    "legend_group":
                    name,
                    "values":
                    values,
                    "id":
                    dec,
                    "deciles":
                    True,
                    "uid":
                    _sanitize_uid(
                        f"{trace_base['table']}-{jobId}-{level}-{name}")
                })

        else:
            for key in aggregates.keys():
                values = aggregates[key]

                if not len(values):
                    continue

                name = raw_name
                identifier = key

                if len(aggregates.keys()) > 1:
                    identifier = f"{level[0]}{key}"

                if identifier != key:
                    name = f"{name} {identifier}"

                legend_group = f"{level[0]}{key}"
                if LEVEL_MAPPING[level] >= LEVEL_MAPPING["node"]:
                    legend_group = name

                traces.append({
                    **trace_base, "name":
                    name,
                    "rawName":
                    raw_name,
                    "legend_group":
                    legend_group,
                    "values":
                    values,
                    "stacked":
                    stacked,
                    "id":
                    identifier,
                    "uid":
                    _sanitize_uid(
                        f"{trace_base['table']}-{jobId}-{level}-{name}")
                })

    # Select one display unit for all traces of this metric.
    max_abs = max(
        (abs(value) for trace in traces for value in trace["values"]
         if value is not None and math.isfinite(value)),
        default=0.0,
    )

    display_unit, unit_scale = select_display_unit(
        unit, max_abs, metricMeta.get("displayPrefix", "iec"))

    values_by_metric = {}

    for entry in traces:
        if unit_scale != 1 or display_unit != unit:
            entry["rawValues"] = entry["values"]
            entry["values"] = [
                value / unit_scale for value in entry["rawValues"]
            ]

        entry["unit"] = display_unit
        entry["unitScale"] = unit_scale
        entry["statistics"] = calculate_statistics(entry["values"])
        values_by_metric.setdefault(entry["rawName"],
                                    []).append(entry["values"])

    # calculate statistics across all traces of same type - only used when level < node
    statistics = {}
    for key, values in values_by_metric.items():
        combined = list(zip(*values))
        statistics[key] = {
            "values": {
                "min": [np.min(i) for i in combined],
                "max": [np.max(i) for i in combined],
                "avg": [np.mean(i) for i in combined]
            },
            "general":
            calculate_statistics(list(itertools.chain.from_iterable(values)))
        }

    return {"traces": traces, "statistics": statistics}


async def get_measurements(jobId,
                           group="",
                           metric="",
                           level="",
                           node="",
                           deciles=False):
    """
    Returns calculated metrics based on filters.

    :param jobId: ID of job
    :param group: group of metric
    :param metric: metric name
    :param level: aggregation level
    :param node: node
    """
    check_read_access(jobId)

    valkey_key = f"{METRIC_UNIT_CACHE_VERSION}:{get_request_uri()}"
    cache = valkey.get(valkey_key)

    if cache is not None:
        return cache, 200

    result = await calculate_metrics(jobId, group, metric, level, node,
                                     deciles)

    if result is None: raise httpErrors.NotFound()

    # prevent caching of unfinished jobs
    if jobs_cacheable([jobId]):
        valkey.set(valkey_key, result)

    return result, 200


async def export_json(jobId,
                      group="",
                      metric="",
                      level="",
                      node="",
                      deciles=False):
    check_read_access(jobId)

    result = await calculate_metrics(jobId, group, metric, level, node,
                                     deciles)
    if result is None: raise httpErrors.NotFound()
    json_content = jsonify(result).data
    filename = f"{jobId}_{group}.json"
    return Response(
        json_content,
        mimetype="application/json",
        headers={"Content-disposition": f"attachment; filename={filename}"})


async def export_csv(jobId,
                     group="",
                     metric="",
                     level="",
                     node="",
                     deciles=False):
    check_read_access(jobId)

    if not group and not metric:
        if not level:
            # Temporarily set the level to job, if level is not given either
            level = "job"

        all_csv_content = []
        for group_key in METRICS:
            for metric_key in METRICS[group_key]:
                result = await calculate_metrics(jobId, group_key, metric_key,
                                                 level, node, deciles)
                if result is None or not result["traces"]:
                    continue

                # Include header only for the first metric
                include_header = len(all_csv_content) == 0
                csv_content = generate_csv(result,
                                           include_header=include_header)
                all_csv_content.append(csv_content)

        if not all_csv_content:
            raise httpErrors.NotFound()

        final_csv_content = "\n".join(all_csv_content)
        filename = f"{jobId}_all_metrics_{level}.csv"

    else:
        if not level:
            raise httpErrors.BadRequest(
                "Level is required for single metric export")
        result = await calculate_metrics(jobId, group, metric, level, node,
                                         deciles)
        if result is None: raise httpErrors.NotFound()

        final_csv_content = generate_csv(result)
        filename = f"{jobId}_{group}_{metric}_{level}.csv"

    return Response(
        final_csv_content,
        mimetype="text/csv",
        headers={"Content-disposition": f"attachment; filename={filename}"})


def generate_csv(result, include_header=True):
    output = StringIO()
    try:
        value_key = 'rawValues' if 'rawValues' in result["traces"][
            0] else 'values'
        if value_key not in result["traces"][0]:
            return ""
        fieldnames = ['jobId', 'group', 'metric', 'trace'] + [
            f'interval {i}' for i in range(len(result["traces"][0][value_key]))
        ]
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        if include_header:
            writer.writeheader()
        for item in result["traces"]:
            row_data = {
                'jobId': item['jobId'],
                'group': item['group'],
                'metric': item['metric'],
                'trace': item['name']
            }
            row_data.update({
                f'interval {i}': value
                for i, value in enumerate(item[value_key])
            })
            writer.writerow(row_data)
        csv_content = output.getvalue()
    finally:
        output.close()

    return csv_content


async def _get_statistics_rows(jobId, group="", metric="", level="", node=""):
    """
    Get statistics rows.
    """
    if not jobId:
        raise httpErrors.BadRequest("jobId is required")

    result, _ = await get_measurements(jobId=jobId,
                                       group=group,
                                       metric=metric,
                                       level=level,
                                       node=node,
                                       deciles=False)

    traces = result.get("traces", [])
    if not traces:
        raise httpErrors.NotFound("No statistics data available")

    rows = []
    for trace in traces:
        stats = trace.get("statistics", {})
        rows.append({
            "jobId": trace.get("jobId", ""),
            "group": trace.get("group", ""),
            "metric": trace.get("metric", ""),
            "rawName": trace.get("rawName", ""),
            "unit": trace.get("unit", ""),
            "min": stats.get("min", ""),
            "max": stats.get("max", ""),
            "avg": stats.get("avg", ""),
            "sum": stats.get("sum", ""),
            "median": stats.get("median", ""),
            "std": stats.get("std", ""),
            "var": stats.get("var", "")
        })

    return rows


async def export_statistics(
    jobId,
    group="",
    metric="",
    level="",
    node="",
):
    """
    Export statistics (min, max, avg, sum, median, std, var).
    """
    rows = await _get_statistics_rows(
        jobId=jobId,
        group=group,
        metric=metric,
        level=level,
        node=node,
    )
    return jsonify(rows), 200


async def export_statistics_csv(jobId, group="", metric="", level="", node=""):
    """
    Export statistics (min, max, avg, sum, median, std, var) as CSV.
    """
    rows = await _get_statistics_rows(
        jobId=jobId,
        group=group,
        metric=metric,
        level=level,
        node=node,
    )

    output = StringIO()
    try:
        fieldnames = [
            "jobId", "group", "metric", "rawName", "unit", "min", "max", "avg",
            "sum", "median", "std", "var"
        ]
        writer = csv.DictWriter(
            output,
            fieldnames=fieldnames,
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(rows)

        csv_content = output.getvalue()
    finally:
        output.close()

    level_part = level or "job"
    if group and metric:
        filename = f"{jobId}_{group}_{metric}_{level_part}_statistics.csv"
    else:
        filename = f"{jobId}_all_statistics_{level_part}.csv"

    return Response(
        csv_content,
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


async def calculate_energy(jobId):
    """
    Calculates energy usage metrics for a given job.

    Total energy consumption is an estimate based on the sum of all subsystems excluding core power and the system power itself.
    This is necessary as, depending on the platform, system power does not include certain subsystems like for example GPU.

    :param jobId: ID of job
    """

    check_read_access(jobId)

    result = {}
    energy_metrics = [
        "CPU Power", "Core Power", "DRAM Power", "FPGA Power", "GPU Power",
        "System Power"
    ]

    tasks = [
        calculate_metrics(jobId, "energy", energy_metric, "job", "", False)
        for energy_metric in energy_metrics
    ]
    responses = await asyncio.gather(*tasks, return_exceptions=True)

    for energy_metric, power_json in zip(energy_metrics, responses):
        key = energy_metric.split()[0].lower()
        try:
            if "traces" in power_json and len(power_json["traces"]) > 0:
                interval = power_json["traces"][0]["interval"] / 3600 / 1000
                values = power_json["traces"][0]["values"]
                # float(): cached responses may still hold Decimal values
                energy_usage = round(float(sum(values)) * interval, 3)
            else:
                energy_usage = None

        except Exception as e:
            logger.error(f"Error processing {energy_metric}: {e}")
            energy_usage = None

        result[key] = energy_usage

    return result, 200


def get_request_uri():
    uri = request.path
    if (request.query_string):
        uri += f"?{request.query_string.decode()}"
    return uri


def jobs_cacheable(jobIds):
    cacheable = True
    job_data = mongodb.getMany("jobs", {"jobId": {"$in": jobIds}})

    for job in job_data:
        if not ("jobInfo" in job) or (
                job["jobInfo"] is None) or not ("jobState" in job["jobInfo"]):
            cacheable = False
            break
        state = job["jobInfo"]["jobState"]
        cacheable_job_states = ["FAILED", "COMPLETED", "CANCELLED", "TIMEOUT"]
        if not any(cacheable_state in state
                   for cacheable_state in cacheable_job_states):
            cacheable = False
            break
    return cacheable


async def get_available_metrics(jobId=None, jobIds=None, intersect=False):
    """
    Check all available metrics and nodes by querying each table for a single entry containing the specified jobId.
    Assume homogeneous nodes and thus same metrics available for all of them.
    Use INTERSECT ALL to combine to single query, however this requires checking for the existence of each table first.
    Otherwise INTERSECT ALL will fail if any table is not present.

    :param jobId: ID of job
    :param jobIds: List of job IDs
    """

    # do not cache default metrics to prevent invalid cache entries after update
    if not jobId and not jobIds:
        return METRICS, 200

    check_read_access(jobIds if jobIds else [jobId])

    valkey_key = f"{METRIC_UNIT_CACHE_VERSION}:{get_request_uri()}"
    cache = valkey.get(valkey_key)

    if cache is not None:
        return cache, 200

    jobIds = [int(j) for j in (jobIds if jobIds else [jobId])]

    # prevent caching of unfinished jobs
    cacheable = jobs_cacheable(jobIds)

    available_tables = []

    # check which tables are currently present (may change during runtime as additional may be added)
    res = await clickhouse.execute_query("SHOW TABLES")

    for table in res:
        available_tables.append(table["name"])

    result = []
    for jobId in jobIds:
        job = mongodb.getOne("jobs", {"jobId": jobId})
        raw_cs = job.get("captureStart") if job else None
        raw_ce = job.get("captureEnd") if job else None
        capture_start = iso8601_to_datetime(raw_cs) if isinstance(
            raw_cs, str) else raw_cs
        capture_end = iso8601_to_datetime(raw_ce) if isinstance(
            raw_ce, str) else raw_ce

        tableQueries = []
        # query all present tables that are also part of the metric specification
        for table in METRIC_TABLES:
            if table not in available_tables:
                continue

            time_filters = []
            if capture_start:
                time_filters.append(
                    f"ts >= '{capture_start.replace(tzinfo=None).isoformat()}'"
                )
            if capture_end:
                time_filters.append(
                    f"ts <= '{capture_end.replace(tzinfo=None).isoformat()}'")
            time_clause = (" AND " +
                           " AND ".join(time_filters)) if time_filters else ""

            tableQueries.append(
                f"SELECT DISTINCT '{table}' as table_name, node, level "
                f"FROM {table} "
                f"WHERE job_id='{jobId}'{time_clause}")
        # instead of using single large query split into multiple smaller queries due to problems with clickhouse sometimes only returning partial results for very large queries
        queries = []
        for i in range(0, len(tableQueries), MAX_QUERY_COUNT):
            chunk = tableQueries[i:i + MAX_QUERY_COUNT]
            if len(chunk) == 1:
                queries.append(chunk[0])
            else:
                queries.append(" UNION ALL ".join(chunk))

        logger.debug(f"QUERIES: {queries}")

        jobResult = await clickhouse.execute_queries(queries)

        result.append([x for xs in jobResult for x in xs])

    aggregated = {}

    for idx, tables in enumerate(result):
        available = {}
        nodes = []

        available_job_tables = {}
        # aggregate all tables containing measurements for <jobId>
        for table in tables:
            if not table or not ("table_name" in table): continue
            if table["table_name"] not in available_job_tables:
                available_job_tables[table["table_name"]] = {"levels": []}
            available_job_tables[table["table_name"]]["levels"].append(
                table["level"])
            if table["node"] not in nodes:
                nodes.append(table["node"])

        # create custom metrics.json specific to <jobId>
        for group in METRICS:
            for metricName in METRICS[group]:
                metricInfo = METRICS[group][metricName]
                if not len(metricInfo["metrics"]): continue
                available_metrics = []
                available_levels = []
                for table in metricInfo["metrics"]:
                    if table not in available_job_tables:
                        continue

                    available_metrics.append(table)

                    for level in available_job_tables[table]["levels"]:
                        available_levels.append(level)

                if len(available_metrics):
                    if group not in available:
                        available[group] = {}
                    available_min_level = min(
                        [LEVEL_MAPPING[x] for x in available_levels])
                    available[group][metricName] = {
                        **metricInfo, "metrics": {
                            k: v
                            for k, v in metricInfo["metrics"].items()
                        },
                        "level_min":
                        dict_get_key(LEVEL_MAPPING, available_min_level)
                    }
        job_id = jobIds[idx]
        aggregated[job_id] = ({
            "metrics": available,
            "nodes": nodes,
            "jobId": job_id
        })

    if len(jobIds) == 1:
        response = aggregated[jobIds[0]]
        response["missing"] = [] if response["metrics"] else [jobIds[0]]
        if cacheable:
            valkey.set(valkey_key, response)
        return response, 200

    if not intersect:
        if cacheable:
            valkey.set(valkey_key, aggregated)
        return aggregated, 200

    # skip empty jobs (invalid jobId, no measurements or broken database connection)
    skipped_jobs = [
        x["jobId"] for x in aggregated.values() if not bool(x["metrics"])
    ]

    aggregated_metrics = [
        x["metrics"] for x in aggregated.values()
        if not (x["jobId"] in skipped_jobs)
    ]

    if not len(aggregated_metrics):
        response = {"metrics": {}, "nodes": [], "missing": skipped_jobs}
        if cacheable:
            valkey.set(valkey_key, response)
        return response, 200

    # check that metrics are available in all jobs
    groups = set.intersection(*map(set, [x.keys()
                                         for x in aggregated_metrics]))
    intersected_metrics = dict.fromkeys(groups)

    for group in groups:
        metricSets = set.intersection(
            *map(set, [x[group].keys() for x in aggregated_metrics]))

        intersected_metrics[group] = dict.fromkeys(metricSets)

        # TODO check which metrics/tables are present in all jobs (currently not used)
        for metricSet in metricSets:

            # set common level_min by find highest level_min as upward aggregation is always possible
            level_min = list(
                set([
                    x[group][metricSet]["level_min"]
                    for x in aggregated_metrics
                ]))

            if len(level_min) > 1:
                level_min = get_hightest_level(level_min)
            else:
                level_min = level_min[0]

            if intersected_metrics[group][metricSet] is None:
                intersected_metrics[group][metricSet] = {
                    **aggregated_metrics[0][group][metricSet], "level_min":
                    level_min
                }

    response = {
        "metrics": intersected_metrics,
        "nodes": [],
        "missing": skipped_jobs
    }
    if cacheable:
        valkey.set(valkey_key, response)

    return response, 200


async def get_roofline(jobIds=None):
    """
    Returns Roofline metrics for jobIds

    Each job returns the peak, median, average and total (whole job) of
    operational intensity [FLOPs/byte] and performance [GFLOPS/s] for SP and
    DP, calculated from the FLOP rate and the memory bandwidth on job level.
    performance_per_node is the performance divided by the number of nodes of
    the job, to be compared against the benchmarked peaks of a single node.
    """

    ids_args = request.args.get("jobIds") if jobIds is None else jobIds
    if not ids_args:
        return {"error": "jobIds is required"}, 400
    job_Ids = [
        s.strip()
        for s in (ids_args.split(",")
                  if isinstance(ids_args, str) else [str(x) for x in ids_args])
        if s.strip()
    ]

    if not all(j.isdigit() for j in job_Ids):
        raise httpErrors.BadRequest("Invalid job id")

    check_read_access(job_Ids)

    valkey_key = f"{METRIC_UNIT_CACHE_VERSION}:{get_request_uri()}"
    cache = valkey.get(valkey_key)
    if cache is not None:
        return cache, 200

    def _pick_trace(traces, want_name):
        for t in traces or []:
            if t.get("name") == want_name:
                return t
        for t in traces or []:
            if t.get("rawName") == want_name:
                return t
        return None

    def _zero_stats():
        zero = {
            "operational_intensity": 0.0,
            "performance": 0.0,
            "performance_per_node": 0.0
        }
        return {
            "peak": dict(zero),
            "median": dict(zero),
            "average": dict(zero),
            "total": dict(zero)
        }

    def _get_stats(flop_series, bandwidth_series, node_count):
        """
        Operational intensity is the ratio of two rates (FLOPS/s and bytes/s).
        Both are normalised by LIKWID to the time their group was measured, so
        the ratio does not depend on the sampling interval.
        """
        if not flop_series or not bandwidth_series:
            return _zero_stats()

        n = min(len(flop_series), len(bandwidth_series))

        xs, ys, bws = [], [], []
        for i in range(n):
            f = flop_series[i]  # FLOPS/s
            bw = bandwidth_series[i]  # bytes/s
            if (f is None or bw is None or not math.isfinite(f)
                    or not math.isfinite(bw) or f <= 0.0 or bw <= 0.0):
                continue
            xs.append(f / bw)  # FLOPs/byte
            ys.append(f)
            bws.append(bw)

        if not xs:
            return _zero_stats()

        xs = np.asarray(xs, dtype=float)
        ys = np.asarray(ys, dtype=float)
        bws = np.asarray(bws, dtype=float)

        def _point(oi, flops_per_s):
            performance = float(flops_per_s) / 1e9  # GFLOPS/s
            return {
                "operational_intensity": float(oi),
                "performance": performance,
                # node peaks are the ceilings of the model, therefore also
                # provide the performance of an average node of the job
                "performance_per_node": performance / node_count
            }

        # peak by performance
        peak_idx = int(np.argmax(ys))

        # median by performance (sample closest to the median)
        med_idx = int(np.argmin(np.abs(ys - float(np.median(ys)))))

        return {
            "peak": _point(xs[peak_idx], ys[peak_idx]),
            "median": _point(xs[med_idx], ys[med_idx]),
            # component-wise average
            "average": _point(np.mean(xs), np.mean(ys)),
            # whole job: all FLOPs / all bytes, equal sample weights
            "total": _point(np.sum(ys) / np.sum(bws), np.mean(ys))
        }

    data, missing = {}, []

    for job_Id in job_Ids:
        try:
            jobId = int(job_Id)
        except ValueError:
            missing.append(job_Id)
            continue

        try:
            cpu_res = await calculate_metrics(jobId, "cpu", "FLOPS", "job", "",
                                              False)
            cpu_traces = cpu_res.get("traces", []) if isinstance(
                cpu_res, dict) else []
            sp_trace = _pick_trace(cpu_traces, "SP")
            dp_trace = _pick_trace(cpu_traces, "DP")
            sp_flops = get_base_values(sp_trace)
            dp_flops = get_base_values(dp_trace)

            if not sp_flops and not dp_flops:
                missing.append(job_Id)
        except Exception as e:
            logger.error("roofline_punkt: cpu FLOPS failed for job %s: %s",
                         job_Id, e)
            data[job_Id] = {"points": {"sp": {}, "dp": {}}}
            missing.append(job_Id)
            continue

        try:
            mem_res = await calculate_metrics(jobId, "memory", "Bandwidth",
                                              "job", "", False)
            mem_traces = mem_res.get("traces", []) if isinstance(
                mem_res, dict) else []
            mem_bandwidth = get_base_values(_pick_trace(mem_traces, "total"))
        except Exception as e:
            logger.error(
                "roofline_punkt: memory Bandwidth failed for job %s: %s",
                job_Id, e)
            mem_bandwidth = []

        job = mongodb.getOne("jobs", {"jobId": jobId}) or {}
        node_count = max(len(job.get("nodes") or {}), 1)

        data[job_Id] = {
            "sp": _get_stats(sp_flops, mem_bandwidth, node_count),
            "dp": _get_stats(dp_flops, mem_bandwidth, node_count),
            "nodes": node_count
        }

    response = {"data": data}
    if missing:
        response["missing"] = sorted(set(missing))

    try:
        numeric_ids = [int(x) for x in job_Ids if x.isdigit()]
        if numeric_ids and jobs_cacheable(numeric_ids):
            valkey.set(valkey_key, response)
    except Exception:
        pass

    return response, 200
