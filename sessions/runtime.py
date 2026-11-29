"""Run and verify a physical Wayland login on the factory DGX OS."""

import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from . import GREETD_USER_PAM
from .graphics import factory_environment, gpu, require

DESKTOP = {"hyprland": "Hyprland", "noctalia": "Umbriel"}
BUS = "/usr/bin/gdbus"
LOGIN = "/usr/bin/loginctl"
SYSTEM = "/usr/bin/systemctl"
BUNDLE = Path(__file__).resolve().parents[3]
RUNTIME_TOOLS = Path(__file__).with_name("tools.json")


def run(*args, env=None, timeout=12):
    result = subprocess.run(
        args, capture_output=True, text=True, env=env, timeout=timeout, check=False
    )
    require(
        result.returncode == 0,
        f"{Path(args[0]).name} {args[1] if len(args) > 1 else ''} failed",
    )
    return result.stdout.strip()


def login_session():
    session = os.environ.get("XDG_SESSION_ID", "")
    require(
        re.fullmatch(r"[a-zA-Z0-9_-]+", session),
        "a local graphical logind session is required",
    )
    properties = ("User", "Class", "Remote", "Type", "Seat", "Active", "Service")
    raw = run(
        LOGIN, "show-session", session, *(f"--property={name}" for name in properties)
    )
    login = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
    require(
        login.get("User") == str(os.getuid())
        and login.get("Class") == "user"
        and login.get("Remote") == "no"
        and login.get("Type") == "wayland"
        and login.get("Seat") == "seat0"
        and login.get("Service") in ("gdm-password", "gdm-autologin", GREETD_USER_PAM),
        "expected a local seat0 Wayland login through GDM or greetd",
    )
    return login


def other_graphical_login():
    # Ubuntu desktop sessions of the same UID share a D-Bus and a portal
    # broker even on different VTs. Keep an existing desktop's routing intact.
    current = os.environ.get("XDG_SESSION_ID")
    for row in run(LOGIN, "list-sessions", "--no-legend", "--no-pager").splitlines():
        fields = row.split()
        if len(fields) < 2 or fields[0] == current or fields[1] != str(os.getuid()):
            continue
        facts = run(
            LOGIN, "show-session", fields[0], "-pType", "-pState", "-pClass"
        ).splitlines()
        if (
            "Class=user" in facts
            and "State=closing" not in facts
            and {"Type=wayland", "Type=x11"}.intersection(facts)
        ):
            return True
    return False


def runtime_dir():
    directory = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
    require(
        directory == Path("/run/user") / str(os.getuid()),
        "unexpected login runtime directory",
    )
    info = directory.lstat()
    require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and not info.st_mode & 0o077,
        "expected a private logind runtime directory",
    )
    return directory


def checked_environment(kind, work, tools):
    devices, loader = factory_environment(work / "driver", tools)
    require(
        Path("/etc/pam.d/login").is_file(), "Ubuntu login PAM policy is unavailable"
    )
    env = dict(os.environ)
    # Scope driver loading and desktop application discovery to this login.
    env.update(loader)
    data_dirs = env.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    env.update(
        XDG_CURRENT_DESKTOP=DESKTOP[kind],
        XDG_SESSION_TYPE="wayland",
        NOCTALIA_PAM_HELPER_PATH=tools["pamHelper"],
        XDG_DATA_DIRS=f"{BUNDLE}/share:{tools['dataDirs']}:{data_dirs}",
        PATH=f"{BUNDLE}/bin:{tools['binDirs']}:"
        + env.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
    )
    if kind == "hyprland":
        env["AQ_DRM_DEVICES"] = str(devices["card"])
    else:
        env["WLR_DRM_DEVICES"] = str(devices["card"])
    return env


def managed_child(argv, env, *, socket_path=None):
    # Keep the graphics bridge alive for the child and reap it on logout.
    # GDM/logind own the seat and the surrounding session cgroup.
    socket_identity = socket_path.stat() if socket_path is not None else None
    child = subprocess.Popen(argv, env=env)
    previous = {}
    try:
        for signum in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
            previous[signum] = signal.signal(
                signum, lambda received, _frame: child.send_signal(received)
            )
        if socket_path is None:
            return child.wait()
        while True:
            try:
                return child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    if os.path.samestat(socket_identity, socket_path.stat()):
                        continue
                except FileNotFoundError:
                    pass
                return 0  # This compositor exited or its socket was replaced.
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def launch(kind, tools):
    login_session()
    require(
        not other_graphical_login(),
        "log out of the other graphical session for this account first",
    )
    runtime = runtime_dir()
    with tempfile.TemporaryDirectory(prefix="sparkwerx-session-", dir=runtime) as name:
        env = checked_environment(kind, Path(name), tools)
        if kind == "hyprland":
            argv = [
                tools["startHyprland"],
                "--no-nixgl",
                "--",
                "-c",
                str(BUNDLE / "share/sparkwerx/hyprland.lua"),
            ]
        else:
            # Direct PAM-session process retains logind's physical seat. The
            # upstream systemd launcher needs NixOS user unit registration.
            argv = [
                tools["umbriel"],
                "-c",
                str(BUNDLE / "share/sparkwerx/umbriel.toml"),
            ]
        token = uuid.uuid4().hex
        env.update(SPARKWERX_SESSION_TOKEN=token, SPARKWERX_SESSION_BUNDLE=str(BUNDLE))
        try:
            return managed_child(argv, env)
        finally:
            # Prevent a lingering user manager from serving this desktop's portal
            # configuration to the next GNOME login. Its own login imports fresh values.
            try:
                activation = run(SYSTEM, "--user", "show-environment").splitlines()
                if (
                    f"SPARKWERX_SESSION_TOKEN={token}" in activation
                    and not other_graphical_login()
                    and any(
                        row.lower() == "xdg_current_desktop=" + DESKTOP[kind].lower()
                        for row in activation
                    )
                ):
                    run(SYSTEM, "--user", "stop", "xdg-desktop-portal.service")
                    run(
                        "/usr/bin/dbus-update-activation-environment",
                        "--systemd",
                        "SPARKWERX_SESSION_TOKEN=",
                        "SPARKWERX_SESSION_BUNDLE=",
                        "UMBRIEL_SOCKET=",
                        "HYPRLAND_INSTANCE_SIGNATURE=",
                        "WAYLAND_DISPLAY=",
                        "XDG_CURRENT_DESKTOP=",
                    )
            except (OSError, ValueError, subprocess.SubprocessError):
                print(
                    "Session ended before portal cleanup could be verified.",
                    file=sys.stderr,
                )


def desktop():
    names = os.environ.get("XDG_CURRENT_DESKTOP", "").lower().split(":")
    choices = [key for key, value in DESKTOP.items() if value.lower() in names]
    require(len(choices) == 1, "select a SparkWerx Wayland desktop first")
    return choices[0]


def session_start(tools):
    # Both compositors call this once after the real socket is accepting clients.
    kind = desktop()
    runtime = runtime_dir()
    display = os.environ.get("WAYLAND_DISPLAY", "")
    require(
        re.fullmatch(r"wayland-\d+", display) and (runtime / display).is_socket(),
        "the compositor has no live Wayland socket",
    )
    names = [
        "XDG_CURRENT_DESKTOP",
        "XDG_SESSION_TYPE",
        "WAYLAND_DISPLAY",
        "SPARKWERX_SESSION_TOKEN",
        "SPARKWERX_SESSION_BUNDLE",
    ]
    ipc = "HYPRLAND_INSTANCE_SIGNATURE" if kind == "hyprland" else "UMBRIEL_SOCKET"
    if os.environ.get(ipc):
        names.append(ipc)
    run("/usr/bin/dbus-update-activation-environment", "--systemd", *names)
    # Reload the broker's desktop choice if it survived a previous login.
    # An inactive broker still starts on demand through the normal user bus.
    run(SYSTEM, "--user", "--no-block", "try-restart", "xdg-desktop-portal.service")
    os.execv(tools["shell"], [tools["shell"]])


def portal(name, tools):
    kind = desktop()
    require(
        name == "luciole"
        or name == {"hyprland": "hyprland", "noctalia": "umbriel"}[kind],
        "this portal belongs to another desktop",
    )
    # D-Bus activates backends outside the compositor process tree. Provide the
    # same factory driver in its own lifetime instead of importing LD_LIBRARY_PATH
    # into the account's shared systemd manager and GNOME activation environment.
    with tempfile.TemporaryDirectory(
        dir=runtime_dir(), prefix="sparkwerx-portal-"
    ) as tmp:
        env = checked_environment(kind, Path(tmp), tools)
        argv = [tools["portals"][name]]
        if name == "luciole":
            argv.append("--file-chooser-service")
        display = env.get("WAYLAND_DISPLAY", "")
        require(
            re.fullmatch(r"wayland-\d+", display),
            "missing compositor socket for portal activation",
        )
        socket_path = runtime_dir() / display
        require(
            socket_path.is_socket(), "the requested compositor socket is unavailable"
        )
        return managed_child(argv, env, socket_path=socket_path)


def compositor_connectors(kind, rows):
    require(isinstance(rows, list), "unexpected compositor output reply")
    if kind == "hyprland":
        return {
            r["name"]
            for r in rows
            if not r.get("disabled", False)
            and r.get("width", 0) > 0
            and r.get("height", 0) > 0
        }
    return {
        r["name"] for r in rows if r.get("enabled") is True and r.get("powered") is True
    }


def interfaces(bus, path):
    xml = run(
        BUS, "introspect", "--session", "--dest", bus, "--object-path", path, "--xml"
    )
    return {el.get("name") for el in ET.fromstring(xml).findall("interface")}


def verify(tools):
    kind = desktop()
    require(
        os.environ.get("SPARKWERX_SESSION_BUNDLE") == str(BUNDLE),
        "log into the currently registered SparkWerx bundle before verifying it",
    )
    login = login_session()
    require(login.get("Active") == "yes", "selected login is not the active seat")
    node = gpu()["card"]
    rows = json.loads(
        run(tools["hyprctl"], "-j", "monitors")
        if kind == "hyprland"
        else run(tools["umbriel"], "outputs", "--json")
    )
    connected = {
        p.parent.name.removeprefix(node.name + "-")
        for p in Path("/sys/class/drm").glob(node.name + "-*/status")
        if p.read_text().strip() == "connected"
    }
    require(
        connected & compositor_connectors(kind, rows),
        "no active compositor output matches a physical GB10 connector",
    )
    # Verify also works from an application launched by D-Bus, which may not
    # inherit the compositor's driver bridge.
    with tempfile.TemporaryDirectory(
        dir=runtime_dir(), prefix="sparkwerx-check-"
    ) as name:
        env = checked_environment(kind, Path(name), tools)
        renderer = run(
            str(BUNDLE / "libexec/sparkwerx-egl-check"), env=env
        ).splitlines()
        require(
            len(renderer) == 2 and "NVIDIA" in renderer[0] and "GB10" in renderer[1],
            "Wayland client EGL did not report the NVIDIA GB10 renderer",
        )
    run(tools["shell"], "msg", "log-level-status")
    run(tools["files"], "--version")
    path = "/org/freedesktop/portal/desktop"
    front = interfaces("org.freedesktop.portal.Desktop", path)
    require(
        {"org.freedesktop.portal.FileChooser", "org.freedesktop.portal.ScreenCast"}
        <= front,
        "the desktop portal lacks the file chooser or screen sharing interface",
    )
    backend = {"noctalia": "umbriel", "hyprland": "hyprland"}[kind]
    for provider, interface in ((backend, "ScreenCast"), ("luciole", "FileChooser")):
        require(
            "org.freedesktop.impl.portal." + interface
            in interfaces("org.freedesktop.impl.portal.desktop." + provider, path),
            f"{provider} portal failed to activate the requested interface",
        )
    return {
        "desktop": DESKTOP[kind],
        "seat": "seat0",
        "driverRenderer": renderer[1],
        "shellIpc": True,
        "fileManager": True,
        "screenCastBackend": backend,
        "fileChooserBackend": "luciole",
    }


def entry(action):
    try:
        tools = json.loads(RUNTIME_TOOLS.read_text())
        if action == "start":
            session_start(tools)
        if action == "verify":
            print(json.dumps(verify(tools), indent=2))
            return 0
        if action.startswith("portal-"):
            return portal(action.removeprefix("portal-"), tools)
        require(action in DESKTOP, "unknown local session action")
        return launch(action, tools)
    except (
        OSError,
        ValueError,
        KeyError,
        subprocess.SubprocessError,
        ET.ParseError,
    ) as error:
        print(f"SparkWerx session: {error}", file=sys.stderr)
        return 1
