"""Local firmware state, verified fleet scope and ordinary-account observations."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import tempfile
import time

from .report import DIRECTORY, LIMIT, REPORT, read_state

ACCOUNT = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
IDENTITY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")
PATH = "/usr/sbin:/usr/bin:/sbin:/bin:/nix/var/nix/profiles/default/bin"


def destination(value):
    if isinstance(value, str):
        account, sep, hostname = value.partition("@")
        if (sep and account != "root" and ACCOUNT.fullmatch(account) and 0 < len(hostname) <= 253
                and not re.fullmatch(r"[.0-9]+", hostname)
                and all(LABEL.fullmatch(label) for label in hostname.split("."))):
            return value
    raise ValueError("expected an ordinary Unix account and a Tailscale DNS name")


def verified_scope(raw):
    """The canonical membership adapter supplies fresh verified facts on every call."""
    if not isinstance(raw, dict) or raw.get("verified") is not True:
        return None
    try:
        mode, member, epoch = raw["mode"], raw["member_id"], raw["generation"]
        owner = raw["local_account"]
        if not (IDENTITY.fullmatch(member) and IDENTITY.fullmatch(epoch) and ACCOUNT.fullmatch(owner)
                and owner != "root" and pwd.getpwnam(owner).pw_uid != 0):
            return None
        scope = {"mode": mode, "member_id": member, "generation": epoch, "local_account": owner,
                 "recovery_ready": raw.get("recovery_ready") is True}
        if mode == "standalone":
            return scope
        if mode == "pair":
            peer, coordinator, port = raw["peer_id"], raw["coordinator_id"], raw["port"]
            if (IDENTITY.fullmatch(peer) and peer != member and coordinator in (member, peer)
                    and type(port) is int and port in (0, 1)):
                return scope | {"peer_id": peer, "coordinator_id": coordinator, "port": port,
                                "peer_destination": destination(raw["peer_destination"]),
                                "local_destination": destination(raw["local_destination"])}
    except (KeyError, TypeError, ValueError):
        pass
    return None


def read_topology():
    try:
        from lib.firmware_topology import read_topology as read_membership
    except ModuleNotFoundError:
        return None
    return read_membership()


class Host:
    def __init__(self, topology=read_topology):
        self.topology = topology

    def scope(self):
        try:
            return verified_scope(self.topology())
        except (OSError, ValueError, TypeError, LookupError, ImportError, RuntimeError, subprocess.SubprocessError):
            return None

    def now(self):
        return int(time.time())

    def read(self, path):
        return Path(path).read_text()

    def power_supplies(self):
        return [str(path) for path in Path("/sys/class/power_supply").iterdir()]

    def boot(self):
        return self.read("/proc/sys/kernel/random/boot_id").strip()

    def run(self, *args):
        return subprocess.run(args, capture_output=True, text=True, timeout=45,
                              stdin=subprocess.DEVNULL, env={"PATH": PATH, "LANG": "C"})

    def user_command(self, args, account, timeout, source=None):
        options = {}
        current_uid = os.geteuid()
        user = pwd.getpwnam(account) if account else pwd.getpwuid(current_uid)
        if user.pw_uid == 0:
            raise ValueError("management access requires a verified ordinary local account")
        if current_uid == 0:
            options.update(user=user.pw_uid, group=user.pw_gid,
                           extra_groups=os.getgrouplist(user.pw_name, user.pw_gid))
        elif current_uid != user.pw_uid:
            raise ValueError("management account differs from this session")
        return subprocess.run(args, **options, cwd=user.pw_dir, timeout=timeout, input=source,
                              stdin=subprocess.DEVNULL if source is None else None,
                              capture_output=True, text=True, env={"HOME": user.pw_dir, "USER": user.pw_name,
                                                                  "PATH": PATH, "LANG": "C"})

    def remote(self, peer, account):
        trusted_path = "/opt/sparkwerx-tailscale:" + PATH
        if os.geteuid() == 0:
            # The report authorizes a privileged decision even though the
            # transport itself runs as the ordinary management account.
            binary = shutil.which("tailscale", path=trusted_path)
        else:
            try:
                from lib.tailscale_cli import tailscale_cli
            except ModuleNotFoundError:
                binary = shutil.which("tailscale", path=trusted_path)
            else:
                binary = tailscale_cli(system_path=PATH)
        if not binary:
            raise ValueError("the managed Tailscale CLI is unavailable")
        source = Path(__file__).with_name("report.py").read_text()
        query = self.user_command([binary, "ssh", destination(peer), "/usr/bin/python3 -I -B -"],
                                  account, 25, source=source)
        if query.returncode or len(query.stdout) > LIMIT:
            raise ValueError("peer firmware report unavailable through the authorized management account")
        report = json.loads(query.stdout)
        if not isinstance(report, dict) or report.get("schema") != 1:
            raise ValueError("peer reports an unknown firmware state")
        return report

    def qualify(self, scope):
        try:
            from .package_paths import QUALIFIER
        except ImportError:
            QUALIFIER = str(Path(__file__).resolve().parents[1] / "sparkwerx")
        if scope["mode"] == "pair":
            args = [QUALIFIER, "qualify", "--port", str(scope["port"]),
                    scope["local_destination"], scope["peer_destination"]]
        else:
            # Reuse the operator's numerical CUDA worker and its result contract
            # on this node before an owner has configured any remote login.
            operator_root = str(Path(QUALIFIER).resolve().parent)
            program = ("import sys\nsys.path.insert(0, sys.argv[1])\n"
                       "from lib.qualify_rank import run\nfrom lib.qualify import result_fields\n"
                       "result_fields({'result': run({'rank': 0, 'paths': None})}, 0, None)")
            args = ["/usr/bin/python3", "-I", "-c", program, operator_root]
        result = self.user_command(args, scope["local_account"], 300)
        return result.returncode == 0

    def idle(self, automatic):
        # A window documents the intended drain. These checks catch work that
        # is still running when the grant reaches the target machine.
        result = self.run("/usr/bin/nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader,nounits")
        if result.returncode or result.stdout.strip():
            return False
        if automatic:
            sessions = self.run("/usr/bin/loginctl", "list-sessions", "--no-legend", "--no-pager")
            if sessions.returncode:
                return False
            for row in sessions.stdout.splitlines():
                fields = row.split()
                if not fields or not re.fullmatch(r"[a-zA-Z0-9_-]+", fields[0]):
                    return False
                result = self.run("/usr/bin/loginctl", "show-session", fields[0], "-p", "Class", "-p", "IdleHint")
                values = dict(s.split("=", 1) for s in result.stdout.splitlines() if "=" in s)
                if result.returncode or not values.get("Class") or (values["Class"].startswith("user")
                                                                    and values.get("IdleHint") != "yes"):
                    return False
        return True

    def load(self):
        return read_state()

    @contextmanager
    def lock(self):
        if os.geteuid() != 0:
            raise ValueError("this operation requires local administrator authorization")
        DIRECTORY.mkdir(mode=0o755, exist_ok=True)
        self.load()
        fd = os.open(DIRECTORY / "update.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o022:
                raise ValueError("unsafe firmware update lock")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError("a local firmware operation is in progress") from error
            yield
        finally:
            os.close(fd)

    def save(self, state):
        with tempfile.NamedTemporaryFile(dir=DIRECTORY, delete=False) as stream:
            tmp = Path(stream.name)
            try:
                stream.write((json.dumps(state, sort_keys=True) + "\n").encode())
                stream.flush()
                os.fchmod(stream.fileno(), 0o644)
                os.fsync(stream.fileno())
                os.replace(tmp, DIRECTORY / REPORT)
            finally:
                tmp.unlink(missing_ok=True)
        fd = os.open(DIRECTORY, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
