"""Run the temporary Wayland compositor, input canvas and Sunshine inside the GPU worker."""

import grp
import json
import os
import pwd
import re
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

from . import display, hardware

WORKER = "sparkwerx-moonlight-session.service"
RESULT = Path("/run/sparkwerx-result")


def isolated(context, *, child=False):
    if not re.search(rf"/{re.escape(WORKER)}(?:/|$)", Path("/proc/self/cgroup").read_text()):
        raise RuntimeError("graphics must run inside the private session unit")
    selection = hardware.discover()
    if selection != context["drm"] or set(Path("/dev/dri").iterdir()) != {
        Path(selection["card"]),
        Path(selection["render"]),
    }:
        raise RuntimeError("worker DRM devices differ from the original selected pair")
    if any(os.path.lexists(path) for path in hardware.FORBIDDEN):
        raise RuntimeError("worker exposes a host input device or IPC socket")
    hardware.validate_cuda_device()
    if child:
        if (
            os.geteuid() != context["uid"]
            or os.geteuid() == 0
            or not re.search(r"^CapEff:\s+0+$", Path("/proc/self/status").read_text(), re.MULTILINE)
            or set(os.getgroups()) != set(hardware.device_groups(selection))
        ):
            raise RuntimeError("unexpected privileges in graphics worker")
        for name in ("card", "render"):
            if not os.access(selection[name], os.R_OK | os.W_OK, effective_ids=True):
                raise RuntimeError("graphics process lacks access to the selected DRM devices")


def run(args, **kwargs):
    return subprocess.run(
        [str(arg) for arg in args],
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=kwargs.pop("timeout", 10),
        **kwargs,
    )


def text(args, **kwargs):
    return run(args, **kwargs).stdout.decode().strip()


def check_renderer(log):
    if not re.search(r"Vendor:\s+NVIDIA Corporation", log) or not re.search(r"Renderer:[^\n]*\bGB10\b", log):
        raise ValueError("the compositor log does not identify the NVIDIA GB10 renderer")


def stop(child):
    if child is None or child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=3)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=2)


def small_json(path, uid):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_size > 4096:
            raise ValueError("unexpected private session metadata")
        return json.load(stream)


def worker(tools, launcher):
    context = small_json(RESULT / "context.json", 0)
    isolated(context)
    account = pwd.getpwuid(context["uid"])
    if account.pw_uid == 0 or account.pw_gid == 0:
        raise ValueError("streaming requires a non-root graphics account")
    group = grp.getgrgid(account.pw_gid)
    hardware.RUNTIME.mkdir(mode=0o755)
    hardware.RUNTIME.chmod(0o755)
    directory = hardware.RUNTIME / "user"
    directory.mkdir(mode=0o700)
    os.chown(directory, account.pw_uid, account.pw_gid)
    child = broker = None
    try:
        broker = subprocess.Popen(
            [tools["seatd"], "-u", account.pw_name, "-g", group.gr_name, "-l", "info"],
            env={"PATH": "/usr/bin:/bin", "SEATD_VTBOUND": "0"},
            stdin=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 5
        while not Path("/run/seatd.sock").is_socket():
            if broker.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("private seat broker did not become ready")
            time.sleep(0.05)
        child = subprocess.Popen(
            [str(launcher), "_inner"],
            user=account.pw_uid,
            group=account.pw_gid,
            extra_groups=hardware.device_groups(context["drm"]),
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            stdin=subprocess.PIPE,
            text=True,
        )
        # Runtime addresses stay out of process arguments, Git, and the store.
        child.stdin.write(json.dumps(context))
        child.stdin.close()
        ready = False
        while time.monotonic() < context["started"] + context["limit"] - 15:
            if child.poll() is not None or broker.poll() is not None:
                raise RuntimeError("private session or seat broker exited")
            report = directory / "ready.json"
            if not ready and report.exists():
                if small_json(report, account.pw_uid) != {"ready": True}:
                    raise ValueError("unexpected private startup report")
                (RESULT / "ready.json.new").write_text('{"ready":true}')
                (RESULT / "ready.json.new").replace(RESULT / "ready.json")
                ready = True
            if not ready and time.monotonic() > context["started"] + 100:
                raise TimeoutError("private session did not become ready")
            time.sleep(0.1)
    finally:
        (RESULT / "ready.json").unlink(missing_ok=True)
        stop(child)
        stop(broker)


def inner(tools):
    context = json.loads(sys.stdin.read(4097))
    isolated(context, child=True)
    directory = hardware.RUNTIME / "user"
    hardware.validate_ipc_path(directory / "r")
    env = hardware.session_environment(directory, context["driver"], tools, context["drm"])
    for name in ("r", "config", "cache", "data", "state"):
        (directory / name).mkdir(mode=0o700)
    preset = display.PRESETS[context["preset"]]
    config = directory / "hyprland.lua"
    config.write_text(display.render_config(preset))
    compositor = canvas = sunshine = None
    log_path = directory / "sunshine/console.log"
    try:
        compositor = subprocess.Popen(
            [tools["Hyprland"], "--config", str(config)],
            env=env,
            stdin=subprocess.DEVNULL,
        )

        def instances():
            return json.loads(text([tools["hyprctl"], "-j", "instances"], env=env))

        deadline = time.monotonic() + 30
        instance = None
        while time.monotonic() < deadline:
            if compositor.poll() is not None:
                raise RuntimeError("private compositor exited during startup")
            try:
                matches = [item for item in instances() if item.get("pid") == compositor.pid]
                if len(matches) == 1:
                    instance = matches[0]
                    break
            except (subprocess.CalledProcessError, json.JSONDecodeError):
                pass
            time.sleep(0.1)
        if instance is None:
            raise TimeoutError("private compositor IPC did not appear")
        signature = instance["instance"]
        display.assert_dedicated_instance(instances(), signature, compositor.pid)

        def control(signature, *args):
            argv = [tools["hyprctl"], "--instance", signature]
            if args[0] == "monitors":
                return json.loads(text([*argv, "-j", *args], env=env))
            return text([*argv, *args], env=env)

        errors = text([tools["hyprctl"], "--instance", signature, "configerrors"], env=env)
        if errors.strip() not in ("", "ok"):
            raise RuntimeError("Hyprland reported a configuration error")
        display.prepare_output(control, instances, signature, compositor.pid, preset)
        wayland_socket = instance.get("wl_socket", "")
        if not re.fullmatch(r"wayland-\d+", wayland_socket):
            raise ValueError("unexpected private Wayland socket")
        env["WAYLAND_DISPLAY"] = wayland_socket
        check_renderer((Path(env["XDG_RUNTIME_DIR"]) / "hypr" / signature / "hyprland.log").read_text())
        canvas = subprocess.Popen([tools["canvas"]], env=env, stdin=subprocess.DEVNULL)
        server_dir = directory / "sunshine"
        server_dir.mkdir(mode=0o700)
        # No shell/terminal or host-home app. Pairing credentials and certificates
        # live only on the session's private /run tmpfs and disappear at shutdown.
        (server_dir / "apps.json").write_text(
            json.dumps({"env": {}, "apps": [{"name": "Private test screen"}]})
        )
        server_config = server_dir / "sunshine.conf"
        server_config.write_text(
            "".join(
                f"{key} = {value}\n"
                for key, value in display.configuration(
                    server_dir, context["address"], context["drm"]["render"]
                ).items()
            )
        )
        # Precreate mode 0600 so the first readiness poll can precede native
        # logger initialization without a missing-file race.
        log_path.touch(mode=0o600, exist_ok=False)
        sunshine = subprocess.Popen(
            [tools["sunshine"], str(server_config)],
            env=env,
            cwd=server_dir,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )
        ready = False
        next_display = 0.0
        deadline = time.monotonic() + 65
        while time.monotonic() < context["started"] + context["limit"] - 20:
            if any(child.poll() is not None for child in (compositor, canvas, sunshine)):
                raise RuntimeError("a private trial application exited")
            if log_path.stat().st_size > 8 * 1024 * 1024:
                raise RuntimeError("private Sunshine log reached its size limit")
            if not ready:
                log = display.read_log(log_path)
                if (
                    not display.missing_evidence(log, preset, tools["sunshineVersion"])
                    and "Sparkwerx session-local Wayland keyboard/pointer ready" in log
                ):
                    # Successful encoder probes alone do not prove a server.
                    # Require all four TCP listeners on the selected local IP.
                    try:
                        for port in (47984, 47989, 47990, 48010):
                            with socket.create_connection((context["address"], port), timeout=0.2):
                                pass
                    except OSError:
                        pass
                    else:
                        (directory / "ready.json").write_text('{"ready":true}')
                        ready = True
                if not ready and time.monotonic() > deadline:
                    raise TimeoutError("Sunshine display/encoder/listener startup timed out")
            if time.monotonic() >= next_display:
                display.assert_dedicated_instance(instances(), signature, compositor.pid)
                if not display.validate_monitors(control(signature, "monitors", "all"), preset, ready=True):
                    raise RuntimeError("private output mode changed")
                next_display = time.monotonic() + 5
            time.sleep(0.1)
    finally:
        stop(sunshine)
        stop(canvas)
        stop(compositor)
