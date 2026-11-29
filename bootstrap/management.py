"""Activate the flake's ARM64 Tailscale provider on a factory DGX Spark."""

import argparse
import fcntl
import hashlib
import inspect as source_inspection
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from typing import NamedTuple

from lib import management_identity, tailscale_cli
from lib.management_identity import enrollment_identity


BASE = Path("/opt/sparkwerx-tailscale")
UNIT = "tailscaled.service"
SYSTEM = Path("/etc/systemd/system")
STATE = Path("/var/lib/sparkwerx-tailscale")
TUNNEL = Path("/sys/class/net/tailscale0")
PROC = Path("/proc")
FILES = {"tailscale": 0o755, "tailscaled": 0o755, UNIT: 0o644}
SYSTEMCTL = "/usr/bin/systemctl"
PATH = "/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/sbin:/usr/local/bin:/snap/bin"


def secure(path, kind):
    info = path.lstat()
    if not kind(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError(f"Expected a root-owned protected path at {path}")


def secure_parents(path):
    for directory in reversed(path.parents):
        secure(directory, stat.S_ISDIR)


def exists(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def own_unit_link(path):
    return path.is_symlink() and path.readlink() == BASE / UNIT


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def system_state():
    keys = ("LoadState", "FragmentPath", "DropInPaths", "ActiveState", "MainPID", "UnitFileState",
            "ControlGroup", "NeedDaemonReload")
    cmd = [SYSTEMCTL, "show", "--all", UNIT, "--property=" + ",".join(keys)]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    values = dict(line.split("=", 1) for line in result.stdout.splitlines())
    if result.returncode in (0, 4) and values.get("LoadState") == "not-found":
        if values.get("FragmentPath"):
            raise ValueError("Systemd returned inconsistent management service ownership")
        # Systemd versions can omit service-specific properties on an absent unit.
        return {"FragmentPath": "", "DropInPaths": "", "ActiveState": "inactive", "MainPID": "0",
                "UnitFileState": "", "ControlGroup": "", "NeedDaemonReload": "no", **values}
    if set(keys) != set(values) or result.returncode:
        raise ValueError("Could not inspect the current systemd service")
    return values


def live_daemons():
    result = subprocess.run(["/usr/bin/pgrep", "-x", "tailscaled"], capture_output=True, text=True, timeout=5)
    if result.returncode not in (0, 1):
        raise ValueError("Could not identify running Tailscale daemons")
    return set(result.stdout.split())


class DaemonProcess(NamedTuple):
    started: bytes
    parent: str
    uids: tuple
    group: str
    program: bytes
    child_mode: bytes
    monitor_uid: bytes


def daemon_process(pid):
    path = PROC / pid
    # stat field 22 is the lifetime identifier in clock ticks. The comm field
    # can contain spaces and parentheses, so split only after its final ') '.
    proc_stat = (path / "stat").read_bytes()
    comm, closing, record = proc_stat.rpartition(b") ")
    fields = record.split()
    if not closing or not comm.startswith(pid.encode() + b" (") or len(fields) < 20 or not fields[19].isdigit():
        raise ValueError("Unreadable daemon lifetime")
    status = dict(line.split(":", 1) for line in (path / "status").read_text().splitlines() if ":" in line)
    parent = status.get("PPid", "").strip()
    uids = tuple(status.get("Uid", "").split())
    if (not parent.isascii() or not parent.isdecimal() or parent.encode() != fields[1]
            or len(uids) != 4 or not all(u.isascii() and u.isdecimal() for u in uids)):
        raise ValueError("Unreadable daemon credentials")
    groups = [line[3:] for line in (path / "cgroup").read_text().splitlines() if line.startswith("0::")]
    if len(groups) != 1 or not groups[0].startswith("/"):
        raise ValueError("Unreadable daemon cgroup")

    # Capture only complete, relevant argv fields. The remaining flags can
    # include the remote identity and the user's command and must stay private.
    with (path / "cmdline").open("rb") as stream:
        words = stream.read(8192).split(b"\0", 4)[:-1]
    if not words or not words[0]:
        raise ValueError("Unreadable daemon command")
    mode = words[2] if len(words) >= 3 and words[1] == b"be-child" else b""
    bound_uid = words[3][6:] if mode == b"ssh-monitor" and len(words) >= 4 and words[3].startswith(b"--uid=") else b""
    return DaemonProcess(fields[19], parent, uids, groups[0], words[0], mode, bound_uid)


def ssh_process_tree(processes, main_pid, unit_group):
    main = processes[main_pid]
    if (main.group != unit_group or not main.program.startswith(b"/") or not main.program.endswith(b"/tailscaled")
            or main.child_mode):
        return False
    for pid, child in processes.items():
        if pid == main_pid:
            continue
        if child.program != main.program or not child.child_mode:
            return False
        if child.group == unit_group or child.group.startswith(unit_group + "/"):
            continue
        scope = re.fullmatch(r"/user\.slice/user-([1-9][0-9]*)\.slice/session-[A-Za-z0-9_-]+\.scope", child.group)
        if not scope or child.child_mode != b"ssh" or child.uids[1] != scope[1]:
            return False
        if child.parent == main_pid:
            continue
        # v1.104.7 ssh/tailssh/monitor_client.go starts one root monitor per
        # connection. Its first option binds the target UID before it spawns ssh.
        monitor = processes.get(child.parent)
        if (not monitor or monitor.parent != main_pid or monitor.group != unit_group
                or monitor.uids != ("0",) * 4 or monitor.program != main.program
                or monitor.child_mode != b"ssh-monitor" or monitor.monitor_uid != scope[1].encode()
                or child.uids != (scope[1],) * 4):
            return False
    return True


def service_processes_match(service, pids):
    main_pid = service["MainPID"]
    if main_pid not in pids or not all(re.fullmatch(r"[1-9][0-9]*", pid) for pid in pids):
        return False
    if pids == {main_pid}:
        return live_daemons() == pids and system_state() == service
    group = service["ControlGroup"]
    if not group or group == "/" or not group.startswith("/"):
        return False
    try:
        processes = {pid: daemon_process(pid) for pid in pids}
        if not ssh_process_tree(processes, main_pid, group):
            return False
        # Reject partial reads, changed ancestry, PID reuse and a changed process
        # census. A subsequent plan can observe a settled connection.
        return (all(daemon_process(pid) == observed for pid, observed in processes.items())
                and live_daemons() == pids and system_state() == service)
    except (OSError, ValueError):
        return False


def inspect(pin, require_loaded=False, service=None, *, allow_pending_reload=False):
    secure_parents(BASE)
    secure_parents(SYSTEM / UNIT)
    owned = exists(BASE)
    if owned:
        secure(BASE, stat.S_ISDIR)
        if {p.name for p in BASE.iterdir()} != set(FILES):
            raise ValueError("Existing provider directory differs from this release")
        for name, mode in FILES.items():
            path = BASE / name
            secure(path, stat.S_ISREG)
            with path.open("rb") as stream:
                if (stat.S_IMODE(path.stat().st_mode) != mode
                        or hashlib.file_digest(stream, "sha256").hexdigest() != pin["files"][name]):
                    raise ValueError("Existing provider contents differ from this release")
    service = system_state() if service is None else service
    enabled = service["UnitFileState"] == "enabled"
    for link in (SYSTEM / UNIT, SYSTEM / "multi-user.target.wants" / UNIT):
        if exists(link.parent):
            secure(link.parent, stat.S_ISDIR)
        if exists(link):
            if not owned or not own_unit_link(link):
                raise ValueError("The management unit name is already owned by another provider")
        elif owned and enabled:
            raise ValueError("Boot activation differs from the pinned management unit links")
    fragment = service["FragmentPath"]
    owned_fragment = (fragment == str(BASE / UNIT)
                      or fragment == str(SYSTEM / UNIT) and own_unit_link(SYSTEM / UNIT))
    if (service["LoadState"] != "not-found"
            and (not owned or service["LoadState"] != "loaded" or not owned_fragment)) or service["DropInPaths"]:
        raise ValueError("An existing systemd provider or override needs operator review")
    pending_owned_reload = allow_pending_reload and owned and owned_fragment and service["NeedDaemonReload"] == "yes"
    if service["LoadState"] == "loaded" and service["NeedDaemonReload"] != "no" and not pending_owned_reload:
        raise ValueError("The loaded service differs from its on-disk systemd configuration")
    if (require_loaded or service["ActiveState"] == "active") and service["LoadState"] != "loaded":
        raise ValueError("Systemd did not load the pinned management unit")

    if any(shutil.which(name, path=PATH) for name in ("tailscale", "tailscaled")):
        raise ValueError("An existing Tailscale installation needs operator review")
    foreign = [Path("/var/lib/tailscale"), Path("/etc/default/tailscaled"), Path("/etc/tailscale")]
    foreign.extend(Path(directory) / UNIT for directory in
                   ("/usr/lib/systemd/system", "/usr/local/lib/systemd/system", "/run/systemd/system"))
    if not owned:
        foreign += [STATE, Path("/var/cache/sparkwerx-tailscale")]
    active = service["ActiveState"] == "active"
    pids = live_daemons()
    if (active and not service_processes_match(service, pids)) or (not active and pids):
        raise ValueError("A running Tailscale daemon has a different owner")
    if not active:
        foreign += [TUNNEL, Path("/run/tailscale")]
    elif not owned or service["MainPID"] == "0":
        raise ValueError("Could not identify the running Tailscale service")
    elif os.geteuid() == 0 and (Path("/proc") / service["MainPID"] / "exe").resolve() != BASE / "tailscaled":
        raise ValueError("The running daemon differs from the managed executable")
    if any(exists(path) for path in foreign):
        raise ValueError("An existing tunnel, daemon state or enrollment needs operator review")
    for directory in (STATE, Path("/var/cache/sparkwerx-tailscale"), Path("/run/tailscale")):
        secure_parents(directory)
        if exists(directory):
            secure(directory, stat.S_ISDIR)
    return owned, active, enabled


def install(bundle, pin):
    with tempfile.TemporaryDirectory(dir=BASE.parent, prefix=".sparkwerx-tailscale-") as stage:
        dest = Path(stage) / BASE.name
        dest.mkdir(mode=0o755)
        dest.chmod(0o755)
        for name, mode in FILES.items():
            path = dest / name
            with bundle.open(name) as incoming, path.open("xb") as out:
                shutil.copyfileobj(incoming, out)
                os.fchmod(out.fileno(), mode)
                out.flush()
                os.fsync(out.fileno())
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != pin["files"][name]:
                    raise ValueError("Provider payload failed verification")
        sync_dir(dest)
        sync_dir(dest.parent)
        dest.rename(BASE)
        sync_dir(BASE.parent)
        sync_dir(Path(stage))


def tail_json(*args):
    # Both commands return private state. Only individual fields are consumed.
    result = subprocess.run([BASE / "tailscale", *args], capture_output=True, timeout=10)
    if result.returncode:
        raise ValueError("The local Tailscale daemon did not confirm its state")
    data = json.loads(result.stdout)
    if not isinstance(data, dict):
        raise ValueError("Could not inspect the local Tailscale daemon")
    return data


def auto_updates(prefs):
    updates = prefs.get("AutoUpdate")
    apply = updates.get("Apply") if isinstance(updates, dict) else None
    return apply if type(apply) is bool else None


def ssh_enabled_at_pin():
    prefs = tail_json("debug", "prefs")
    return prefs.get("RunSSH") is True and auto_updates(prefs) is False


def enroll():
    cli = BASE / "tailscale"
    state = tail_json("status", "--json", "--peers=false")["BackendState"]
    if state != "Running":
        # Only this interactive upstream command presents the private login URL.
        # Release the installation lock if an approval or lost terminal leaves it waiting.
        args = ["--ssh", "--accept-dns=false"] if state in ("NoState", "NeedsLogin") else []
        result = subprocess.run([cli, "up", *args, "--timeout=5m"])
        if result.returncode:
            raise ValueError("Tailscale sign-in is incomplete. Check network access and device approval, then retry apply.")
    if not ssh_enabled_at_pin():
        subprocess.run([cli, "set", "--ssh=true", "--auto-update=false"], check=True)
        if not ssh_enabled_at_pin():
            raise ValueError("The daemon did not confirm Tailscale SSH and pinned updates")
    report = tail_json("status", "--json", "--peers=false")
    if report.get("BackendState") != "Running" or not TUNNEL.exists():
        raise ValueError("Kernel Tailscale login is incomplete. Keep the console and retry apply.")
    enrollment_identity(report.get("Self"))
    print("To show the private login and stable device ID, run management handoff as the ordinary Spark user.")


def local_identity():
    return management_identity.current_identity(BASE / "tailscale", PATH)


def show_handoff():
    if platform.system() != "Linux" or platform.machine() != "aarch64":
        raise ValueError("Run management handoff on the ARM64 Spark. Run management verify on the workstation.")
    account, dns, node = local_identity()
    print("Private management handoff")
    print("Unix account:", account)
    print("Assigned DNS name:", dns)
    print("Workstation login:", f"{account}@{dns}")
    print("Stable node ID:", node)


def verify_handoff(destination, expected_id):
    account, _, hostname = destination.partition("@")
    management_identity.ordinary_login(account)
    dns, expected_id = enrollment_identity({"DNSName": hostname, "ID": expected_id})
    managed = BASE / "tailscale"
    cli = tailscale_cli.tailscale_cli(managed, PATH)
    if not cli:
        raise ValueError("Install or enable the Tailscale CLI on this workstation, then retry.")
    # Stream the same observer used by the console. A restored Spark needs only
    # factory Python and its enrolled provider. It does not need the checkout.
    worker = (source_inspection.getsource(tailscale_cli) + "\n" + source_inspection.getsource(management_identity)
              + f"\nreport_endpoint(Path({str(managed)!r}), {PATH!r})\n")
    try:
        result = subprocess.run([cli, "ssh", f"{account}@{dns}", "/usr/bin/python3 -I -B -"],
                                input=worker, capture_output=True, text=True, timeout=45)
    except subprocess.TimeoutExpired:
        raise ValueError("Tailscale SSH timed out. Check the Spark is online and complete any tailnet approval, then retry.") from None
    except (OSError, UnicodeError):
        raise ValueError("The workstation could not run the Tailscale SSH identity check.") from None
    if result.returncode:
        raise ValueError("Tailscale SSH did not complete the remote check. Confirm device visibility, tags and approval, "
                         "the SSH rule for the requested Unix account, and factory Python on the Spark. For interactive "
                         "reauthorization, open tailscale ssh USER@ASSIGNED-DNS privately, then repeat verify.")
    try:
        reply = json.loads(result.stdout) if len(result.stdout) <= 2048 else None
    except ValueError:
        reply = None
    if reply == {"error": "identity-unavailable"}:
        raise ValueError("SSH reached an endpoint, but its ordinary account and running Tailscale enrollment could "
                         "not be read. Run management handoff at the intended Spark console.")
    identity = reply.get("identity") if isinstance(reply, dict) else None
    if not isinstance(identity, list) or len(identity) != 3 or not all(isinstance(v, str) for v in identity):
        raise ValueError("The SSH endpoint returned an unreadable identity. Check its factory Python and management provider.")
    if identity != [account, dns, expected_id]:
        raise ValueError("The remote login or device identity differs from the console handoff. "
                         "Repeat management handoff on the intended Spark and check its assigned login.")
    print("Verified the intended Unix account and the enrolled Spark over Tailscale SSH.")


def prompt_verify():
    try:
        login = input("Unix account@assigned DNS name from the Spark: ").strip()
        node = input("Stable node ID from the Spark: ").strip()
    except EOFError:
        raise ValueError("Enter both values from the Spark's private management handoff.") from None
    verify_handoff(login, node)


def manage(bundle, action):
    pin = json.loads(bundle.read("release.json"))
    service = system_state()
    owned, active, enabled = inspect(pin, service=service, allow_pending_reload=action in ("plan", "apply"))
    pending_reload = owned and service["NeedDaemonReload"] == "yes"
    print("Pinned Tailscale", pin["version"], "installed" if owned else "to install", flush=True)
    if action == "plan":
        if pending_reload:
            print("Reload systemd and verify the pinned management unit before enrolling.")
        print("Management service:", "active" if active else "stopped",
              "and enabled at boot" if enabled else "and disabled at boot")
        print("Apply enables kernel tailscale0 and tailnet-policy SSH, with local browser approval if needed.")
        return
    link = SYSTEM / UNIT
    if action == "rollback":
        if not owned:
            print("No SparkWerx provider to deactivate.")
            return
        if active:
            subprocess.run([SYSTEMCTL, "stop", UNIT], check=True)
        if enabled or exists(link):
            # systemctl disable can remove extra links created by another operator.
            for owned_link in (SYSTEM / "multi-user.target.wants" / UNIT, link):
                if exists(owned_link):
                    if not own_unit_link(owned_link):
                        raise ValueError("The management unit link changed during rollback")
                    owned_link.unlink()
                    sync_dir(owned_link.parent)
            subprocess.run([SYSTEMCTL, "daemon-reload"], check=True)
        print("Management service deactivated. The pinned files and private enrollment are retained.")
        return
    if not owned:
        install(bundle, pin)
    if not exists(link):
        link.symlink_to(BASE / UNIT)
        sync_dir(SYSTEM)
    if pending_reload or not enabled or not active:
        subprocess.run([SYSTEMCTL, "daemon-reload"], check=True)
        _, active, enabled = inspect(pin, require_loaded=True)
        if not enabled:
            # Enable changes the unit links. Let systemd reload them, then
            # recheck the effective unit before starting the privileged daemon.
            subprocess.run([SYSTEMCTL, "enable", UNIT], check=True)
            _, active, enabled = inspect(pin, require_loaded=True)
            if not enabled:
                raise ValueError("Systemd did not enable the pinned management unit")
        if not active:
            subprocess.run([SYSTEMCTL, "start", UNIT], check=True)
        sync_dir(SYSTEM / "multi-user.target.wants")
    _, active, enabled = inspect(pin, require_loaded=True)
    if not active or not enabled:
        raise ValueError("Systemd did not confirm the managed daemon and boot activation")
    enroll()
    print("Kernel Tailscale is running. Verify the intended Unix login from the management workstation.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    for action in ("plan", "apply", "rollback", "handoff", "verify"):
        modes.add_argument("--" + action, dest="action", action="store_const", const=action)
    action = parser.parse_args().action
    if action == "verify":
        prompt_verify()
        return
    if action == "handoff":
        show_handoff()
        return
    if platform.system() != "Linux" or platform.machine() != "aarch64":
        raise ValueError("This provider requires ARM64 Linux on the restored Spark")
    archive = Path(sys.argv[0]).absolute()
    if action != "plan":
        if os.geteuid() != 0 or not sys.flags.isolated:
            raise ValueError("Use the verified local activation command printed by the workstation build")
        secure_parents(archive)
        secure(archive, stat.S_ISREG)
        if action == "apply" and not Path("/dev/net/tun").is_char_device():
            raise ValueError("The kernel tunnel device /dev/net/tun is unavailable")
        os.environ.clear()
        os.environ.update(HOME="/root", LANG="C")
        os.chdir("/")
    os.environ["PATH"] = PATH
    with zipfile.ZipFile(archive) as bundle:
        # Lock the protected directory inode. Reading a fresh plan creates no lock file.
        fd = os.open(BASE.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH if action == "plan" else fcntl.LOCK_EX)
            manage(bundle, action)
        finally:
            os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("Management command interrupted. Repeat the intended command to resume.")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        sys.exit(f"Management bootstrap stopped: {error}")
