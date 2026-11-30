"""Manage passwordless sudo for the existing sparkle administrator on Ubuntu."""

import argparse
from contextlib import contextmanager
import ctypes
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
import subprocess
import sys


USER = "sparkle"
DIRECTORY = Path("/etc/sudoers.d")
NAME = "99-sparkwerx-sparkle"
RULE = (b"# Managed by SparkWerx for the existing sparkle administrator.\n"
        b"sparkle ALL=(ALL:ALL) NOPASSWD: ALL\n")
VISUDO = "/usr/sbin/visudo"
SUDO = "/usr/bin/sudo"
ENV = {"LANG": "C", "LC_ALL": "C", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def result(status, ownership, message):
    return {"status": status, "ownership": ownership, "message": message}


def installed_helper():
    path = Path(__file__).absolute()
    output = path.parent.parent
    require(sys.flags.isolated and output.parent == Path("/nix/store")
            and re.fullmatch(r"[0-9abcdfghijklmnpqrsvwxyz]{32}-sparkwerx-sudo-policy", output.name)
            and path == output / "bin/sparkwerx-sudo-policy", "Use the exact installed Nix sudo-policy helper.")
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        kind = stat.S_ISREG if part == path else stat.S_ISDIR
        sticky_store = part == Path("/nix/store") and info.st_mode & stat.S_ISVTX
        require(kind(info.st_mode) and info.st_uid == 0 and (sticky_store or not info.st_mode & 0o022),
                "The installed helper path is not protected.")


def run(args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                          cwd="/", env=ENV, timeout=15)


def ordinary_account():
    try:
        account = pwd.getpwnam(USER)
    except KeyError:
        return None
    require(account.pw_name == USER and account.pw_uid > 0 and pwd.getpwuid(account.pw_uid).pw_name == USER,
            "The sparkle account does not resolve to a unique ordinary Unix identity.")
    return account


def privileges(text):
    """Interpret sudo's evaluated, host-specific long list in the C locale."""
    sections = re.split(r"^Sudoers entry:[ \t]*([^\n]*)\n", text, flags=re.MULTILINE)
    entries = []
    for source, body in zip(sections[1::2], sections[2::2]):
        attrs, sep, commands = body.partition("    Commands:\n")
        fields = {}
        valid = bool(sep)
        for line in attrs.splitlines():
            key, colon, value = line.strip().partition(": ")
            if not colon or key in fields:
                valid = False
            fields[key] = value
        cmds = [line.strip() for line in commands.splitlines() if line.strip()]
        options = fields.get("Options", "")
        valid = (valid and set(fields) <= {"RunAsUsers", "RunAsGroups", "Options"}
                 and options in ("", "authenticate", "!authenticate"))
        broad = (valid and cmds == ["ALL"] and fields.get("RunAsUsers") in ("ALL", "root")
                 and fields.get("RunAsGroups") in (None, "ALL"))
        all_groups = broad and fields.get("RunAsUsers") == fields.get("RunAsGroups") == "ALL"
        # A later purely positive grant cannot revoke an existing administrator role.
        # Treat negations, unusual options and unsupported output as inconclusive.
        positive = valid and bool(cmds) and all(c == "ALL" or c.startswith("/") for c in cmds)
        entries.append((source, broad, all_groups, positive, options == "!authenticate"))
    return entries


def authority(entries):
    admin = passwordless = False
    for _, broad, all_groups, positive, nopass in entries:
        admin = broad or (admin and positive)
        passwordless = (all_groups and nopass) or (passwordless and positive and nopass)
    return admin, passwordless


def listing(account):
    if os.geteuid() == 0:
        args = [SUDO, "-n", "-ll", "-U", USER]
    elif os.getuid() == os.geteuid() == account.pw_uid:
        # Combined with a list operation -k ignores the timestamp without refreshing it.
        args = [SUDO, "-k", "-n", "-ll"]
    else:
        return []
    observed = run(args)
    return privileges(observed.stdout) if observed.returncode == 0 else []


@contextmanager
def policy_directory():
    with_root = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open("/", with_root)
    try:
        for part in DIRECTORY.relative_to("/").parts:
            child = os.open(part, with_root, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
            info = os.fstat(descriptor)
            require(info.st_uid == 0 and not info.st_mode & 0o022, "The sudo policy directory is not protected.")
        yield descriptor
    finally:
        os.close(descriptor)


def inspect_file(directory, name=NAME):
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return "absent", None
    require(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0 and info.st_nlink == 1
            and not info.st_mode & 0o022, "The sudo drop-in has unexpected ownership, links or permissions.")
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except PermissionError:
        if os.geteuid() == 0:
            raise
        return "unverified", None
    with os.fdopen(fd, "rb") as data:
        current = os.fstat(data.fileno())
        require(os.path.samestat(info, current) and stat.S_IMODE(info.st_mode) == stat.S_IMODE(current.st_mode),
                "The sudo drop-in changed during inspection.")
        owned = data.read(len(RULE) + 1) == RULE
    if owned:
        require(stat.S_IMODE(info.st_mode) == 0o440, "The managed sudo rule has unexpected permissions.")
    return ("owned" if owned else "external"), (info.st_dev, info.st_ino)


def validate(path=None):
    check = run([VISUDO, "-c", "-q"] + (["-f", str(path)] if path else []))
    require(check.returncode == 0, "visudo rejected the staged rule." if path else
            "visudo could not validate the complete system sudo policy.")


def plan(ownership, enabled):
    root = os.geteuid() == 0
    if root:
        validate()
    if not enabled:
        if ownership == "owned":
            return result("changes", ownership, "Remove only the verified SparkWerx sudo rule.")
        if ownership == "unverified":
            return result("changes", ownership, "Administrator preview is needed to identify the protected drop-in.")
        account = ordinary_account()
        if account and authority(listing(account))[1]:
            return result("no-change", "external", "SparkWerx has no rule to remove. An external full passwordless grant remains active.")
        return result("no-change", ownership, "SparkWerx has no rule to remove. Other sudo policy stays under its owner.")
    account = ordinary_account()
    if account is None:
        if ownership == "owned":
            return result("insufficient", ownership, "The sparkle account is absent. Disable its stale managed rule.")
        return result("not-applicable", ownership, "The ordinary sparkle account does not exist.")
    entries = listing(account)
    own_path = str(DIRECTORY / NAME)
    # Noble's sudo identifies the source file for each evaluated entry. An owned
    # rule can never supply its own proof that this was already an administrator.
    baseline = ([entry for entry in entries if entry[0] != own_path]
                if ownership in ("owned", "unverified") else entries)
    admin, _ = authority(baseline)
    _, effective = authority(entries)
    if root:
        require(entries and all(entry[0].startswith("/") for entry in entries),
                "Cannot establish the existing administrator policy from sudo's evaluated source entries.")
        require(admin, "The account lacks an independently verified unrestricted sudo administrator role.")
    if effective and admin:
        observed = "external" if ownership == "absent" else ownership
        return result("no-change", observed, "The full passwordless sudo policy is already effective.")
    if ownership in ("owned", "external"):
        return result("insufficient", ownership, "The occupied sudo drop-in cannot establish the requested full grant.")
    if not root:
        return result("changes", "unverified", "Preview the existing administrator role and protected rule with local sudo.")
    return result("changes", ownership, "Enable full passwordless sudo only for the existing sparkle administrator.")


def move_new(directory, source, destination):
    # Linux RENAME_NOREPLACE never clobbers an independently created rule.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    if rename(directory, os.fsencode(source), directory, os.fsencode(destination), 1) != 0:
        raise OSError(ctypes.get_errno(), "Could not move the sudo drop-in without replacing another file.")


def discard_temp(directory, name, identity):
    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    require((info.st_dev, info.st_ino) == identity, "The staged sudo file changed. Inspect its ownership.")
    os.unlink(name, dir_fd=directory)


def stage(directory, name):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    info = os.fstat(fd)
    identity = info.st_dev, info.st_ino
    try:
        with os.fdopen(fd, "wb") as data:
            data.write(RULE)
            data.flush()
            os.fchown(data.fileno(), 0, 0)
            os.fchmod(data.fileno(), 0o440)
            os.fsync(data.fileno())
        validate(DIRECTORY / name)
    except BaseException:
        discard_temp(directory, name, identity)
        raise
    return identity


def withdraw(directory, destination, identity):
    require(inspect_file(directory) == ("owned", identity), "The owned sudo rule changed. Retry after inspection.")
    move_new(directory, NAME, destination)
    try:
        require(inspect_file(directory, destination) == ("owned", identity), "The sudo rule changed during removal.")
    except BaseException:
        # Restore even an unreadable replacement, without clobbering a newer rule.
        move_new(directory, destination, NAME)
        raise


def mutate(directory, enabled):
    fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
    ownership, identity = inspect_file(directory)
    before = plan(ownership, enabled)
    if before["status"] != "changes":
        return before
    # Dotted names are ignored by sudo's @includedir. Keep the previous inode
    # available until the published full policy has passed verification.
    hidden = ".sparkwerx-" + secrets.token_hex(12)
    if enabled:
        identity = stage(directory, hidden)
        try:
            move_new(directory, hidden, NAME)
        except OSError:
            discard_temp(directory, hidden, identity)
            raise
    else:
        withdraw(directory, hidden, identity)
    try:
        os.fsync(directory)
        after, published = inspect_file(directory)
        require((after == "owned" and published == identity) if enabled else after == "absent",
                "The sudo rule changed during validation.")
        verified = plan(after, enabled)
        require(verified["status"] == "no-change", "The full requested sudo policy was not effective.")
        if enabled:
            raw = run([VISUDO, "-c"])
            require(raw.returncode == 0 and str(DIRECTORY / NAME) + ": parsed OK" in raw.stdout.splitlines(),
                    "The active sudo policy does not include the managed drop-in.")
    except BaseException:
        if enabled:
            withdraw(directory, hidden, identity)
            discard_temp(directory, hidden, identity)
        else:
            require(inspect_file(directory, hidden) == ("owned", identity), "The sudo rollback file changed.")
            move_new(directory, hidden, NAME)
        os.fsync(directory)
        validate()
        raise
    if not enabled:
        discard_temp(directory, hidden, identity)
        os.fsync(directory)
    return verified


def execute(action, enabled):
    require(sys.platform == "linux", "Run the sudo policy helper on Linux.")
    if action != "plan":
        require(os.getuid() == os.geteuid() == 0, "Authorize the installed helper locally with sudo.")
        installed_helper()
    try:
        with policy_directory() as directory:
            if action != "plan":
                return mutate(directory, enabled)
            return plan(inspect_file(directory)[0], enabled)
    except PermissionError:
        if action == "plan" and os.geteuid() != 0:
            return plan("unverified", enabled)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("plan", "enable", "disable"):
        cmd = commands.add_parser(action, allow_abbrev=False)
        cmd.add_argument("--json", action="store_true")
        if action == "plan":
            cmd.add_argument("--disable", action="store_true", help="preview withdrawing the owned grant")
    args = parser.parse_args(argv)
    try:
        record = execute(args.action, args.action != "disable" and not getattr(args, "disable", False))
    except ValueError as error:
        record = result("insufficient", "unverified", str(error))
    except (OSError, KeyError, subprocess.SubprocessError):
        record = result("insufficient", "unverified", "Could not inspect or update the protected system sudo policy.")
    print(json.dumps(record, sort_keys=True) if args.json else record["status"] + " — " + record["message"])
    return int(record["status"] == "insufficient")


if __name__ == "__main__":
    sys.exit(main())
