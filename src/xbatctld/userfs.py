"""
File system access on behalf of a user.

All operations are executed with the UID/GID of the user instead of the privileges of the service,
therefore only files the user is permitted to access can be read or modified.
"""

import logging
import subprocess

logger = logging.getLogger("xbatctld")

TIMEOUT = 30
MAX_READ_BYTES = 8 * 1024 * 1024
ENVIRONMENT = {"PATH": "/usr/bin:/bin"}


def _run(uid, gid, args, data=None):
    uid = int(uid)
    gid = int(gid)

    if uid <= 0 or gid < 0:
        logger.error("Refusing file system access for UID %s", uid)
        return None

    try:
        return subprocess.run(args,
                              input=data,
                              capture_output=True,
                              user=uid,
                              group=gid,
                              extra_groups=[],
                              cwd="/",
                              env=ENVIRONMENT,
                              timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError) as e:
        logger.error("File system access as UID %s failed - %s", uid, e)
    return None


def make_directory(path, uid, gid, mode=0o755):
    """Creates directory (parent must exist) and sets permissions."""
    result = _run(uid, gid, [
        "/bin/sh", "-c", '[ -d "$1" ] || mkdir -- "$1"; chmod "$2" -- "$1"',
        "sh",
        str(path),
        format(mode, "o")
    ])
    return result is not None and result.returncode == 0


def write_file(path, data, uid, gid, mode=0o755):
    """Writes data to file and sets permissions."""
    result = _run(
        uid, gid,
        ["/bin/sh", "-c", 'cat > "$1" && chmod "$2" -- "$1"', "sh",
         str(path),
         format(mode, "o")], data.encode())
    if result is None or result.returncode != 0:
        logger.error("Error writing to '%s'", path)
        return False
    return True


def read_file(path, uid, gid):
    """Returns content of file or None if it is not readable for the user."""
    result = _run(uid, gid,
                  ["head", "-c", str(MAX_READ_BYTES), "--",
                   str(path)])
    if result is None or result.returncode != 0:
        return None
    return result.stdout.decode(errors="replace")
