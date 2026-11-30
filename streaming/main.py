"""Follow the attached graphical seat for a paired Sunshine client."""

import argparse
import fcntl
import grp
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from sessions import graphics
from sessions.graphics import require
from streaming import presets, virtual
from streaming.seat import active_seat, run, tailscale_address
from streaming.wake import current, retained_capture, wake_display
from streaming.storage import GROUP, STATE, atomic, input_grant, prepare_identity, private_state, service_group


MASTER = "sparkwerx-sunshine-seat.service"
CHILD = "sparkwerx-sunshine-capture.service"
DESCRIPTION = "SparkWerx active seat0 capture"
OLD = "sparkwerx-sunshine.service"
CTL = "/usr/bin/systemctl"
RUNTIME = Path("/run/sparkwerx-sunshine-seat")
IDENTITY = RUNTIME / "identity"
UNIT = Path("/etc/systemd/system") / MASTER
WANTED = UNIT.parent / "multi-user.target.wants" / MASTER
PIN = Path("/nix/var/nix/gcroots/sparkwerx-sunshine-seat")
DEPLOY = STATE / "deployment.json"
PKG = re.compile(r"/nix/store/[0-9a-df-np-sv-z]{32}-sparkwerx-sunshine-seat")


def unit_info(name):
    result = subprocess.run([CTL, "show", name, "-pId", "-pDescription", "-pTransient", "-pFragmentPath",
                             "-pDropInPaths", "-pActiveState", "-pLoadState", "-pUnitFileState", "-pJob", "-pMainPID"],
                            text=True, capture_output=True, timeout=10)
    data = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    require(data.get("LoadState") == "not-found" or (result.returncode == 0 and data.get("LoadState")),
            "systemd could not inspect a Sunshine unit")
    return data


def interim_off():
    old = unit_info(OLD)
    require(old.get("ActiveState") in ("inactive", "failed") and old.get("Job") in ("", "0", None)
            and old.get("UnitFileState") not in ("enabled", "enabled-runtime"),
            "stop and disable the interim sparkwerx-sunshine.service before adoption")


def capture_info():
    service = unit_info(CHILD)
    if service["LoadState"] == "not-found":
        return service
    require(service.get("Transient") == "yes" and service.get("Description") == DESCRIPTION
            and not service.get("DropInPaths"), "another service occupies the capture unit")
    return service


def child_state():
    return capture_info().get("ActiveState", "inactive")


def listeners(address, pid):
    """Check exact HTTP and administration listeners plus any other Sunshine TCP binds."""
    expected = {47984: address, 47989: address, 47990: "127.0.0.1", 48010: address}
    seen, owned = set(), set()
    for line in run("/usr/bin/ss", "-H", "-lntp").splitlines():
        fields = line.split(maxsplit=5)
        if len(fields) < 5 or fields[0] != "LISTEN":
            continue
        host, _, port = fields[3].rpartition(":")
        if not port.isdigit() or int(port) not in expected:
            continue
        port = int(port)
        is_worker = pid.isdigit() and int(pid) > 0 and re.search(rf"\bpid={pid},", line)
        if host != expected[port]:
            if is_worker:
                return "unsafe"
            continue
        seen.add(port)
        if is_worker:
            owned.add(port)
    if {47989, 47990} <= owned:
        return "verified"
    return "ownership unverified" if {47989, 47990} <= seen else "waiting"


def stop_capture():
    if child_state() != "inactive":
        run(CTL, "stop", CHILD)


def tools():
    return json.loads((BASE / "tools.json").read_text())


def prepare_bridge(work, selected, *, driver_dir=Path("/usr/lib/aarch64-linux-gnu")):
    release = run("/usr/bin/nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader")
    libraries = graphics.driver_files(driver_dir, release)
    require("libnvidia-encode.so.1" in libraries, "factory NVENC library differs from the active NVIDIA release")
    # Ubuntu's NVENC library needs libnvcuvid even for encode-only sessions.
    for stem in ("libcuda", "libnvcuvid"):
        soname = f"{stem}.so.1"
        target = (driver_dir / soname).resolve(strict=True)
        info = target.stat()
        require(target.parent == driver_dir and target.name == f"{stem}.so.{release}"
                and stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
                f"unexpected factory driver library for {soname}")
        libraries[soname] = target
    env = graphics.bridge(work, libraries, selected["graphics"])
    for path in work.glob("*.json"):
        path.chmod(0o644)
    work.chmod(0o755)
    return env


def configuration(seat, address, devices, x11_backend):
    values = {
        "capture": x11_backend if seat.kind == "x11" else "kms", "encoder": "nvenc",
        "address_family": "ipv4", "bind_address": address, "upnp": "disabled",
        "origin_web_ui_allowed": "pc", "lan_encryption_mode": "2", "wan_encryption_mode": "2",
        "dd_configuration_option": "disabled", "keyboard": "enabled", "mouse": "enabled",
        "controller": "disabled", "file_apps": BASE / "streaming/apps.json",
        "pkey": IDENTITY / "sunshine.key", "cert": IDENTITY / "sunshine.pem",
        "file_state": IDENTITY / "state.json", "credentials_file": IDENTITY / "admin-state.json",
        "log_path": "/run/sparkwerx-sunshine-capture/sunshine.log",
    }
    if seat.preset_catalog:
        values.update(capture="wlr", file_apps=RUNTIME / "presets.json",
                      output_name="strict:" + (seat.physical_output or seat.virtual_output))
    elif seat.virtual_output:
        require(virtual.NAME.fullmatch(seat.virtual_output), "invalid managed virtual output name")
        values.update(capture="wlr", output_name="strict:" + seat.virtual_output)
    if seat.kind == "wayland":
        values["adapter_name"] = devices["renderD"]
    return "".join(f"{k} = {v}\n" for k, v in values.items()).encode()


def capture_args(seat, devices, selected, driver_env):
    env = dict(driver_env, HOME=str(RUNTIME / "home"), XDG_CONFIG_HOME=str(RUNTIME / "home/.config"),
               XDG_CACHE_HOME="/run/sparkwerx-sunshine-capture", XDG_RUNTIME_DIR="/run/sparkwerx-sunshine-capture",
               XDG_SESSION_TYPE=seat.kind, XDG_SESSION_ID=seat.session, XDG_SEAT="seat0")
    kms = seat.kind == "wayland" and not (seat.virtual_output or seat.preset_catalog)
    if seat.preset_catalog:
        env["SPARKWERX_MOONLIGHT_PRESETS"] = "1"
    if seat.virtual_output:
        env["SPARKWERX_VIRTUAL_OUTPUT"] = seat.virtual_output
    props = ["User=" + str(seat.uid), "SupplementaryGroups=" + GROUP + " render",
             "PartOf=" + MASTER, "After=" + MASTER, "NoNewPrivileges=yes", "UMask=0077",
             "ProtectSystem=strict", "ProtectHome=tmpfs", "PrivateTmp=yes", "PrivateMounts=yes", "ProtectKernelModules=yes",
             "ProtectKernelTunables=yes", "ProtectKernelLogs=yes", "ProtectControlGroups=yes",
             "RestrictNamespaces=yes", "RestrictSUIDSGID=yes", "SystemCallArchitectures=native",
             "SystemCallFilter=~@mount @module @reboot @swap @debug @raw-io", "LockPersonality=yes",
             "RestrictAddressFamilies=AF_UNIX AF_INET AF_NETLINK", "RestrictNetworkInterfaces=lo tailscale0",
             "IPAddressDeny=any", "IPAddressAllow=127.0.0.1/32", "IPAddressAllow=100.64.0.0/10", "DevicePolicy=closed",
             "RuntimeDirectory=sparkwerx-sunshine-capture", "RuntimeDirectoryMode=0700",
             f"BindPaths={STATE / 'identity'}:{IDENTITY}", f"ReadWritePaths={IDENTITY}",
             "CapabilityBoundingSet=" + ("CAP_SYS_ADMIN" if kms else ""),
             "AmbientCapabilities=" + ("CAP_SYS_ADMIN" if kms else "")]
    if seat.preset_catalog:
        props.append("BindReadOnlyPaths=" + str(RUNTIME / "presets.json"))
    if seat.kind == "x11":
        env.update(DISPLAY=seat.display, XAUTHORITY=seat.authority)
        props.extend(["BindReadOnlyPaths=" + seat.authority, "BindReadOnlyPaths=/tmp/.X11-unix"])
    else:
        require(re.fullmatch(rf"/run/user/{seat.uid}/wayland-[0-9]+", seat.wayland_socket) and seat.wayland_inode > 0,
                "the active Wayland compositor socket was not verified")
        env["WAYLAND_DISPLAY"] = seat.wayland_socket
        props.append("BindReadOnlyPaths=" + seat.wayland_socket)
    pulse = f"/run/user/{seat.uid}/pulse"
    if Path(pulse, "native").is_socket():
        props.append("BindReadOnlyPaths=" + pulse)
        env["PULSE_SERVER"] = "unix:" + pulse + "/native"
    allowed = [Path("/dev/uinput"), devices["renderD"]]
    # The NVENC CUDA/GBM importer also opens this GPU’s primary node for WLR.
    if seat.kind == "wayland":
        allowed.append(devices["card"])
    allowed.extend(Path("/dev") / node for node in ("nvidia0", "nvidiactl", "nvidia-uvm", "nvidia-modeset"))
    allowed.extend(Path("/dev/nvidia-caps").glob("nvidia-cap[0-9]*"))
    for node in allowed:
        if node.is_char_device():
            props.append(f"DeviceAllow={node} rw")
    return ["/usr/bin/systemd-run", "--quiet", "--collect", "--service-type=exec", "--unit=" + CHILD,
            "--description=" + DESCRIPTION, *("--property=" + prop for prop in props),
            *("--setenv=" + k + "=" + v for k, v in env.items()), "--", selected["sunshine"], str(RUNTIME / "sunshine.conf")]


def target():
    return active_seat(), tailscale_address()


FAILURES = (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError)


def capture_target(preset_attempts=None):
    seat, address = target()
    if preset_attempts is not None:
        return presets.select(seat, preset_attempts), address
    return virtual.select(seat), address


def reconcile(previous, selected, env, backend, preset_attempts=None):
    try:
        observed = capture_target(preset_attempts)
    except FAILURES as error:
        if previous:
            stop_capture()
        return None, str(error)
    if previous == observed:
        child = capture_info()
        if child.get("ActiveState") != "active":
            return previous, "capture has exited; use apply to retry this seat"
        sockets = listeners(observed[1], child.get("MainPID", "0"))
        if sockets == "unsafe":
            stop_capture()
            return previous, "capture bound an unexpected TCP address; stopped"
        return previous, None if sockets == "verified" else f"capture TCP listeners: {sockets}"
    stop_capture()
    seat, address = observed
    try:
        if seat.preset_catalog:
            require(selected.get("moonlightPresets") is True, "Sunshine lacks verified per-app output routing")
            atomic(RUNTIME / "presets.json", presets.catalog(seat), 0o644)
        devices = (graphics.require_greeter_kms() if seat.kind == "wayland" and not (seat.virtual_output or seat.preset_catalog)
                   else graphics.gpu())
        atomic(RUNTIME / "sunshine.conf", configuration(seat, address, devices, backend), 0o644)
        if capture_target(preset_attempts) != observed:
            return None, "seat changed during capture preparation"
    except FAILURES as error:
        return None, str(error)
    try:
        run(*capture_args(seat, devices, selected, env))
    except FAILURES as error:
        stop_capture()
        # Do not relaunch a failing capture repeatedly on the same desktop.
        return observed, str(error)
    mode = "Moonlight preset" if seat.preset_catalog else ("virtual WLR" if seat.virtual_output else seat.kind)
    print(f"Started {mode} capture for the active seat0 session.", flush=True)
    return observed, None


def follow():
    selected = tools()
    spec = deployment()
    interim_off()
    stop_capture()
    gid = service_group()
    input_grant(selected, gid, True)
    IDENTITY.mkdir(mode=0o755, exist_ok=True)
    (RUNTIME / "home/.config/sunshine").mkdir(parents=True, exist_ok=True)
    for directory in (RUNTIME / "home", RUNTIME / "home/.config", RUNTIME / "home/.config/sunshine"):
        directory.chmod(0o755)
    bridge = Path(tempfile.mkdtemp(dir=RUNTIME))
    bridge.chmod(0o755)
    env = prepare_bridge(bridge / "driver", selected)
    previous = None
    reason = None
    preset_attempts = {} if spec.get("moonlightPresets") else None
    while True:
        try:
            previous, problem = reconcile(previous, selected, env, spec["x11"], preset_attempts)
        except FAILURES as error:
            # An unavailable observer or a foreign unit must not relaunch the GPU worker.
            problem = str(error)
        if problem and problem != reason:
            print(f"Capture held: {problem}", flush=True)
        reason = problem
        time.sleep(2)


def deployment():
    data = json.loads(DEPLOY.read_text())
    require(isinstance(data, dict) and PKG.fullmatch(data.get("package", "")) and data.get("x11") in ("x11", "nvfbc"),
            "unrecognized Sunshine seat deployment")
    require("previous" not in data or PKG.fullmatch(data["previous"]), "invalid pending Sunshine package switch")
    require(isinstance(data.get("moonlightPresets", False), bool), "invalid Moonlight preset policy")
    return data


def check_links(packages):
    units = {Path(p) / "lib/systemd/system" / MASTER for p in packages}
    for link, targets in ((UNIT, units), (WANTED, units), (PIN, {Path(p) for p in packages})):
        require(not os.path.lexists(link) or link.is_symlink() and Path(os.readlink(link)) in targets,
                "a Sunshine service or package pin is owned elsewhere")
    observed = unit_info(MASTER)
    if observed["LoadState"] != "not-found":
        require(observed.get("FragmentPath") and Path(observed["FragmentPath"]).resolve() in units and not observed.get("DropInPaths"),
                "the Sunshine seat controller was replaced")


def link_to(link, target):
    if link.is_symlink() and os.readlink(link) == str(target):
        return
    with tempfile.TemporaryDirectory(dir=link.parent) as temp:
        staged = Path(temp) / "link"
        staged.symlink_to(target)
        os.replace(staged, link)


def apply(package, backend, retry=False, moonlight_presets=None):
    interim_off()
    previous = deployment() if DEPLOY.exists() else None
    allowed = {previous["package"], previous.get("previous", previous["package"])} if previous else set()
    check_links(allowed)
    spec = {"package": package, "x11": backend or (previous["x11"] if previous else "x11")}
    old_presets = bool(previous and previous.get("moonlightPresets"))
    enabled = old_presets if moonlight_presets is None else moonlight_presets
    selected = tools()
    if enabled:
        require(selected.get("moonlightPresets") is True and selected.get("strictWlrOutput") is True,
                "this Sunshine package lacks verified per-app WLR output routing")
        spec["moonlightPresets"] = True
    if previous and "previous" in previous:
        require(previous["package"] == package, "finish or roll back the pending Sunshine package switch")
    child = child_state()
    require(previous or child == "inactive", "an unowned capture process is active")
    if (not retry and spec == previous and child == "active" and not presets.saved_path().exists()
            and unit_info(MASTER)["ActiveState"] == "active"):
        if listeners(tailscale_address(), capture_info().get("MainPID", "0")) == "verified":
            print("Controller and expected TCP listeners already active. Use --retry for a stalled stream.")
            return
    gid = service_group()
    if enabled and previous:
        presets.park()
    if previous and unit_info(MASTER)["ActiveState"] in ("active", "activating", "failed"):
        run(CTL, "reset-failed", MASTER)
        run(CTL, "stop", MASTER)
    presets.unpark()
    if old_presets and not enabled:
        virtual.attached()
    prepare_identity(gid, selected["openssl"])
    journal = dict(spec)
    if previous:
        journal["previous"] = previous.get("previous", previous["package"])
    atomic(DEPLOY, json.dumps(journal).encode())
    link_to(PIN, Path(package))
    link_to(UNIT, Path(package) / "lib/systemd/system" / MASTER)
    run(CTL, "daemon-reload")
    try:
        input_grant(selected, gid, True)
        run(CTL, "enable", "--now", str(Path(package) / "lib/systemd/system" / MASTER))
        require(unit_info(MASTER)["ActiveState"] == "active", "the seat controller did not start")
    except FAILURES:
        if unit_info(MASTER)["ActiveState"] in ("inactive", "failed") and child_state() in ("inactive", "failed"):
            input_grant(selected, gid, False)
        raise
    atomic(DEPLOY, json.dumps(spec).encode())


def rollback():
    if not DEPLOY.exists():
        print("No managed attached Sunshine controller.")
        return
    spec = deployment()
    check_links({spec["package"], spec.get("previous", spec["package"])})
    if unit_info(MASTER)["LoadState"] != "not-found":
        run(CTL, "stop", MASTER)
        run(CTL, "disable", MASTER)
    stop_capture()
    presets.unpark()
    virtual.attached()
    input_grant(tools(), grp.getgrnam(GROUP).gr_gid, False)
    UNIT.unlink(missing_ok=True)
    run(CTL, "daemon-reload")
    PIN.unlink(missing_ok=True)
    DEPLOY.unlink()
    print("Capture stopped. Pairing identity retained.")


def require_installed(package):
    spec = deployment()
    require(spec["package"] == package and "previous" not in spec, "use the currently installed seat controller")
    check_links({package})
    interim_off()
    require(unit_info(MASTER)["ActiveState"] == "active", "apply the seat controller before this action")
    capture_info()
    return spec


def wake(package):
    require_installed(package)
    require(not virtual.RECORD.exists(), "request attached before waking the physical display")
    seat, _ = target()
    wake_display(seat)
    child = capture_info()
    if retained_capture(seat, child):
        print("The attached GB10 framebuffer is active. Connect or resume in Moonlight.")
    else:
        current(seat)
        latest = capture_info()
        require(all(latest.get(k) == child.get(k) for k in ("MainPID", "ActiveState")),
                "capture changed during recovery; repeat the wake request")
        run(CTL, "reset-failed", MASTER)
        run(CTL, "restart", MASTER)
        print("The attached GB10 framebuffer is active. Fresh capture requested; reconnect in Moonlight.")


def worker_source(pid):
    if not pid.isdecimal() or int(pid) <= 0:
        return "unverified"
    try:
        environment = (Path("/proc") / pid / "environ").read_bytes().split(b"\0")
    except OSError:
        return "unverified"
    if b"SPARKWERX_MOONLIGHT_PRESETS=1" in environment:
        return "Moonlight presets"
    values = [item.partition(b"=")[2] for item in environment if item.startswith(b"SPARKWERX_VIRTUAL_OUTPUT=")]
    if not values:
        return "attached"
    return "virtual" if len(values) == 1 and virtual.NAME.fullmatch(os.fsdecode(values[0])) else "unverified"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("plan")
    actions.add_parser("status")
    actions.add_parser("wake", help="wake the active GNOME Wayland display once and refresh stale KMS capture")
    extend = actions.add_parser("virtual", help="create an extended output on the current ordinary Umbriel desktop")
    for field in ("width", "height", "fps"):
        extend.add_argument("--" + field, required=True, type=int)
    actions.add_parser("attached", help="remove the managed virtual output and return to attached capture")
    change = actions.add_parser("apply")
    change.add_argument("--moonlight-presets", action=argparse.BooleanOptionalAction, default=None,
                        help="offer attached Desktop and MacBook Desktop tiles on supported Umbriel logins")
    change.add_argument("--x11-backend", choices=("x11", "nvfbc"))
    change.add_argument("--retry", action="store_true", help="restart capture explicitly, including a stalled stream")
    for action in ("rollback", "_follow", "_cleanup"):
        actions.add_parser(action)
    args = parser.parse_args(argv)
    try:
        if args.action in ("plan", "status"):
            service = unit_info(MASTER)
            child = capture_info()
            print("Controller:", service.get("ActiveState", "inactive"), "| capture process:", child.get("ActiveState", "inactive"))
            sockets = "no active capture process"
            if child.get("ActiveState") == "active":
                sockets = listeners(tailscale_address(), child.get("MainPID", "0"))
            print("Capture TCP listeners:", sockets)
            if os.geteuid() == 0 and DEPLOY.is_file():
                policy = "enabled" if deployment().get("moonlightPresets") else "disabled"
                print("Moonlight preset policy:", policy)
            if child.get("ActiveState") == "active":
                print("Capture source:", worker_source(child.get("MainPID", "")))
            print("Video and input require a Moonlight client check.")
            if args.action == "plan":
                interim_off()
                seat, _ = target()
                print(f"Attached seat0 {seat.kind} session and enrolled Tailscale IPv4 observed.")
            return 0
        require(os.geteuid() == 0, "this action requires root")
        if args.action == "_follow":
            follow()
        elif args.action == "_cleanup":
            stop_capture()
            try:
                spec = deployment() if DEPLOY.is_file() else {}
                if spec.get("previous") and spec.get("moonlightPresets"):
                    presets.park()
                else:
                    virtual.suspend()
            finally:
                if (STATE / "input-acl.json").exists():
                    input_grant(tools(), grp.getgrnam(GROUP).gr_gid, False)
        else:
            package = str(BASE.parents[1])
            require(PKG.fullmatch(package), "run the selected flake's sunshine-seat package")
            if args.action == "rollback" and not STATE.exists():
                print("No managed attached Sunshine controller.")
                return 0
            if args.action in ("wake", "virtual", "attached"):
                require(DEPLOY.is_file(), "apply the attached seat controller before this action")
            private_state()
            fd = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                if args.action == "apply":
                    apply(package, args.x11_backend, args.retry, args.moonlight_presets)
                elif args.action == "virtual":
                    spec = require_installed(package)
                    require(not (spec and spec.get("moonlightPresets") is True),
                            "disable Moonlight presets with apply --no-moonlight-presets before manual selection")
                    require(tools().get("strictWlrOutput") is True, "this Sunshine package lacks strict WLR output selection")
                    seat, _ = target()
                    virtual.activate(seat, args.width, args.height, args.fps)
                    print("Owned virtual output verified. Reconnect once status shows virtual capture.")
                elif args.action == "attached":
                    spec = require_installed(package)
                    require(not (spec and spec.get("moonlightPresets") is True),
                            "disable Moonlight presets with apply --no-moonlight-presets before manual selection")
                    virtual.attached()
                    print("Attached capture requested. Reconnect once status shows attached capture.")
                elif args.action == "wake":
                    wake(package)
                else:
                    rollback()
            finally:
                os.close(fd)
        return 0
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Sunshine seat: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
