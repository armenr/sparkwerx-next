"""Follow the current physical GDM or GNOME session for a paired Sunshine client."""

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
from streaming.seat import active_seat, run, tailscale_address
from streaming.storage import GROUP, STATE, atomic, input_grant, prepare_identity, private_state, service_group


MASTER = "sparkwerx-sunshine-seat.service"
CHILD = "sparkwerx-sunshine-capture.service"
DESCRIPTION = "SparkWerx active seat0 capture"
OLD = "sparkwerx-sunshine.service"
CTL = "/usr/bin/systemctl"
RUNTIME = Path("/run/sparkwerx-sunshine-seat")
IDENTITY = RUNTIME / "identity"
UNIT = Path("/etc/systemd/system") / MASTER
PIN = Path("/nix/var/nix/gcroots/sparkwerx-sunshine-seat")
DEPLOY = STATE / "deployment.json"
PKG = re.compile(r"/nix/store/[0-9a-df-np-sv-z]{32}-sparkwerx-sunshine-seat")


def unit_info(name):
    result = subprocess.run([CTL, "show", name, "-pId", "-pDescription", "-pTransient", "-pFragmentPath",
                             "-pDropInPaths", "-pActiveState", "-pLoadState", "-pUnitFileState", "-pJob"],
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


def child_state():
    service = unit_info(CHILD)
    if service["LoadState"] == "not-found":
        return "inactive"
    require(service.get("Transient") == "yes" and service.get("Description") == DESCRIPTION
            and not service.get("DropInPaths"), "another service occupies the capture unit")
    return service["ActiveState"]


def stop_capture():
    if child_state() != "inactive":
        run(CTL, "stop", CHILD)


def tools():
    return json.loads((BASE / "tools.json").read_text())


def prepare_bridge(work, selected):
    release = run("/usr/bin/nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader")
    directory = Path("/usr/lib/aarch64-linux-gnu")
    libraries = graphics.driver_files(directory, release)
    cuda = (directory / "libcuda.so.1").resolve(strict=True)
    require(cuda.parent == directory and cuda.name == "libcuda.so." + release and cuda.stat().st_uid == 0
            and not cuda.stat().st_mode & 0o022 and "libnvidia-encode.so.1" in libraries,
            "factory CUDA or NVENC library differs from the active NVIDIA release")
    libraries["libcuda.so.1"] = cuda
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
    if seat.kind == "wayland":
        values["adapter_name"] = devices["renderD"]
    return "".join(f"{k} = {v}\n" for k, v in values.items()).encode()


def capture_args(seat, devices, selected, driver_env):
    env = dict(driver_env, HOME=str(RUNTIME / "home"), XDG_CONFIG_HOME=str(RUNTIME / "home/.config"),
               XDG_CACHE_HOME="/run/sparkwerx-sunshine-capture", XDG_RUNTIME_DIR="/run/sparkwerx-sunshine-capture",
               XDG_SESSION_TYPE=seat.kind, XDG_SESSION_ID=seat.session, XDG_SEAT="seat0")
    props = ["User=" + str(seat.uid), "SupplementaryGroups=" + GROUP + " render",
             "PartOf=" + MASTER, "After=" + MASTER, "NoNewPrivileges=yes", "UMask=0077",
             "ProtectSystem=strict", "ProtectHome=tmpfs", "PrivateTmp=yes", "PrivateMounts=yes", "ProtectKernelModules=yes",
             "ProtectKernelTunables=yes", "ProtectKernelLogs=yes", "ProtectControlGroups=yes",
             "RestrictNamespaces=yes", "RestrictSUIDSGID=yes", "SystemCallArchitectures=native",
             "SystemCallFilter=~@mount @module @reboot @swap @debug @raw-io", "LockPersonality=yes",
             "RestrictAddressFamilies=AF_UNIX AF_INET AF_NETLINK", "RestrictNetworkInterfaces=lo tailscale0",
             "IPAddressDeny=any", "IPAddressAllow=localhost 100.64.0.0/10", "DevicePolicy=closed",
             "RuntimeDirectory=sparkwerx-sunshine-capture", "RuntimeDirectoryMode=0700",
             f"BindPaths={STATE / 'identity'}:{IDENTITY}", f"ReadWritePaths={IDENTITY}",
             "CapabilityBoundingSet=" + ("CAP_SYS_ADMIN" if seat.kind == "wayland" else ""),
             "AmbientCapabilities=" + ("CAP_SYS_ADMIN" if seat.kind == "wayland" else "")]
    if seat.kind == "x11":
        env.update(DISPLAY=seat.display, XAUTHORITY=seat.authority)
        props.extend(["BindReadOnlyPaths=" + seat.authority, "BindReadOnlyPaths=/tmp/.X11-unix"])
    pulse = f"/run/user/{seat.uid}/pulse"
    if Path(pulse, "native").is_socket():
        props.append("BindReadOnlyPaths=" + pulse)
        env["PULSE_SERVER"] = "unix:" + pulse + "/native"
    allowed = [Path("/dev/uinput"), devices["renderD"]]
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


def reconcile(previous, selected, env, backend):
    try:
        observed = target()
    except FAILURES as error:
        if previous:
            stop_capture()
        return None, str(error)
    if previous == observed:
        return previous, None
    stop_capture()
    seat, address = observed
    try:
        devices = graphics.require_greeter_kms() if seat.kind == "wayland" else graphics.gpu()
        atomic(RUNTIME / "sunshine.conf", configuration(seat, address, devices, backend), 0o644)
        if target() != observed:
            return None, "seat changed during capture preparation"
    except FAILURES as error:
        return None, str(error)
    try:
        run(*capture_args(seat, devices, selected, env))
    except FAILURES as error:
        stop_capture()
        # Do not relaunch a failing capture repeatedly on the same desktop.
        return observed, str(error)
    print(f"Started {seat.kind} capture for the active seat0 session.", flush=True)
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
    while True:
        previous, problem = reconcile(previous, selected, env, spec["x11"])
        if problem and problem != reason:
            print(f"Capture held: {problem}", flush=True)
        reason = problem
        time.sleep(2)


def deployment():
    data = json.loads(DEPLOY.read_text())
    require(isinstance(data, dict) and PKG.fullmatch(data.get("package", "")) and data.get("x11") in ("x11", "nvfbc"),
            "unrecognized Sunshine seat deployment")
    return data


def check_links(package):
    for link, target in ((UNIT, Path(package) / "lib/systemd/system" / MASTER), (PIN, Path(package))):
        require(not os.path.lexists(link) or link.is_symlink() and os.readlink(link) == str(target),
                "a Sunshine service or package pin is owned elsewhere")
    observed = unit_info(MASTER)
    if observed["LoadState"] != "not-found":
        require(observed.get("FragmentPath") and Path(observed["FragmentPath"]).resolve() ==
                Path(package) / "lib/systemd/system" / MASTER and not observed.get("DropInPaths"),
                "the Sunshine seat controller was replaced")


def apply(package, backend):
    interim_off()
    previous = deployment() if DEPLOY.exists() else None
    old = previous["package"] if previous else package
    require(old == package, "roll back the current controller before changing package; identity is retained")
    check_links(old)
    child_state()
    selected = tools()
    gid = service_group()
    prepare_identity(gid, selected["openssl"])
    if previous and unit_info(MASTER)["LoadState"] != "not-found":
        run(CTL, "stop", MASTER)
    # Persist ownership before linking anything. A retry can finish an interrupted install.
    atomic(DEPLOY, json.dumps({"package": package, "x11": backend}).encode())
    for link, target in ((PIN, Path(package)), (UNIT, Path(package) / "lib/systemd/system" / MASTER)):
        if not link.is_symlink():
            link.symlink_to(target)
    run(CTL, "daemon-reload")
    input_grant(selected, gid, True)
    run(CTL, "enable", "--now", MASTER)
    require(unit_info(MASTER)["ActiveState"] == "active", "the seat controller did not start")


def rollback():
    if not DEPLOY.exists():
        print("No managed attached Sunshine controller.")
        return
    spec = deployment()
    check_links(spec["package"])
    if unit_info(MASTER)["LoadState"] != "not-found":
        run(CTL, "stop", MASTER)
        run(CTL, "disable", MASTER)
    stop_capture()
    input_grant(tools(), grp.getgrnam(GROUP).gr_gid, False)
    UNIT.unlink(missing_ok=True)
    run(CTL, "daemon-reload")
    PIN.unlink(missing_ok=True)
    DEPLOY.unlink()
    print("Capture stopped. Pairing identity retained.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("plan")
    actions.add_parser("status")
    change = actions.add_parser("apply")
    change.add_argument("--x11-backend", choices=("x11", "nvfbc"), default="x11")
    for action in ("rollback", "_follow", "_cleanup"):
        actions.add_parser(action)
    args = parser.parse_args(argv)
    try:
        if args.action in ("plan", "status"):
            service = unit_info(MASTER)
            print("Controller:", service.get("ActiveState", "inactive"), "| capture unit:", child_state())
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
            if (STATE / "input-acl.json").exists():
                input_grant(tools(), grp.getgrnam(GROUP).gr_gid, False)
        else:
            package = str(BASE.parents[1])
            require(PKG.fullmatch(package), "run the selected flake's sunshine-seat package")
            private_state()
            fd = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                if args.action == "apply":
                    apply(package, args.x11_backend)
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
