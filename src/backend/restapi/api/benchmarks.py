import json
import re
import uuid
import shutil
import time
import threading
import logging
from pathlib import Path
from bson.objectid import ObjectId
from werkzeug.utils import secure_filename
from flask import send_from_directory, request, current_app as app
from shared import httpErrors
from shared.mongodb import MongoDB
from shared.files import recreate_folder, check_extension
from shared.helpers import sanitize_mongo, replace_runNr, desanitize_mongo, str_to_bool
from backend.restapi.grpc_client import XbatCtldRpcClient
from backend.restapi.access_control import check_user_permissions
from backend.restapi.user_helper import get_user_from_token, create_user_benchmark_filter
from backend.restapi.utils.configurations import get_user_configurations
from backend.utils.backup import save_benchmarks, process_collection, replace_jobId_json, clickhouse_import_csvs, pigz_compress, pigz_decompress, count_csv_files, remove_stale_exports
from backend.utils.questdb_clickhouse_migration import detect_format, convert_to_clickhouse
from shared.clickhouse import ClickHouse
import asyncio

db = MongoDB()
clickhouse = ClickHouse()
rpcClient = XbatCtldRpcClient()

MAX_NAME_LENGTH = 256
VALID_VARIABLE_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

EXPORT_PATH = Path("/tmp/xbat/export")
IMPORT_PATH = Path("/tmp/xbat/import")

READ_EXCLUDE = {
    "_id": False,
    # for compatibility with old benchmark format
    "ref_permutations": False,
    "configuration.project": False,
    # for compatibility with old benchmark format
    "config._id": False
}

SORT_FIELD_MAP = {
    "runNr": "runNr",
    "name": "name",
    "issuer": "issuer",
    "startTime": "startTime",
    "state": "state",
    "configName": "configuration.configuration.configurationName",
}


def _build_search_filter(search):
    """
    Builds a MongoDB $or filter for full-text-style search across benchmark fields.
    Escapes the input to prevent regex injection.

    :param search: raw search string from the user
    :return: MongoDB filter dict
    """
    pattern = re.escape(search)
    conditions = [
        {
            "name": {
                "$regex": pattern,
                "$options": "i"
            }
        },
        {
            "issuer": {
                "$regex": pattern,
                "$options": "i"
            }
        },
        {
            "configuration.configuration.configurationName": {
                "$regex": pattern,
                "$options": "i"
            }
        },
    ]
    try:
        numeric = int(search)
        conditions.append({"runNr": numeric})
        conditions.append({"jobIds": numeric})
    except (ValueError, TypeError):
        pass
    return {"$or": conditions}


def _create_aggregation_pipeline(filterQuery, search=None, sort_field="runNr", sort_direction=-1):
    """
    The function creates an aggregation pipeline to join jobIds to benchmarks
    
    :param filterQuery: query object
    :param search: optional search string applied after the lookup
    :param sort_field: MongoDB field to sort by
    :param sort_direction: 1 for ascending, -1 for descending
    :return: pipeline
    """
    # TODO this aggregation is only required for backwards compatibility as jobIds are already present
    pipeline = [{
        "$match": filterQuery
    }, {
        '$lookup': {
            'from': "jobs",
            'localField': "runNr",
            'foreignField': "runNr",
            'as': "tmpJobs"
        },
    }, {
        "$addFields": {
            "jobIds": "$tmpJobs.jobId"
        }
    }, {
        "$project": {
            "tmpJobs": False,
            **READ_EXCLUDE
        }
    }]
    if search:
        pipeline.append({"$match": _build_search_filter(search)})
    pipeline.append({"$sort": {sort_field: sort_direction}})
    return pipeline


def _set_benchmark_state(benchmarks):
    # TODO remove
    # for compatibility with old benchmarks due to incorrect setting of stage/state/status
    for b in benchmarks:
        if "stage" in b:
            b["state"] = b["stage"]
        elif "status" in b:
            b["state"] = b["status"]
    return benchmarks


def get_user_benchmarks(runNrs=[]):
    """
    Retrieves benchmarks based on user's permissions and project
    access with optional runNr filter.
    
    :param runNr: run number
    :return: Returns a list of benchmarks if `runNr` is `None`,
    otherwise it returns a single benchmark or an empty dictionary.
    """
    user = get_user_from_token()

    filterQuery = create_user_benchmark_filter(user)

    if len(runNrs):
        filterQuery["$and"] = [{"runNr": {"$in": runNrs}}]

    return _set_benchmark_state(
        list(
            db.aggregate("benchmarks",
                         _create_aggregation_pipeline(filterQuery))))


def get_all(runNrs=[], page=None, pageSize=None, search=None, ownedOnly=False, project=None, sortBy="runNr", sortOrder="desc"):
    """
    Returns all benchmarks of user including ones shared from project.
    Supports optional server-side search, filtering, sorting, and pagination.

    :param runNrs: filter by specific run numbers
    :param page: 1-based page number; omit to return all results
    :param pageSize: items per page; required when page is specified
    :param search: search string matched against name, runNr, jobId, configuration name, and issuer
    :param ownedOnly: restrict to benchmarks owned by the requesting user (hide-shared setting in frontend)
    :param project: filter to benchmarks shared with the given project ObjectId string
    :param sortBy: field to sort by (runNr, name, issuer, startTime, state, configName)
    :param sortOrder: sort direction, 'asc' or 'desc'
    :return: benchmarks with pagination metadata
    """
    user = get_user_from_token()
    filterQuery = create_user_benchmark_filter(user)

    and_conditions = []

    if len(runNrs):
        and_conditions.append({"runNr": {"$in": runNrs}})

    # Exclude old-format benchmarks without a configurationName and not CLI
    and_conditions.append({
        "$or": [
            {"cli": True},
            {"configuration.configuration.configurationName": {"$exists": True}}
        ]
    })

    if ownedOnly:
        and_conditions.append({"issuer": user["user_name"]})

    if project:
        try:
            and_conditions.append({"sharedProjects": ObjectId(project)})
        except Exception:
            raise httpErrors.BadRequest("Invalid project ID")

    if and_conditions:
        filterQuery["$and"] = and_conditions

    sort_direction = 1 if sortOrder == "asc" else -1
    sort_field = SORT_FIELD_MAP.get(sortBy, "runNr")

    pipeline = _create_aggregation_pipeline(filterQuery,
                                            search=search,
                                            sort_field=sort_field,
                                            sort_direction=sort_direction)

    if page is not None and pageSize is not None:
        paginated_pipeline = pipeline + [{
            "$facet": {
                "data": [
                    {"$skip": (page - 1) * pageSize},
                    {"$limit": pageSize}
                ],
                "total": [{"$count": "count"}]
            }
        }]
        facet_result = list(db.aggregate("benchmarks", paginated_pipeline))
        benchmarks = _set_benchmark_state(facet_result[0]["data"])
        total = facet_result[0]["total"][0]["count"] if facet_result[0]["total"] else 0
        return {
            "data": sanitize_mongo(benchmarks),
            "total": total,
            "page": page,
            "pageSize": pageSize
        }, 200

    result = _set_benchmark_state(list(db.aggregate("benchmarks", pipeline)))
    return {
        "data": sanitize_mongo(result),
        "total": len(result),
        "page": None,
        "pageSize": None
    }, 200


def get(runNr):
    """
    Returns benchmark with specified runNr.
    
    :param runNr: run number of benchmark
    :return: benchmark
    """

    result = get_user_benchmarks(runNrs=[runNr])
    return {"data": sanitize_mongo(result[0]) if len(result) else {}}, 200


@check_user_permissions
def patch(runNr):
    """
    Update specified benchmark.
    
    :param runNr: run number of benchmark
    :return: updated benchmark
    """

    data = request.get_json()

    if not runNr or not ("sharedProjects" in data or "name" in data):
        raise httpErrors.BadRequest(
            "Invalid run number or no patchable properties provided")

    if "name" in data:
        if not isinstance(data["name"],
                          str) or len(data["name"]) > MAX_NAME_LENGTH:
            raise httpErrors.BadRequest("Invalid benchmark name")
        update = {"name": data["name"]}
    elif "sharedProjects" in data:
        update = {
            "sharedProjects": [ObjectId(p) for p in data["sharedProjects"]]
        }

    result = db.updateOne("benchmarks", {"runNr": runNr}, {"$set": update})

    return sanitize_mongo(result), 200


def _delete_clickhouse_jobs_background(jobIds):
    """
    Background task to delete jobs from ClickHouse.
    
    :param jobIds: list of job IDs to delete
    """
    logger = logging.getLogger(__name__)
    try:
        asyncio.run(clickhouse.delete_jobs(jobIds))
        logger.info(f"Successfully deleted {len(jobIds)} jobs from ClickHouse")
    except Exception as e:
        logger.error(f"Failed to delete jobs from ClickHouse: {e}")


@check_user_permissions
def delete(runNr):
    """
    Delete specified benchmark and all related information.
    
    :param runNr: run number of benchmark
    :return: empty response
    """

    run_nr_filter = {"runNr": runNr}

    db.deleteOne("benchmarks", run_nr_filter)

    jobIds = db.getMany("jobs", run_nr_filter, {"jobId": True})
    if jobIds is not None:
        jobIds = [j["jobId"] for j in jobIds]
    else:
        jobIds = []

    db.deleteMany("jobs", run_nr_filter)

    db.deleteMany("outputs", {"jobId": {"$in": jobIds}})

    if len(jobIds):
        # Run ClickHouse deletion in background thread
        thread = threading.Thread(target=_delete_clickhouse_jobs_background,
                                  args=(jobIds, ),
                                  daemon=True)
        thread.start()

    return {}, 204


def post():
    """
    Start benchmark by forwarding request to controld.
    
    :return: created benchmark resource with runNr
    """

    data = request.get_json()
    user = get_user_from_token()

    # admin must not launch benchmarks
    # in theory this should already be caught by the missing benchmarks_submit permission for admins
    if user is None or user["user_type"] == "admin":
        raise httpErrors.Forbidden()

    if not isinstance(data.get("name"), str) or len(data["name"]) > MAX_NAME_LENGTH:
        raise httpErrors.BadRequest("Invalid benchmark name")

    # the configuration must be accessible for the user
    if get_user_configurations(data["configId"]) is None:
        raise httpErrors.NotFound("Configuration not found")

    variables = data["variables"] if "variables" in data else []
    for variable in variables:
        if not isinstance(variable, dict) or not isinstance(
                variable.get("key", ""), str) or not all(
                    isinstance(v, str) for v in variable.get("selected", [])):
            raise httpErrors.BadRequest("Invalid variables")
        if len(variable.get("key", "")) and not VALID_VARIABLE_KEY.match(
                variable["key"]):
            raise httpErrors.BadRequest(
                f"Invalid variable name '{variable['key']}'")

    response = rpcClient.submit_benchmark({
        "issuer":
        user["user_name"],
        "name":
        data["name"],
        "configId":
        data["configId"],
        "variables":
        variables,
        "sharedProjects":
        data["sharedProjects"] if "sharedProjects" in data else [],
    })

    if not response or response.get("runNr") is None:
        raise httpErrors.InternalServerError("Failed to submit benchmark")

    return {"data": {"runNr": response["runNr"]}}, 201


def backup_mongoDB():
    """
    Backup the entire MongoDB database (admin only).
    """
    user = get_user_from_token()
    if user is None or user["user_type"] != "admin":
        raise httpErrors.Forbidden(
            "Only administrators are allowed to perform this action")

    remove_stale_exports(EXPORT_PATH)

    backup_uuid = str(uuid.uuid4())
    folder_path = EXPORT_PATH / backup_uuid
    folder_path.mkdir(parents=True, exist_ok=True, mode=0o700)

    try:
        collections = db.list_collection_names()
        if not collections:
            return {}, 204

        for collection_name in collections:
            # access tokens are short-lived and must not leave the database
            if collection_name == "tokens":
                continue
            file_path = folder_path / f"{collection_name}.json"
            database = db.getMany(collection_name, {})
            with open(file_path, "w") as f:
                json.dump(sanitize_mongo(database), f)
    except Exception as e:
        app.logger.error("MongoDB backup failed: %s", e)
        raise httpErrors.InternalServerError("MongoDB backup failed")

    try:
        compress_status = pigz_compress(EXPORT_PATH, backup_uuid)
    except Exception as e:
        app.logger.error("Error occurred while compressing backup: %s", e)
        raise httpErrors.InternalServerError("Error compressing files")

    if compress_status:
        response = send_from_directory(
            directory=EXPORT_PATH,
            path=f"{backup_uuid}.tgz",
            mimetype="application/octet-stream",
            as_attachment=True,
            download_name=f"MongoDB_{backup_uuid}.tgz",
        )
        return response, 200
    else:
        return {}, 204


async def export_benchmark():
    """
    Export specified benchmark(s) and all related information (manager and admin only). 

    """
    user = get_user_from_token()
    if user is None or user["user_type"] not in ["admin", "manager"]:
        raise httpErrors.Forbidden(
            "Only managers and administrators are allowed to perform this action"
        )
    data = request.get_json()
    runNrs = data["runNrs"]
    anonymise = data["anonymise"]
    remove_stale_exports(EXPORT_PATH)

    manager_uuid = str(uuid.uuid4())
    folder_path = EXPORT_PATH / manager_uuid
    folder_path.mkdir(parents=True, exist_ok=True, mode=0o700)

    for runNr in runNrs:
        try:
            await save_benchmarks(runNr, anonymise, folder_path, db)
        except Exception as e:
            app.logger.error("Benchmark export failed: %s" % e)
            raise httpErrors.InternalServerError("Benchmark runNr %s failed." %
                                                 runNr)
    csv_counts = count_csv_files(folder_path)
    try:
        compress_status = pigz_compress(EXPORT_PATH, manager_uuid)
    except Exception as e:
        app.logger.error("Error occurred while compressing: %s" % e)
        raise httpErrors.InternalServerError("Error compressing files")

    if compress_status:
        response = send_from_directory(
            directory=EXPORT_PATH,
            path=f"{manager_uuid}.tgz",
            mimetype="application/octet-stream",
            as_attachment=True,
            download_name=f"exported_{manager_uuid}.tgz",
        )
        headers = {"CSV-Counts": csv_counts}
        return response, 200, headers
    else:
        return {}, 204


async def import_benchmark():
    """
    Import benchmark(s) from a backup file (manager and admin only).

    """
    user = get_user_from_token()
    if user is None or user["user_type"] not in ["admin", "manager"]:
        raise httpErrors.Forbidden(
            "Only managers and administrators are allowed to perform this action"
        )
    if 'file' not in request.files:
        raise httpErrors.BadRequest("No file provided")

    file = request.files["file"]
    if file.filename == '' or not file.filename:
        raise httpErrors.BadRequest("No file selected")

    if not check_extension(file.filename, 'tgz') and not check_extension(
            file.filename, 'tar.gz') and not check_extension(
                file.filename, 'gz'):
        raise httpErrors.BadRequest("Invalid file extension")

    reassign_run_nr = request.form.get("reassignRunNr") == "true"

    update_collections = request.form.get("updateColl") == "true"

    file_name = secure_filename(file.filename)
    IMPORT_PATH.mkdir(parents=True, exist_ok=True)
    tar_path = IMPORT_PATH / file_name
    manager_uuid = str(uuid.uuid1())

    try:
        file.save(tar_path)
        extract_folder = IMPORT_PATH / manager_uuid
        recreate_folder(extract_folder)
        pigz_decompress(tar_path, extract_folder)

        # Detect and convert QuestDB format to ClickHouse format if needed
        format_type = detect_format(extract_folder)
        app.logger.info(f"Detected import format: {format_type}")

        if format_type == "questdb":
            app.logger.info("Converting from QuestDB to ClickHouse format...")
            conversion_start = time.time()
            new_folder = await convert_to_clickhouse(extract_folder)
            conversion_duration = time.time() - conversion_start
            if new_folder:
                extract_folder = new_folder
                app.logger.info(
                    f"Conversion completed successfully in {conversion_duration:.2f} seconds. New folder: {extract_folder}"
                )

    except Exception as e:
        app.logger.error("Error occurred while extracting: %s" % e)
        raise httpErrors.InternalServerError("Error extracting files")

    # Check if any runNrs already exist in the database
    if not reassign_run_nr:
        existing_run_nrs = []
        for runNr_folder in extract_folder.iterdir():
            if not runNr_folder.is_dir():
                continue
            run_nr = int(runNr_folder.stem)
            if db.getOne("benchmarks", {"runNr": run_nr}) is not None:
                existing_run_nrs.append(run_nr)

        if existing_run_nrs:
            raise httpErrors.BadRequest(
                f"The following runNr(s) already exist: {', '.join(map(str, existing_run_nrs))}. Use 'Reassign RunNr' to assign new runNr(s) on import."
            )

    # Start timing the import process
    import_start_time = time.time()
    # Track all reserved jobIds for cleanup
    all_reserved_jobIds = []

    try:
        # Process each runNr directory
        for runNr_folder in extract_folder.iterdir():

            if not runNr_folder.is_dir():
                continue

            benchmarks_path = runNr_folder / "benchmarks.json"
            if not benchmarks_path.exists():
                continue

            app.logger.debug(f"Processing runNr folder: {runNr_folder.name}")

            # Load benchmarks.json
            with open(benchmarks_path, 'r') as benchmark_json:
                benchmark_data = json.load(benchmark_json)
                if not benchmark_data:
                    raise httpErrors.InternalServerError(
                        f"Failed to load {benchmarks_path}")

                # Get runNr from folder name or use existing
                if reassign_run_nr:
                    new_runNr = db.getNextRunNr()
                else:
                    new_runNr = int(runNr_folder.stem)

            # Build jobId mapping by scanning job folders
            jobId_map = {}
            if reassign_run_nr:
                jobs_folder = runNr_folder / "jobs"
                if jobs_folder.exists() and jobs_folder.is_dir():
                    for job_folder in jobs_folder.iterdir():
                        if not job_folder.is_dir():
                            continue
                        old_jobId = int(job_folder.stem)
                        new_jobId = db.getNextAvailableJobId()
                        jobId_map[old_jobId] = new_jobId
                        all_reserved_jobIds.append(new_jobId)

            # Process all JSON files in this runNr folder
            for jsonfile_path in runNr_folder.glob("*.json"):
                with open(jsonfile_path, "r") as file:
                    try:
                        data = json.load(file)
                        if not data:
                            continue
                        collection = jsonfile_path.stem
                        data = desanitize_mongo(data)
                        if reassign_run_nr:
                            replace_runNr(data, new_runNr)
                            if collection in ["benchmarks", "jobs", "outputs"]:
                                replace_jobId_json(data, collection, jobId_map)
                        process_collection(
                            collection,
                            data,
                            db,
                            update_collections=update_collections,
                            is_reassigned_run_nr=reassign_run_nr)
                    except json.JSONDecodeError as e:
                        raise httpErrors.BadRequest(
                            "Invalid JSON file causing errors: %s" % e)
                    except Exception as e:
                        app.logger.error("Error processing JSON file: %s", e)
                        raise httpErrors.InternalServerError(
                            "An unexpected error occurred while processing JSON file"
                        )
            app.logger.debug(
                f"Finished processing JSON files for runNr {new_runNr}")

            # Process CSV files for ClickHouse
            jobs_folder = runNr_folder / "jobs"
            if jobs_folder.exists() and jobs_folder.is_dir():
                for job_folder in jobs_folder.iterdir():
                    if not job_folder.is_dir():
                        continue
                    old_jobId = int(job_folder.stem)
                    new_jobId = jobId_map.get(old_jobId, old_jobId)

                    app.logger.debug(
                        f"Processing job folder: {job_folder.name} (old_jobId: {old_jobId}, new_jobId: {new_jobId})"
                    )

                    try:
                        csv_paths = list(job_folder.glob("*.csv"))
                        if csv_paths:
                            await clickhouse_import_csvs(
                                csv_paths, old_jobId, new_jobId)
                    except Exception as e:
                        raise httpErrors.InternalServerError(
                            "An unexpected error occurred while processing CSV files: %s"
                            % e)

        # Log total import duration
        import_duration = time.time() - import_start_time
        app.logger.debug(
            f"Total import duration: {import_duration:.2f} seconds")
        # After successful import, release the reserved jobIds
        if all_reserved_jobIds:
            db.releaseReservedJobIds(all_reserved_jobIds)

    except Exception as e:
        # On error, release the reserved jobIds
        if all_reserved_jobIds:
            db.releaseReservedJobIds(all_reserved_jobIds)
        raise e
    finally:
        try:
            print("Cleaning up extracted files...")
            shutil.rmtree(extract_folder)
        except Exception as e:
            app.logger.error("Error during deletion of extracted folder: %s",
                             e)

    return {}, 204
