"""Guarded host-local transitions between the vendor desktop and compute mode."""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
import tempfile
import uuid
import zipfile

from desktop.lock import host_lock


FACTORY = "factory"
HEADLESS = "headless"
MODES = (FACTORY, HEADLESS)
GRAPHICAL = "graphical.target"
TARGET = "sparkwerx-headless.target"
ROLLBACK = "sparkwerx-desktop-rollback.service"
TIMER = "sparkwerx-desktop-rollback.timer"
APPLY_PREFIX = "sparkwerx-desktop-apply-"
GRAPHICS = (GRAPHICAL, "gdm.service", "dgx-dashboard.service")
BASE = ("tailscaled.service", "dgx-dashboard-admin.service", "docker.service",
        "nvidia-persistenced.service")
STREAM = ("sparkwerx-moonlight-trial.service", "sparkwerx-moonlight-session.service")
FACTORY_LINKS = (None, GRAPHICAL, f"/usr/lib/systemd/system/{GRAPHICAL}",
                 f"/lib/systemd/system/{GRAPHICAL}")
VENDOR_DIRS = ("/usr/lib/systemd/system", "/lib/systemd/system")
SYSTEM_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
PYTHON = "/usr/bin/python3"

# The factory default.target.wants directory still contains the Dashboard GUI
# dependency at boot. The required headless transaction drops that optional job.
TARGET_UNIT = f"""[Unit]
Description=SparkWerx compute-only mode
Requires=multi-user.target
Wants=tailscaled.service
After=multi-user.target {' '.join(GRAPHICS)}
Conflicts={' '.join(GRAPHICS)}
""".encode()

TIMER_UNIT = b"""[Unit]
Description=Restore the prior SparkWerx desktop mode if unconfirmed
IgnoreOnIsolate=yes

[Timer]
OnActiveSec=10min
AccuracySec=1s

[Install]
WantedBy=timers.target
"""


class ModeError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise ModeError(message)


def hex_value(value, length):
    return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is not None


@dataclass(frozen=True)
class Unit:
    name: str
    load: str
    active: str
    fragment: str
    invocation: str
    reload: str
    dropins: str
    job: str
    substate: str


class Host:
    def __init__(self, root=Path("/"), owner=0):
        self.root = root
        self.owner = owner
        self.state = root / "var/lib/sparkwerx-desktop-mode"
        self.units = root / "etc/systemd/system"
        self.default = self.units / "default.target"
        self.wants = self.units / "timers.target.wants"
        self.worker = self.state / "worker.pyz"
        self.journal = self.state / "state.json"

    def command(self, *argv, check=True):
        result = subprocess.run(argv, env=SYSTEM_ENV, text=True, capture_output=True,
                                timeout=60, check=False)
        if check and result.returncode:
            detail = result.stderr.strip().splitlines()
            raise ModeError(f"{' '.join(argv)} failed" + (f" ({detail[0]})" if detail else ""))
        return result.stdout.strip()

    def systemctl(self, *args, check=True):
        return self.command("/usr/bin/systemctl", *args, check=check)

    def unit(self, name):
        properties = ("Id", "LoadState", "ActiveState", "FragmentPath", "InvocationID",
                      "NeedDaemonReload", "DropInPaths", "Job", "SubState")
        answer = self.systemctl("show", *(f"--property={key}" for key in properties),
                                name, check=False)
        values = dict(line.split("=", 1) for line in answer.splitlines() if "=" in line)
        return Unit(*(values.get(key, "") for key in properties))

    def platform(self):
        require(sys.platform == "linux" and platform.machine() == "aarch64",
                "run desktop mode locally on an ARM64 DGX Spark")
        dmi = self.root / "sys/class/dmi/id/product_name"
        model = dmi if dmi.exists() else self.root / "proc/device-tree/model"
        name = re.sub(r"[ _-]", "", model.read_text().strip("\0\n\r\t ")).lower()
        require(name == "nvidiadgxspark" and (self.root / "etc/dgx-release").is_file(),
                "the DGX Spark factory OS could not be identified")

    def boot(self):
        value = (self.root / "proc/sys/kernel/random/boot_id").read_text().strip()
        parsed = uuid.UUID(value)
        require(parsed.int != 0, "the current boot ID is unavailable")
        return parsed.hex

    def health(self):
        require(self.systemctl("is-system-running", check=False) == "running",
                "systemd must report running with no failed units")
        value = self.command("/usr/bin/nvidia-smi", "--query-gpu=name", "--format=csv,noheader")
        require(re.fullmatch(r"(?:NVIDIA )?GB10(?: [^\n]+)?", value) is not None,
                "the factory NVIDIA driver must report one GB10")

    def trusted_directory(self, path, create=False):
        if create:
            try:
                path.mkdir(mode=0o755)
            except FileExistsError:
                pass
            else:
                path.chmod(0o755)
                sync_directory(path.parent)
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == self.owner
                and not info.st_mode & 0o022, f"foreign directory at {path}")

    def regular(self, path):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        require(stat.S_ISREG(info.st_mode) and info.st_uid == self.owner
                and not info.st_mode & 0o022, f"foreign file at {path}")
        return path.read_bytes()

    def link(self, path):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        require(stat.S_ISLNK(info.st_mode) and info.st_uid == self.owner,
                f"foreign unit configuration at {path}")
        return os.readlink(path)

    @contextmanager
    def lock(self, *, blocking=False):
        require(os.geteuid() == self.owner, "this operation requires root on the Spark")
        with host_lock(self.root / "run/sparkwerx-desktop.lock", blocking=blocking):
            self.trusted_directory(self.state.parent)
            self.trusted_directory(self.units)
            yield

    def record(self):
        if not self.state.exists() and not self.state.is_symlink():
            return None
        self.trusted_directory(self.state)
        data = self.regular(self.journal)
        if data is None:
            return None
        record = json.loads(data)
        require(isinstance(record, dict) and record.get("version") == 1
                and record.get("phase") in ("armed", "ready", "rolling-back", "settled")
                and record.get("origin") in MODES and record.get("destination") in MODES
                and record["origin"] != record["destination"]
                and hex_value(record.get("id"), 32) and hex_value(record.get("boot"), 32)
                and hex_value(record.get("worker"), 64)
                and "factory_default" in record and record["factory_default"] in FACTORY_LINKS,
                "unrecognized desktop mode journal")
        mode = record.get("mode")
        require((mode in MODES if record["phase"] == "settled" else mode is None),
                "unrecognized desktop mode journal phase")
        base = record.get("base")
        require(isinstance(base, dict) and set(base) == set(BASE)
                and all(isinstance(pair, list) and len(pair) == 2
                        and isinstance(pair[0], str) and pair[0].startswith("/")
                        and hex_value(pair[1], 32) for pair in base.values()),
                "unrecognized desktop service snapshot")
        return record

    def save(self, record):
        write_file(self.journal, (json.dumps(record, sort_keys=True) + "\n").encode())

    def active(self, name, state, canonical=None):
        unit = self.unit(name)
        require(unit.name == (canonical or name) and unit.load == "loaded"
                and (state is None or unit.active == state) and unit.reload == "no"
                and unit.fragment.startswith("/"),
                f"{name} is not a loaded, current unit" + (f" in the expected {state} state" if state else ""))
        return unit

    def vendor_graphics(self, state=None):
        for name in GRAPHICS:
            unit = self.active(name, state)
            directories = VENDOR_DIRS + (("/etc/systemd/system",) if name == "dgx-dashboard.service" else ())
            require(unit.fragment in tuple(f"{directory}/{name}" for directory in directories),
                    f"unsupported factory unit fragment for {name}")
        self.active("display-manager.service", state, canonical="gdm.service")

    def protected(self):
        result = {}
        for name in BASE:
            unit = self.active(name, "active")
            require(hex_value(unit.invocation, 32) and int(unit.invocation, 16) != 0,
                    f"{name} has no current service invocation")
            result[name] = [unit.fragment, unit.invocation]
        return result

    def surfaces(self, factory_default):
        current = self.link(self.default)
        require(current in (factory_default, TARGET), "the default boot target is owned elsewhere")
        target = self.regular(self.units / TARGET)
        require(target in (None, TARGET_UNIT), f"foreign unit at {self.units / TARGET}")
        return current, target

    def verify(self, mode, factory_default):
        current, target = self.surfaces(factory_default)
        headless = mode == HEADLESS
        require(self.systemctl("get-default") == (TARGET if headless else GRAPHICAL),
                "the effective boot target differs from the expected mode")
        if headless:
            require(current == TARGET and target == TARGET_UNIT, "the managed headless boot files are missing")
            unit = self.active(TARGET, "active")
            require(unit.fragment == str(self.units / TARGET) and not unit.dropins,
                    "an override changes the headless target")
        else:
            require(current == factory_default and target is None,
                    "the factory boot surface is not restored")
            unit = self.unit(TARGET)
            require(unit.load == "not-found" and unit.active == "inactive",
                    "a headless target from another owner is present")
        self.active("multi-user.target", "active")
        self.vendor_graphics("inactive" if headless else "active")
        self.health()
        return self.protected()

    def mode(self, record):
        legacy = self.root / "etc/dgx-setup/desktop-mode"
        require(not os.path.lexists(legacy), "the legacy desktop mode controller owns this host")
        if record and record["mode"] == HEADLESS:
            mode, factory_default = HEADLESS, record["factory_default"]
        else:
            mode, factory_default = FACTORY, self.link(self.default)
            require(factory_default in FACTORY_LINKS, "unsupported factory default.target link")
        return mode, factory_default, self.verify(mode, factory_default)

    def recovery_files(self, record):
        service = f"""[Unit]
Description=Restore the prior SparkWerx desktop mode
IgnoreOnIsolate=yes

[Service]
Type=oneshot
TimeoutStartSec=5min
Restart=on-failure
RestartSec=15s
ExecStart={PYTHON} -I -B {self.worker} _rollback {record['id']}
""".encode()
        return {self.units / ROLLBACK: service, self.units / TIMER: TIMER_UNIT}

    def check_guard_files(self, record=None):
        files = self.recovery_files(record) if record else {
            self.units / ROLLBACK: None, self.units / TIMER: None,
        }
        if self.wants.exists() or self.wants.is_symlink():
            self.trusted_directory(self.wants)
        link = self.link(self.wants / TIMER)
        require(link is None or (record and link == f"../{TIMER}"), "foreign timer enablement link")
        worker = self.regular(self.worker)
        require(worker is None or (record and digest(worker) == record["worker"]),
                "foreign desktop recovery worker")
        for path, content in files.items():
            require(self.regular(path) in (None, content), f"foreign rollback unit at {path}")
        return files, worker, link

    def arm(self, record, worker):
        files, _, _ = self.check_guard_files(record)
        require(digest(worker) == record["worker"], "cannot install a different recovery worker")
        write_file(self.worker, worker)
        for path, content in files.items():
            write_file(path, content)
        self.trusted_directory(self.wants, create=True)
        set_link(self.wants / TIMER, f"../{TIMER}")
        self.systemctl("daemon-reload")
        self.guard_unit(TIMER)
        self.guard_unit(ROLLBACK)
        self.systemctl("start", TIMER)
        require(self.guard_ready(record), "the rollback timer could not be armed")

    def guard_unit(self, name):
        unit = self.unit(name)
        require(unit.name == name and unit.load == "loaded" and unit.reload == "no"
                and unit.fragment == str(self.units / name) and not unit.dropins,
                f"the loaded {name} differs from the installed recovery unit")
        return unit

    def guard_ready(self, record):
        files, worker, link = self.check_guard_files(record)
        if worker is None or link is None or any(self.regular(path) is None for path in files):
            return False
        self.guard_unit(ROLLBACK)
        timer = self.guard_unit(TIMER)
        return (timer.active == "active" and timer.substate == "waiting"
                and self.systemctl("is-enabled", TIMER) == "enabled")

    def disarm(self, record, *, rollback_worker=False):
        files, worker, link = self.check_guard_files(record)
        if worker is None and link is None and all(self.regular(path) is None for path in files):
            return
        if self.regular(self.units / TIMER) is not None and self.unit(TIMER).load == "loaded":
            self.guard_unit(TIMER)
            self.systemctl("stop", TIMER)
        if (not rollback_worker and self.regular(self.units / ROLLBACK) is not None
                and self.unit(ROLLBACK).load == "loaded"):
            self.guard_unit(ROLLBACK)
            self.systemctl("stop", ROLLBACK)
        if link is not None:
            set_link(self.wants / TIMER, None)
        for path in (*files, self.worker):
            remove(path)
        self.systemctl("daemon-reload")

    def check_other_controllers(self):
        from desktop.kms import require_quiescent as kms_quiescent

        kms_quiescent()
        for name in STREAM:
            unit = self.unit(name)
            require(unit.active in ("inactive", "failed") and unit.job in ("", "0"),
                    f"a Moonlight session is still running or queued ({name})")

    def launch(self, destination):
        with self.lock():
            old = self.record()
            require(not pending(old), "a desktop transition is already pending")
            origin, factory_default, base = self.mode(old)
            if origin == destination:
                return False
            self.check_other_controllers()
            if old:
                self.disarm(old)
            self.check_guard_files()
            worker = worker_payload()
            record = {"version": 1, "id": uuid.uuid4().hex, "phase": "armed", "mode": None,
                      "origin": origin, "destination": destination, "factory_default": factory_default,
                      "boot": self.boot(), "base": base, "worker": digest(worker)}
            self.trusted_directory(self.state, create=True)
            self.save(record)
            self.arm(record, worker)
            self.command("/usr/bin/systemd-run", "--no-block", "--collect", f"--unit={APPLY_PREFIX}{record['id']}",
                         "--property=IgnoreOnIsolate=yes", "--property=RuntimeMaxSec=5min",
                         PYTHON, "-I", "-B", str(self.worker), "_apply", record["id"])
            return True

    def transition(self, desired, factory_default, *, recovering=False):
        current, target = self.surfaces(factory_default)
        if recovering:
            # An interrupted switch can leave our on-disk target changes newer
            # than the manager graph. Surface ownership has been checked first.
            self.systemctl("daemon-reload")
        self.vendor_graphics()
        target_path = self.units / TARGET
        if desired == HEADLESS:
            if target is None:
                require(self.unit(TARGET).load == "not-found", "a headless target from another owner is present")
                write_file(target_path, TARGET_UNIT)
            if current != TARGET:
                set_link(self.default, TARGET)
            self.systemctl("daemon-reload")
            unit = self.unit(TARGET)
            require(unit.fragment == str(target_path) and not unit.dropins,
                    "an override changes the headless target")
            self.systemctl("start", TARGET)
            return

        if current != factory_default:
            set_link(self.default, factory_default)
        self.systemctl("daemon-reload")
        if target is not None:
            unit = self.unit(TARGET)
            require(unit.fragment == str(target_path) and not unit.dropins,
                    "an override changes the headless target")
            self.systemctl("stop", TARGET)
        self.systemctl("start", *GRAPHICS)
        if target is not None:
            remove(target_path)
            self.systemctl("daemon-reload")

    def verify_transaction(self, record, mode, same_boot):
        observed = self.verify(mode, record["factory_default"])
        boot_matches = self.boot() == record["boot"]
        if same_boot:
            require(boot_matches, "the Spark rebooted during the transition; rollback is required")
            require(observed == record["base"], "a protected service restarted or changed its unit file")
        else:
            require(all(observed[name][0] == record["base"][name][0] for name in BASE),
                    "a protected service changed its unit file")
            if boot_matches and observed != record["base"]:
                print("The prior mode was restored after a protected service restarted.", file=sys.stderr)

    def settle(self, record, mode, *, rollback_worker=False):
        record = dict(record, phase="settled", mode=mode)
        self.save(record)
        self.disarm(record, rollback_worker=rollback_worker)

    def restore(self, record, *, rollback_worker=False):
        if record["phase"] != "rolling-back":
            self.save(dict(record, phase="rolling-back"))
        self.transition(record["origin"], record["factory_default"], recovering=True)
        self.verify_transaction(record, record["origin"], same_boot=False)
        self.settle(record, record["origin"], rollback_worker=rollback_worker)

    def run_worker(self, action, identifier):
        with self.lock(blocking=True):
            record = self.record()
            if not pending(record) or identifier != record["id"]:
                return
            if action == "_rollback":
                self.restore(record, rollback_worker=True)
                return
            if record["phase"] != "armed":
                return
            try:
                require(self.guard_ready(record), "the rollback timer is not armed")
                self.verify_transaction(record, record["origin"], same_boot=True)
                self.transition(record["destination"], record["factory_default"])
                self.verify_transaction(record, record["destination"], same_boot=True)
                self.save(dict(record, phase="ready"))
            except (OSError, ValueError, subprocess.SubprocessError):
                self.restore(record)
                raise

    def confirm(self):
        with self.lock():
            record = self.record()
            if record and record["phase"] == "settled":
                self.mode(record)
                self.disarm(record)
                return record["mode"]
            require(record and record["phase"] == "ready", "no verified change is ready to confirm")
            require(self.guard_ready(record), "the rollback timer is no longer armed")
            self.verify_transaction(record, record["destination"], same_boot=True)
            self.settle(record, record["destination"])
            return record["destination"]

    def request_rollback(self):
        with self.lock():
            record = self.record()
            require(pending(record), "no unconfirmed desktop-mode change is pending")
            files, worker, _ = self.check_guard_files(record)
            if worker is not None and self.regular(self.units / ROLLBACK) == files[self.units / ROLLBACK]:
                self.systemctl("daemon-reload")
                self.guard_unit(ROLLBACK)
                # Publish the rollback decision before handing it to systemd.
                # A queued apply or confirm must honor it even if scheduling fails.
                self.save(dict(record, phase="rolling-back"))
                self.systemctl("start", "--no-block", ROLLBACK)
                return True
            # Guard installation was interrupted before the detached worker
            # could start. Verify the original mode before clearing the record.
            self.verify_transaction(record, record["origin"], same_boot=False)
            self.settle(record, record["origin"])
            return False


def digest(data):
    return hashlib.sha256(data).hexdigest()


def pending(record):
    return record is not None and record["phase"] != "settled"


def require_quiescent(host=None):
    """Fail closed if a desktop-mode transition owns the shared host lock handoff."""
    host = Host() if host is None else host
    require(not pending(host.record()), "a desktop mode transition is pending")


def worker_payload():
    """Keep the rollback code independent of a checkout or Nix profile change."""
    source = Path(__file__).parent
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("__main__.py", "from desktop.mode import main\nraise SystemExit(main())\n")
        archive.writestr("desktop/__init__.py", "")
        for name in ("mode.py", "lock.py"):
            archive.writestr(f"desktop/{name}", (source / name).read_bytes())
    return buffer.getvalue()


def sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_file(path, content):
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            os.fchmod(output.fileno(), 0o644)
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


def remove(path):
    try:
        path.unlink()
    except FileNotFoundError:
        return
    sync_directory(path.parent)


def set_link(path, target):
    if target is None:
        remove(path)
        return
    temporary = path.parent / f".sparkwerx-{uuid.uuid4().hex}"
    temporary.symlink_to(target)
    try:
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def preview(host, destination):
    record = host.record()
    if pending(record):
        armed = host.guard_ready(record)
        print(f"Pending {record['origin']} to {record['destination']} ({record['phase']}). "
              f"Rollback timer {'active' if armed else 'inactive'}.")
        if destination:
            raise ModeError("resolve the pending transition before planning another change")
        if record["phase"] == "ready":
            host.verify_transaction(record, record["destination"], same_boot=True)
            print(f"Verified {record['destination']} mode and its boot target.")
        return
    mode, _, _ = host.mode(record)
    print(f"Verified {mode} mode and its boot target.")
    if destination == mode:
        print("No change required.")
    elif destination == HEADLESS:
        print(f"Select {TARGET} at boot and stop GDM and the Dashboard GUI.")
    elif destination == FACTORY:
        print("Restore the factory graphical boot target and start GDM and the Dashboard GUI.")
    if destination and destination != mode:
        print("Dashboard Admin, Docker, NVIDIA persistence, and Tailscale must stay active. "
              "The change requires root and separate confirmation within ten minutes.")


def main(argv=None, host=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    host = Host() if host is None else host
    try:
        if len(argv) == 2 and argv[0] in ("_apply", "_rollback") and hex_value(argv[1], 32):
            host.run_worker(*argv)
            return 0
        parser = argparse.ArgumentParser(prog="sparkwerx desktop mode", description=__doc__)
        commands = parser.add_subparsers(dest="action")
        commands.add_parser("status", help="inspect the current desktop and boot state")
        commands.add_parser("plan", help="preview a change").add_argument("destination", choices=MODES)
        commands.add_parser("apply", help="arm rollback and start a guarded change").add_argument(
            "destination", choices=MODES)
        commands.add_parser("confirm", help="verify and retain the pending change")
        commands.add_parser("rollback", help="restore the original mode of the pending change")
        args = parser.parse_args(argv)
        host.platform()
        if args.action in (None, "status", "plan"):
            preview(host, getattr(args, "destination", None))
        elif args.action == "apply":
            if host.launch(args.destination):
                print("Guarded desktop switch launched. Use status, then confirm from a surviving session. "
                      "Without confirmation, the rollback timer restores the prior mode.")
            else:
                print(f"The Spark is already in {args.destination} mode.")
        elif args.action == "confirm":
            print(f"Verified and retained {host.confirm()} mode.")
        elif host.request_rollback():
            print("Rollback launched on the Spark. Use status to verify restoration.")
        else:
            print("The original mode was still active and the incomplete guard was removed.")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f"Desktop mode failed. {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
