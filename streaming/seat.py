"""Read the current attached GNOME seat and enrolled Tailscale interface."""

from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess

from lib.tailscale_cli import require_tailscale
from sessions.graphics import require


def run(*argv, input=None):
    result = subprocess.run(argv, text=True, capture_output=True, input=input, timeout=25,
                            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})
    require(result.returncode == 0, f"{Path(argv[0]).name} {argv[1]} failed")
    return result.stdout.strip()


@dataclass(frozen=True)
class Seat:
    session: str
    uid: int
    account: str
    kind: str
    display: str = ""
    authority: str = ""


def tailscale_address():
    status = json.loads(run(require_tailscale(), "status", "--json"))
    require(status.get("BackendState") == "Running" and status.get("Self", {}).get("Online") is True,
            "Tailscale is not online")
    link, = json.loads(run("/usr/sbin/ip", "-j", "-4", "address", "show", "dev", "tailscale0"))
    require(link.get("ifname") == "tailscale0", "Tailscale interface is unavailable")
    addresses = {row["local"] for row in link["addr_info"] if row.get("family") == "inet"}
    valid = [address for address in status["Self"]["TailscaleIPs"] if address in addresses
             and IPv4Address(address) in IPv4Network("100.64.0.0/10")]
    require(len(valid) == 1, "expected one enrolled IPv4 address on tailscale0")
    return valid[0]


def gnome_environment(identifier, uid, root=Path("/")):
    """Accept only GNOME Shell on this session scope or its associated user unit."""
    direct = f"/user.slice/user-{uid}.slice/session-{identifier}.scope"
    user = f"/user.slice/user-{uid}.slice/user@{uid}.service/"
    for proc in (root / "proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if os.readlink(proc / "exe") != "/usr/bin/gnome-shell":
                continue
            owner = re.search(r"^Uid:\s+(\d+)\s+(\d+)", (proc / "status").read_text(), re.M)
            if not owner or any(int(value) != uid for value in owner.groups()):
                continue
            groups = [row.split(":", 2)[-1] for row in (proc / "cgroup").read_text().splitlines()]
            env = dict(item.split(b"=", 1) for item in (proc / "environ").read_bytes().split(b"\0") if b"=" in item)
            if direct in groups or (any(g.startswith(user) for g in groups) and env.get(b"XDG_SESSION_ID") == identifier.encode()):
                return {key: os.fsdecode(env.get(key.encode(), b"")) for key in ("DISPLAY", "XAUTHORITY")}
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
    return None


def active_seat(root=Path("/")):
    login = "/usr/bin/loginctl"
    identifier = run(login, "show-seat", "seat0", "-p", "ActiveSession", "--value")
    require(re.fullmatch(r"[a-zA-Z0-9]+", identifier), "waiting for a local graphical seat")
    raw = run(login, "show-session", identifier, "--no-pager")
    session = dict(row.split("=", 1) for row in raw.splitlines() if "=" in row)
    require(session.get("Id") == identifier and session.get("Seat") == "seat0" and session.get("Active") == "yes"
            and session.get("Remote") == "no" and session.get("Type") in ("x11", "wayland"),
            "active seat is not an attached graphical session")
    uid = int(session["User"])
    user = pwd.getpwuid(uid)
    require(user.pw_name == session.get("Name") and uid > 0, "logind account identity changed")
    role = (session.get("Class"), session.get("Service"))
    greeter = role == ("greeter", "gdm-launch-environment") and user.pw_name == "gdm"
    logged_in = role in (("user", "gdm-password"), ("user", "gdm-autologin"),
                         ("user", "sparkwerx-greetd")) and uid >= 1000
    require(greeter or logged_in, "waiting for GDM or the logged-in GNOME desktop")
    env = gnome_environment(identifier, uid, root)
    # Desktop can be empty on GDM. Its trusted logind record and canonical
    # account-owned Xauthority are sufficient when logind publishes DISPLAY.
    desktop = session.get("Desktop", "").lower()
    known_gnome = re.fullmatch(r"(ubuntu|gnome|gnome-classic)(-(xorg|wayland))?", desktop)
    require(greeter or known_gnome or env is not None, "waiting for the session's GNOME Shell")
    if session["Type"] == "wayland":
        return Seat(identifier, uid, user.pw_name, "wayland")
    display = session.get("Display") or (env or {}).get("DISPLAY")
    require(re.fullmatch(r":[0-9]+(?:\.[0-9]+)?", display or ""), "waiting for the local X display")
    auth = f"/run/user/{uid}/gdm/Xauthority"
    if env:
        require(env["XAUTHORITY"] in ("", auth) and env["DISPLAY"] in ("", display),
                "the session's X display or Xauthority differs from logind")
    path = root / auth.lstrip("/")
    require(path.resolve() == path and stat.S_ISREG(path.lstat().st_mode)
            and path.stat().st_uid == uid and not path.stat().st_mode & 0o077,
            "waiting for the session owner's private GDM Xauthority")
    return Seat(identifier, uid, user.pw_name, "x11", display, auth)
