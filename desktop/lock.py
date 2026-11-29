"""Serialize desktop transitions across the optional local controllers on Linux."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import stat


@contextmanager
def host_lock(path=Path("/run/sparkwerx-desktop.lock"), *, blocking=False):
    """Hold the root-run controller lock for the handoff or bounded transaction."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise RuntimeError("unexpected desktop lock ownership, permissions or file type")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError as error:
            raise RuntimeError("another desktop transaction is in progress") from error
        yield
    finally:
        os.close(fd)
