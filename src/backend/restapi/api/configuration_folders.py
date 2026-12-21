from flask import request
from bson.objectid import ObjectId

from shared import httpErrors
from shared.mongodb import MongoDB
from shared.date import get_current_datetime
from shared.helpers import sanitize_mongo
from backend.restapi.utils.ids import ensure_objectId, transform_objectId
from backend.restapi.utils.users import (
    get_user_from_token,
    can_modify_owned_doc,
    can_create_owned_doc,
    validate_shared_projects,
)
from backend.restapi.utils.folders import (
    check_folder_name,
    unique_folder_name,
    get_user_folders,
    build_folder_tree,
    collect_folder_ids,
    home_folder,
    owner_folder,
)

db = MongoDB()

COLLECTION_NAME = "configuration_folders"


def _validate_parent_folder(
    parent_id,
    owner,
    current_folder_id=None,
):
    """
    Validate that the parent folder exists and belongs to the
    same owner.

    When updating an existing folder, also prevent moving it
    into itself or one of its descendants.
    """

    if parent_id is None:
        return

    # A direct self-reference can be rejected immediately.
    # The current folder has already been fetched and authorized
    # by the caller.
    if current_folder_id is not None and parent_id == current_folder_id:
        raise httpErrors.BadRequest(
            "A folder cannot be moved into itself or one of its descendants")

    parent = db.getOne(
        COLLECTION_NAME,
        {"_id": parent_id},
        {"misc.owner": 1},
    )

    if parent is None:
        raise httpErrors.NotFound("Parent folder not found")

    parent_owner = (parent.get("misc") or {}).get("owner")

    if parent_owner != owner:
        raise httpErrors.Forbidden()

    # Only traverse the subtree when a real parent change is requested.
    if current_folder_id is not None:
        descendants = collect_folder_ids(current_folder_id)

        if parent_id in descendants:
            raise httpErrors.BadRequest(
                "A folder cannot be moved into itself or one of its descendants"
            )


def get_all(structure='tree'):
    """
    Return all configuration folders visible to the user.
    """
    raw_folders = get_user_folders()

    if raw_folders is None:
        pass

    if structure == 'flat':
        return {
            "data": sorted(raw_folders,
                           key=lambda x: x["folder"]["folderName"])
        }, 200

    else:
        tree_structure = build_folder_tree(raw_folders)
        return {"data": tree_structure}, 200


def get(_id):
    """
    Return a single configuration folder by ID.
    """
    result = get_user_folders(_id)

    if result is None:
        raise httpErrors.NotFound()

    return result, 200


def post():
    """
    Create a new folder
    """
    user = get_user_from_token()
    if user is None:
        raise httpErrors.Unauthorized()

    if not can_create_owned_doc(user):
        raise httpErrors.Forbidden()

    folder = request.json
    if not isinstance(folder, dict):
        raise httpErrors.BadRequest("No folder data provided")

    folder_data = folder.get("folder")
    if not isinstance(folder_data, dict):
        raise httpErrors.BadRequest("Invalid folder")

    folder["folder"] = folder_data
    folder["folder"].setdefault("sharedProjects", [])

    validate_shared_projects(
        user,
        folder["folder"].get("sharedProjects"),
    )

    folder["folder"] = folder.get("folder") or {}

    if "parentFolderId" not in folder["folder"]:
        folder["folder"]["parentFolderId"] = None

    timestamp = get_current_datetime()
    folder["misc"] = {
        "owner": user["user_name"],
        "created": timestamp,
        "edited": timestamp,
    }

    raw_parent_id = folder["folder"].get("parentFolderId")

    folder = transform_objectId(folder, "folder")

    parent_id = folder["folder"].get("parentFolderId")

    if raw_parent_id not in (None, "") and parent_id is None:
        raise httpErrors.BadRequest("Invalid parent folder id")

    _validate_parent_folder(
        parent_id,
        user["user_name"],
    )

    name = check_folder_name(folder)

    unique_folder_name(parent_id, name)

    result = db.insertOne(COLLECTION_NAME, folder)

    if not result.acknowledged:
        raise httpErrors.InternalServerError("Insertion of folder failed")

    return {"_id": str(result.inserted_id)}, 201


def put(_id):
    """
    Replace an entire folder document
    """
    user = get_user_from_token()
    if user is None:
        raise httpErrors.Unauthorized()

    if not can_create_owned_doc(user):
        raise httpErrors.Forbidden()

    folder = request.json

    if folder is None:
        raise httpErrors.BadRequest("No folder data provided")

    fid = ensure_objectId(_id)
    if not fid:
        raise httpErrors.BadRequest("Invalid folder id")

    existing = db.getOne(COLLECTION_NAME, {"_id": fid})
    if existing is None:
        raise httpErrors.NotFound()

    existing_owner = (existing.get("misc") or {}).get("owner")
    if not can_modify_owned_doc(user, existing_owner):
        raise httpErrors.Forbidden()

    existing_folder = existing.get("folder") or {}
    folder_data = folder.get("folder")

    if not isinstance(folder_data, dict):
        raise httpErrors.BadRequest("Invalid folder")

    folder["folder"] = folder_data
    folder["folder"].setdefault(
        "sharedProjects",
        existing_folder.get("sharedProjects") or [],
    )

    validate_shared_projects(
        user,
        folder["folder"].get("sharedProjects"),
        existing_folder.get("sharedProjects"),
    )

    folder["misc"] = folder.get("misc") or {}
    folder["misc"]["owner"] = existing_owner
    folder["misc"]["created"] = (existing.get("misc") or {}).get("created")
    folder["misc"]["edited"] = get_current_datetime()

    existing_parent_id = ensure_objectId(existing_folder.get("parentFolderId"))

    raw_parent_id = folder["folder"].get("parentFolderId")

    folder = transform_objectId(folder, "folder")

    parent_id = folder["folder"].get("parentFolderId")

    if raw_parent_id not in (None, "") and parent_id is None:
        raise httpErrors.BadRequest("Invalid parent folder id")

    _validate_parent_folder(
        parent_id,
        existing_owner,
        current_folder_id=(fid if parent_id != existing_parent_id else None),
    )

    name = check_folder_name(folder)

    unique_folder_name(parent_id, name, exclude_id=fid)

    if "_id" in folder:
        del folder["_id"]

    identifier = {"_id": fid}

    result = db.replaceOne(COLLECTION_NAME, identifier, folder)

    if not result.acknowledged:
        raise httpErrors.InternalServerError("Update of folder failed")

    return sanitize_mongo(db.getOne(COLLECTION_NAME, identifier)), 200


def delete(_id):
    """
    Delete folder with specified _id recursively (rm -rf style).

    This deletes:
    - the folder itself
    - all subfolders recursively
    - all configurations contained in these folders

    Only the owner or users of type 'manager' and 'admin' are allowed.
    """
    user = get_user_from_token()

    if user is None:
        raise httpErrors.Unauthorized()

    if not can_create_owned_doc(user):
        raise httpErrors.Forbidden()

    folder_id = ObjectId(_id)
    folder = db.getOne(COLLECTION_NAME, {"_id": folder_id})

    if folder is None:
        raise httpErrors.NotFound()

    if not can_modify_owned_doc(user, folder["misc"]["owner"]):
        raise httpErrors.Forbidden()

    folder_ids = collect_folder_ids(folder_id)

    # delete all configurations in there folders
    db.deleteMany("configurations",
                  {"configuration.folderId": {
                      "$in": folder_ids
                  }})
    # delete the folder and all subfolders
    db.deleteMany(COLLECTION_NAME, {"_id": {"$in": folder_ids}})

    return {}, 204
