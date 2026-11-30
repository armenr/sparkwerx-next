"""Own one local systemd timer and pin its Nix closure across garbage collection."""

import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

SERVICE = "sparkwerx-firmware.service"
TIMERS = ("sparkwerx-firmware-check.timer", "sparkwerx-firmware-auto.timer")
DESKTOP = Path("/etc/xdg/autostart/sparkwerx-firmware.desktop")
SYSTEM = Path("/etc/systemd/system")
CONFIG = Path("/etc/sparkwerx-firmware/schedule.json")
GCROOT = Path("/nix/var/nix/gcroots/sparkwerx-firmware")
STORE = Path("/nix/store")
try:
    from .package_paths import PACKAGE as _OUTPUT
except ImportError:
    # A checkout can plan before Nix is installed. Enable verifies the actual store output.
    PACKAGE = Path(__file__).resolve().parent.parent
else:
    PACKAGE = Path(_OUTPUT)
CLOCK = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
OWNER = 0


def add_arguments(subparsers):
    parser = subparsers.add_parser("schedule", help="Manage the target-local firmware timer")
    actions = parser.add_subparsers(dest="schedule_action", required=True)
    for action in ("plan", "enable", "disable", "status"):
        command = actions.add_parser(action)
        if action in ("plan", "enable"):
            command.add_argument("--auto-window", metavar="HH:MM-HH:MM",
                                 help="Allow eligible updates during this daily UTC window")


def _duration(window):
    start, end = (int(clock[:2]) * 60 + int(clock[3:]) for clock in window.split("-"))
    return (end - start) % (24 * 60)


def _selected(window=None):
    if window is None:
        return {"mode": "check", "window": None}
    if (not isinstance(window, str) or not re.fullmatch(CLOCK + "-" + CLOCK, window)
            or _duration(window) < 10):
        raise ValueError("Enter a daily UTC window of at least ten minutes using HH:MM-HH:MM")
    return {"mode": "auto", "window": window}


def in_window(policy, now=None):
    """Compare in UTC. The opening minute is included and the closing minute is excluded."""
    selected = _selected(policy["window"])
    if policy != selected or selected["mode"] != "auto":
        return False
    instant = now if now is not None else dt.datetime.now(dt.timezone.utc)
    if instant.tzinfo is None:
        raise ValueError("A UTC offset is required to evaluate a firmware window")
    clock = instant.astimezone(dt.timezone.utc).strftime("%H:%M")
    start, end = selected["window"].split("-")
    return start <= clock < end if start < end else clock >= start or clock < end


def _secure(path, kind):
    st = path.lstat()
    if st.st_uid != OWNER or not kind(st.st_mode) or st.st_mode & 0o022:
        raise ValueError(f"Expected a protected root-owned path at {path}")


def _parents(path, missing_ok=False):
    for directory in reversed(path.parents):
        try:
            _secure(directory, stat.S_ISDIR)
        except FileNotFoundError:
            if missing_ok:
                break
            raise


def _package(path, require_present=True):
    if path.parent != STORE or not re.fullmatch("[0-9abcdfghijklmnpqrsvwxyz]{32}-sparkwerx-firmware", path.name):
        raise ValueError("Use the built sparkwerx-firmware Nix package to enroll the system timer")
    # A crash before pin creation or just after its release can leave only a receipt.
    if not require_present and not _present(path):
        return path
    _parents(STORE)
    details = STORE.lstat()
    if (not stat.S_ISDIR(details.st_mode) or details.st_uid != OWNER or details.st_mode & 0o002
            or details.st_mode & 0o020 and not details.st_mode & stat.S_ISVTX):
        raise ValueError("The system Nix store is not protected")
    for component in (path, path / "bin", path / "lib", path / "lib/systemd", path / "lib/systemd/system"):
        _secure(component, stat.S_ISDIR)
    _secure(path / "bin/sparkwerx-firmware", stat.S_ISREG)
    for unit in (SERVICE, *TIMERS):
        _secure(path / "lib/systemd/system" / unit, stat.S_ISREG)
    _secure(path / "share/xdg/autostart" / DESKTOP.name, stat.S_ISREG)
    return path


def _present(path):
    return os.path.lexists(path)


def _receipt():
    _parents(CONFIG.parent)
    if not _present(CONFIG.parent):
        return None
    _secure(CONFIG.parent, stat.S_ISDIR)
    if not _present(CONFIG):
        return None
    _secure(CONFIG, stat.S_ISREG)
    receipt = json.loads(CONFIG.read_bytes())
    if (not isinstance(receipt, dict) or set(receipt) != {"schema", "package", "policy"}
            or type(receipt["schema"]) is not int or receipt["schema"] != 1):
        raise ValueError("Unrecognized firmware schedule receipt")
    if not isinstance(receipt["package"], str) or not isinstance(receipt["policy"], dict):
        raise ValueError("Invalid firmware schedule receipt")
    selected = _selected(receipt["policy"].get("window"))
    if selected != receipt["policy"]:
        raise ValueError("Invalid firmware schedule policy")
    return _package(Path(receipt["package"]), require_present=False), selected


def _timer(selected):
    return TIMERS[1] if selected["mode"] == "auto" else TIMERS[0]


def _links(package, selected):
    units = package / "lib/systemd/system"
    return {GCROOT: package, SYSTEM / SERVICE: units / SERVICE, SYSTEM / _timer(selected): units / _timer(selected),
            DESKTOP: package / "share/xdg/autostart" / DESKTOP.name,
            SYSTEM / "timers.target.wants" / _timer(selected): SYSTEM / _timer(selected)}


def _match(path, destination):
    if _present(path):
        if not path.is_symlink() or path.lstat().st_uid != OWNER or path.readlink() != destination:
            raise ValueError(f"Existing path has a different owner or target: {path}")
        return True
    return False


def _systemctl(*args):
    cmd = ["/usr/bin/systemctl", "--system", "--no-pager", "--no-ask-password", *args]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=45,
                            env={"LANG": "C", "TZ": "UTC", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
    if result.returncode != 0 and not (args[0] == "show" and "LoadState=not-found" in result.stdout.splitlines()):
        raise ValueError(f"systemctl {' '.join(args)} failed: {result.stderr.strip() or result.returncode}")
    return result.stdout


def _unit_state(name, fragment, owned, observations=()):
    props = ("LoadState", "ActiveState", "Job", "DropInPaths", "FragmentPath", "NeedDaemonReload")
    formatting = ["--timestamp=us+utc"] if observations else []
    output = _systemctl("show", name, "--all", *formatting, "--property=" + ",".join(props + observations))
    state = dict(line.split("=", 1) for line in output.splitlines())
    if (state.keys() - set(observations) != set(props) or state["DropInPaths"]
            or state["NeedDaemonReload"] not in ("yes", "no")):
        raise ValueError(f"Incomplete service manager state or conflicting drop-in for {name}")
    if state["LoadState"] == "not-found" and not state["FragmentPath"] and state["ActiveState"] == "inactive":
        return state
    if (not owned or state["LoadState"] != "loaded"
            or Path(state["FragmentPath"]) not in (fragment, SYSTEM / fragment.name)):
        raise ValueError(f"An existing systemd unit conflicts with {name}")
    return state


def _inspect(package, selected, owned, *, observations=False):
    links = _links(package, selected)
    _parents(SYSTEM / SERVICE)
    # Before bootstrap a factory node can have neither Nix nor an XDG autostart directory.
    _parents(GCROOT, missing_ok=True)
    _parents(DESKTOP, missing_ok=True)
    wants = SYSTEM / "timers.target.wants"
    if _present(wants):
        _secure(wants, stat.S_ISDIR)
    for path, target in links.items():
        if _match(path, target) and not owned:
            raise ValueError(f"Existing path has no SparkWerx schedule receipt: {path}")

    # Include generated/runtime and vendor units, even if shadowed by a local link.
    search = _systemctl("show", "--property=UnitPath", "--value").split()
    if str(SYSTEM) not in search or not all(Path(p).is_absolute() for p in search):
        raise ValueError("Could not inspect the system manager's unit search path")
    patterns = [pattern for unit in (SERVICE, *TIMERS)
                for pattern in (unit, unit + ".d", "*.wants/" + unit, "*.requires/" + unit)]
    for directory in map(Path, search):
        for pattern in patterns:
            for found in directory.glob(pattern):
                if found not in links or not owned:
                    raise ValueError(f"Conflicting systemd configuration at {found}")
    fragment = package / "lib/systemd/system"
    timer = _unit_state(_timer(selected), fragment / _timer(selected), owned,
                        ("LastTriggerUSec", "NextElapseUSecRealtime") if observations else ())
    service = _unit_state(SERVICE, fragment / SERVICE, owned,
                          ("ExecMainStartTimestamp", "ExecMainExitTimestamp", "Result") if observations else ())
    return links, timer, service


def _sync(directory):
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_receipt(package, selected):
    CONFIG.parent.mkdir(mode=0o755, exist_ok=True)
    _secure(CONFIG.parent, stat.S_ISDIR)
    _sync(CONFIG.parent.parent)
    data = {"schema": 1, "package": str(package), "policy": selected}
    with tempfile.NamedTemporaryFile(dir=CONFIG.parent, prefix=".schedule-", mode="w") as staged:
        json.dump(data, staged)
        staged.flush()
        os.fchmod(staged.fileno(), 0o644)
        os.fsync(staged.fileno())
        # Publish without overwriting an existing configuration.
        os.link(staged.name, CONFIG)
    _sync(CONFIG.parent)


def _pin(package):
    # Register with Nix while the store's GC synchronization is held.
    tool = "/nix/var/nix/profiles/default/bin/nix-store"
    result = subprocess.run([tool, "--option", "substitute", "false", "--add-root", GCROOT,
                             "--realise", package], capture_output=True, text=True, timeout=60,
                            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LANG": "C"})
    if result.returncode or not _match(GCROOT, package):
        raise ValueError(f"Nix could not register the firmware package root: {result.stderr.strip()}")
    _sync(GCROOT.parent)


def notification_enrolled():
    """Whether this package still owns the system's desktop autostart entry."""
    target = PACKAGE / "share/xdg/autostart" / DESKTOP.name
    try:
        return _match(DESKTOP, target)
    except (FileNotFoundError, ValueError):
        return False


def policy():
    """Read a fully enrolled timer policy. A partial or absent enrollment cannot authorize a tick."""
    enrolled = _receipt()
    if enrolled is None:
        raise ValueError("No local firmware schedule is enrolled")
    package, selected = enrolled
    if package != PACKAGE:
        raise ValueError("Tick must run from the enrolled firmware package")
    _package(package)
    for path, target in _links(package, selected).items():
        if not _match(path, target):
            raise ValueError("Local firmware schedule enrollment is incomplete")
    return selected


def _status(package, selected, enrolled, links, timer, service):
    units = {name: {"loaded": state["LoadState"] == "loaded",
                    "need_daemon_reload": state["NeedDaemonReload"] == "yes"}
             for name, state in (("timer", timer), ("service", service))}
    complete = enrolled and package.is_dir() and all(_present(path) for path in links)
    active = timer["ActiveState"] == "active"
    current = complete and active and all(unit["loaded"] and not unit["need_daemon_reload"]
                                          for unit in units.values())
    return {"enrolled": enrolled, "complete": complete, "active": active, "current": current,
            "units": units, "timer": _timer(selected),
            "policy": selected if enrolled else None, "package": str(package) if enrolled else None}


def _run(action, requested):
    enrolled = _receipt()
    package, selected = enrolled or (PACKAGE, requested)
    if action == "enable":
        _package(PACKAGE)
        _parents(GCROOT)
    links, timer, service = _inspect(package, selected, enrolled is not None, observations=action == "status")
    current = _status(package, selected, enrolled is not None, links, timer, service)

    if action == "status":
        started = service.get("ExecMainStartTimestamp") or None
        finished = service.get("ExecMainExitTimestamp") or None
        # A never-run oneshot also reports Result=success. Only expose a result
        # after the main process actually started and finished.
        completed = started and finished and service["ActiveState"] in ("inactive", "failed")
        current["observations"] = {
            "timer": {"last_trigger_utc": timer.get("LastTriggerUSec") or None,
                      "next_due_utc": timer.get("NextElapseUSecRealtime") or None},
            "service": {"active_state": service["ActiveState"], "last_start_utc": started,
                        "last_exit_utc": finished, "result": service.get("Result") if completed else None},
        }
        return current
    if action in ("plan", "enable"):
        compatible = not enrolled or enrolled == (PACKAGE, requested)
        if action == "plan":
            return {**current, "requested": requested, "requested_timer": _timer(requested),
                    "change": ("disable-first" if not compatible else
                               "none" if current["current"] else "enable")}
        if not compatible:
            raise ValueError("Disable the previous schedule before choosing a different package or policy")
        if current["current"]:
            return current
        if not enrolled:
            _write_receipt(package, selected)
        for path, target in links.items():
            if not _match(path, target):
                if path == GCROOT:
                    _pin(package)
                    continue
                if path == DESKTOP or path.parent == SYSTEM / "timers.target.wants":
                    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
                    _secure(path.parent, stat.S_ISDIR)
                path.symlink_to(target)
                _sync(path.parent)
        _systemctl("daemon-reload")
        _, timer, service = _inspect(package, selected, True)
        if any(s["LoadState"] != "loaded" or s["NeedDaemonReload"] != "no" for s in (timer, service)):
            raise ValueError("Systemd did not load the pinned firmware timer and service")
        if timer["ActiveState"] != "active":
            _systemctl("start", _timer(selected))
        links, timer, service = _inspect(package, selected, True)
        result = _status(package, selected, True, links, timer, service)
        if not result["current"]:
            raise ValueError("Systemd did not confirm the pinned firmware schedule is current and active")
        return result
    if action != "disable":
        raise ValueError("Unknown firmware schedule operation")
    if not enrolled:
        return current

    # Never interrupt an in-progress update. Keep its policy and GC root until it exits.
    def check_idle(state):
        if state["ActiveState"] not in ("inactive", "failed") or state["Job"]:
            raise ValueError("The firmware service is running or queued; retry disable after it finishes")

    check_idle(service)
    if timer["LoadState"] == "loaded":
        _systemctl("stop", _timer(selected))
    _, _, service = _inspect(package, selected, True)
    check_idle(service)
    if service["ActiveState"] == "failed":
        _systemctl("reset-failed", SERVICE)
    for path, target in reversed(list(links.items())):
        if path != GCROOT and _match(path, target):
            path.unlink()
            _sync(path.parent)
    _systemctl("daemon-reload")
    _, timer, service = _inspect(package, selected, True)
    if any(s["LoadState"] != "not-found" for s in (service, timer)):
        raise ValueError("Systemd still references the firmware units; the package pin is retained")
    if _match(GCROOT, package):
        GCROOT.unlink()
        _sync(GCROOT.parent)
    CONFIG.unlink()
    _sync(CONFIG.parent)
    return {**_status(package, selected, False, links, timer, service), "timer": None}


def dispatch(args):
    action = args.schedule_action
    mutate = action in ("enable", "disable")
    if mutate and os.geteuid() != OWNER:
        raise ValueError("Run the installed firmware package as root for schedule enable or disable")
    requested = _selected(getattr(args, "auto_window", None))
    _parents(SYSTEM / SERVICE)
    # Cooperating enrollments serialize without creating a file during a plan.
    fd = os.open(SYSTEM, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if mutate else fcntl.LOCK_SH)
        return _run(action, requested)
    finally:
        os.close(fd)
