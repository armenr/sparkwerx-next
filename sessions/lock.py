"""Serialize local session registration and display-manager transitions."""

import fcntl
import os
import stat
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def host_lock(path=Path("/run/lock/sparkwerx-sessions.lock")):
    fd = os.open(path, os.O_CLOEXEC | os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or info.st_nlink != 1
        ):
            raise RuntimeError(
                "unexpected session lock owner, file type or permissions"
            )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("another local session change is in progress") from error
        yield
    finally:
        os.close(fd)
