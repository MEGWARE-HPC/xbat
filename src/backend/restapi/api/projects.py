from flask import request
from bson.objectid import ObjectId
from werkzeug import exceptions
from shared import httpErrors
from shared.mongodb import MongoDB
from shared.date import get_current_datetime
from shared.helpers import sanitize_mongo
from backend.restapi.utils.users import (get_user_from_token,
                                         get_user_projects,
                                         has_full_read_access,
                                         require_privileged_user)

db = MongoDB()

COLLECTION_NAME = "projects"


def _project_id(project):
    try:
        return ObjectId(project)
    except Exception:
        raise httpErrors.BadRequest("Invalid project id")


def _validate_name(name):
    if not isinstance(name, str) or not len(name.strip()) or len(name) > 128:
        raise httpErrors.BadRequest("Invalid project name")
    return name


def _validate_members(members):
    if not isinstance(members, list) or not all(
            isinstance(m, str) for m in members):
        raise httpErrors.BadRequest("Invalid project members")
    return members


def get_all():
    """
    Returns all projects.

    :return: all projects
    """
    user = get_user_from_token()

    if user is None:
        raise httpErrors.Unauthorized()

    # regular users only see projects they are a member of
    if has_full_read_access(user):
        projects = db.getMany(COLLECTION_NAME)
    else:
        projects = get_user_projects(user)

    return {"data": sanitize_mongo(projects)}, 200


def get(project):
    """
    Returns specified project.

    :return: project
    """
    user = get_user_from_token()

    if user is None:
        raise httpErrors.Unauthorized()

    result = db.getOne(COLLECTION_NAME, {"_id": _project_id(project)})

    if result is None or not (has_full_read_access(user) or user["user_name"]
                              in (result.get("members") or [])):
        raise httpErrors.NotFound()

    return sanitize_mongo(result), 200


def patch(project):
    """
    Patch project information.
    
    :param project: project database _id
    :return: patched project
    """
    require_privileged_user()

    data = request.get_json()

    changes = {}

    if "name" in data:
        name = _validate_name(data["name"])

        # names must be unique
        projectsWithSameName = db.getMany(COLLECTION_NAME, {"name": name})

        if len(list(projectsWithSameName)):
            for p in projectsWithSameName:
                if p["_id"] == ObjectId(project):
                    # raise more appropriate error
                    raise httpErrors.BadRequest()
        changes["name"] = name

    if "members" in data:
        changes["members"] = _validate_members(data["members"])

    if not bool(changes):
        raise httpErrors.BadRequest()

    result = db.updateOne(COLLECTION_NAME, {"_id": ObjectId(project)},
                          {"$set": changes})

    return sanitize_mongo(result), 200


def post():
    """
    Create new project.

    :return: dict with inserted _id
    """
    require_privileged_user()

    data = request.get_json()
    result = db.insertOne(
        COLLECTION_NAME, {
            "name": _validate_name(data.get("name")),
            "created": get_current_datetime(),
            "members": _validate_members(data.get("members", []))
        })

    if not result.acknowledged: raise exceptions.InternalServerError

    return {"_id": str(result.inserted_id)}, 200


def delete(project):
    """
    Delete specified project and all references of shared benchmarks and configurations.
    
    :param project: project database _id
    :return: empty response
    """

    require_privileged_user()

    db.updateMany("benchmarks",
                  {"sharedProjects": {
                      "$in": [ObjectId(project)]
                  }}, {"$pull": {
                      "sharedProjects": ObjectId(project)
                  }})

    db.updateMany(
        "configurations",
        {"configuration.sharedProjects": {
            "$in": [ObjectId(project)]
        }}, {"$pull": {
            "configuration.sharedProjects": ObjectId(project)
        }})

    result = db.deleteOne(COLLECTION_NAME, {"_id": ObjectId(project)})

    return {}, 204 if result.acknowledged else 400
