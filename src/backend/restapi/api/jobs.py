import re
import numpy as np
from filelock import FileLock
from flask import request, current_app as app
from shared import httpErrors
from shared.mongodb import MongoDB
from shared.helpers import sanitize_mongo
from shared.date import get_current_timestamp
from backend.restapi.access_control import check_user_permissions, check_read_access
from backend.restapi.user_helper import get_user_from_token, create_user_benchmark_filter
from backend.restapi.api.nodes import get_all as get_node_by_hash
from backend.utils.node_benchmarks import has_valid_benchmarks

BENCHMARKING_WINDOW = 900  # 15 minutes

db = MongoDB()

VALID_HOSTNAME = re.compile(
    r"^(?=.{1,255}$)[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*$")
VALID_HASH = re.compile(r"^[A-Za-z0-9]{1,128}$")

register_lock = FileLock("/tmp/register-jobs.lock")


def get_all(runNrs=None, jobIds=None, short=False):
    """
    Retrieves jobs based on user access permissions and specified filters.
    :param runNrs: filter by runNrs
    :param jobIds: filter by job Ids
    :param short: shortened output
    :return: all jobs matching filter and user permissions
    """

    user = get_user_from_token()

    benchmarkQuery = create_user_benchmark_filter(user)

    benchmarks = db.getMany("benchmarks", benchmarkQuery, {"runNr": True})
    accessible_runs = {b["runNr"] for b in benchmarks}
    jobs = db.getMany("jobs", {"runNr": {
        "$in": list(accessible_runs)
    }}, {"jobId": True})
    accessible_jobs = {j["jobId"] for j in jobs}

    if runNrs is not None:
        if not runNrs:
            raise httpErrors.BadRequest("'runNrs' must not be empty.")
        invalid_runs = set(runNrs) - accessible_runs
        if invalid_runs:
            raise httpErrors.NotFound(
                f"Access denied for runNrs: {list(invalid_runs)}")

    if jobIds is not None:
        if not jobIds:
            raise httpErrors.BadRequest("'jobIds' must not be empty.")
        invalid_jobs = set(jobIds) - accessible_jobs
        if invalid_jobs:
            raise httpErrors.NotFound(
                f"Access denied for jobIds: {list(invalid_jobs)}")

    if runNrs is not None:
        query_filter = {"runNr": {"$in": runNrs}}
    elif jobIds is not None:
        query_filter = {"jobId": {"$in": jobIds}}
    else:
        query_filter = {"runNr": {"$in": list(accessible_runs)}}

    exclude_filter = {"_id": False}

    if short:
        exclude_filter.update({
            "runNr": True,
            "jobId": True,
            "iteration": True,
            "runtime": True,
            "capturetime": True,
            "configuration.jobscript.variantName": True,
            "nodes": True,
            "jobInfo.jobState": True,
            "processingFinalized": True,
            "variables": True,
        })

    result = db.getMany("jobs", query_filter, exclude_filter)

    return {
        "data": sanitize_mongo(list(result)) if result is not None else []
    }, 200


def get_node(jobId=None):
    """
    Retrieves detailed node information for the specified job ID.

    :param jobId: filter by jobId.
    :return: node information
    """
    try:
        job_short, _ = get_all(None, [jobId], short=False)
        job_list = job_short.get("data", [])
    except Exception as e:
        raise e

    if not job_list:
        return {}, 200

    job_detail = job_list[0]
    if job_detail.get("jobId") != jobId:
        raise httpErrors.InternalServerError(
            "Unexpected job data returned by get_all")

    node_hashes = set()
    nodes_info = job_detail.get("nodes", {})

    for node_name, node_ref in nodes_info.items():
        node_hash = node_ref.get("hash")
        if node_hash:
            node_hashes.add(node_hash)

    nodes_raw_data = {}

    if node_hashes:
        node_hashes_list = list(node_hashes)
        nodes_raw_data, _ = get_node_by_hash(node_hashes_list)

    result = {}

    for node_name, node_ref in nodes_info.items():
        node_hash = node_ref.get("hash")
        if node_hash and node_hash in nodes_raw_data:
            result[node_name] = nodes_raw_data[node_hash]

    return result, 200


@check_user_permissions
def patch(jobId):
    """
    Patches job related data if user has the required permissions.
    Currently only variantName may be patched.

    :param jobId: JobId to patch
    :return: patched job data
    """
    data = request.get_json()

    if not jobId or not ("variantName" in data):
        raise httpErrors.BadRequest(
            "Invalid jobId or no patchable properties provided")

    if not isinstance(data["variantName"], str) or len(
            data["variantName"]) > 256:
        raise httpErrors.BadRequest("Invalid variant name")

    result = db.updateOne(
        "jobs", {"jobId": jobId},
        {"$set": {
            "configuration.jobscript.variantName": data["variantName"]
        }})

    return sanitize_mongo(result), 200


def get_output(jobId):
    """Return output for the current execution attempt, including legacy jobs."""
    check_read_access(jobId)

    jobId = int(jobId)

    empty = {
        "jobId": jobId,
        "standardOutput": None,
        "standardError": None,
        "lastUpdate": None
    }

    result = db.getOne("outputs", {"jobId": jobId}, {"_id": False})

    if result is None:
        return empty, 200

    job = db.getOne("jobs", {"jobId": jobId}, {
        "runNr": True,
        "processingIdentity": True
    })

    identity = (job or {}).get("processingIdentity") or {}
    attempt = result.pop("outputAttempt", None)

    if job is not None and result.get("runNr") not in (None, job.get("runNr")):
        return empty, 200

    if identity:
        current = {
            "submitTime": identity.get("submitTime"),
            "restartCount": identity.get("restartCount")
        }

        requeued = (identity.get("firstSubmitTime")
                    != identity.get("submitTime")
                    or (identity.get("restartCount") or 0) > 0)

        same_attempt = (attempt == current or
                        (isinstance(attempt, dict)
                         and attempt.get("submitTime") == current["submitTime"]
                         and attempt.get("restartCount") in (None, 0)
                         and current["restartCount"] in (None, 0)))

        if ((attempt is not None and not same_attempt)
                or (attempt is None and requeued)):
            return empty, 200

    # New-format fields win even when explicitly null. Preserve legacy stdout
    # when only stderr was collected by the new processing implementation.
    legacy = result.pop("output", None)
    result.setdefault("standardOutput", legacy)
    result.setdefault("standardError", None)

    return result, 200


def register(jobId):
    """
    Registers a new job to the database if not yet present and returns job monitoring settings.

    Jobs (and therefore benchmarks) submitted through the REST-API are already registered and will simply return the monitoring settings.
    All jobs submitted via the CLI (sbatch with --constraint=xbat) must be registered first and will receive default settings. These jobs are assigned
    a benchmark for consistency reasons. When a job is registered, the node hash is checked to determine whether a benchmark is required.
    Usage of FileLock to prevent race conditions when multi-node jobs are trying to register a job simultaneously.
    Due to the low volume of jobs submitted via the CLI, this should not be a bottleneck.
    :param jobId: job id
    :return: job settings required for monitoring
    """

    interval = int(
        app.config["CONFIG"]["general"]["cli_interval"]
    ) if "cli_interval" in app.config["CONFIG"]["general"] else 10

    enable_monitoring = True
    enable_likwid = True
    hash_missing = False

    data = request.get_json()
    node_hash = data.get("hash")
    hostname = data.get("hostname")

    # hostname is used as a document key and must only consist of plain labels
    if not isinstance(
            hostname,
            str) or not VALID_HOSTNAME.match(hostname) or not isinstance(
                node_hash, str) or not VALID_HASH.match(node_hash):
        raise httpErrors.BadRequest("Invalid hostname or hash")

    with register_lock:
        job = db.getOne("jobs", {"jobId": jobId})

        if job is None:
            # wrap job with benchmark for consistency
            benchmark_data = {
                "name": None,
                "issuer": None,
                "configId": None,
                "state": "running",
                "sharedProjects": [],
                "variables": [],
                "cli": True,
                "jobIds": [jobId],
            }

            benchmark_id = db.createBenchmark(**benchmark_data)

            # retrieve runNr
            benchmark = db.getOne("benchmarks", {"_id": benchmark_id})

            if benchmark is None:
                raise httpErrors.InternalServerError()

            runNr = benchmark["runNr"]

            # insert empty job
            job_data = {
                "configuration": None,
                "identificator": jobId,
                "iteration": None,
                "jobId": jobId,
                "jobscriptFile": None,
                "userJobscriptFile": None,
                "permutationNr": None,
                "jobInfo": None,
                "runNr": runNr,
                "variables": [],
                "nodes": {},
                "cli": True
            }

            db.insertOne("jobs", job_data)
            app.logger.debug("Registered CLI job: %s", jobId)

        else:
            job_configuration = job["configuration"]

            if job_configuration is not None:
                # int conversion for compatibility with older job configurations
                interval = int(job_configuration["interval"])
                enable_monitoring = job_configuration["enableMonitoring"]
                enable_likwid = job_configuration["enableLikwid"]

        # Register the current node for every job type:
        # - first node of a new CLI job
        # - subsequent nodes of a CLI job
        # - nodes of a REST API / GUI job
        db.updateOne("jobs", {"jobId": jobId}, {
            "$set": {
                f"nodes.{hostname}": {
                    "hash": node_hash,
                    "hostname": hostname
                }
            }
        })

        app.logger.debug("Registered node %s for job %s", hostname, jobId)

        # determine whether node must be benchmarked by checking if benchmarks
        # for this particular hash are present
        node = db.getOne("nodes", {"hash": node_hash})

        if node is None:
            hash_missing = True

            # insert empty node details to prevent benchmarking multiple times
            # on multi-node jobs or identical node configurations
            db.insertOne("nodes", {
                "hash": node_hash,
                "lastUpdate": get_current_timestamp()
            })

            app.logger.debug("Registered new empty node with hash: %s",
                             node_hash)

        else:
            # check when node was last updated since benchmarking may have
            # failed and therefore a new benchmark is required

            has_required_benchmarks = has_valid_benchmarks(
                node.get("benchmarks"))

            benchmarking_window_expired = not (
                "lastUpdate" in node) or get_current_timestamp(
                ) - node["lastUpdate"] > BENCHMARKING_WINDOW

            if not has_required_benchmarks and benchmarking_window_expired:
                hash_missing = True

                db.updateOne("nodes", {"hash": node_hash},
                             {"$set": {
                                 "lastUpdate": get_current_timestamp()
                             }})

                app.logger.debug("Commissioned new benchmarks for: %s",
                                 node_hash)

    return {
        "jobId": jobId,
        "interval": interval,
        "enableMonitoring": enable_monitoring,
        "enableLikwid": enable_likwid,
        "benchmarkRequired": hash_missing
    }, 200
