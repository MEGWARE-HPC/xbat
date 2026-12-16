from flask import request
from shared import httpErrors
from shared.mongodb import MongoDB
from backend.restapi.utils.users import require_privileged_user

db = MongoDB()

COLLECTION_NAME = "settings"
EXCLUDE = {"_id": False}


def get():
    settings = db.getOne(COLLECTION_NAME, {}, EXCLUDE)
    return settings or {}, 200


def patch():
    require_privileged_user()

    body = request.get_json()
    whitelist = body.get("whitelist") if isinstance(body, dict) else None

    if not isinstance(whitelist, dict) or not isinstance(
            whitelist.get("enabled"), bool) or not isinstance(
                whitelist.get("users", []), list) or not all(
                    isinstance(u, str) for u in whitelist.get("users", [])):
        raise httpErrors.BadRequest("Invalid settings")

    # only known settings are stored
    data = {
        "whitelist": {
            "enabled": whitelist["enabled"],
            "users": whitelist.get("users", [])
        }
    }
    res = db.getOne(COLLECTION_NAME, {})

    # remove all tokens of users which are not on whitelist if enabled
    if "whitelist" in data and data["whitelist"]["enabled"]:
        whitelistedUsers = data["whitelist"]["users"]
        users = db.getMany("users", {})
        for user in users:
            if user["user_type"] == "admin": continue
            if user["user_name"] not in whitelistedUsers:
                db.deleteMany("tokens", {"user_id": user["_id"]})

    if res is None:
        db.insertOne(COLLECTION_NAME, data)
    else:
        db.updateOne(COLLECTION_NAME, {"_id": res["_id"]}, {"$set": data})
    return db.getOne(COLLECTION_NAME, {}, EXCLUDE), 200
