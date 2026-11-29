#!/usr/bin/env python3
"""Guarded System Manager generations on a non-NixOS Linux host."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

# The installed boot guard loads the same two files from a root-owned snapshot.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from observations import candidate, check_guard_dependencies, check_unit_files, observe, registrations


STATE = "/var/lib/sparkwerx/system-generations"
ROOTS = "/nix/var/nix/gcroots/sparkwerx-system-generations"
PROFILE = "/nix/var/nix/profiles/system-manager-profiles/system-manager"
CURRENT = "/nix/var/nix/gcroots/system-manager-current"
UNITS = "/etc/systemd/system"
TIMER = "sparkwerx-system-guard.timer"
SERVICE = "sparkwerx-system-guard.service"
WINDOW_SECONDS = 600
SAFE_PATH = "/nix/var/nix/profiles/default/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def put(path, data, replace=False, mode=0o600):
    """Publish complete bytes. Exclusive publication never clobbers a collision."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            if replace:
                os.replace(tmp, path)
            else:
                os.link(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    sync_dir(path.parent)


def remove(path):
    path.unlink()
    sync_dir(path.parent)


def swap_link(path, target):
    # Called under the controller lock after checking the old destination.
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        link = Path(directory) / "link"
        link.symlink_to(target)
        os.replace(link, path)
    sync_dir(path.parent)


class Host:
    def __init__(self, root=Path("/")):
        self.root = Path(root)
        self.owner = self.root.stat().st_uid
        self.lock_fd = None

    def path(self, absolute):
        return self.root / str(absolute).lstrip("/")

    def now(self):
        return int(time.time())

    def uptime(self):
        return time.clock_gettime(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))

    def boot_id(self):
        return self.path("/proc/sys/kernel/random/boot_id").read_text().strip()

    def run(self, *args):
        result = subprocess.run(
            args, stdout=subprocess.PIPE, text=True, timeout=120, check=True,
            pass_fds=() if self.lock_fd is None else (self.lock_fd,),
            env={"PATH": SAFE_PATH, "HOME": "/root", "LANG": "C", "NIX_USER_CONF_FILES": "/dev/null"},
        )
        return result.stdout.strip()

    def systemctl(self, *args):
        return self.run("/usr/bin/systemctl", *args)

    def directory(self, path, create=False):
        """Walk writable control-plane paths without following foreign symlinks."""
        here = self.root
        for component in path.relative_to(self.root).parts:
            here = here / component
            if create and not os.path.lexists(here):
                here.mkdir(mode=0o755)
                sync_dir(here.parent)
            info = here.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != self.owner or info.st_mode & 0o022:
                raise ValueError(f"unsafe controller directory: {here}")

    def trusted_file(self, path):
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != self.owner or info.st_mode & 0o022:
            raise ValueError(f"unsafe controller file: {path}")
        return path.read_bytes()


class Generations:
    def __init__(self, host):
        self.h = host
        self.dir = host.path(STATE)
        self.journal = self.dir / "state.json"
        self.roots = host.path(ROOTS)
        self.profile = host.path(PROFILE)
        self.extra = host.path(CURRENT)
        self.units = host.path(UNITS)

    @contextmanager
    def lock(self):
        self.h.directory(self.dir, create=True)
        fd = os.open(self.dir / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != self.h.owner or info.st_nlink != 1 or info.st_mode & 0o022:
                raise ValueError("unsafe transaction lock")
            fcntl.flock(fd, fcntl.LOCK_EX)
            # A running activation keeps the lock if its initiating Python dies.
            self.h.lock_fd = fd
            yield
        finally:
            self.h.lock_fd = None
            os.close(fd)

    def load(self):
        if os.path.lexists(self.dir):
            self.h.directory(self.dir)
        if not os.path.lexists(self.journal):
            return {"version": 1, "accepted": None, "history": [], "pending": None}
        state = json.loads(self.h.trusted_file(self.journal))
        if state["version"] != 1 or not isinstance(state["history"], list):
            raise ValueError("unknown generation journal format")
        if state["accepted"] and state["accepted"] not in state["history"]:
            raise ValueError("accepted profile is absent from retained history")
        return state

    def save(self, state):
        put(self.journal, (json.dumps(state, sort_keys=True) + "\n").encode(), replace=True, mode=0o644)

    def known(self, state):
        known = list(state["history"])
        if state["pending"] and state["pending"]["target"] not in known:
            known.append(state["pending"]["target"])
        return known

    def retained(self, state):
        if os.path.lexists(self.roots):
            self.h.directory(self.roots)
            actual = {}
            for link in self.roots.iterdir():
                if not link.is_symlink():
                    raise ValueError(f"foreign retention path: {link}")
                actual[link.name] = os.readlink(link)
        else:
            actual = {}
        allowed = {Path(p).name: p for p in self.known(state)}
        if any(allowed.get(name) != target for name, target in actual.items()):
            raise ValueError("foreign link in the controller GC roots")
        if not set(state["history"]).issubset(actual.values()):
            raise ValueError("a retained generation has lost its GC root")
        return sorted(actual.values())

    def pin(self, target):
        self.h.directory(self.roots, create=True)
        link = self.roots / Path(target).name
        if not os.path.lexists(link):
            # Let Nix coordinate publication with any collector already running.
            self.h.run("nix-store", "--option", "substitute", "false", "--add-root", str(link), "--realise", target)
            sync_dir(self.roots)
        if not link.is_symlink() or os.readlink(link) != target or not link.is_dir():
            raise ValueError("the candidate GC root could not be verified")

    @staticmethod
    def verify(view, target):
        if view["active"] != target or view["selected"] != target or view["current_root"] != target:
            raise ValueError("active files, selected profile and System Manager GC root do not agree")
        if target is None and not view["empty"]:
            raise ValueError("partially active System Manager state requires recovery")

    def healthy(self):
        for unit in ("system-manager.target", "sparkwerx-system-canary.service"):
            if self.h.systemctl("is-active", unit) != "active":
                raise ValueError(f"unit is inactive: {unit}")
            if self.h.systemctl("show", "-p", "NeedDaemonReload", "--value", unit) != "no":
                raise ValueError(f"unit requires a systemd reload: {unit}")

    def status(self, state):
        view = observe(self.h, self.known(state))
        # Persistent activation files survive a reboot even when boot linkage is disabled.
        services = {}
        for unit in sorted(view["services"]):
            services[unit] = self.h.systemctl("show", "-p", "ActiveState", "--value", unit)
        return {key: view[key] for key in ("selected", "active", "registered", "current_root")} | {
            "accepted": state["accepted"], "pending": state["pending"], "retained": self.retained(state),
            "unit_states": services, "empty": view["empty"],
        }

    def plan(self, state, target):
        requested = candidate(self.h, target)
        view = observe(self.h, self.known(state))
        self.retained(state)
        if state["pending"]:
            if state["pending"]["target"] != target:
                raise ValueError("an unfinished transaction owns this host")
            return "resume", view, requested
        self.verify(view, state["accepted"])
        if target == state["accepted"]:
            return "no-change", view, requested
        self.guard_surface(None, False)
        for retained in state["history"]:
            if retained == target:
                continue
            previous = candidate(self.h, retained)
            if requested["files"] == previous["files"] and requested["services"] == previous["services"]:
                raise ValueError("this closure has indistinguishable live effects; build it with a distinct marker")
        return "activate", view, requested

    def preview(self, state, target):
        action, view, requested = self.plan(state, target)
        current, desired = view["files"], requested["files"]
        return {
            "plan": action, "target": target, "previously_accepted": state["accepted"],
            "marker": requested["marker"], "start_at_boot": requested["boot"],
            "link": sorted(name for name, source in desired.items() if current.get(name) != source),
            "unlink": sorted(current.keys() - desired.keys()),
            "confirmation_window_seconds": WINDOW_SECONDS,
        }

    def guard_files(self, digest):
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("invalid recovery helper digest")
        helper = self.dir / "recovery" / digest / "generations.py"
        service = f"""[Unit]
Description=Reconcile an unconfirmed SparkWerx System Manager transaction
RequiresMountsFor=/nix/store /var/lib/sparkwerx
After=local-fs.target
IgnoreOnIsolate=yes
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I {helper} boot-guard
"""
        timer = f"""[Unit]
Description=Check the SparkWerx System Manager rollback deadline
IgnoreOnIsolate=yes
[Timer]
OnActiveSec=5s
OnBootSec=5s
OnUnitInactiveSec=15s
AccuracySec=1s
Unit={SERVICE}
[Install]
WantedBy=timers.target
"""
        return {SERVICE: service.encode(), TIMER: timer.encode()}

    def snapshot_helper(self):
        sources = {name: (Path(__file__).parent / name).read_bytes()
                   for name in ("generations.py", "observations.py")}
        digest = hashlib.sha256(b"\0".join(sources.values())).hexdigest()
        dest = self.dir / "recovery" / digest
        self.h.directory(dest, create=True)
        for name, content in sources.items():
            path = dest / name
            if not os.path.lexists(path):
                put(path, content)
            if self.h.trusted_file(path) != content:
                raise ValueError("recovery helper snapshot disagrees with its digest")
        return digest

    def guard_definitions(self):
        check_unit_files(self.h, (SERVICE, TIMER), {f"{UNITS}/timers.target.wants/{TIMER}"})
        return check_guard_dependencies(self.h, SERVICE, TIMER)

    def guard_surface(self, digest, present, require_edge=True):
        self.h.directory(self.units)
        definitions = self.guard_files(digest) if present else {SERVICE: None, TIMER: None}
        effective = self.guard_definitions()
        for unit, data in definitions.items():
            path = self.units / unit
            if os.path.lexists(path):
                if not present or self.h.trusted_file(path) != data:
                    raise ValueError(f"foreign rollback unit: {unit}")
            elif present:
                raise ValueError(f"missing rollback unit: {unit}")
            fields = effective[unit]
            expected = str(path) if present else ""
            if (fields.get("DropInPaths") or fields.get("FragmentPath", "") != expected
                    or fields.get("LoadState") != ("loaded" if present else "not-found")):
                raise ValueError(f"unexpected effective systemd definition: {unit}")
        edge = self.units / "timers.target.wants" / TIMER
        if os.path.lexists(edge.parent):
            self.h.directory(edge.parent)
        if os.path.lexists(edge) and (not present or not edge.is_symlink()
                                     or edge.resolve() != self.units / TIMER):
            raise ValueError("foreign rollback timer enablement")
        if present and require_edge and not edge.is_symlink():
            raise ValueError("rollback timer lacks boot enablement")

    def arm(self, digest):
        for unit, data in self.guard_files(digest).items():
            path = self.units / unit
            if not os.path.lexists(path):
                put(path, data, mode=0o644)
            if self.h.trusted_file(path) != data:
                raise ValueError(f"foreign rollback unit: {unit}")
        self.h.systemctl("daemon-reload")
        self.guard_surface(digest, True, require_edge=False)
        self.h.systemctl("enable", "--now", TIMER)
        self.verify_guard(digest)

    def verify_guard(self, digest):
        self.guard_surface(digest, True)
        if self.h.systemctl("is-enabled", TIMER) != "enabled" or self.h.systemctl("is-active", TIMER) != "active":
            raise ValueError("rollback timer did not verify as enabled and active")

    def cleanup(self, state):
        p = state["pending"]
        files = self.guard_files(p["helper"])
        for name, data in files.items():
            path = self.units / name
            if os.path.lexists(path) and self.h.trusted_file(path) != data:
                raise ValueError(f"refusing to remove a foreign rollback unit: {name}")
        edge = self.units / "timers.target.wants" / TIMER
        if os.path.lexists(edge.parent):
            self.h.directory(edge.parent)
        if os.path.lexists(edge) and (not edge.is_symlink() or edge.resolve() != self.units / TIMER):
            raise ValueError("refusing to remove foreign rollback timer enablement")
        if (self.units / TIMER).exists():
            fields = self.guard_definitions()[TIMER]
            if fields["DropInPaths"]:
                raise ValueError("refusing to stop a foreign timer")
            if fields["LoadState"] == "loaded" and fields["FragmentPath"] == str(self.units / TIMER):
                self.h.systemctl("stop", TIMER)
            elif fields["LoadState"] != "not-found" or fields["FragmentPath"]:
                raise ValueError("unexpected rollback timer definition during cleanup")
        if edge.is_symlink():
            remove(edge)
        for name in files:
            path = self.units / name
            if path.exists():
                remove(path)
        self.h.systemctl("daemon-reload")
        if p["target"] not in state["history"]:
            root = self.roots / Path(p["target"]).name
            if os.path.lexists(root):
                if not root.is_symlink() or os.readlink(root) != p["target"]:
                    raise ValueError("refusing to release a foreign GC root")
                remove(root)
        state["pending"] = None
        self.save(state)

    def stale(self, p):
        return (p["boot"] != self.h.boot_id() or self.h.now() >= p["deadline"]
                or self.h.uptime() >= p["uptime_deadline"])

    def apply(self, state, target):
        action, view, _ = self.plan(state, target)
        if action == "no-change":
            return {"result": action, "target": target}
        p = state["pending"]
        if not p:
            digest = self.snapshot_helper()
            p = {"target": target, "previous": state["accepted"], "registered": view["registered"],
                 "selector": view["selector"], "helper": digest, "stage": "arming",
                 "deadline": self.h.now() + WINDOW_SECONDS, "boot": self.h.boot_id(),
                 "uptime_deadline": self.h.uptime() + WINDOW_SECONDS}
            state["pending"] = p
            self.save(state)
        if p["stage"] in ("confirmed", "restored"):
            self.cleanup(state)
            return {"result": p["stage"]}
        if self.stale(p) or p["stage"] == "restoring":
            self.rollback(state)
            raise ValueError("previous trial was rolled back; inspect the host before retrying")
        self.pin(target)
        if p["stage"] == "arming":
            self.arm(p["helper"])
        else:
            self.verify_guard(p["helper"])
        if p["stage"] == "ready":
            self.verify(view, target)
            self.healthy()
            return {"result": "awaiting-confirmation", "target": target, "deadline": p["deadline"]}
        resuming = p["stage"] == "applying"
        p["stage"] = "applying"
        self.save(state)
        try:
            if resuming:
                self.forget_unrecorded_files(view)
            # A crash after registration can leave the GC root behind the selector.
            if view["selected"] != target or view["current_root"] != target:
                self.h.run(str(Path(target) / "bin/register-profile"))
            self.h.run(str(Path(target) / "bin/activate"))
            self.verify(observe(self.h, self.known(state)), target)
            self.healthy()
            self.verify_guard(p["helper"])
            if self.stale(p):
                raise ValueError("activation exceeded its rollback window")
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            self.rollback(state)
            raise ValueError(f"activation failed and the previous state was restored: {error}") from error
        p["stage"] = "ready"
        self.save(state)
        return {"result": "awaiting-confirmation", "target": target, "deadline": p["deadline"]}

    def restore_profile(self, p, known):
        view = registrations(self.h, known)
        saved = p["registered"]
        for name, target in saved.items():
            if view["registered"].get(name) != target:
                raise ValueError(f"prior registration changed: {name}")
        for name, target in view["registered"].items():
            if name not in saved and target != p["target"]:
                raise ValueError(f"unexpected registration during trial: {name}")
        for path, current, desired in ((self.profile, view["selector"], p["selector"]),
                                       (self.extra, view["current_root"], p["previous"])):
            if current != desired:
                if desired is None:
                    remove(path)
                else:
                    swap_link(path, desired)
        for name in view["registered"].keys() - saved.keys():
            remove(self.profile.parent / name)

    def forget_unrecorded_files(self, view):
        # The engine creates links before it publishes its global state file.
        # Deactivation cannot clean links left in that interval by process loss.
        loose = set(view["files"]) - set(view["state_files"])
        if not loose:
            return
        for name in sorted(loose):
            unit = Path(name).name
            if (Path(name).parent == Path("/etc/systemd/system")
                    and unit not in view["services"]):
                self.h.systemctl("stop", unit)
        for name in sorted(loose):
            path = self.h.path(name)
            if not path.is_symlink() or str(path.resolve(strict=True)) != view["files"][name]:
                raise ValueError(f"unrecorded activation link changed during rollback: {name}")
            remove(path)
        self.h.systemctl("daemon-reload")

    def rollback(self, state):
        p = state["pending"]
        if not p:
            return {"result": "no-pending-trial"}
        if p["stage"] in ("restored", "confirmed"):
            self.cleanup(state)
            return {"result": p["stage"]}
        original_stage = p["stage"]
        self.retained(state)
        # The unpinned candidate can be collected after recording "arming".
        # This stage precedes every call into the upstream profile.
        known = state["history"] if original_stage == "arming" else self.known(state)
        view = observe(self.h, known)
        if original_stage != "arming":
            p["stage"] = "restoring"
            self.save(state)
            self.forget_unrecorded_files(view)
            if p["previous"]:
                self.h.run(str(Path(p["previous"]) / "bin/activate"))
            elif not view["empty"]:
                self.h.run(str(Path(p["target"]) / "bin/deactivate"))
            self.restore_profile(p, self.known(state))
        restored = observe(self.h, known)
        self.verify(restored, p["previous"])
        if restored["registered"] != p["registered"] or restored["selector"] != p["selector"]:
            raise ValueError("rollback did not restore exact registration history")
        if p["previous"] and original_stage != "arming":
            self.healthy()
        p["stage"] = "restored"
        self.save(state)
        self.cleanup(state)
        return {"result": "restored", "target": p["previous"]}

    def confirm(self, state):
        p = state["pending"]
        if p and p["stage"] == "confirmed":
            self.cleanup(state)
            return {"result": "confirmed", "target": state["accepted"]}
        if not p or p["stage"] != "ready":
            raise ValueError("no verified trial is awaiting confirmation")
        if self.stale(p):
            self.rollback(state)
            raise ValueError("trial expired or host rebooted; restored previous generation")
        self.verify_guard(p["helper"])
        self.verify(observe(self.h, self.known(state)), p["target"])
        self.healthy()
        if p["target"] not in self.retained(state):
            raise ValueError("candidate GC root disappeared")
        if self.stale(p):
            self.rollback(state)
            raise ValueError("confirmation exceeded its rollback window")
        if p["target"] not in state["history"]:
            state["history"].append(p["target"])
        state["accepted"] = p["target"]
        p["stage"] = "confirmed"
        self.save(state)
        self.cleanup(state)
        return {"result": "confirmed", "target": state["accepted"]}

    def guard(self, state):
        p = state["pending"]
        if p and (self.stale(p) or p["stage"] in ("restoring", "restored", "confirmed")):
            return self.rollback(state)
        return {"result": "waiting" if p else "idle"}


def main(argv=None, host=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "apply"):
        commands.add_parser(name).add_argument("target", metavar="STORE_PATH")
    for name in ("status", "confirm", "rollback", "boot-guard"):
        commands.add_parser(name)
    args = parser.parse_args(argv)
    ctrl = Generations(host or Host())
    try:
        if host is None and not sys.platform.startswith("linux"):
            raise ValueError("run the system generation controller on the target Linux host")
        if args.command in ("plan", "status"):
            state = ctrl.load()
            result = ctrl.preview(state, args.target) if args.command == "plan" else ctrl.status(state)
        else:
            if os.geteuid() != 0:
                raise ValueError("generation changes must be run as root on the target")
            # A refused first enrollment need not create a controller directory.
            # Revalidate under the lock even if two operators race first use.
            if args.command == "apply" and not os.path.lexists(ctrl.dir):
                ctrl.plan(ctrl.load(), args.target)
            with ctrl.lock():
                state = ctrl.load()
                if args.command == "apply":
                    result = ctrl.apply(state, args.target)
                elif args.command == "confirm":
                    result = ctrl.confirm(state)
                elif args.command == "rollback":
                    result = ctrl.rollback(state)
                else:
                    result = ctrl.guard(state)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, KeyError, ValueError, subprocess.SubprocessError) as error:
        print(f"System generation: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
