"""One operator-requested wake of the verified GNOME Wayland seat."""

import os
from pathlib import Path
import pwd
import re
import subprocess
import time

from sessions.graphics import require, require_greeter_kms
from streaming.seat import active_seat, compositor_environment, wayland_endpoint


BUS = "org.freedesktop.DBus"
MUTTER = "org.gnome.Mutter.DisplayConfig"
DISPLAY = "/org/gnome/Mutter/DisplayConfig"
PROBE = Path(__file__).resolve().parents[3] / "libexec/query-scanout"


def session_bus(seat, address, *args):
    # GDM can use a private dbus-daemon even when the normal user bus also exists.
    endpoint = rf"(?:abstract=/tmp/dbus-[a-zA-Z0-9_-]+|path=(?:/tmp/dbus-[a-zA-Z0-9_-]+|/run/user/{seat.uid}/bus))"
    require(re.fullmatch(rf"unix:{endpoint}(?:,guid=[a-fA-F0-9]{{32}})?", address),
            "the active compositor did not publish a supported local session bus")
    account = pwd.getpwuid(seat.uid)
    require(account.pw_name == seat.account and account.pw_gid != 0, "active session account changed")
    result = subprocess.run(["/usr/bin/busctl", "--address=" + address, "--auto-start=no",
                             "--allow-interactive-authorization=no", "--timeout=2s", *args],
                            user=seat.uid, group=account.pw_gid, extra_groups=[], cwd="/",
                            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, timeout=3, text=True, capture_output=True)
    require(result.returncode == 0, "the active compositor's private display control did not answer")
    return result.stdout.strip()


def current(seat):
    require(active_seat() == seat, "the active seat changed; repeat the wake request")


def active_scanout(card):
    result = subprocess.run([PROBE, card], timeout=2, capture_output=True)
    require(result.returncode in (0, 2), "could not inspect the selected GB10's atomic display state")
    return result.returncode == 0


def wake_display(seat):
    require(seat.kind == "wayland", "wake requires the attached GNOME Wayland desktop or GDM Wayland greeter")
    family, env = compositor_environment(seat.session, seat.uid)
    require(family == "gnome", "on-demand display power control is supported for GNOME and GDM Wayland")
    pid = env["compositor_pid"]
    require(wayland_endpoint(seat.uid, pid) == (seat.wayland_socket, seat.wayland_inode),
            "the display socket no longer belongs to this compositor")
    card = require_greeter_kms()["card"]
    address = env.get("DBUS_SESSION_BUS_ADDRESS", "")
    def call(*args):
        return session_bus(seat, address, *args)
    bus = ("call", BUS, "/org/freedesktop/DBus", BUS)
    reply = re.fullmatch(r's "(:[0-9]+\.[0-9]+)"', call(*bus, "GetNameOwner", "s", MUTTER))
    require(reply, "the active session has no Mutter display owner")
    owner = reply[1]
    require(call(*bus, "GetConnectionUnixProcessID", "s", owner) == "u " + pid,
            "the display control service belongs to a different compositor")
    prop = (owner, DISPLAY, MUTTER, "PowerSaveMode")
    mode = call("get-property", *prop)
    require(mode in ("i 0", "i 1", "i 2", "i 3"), "the active display does not support power control")
    current(seat)
    if mode != "i 0":
        call("set-property", *prop, "i", "0")
    deadline = time.monotonic() + 6
    while True:
        if call("get-property", *prop) == "i 0" and active_scanout(card):
            current(seat)
            return
        require(time.monotonic() < deadline, "display wake did not produce an active GB10 framebuffer")
        time.sleep(0.25)


def retained_capture(seat, child, proc=Path("/proc")):
    state = child.get("ActiveState")
    if state in ("inactive", "failed"):
        return False
    pid = child.get("MainPID", "")
    require(state == "active" and pid.isdecimal() and int(pid) > 0, "capture is changing state; retry shortly")
    process = proc / pid
    owner = re.search(r"^Uid:\s+(\d+)\s+(\d+)", (process / "status").read_text(), re.M)
    env = (process / "environ").read_bytes().split(b"\0")
    require(owner and all(int(n) == seat.uid for n in owner.groups()) and b"XDG_SESSION_TYPE=wayland" in env
            and b"XDG_SESSION_ID=" + seat.session.encode() in env, "capture has not followed the active login yet")
    for thread in (process / "task").iterdir():
        try:
            if (thread / "comm").read_text().strip() == "drm_worker":
                match = re.search(r"^CapPrm:\s*([0-9a-fA-F]+)$", (thread / "status").read_text(), re.M)
                require(match, "could not verify the DRM worker's retained capabilities")
                return bool(int(match[1], 16) & (1 << 21))
        except FileNotFoundError:
            continue
    raise ValueError("the running capture has no identifiable DRM worker yet; retry shortly")
