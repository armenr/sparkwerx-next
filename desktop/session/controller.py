"""Control a 30-minute private GB10 streaming session on the local Spark."""

import argparse
import ipaddress
import json
import os
import pwd
import re
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from . import display, hardware, report, worker
from .firewall import Network, assert_ports_free, command

GUARD = "sparkwerx-moonlight-trial.service"
WORKER = worker.WORKER
HISTORY = Path("/var/lib/sparkwerx-stream")
ACTIVE = Path("/run/sparkwerx-moonlight-trial")
PIN = Path("/run/sparkwerx-moonlight-bundle")
LIMIT = 1800
BUNDLE = Path(__file__).resolve().parents[4]
LAUNCHER = BUNDLE / "bin/sparkwerx-stream"
MANIFEST = Path(__file__).with_name("tools.json")
STAMP = re.compile(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{12}")
STORE_BUNDLE = re.compile(r"/nix/store/[a-z0-9]{32}-sparkwerx-stream")
LIVE = {"active", "activating", "deactivating", "reloading"}


def private_directory(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700:
        raise RuntimeError("expected root-private stream evidence directory")


def write_json(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def read_context():
    private_directory(HISTORY)
    snapshot = ACTIVE.readlink()
    if snapshot.parent != HISTORY or not STAMP.fullmatch(snapshot.name):
        raise ValueError("invalid active streaming snapshot")
    private_directory(snapshot)
    context = worker.small_json(snapshot / "result/context.json", 0)
    if context["snapshot"] != str(snapshot) or context["token"] != snapshot.name.split("-")[-1]:
        raise ValueError("streaming identity differs from the active snapshot")
    if not STORE_BUNDLE.fullmatch(context["bundle"]):
        raise ValueError("streaming snapshot refers to an unexpected package")
    return context


def verified_address():
    status = json.loads(command("/usr/bin/tailscale", "status", "--json"))
    local = status["Self"]
    addresses = [ipaddress.ip_address(value) for value in local["TailscaleIPs"]]
    ipv4 = [str(ip) for ip in addresses if ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10")]
    links = json.loads(command("/usr/sbin/ip", "-j", "address", "show", "dev", "tailscale0"))
    if (
        status["BackendState"] != "Running"
        or local.get("Online") is not True
        or len(ipv4) != 1
        or len(links) != 1
        or links[0].get("ifname") != "tailscale0"
        or ipv4[0] not in [item.get("local") for item in links[0]["addr_info"]]
    ):
        raise RuntimeError("Tailscale must be running with one verified IPv4 address on tailscale0")
    return ipv4[0]


def unit_info(unit, context=None):
    proc = subprocess.run(
        [
            "/usr/bin/systemctl",
            "show",
            unit,
            "-p",
            "LoadState",
            "-p",
            "ActiveState",
            "-p",
            "Description",
        ],
        text=True,
        capture_output=True,
        timeout=10,
    )
    info = dict(row.split("=", 1) for row in proc.stdout.splitlines() if "=" in row)
    if info.get("LoadState") == "not-found" and proc.returncode in (0, 4):
        return {"LoadState": "not-found", "ActiveState": "inactive"}
    if proc.returncode or "ActiveState" not in info:
        raise RuntimeError("cannot inspect stream unit")
    if context and info.get("Description") != description(unit, context):
        raise RuntimeError("a foreign unit occupies a streaming service name")
    return info


def description(unit, context):
    return f"SparkWerx {unit} {context['token']}"


def launch(unit, context, action, properties, devices=()):
    args = [
        "/usr/bin/systemd-run",
        "--quiet",
        "--collect",
        f"--unit={unit}",
        "--property=Type=exec",
        "--property=KillMode=control-group",
        "--property=Restart=no",
        "--property=UMask=0077",
        "--property=LimitCORE=0",
        "--property=Description=" + description(unit, context),
    ]
    args += [f"--property={key}={value}" for key, value in properties.items()]
    args += [f"--property=DeviceAllow={node} rw" for node in devices]
    command(*args, LAUNCHER, action)


def worker_properties(context):
    devices = hardware.device_nodes(context["drm"])
    snapshot = Path(context["snapshot"])
    return {
        "RuntimeMaxSec": f"{LIMIT - 10}s",
        "TimeoutStopSec": "5s",
        "BindsTo": GUARD,
        "After": GUARD,
        "StandardOutput": "append:" + str(snapshot / "session.log"),
        "StandardError": "inherit",
        "Environment": "PATH=/usr/bin:/bin LANG=C.UTF-8",
        "RestrictAddressFamilies": "AF_UNIX AF_NETLINK AF_INET",
        "RestrictNetworkInterfaces": "lo tailscale0",
        "PrivateDevices": "yes",
        "DevicePolicy": "closed",
        "BindPaths": " ".join((*devices, f"{snapshot}/result:/run/sparkwerx-result")),
        "BindReadOnlyPaths": "-/run/udev/data:/run/udev/data",
        "TemporaryFileSystem": "/run:rw,nosuid,nodev,size=128M",
        "ProtectSystem": "strict",
        "ProtectHome": "yes",
        "PrivateTmp": "yes",
        "NoNewPrivileges": "yes",
        "ProtectKernelTunables": "yes",
        "ProtectKernelModules": "yes",
        "ProtectControlGroups": "yes",
        "RestrictNamespaces": "yes",
        "RestrictRealtime": "yes",
        "LockPersonality": "yes",
        "MemoryMax": "2G",
        "TasksMax": "128",
        # seatd brokers DRM master. The child drops to the calling user's UID and only the two DRM groups.
        "CapabilityBoundingSet": "CAP_CHOWN CAP_DAC_OVERRIDE CAP_FOWNER CAP_SETGID CAP_SETUID CAP_KILL CAP_SYS_ADMIN",
    }


def require_unit(unit):
    for entry in Path("/proc/self/cgroup").read_text().splitlines():
        path = entry.split(":", 2)[-1].split("/")
        if unit in path:
            return
    raise ValueError("internal streaming action outside its systemd service")


def guard(context, network):
    require_unit(GUARD)
    gpu = hardware.preflight()
    if (
        verified_address() != context["address"]
        or gpu["drm"] != context["drm"]
        or gpu["driver"] != context["driver"]
    ):
        raise RuntimeError("host changed before streaming launch")
    network.install(context)
    launch(
        WORKER,
        context,
        "_worker",
        worker_properties(context),
        hardware.device_nodes(context["drm"]),
    )
    next_check = 0
    while time.monotonic() < context["started"] + LIMIT - 20:
        network.verify(context)
        if unit_info(WORKER, context)["ActiveState"] not in {"active", "activating"}:
            raise RuntimeError("graphics worker exited")
        if time.monotonic() >= next_check:
            if verified_address() != context["address"]:
                raise RuntimeError("Tailscale streaming address changed")
            next_check = time.monotonic() + 5
        time.sleep(0.5)


def cleanup(context, network):
    if unit_info(WORKER, context)["ActiveState"] in LIVE:
        command("/usr/bin/systemctl", "stop", WORKER, timeout=20)
    if unit_info(WORKER, context)["ActiveState"] not in {"inactive", "failed"}:
        raise RuntimeError("graphics worker is still running, retaining the firewall guard")
    assert_ports_free()
    network.remove(context)
    snapshot = Path(context["snapshot"])
    if os.path.lexists(PIN):
        if not PIN.is_symlink() or str(PIN.resolve()) != context["bundle"]:
            raise RuntimeError("the stream package pin belongs to another package")
        PIN.unlink()
    write_json(snapshot / "finished.json", {"listeners_stopped": True, "guard_removed": True})
    if ACTIVE.readlink() != snapshot:
        raise RuntimeError("active snapshot changed during cleanup")
    ACTIVE.unlink()


def start(preset, tools, network):
    from desktop import kms, mode

    mode.require_quiescent()
    kms.require_quiescent()
    if os.path.lexists(ACTIVE) or os.path.lexists(PIN):
        raise RuntimeError("streaming state is already present (inspect status or stop)")
    for unit in (GUARD, WORKER):
        if unit_info(unit)["LoadState"] != "not-found":
            raise RuntimeError("a streaming unit already exists")
    if network.current() is not None:
        raise RuntimeError("streaming table already exists")
    assert_ports_free()
    for unit in ("gdm.service", "dgx-dashboard.service"):
        if unit_info(unit)["ActiveState"] != "inactive":
            raise RuntimeError("the factory desktop must be inactive before starting a private stream")
    uid = int(os.environ.get("SUDO_UID", "0"))
    account = pwd.getpwuid(uid)
    if uid == 0 or account.pw_gid == 0:
        raise ValueError("start with sudo from the unprivileged graphics account")
    gpu = hardware.preflight()
    address = verified_address()
    HISTORY.mkdir(mode=0o700, exist_ok=True)
    private_directory(HISTORY)
    token = uuid.uuid4().hex[:12]
    snapshot = HISTORY / (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + token)
    snapshot.mkdir(mode=0o700)
    (snapshot / "result").mkdir(mode=0o700)
    context = {
        **gpu,
        "token": token,
        "address": address,
        "uid": uid,
        "started": time.monotonic(),
        "preset": preset,
        "snapshot": str(snapshot),
        "bundle": str(BUNDLE),
        "limit": LIMIT,
    }
    for name in ("guardian.log", "session.log"):
        (snapshot / name).touch(mode=0o600, exist_ok=False)
    write_json(snapshot / "result/context.json", context)
    ACTIVE.symlink_to(snapshot)
    try:
        command(
            tools["nixStore"],
            "--add-root",
            PIN,
            "--indirect",
            "--realise",
            BUNDLE,
            timeout=30,
        )
        launch(
            GUARD,
            context,
            "_guardian",
            {
                "RuntimeMaxSec": f"{LIMIT}s",
                "TimeoutStopSec": "30s",
                "StandardOutput": "append:" + str(snapshot / "guardian.log"),
                "StandardError": "inherit",
                "ExecStopPost": str(LAUNCHER) + " _cleanup",
            },
        )
    except BaseException:
        stop(network)
        raise
    print("STARTING", flush=True)


def require_idle(network):
    if (
        network.current() is not None
        or os.path.lexists(PIN)
        or any(unit_info(unit)["ActiveState"] in LIVE for unit in (GUARD, WORKER))
    ):
        raise RuntimeError("unowned streaming state remains")


def stop(network):
    if not os.path.lexists(ACTIVE):
        require_idle(network)
        print("STOPPED")
        return
    context = read_context()
    if unit_info(GUARD, context)["ActiveState"] in LIVE:
        command("/usr/bin/systemctl", "stop", GUARD, timeout=40)
    # ExecStopPost normally finishes cleanup. Recover interrupted setup or cleanup here.
    if os.path.lexists(ACTIVE):
        cleanup(context, network)
    print("STOPPED")


def status(network):
    if not os.path.lexists(ACTIVE):
        require_idle(network)
        print("STOPPED")
        return
    context = read_context()
    if unit_info(GUARD, context)["ActiveState"] not in {"active", "activating"}:
        print("CLEANUP_PENDING")
        return
    info = unit_info(WORKER, context)
    ready = Path(context["snapshot"]) / "result/ready.json"
    if info["ActiveState"] == "active" and ready.exists():
        network.verify(context)
        if worker.small_json(ready, 0) != {"ready": True}:
            raise RuntimeError("invalid readiness record")
        print("READY_FOR_PAIRING")
    else:
        print("STARTING")


def use_running_package(action):
    # After a profile update, the service and its nft readback still belong to
    # the version that started it. Re-enter the pinned executable for recovery.
    if not os.path.lexists(ACTIVE):
        return
    context = read_context()
    pinned = Path(context["bundle"])
    if pinned == BUNDLE:
        return
    if not PIN.is_symlink() or PIN.resolve(strict=True) != pinned:
        raise RuntimeError("the running stream has lost its pinned package")
    launcher = pinned / "bin/sparkwerx-stream"
    os.execv(launcher, [str(launcher), action])


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sparkwerx-stream", description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("start").add_argument("preset", nargs="?", choices=display.PRESETS, default="4k60")
    for name in ("status", "stop"):
        actions.add_parser(name)
    actions.add_parser("diagnose").add_argument(
        "snapshot", nargs="?", help="saved session ID (default: latest)"
    )
    argv = sys.argv[1:] if argv is None else argv
    internal = len(argv) == 1 and argv[0] in (
        "_guardian",
        "_cleanup",
        "_worker",
        "_inner",
    )
    args = argparse.Namespace(action=argv[0]) if internal else parser.parse_args(argv)
    if not STORE_BUNDLE.fullmatch(str(BUNDLE)):
        raise ValueError("use the immutable sparkwerx-stream package on the Spark")
    if args.action != "_inner" and os.geteuid() != 0:
        raise ValueError("this operation requires sudo on the Spark")
    os.umask(0o077)
    tools = json.loads(MANIFEST.read_text())
    network = Network(tools["nft"])
    if args.action == "_inner":
        worker.inner(tools)
    elif args.action == "_worker":
        worker.worker(tools, LAUNCHER)
    elif args.action == "_guardian":
        guard(read_context(), network)
    elif args.action == "_cleanup":
        require_unit(GUARD)
        cleanup(read_context(), network)
    elif args.action == "diagnose":
        print(json.dumps(report.read(HISTORY, args.snapshot), indent=2))
    elif args.action == "status":
        use_running_package("status")
        status(network)
    else:
        from desktop.lock import host_lock

        with host_lock():
            if args.action == "start":
                start(args.preset, tools, network)
            else:
                use_running_package("stop")
                stop(network)


def entry():
    try:
        main()
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        subprocess.SubprocessError,
    ) as exc:
        print(f"Stream: {exc}", file=sys.stderr)
        sys.exit(1)
