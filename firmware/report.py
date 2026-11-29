"""Read one protected firmware report locally or over an ordinary management login."""

import json
import os
from pathlib import Path
import stat
import sys


DIRECTORY = Path("/var/lib/sparkwerx-firmware")
REPORT = "status.json"
LIMIT = 1024 * 1024


def read_state(directory=DIRECTORY, required=False):
    flags = os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open("/", flags | os.O_DIRECTORY)
    try:
        for part in directory.relative_to("/").parts:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError("firmware report directory is writable by another account")
        with os.fdopen(os.open(REPORT, flags | os.O_NONBLOCK, dir_fd=fd), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                    or info.st_mode & 0o022 or info.st_size > LIMIT):
                raise ValueError("unsafe firmware report")
            data = stream.read(LIMIT + 1)
    except FileNotFoundError:
        if required:
            raise
        return {"schema": 1}
    finally:
        os.close(fd)
    if len(data) > LIMIT:
        raise ValueError("oversized firmware report")
    state = json.loads(data)
    if not isinstance(state, dict) or type(state.get("schema")) is not int or state["schema"] != 1:
        raise ValueError("unrecognized firmware state")
    return state


if __name__ == "__main__":
    if os.geteuid() == 0:
        sys.exit("firmware peer reports require an ordinary management account")
    print(json.dumps(read_state(required=True)))
