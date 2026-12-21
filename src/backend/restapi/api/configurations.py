from flask import request

from shared import httpErrors
from shared.mongodb import MongoDB
from shared.date import get_current_datetime
from shared.helpers import sanitize_mongo
from backend.restapi.utils.ids import ensure_objectId, transform_objectId
from backend.restapi.utils.users import (
    get_user_from_token,
    can_modify_owned_doc,
    can_create_owned_doc,
    get_user_projects,
    is_privileged_user,
)
from backend.restapi.utils.configurations import (
    check_config_name,
    check_config_folder,
    unique_config_name,
    get_user_configurations,
    can_edit_shared_configuration,
)

db = MongoDB()

COLLECTION_NAME = "configurations"
CONFIGURATION_FOLDERS_COLLECTION = "configuration_folders"


def _normalize_id(value):
    if isinstance(value, dict):
        value = value.get("_id")

    if value is None or value == "":
        return None

    return str(value)


def _normalize_id_set(values):
    if values is None:
        return set()

    if not isinstance(values, list):
        raise httpErrors.BadRequest("Invalid sharedProjects")

    result = set()

    for value in values:
        normalized = _normalize_id(value)

        if normalized is not None:
            result.add(normalized)

    return result


def _get_shareable_project_ids(user):
    if is_privileged_user(user):
        projects = db.getMany(
            "projects",
            {},
            {"_id": 1},
        )
    else:
        projects = get_user_projects(
            user,
            projection={"_id": 1},
        )

    return {
        str(project["_id"])
        for project in projects or [] if project.get("_id") is not None
    }


def _validate_shared_projects(
    user,
    requested_projects,
    existing_projects=None,
):
    requested_ids = _normalize_id_set(requested_projects)
    existing_ids = _normalize_id_set(existing_projects)

    newly_added_ids = requested_ids - existing_ids

    allowed_ids = _get_shareable_project_ids(user)

    if not newly_added_ids.issubset(allowed_ids):
        raise httpErrors.Forbidden()


def get_all():
    """
    Returns all configurations of user including ones shared from project.

    :return: benchmarks
    """
    result = get_user_configurations()
    return {
        "data":
        sorted(result, key=lambda x: x["configuration"]["configurationName"])
    }, 200


def get(_id):
    """
    Returns configuration with specified _id.
    
    :param _id: database id of configuration
    :return: configuration
    """
    result = get_user_configurations(_id)

    if result is None:
        raise httpErrors.NotFound()

    return result, 200


def post():
    """
    Add new configuration to database.

    :return: database id of inserted document
    """
    user = get_user_from_token()
    if user is None:
        raise httpErrors.Unauthorized()

    if not can_create_owned_doc(user):
        raise httpErrors.Forbidden()

    configuration_data = config.get("configuration")

    if not isinstance(configuration_data, dict):
        raise httpErrors.BadRequest("Invalid configuration")

    _validate_shared_projects(
        user,
        configuration_data.get("sharedProjects"),
    )

    config = request.json
    if not config:
        raise httpErrors.BadRequest("No configuration provided")

    timestamp = get_current_datetime()
    config["misc"] = {
        "created": timestamp,
        "owner": user["user_name"],
        "edited": timestamp,
    }

    config = transform_objectId(config, "configuration")

    owner = user["user_name"]
    folder_id = check_config_folder(config, owner)
    name = check_config_name(config)

    unique_config_name(folder_id, name)

    result = db.insertOne(COLLECTION_NAME, config)

    if not result.acknowledged:
        raise httpErrors.InternalServerError(
            "Insertion of configuration failed")

    return {"_id": str(result.inserted_id)}, 201


def put(_id):
    """
    Update configuration by replacing the entire document.

    Permissions:
    - Owner: full modification rights.
    - Project members: may modify configuration contents only.
    - Manager/Admin: may manage configurations owned by others,
      while preserving the original owner.
    """

    user = get_user_from_token()

    if user is None:
        raise httpErrors.Unauthorized()

    if not can_create_owned_doc(user):
        raise httpErrors.Forbidden()

    config = request.json

    if not isinstance(config, dict) or not config:
        raise httpErrors.BadRequest("No configuration provided")

    cid = ensure_objectId(_id)

    if not cid:
        raise httpErrors.BadRequest("Invalid configuration id")

    existing = db.getOne(COLLECTION_NAME, {"_id": cid})

    if existing is None:
        raise httpErrors.NotFound()

    existing_owner = (existing.get("misc") or {}).get("owner")
    existing_configuration = existing.get("configuration") or {}

    submitted_configuration = config.get("configuration")

    if not isinstance(submitted_configuration, dict):
        raise httpErrors.BadRequest("Invalid configuration")

    # Owner and privileged users may fully manage the configuration.
    can_manage = can_modify_owned_doc(user, existing_owner)

    if can_manage and "sharedProjects" in submitted_configuration:
        _validate_shared_projects(
            user,
            submitted_configuration.get("sharedProjects"),
            existing_configuration.get("sharedProjects"),
        )

    if not can_manage:

        # Regular users may edit configurations shared with
        # projects they belong to.
        if not can_edit_shared_configuration(user, existing):
            raise httpErrors.Forbidden()

        # Project members cannot change the folder location.
        if "folderId" in submitted_configuration:
            submitted_folder = _normalize_id(
                submitted_configuration.get("folderId"))

            existing_folder = _normalize_id(
                existing_configuration.get("folderId"))

            if submitted_folder != existing_folder:
                raise httpErrors.Forbidden()

        # Project members cannot change the sharing scope.
        if "sharedProjects" in submitted_configuration:
            submitted_projects = _normalize_id_set(
                submitted_configuration.get("sharedProjects"))

            existing_projects = _normalize_id_set(
                existing_configuration.get("sharedProjects"))

            if submitted_projects != existing_projects:
                raise httpErrors.Forbidden()

        # Preserve protected fields even if omitted by the client.
        submitted_configuration["folderId"] = (
            existing_configuration.get("folderId"))

        submitted_configuration["sharedProjects"] = (
            existing_configuration.get("sharedProjects") or [])

    config["configuration"] = submitted_configuration

    # Always preserve original ownership and creation metadata.
    config["misc"] = dict(existing.get("misc") or {})
    config["misc"]["edited"] = get_current_datetime()

    config = transform_objectId(config, "configuration")

    # The configuration must remain inside its owner's folder tree.
    folder_id = check_config_folder(config, existing_owner)

    name = check_config_name(config)

    unique_config_name(folder_id, name, exclude_id=cid)

    if "_id" in config:
        del config["_id"]

    result = db.replaceOne(COLLECTION_NAME, {"_id": cid}, config)

    if not result.acknowledged:
        raise httpErrors.InternalServerError("Update of configuration failed")

    return sanitize_mongo(db.getOne(COLLECTION_NAME, {"_id": cid})), 200


def delete(_id):
    """
    Delete configuration with specified _id. Configurations may only be
    deleted by the owner or users of type 'manager' and 'admin'.
    
    :param _id: database id of configuration
    :return: empty response
    """

    user = get_user_from_token()

    if user is None:
        raise httpErrors.Unauthorized()

    if not can_create_owned_doc(user):
        raise httpErrors.Forbidden()

    cfg = db.getOne(COLLECTION_NAME, {"_id": ensure_objectId(_id)})

    if cfg is None:
        raise httpErrors.NotFound()

    if not can_modify_owned_doc(user, cfg["misc"]["owner"]):
        raise httpErrors.Forbidden()

    result = db.deleteOne(COLLECTION_NAME, {"_id": ensure_objectId(_id)})

    return {}, 204 if result.acknowledged else 400
