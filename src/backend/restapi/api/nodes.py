import re
from flask import request
from backend.utils.node_benchmarks import normalize_node_benchmarks
from shared import httpErrors
from shared.date import get_current_timestamp, unix_ts_to_datetime_str
from shared.mongodb import MongoDB

db = MongoDB()

VALID_HASH = re.compile(r"^[A-Za-z0-9]{1,128}$")
NODE_FIELDS = ("benchmarkVersion", "benchmarks", "bios", "cpu", "gpu", "memory",
               "os", "system")


def get_all(node_hashes=[]):
    """
    Retrieves node information based on the provided hashes.
    
    :param hashes: List of hashes to filter the nodes by.
    :return: hashes with their corresponding node information
    """
    query_filter = {}

    if len(node_hashes):
        query_filter = {"hash": {"$in": node_hashes}}

    result = db.getMany("nodes", query_filter, {"_id": False})
    if result is None:
        return {}, 200

    return {
        node["hash"]: normalize_node_benchmarks(node)
        for node in result
    }, 200


def register(node_hash: str):
    """
    Registers a hash with the corresponding node information.
    
    :param node_hash: hash of node information.
    :return: hashes with their corresponding node information
    """
    body = request.get_json()

    if not VALID_HASH.match(node_hash) or not isinstance(body, dict):
        raise httpErrors.BadRequest("Invalid node data")

    # only known fields are stored
    data = {k: v for k, v in body.items() if k in NODE_FIELDS}

    data["hash"] = node_hash
    data["lastUpdate"] = get_current_timestamp()

    node = db.getOne("nodes", {"hash": node_hash})

    # check if node already exists even though it should already be in the database due to the jobs register call beforehand
    if node is None:
        db.insertOne("nodes", data)
    # update node information with new system information and benchmarks
    else:
        db.updateOne("nodes", {"hash": node_hash}, {"$set": data})

    return ({
        "hash": data["hash"],
        "lastUpdate": unix_ts_to_datetime_str(data["lastUpdate"])
    }), 200
