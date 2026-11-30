"""Exercise a built helper inside an explicitly disposable, network-isolated Ubuntu 24.04 container."""

import json
import os
from pathlib import Path
import pwd
import socket
import stat
import subprocess
import sys


def run(args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
                          env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})


def check(args):
    proc = run(args)
    assert proc.returncode == 0, f"fixture command failed: {args[0]}"


def rehearse(helper):
    directory = Path("/etc/sudoers.d")
    target = directory / "99-sparkwerx-sparkle"
    rule = b"# Managed by SparkWerx for the existing sparkle administrator.\nsparkle ALL=(ALL:ALL) NOPASSWD: ALL\n"
    if (not Path("/.dockerenv").exists() or os.geteuid() != 0 or sys.platform != "linux"
            or any(name != "lo" and int(Path("/sys/class/net", name, "flags").read_text(), 16) & 1
                   for _, name in socket.if_nameindex())
            or 'VERSION_ID="24.04"' not in Path("/etc/os-release").read_text()
            or 'ID=ubuntu' not in Path("/etc/os-release").read_text() or target.exists()
            or os.environ.get("SPARKWERX_DISPOSABLE_SUDO_TEST") != "1"):
        raise SystemExit("Use a fresh network-isolated Noble container with the explicit disposable test flag.")
    try:
        pwd.getpwnam("sparkle")
    except KeyError:
        pass
    else:
        raise SystemExit("The fixture requires an unused test account name.")
    as_user = ["/usr/sbin/runuser", "-u", "sparkle", "--"]
    sudo = [*as_user, "/usr/bin/sudo", "-k", "-n"]

    def expect(action, status, ownership=None, *, user=False, disable=False):
        args = [str(helper), action, "--json"] + (["--disable"] if disable else [])
        proc = run([*as_user, *args] if user else args)
        data = json.loads(proc.stdout)
        assert data["status"] == status and proc.returncode == int(status == "insufficient"), (action, data)
        assert ownership is None or data["ownership"] == ownership, (action, data)
        return data

    def cold(allowed, *, group=False):
        extra = ["-u", "nobody", "-g", "nogroup"] if group else []
        proc = run([*sudo, *extra, "--", "/usr/bin/id", "-u"])
        assert (proc.returncode == 0) == allowed
        if allowed:
            assert proc.stdout.strip() == (str(pwd.getpwnam("nobody").pw_uid) if group else "0")

    expect("plan", "not-applicable")
    check(["/usr/sbin/useradd", "-m", "sparkle"])
    expect("enable", "insufficient")
    assert not target.exists()
    foreign = directory / "98-sparkwerx-fixture"
    foreign.write_text("sparkle ALL=(ALL:ALL) NOPASSWD: /usr/bin/id\n")
    foreign.chmod(0o440)
    cold(True)
    expect("enable", "insufficient")
    assert not target.exists()
    foreign.unlink()
    check(["/usr/sbin/usermod", "-aG", "sudo", "sparkle"])
    directory.chmod(0o750)
    cold(False)
    expect("plan", "changes", "unverified", user=True)
    expect("plan", "changes", "absent")
    assert not target.exists()
    foreign.write_text("this is an invalid sudoers @@@\n")
    foreign.chmod(0o440)
    expect("enable", "insufficient")
    assert not target.exists()
    foreign.unlink()

    # The system's full policy remains syntactically valid while ignoring
    # the drop-in. The postcondition must reject publication and restore absence.
    system = Path("/etc/sudoers")
    stock = system.read_bytes()
    include = b"@includedir /etc/sudoers.d"
    assert stock.count(include) == 1
    system.write_bytes(stock.replace(include, b"# fixture ignores drop-ins"))
    expect("enable", "insufficient")
    assert not target.exists() and not list(directory.glob(".sparkwerx-*"))
    system.write_bytes(stock)

    # An equivalent externally owned rule is adopted, including at our preferred filename.
    foreign_rule = b"sparkle ALL=(ALL:ALL) NOPASSWD: ALL\n"
    for path in (foreign, target):
        path.write_bytes(foreign_rule)
        path.chmod(0o440)
        before = path.stat()
        expect("enable", "no-change", "external")
        expect("disable", "no-change", "external")
        assert path.read_bytes() == foreign_rule and path.stat().st_ino == before.st_ino
        path.unlink()
    target.write_text("# Independent administrator's rule\n")
    target.chmod(0o440)
    expect("enable", "insufficient")
    assert target.exists()
    expect("disable", "no-change", "external")
    assert target.exists()
    target.unlink()
    for link in ("symlink", "hardlink"):
        foreign.write_bytes(foreign_rule)
        foreign.chmod(0o440)
        if link == "symlink":
            target.symlink_to(foreign)
        else:
            os.link(foreign, target)
        expect("disable", "insufficient")
        assert foreign.read_bytes() == foreign_rule and target.exists()
        target.unlink()
        foreign.unlink()

    cold(False)
    expect("enable", "no-change", "owned")
    first = target.stat()
    assert (first.st_uid, first.st_gid, first.st_nlink, stat.S_IMODE(first.st_mode)) == (0, 0, 1, 0o440)
    assert target.read_bytes() == rule
    cold(True)
    cold(True, group=True)
    expect("plan", "no-change", "unverified", user=True)
    expect("enable", "no-change", "owned")
    assert (first.st_ino, first.st_mtime_ns) == (target.stat().st_ino, target.stat().st_mtime_ns)
    # A direct @include requires the file. A failed opt-out must restore the same verified inode.
    system.write_bytes(stock.replace(include, b"@include /etc/sudoers.d/99-sparkwerx-sparkle"))
    expect("disable", "insufficient")
    assert target.stat().st_ino == first.st_ino and target.read_bytes() == rule
    cold(True)
    system.write_bytes(stock)
    # Losing the original independent administrator role blocks default-on.
    check(["/usr/bin/gpasswd", "-d", "sparkle", "sudo"])
    expect("enable", "insufficient")
    check(["/usr/sbin/usermod", "-aG", "sudo", "sparkle"])
    expect("disable", "no-change", "absent")
    cold(False)
    expect("disable", "no-change", "absent")
    # Once another owner provides the same access, withdrawing SparkWerx's
    # own rule must accurately report that effective access remains.
    expect("enable", "no-change", "owned")
    foreign.write_bytes(foreign_rule)
    foreign.chmod(0o440)
    expect("disable", "no-change", "external")
    cold(True)
    assert foreign.read_bytes() == foreign_rule
    foreign.unlink()
    cold(False)
    check(["/usr/sbin/visudo", "-c", "-q"])
    assert not target.exists() and not list(directory.glob(".sparkwerx-*"))
    print("Ubuntu sudo verified: cold login denied, full grant effective, opt-out denied again; ownership and rollback checks passed.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Pass the exact packaged helper path inside the disposable container.")
    rehearse(Path(sys.argv[1]))
