"""Filesystem, vendor-command and recovery primitives shared by KMS operations."""

import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import kms_grub as grub

GRUB = "boot/grub/grub.cfg"
ENV = "boot/grub/grubenv"
CUSTOM = "boot/grub/custom.cfg"
EFI = "boot/efi/EFI/ubuntu/grub.cfg"
VENDOR = "etc/modprobe.d/zz-nvidia-drm-override.conf"
BOOT_ID = "proc/sys/kernel/random/boot_id"
MODESET = "sys/module/nvidia_drm/parameters/modeset"
STATE = "var/lib/sparkwerx-desktop-kms"
STREAM_UNITS = (
    "sparkwerx-moonlight-trial.service",
    "sparkwerx-moonlight-session.service",
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def efi_route(boot_info, partition, stub, root_uuid):
    current = re.search(r"^BootCurrent: ([0-9A-Fa-f]{4})$", boot_info, re.M)
    grub.require(current is not None, "firmware does not expose BootCurrent")
    entry = re.search(r"^Boot" + current[1] + r"\*?\s+(.+)$", boot_info, re.M | re.I)
    grub.require(entry is not None, "firmware boot entry is unavailable")
    hd = re.search(r"HD\(\d+,GPT,([0-9a-f-]{36}),[^)]+\)", entry[1], re.I)
    grub.require(
        hd and hd[1].lower() == partition.lower(),
        "current EFI partition differs from ESP",
    )
    grub.require(
        re.search(r"/File\(\\EFI\\ubuntu\\(?:shim|grub)aa64\.efi\)", entry[1], re.I),
        "firmware entry does not use the Ubuntu ARM64 EFI loader",
    )
    lines = [
        line.strip()
        for line in stub.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    grub.require(
        re.fullmatch(r"[0-9a-fA-F-]{36}", root_uuid)
        and len(lines) == 3
        and re.fullmatch(
            r"search\.fs_uuid\s+"
            + re.escape(root_uuid)
            + r"\s+root(?:\s+[A-Za-z0-9_,]+)*",
            lines[0],
        )
        and lines[1]
        in ("set prefix=($root)'/boot/grub'", "set prefix=($root)/boot/grub")
        and lines[2] == "configfile $prefix/grub.cfg",
        "Ubuntu EFI forwarder does not select this GRUB configuration",
    )


def parse_environment(text):
    values = {}
    for line in text.splitlines():
        name, delimiter, value = line.partition("=")
        grub.require(
            delimiter
            and re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", name)
            and name not in values,
            "unexpected GRUB environment format",
        )
        values[name] = value
    return values


def no_transition(values):
    grub.require(
        not any(
            values.get(key) for key in ("next_entry", "prev_entry", "prev_saved_entry")
        )
        and all(
            values.get(key) in (None, "", "0") for key in ("initrdfail", "recordfail")
        ),
        "GRUB has a pending selection or recorded boot failure",
    )


class Host:
    def __init__(self, root=Path("/"), owner=0):
        # Test injection only. The entry point accepts no path or command override.
        self.root = root
        self.owner = owner

    def path(self, name):
        return self.root / str(name).lstrip("/")

    def exists(self, name):
        return os.path.lexists(self.path(name))

    def folder(self, name, private=False):
        info = self.path(name).lstat()
        grub.require(
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == self.owner
            and not info.st_mode & 0o022,
            "boot or recovery directory has unexpected ownership or type",
        )
        if private:
            grub.require(
                stat.S_IMODE(info.st_mode) == 0o700,
                "KMS recovery state must be private",
            )

    @contextmanager
    def open_file(self, name, flags=os.O_RDONLY):
        fd = os.open(self.path(name), flags | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            grub.require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == self.owner
                and not info.st_mode & 0o022,
                "boot input or recovery file has unexpected ownership or type",
            )
            yield fd, info
        finally:
            os.close(fd)

    def read(self, name):
        with self.open_file(name) as (fd, _):
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read(grub.MAX_BOOT_TEXT + 1)
        grub.require(
            len(data) <= grub.MAX_BOOT_TEXT, "boot file exceeds inspection limit"
        )
        return data

    def digest_file(self, name):
        with self.open_file(name) as (fd, info):
            digest = hashlib.sha256()
            with os.fdopen(fd, "rb", closefd=False) as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        return [digest.hexdigest(), stat.S_IMODE(info.st_mode)]

    def mode(self, name):
        with self.open_file(name) as (_, info):
            return stat.S_IMODE(info.st_mode)

    def sync_folder(self, folder):
        self.folder(folder)
        fd = os.open(self.path(folder), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def publish(self, name, data, *, mode=0o600, before=None):
        destination = self.path(name)
        folder = Path(name).parent
        self.folder(folder)
        fd, temp = tempfile.mkstemp(prefix=".sparkwerx-kms-", dir=destination.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fchmod(stream.fileno(), mode)
                os.fsync(stream.fileno())
            if before is None:
                os.link(temp, destination, follow_symlinks=False)
            else:
                grub.require(
                    self.read(name) == before,
                    "boot or recovery file changed concurrently",
                )
                os.replace(temp, destination)
            self.sync_folder(folder)
        finally:
            if os.path.lexists(temp):
                os.unlink(temp)

    def remove(self, name, data):
        grub.require(
            self.exists(name) and self.read(name) == data, "owned boot file changed"
        )
        self.path(name).unlink()
        self.sync_folder(Path(name).parent)

    def run(self, args, **kwargs):
        return grub.command(args, **kwargs)

    def environment(self):
        self.read(ENV)
        return parse_environment(
            self.run(["/usr/bin/grub-editenv", str(self.path(ENV)), "list"])
        )

    def edit_environment(self, action, name, value=None):
        argument = name if value is None else f"{name}={value}"
        self.run(["/usr/bin/grub-editenv", str(self.path(ENV)), action, argument])
        with self.open_file(ENV) as (fd, _):
            os.fsync(fd)

    def syntax(self, data):
        self.run(["/usr/bin/grub-script-check"], data=data)

    def mount_route(self):
        self.folder("boot/efi/EFI/ubuntu")
        efi_route(
            self.run(["/usr/bin/efibootmgr", "-v"]),
            self.run(
                [
                    "/usr/bin/findmnt",
                    "--noheadings",
                    "--output",
                    "PARTUUID",
                    "--mountpoint",
                    "/boot/efi",
                ]
            ).strip(),
            self.read(EFI).decode(),
            self.run(
                ["/usr/sbin/grub-probe", "--target=fs_uuid", str(self.path(GRUB))]
            ).strip(),
        )
        target = str(self.path(ENV))
        grub.require(
            self.run(["/usr/sbin/grub-probe", "--target=fs", target]).strip() == "ext2"
            and not self.run(
                ["/usr/sbin/grub-probe", "--target=abstraction", target]
            ).strip(),
            "GRUB environment requires a local ext-family filesystem without abstraction",
        )

    def loaded(self):
        try:
            value = self.path(MODESET).read_text().strip()
        except OSError:
            return None
        return value if value in ("Y", "N") else None

    def boot_id(self):
        value = self.path(BOOT_ID).read_text().strip()
        grub.require(
            re.fullmatch(r"[0-9a-f-]{36}", value), "running boot identity unavailable"
        )
        return value

    def boot_argument(self, argument):
        return self.path("proc/cmdline").read_text().split().count(argument) == 1

    def prepare_host(self):
        self.mount_route()
        grub.require(
            self.read(VENDOR).strip() == b"options nvidia-drm modeset=0",
            "NVIDIA factory KMS-off override differs from the supported layout",
        )
        grub.require(
            self.loaded() is not None, "loaded NVIDIA DRM modeset state is unavailable"
        )
        gpu = self.run(
            ["/usr/bin/nvidia-smi", "--query-gpu=name", "--format=csv,noheader"]
        )
        grub.require(
            "NVIDIA GB10" in gpu.splitlines(), "NVIDIA GB10 query did not succeed"
        )
        self.require_headless()

    def require_unit_idle(self, *units):
        for unit in units:
            value = self.run(
                [
                    "/usr/bin/systemctl",
                    "show",
                    "--property=ActiveState",
                    "--value",
                    unit,
                ]
            ).strip()
            grub.require(value == "inactive", f"{unit} must be inactive")

    def require_headless(self):
        self.require_unit_idle("display-manager.service", "gdm.service", *STREAM_UNITS)

    def generate(self):
        return self.run(
            ["/usr/sbin/grub-mkconfig"],
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C", "LC_ALL": "C"},
            timeout=180,
        ).encode()

    def fingerprint(self):
        inputs = {
            "etc/default/grub",
            VENDOR,
            EFI,
            "usr/sbin/grub-mkconfig",
            "usr/share/grub/grub-mkconfig_lib",
        }
        for name in ("etc/default/grub.d", "etc/grub.d"):
            self.folder(name)
            inputs.update(
                str(path.relative_to(self.root))
                for path in self.path(name).iterdir()
                if path.name != "README"
            )
        self.folder("boot")
        for pattern in ("vmlinuz-*", "initrd.img-*"):
            inputs.update(
                str(path.relative_to(self.root))
                for path in self.path("boot").glob(pattern)
            )
        inputs -= {grub.DEFAULTS.lstrip("/"), grub.HOOK.lstrip("/")}
        return {name: self.digest_file(name) for name in sorted(inputs)}

    def create_transaction(self, lane, files, fields):
        if not self.exists(STATE):
            self.folder("var/lib")
            self.path(STATE).mkdir(mode=0o700)
            self.sync_folder("var/lib")
        self.folder(STATE, private=True)
        path = Path(tempfile.mkdtemp(prefix=f"{lane}-", dir=self.path(STATE)))
        for name, contents in files.items():
            self.publish(path.relative_to(self.root) / name, contents)
        self.sync_folder(STATE)
        data = dict(
            fields,
            schema=1,
            transaction=path.name,
            hashes={name: sha(contents) for name, contents in files.items()},
        )
        self.save(lane, data)
        return data

    def save(self, lane, data):
        name = f"{STATE}/{lane}.json"
        self.publish(
            name,
            (json.dumps(data, sort_keys=True) + "\n").encode(),
            before=self.read(name) if self.exists(name) else None,
        )

    def load(self, lane, phases, required_files, optional_files=()):
        name = f"{STATE}/{lane}.json"
        if not self.exists(STATE):
            return None
        self.folder(STATE, private=True)
        if not self.exists(name):
            return None
        data = json.loads(self.read(name))
        grub.require(
            data.get("schema") == 1
            and data.get("phase") in phases
            and re.fullmatch(lane + r"-[a-z0-9_]+", data.get("transaction", "")),
            "unrecognized KMS recovery journal",
        )
        expected = set(required_files)
        grub.require(
            expected <= data["hashes"].keys() <= expected.union(optional_files),
            "unexpected KMS recovery files",
        )
        self.folder(f"{STATE}/{data['transaction']}", private=True)
        for item, expected_hash in data["hashes"].items():
            grub.require(
                sha(self.snapshot(data, item)) == expected_hash, "KMS snapshot changed"
            )
        return data

    def snapshot(self, data, item):
        return self.read(f"{STATE}/{data['transaction']}/{item}")

    def save_snapshot(self, data, item, contents):
        self.publish(f"{STATE}/{data['transaction']}/{item}", contents)
        data["hashes"][item] = sha(contents)


@contextmanager
def system_locks(host, mutating):
    host.folder("boot/grub")
    grub_lock = os.open(
        host.path("boot/grub"), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    )
    with ExitStack() as stack:
        stack.callback(os.close, grub_lock)
        mode = fcntl.LOCK_EX if mutating else fcntl.LOCK_SH
        fcntl.flock(grub_lock, mode | fcntl.LOCK_NB)
        if mutating:
            for name in ("var/lib/dpkg/lock-frontend", "var/lib/dpkg/lock"):
                fd, _ = stack.enter_context(host.open_file(name, os.O_RDWR))
                fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
