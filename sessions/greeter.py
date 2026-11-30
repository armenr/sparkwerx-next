"""Trial Noctalia Greeter on the physical seat and preserve Ubuntu GDM recovery."""

import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import pwd
import re
import secrets
import shlex
import stat
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile

from . import GREETD_USER_PAM as USER_PAM
from .lock import host_lock


STATE = Path("/var/lib/sparkwerx-greeter")
LOCK = Path("/run/lock/sparkwerx-sessions.lock")
GCREL = Path("/nix/var/nix/gcroots/sparkwerx-greeter")
SELECTOR = Path("/etc/systemd/system/display-manager.service")
UNIT = "sparkwerx-greeter.service"
UNIT_PATH = SELECTOR.parent / UNIT
NATIVE_SELECTOR = Path("/etc/X11/default-display-manager")
GDM_EXEC = "/usr/sbin/gdm3"
GDM_LINK = re.compile(r"(?:/usr)?/lib/systemd/system/(gdm3?\.service)")
STORE = re.compile(r"/nix/store/[0-9a-df-np-sv-z]{32}-[A-Za-z0-9._+-]+")
SESSION_ID = re.compile(r"[A-Za-z0-9]{1,24}")
COMPOSITOR = re.compile(STORE.pattern + r"/bin/(Hyprland|\.Hyprland-wrapped|umbriel|\.umbriel-wrapped)")
USER = "sparkwerx-greeter"
GREETER_PAM = "sparkwerx-greetd-greeter"
HOME = Path("/var/lib/noctalia-greeter")
SUPPORTED = ("sparkwerx-hyprland.desktop", "sparkwerx-noctalia.desktop")
SESSION_DIRS = (Path("/usr/local/share"), Path("/usr/share"), Path("/run/current-system/sw/share"))
UBUNTU_XORG = Path("/usr/share/xsessions/ubuntu-xorg.desktop")
XORG_NAME = "Ubuntu on Xorg"
NATIVE_XORG = "/usr/bin/X"
XORG_TOOLS = (NATIVE_XORG, "/usr/lib/xorg/Xorg", "/usr/bin/startx", "/usr/bin/xinit", "/usr/bin/xauth")
PAM = (Path("/etc/pam.d") / USER_PAM, Path("/etc/pam.d") / GREETER_PAM)
CONFIG = STATE / "config.toml"
WORKER = STATE / "guard.pyz"
MANAGED = (*PAM, CONFIG, UNIT_PATH, WORKER)
FACTORY_TARGET = "graphical.target"
TIMEOUT = "10min"
FRONTEND_TIMEOUT = 30
DAEMON_LOSS_GRACE = 4
GREETER_EXE = re.compile(STORE.pattern + r"/bin/(noctalia-greeter(?:-compositor)?)")
SAFE_ENV = {"PATH": "/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}


class GreeterError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise GreeterError(message)


def hex_id(value, size):
    return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{size}}}", value) is not None


def digest(data):
    return sha256(data).hexdigest()


def properties(output):
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


def sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic(path, *, bytes_=None, target=None):
    if target is None:
        fd, name = tempfile.mkstemp(dir=path.parent)
        temporary = Path(name)
    else:
        temporary = path.parent / (".sparkwerx-" + secrets.token_hex(16))
        temporary.symlink_to(target)
    try:
        if target is None:
            with os.fdopen(fd, "wb") as output:
                os.fchmod(output.fileno(), 0o644)
                output.write(bytes_)
                output.flush()
                os.fsync(output.fileno())
        temporary.replace(path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def remove(path):
    try:
        path.unlink()
    except FileNotFoundError:
        return
    sync_directory(path.parent)


def worker_payload():
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("__main__.py", "from sessions.greeter import main\nraise SystemExit(main())\n")
        for name in ("__init__", "greeter", "lock"):
            archive.writestr(f"sessions/{name}.py", Path(__file__).with_name(name + ".py").read_bytes())
    return buffer.getvalue()


def timer_name(record):
    return "sparkwerx-greeter-recover-" + record["id"]


def watch_name(record):
    return "sparkwerx-greeter-watch-" + record["id"] + ".service"


def generate(bundle, greeter, gdm, identifier):
    command = shlex.join(["/usr/bin/env", "XDG_DATA_DIRS=/usr/local/share:/usr/share",
                          "SPARKWERX_GREETER_TRIAL=" + identifier, greeter])
    config = f"""[terminal]
vt = 1
switch = true

[general]
source_profile = false
runfile = "/run/sparkwerx-greeter.run"
service = "{USER_PAM}"

[default_session]
command = {json.dumps(command)}
user = "{USER}"
service = "{GREETER_PAM}"
""".encode()
    unit = f"""[Unit]
Description=SparkWerx Noctalia Greeter on seat0 VT1
After=systemd-user-sessions.service systemd-logind.service plymouth-quit-wait.service {gdm} getty@tty1.service
Conflicts={gdm} getty@tty1.service

[Service]
Type=exec
ExecStartPre=/usr/bin/test -c /dev/tty1
ExecStart={bundle}/bin/greetd --config {CONFIG}
Environment=PATH=/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
UnsetEnvironment=LD_PRELOAD LD_LIBRARY_PATH
Restart=on-failure
RestartSec=2s
TimeoutStopSec=15s
""".encode()
    return config, unit


class Host:
    def __init__(self, root=Path("/"), owner=0):
        self.root = root.resolve()
        self.owner = owner

    def path(self, path):
        return self.root / Path(path).relative_to("/")

    def command(self, *argv, check=True):
        result = subprocess.run(argv, text=True, env=SAFE_ENV, capture_output=True, timeout=35)
        if check and result.returncode:
            detail = result.stderr.strip().splitlines()
            raise GreeterError(f"{argv[0]} {argv[1]} failed" + (f" ({detail[0]})" if detail else ""))
        return result.stdout.strip()

    def systemctl(self, *argv, check=True):
        return self.command("/usr/bin/systemctl", *argv, check=check)

    def unit(self, name):
        keys = ("Id", "LoadState", "ActiveState", "SubState", "FragmentPath", "DropInPaths", "Job", "MainPID")
        return properties(self.systemctl("show", *("-p" + key for key in keys), name, check=False))

    def boot(self):
        return uuid.UUID(self.path("/proc/sys/kernel/random/boot_id").read_text().strip()).hex

    def clock_ticks(self):
        return int(time.clock_gettime(time.CLOCK_BOOTTIME) * os.sysconf("SC_CLK_TCK"))

    def platform(self):
        require(sys.platform == "linux" and platform.machine() == "aarch64",
                "run this operation locally on ARM64 Ubuntu 24.04")
        release = self.path("/usr/lib/os-release").read_text()
        require(re.search(r'^ID=(?:ubuntu|"ubuntu")$', release, re.M)
                and re.search(r'^VERSION_ID="?24\.04"?$', release, re.M),
                "the native PAM integration requires Ubuntu 24.04")

    def regular(self, path):
        path = self.path(path)
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        require(stat.S_ISREG(info.st_mode) and info.st_uid == self.owner and not info.st_mode & 0o022,
                f"foreign file at {path}")
        return path.read_bytes()

    def link(self, path):
        path = self.path(path)
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        require(stat.S_ISLNK(info.st_mode) and info.st_uid == self.owner, f"foreign path at {path}")
        return os.readlink(path)

    def record(self):
        directory = self.path(STATE)
        if not os.path.lexists(directory):
            return None
        info = directory.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == self.owner and not info.st_mode & 0o022,
                "unexpected greeter state directory")
        value = self.regular(STATE / "state.json")
        if value is None:
            return None
        record = json.loads(value)
        require(isinstance(record, dict) and record.get("schema") == 1
                and record.get("phase") in ("trial", "confirmed", "rollback")
                and hex_id(record.get("id"), 32) and hex_id(record.get("boot"), 32)
                and type(record.get("startTicks")) is int and record["startTicks"] >= 0
                and isinstance(record.get("factory"), str) and GDM_LINK.fullmatch(record["factory"])
                and isinstance(record.get("bundle"), str) and STORE.fullmatch(record["bundle"]),
                "unrecognized greeter transaction")
        files = record.get("files")
        require(isinstance(files, dict) and set(files) == {str(path) for path in MANAGED}
                and all(hex_id(value, 64) for value in files.values()),
                "unrecognized greeter transaction file ownership")
        require(type(record.get("requireXorg", False)) is bool, "unrecognized greeter confirmation policy")
        require(type(record.get("watchFrontend", False)) is bool, "unrecognized greeter recovery policy")
        if record["phase"] == "confirmed":
            proof = record.get("proof")
            require(isinstance(proof, dict) and proof.get("seat") == "seat0" and proof.get("vt") == 1
                    and proof.get("type") in ("wayland", "x11") and proof.get("pam") == USER_PAM
                    and proof.get("compositor") in ("gnome-shell", "Hyprland", "umbriel")
                    and proof.get("desktopVisible") is True,
                    "the confirmed greeter is missing its physical login proof")
            require(not record.get("requireXorg") or self.proved_native_xorg(proof),
                    "the confirmed greeter is missing its required GNOME Xorg proof")
        return record

    def save(self, record):
        directory = self.path(STATE)
        if not directory.exists():
            directory.mkdir(mode=0o700)
            directory.chmod(0o755)
            sync_directory(directory.parent)
        atomic(self.path(STATE / "state.json"), bytes_=json.dumps(record, sort_keys=True).encode() + b"\n")

    def vendor(self):
        raw = self.link(SELECTOR)
        match = GDM_LINK.fullmatch(raw or "")
        require(match and self.regular(NATIVE_SELECTOR) == (GDM_EXEC + "\n").encode(),
                "the Ubuntu GDM display-manager selectors are unavailable or owned elsewhere")
        gdm = self.unit("display-manager.service")
        require(gdm.get("Id") in ("gdm.service", "gdm3.service") and gdm.get("LoadState") == "loaded"
                and gdm.get("ActiveState") == "active"
                and self.same_gdm(raw, gdm.get("FragmentPath")),
                "the factory GDM service is not active from its vendor unit")
        require(self.systemctl("get-default") == FACTORY_TARGET,
                "this switch requires an existing graphical boot")
        return raw, gdm["Id"]

    def same_gdm(self, first, second):
        return (GDM_LINK.fullmatch(first or "") and GDM_LINK.fullmatch(second or "")
                and self.path(first).resolve() == self.path(second).resolve())

    def idle(self):
        require(self.property_values("show-seat", "seat0", "CanGraphical").get("CanGraphical") == "yes"
                and all(stat.S_ISCHR(self.path(f"/dev/tty{vt}").stat().st_mode) for vt in (0, 1)),
                "seat0, a graphical seat and the native VT are required")
        rows = self.command("/usr/bin/loginctl", "list-sessions", "--no-legend", "--no-pager")
        for row in rows.splitlines():
            identifier = row.split()[0]
            session = self.session(identifier)
            if session.get("Seat") != "seat0" or session.get("Class") == "greeter":
                continue
            # Some greetd/PAM versions classify the fixed greeter identity as a
            # user. A real regular desktop on any VT must log out first.
            if session.get("Name") == USER or (session.get("Type") == "tty" and session.get("VTNr") != "1"):
                continue
            raise GreeterError("log out of the physical desktop or tty1 before switching display managers")

    def property_values(self, action, subject, *keys):
        return properties(self.command("/usr/bin/loginctl", action, *("-p" + key for key in keys), subject))

    def session(self, identifier):
        require(SESSION_ID.fullmatch(identifier), "invalid logind session ID")
        return self.property_values("show-session", identifier, "User", "Name", "Seat", "Remote", "Class",
                                    "VTNr", "Active", "Type", "Service", "Scope", "Desktop")

    def prove_login(self, identifier, start_ticks):
        props = self.session(identifier)
        expected = {"Seat": "seat0", "Class": "user", "Remote": "no", "VTNr": "1", "Active": "yes",
                    "Service": USER_PAM, "Scope": f"session-{identifier}.scope"}
        require(all(props.get(key) == value for key, value in expected.items())
                and props.get("Name") != USER and props.get("User", "").isdigit()
                and int(props["User"]) >= 1000,
                "log in through the trial greeter in the active local seat0 desktop before confirming")
        require(props.get("Type") in ("wayland", "x11"),
                "logind did not verify a graphical authenticated desktop session")
        compositor = self.prove_graphics(int(props["User"]), identifier, props["Type"], start_ticks)
        return {"seat": "seat0", "vt": 1, "type": props["Type"], "pam": USER_PAM,
                "compositor": compositor}

    def proved_native_xorg(self, proof):
        return proof.get("type") == "x11" and proof.get("compositor") == "gnome-shell"

    def prove_graphics(self, uid, identifier, kind, start_ticks):
        base = f"/user.slice/user-{uid}.slice"
        direct = f"{base}/session-{identifier}.scope"
        gnome = f"{base}/user@{uid}.service/session.slice/"
        listeners = self.listeners()
        shells = []
        servers = []
        for process in self.path("/proc").iterdir():
            if not process.name.isdigit():
                continue
            try:
                executable = os.readlink(process / "exe")
                identity = re.search(r"^Uid:\s+(\d+)\s+(\d+)", (process / "status").read_text(), re.M)
                groups = [line.split(":", 2)[-1] for line in (process / "cgroup").read_text().splitlines()]
                started = int((process / "stat").read_text().rsplit(")", 1)[1].split()[19])
                if not identity or started < start_ticks:
                    continue
                member = any(path == direct or path.startswith(direct + "/") for path in groups)
                compositor = COMPOSITOR.fullmatch(executable)
                native_shell = executable == "/usr/bin/gnome-shell"
                if executable in ("/usr/lib/xorg/Xorg", "/usr/bin/Xorg") and member and int(identity[2]) in (0, uid):
                    if kind == "x11":
                        servers.extend(self.process_sockets(process, listeners))
                elif int(identity[1]) == int(identity[2]) == uid and (native_shell or compositor):
                    if not (member or (native_shell and any(path.startswith(gnome) for path in groups))):
                        continue
                    if kind == "wayland":
                        for path in self.process_sockets(process, listeners):
                            if re.fullmatch(rf"/run/user/{uid}/wayland-\d+", path):
                                info = self.path(path).lstat()
                                if stat.S_ISSOCK(info.st_mode) and info.st_uid == uid:
                                    return "gnome-shell" if native_shell else compositor[1].lstrip(".").removesuffix("-wrapped")
                    elif native_shell:
                        environ = (process / "environ").read_bytes().split(b"\0")
                        for variable in environ:
                            matched = re.fullmatch(rb"DISPLAY=:(\d+)(?:\.\d+)?", variable)
                            if matched:
                                shells.append("/tmp/.X11-unix/X" + matched[1].decode())
            except (OSError, ValueError, IndexError):
                continue
        if kind == "x11" and set(shells).intersection(servers):
            return "gnome-shell"
        raise GreeterError("no live compositor and display socket were verified for this new authenticated desktop")

    def listeners(self):
        result = {}
        for line in self.path("/proc/net/unix").read_text().splitlines()[1:]:
            fields = line.split(maxsplit=7)
            if len(fields) == 8 and fields[3:6] == ["00010000", "0001", "01"]:
                result[f"socket:[{fields[6]}]"] = fields[7]
        return result

    def process_sockets(self, process, listeners):
        return [listeners[fd] for fd in self.socket_fds(process) if fd in listeners]

    def socket_fds(self, process):
        sockets = set()
        for entry in (process / "fd").iterdir():
            try:
                target = os.readlink(entry)
            except FileNotFoundError:
                continue
            if target.startswith("socket:["):
                sockets.add(target)
        return sockets

    def unix_connections(self):
        # Linux iproute2's UNIX diagnostic records identify both peer inodes.
        # The server's accepted stream has the listener's pathname, while the
        # client end usually has no pathname, even for a connected client.
        try:
            rows = self.command("/usr/bin/ss", "-xnH").splitlines()
        except FileNotFoundError:
            raise GreeterError("Ubuntu iproute2's ss is required to verify the greeter display connection") from None
        connections = []
        for row in rows:
            fields = row.split()
            if len(fields) == 8 and fields[:2] == ["u_str", "ESTAB"]:
                path, local, remote = fields[4], fields[5], fields[7]
                connections.append((path, f"socket:[{local}]", f"socket:[{remote}]"))
        return connections

    def frontend_ready(self, record):
        """Match the packaged compositor's listener to its own fresh greeter client."""
        uid = pwd.getpwnam(USER).pw_uid
        listeners = self.listeners()
        clients, servers = {}, {}
        for proc in self.path("/proc").iterdir():
            if not proc.name.isdigit():
                continue
            try:
                kind = GREETER_EXE.fullmatch(os.readlink(proc / "exe"))
                if not kind:
                    continue
                identity = re.search(r"^Uid:\s+(\d+)\s+(\d+)", (proc / "status").read_text(), re.M)
                fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
                if not identity or int(identity[1]) != uid or int(identity[2]) != uid or int(fields[19]) < record["startTicks"]:
                    continue
                env = dict(item.split(b"=", 1) for item in (proc / "environ").read_bytes().split(b"\0") if b"=" in item)
                if record.get("watchFrontend") and env.get(b"SPARKWERX_GREETER_TRIAL") != record["id"].encode():
                    continue
                directory = os.fsdecode(env[b"XDG_RUNTIME_DIR"])
                if not (re.fullmatch(r"/tmp/sparkwerx-greeter-[\w-]+", directory) or directory == f"/run/user/{uid}"):
                    continue
                info = self.path(directory).lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
                    continue
                fds = self.socket_fds(proc)
                if kind[1] == "noctalia-greeter":
                    display = os.fsdecode(env[b"WAYLAND_DISPLAY"])
                    if re.fullmatch(r"wayland-\d+", display):
                        clients.setdefault((fields[1], directory + "/" + display), set()).update(fds)
                else:
                    for fd in fds.intersection(listeners):
                        path = listeners[fd]
                        if Path(path).parent == Path(directory):
                            info = self.path(path).lstat()
                            if stat.S_ISSOCK(info.st_mode) and info.st_uid == uid:
                                servers[(proc.name, path)] = fds
            except (OSError, KeyError, ValueError, IndexError):
                continue  # The session or either process may be turning over.
        candidates = clients.keys() & servers.keys()
        if candidates:
            for path, server, client in self.unix_connections():
                for candidate in candidates:
                    if path == candidate[1] and server in servers[candidate] and client in clients[candidate]:
                        return True
        return False

    def trial_login(self):
        # A confirmed login is a separate, stricter proof. Here we only protect
        # a genuine trial user's session (including an inactive VT or logout).
        rows = self.command("/usr/bin/loginctl", "list-sessions", "--no-legend", "--no-pager")
        for row in rows.splitlines():
            session = self.session(row.split()[0])
            if (session.get("Seat") == "seat0" and session.get("Remote") == "no"
                    and session.get("Service") == USER_PAM and session.get("VTNr") == "1"
                    and session.get("Class") == "user" and session.get("Name") != USER
                    and session.get("User", "").isdigit() and int(session["User"]) >= 1000):
                return True
        return False

    def desktops(self):
        menu = Path("/usr/share/wayland-sessions")
        for name in SUPPORTED:
            require(self.desktop(self.path(menu / name), vendor=False),
                    f"install the current native desktop entry for {name} before switching")
        wayland = any(self.desktop(self.path(menu / name), vendor=True)
                      for name in ("ubuntu.desktop", "ubuntu-wayland.desktop"))
        return wayland, self.xorg_finding()

    def xorg_finding(self):
        stock = self.path(UBUNTU_XORG)
        if self.desktop(stock, vendor=True) != XORG_NAME:
            return f"the native {XORG_NAME} menu entry is missing or unavailable"
        # Upstream v1.7.1 scans every Wayland directory before X11 and shares
        # one case-insensitive title set. Its generic Ubuntu entry cannot
        # prove an X11 choice. Refuse any collision on the distinctive title.
        for kind in ("wayland-sessions", "xsessions"):
            for directory in SESSION_DIRS:
                source = self.path(directory / kind)
                if not source.is_dir():
                    continue
                for candidate in source.glob("*.desktop"):
                    if candidate == stock or not candidate.is_file():
                        continue
                    try:
                        if not candidate.stat().st_mode & stat.S_IROTH:
                            continue
                        title = self.visible_title(properties(candidate.read_text()))
                    except (OSError, UnicodeError):
                        continue
                    if title.casefold() == XORG_NAME.casefold():
                        return f"the {XORG_NAME} menu title conflicts with another installed entry"
        missing = [tool for tool in XORG_TOOLS if not self.user_executable(tool)]
        if missing:
            return "missing native Xorg session tools (" + ", ".join(missing) + ")"
        return None

    def registration(self):
        from . import register

        return register.Registration(register.Host(root=self.root, owner=self.owner))

    def settled_registration(self):
        require(self.registration().status()["status"] == "registered",
                "finish or recover native session registration before switching greeters")

    def gdm_requires_xorg(self):
        route = self.registration().host.wayland_evidence()["sessionRoute"]
        policy = route["effectiveWaylandEnable"]
        require(policy in ("true", "false", "unspecified"),
                "inspect the effective GDM Wayland policy before switching login managers")
        return policy == "false"

    def require_greeter_kms(self):
        from .graphics import require_greeter_kms
        require_greeter_kms(self.root)

    def visible_title(self, fields):
        if any(fields.get(key, "").strip().lower() in ("true", "yes", "1") for key in ("Hidden", "NoDisplay")):
            return ""
        return fields.get("Name", "").strip() if fields.get("Exec", "").strip() else ""

    def user_executable(self, path):
        try:
            mode = self.path(path).stat().st_mode
        except OSError:
            return False
        return stat.S_ISREG(mode) and bool(mode & stat.S_IXOTH)

    def desktop(self, entry, *, vendor):
        if not entry.is_file():
            return ""
        info = entry.stat()
        if info.st_uid != self.owner or info.st_mode & 0o022 or not info.st_mode & stat.S_IROTH:
            return ""
        if not vendor:
            resolved = str(entry.resolve()).removeprefix(str(self.root).rstrip("/"))
            if not re.fullmatch(STORE.pattern + r"/[^\n]+", resolved):
                return ""
        fields = properties(entry.read_text())
        if fields.get("Type") != "Application":
            return ""
        if vendor and ("/usr/bin/gnome-session" not in shlex.split(fields.get("Exec", ""))
                       or not self.user_executable("/usr/bin/gnome-session")
                       or not self.user_executable("/usr/bin/gnome-shell")):
            return ""
        return self.visible_title(fields)

    def package(self, raw):
        require(isinstance(raw, str) and STORE.fullmatch(raw), "choose an immutable session-greeter Nix output")
        manifest = self.regular(Path(raw) / "share/sparkwerx/greeter.json")
        require(manifest is not None, "the selected bundle has no greeter manifest")
        data = json.loads(manifest)
        require(isinstance(data, dict) and data.get("schema") == 1
                and isinstance(data.get("greeter"), str)
                and re.fullmatch(STORE.pattern + r"/bin/noctalia-greeter-session", data["greeter"])
                and os.access(self.path(data["greeter"]), os.X_OK), "the greeter package is incomplete")
        require(data.get("nativeXorg") == NATIVE_XORG
                and os.access(self.path(Path(raw) / "bin/noctalia-greeter-xsession"), os.X_OK),
                "this greeter bundle is missing its Ubuntu Xorg session route")
        daemon = str(Path(raw) / "bin/greetd")
        libraries = self.command("/lib/ld-linux-aarch64.so.1", "--list", daemon)
        require("libpam.so.0 => /" in libraries and "/nix/store/" not in libraries,
                "greetd does not resolve exclusively against the native Ubuntu PAM ABI")
        pam = {}
        for path, name in zip(PAM, ("user", "greeter")):
            content = self.regular(Path(raw) / "share/sparkwerx/pam" / name)
            require(content and b"@include login" in content, "the Ubuntu PAM templates are missing")
            pam[path] = content
        scoped_env = Path(raw) / "share/sparkwerx/pam/session-env.conf"
        login_path = f"{raw}/bin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        require(self.regular(scoped_env) == f"PATH DEFAULT={login_path} OVERRIDE={login_path}\n".encode()
                and f"\nsession required pam_env.so conffile={scoped_env} readenv=0\n".encode() in pam[PAM[0]],
                "the authenticated PAM session cannot resolve the packaged X11 helper")
        require(self.regular("/etc/pam.d/login") is not None, "the Ubuntu native login PAM policy is unavailable")
        return data["greeter"], pam

    def identity(self):
        try:
            pwd.getpwnam(USER)
        except KeyError:
            self.command("/usr/bin/systemd-sysusers", "--inline",
                         f'u {USER} - "SparkWerx greeter" {HOME} /usr/sbin/nologin')
        user = pwd.getpwnam(USER)
        shadow = self.command("/usr/bin/getent", "shadow", USER).split(":")
        require(0 < user.pw_uid < 1000 and user.pw_gid != 0 and user.pw_dir == str(HOME)
                and user.pw_shell == "/usr/sbin/nologin" and os.getgrouplist(USER, user.pw_gid) == [user.pw_gid]
                and len(shadow) > 1 and shadow[1].startswith(("!", "*")), "unexpected greeter account privileges")
        home = self.path(HOME)
        if not os.path.lexists(home):
            home.mkdir(mode=0o700)
            os.chown(home, user.pw_uid, user.pw_gid)
            home.chmod(0o750)
        info = home.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == user.pw_uid and info.st_gid == user.pw_gid
                and stat.S_IMODE(info.st_mode) == 0o750, "the Noctalia Greeter state directory has foreign ownership")

    def surfaces(self, record):
        selector = self.link(SELECTOR)
        require(selector == UNIT or self.same_gdm(selector, record["factory"]),
                "the display-manager selector changed externally")
        require(self.link(GCREL) in (None, record["bundle"]), "the greeter package pin changed externally")
        for path in MANAGED:
            content = self.regular(path)
            require(content is None or digest(content) == record["files"][str(path)],
                    f"greeter-managed file changed externally at {path}")

    def runtime(self, record):
        name = GDM_LINK.fullmatch(record["factory"])[1]
        gdm = self.unit(name)
        greeter = self.unit(UNIT)
        require(gdm.get("ActiveState") == "inactive" and greeter.get("ActiveState") == "active"
                and greeter.get("FragmentPath") == str(self.path(UNIT_PATH)) and not greeter.get("DropInPaths"),
                "the trial greetd unit is not active with GDM stopped")
        return greeter

    def owned_unit(self):
        service = self.unit(UNIT)
        require(service.get("LoadState") == "not-found" or
                (service.get("LoadState") == "loaded" and service.get("FragmentPath") == str(self.path(UNIT_PATH))
                 and not service.get("DropInPaths")), "the managed greetd service is overridden")
        return service.get("LoadState") == "loaded"

    def arm(self, record):
        self.command("/usr/bin/systemd-run", "--quiet", "--on-active=" + TIMEOUT,
                     "--timer-property=AccuracySec=1s", "--property=Restart=on-failure",
                     "--property=RestartSec=5s", "--unit=" + timer_name(record),
                     "/usr/bin/python3", "-I", "-B", str(WORKER), "_rollback", record["id"])
        require(self.timer_waiting(record), "the same-boot automatic GDM fallback could not be armed")
        self.command("/usr/bin/systemd-run", "--quiet", "--collect", "--property=Type=exec",
                     "--property=Restart=on-failure", "--property=RestartSec=2s", "--unit=" + watch_name(record),
                     "/usr/bin/python3", "-I", "-B", str(WORKER), "_watch", record["id"])
        require(self.unit(watch_name(record)).get("ActiveState") == "active", "the trial display guard could not be armed")

    def timer_waiting(self, record):
        timer = self.unit(timer_name(record) + ".timer")
        return timer.get("ActiveState") == "active" and timer.get("SubState") == "waiting"

    def stop_guard(self, record, *, worker=None):
        stem = timer_name(record)
        self.systemctl("stop", stem + ".timer", check=False)
        if worker != "deadline":
            self.systemctl("stop", stem + ".service", check=False)
        if record.get("watchFrontend") and worker != "watch":
            self.systemctl("stop", watch_name(record), check=False)

    def trial_display(self, record):
        service = self.unit(UNIT)
        running = (service.get("ActiveState") == "active" and service.get("FragmentPath") == str(self.path(UNIT_PATH))
                   and not service.get("DropInPaths"))
        if running and self.frontend_ready(record):
            return "frontend"
        if self.trial_login():
            return "login"
        return "starting" if running else "down"

    def watch(self, identifier):
        # Independent of greetd's start/stop transaction. Never hold the shared
        # lock while polling or request a blocking stop of our own systemd unit.
        last_usable = time.monotonic()
        while True:
            record = self.record()
            if not record or record["id"] != identifier or record["phase"] == "confirmed" or record["boot"] != self.boot():
                return
            # A previous restore can have committed its intent before a failed
            # GDM start. The same guard can finish it after systemd's retry.
            display = self.trial_display(record) if record["phase"] == "trial" else "rollback"
            if display in ("frontend", "login"):
                last_usable = time.monotonic()
            elif display == "rollback" or time.monotonic() - last_usable >= (FRONTEND_TIMEOUT if display == "starting" else DAEMON_LOSS_GRACE):
                try:
                    with host_lock(self.path(LOCK)):
                        if self.record() == record and (display == "rollback" or self.trial_display(record) == display):
                            self.restore(record, worker="watch")
                            return
                except RuntimeError as error:
                    if not isinstance(error.__cause__, BlockingIOError):
                        raise
            time.sleep(1)

    def apply(self, bundle, *, console_ready):
        require(console_ready is True, "an independent root-capable console is required")
        require(self.record() is None, "an existing greeter transaction requires status or rollback")
        factory, gdm = self.vendor()
        self.idle()
        self.settled_registration()
        self.require_greeter_kms()
        self.unix_connections()
        wayland, xorg_finding = self.desktops()
        require_xorg = self.gdm_requires_xorg()
        require(not require_xorg or xorg_finding is None,
                f"GDM explicitly disables Wayland and its Xorg route is unavailable ({xorg_finding}). Keep vendor GDM.")
        require(wayland or xorg_finding is None, "no usable stock Ubuntu GNOME entry was found. Keep vendor GDM.")
        require(self.unit(UNIT).get("LoadState") == "not-found" and all(self.regular(path) is None for path in MANAGED)
                and self.link(GCREL) is None, "a foreign greetd, PAM or pin configuration occupies the optional paths")
        native = self.unit("greetd.service")
        require(native.get("LoadState") == "not-found" or native.get("ActiveState") == "inactive"
                and native.get("Job") in (None, "", "0"), "another greetd service is active or queued")
        greeter, files = self.package(bundle)
        identifier = secrets.token_hex(16)
        files[CONFIG], files[UNIT_PATH] = generate(bundle, greeter, gdm, identifier)
        files[WORKER] = worker_payload()
        record = {"schema": 1, "id": identifier, "phase": "trial", "boot": self.boot(),
                  "factory": factory, "bundle": bundle, "startTicks": self.clock_ticks(), "requireXorg": require_xorg,
                  "watchFrontend": True,
                  "files": {str(path): digest(content) for path, content in files.items()}}
        self.save(record)
        try:
            atomic(self.path(GCREL), target=bundle)
            self.identity()
            for path, content in files.items():
                atomic(self.path(path), bytes_=content)
            self.systemctl("daemon-reload")
            expected = self.unit(UNIT)
            require(expected.get("FragmentPath") == str(self.path(UNIT_PATH)) and not expected.get("DropInPaths"),
                    "the managed greetd unit is overridden")
            self.arm(record)
            require(self.vendor()[0] == factory, "the factory display-manager selector changed during preparation")
            require(self.gdm_requires_xorg() == require_xorg, "GDM's Wayland policy changed during preparation")
            self.idle()
            self.require_greeter_kms()
            self.systemctl("start", UNIT)
            deadline = time.monotonic() + FRONTEND_TIMEOUT
            while True:
                self.runtime(record)
                if self.frontend_ready(record):
                    display = "frontend"
                    break
                if self.trial_login():
                    # A very quick sign-in can supersede the greeter between
                    # samples. Preserve its session and require the usual proof.
                    display = "login"
                    break
                require(time.monotonic() < deadline, "the Noctalia frontend and its Wayland listener did not become ready")
                time.sleep(0.5)
            require(self.trial_guards(record), "the trial recovery guards are unavailable")
        except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt):
            self.restore(record)
            raise
        return display

    def confirm(self, identifier, *, desktop_visible):
        require(desktop_visible is True, "confirm that the selected desktop is visible on the physical monitor")
        record = self.record()
        require(record and record["phase"] == "trial" and self.boot() == record["boot"],
                "a trial from the current boot is required before confirmation")
        self.surfaces(record)
        require(self.link(SELECTOR) == record["factory"] and self.trial_guards(record),
                "the original boot selector and armed timer must remain in place until confirmation")
        require(all(self.regular(path) is not None for path in MANAGED) and self.link(GCREL) == record["bundle"],
                "the greeter trial assets are incomplete")
        self.runtime(record)
        proof = dict(self.prove_login(identifier, record["startTicks"]), desktopVisible=True)
        require_xorg = record.get("requireXorg", False) or self.gdm_requires_xorg()
        require(not require_xorg or self.proved_native_xorg(proof),
                f"confirm from a visible {XORG_NAME} login to retain a greeter on this GDM policy")
        require(self.trial_guards(record), "a trial recovery guard became unavailable during verification")
        # Record the accepted physical proof before publishing the boot alias.
        # A power cut before either write still boots GDM or a proven greeter.
        record = dict(record, phase="confirmed", proof=proof, requireXorg=require_xorg)
        self.save(record)
        try:
            atomic(self.path(SELECTOR), target=UNIT)
            self.systemctl("daemon-reload")
            require(self.unit("display-manager.service").get("Id") == UNIT,
                    "systemd did not select the confirmed greeter for the next boot")
        except (OSError, ValueError, subprocess.SubprocessError):
            self.restore(record)
            raise
        self.stop_guard(record)

    def trial_guards(self, record):
        return self.timer_waiting(record) and (not record.get("watchFrontend")
                                               or self.unit(watch_name(record)).get("ActiveState") == "active")

    def restore(self, record, *, worker=None):
        self.surfaces(record)
        require(self.regular(NATIVE_SELECTOR) == (GDM_EXEC + "\n").encode(),
                "the Ubuntu display-manager selection changed externally")
        name = GDM_LINK.fullmatch(record["factory"])[1]
        require(self.same_gdm(record["factory"], self.unit(name).get("FragmentPath")),
                "the factory display-manager service was replaced")
        native = self.unit("greetd.service")
        require(native.get("LoadState") == "not-found" or native.get("ActiveState") == "inactive"
                and native.get("Job") in (None, "", "0"), "another greetd service is active or queued")
        self.owned_unit()
        self.save(dict(record, phase="rollback"))
        if self.link(SELECTOR) == UNIT:
            atomic(self.path(SELECTOR), target=record["factory"])
        self.systemctl("daemon-reload")
        if self.owned_unit():
            self.systemctl("stop", UNIT)
        self.systemctl("start", name)
        self.vendor()
        self.stop_guard(record, worker=worker)
        for path in MANAGED:
            remove(self.path(path))
        remove(self.path(GCREL))
        self.systemctl("daemon-reload")
        remove(self.path(STATE / "state.json"))

    def status(self):
        record = self.record()
        if record is None:
            self.vendor()
            print("Ubuntu GDM is active and selected for graphical boot.")
            return
        self.surfaces(record)
        if record["phase"] == "confirmed" and self.link(SELECTOR) == UNIT:
            self.runtime(record)
            proof = record["proof"]
            print(f"Noctalia Greeter is active and selected for boot after a verified seat0 VT1 {proof['type']} login."
                  f" The operator confirmed the visible {proof['compositor']} desktop.")
        elif record["phase"] == "trial" and self.boot() == record["boot"] and self.trial_guards(record):
            display = self.trial_display(record)
            if display == "frontend":
                print("Noctalia Greeter trial active. Ubuntu GDM remains selected for reboot.")
            elif display == "login":
                print("An authenticated trial session is open. Ubuntu GDM remains selected for reboot.")
            else:
                print("Trial display unavailable. Automatic Ubuntu GDM recovery is pending.")
        else:
            if self.boot() != record["boot"] and self.same_gdm(self.link(SELECTOR), record["factory"]):
                self.vendor()
                print("Ubuntu GDM is active and selected following reboot.")
            print("Greeter recovery is pending. Use rollback to verify and restore Ubuntu GDM.")


def require_registration_idle(host=None):
    """Call under the shared host lock before replacing session registrations."""
    host = Host() if host is None else host
    record = host.record()
    require(record is None, "restore vendor GDM before modifying the greeter's registered session set")


def main(argv=None, host=None):
    args = list(sys.argv[1:] if argv is None else argv)
    host = Host() if host is None else host
    try:
        if len(args) == 2 and args[0] == "_watch" and hex_id(args[1], 32):
            require(os.geteuid() == host.owner, "greeter recovery needs root")
            host.watch(args[1])
            return 0
        if len(args) == 2 and args[0] == "_rollback" and hex_id(args[1], 32):
            require(os.geteuid() == host.owner, "greeter recovery needs root")
            with host_lock(host.path(LOCK)):
                record = host.record()
                if record and record["id"] == args[1]:
                    if record["phase"] != "confirmed" or host.same_gdm(host.link(SELECTOR), record["factory"]):
                        host.restore(record, worker="deadline")
            return 0
        parser = argparse.ArgumentParser(prog="sparkwerx sessions greeter", description=__doc__)
        actions = parser.add_subparsers(dest="action")
        actions.add_parser("status", help="read the active and boot display managers")
        plan = actions.add_parser("plan", help="review the optional change while keeping GDM")
        plan.add_argument("--bundle")
        apply = actions.add_parser("apply", help="start a guarded trial on the physical console")
        apply.add_argument("--bundle", required=True)
        apply.add_argument("--console-ready", action="store_true", required=True)
        confirm = actions.add_parser("confirm", help="retain boot selection after an authenticated physical login")
        confirm.add_argument("--session-id", required=True)
        confirm.add_argument("--desktop-visible", action="store_true", required=True,
                             help="confirm that the selected desktop is visible on the physical display")
        actions.add_parser("rollback", help="restore and verify vendor Ubuntu GDM")
        options = parser.parse_args(args)
        host.platform()
        if options.action in (None, "status"):
            host.status()
        elif options.action == "plan":
            host.status()
            wayland, xorg_finding = host.desktops()
            if options.bundle:
                host.package(options.bundle)
            if xorg_finding is None:
                print(f"The {XORG_NAME} menu entry and native Xorg tools are present. A physical login must prove them.")
            else:
                print(f"Direct {XORG_NAME} login is unavailable ({xorg_finding}). Rollback restores GDM's own session menu.")
            if host.gdm_requires_xorg():
                print(f"GDM explicitly disables Wayland. Retaining Noctalia Greeter requires a verified {XORG_NAME} login.")
                require(xorg_finding is None, "keep vendor GDM until its direct Xorg prerequisites are available")
            else:
                require(wayland or xorg_finding is None, "no usable stock Ubuntu GNOME entry was found. Keep vendor GDM.")
            host.require_greeter_kms()
            host.unix_connections()
            print("The trial needs an independent root-capable console, logged-out desktops and an active seat0 display."
                  " GDM remains the boot default until a physical greetd login is verified.")
            print("The ten-minute trial fallback can end a desktop started during the trial."
                  " An independent guard also restores GDM when the trial loses its login display."
                  " Rollback retains the locked greeter account and its appearance state.")
        else:
            require(os.geteuid() == host.owner, "the greeter change requires root on Ubuntu")
            with host_lock(host.path(LOCK)):
                if options.action == "apply":
                    display = host.apply(options.bundle, console_ready=options.console_ready)
                    if display == "frontend":
                        print("Trial active. Noctalia's frontend is connected to its Wayland compositor. Sign in at the physical console.")
                    else:
                        print("An authenticated trial session started during greeter startup.")
                    print("Confirm the visible desktop with its logind session ID.")
                elif options.action == "confirm":
                    host.confirm(options.session_id, desktop_visible=options.desktop_visible)
                    print("Authenticated physical login verified. Noctalia Greeter is selected for boot.")
                else:
                    record = host.record()
                    require(record is not None, "there is no greeter transaction to roll back")
                    if record["phase"] == "confirmed":
                        host.idle()
                    host.restore(record)
                    print("Ubuntu GDM is active and restored as the graphical boot default.")
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
        print(f"Greeter operation failed. {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
