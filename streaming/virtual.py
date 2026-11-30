"""Own one explicitly requested, session-bound Umbriel output."""

from contextlib import contextmanager
from dataclasses import replace
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import subprocess
import sys
import time

from sessions.graphics import require
from streaming.seat import active_seat, compositor_environment, run, wayland_endpoint
from streaming.storage import STATE, atomic


NAME = re.compile(r"sparkwerx-[0-9a-f]{24}")
BOOT = Path("/proc/sys/kernel/random/boot_id")
RECORD = STATE / "virtual.json"


@contextmanager
def locked():
    # The main deployment lock can be held while systemd runs ExecStopPost.
    fd = os.open(RECORD.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def start_ticks(pid):
    # /proc/PID/stat field 22 follows a parenthesized name that may contain spaces.
    return (Path("/proc") / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[19]


class UnsupportedDesktop(ValueError):
    pass


def compositor(seat):
    if seat.kind != "wayland" or seat.uid < 1000:
        raise UnsupportedDesktop("virtual output requires a logged-in Umbriel desktop")
    family, facts = compositor_environment(seat.session, seat.uid)
    if family != "umbriel":
        raise UnsupportedDesktop("virtual output requires the current Umbriel compositor")
    pid = int(facts["compositor_pid"])
    require(wayland_endpoint(seat.uid, str(pid)) == (seat.wayland_socket, seat.wayland_inode),
            "the active Umbriel display changed")
    return dict(boot=BOOT.read_text().strip(), session=seat.session, uid=seat.uid, pid=pid, ticks=start_ticks(pid),
                display=Path(seat.wayland_socket).name, inode=seat.wayland_inode)


class Rejected(ValueError):
    """The compositor replied to a command and refused it."""


def ipc(owner, command, *args):
    uid = owner["uid"]
    result = subprocess.run([sys.executable, "-IB", str(Path(__file__).with_name("umbriel_ipc.py")),
                             str(uid), str(owner["pid"]), owner["display"], command, *args],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=5, env={"LC_ALL": "C"},
                            user=uid, group=pwd.getpwuid(uid).pw_gid, extra_groups=[])
    require(result.returncode == 0, "could not verify or reach the session's Umbriel IPC peer")
    reply = json.loads(result.stdout)
    if isinstance(reply, dict) and "err" in reply:
        raise Rejected("Umbriel refused " + command)
    require(isinstance(reply, dict) and "ok" in reply, "invalid Umbriel IPC reply")
    return reply["ok"]


def outputs(owner):
    rows = ipc(owner, "outputs")
    require(isinstance(rows, list) and len(rows) <= 64, "invalid Umbriel outputs")
    layout = {}
    for output in rows:
        name = output["name"]
        require(isinstance(name, str) and name and name not in layout, "ambiguous Umbriel output")
        modes = [(m["width"], m["height"], m["refresh_mhz"]) for m in output["modes"] if m.get("current") is True]
        require(len(modes) == 1 or (not modes and output["enabled"] is False), "ambiguous current output mode")
        layout[name] = dict(enabled=output["enabled"], powered=output["powered"], scale=output["scale"],
                            transform=output["transform"], x=output["position"]["x"], y=output["position"]["y"],
                            w=output["logical_size"]["width"], h=output["logical_size"]["height"],
                            mode=list(modes[0]) if modes else [])
    return layout


def output_configuration(layout):
    """Compare connector configuration across transient DPMS power changes."""
    return {name: {key: value for key, value in row.items() if key != "powered"} for name, row in layout.items()}


def base_layout(layout):
    active = [row for row in layout.values() if row["enabled"]]
    require(active and all(row["x"] >= 0 and row["y"] >= 0 and row["w"] > 0 and row["h"] > 0
                           and row["scale"] == 1 and row["transform"] == "normal" for row in active)
            and min(row["x"] for row in active) == min(row["y"] for row in active) == 0,
            "virtual capture requires an origin-aligned, unrotated 1x attached layout")
    return max(row["x"] + row["w"] for row in active)


def check_output(record, layout, *, creating=False):
    others = layout.copy()
    virtual = others.pop(record["name"], None)
    require(virtual is not None, "the owned virtual output is absent; request attached to restore")
    require(any(row["enabled"] for row in others.values()), "no separate attached output")
    right = base_layout(others)
    width, height, fps = record["mode"]
    require(virtual["enabled"] and virtual["powered"] and virtual["mode"] == [width, height, 1000 * fps]
            and (virtual["x"], virtual["y"], virtual["w"], virtual["h"]) == (right, 0, width, height)
            and virtual["scale"] == 1 and virtual["transform"] == "normal",
            "Umbriel has not exposed the requested independent 1x output to the right of the attached display")
    if creating:
        require(output_configuration(others) == output_configuration(record["before"]),
                "attached output configuration changed during virtual output creation")


def validate_mode(width, height, fps):
    require(320 <= width <= 8192 and 200 <= height <= 8192 and width % 2 == height % 2 == 0
            and width * height <= 8192 * 4320 and 1 <= fps <= 120,
            "use even dimensions within 320x200 to 8192x8192, at most 35 megapixels and 1–120 FPS")


def read():
    record = json.loads(RECORD.read_text())
    require(isinstance(record, dict) and NAME.fullmatch(record.get("name", ""))
            and record.get("phase") in ("creating", "restoring", "active", "suspended") and isinstance(record.get("owner"), dict),
            "unrecognized virtual output receipt")
    return record


def save(record):
    atomic(RECORD, json.dumps(record).encode())


def owner_alive(owner):
    try:
        return owner["boot"] == BOOT.read_text().strip() and owner["ticks"] == start_ticks(owner["pid"])
    except (FileNotFoundError, ProcessLookupError):
        return False


def remove_output(record):
    owner = record["owner"]
    alive = owner_alive(owner)
    if alive and record["phase"] != "suspended" and record["name"] in outputs(owner):
        ipc(owner, "output-destroy", record["name"])
        require(record["name"] not in outputs(owner), "Umbriel still lists the owned virtual output")
    return alive


def retire(record):
    remove_output(record)
    RECORD.unlink()


def suspend():
    """Stop the virtual monitor while retaining this login’s explicit source choice."""
    if RECORD.exists():
        with locked():
            if RECORD.exists():
                record = read()
                if remove_output(record):
                    record["phase"] = "suspended"
                    save(record)
                else:
                    RECORD.unlink()


def attached():
    if RECORD.exists():
        with locked():
            if RECORD.exists():
                retire(read())


def activate(seat, width, height, fps):
    validate_mode(width, height, fps)
    mode = [width, height, fps]
    with locked():
        owner = compositor(seat)
        require(active_seat() == seat, "active desktop changed before virtual output preparation")
        require(run("/usr/bin/loginctl", "show-session", seat.session, "-p", "LockedHint", "--value") == "no",
                "unlock the ordinary Umbriel desktop to request a virtual display")
        record = read() if RECORD.exists() else None
        if record and record["owner"] != owner:
            retire(record)
            record = None
        if record:
            require(record["mode"] == mode, "request attached before changing the owned virtual output's mode")
            layout = outputs(owner)
            if record["phase"] == "suspended":
                require(record["name"] not in layout, "the suspended virtual output name is occupied")
                base_layout(layout)
                record.update(before=layout, phase="restoring")
                save(record)
            if record["phase"] == "active":
                check_output(record, layout)
                return record["name"]
        else:
            layout = outputs(owner)
            base_layout(layout)
            name = "sparkwerx-" + secrets.token_hex(12)
            require(name.casefold() not in {n.casefold() for n in layout}, "virtual output name is already occupied")
            record = dict(name=name, mode=mode, before=layout, owner=owner, phase="creating")
            save(record)
        name = record["name"]
        try:
            if name not in layout:
                try:
                    created = ipc(owner, "output-create", name, f"{width}x{height}@{fps}")
                except Rejected:
                    if record["phase"] == "restoring":
                        record["phase"] = "suspended"
                        save(record)
                    else:
                        RECORD.unlink()
                    raise
                require(created == name, "Umbriel did not confirm the requested name")
            deadline = time.monotonic() + 3
            while True:
                try:
                    check_output(record, outputs(owner), creating=True)
                    break
                except ValueError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)
            require(active_seat() == seat, "active desktop changed during virtual output preparation")
            save(dict(record, phase="active"))
            return name
        except (OSError, ValueError, subprocess.SubprocessError):
            if RECORD.exists() and record["phase"] != "suspended":
                alive = remove_output(record)
                if record["phase"] == "restoring" and alive:
                    save(dict(record, phase="suspended"))
                else:
                    RECORD.unlink()
            raise


def same_login(record, seat):
    owner = record["owner"]
    return owner["boot"] == BOOT.read_text().strip() and (owner["session"], owner["uid"], owner["display"],
            owner["inode"]) == (seat.session, seat.uid, Path(seat.wayland_socket).name, seat.wayland_inode)


def select(seat):
    if not RECORD.exists():
        return seat
    with locked():
        if not RECORD.exists():
            return seat
        record = read()
        owner = record["owner"]
        if not same_login(record, seat):
            retire(record)
            return seat
        if record["phase"] == "creating":
            return seat
        require(record["phase"] == "active", "virtual output suspended; request virtual again or choose attached")
        require(compositor(seat) == owner, "virtual capture compositor identity changed")
        require(run("/usr/bin/loginctl", "show-session", seat.session, "-p", "LockedHint", "--value") == "no",
                "virtual capture held while the session is locked")
        check_output(record, outputs(owner))
        return replace(seat, virtual_output=record["name"])
