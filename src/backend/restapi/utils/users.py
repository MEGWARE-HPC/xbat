from flask import current_app as app

from shared import httpErrors
from shared.auth import get_request_token
from shared.mongodb import MongoDB

db = MongoDB()

PRIVILEGED_USER_TYPES = ("manager", "admin")
FULL_READ_USER_TYPES = ("admin", "manager", "demo")


def get_user_from_token(exclude={}):
    """
    Retrieves user information based on a request token.
    :return: user object or None
    """
    token = get_request_token()
    if token is None or not "user_id" in token:
        app.logger.error("Could not retrieve user information for token")
        raise httpErrors.OAuthTokenNotFound()

    return db.getOne("users", {"_id": token["user_id"]}, exclude)


def get_user_projects(user, projection=None):
    """
    Returns all projects where `user` is a member of

    :param user: user entry
    :param projection: optional MongoDB projection
    :return: list of projects
    """
    project_filter = {}

    if user["user_type"] != "admin" and user["user_type"] != "demo":
        project_filter = {"members": user["user_name"]}

    projects = db.getMany("projects", project_filter, projection or {})

    return list(projects)


def create_user_benchmark_filter(user):
    filters = []
    if user["user_type"] != "admin" and user["user_type"] != "demo":
        filters.append({"issuer": user["user_name"]})

        project_ids = [p["_id"] for p in get_user_projects(user)]

        if len(project_ids):
            filters.append({"sharedProjects": {"$in": project_ids}})

    filterQuery = {}
    if (len(filters)): filterQuery["$or"] = filters

    return filterQuery


def is_privileged_user(user):

    return user is not None and user.get("user_type") in PRIVILEGED_USER_TYPES


def require_privileged_user():
    """
    Returns the requesting user if it is a manager or admin, raises otherwise.
    """
    user = get_user_from_token()
    if not is_privileged_user(user):
        raise httpErrors.Forbidden()
    return user


def has_full_read_access(user):

    return user is not None and user.get("user_type") in FULL_READ_USER_TYPES


def can_create_owned_doc(user):
    """
    Regular users and privileged users can create
    configurations and configuration folders.
    """
    return user is not None and (user.get("user_type") == "user"
                                 or is_privileged_user(user))


def _normalize_project_id(value):
    if isinstance(value, dict):
        value = value.get("_id")

    if value is None or value == "":
        return None

    return str(value)


def normalize_project_id_set(values):
    if values is None:
        return set()

    if not isinstance(values, list):
        raise httpErrors.BadRequest("Invalid sharedProjects")

    result = set()

    for value in values:
        normalized = _normalize_project_id(value)

        if normalized is not None:
            result.add(normalized)

    return result


def get_shareable_project_ids(user):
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


def validate_shared_projects(
    user,
    requested_projects,
    existing_projects=None,
):
    requested_ids = normalize_project_id_set(requested_projects)
    existing_ids = normalize_project_id_set(existing_projects)

    newly_added_ids = requested_ids - existing_ids

    if not newly_added_ids:
        return

    allowed_ids = get_shareable_project_ids(user)

    if not newly_added_ids.issubset(allowed_ids):
        raise httpErrors.Forbidden()


def can_modify_owned_doc(user, owner):
    """
    Regular users can modify their own documents.
    Managers and admins can modify documents owned by others.
    Guest and demo users have read-only access.
    """
    if user is None:
        return False

    if is_privileged_user(user):
        return True

    return (user.get("user_type") == "user" and user.get("user_name") == owner)
