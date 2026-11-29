"""Review or manage the two Ubuntu AppArmor attachments pinned by the Nix wrapper."""

import argparse
import fcntl
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path


PROFILES = Path("/etc/apparmor.d")
STATE = Path("/var/lib/sparkwerx-assistant-policy")
KERNEL = Path("/sys/kernel/security/apparmor/profiles")
RESTRICTION = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
PARSER = "/usr/sbin/apparmor_parser"
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
PROGRAMS = {"chatgpt": "ChatGPT", "claude-desktop": "claude-desktop"}


def trusted(path, kind):
    info = path.lstat()
    if path.resolve() != path or not kind(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError(f"expected root-owned protected path: {path}")


def attachment(package, root):
    if root.parent != Path("/nix/store") or not re.fullmatch(
        rf"[0-9a-z]{{32}}-{package}-[0-9]+\.[0-9]+\.[0-9]+", root.name
    ):
        raise ValueError("unexpected Nix package path")
    trusted(root.parent.parent, stat.S_ISDIR)
    store = root.parent.lstat()
    if not stat.S_ISDIR(store.st_mode) or store.st_uid != 0 or (
        store.st_mode & 0o022 and not store.st_mode & stat.S_ISVTX
    ):
        raise ValueError("Nix store must protect its root-owned entries from replacement")
    exe = root / "lib" / package / PROGRAMS[package]
    for directory in (root, root / "lib", exe.parent):
        trusted(directory, stat.S_ISDIR)
    trusted(exe, stat.S_ISREG)
    name = f"sparkwerx-{root.name}"
    source = root / "share/sparkwerx/apparmor" / name
    trusted(source, stat.S_ISREG)
    expected = f'abi <abi/4.0>,\ninclude <tunables/global>\nprofile {name} "{exe}" flags=(unconfined) {{\n  userns,\n}}\n'
    if source.read_text() != expected:
        raise ValueError("profile differs from the exact reviewed executable attachment")
    return name, expected.encode()


def loaded_names():
    try:
        return {line.rsplit(" (", 1)[0] for line in KERNEL.read_text().splitlines()}
    except PermissionError:
        return None
    except FileNotFoundError:
        # An active restriction requires securityfs for authoritative mutations.
        return None


def disk_state(name, content):
    saved = STATE / name
    managed = PROFILES / name
    if STATE.exists() or STATE.is_symlink():
        trusted(STATE, stat.S_ISDIR)
    if saved.exists() or saved.is_symlink():
        trusted(saved, stat.S_ISREG)
        if saved.read_bytes() != content:
            raise ValueError(f"modified saved policy: {saved}")
    if managed.is_symlink():
        if os.readlink(managed) != str(saved) or not saved.exists():
            raise ValueError(f"foreign or broken policy link: {managed}")
        return "installed"
    if managed.exists():
        raise ValueError(f"existing policy is not managed by this helper: {managed}")
    return "staged" if saved.exists() else "absent"


def save_exclusive(path, data):
    fd, tmp = tempfile.mkstemp(prefix=".stage-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
            os.fsync(stream.fileno())
        os.link(tmp, path)
    finally:
        os.unlink(tmp)


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def run_parser(action, path):
    subprocess.run([PARSER, action, "--skip-read-cache", "--skip-cache", str(path)], check=True, env=ENV)


def operate(action, packages):
    required = RESTRICTION.exists() and RESTRICTION.read_text().strip() == "1"
    entries = {pkg: attachment(pkg, path) for pkg, path in packages.items()}
    if not required and not (PROFILES.exists() and STATE.exists()):
        return {"status": "no-change", "required": False, "profiles": []}
    trusted(PROFILES, stat.S_ISDIR)
    trusted(STATE.parent, stat.S_ISDIR)
    if action != "plan" and os.geteuid() != 0:
        raise ValueError("apply and rollback require an explicitly authorized administrator invocation")
    boot = subprocess.run(
        ["/usr/bin/systemctl", "--root=/", "is-enabled", "apparmor.service"],
        capture_output=True, text=True, env=ENV,
    ).stdout.strip() == "enabled"
    # The directory already exists. A flock serializes this helper's writers
    # without creating a global lockfile or touching other applications.
    lock = os.open(PROFILES, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_SH if action == "plan" else fcntl.LOCK_EX)
        loaded = loaded_names()
        rows = []
        for pkg, (name, data) in entries.items():
            disk = disk_state(name, data)
            active = None if loaded is None else name in loaded
            if active and disk != "installed":
                raise ValueError(f"kernel profile lacks SparkWerx ownership: {name}")
            if any(os.path.lexists(PROFILES / sub / name) for sub in ("disable", "force-complain")):
                raise ValueError(f"administrator override present: {name}")
            rows.append(dict(package=pkg, profile=name, file=str(PROFILES / name), disk=disk, loaded=active))
        if action == "plan":
            changes = required and any(r["disk"] != "installed" or r["loaded"] is False for r in rows)
            status = "changes" if changes else "no-change"
            if required and (not boot or not (PROFILES / "abi/4.0").is_file()):
                status = "insufficient"
            return dict(status=status, required=required, bootEnabled=boot, profiles=rows)
        if action == "apply" and not required:
            return dict(status="no-change", required=False, bootEnabled=boot, profiles=rows)
        if loaded is None:
            raise ValueError("kernel profile inventory is unavailable")
        if action == "apply" and not (boot and (PROFILES / "abi/4.0").is_file()):
            raise ValueError("Ubuntu AppArmor 4 and its enabled boot service are required")
        for row in rows:
            name, data = entries[row["package"]]
            saved = STATE / name
            target = PROFILES / name
            if action == "apply":
                if row["disk"] == "absent":
                    STATE.mkdir(mode=0o755, exist_ok=True)
                    trusted(STATE, stat.S_ISDIR)
                    save_exclusive(saved, data)
                    sync_dir(STATE)
                    sync_dir(STATE.parent)
                if row["disk"] != "installed":
                    target.symlink_to(saved)
                    sync_dir(PROFILES)
                if not row["loaded"]:
                    run_parser("--add", target)
                wanted = True
            else:
                if row["loaded"]:
                    run_parser("--remove", saved)
                if row["disk"] == "installed":
                    target.unlink()
                    sync_dir(PROFILES)
                if row["disk"] != "absent":
                    saved.unlink()
                    sync_dir(STATE)
                wanted = False
            row["disk"] = disk_state(name, data)
            now = loaded_names()
            row["loaded"] = None if now is None else name in now
            if row["loaded"] is not wanted or row["disk"] != ("installed" if wanted else "absent"):
                raise ValueError(f"post-operation verification failed: {name}")
        return dict(status="applied" if action == "apply" else "rolled-back", required=required,
                    bootEnabled=boot, profiles=rows)
    finally:
        os.close(lock)


def main(argv):
    # The store wrapper supplies both roots before the public arguments.
    roots = dict(zip(PROGRAMS, map(Path, argv[:2]), strict=True))
    parser = argparse.ArgumentParser(prog="sparkwerx-desktop-policy")
    parser.add_argument("action", choices=["plan", "apply", "rollback"])
    parser.add_argument("applications", nargs="*", metavar="APP")
    args = parser.parse_args(argv[2:])
    names = args.applications or list(PROGRAMS)
    if any(name not in PROGRAMS for name in names) or len(set(names)) != len(names):
        parser.error("select each of chatgpt and claude-desktop at most once")
    try:
        result = operate(args.action, {name: roots[name] for name in names})
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(json.dumps({"status": "insufficient", "reason": str(exc)}))
        return 1
    print(json.dumps(result))
    return int(result["status"] == "insufficient")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
