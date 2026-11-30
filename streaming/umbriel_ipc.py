"""One Umbriel IPC exchange as the logged-in account, over its compositor's socket."""

import json
import os
import re
import socket
import stat
import struct
import sys
from pathlib import Path


def exchange(uid, pid, display, command, args, *, runtime_parent=Path("/run/user")):
    if os.geteuid() != uid or uid < 1000 or not re.fullmatch(r"wayland-[0-9]+", display):
        raise ValueError("invalid ordinary Wayland login")
    runtime = runtime_parent / str(uid)
    path = runtime / ("umbriel-" + display + ".sock")
    info = runtime.lstat()
    if runtime.resolve() != runtime or not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
        raise ValueError("invalid Umbriel runtime directory")
    info = path.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != uid:
        raise ValueError("invalid Umbriel IPC socket")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(3)
        conn.connect(str(path))
        creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        actual_pid, actual_uid, _ = struct.unpack("3i", creds)
        if (actual_pid, actual_uid) != (pid, uid):
            raise ValueError("Umbriel IPC peer differs from the active compositor")
        conn.sendall(json.dumps({"cmd": command, "args": args}).encode() + b"\n")
        with conn.makefile("rb") as reader:
            line = reader.readline(2 * 1024 * 1024)
        if not line.endswith(b"\n"):
            raise ValueError("invalid Umbriel IPC response length")
        return json.loads(line)


if __name__ == "__main__":
    try:
        print(json.dumps(exchange(int(sys.argv[1]), int(sys.argv[2]), *sys.argv[3:5], sys.argv[5:])))
    except (OSError, ValueError):
        sys.exit(1)
