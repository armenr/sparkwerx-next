"""Exercise the production trial and detached guards inside an empty disposable systemd container."""

import os
from pathlib import Path
import pwd
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sessions import greeter


HERE = Path(__file__).resolve()
BUNDLE = "/nix/store/" + "0" * 32 + "-sparkwerx-greeter-systemd-fixture"
BIN = Path(BUNDLE) / "bin"
EXIT = Path("/run/sparkwerx-test-greeter-exit")
DISCONNECT = Path("/run/sparkwerx-test-greeter-disconnect")
GDM = Path("/usr/lib/systemd/system/gdm.service")


def simulate_daemon():
    config = tomllib.loads(greeter.CONFIG.read_text())
    user = pwd.getpwnam(greeter.USER)
    subprocess.Popen(shlex.split(config["default_session"]["command"]),
                     user=user.pw_uid, group=user.pw_gid, extra_groups=[])
    while not EXIT.exists():
        time.sleep(0.1)
    return int(EXIT.read_text())


def simulate_frontend():
    with tempfile.TemporaryDirectory(prefix="sparkwerx-greeter-", dir="/tmp") as runtime:
        env = dict(os.environ, XDG_RUNTIME_DIR=runtime)
        # Re-exec to publish the same launch environment that /proc exposes on a Spark.
        os.execve(BIN / "noctalia-greeter-compositor",
                  ["noctalia-greeter-compositor", str(HERE), "compositor"], env)


class Fixture(greeter.Host):
    # The container has no physical display, Ubuntu desktop packages or persistent
    # session registrations. Keep systemd, /proc, UID and Unix socket evidence real.
    def platform(self): pass
    def idle(self): pass
    def require_greeter_kms(self): pass
    def settled_registration(self): pass
    def gdm_requires_xorg(self): return False
    def desktops(self): return True, None

    def package(self, bundle):
        return str(BIN / "noctalia-greeter-session"), {path: b"# fixture\n" for path in greeter.PAM}


def rehearse():
    if os.environ.get("SPARKWERX_DISPOSABLE_GREETER") != "1" or os.geteuid() != 0:
        raise SystemExit("Use a disposable root systemd container with SPARKWERX_DISPOSABLE_GREETER=1.")
    subprocess.run(["systemd-detect-virt", "--quiet", "--container"], check=True)
    owned = (GDM, greeter.SELECTOR, greeter.NATIVE_SELECTOR, greeter.STATE, greeter.GCREL,
             Path(BUNDLE), *greeter.MANAGED)
    if any(os.path.lexists(path) for path in owned):
        raise SystemExit("The container already contains display-manager state.")
    for path in (GDM, greeter.SELECTOR, greeter.NATIVE_SELECTOR, greeter.GCREL):
        path.parent.mkdir(parents=True, exist_ok=True)
    GDM.write_text("[Service]\nExecStart=/usr/bin/sleep infinity\n")
    greeter.SELECTOR.symlink_to(GDM)
    greeter.NATIVE_SELECTOR.write_text(greeter.GDM_EXEC + "\n")
    BIN.mkdir(parents=True)
    for name in ("noctalia-greeter", "noctalia-greeter-compositor"):
        shutil.copy(sys.executable, BIN / name)
    for name, action in (("greetd", "daemon"), ("noctalia-greeter-session", "frontend")):
        path = BIN / name
        path.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, str(HERE), action]) + "\n")
        path.chmod(0o755)
    host = Fixture()
    host.systemctl("daemon-reload")
    host.systemctl("start", "gdm.service")
    for outcome in ("daemon exit 0", "daemon exit 1", "lost UI connection"):
        assert greeter.main(["apply", "--bundle", BUNDLE, "--console-ready"], host) == 0
        record = host.record()
        assert host.frontend_ready(record) and host.timer_waiting(record)
        started = time.monotonic()
        trigger = DISCONNECT if outcome == "lost UI connection" else EXIT
        trigger.write_text(outcome[-1])
        while host.record() and time.monotonic() - started < 45:
            time.sleep(0.25)
        assert host.record() is None and host.vendor()[0] == str(GDM)
        assert not any(os.path.lexists(path) for path in (*greeter.MANAGED, greeter.GCREL))
        print(f"{outcome}: factory manager restored in {time.monotonic() - started:.1f}s", flush=True)
        trigger.unlink()


if __name__ == "__main__":
    action = sys.argv[1:]
    if action == ["daemon"]:
        sys.exit(simulate_daemon())
    if action == ["frontend"]:
        simulate_frontend()
    elif action == ["compositor"]:
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(os.environ["XDG_RUNTIME_DIR"] + "/wayland-0")
            listener.listen()
            child = subprocess.Popen([str(BIN / "noctalia-greeter"), str(HERE), "client"],
                                     env=dict(os.environ, WAYLAND_DISPLAY="wayland-0"))
            connection, _ = listener.accept()
            with connection:
                sys.exit(child.wait())
    elif action == ["client"]:
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(os.environ["XDG_RUNTIME_DIR"] + "/" + os.environ["WAYLAND_DISPLAY"])
            while not DISCONNECT.exists():
                time.sleep(0.25)
        time.sleep(600)  # remain live with the right PID and env but no display connection
    elif not action:
        rehearse()
    else:
        raise SystemExit("Unknown test operation")
