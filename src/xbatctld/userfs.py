"""
File system access on behalf of a user.

All operations are executed with the UID/GID of the user instead of the privileges of the service,
therefore only files the user is permitted to access can be read or modified.
"""

import logging
import subprocess
import sys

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

    result = _run(uid, gid, [
        "/bin/sh", "-c", 'cat > "$1" && chmod "$2" -- "$1"', "sh",
        str(path),
        format(mode, "o")
    ], data.encode())

    if result is None or result.returncode != 0:
        logger.error("Error writing to '%s'", path)
        return False

    return True


def read_file(path, uid, gid):
    """Returns content of file or None if it is not readable for the user."""

    result = _run(
        uid, gid,
        ["head", "-c", str(MAX_READ_BYTES), "--",
         str(path)])

    if result is None or result.returncode != 0:
        return None

    return result.stdout.decode(errors="replace")


def read_regular_file(path, uid, gid, *, not_before=None, root=None):
    """Read a regular file as its owner without silently truncating it.

    Optional timestamp and path checks are executed with the same
    unprivileged user identity as the actual file read.
    """

    script = """
import os
import stat
import sys

path = sys.argv[1]
limit = int(sys.argv[2])
cutoff = float(sys.argv[3]) if sys.argv[3] else None
root = sys.argv[4] or None

try:
    if root is not None:
        resolved_root = os.path.realpath(root)
        resolved_path = os.path.realpath(path)

        if os.path.commonpath(
            [resolved_root, resolved_path]
        ) != resolved_root:
            sys.exit(1)

    if not stat.S_ISREG(os.stat(path).st_mode):
        sys.exit(1)

    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)

    with os.fdopen(fd, "rb") as file:
        metadata = os.fstat(file.fileno())

        if not stat.S_ISREG(metadata.st_mode):
            sys.exit(1)

        if cutoff is not None and metadata.st_mtime < cutoff:
            sys.exit(1)

        if metadata.st_size > limit:
            sys.exit(2)

        data = file.read(limit + 1)

        if len(data) > limit:
            sys.exit(2)

    sys.stdout.buffer.write(data)

except (OSError, ValueError):
    sys.exit(1)
"""

    result = _run(uid, gid, [
        sys.executable, "-I", "-S", "-c", script,
        str(path),
        str(MAX_READ_BYTES), "" if not_before is None else str(not_before),
        "" if root is None else str(root)
    ])

    if result is None:
        return None

    if result.returncode == 2:
        logger.warning("Optional artifact exceeds size limit: %s", path)

        return None

    if result.returncode != 0:
        return None

    return result.stdout.decode("utf-8", errors="replace")
