import logging
import os
import re
import shlex

from xbatctld.pipe import execute_on_host
from shared import configuration as app_configuration

logger = logging.getLogger("xbatctld")

VALID_USERNAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.@-]{0,63}$")


def is_valid_username(username):
    return isinstance(username, str) and bool(
        VALID_USERNAME.match(username))


def get_user_info(username):
    """
    Retrieves UID, GID and home directory for given user.
    
    :param username: name of user
    :return: dictionary with UID, GID and home directory.
    """

    if app_configuration.get_build() == "dev" or app_configuration.get_demo():
        return {
            "uidnumber": 1000,
            "gidnumber": 1000,
            "homedirectory": "/home/xbat"
        }

    if not is_valid_username(username):
        logger.error("Rejected invalid user name")
        return None

    quoted = shlex.quote(username)
    [retUid, uid] = execute_on_host("id -u -- {}".format(quoted))
    [retGid, gid] = execute_on_host("id -g -- {}".format(quoted))
    [retHome, home
     ] = execute_on_host("getent passwd -- {} | cut -d: -f6".format(quoted))

    if retUid != 0 or retGid != 0 or retHome != 0 or not uid.isnumeric(
    ) or not gid.isnumeric():
        logger.error(
            "Could not retrieve information for user '%s' from host (uid=%s, gid=%s, homedir=%s).",
            username, uid, gid, home)
        return None

    return {"uidnumber": uid, "gidnumber": gid, "homedirectory": home}


def resolve_user(username):
    """
    Retrieves the current identity of a user from the host.

    The host is the only trusted source for UID, GID and home directory,
    stored user records must not be used for file system access.

    :param username: name of user
    :return: dictionary with uidnumber and gidnumber (int) and homedirectory or None
    """
    info = get_user_info(username)
    if info is None:
        return None
    try:
        uid = int(info["uidnumber"])
        gid = int(info["gidnumber"])
    except (KeyError, TypeError, ValueError):
        return None
    home = info.get("homedirectory")
    if uid <= 0 or gid < 0 or not isinstance(home, str) or not home:
        return None
    return {"uidnumber": uid, "gidnumber": gid, "homedirectory": home}


def get_user_name_by_uid(uid):
    """
    Retrieves user name for given UID.
    
    :param uid: UID of user
    :return: name of user
    """
    [ret,
     username] = execute_on_host("getent passwd -- {} | cut -d: -f1".format(int(uid)))

    if ret != 0:
        logger.error(
            "Could not retrieve username for UID '%s' from host. - %s", uid,
            ret)
        return None

    return username


def dir_owned_by_user(path, username, uid, gid):
    stat = os.stat(path)
    # Get the username associated with the user ID
    owner_name = get_user_name_by_uid(stat.st_uid)
    return stat.st_uid == uid and stat.st_gid == gid and owner_name == username
