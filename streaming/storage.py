"""Persist the certificate and pairing store separately from the active login."""

import grp
import json
import os
from pathlib import Path
import pwd
import stat
import tempfile
import uuid

from sessions.graphics import require
from streaming.seat import run


STATE = Path("/var/lib/sparkwerx-sunshine-seat")
INTERIM = Path("/var/lib/sparkwerx-sunshine")
GROUP = "sparkwerx-stream"
UINPUT = Path("/dev/uinput")
FILES = ("sunshine.key", "sunshine.pem", "state.json", "admin-state.json")


def atomic(path, data, mode=0o600):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as file:
            os.fchmod(file.fileno(), mode)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(name).unlink(missing_ok=True)


def private_state():
    STATE.mkdir(mode=0o700, exist_ok=True)
    st = STATE.lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o077,
            "unexpected ownership or permissions on the Sunshine controller state")


def service_group():
    try:
        group = grp.getgrnam(GROUP)
    except KeyError:
        run("/usr/bin/systemd-sysusers", "--inline", f"g {GROUP} -")
        group = grp.getgrnam(GROUP)
    require(group.gr_gid != 0 and not group.gr_mem and not any(u.pw_gid == group.gr_gid for u in pwd.getpwall()),
            "the capture group must have no login-account members")
    return group.gr_gid


def read_private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        st = os.fstat(file.fileno())
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size <= 4 * 1024 * 1024,
                "expected a regular private Sunshine state file")
        data = file.read(4 * 1024 * 1024 + 1)
        require(len(data) <= 4 * 1024 * 1024, "Sunshine state exceeds its storage limit")
        return data


def verify_identity(directory, openssl):
    cert = run(openssl, "x509", "-in", str(directory / "sunshine.pem"), "-noout", "-pubkey")
    key = run(openssl, "pkey", "-in", str(directory / "sunshine.key"), "-passin", "pass:", "-pubout")
    require(cert and key == cert, "Sunshine certificate and private key do not match")
    pair = json.loads(read_private(directory / "state.json"))
    require(isinstance(pair, dict) and isinstance(pair.get("root"), dict)
            and uuid.UUID(pair["root"]["uniqueid"]).int != 0, "invalid Sunshine host identity")
    admin = json.loads(read_private(directory / "admin-state.json"))
    require(isinstance(admin, dict) and (not admin or all(isinstance(admin.get(k), str) and admin[k]
            for k in ("username", "salt", "password"))), "invalid Sunshine administration state")


def prepare_identity(gid, openssl):
    identity = STATE / "identity"
    if not identity.exists():
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            stage = Path(tmp) / "identity"
            stage.mkdir()
            if os.path.lexists(INTERIM):
                require(stat.S_ISDIR(INTERIM.lstat().st_mode) and not INTERIM.lstat().st_mode & 0o022,
                        "unexpected interim Sunshine state directory")
                for name in FILES:
                    (stage / name).write_bytes(read_private(INTERIM / name))
            else:
                run(openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650",
                    "-subj", "/CN=Sunshine Gamestream Host", "-keyout", str(stage / FILES[0]),
                    "-out", str(stage / FILES[1]))
                (stage / "state.json").write_text(json.dumps({"root": {"uniqueid": str(uuid.uuid4())}}))
                (stage / "admin-state.json").write_text("{}")
            verify_identity(stage, openssl)
            for name in FILES:
                path = stage / name
                os.chown(path, 0, gid)
                path.chmod(0o660 if name.endswith(".json") else 0o640)
            os.chown(stage, 0, gid)
            stage.chmod(0o750)
            stage.rename(identity)
    info = identity.lstat()
    require(info.st_uid == 0 and info.st_gid == gid and info.st_mode == (stat.S_IFDIR | 0o750),
            "unexpected ownership or permissions on the managed Sunshine identity directory")
    for name in FILES:
        st = (identity / name).lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_gid == gid
                and stat.S_IMODE(st.st_mode) == (0o660 if name.endswith(".json") else 0o640),
                "managed Sunshine identity permissions changed")
    verify_identity(identity, openssl)


def read_acl(tools):
    raw = run(tools["getfacl"], "-cEnp", str(UINPUT))
    return dict(line.rsplit(":", 1) for line in raw.splitlines() if line)


def with_input_grant(before, gid):
    group = f"group:{gid}"
    require(group not in before, "a pre-existing capture-group ACL occupies /dev/uinput")
    mask = before.get("mask:", before["group:"])
    target = {**before, group: "rw-", "mask:": "rw" + mask[2]}
    for entry, bits in before.items():
        if entry.startswith("group:") or (entry.startswith("user:") and entry != "user:"):
            require(all(old != "-" or new == "-" or bit == "-" for old, new, bit in zip(mask, target["mask:"], bits)),
                    "granting input access would broaden another existing device ACL")
    return target


def set_acl(tools, entries):
    run(tools["setfacl"], "--no-mask", "--set-file=-", "--", str(UINPUT),
        input="".join(f"{key}:{bits}\n" for key, bits in entries.items()))


def input_grant(tools, gid, enable):
    record_path = STATE / "input-acl.json"
    record = json.loads(record_path.read_text()) if record_path.exists() else None
    if not enable and not record:
        return
    try:
        st = UINPUT.lstat()
    except FileNotFoundError:
        if not enable:
            record_path.unlink(missing_ok=True)
            return
        raise
    kernel = Path("/sys/class/misc/uinput/dev").read_text().strip()
    require(stat.S_ISCHR(st.st_mode) and st.st_uid == 0 and kernel == f"{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}",
            "normal /dev/uinput does not match its kernel device")
    identity = [Path("/proc/sys/kernel/random/boot_id").read_text().strip(), st.st_dev, st.st_ino]
    before = read_acl(tools)
    if record and record["device"] != identity:
        record_path.unlink()
        record = None
    if enable:
        if not record:
            record = {"device": identity, "before": before, "after": with_input_grant(before, gid)}
            atomic(record_path, json.dumps(record).encode())
        if before == record["after"]:
            return
        require(before == record["before"], "input ACL changed outside the controller")
        set_acl(tools, record["after"])
        require(read_acl(tools) == record["after"], "input grant did not verify")
    elif record:
        if before == record["after"]:
            set_acl(tools, record["before"])
            require(read_acl(tools) == record["before"], "input ACL rollback did not verify")
        elif f"group:{gid}" in before:
            require(before[f"group:{gid}"] == "rw-", "the capture-group ACL was changed externally")
            run(tools["setfacl"], "--no-mask", "-x", f"g:{gid}", "--", str(UINPUT))
        record_path.unlink()
