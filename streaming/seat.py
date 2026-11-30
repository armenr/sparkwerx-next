"""Read the current attached graphical seat and enrolled Tailscale interface."""

from dataclasses import dataclass
from datetime import datetime, timezone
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
    wayland_socket: str = ""
    wayland_inode: int = 0
    virtual_output: str = ""
    preset_catalog: bool = False
    physical_output: str = ""


def tailscale_address():
    status = json.loads(run(require_tailscale(), "status", "--json", "--peers=false"))
    require(isinstance(status, dict) and status.get("BackendState") == "Running" and status.get("TUN") is True
            and status.get("HaveNodeKey") is True and not status.get("AuthURL"),
            "Tailscale needs a running, authorized node with a kernel tunnel")
    node = status.get("Self")
    tailnet = status.get("CurrentTailnet")
    # v1.104.7 sets Self.Online from GetInPollNetMap(). The local netmap can
    # still authorize and route traffic while the control long-poll reconnects.
    require(isinstance(node, dict) and node.get("InNetworkMap") is True and isinstance(node.get("ID"), str)
            and node["ID"].strip() and isinstance(tailnet, dict) and isinstance(tailnet.get("Name"), str)
            and tailnet["Name"].strip(), "Tailscale has no current local node and tailnet assignment")
    require(node.get("Expired", False) is False, "the local Tailscale node key has expired")
    if "KeyExpiry" in node:
        expiry = node["KeyExpiry"]
        require(isinstance(expiry, str), "invalid local Tailscale node key expiry")
        try:
            expires = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("invalid local Tailscale node key expiry") from None
        require(expires.tzinfo is not None and expires > datetime.now(timezone.utc),
                "the local Tailscale node key is expired or has no valid expiry timezone")
    assigned = status.get("TailscaleIPs")
    self_ips = node.get("TailscaleIPs")
    require(isinstance(assigned, list) and isinstance(self_ips, list), "Tailscale has no assigned addresses")
    link, = json.loads(run("/usr/sbin/ip", "-j", "-4", "address", "show", "dev", "tailscale0"))
    require(isinstance(link, dict) and link.get("ifname") == "tailscale0" and "UP" in (link.get("flags") or []),
            "Tailscale interface is unavailable or down")
    addresses = {row["local"] for row in link["addr_info"] if row.get("family") == "inet" and row.get("scope") == "global"}
    valid = [address for address in addresses if address in assigned and address in self_ips
             and IPv4Address(address) in IPv4Network("100.64.0.0/10")]
    require(len(valid) == 1, "expected one enrolled IPv4 address on tailscale0")
    return valid[0]


def user_manager_display(identifier, uid):
    """Associate GNOME's shared user-manager process with one graphical login."""
    def properties(action, name, *fields):
        raw = run("/usr/bin/loginctl", action, name, "--all", *(f"--property={field}" for field in fields))
        return dict(row.split("=", 1) for row in raw.splitlines() if "=" in row)

    for _ in range(2):
        user = properties("show-user", str(uid), "Display", "Sessions")
        sessions = set(user.get("Sessions", "").split())
        display = user.get("Display")
        if identifier not in sessions or display not in ("", identifier):
            return False
        sessions.remove(identifier)
        if not sessions:
            return True
        if display != identifier:
            return False
        try:
            for other in sessions:
                if not re.fullmatch(r"[a-zA-Z0-9]+", other):
                    return False
                info = properties("show-session", other, "Id", "User", "Type", "Remote", "Seat", "Class")
                if info.get("Id") != other or info.get("User") != str(uid):
                    return False
                if info.get("Type") == "tty":
                    continue
                if (info.get("Type") == "unspecified" and info.get("Seat") == ""
                        and (info.get("Remote") == "yes" or info.get("Class") in ("manager", "manager-early", "background"))):
                    continue
                return False
            return True
        except ValueError:
            # An SSH session may disappear between the user snapshot and show-session.
            # Re-read the complete list once; an unclassified survivor still holds capture.
            continue
    return False


def compositor_environment(identifier, uid, root=Path("/")):
    """Look for a shipped compositor in this specific login's scope or user unit."""
    direct = f"/user.slice/user-{uid}.slice/session-{identifier}.scope"
    user = f"/user.slice/user-{uid}.slice/user@{uid}.service/"
    for proc in (root / "proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            executable = os.readlink(proc / "exe")
            if executable == "/usr/bin/gnome-shell":
                family = "gnome"
            elif match := re.fullmatch(r"/nix/store/[0-9a-df-np-sv-z]{32}-[\w.+-]+/bin/"
                                       r"(Hyprland|\.Hyprland-wrapped|umbriel|\.umbriel-wrapped)", executable):
                family = match[1].lstrip(".").removesuffix("-wrapped").lower()
            else:
                continue
            owner = re.search(r"^Uid:\s+(\d+)\s+(\d+)", (proc / "status").read_text(), re.M)
            if not owner or any(int(value) != uid for value in owner.groups()):
                continue
            groups = [row.split(":", 2)[-1] for row in (proc / "cgroup").read_text().splitlines()]
            env = dict(item.split(b"=", 1) for item in (proc / "environ").read_bytes().split(b"\0") if b"=" in item)
            member = any(g == direct or g.startswith(direct + "/") for g in groups)
            if not member and any(g.startswith(user) for g in groups):
                session = env.get(b"XDG_SESSION_ID")
                member = session == identifier.encode()
                if not session and family == "gnome" and any(g.startswith(user + "session.slice/") for g in groups):
                    # GNOME can run under the user's systemd manager without a session ID.
                    member = user_manager_display(identifier, uid)
            if member:
                keys = ("DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS")
                observed = {key: os.fsdecode(env.get(key.encode(), b"")) for key in keys}
                return family, dict(observed, compositor_pid=proc.name)
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
    return None, {}


def wayland_endpoint(uid, pid, root=Path("/")):
    """Match one account-owned display socket to the selected compositor's kernel listener."""
    require(pid and pid.isdecimal(), "waiting for a compositor in the active Wayland session")
    runtime = f"/run/user/{uid}"
    directory = root / runtime.lstrip("/")
    info = directory.lstat()
    require(directory.resolve() == directory and stat.S_ISDIR(info.st_mode) and info.st_uid == uid
            and not info.st_mode & 0o077, "unexpected Wayland runtime directory ownership or permissions")
    endpoints = set()
    for row in run("/usr/bin/ss", "-xlpnH").splitlines():
        fields = row.split(maxsplit=8)
        if len(fields) != 9 or fields[:2] != ["u_str", "LISTEN"] or not re.search(rf"\bpid={pid},", fields[8]):
            continue
        name = fields[4]
        if re.fullmatch(rf"{runtime}/wayland-[0-9]+", name):
            info = (root / name.lstrip("/")).lstat()
            if stat.S_ISSOCK(info.st_mode) and info.st_uid == uid:
                endpoints.add((name, info.st_ino))
    require(len(endpoints) == 1, "expected one Wayland listener owned by the active session's compositor")
    return endpoints.pop()


def active_seat(root=Path("/")):
    login = "/usr/bin/loginctl"
    identifier = run(login, "show-seat", "seat0", "-p", "ActiveSession", "--value")
    require(re.fullmatch(r"[a-zA-Z0-9]+", identifier), "waiting for a local graphical seat")
    raw = run(login, "show-session", identifier, "--no-pager")
    session = dict(row.split("=", 1) for row in raw.splitlines() if "=" in row)
    require(session.get("Id") == identifier and session.get("Seat") == "seat0" and session.get("Active") == "yes"
            and session.get("Remote") == "no" and session.get("Scope") == f"session-{identifier}.scope"
            and int(session.get("VTNr") or "0") > 0 and session.get("Type") in ("x11", "wayland"),
            "active seat is not an attached graphical session")
    uid = int(session["User"])
    user = pwd.getpwuid(uid)
    require(user.pw_name == session.get("Name") and uid > 0, "logind account identity changed")
    role = (session.get("Class"), session.get("Service"))
    greeter = role == ("greeter", "gdm-launch-environment") and user.pw_name == "gdm"
    logged_in = role in (("user", "gdm-password"), ("user", "gdm-autologin"),
                         ("user", "sparkwerx-greetd")) and uid >= 1000
    require(role[1] != "sparkwerx-greetd-greeter", "the optional Noctalia login frontend is not qualified for capture")
    require(greeter or logged_in, "waiting for the display manager or an authenticated desktop")
    family, env = compositor_environment(identifier, uid, root)
    # Desktop can be empty on GDM. Its trusted logind record and canonical
    # account-owned Xauthority are sufficient when logind publishes DISPLAY.
    desktop = session.get("Desktop", "").lower()
    known_gnome = re.fullmatch(r"(ubuntu|gnome|gnome-classic)(-(xorg|wayland))?", desktop)
    if session["Type"] == "wayland":
        require(greeter or known_gnome or desktop in ("hyprland", "umbriel", "sparkwerx-hyprland", "sparkwerx-noctalia")
                or family in ("gnome", "hyprland", "umbriel"), "waiting for a supported attached compositor")
        socket, inode = wayland_endpoint(uid, env.get("compositor_pid"), root)
        return Seat(identifier, uid, user.pw_name, "wayland", wayland_socket=socket, wayland_inode=inode)
    require(greeter or known_gnome or family == "gnome", "waiting for GDM or the logged-in GNOME X11 desktop")
    display = session.get("Display") or env.get("DISPLAY")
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
