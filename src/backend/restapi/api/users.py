import re
from flask import request, current_app as app
from shared import httpErrors
from shared.auth import encrypt_pw
from shared.mongodb import MongoDB
from backend.restapi.user_helper import get_user_from_token, get_user_projects
from backend.restapi.utils.users import has_full_read_access, require_privileged_user

db = MongoDB()

ASSIGNABLE_USER_TYPES = ('guest', 'user', 'manager', 'admin')

USER_EXCLUDE = {"password": False, "_id": False}


def current_user():
    """
    Returns the current user's information including accessible projects
    :return: user
    """

    user = get_user_from_token(USER_EXCLUDE)

    if user is None:
        raise httpErrors.OAuthTokenNotFound()

    project_projection = {"_id": 1, "name": 1}

    if has_full_read_access(user):
        projects = db.getMany("projects", {}, project_projection)
    else:
        projects = get_user_projects(user, projection=project_projection)

    user["projects"] = sorted([{
        "name": p["name"],
        "_id": str(p["_id"])
    } for p in projects or []],
                              key=lambda x: x["name"])

    return user, 200


def get_all():
    """
    Returns all users from database.
    :return: list of users
    """
    return list(db.getMany("users", {}, USER_EXCLUDE) or []), 200


def patch(user_name):
    """
    Update user information
    
    :param user_name: name of user
    :return: updated user
    """
    actor = require_privileged_user()
    is_admin = actor["user_type"] == "admin"

    data = request.get_json()
    patchData = {}

    user = db.getOne("users", {"user_name": user_name})

    if user is None:
        raise httpErrors.NotFound("User not found")

    if user["user_type"] == "admin" or user["user_type"] == "demo":
        # internal accounts may only be modified by an admin
        if not is_admin:
            raise httpErrors.Forbidden()
        if "password" in data:
            if not isinstance(data["password"], str) or not len(
                    data["password"]):
                raise httpErrors.BadRequest("Invalid password")
            patchData["password"] = encrypt_pw(data["password"])
    else:
        if "user_type" in data:
            if data["user_type"] not in ASSIGNABLE_USER_TYPES:
                raise httpErrors.BadRequest("Invalid user type")
            # only an admin may grant admin permissions
            if data["user_type"] == "admin" and not is_admin:
                raise httpErrors.Forbidden()
            patchData["user_type"] = data["user_type"]
        if "blocked" in data:
            if not isinstance(data["blocked"], bool):
                raise httpErrors.BadRequest("Invalid value for blocked")
            patchData["blocked"] = data["blocked"]

    if not bool(patchData):
        raise httpErrors.BadRequest("No valid fields to update")

    db.updateOne("users", {"user_name": user_name}, {"$set": patchData})
    if "user_type" in patchData:
        db.updateOne("clients", {"client_id": "wf_" + user_name}, {
            "$set": {
                "default_scopes":
                " ".join(app.config["security_roles"][patchData["user_type"]])
            }
        })

    # remove all associated tokens when blocking user
    if "blocked" in patchData and patchData["blocked"]:
        db.deleteMany(
            "tokens",
            {"client_id": {
                "$in": ["wf_{}".format(user_name), user_name]
            }})

    return db.getOne("users", {"user_name": user_name}, USER_EXCLUDE), 200


def get_swagger_redirect():
    """
    Returns configured swagger redirect uris

    :return: list of uris
    """

    user = get_user_from_token(USER_EXCLUDE)

    if user is None:
        raise httpErrors.OAuthTokenNotFound()

    result = db.getOne("clients", {"client_id": "admin"},
                       {"redirect_uris": True})

    if result is None:
        raise httpErrors.InternalServerError()

    return {"redirect_uris": result["redirect_uris"]}, 200


def patch_swagger_redirect():
    """
    Update swagger redirect uris
    
    :return: updated uris
    """
    user = get_user_from_token(USER_EXCLUDE)

    if user is None:
        raise httpErrors.OAuthTokenNotFound()

    if user["user_type"] != "admin":
        raise httpErrors.Forbidden()

    def validate_redirect_uris(uris):
        pattern = re.compile(
            r'^(https?)://([a-zA-Z0-9-.]+):(\d+)/api/v1/ui/oauth2-redirect\.html$'
        )

        uris = re.split(r'[ \t\n]+', uris.strip())

        for uri in uris:
            if not pattern.match(uri):
                return False
        return True

    data = request.get_json()

    if "redirect_uris" not in data or not validate_redirect_uris(
            data["redirect_uris"]):
        raise httpErrors.BadRequest("Missing or invalid redirect_uris")

    #remove tabs/newlines and duplicate spaces
    redirect_uris = " ".join(data["redirect_uris"].split())

    db.updateMany("clients", {}, {"$set": {"redirect_uris": redirect_uris}})

    return {}, 204
