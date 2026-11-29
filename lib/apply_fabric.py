"""Remote endpoint operations for a single direct fabric pair.

The controller sends this module and the same inventory/planning code it used
for preview over Tailscale SSH. Only the journal and a dedicated Netplan
overlay are managed files. Each journal update precedes its network operation.
"""

import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

from lib import inspect_spark
from lib.fabric_plan import check_host_conflicts
from lib.fabric_ports import selected_paths


STATE = Path("/var/lib/sparkwerx/fabric")
NETPLAN = Path("/etc/netplan")


class TransactionError(ValueError):
    """An operator-safe diagnostic. Never include command output or file data."""


def require(condition, message):
    if not condition:
        raise TransactionError(message)


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path, data, exclusive=False):
    fd, temporary = tempfile.mkstemp(prefix=".sparkwerx-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive:
            os.link(temporary, path)
        else:
            os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


def command(args):
    try:
        return subprocess.run(args, capture_output=True, check=True, timeout=10).stdout
    except (subprocess.SubprocessError, OSError):
        raise TransactionError(f"{args[0]} failed for the selected fabric endpoint") from None


def overlay(host, transaction_id):
    ethernets = {row["name"]: {"addresses": [row["desired_ipv4"]]} for row in host["interfaces"]
                 if row["persistent_ipv4"] != [row["desired_ipv4"]]}
    if ethernets:
        # JSON is valid YAML. No interface or address is interpolated into YAML syntax.
        return (f"# SparkWerx fabric transaction {transaction_id}\n" +
                json.dumps({"network": {"version": 2, "ethernets": ethernets}}, indent=2) + "\n").encode()
    return None


def safe_directory(path, private=False):
    metadata = path.lstat()
    require(stat.S_ISDIR(metadata.st_mode) and metadata.st_uid == os.geteuid()
            and not metadata.st_mode & (0o077 if private else 0o022),
            "fabric file directory has unsafe ownership or permissions")


def file_digest(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        require(stat.S_ISREG(metadata.st_mode) and metadata.st_size <= 16384,
                "the dedicated Netplan path is occupied by an unexpected file")
        return hashlib.sha256(stream.read()).hexdigest()


def pending_record(spec, phase):
    return {"spec": spec, "phase": phase, "file_intent": False, "live_intent": [], "live_added": []}


def verify_direct(spec, digest):
    host = spec["hosts"][digest]
    other = next(plan for identity, plan in spec["hosts"].items() if identity != digest)
    checks = []
    for row in host["interfaces"]:
        addr = ipaddress.IPv4Interface(row["desired_ipv4"])
        peer = next(ipaddress.IPv4Interface(path["desired_ipv4"]).ip for path in other["interfaces"]
                    if ipaddress.IPv4Interface(path["desired_ipv4"]).network == addr.network)
        route = json.loads(command(["ip", "-j", "-4", "route", "get", str(peer), "from", str(addr.ip)]))
        require(len(route) == 1 and route[0].get("dev") == row["name"] and not route[0].get("gateway"),
                "peer traffic does not take the selected direct interface")
        command(["ping", "-4", "-n", "-I", row["name"], "-c", "2", "-W", "2", str(peer)])
        checks.append({"name": row["name"], "pci_bdf": row["pci_bdf"], "direct_route": True, "ping": True})
    return checks


class Endpoint:
    def __init__(self, port, identity):
        self.port = port
        self.identity = identity
        self.path = STATE / f"port-{port}.json"
        self.config = NETPLAN / f"99-sparkwerx-port-{port}.yaml"
        self.record = None
        if os.path.lexists(self.path):
            metadata = self.path.lstat()
            require(stat.S_ISREG(metadata.st_mode) and metadata.st_uid == os.geteuid()
                    and not metadata.st_mode & 0o077 and metadata.st_size <= 65536,
                    "fabric journal has unsafe ownership, permissions or format")
            self.record = json.loads(self.path.read_bytes())

    def save(self):
        atomic_write(self.path, json.dumps(self.record, sort_keys=True).encode())

    @property
    def host(self):
        return self.record["spec"]["hosts"][self.identity]

    def expected_file(self):
        content = overlay(self.host, self.record["spec"]["id"])
        if content is None:
            return None
        safe_directory(self.config.parent)
        if not self.record["file_intent"]:
            require(not os.path.lexists(self.config), "the dedicated Netplan path is already occupied")
            return None
        actual = file_digest(self.config)
        if actual is not None:
            require(actual == hashlib.sha256(content).hexdigest(),
                    "the dedicated Netplan overlay was already present or changed outside this transaction")
        return actual

    def inspect(self, reverting=False, complete=False):
        facts = inspect_spark.collect_fabric(self.port)
        rows = selected_paths(facts["interfaces"], self.port)
        require(len(rows) == 2, "the selected PCI paths changed or cannot be identified")
        for row, plan in zip(rows, self.host["interfaces"]):
            require(all(row.get(key) == plan[key] for key in ("name", "pci_bdf", "roce")),
                    "the selected Ethernet, PCI or RoCE identity changed")
        config = facts["fabric_config"]
        if not reverting:
            require(all(row.get("carrier") is True and type(row.get("speed_mbps")) is int
                        and row["speed_mbps"] > 0 for row in rows)
                    and all(row.get("carrier") is False for row in facts["interfaces"]
                            if row.get("qsfp_port") != self.port), "the observed cable topology changed")
            require(facts["ordinary_ipv4_default"] is True, "ordinary management routing is unavailable")
            require(config.get("reason") is None, "effective fabric configuration cannot be verified")
            try:
                check_host_conflicts(self.host, config)
            except ValueError:
                raise TransactionError("address or routing conflict in the current inventory") from None
        installed = self.expected_file() is not None
        states = {}
        for row, plan in zip(rows, self.host["interfaces"]):
            name, desired = plan["name"], [plan["desired_ipv4"]]
            current = config["networks"].get(name)
            allowed_live = [plan["ipv4"]]
            if name in self.record["live_intent"]:
                allowed_live.append(desired)
            require(current in allowed_live, "selected live IPv4 settings changed outside the transaction")
            if not reverting:
                persisted = config["persistent"][name]
                expected = desired if installed else plan["persistent_ipv4"]
                require(persisted["ipv4"] == expected and persisted["mtu"] == plan["persistent_mtu"]
                        and row["mtu"] == plan["mtu"], "selected persistent settings or MTU changed")
                if complete:
                    require(current == desired and persisted["ipv4"] == desired,
                            "the effective live and persistent addresses do not match the plan")
            states[name] = current
        return states

    def prepare(self, spec, expected):
        if self.record and self.record["spec"] == spec:
            require(self.record["phase"] not in ("rolling-back", "rolled-back"),
                    "rollback started for this transaction")
            self.inspect()
            return
        previous = self.record and self.record["spec"]["id"]
        require(previous == expected and (not self.record or self.record["phase"] == "rolled-back"),
                "another fabric transaction owns this port")
        self.record = pending_record(spec, "prepared")
        self.inspect()
        self.save()

    def apply(self):
        require(self.record["phase"] not in ("rolling-back", "rolled-back"),
                "rollback started for this transaction")
        current = self.inspect()
        content = overlay(self.host, self.record["spec"]["id"])
        if content and self.expected_file() is None:
            self.record["file_intent"] = True
            # A reboot or renderer activation may apply our overlay before we
            # get to ip address add. Journal those live effects before publishing it.
            for row in self.host["interfaces"]:
                if (not row["persistent_ipv4"] and not row["ipv4"]
                        and row["name"] not in self.record["live_intent"]):
                    self.record["live_intent"].append(row["name"])
            self.save()
            atomic_write(self.config, content, exclusive=True)
            current = self.inspect()
        for row in self.host["interfaces"]:
            name, address = row["name"], row["desired_ipv4"]
            if current[name] != [address]:
                confirmed = self.record.setdefault("live_added", [])
                if name in confirmed or name not in self.record["live_intent"]:
                    if name in confirmed:
                        confirmed.remove(name)
                    if name not in self.record["live_intent"]:
                        self.record["live_intent"].append(name)
                    self.save()
                command(["ip", "-4", "address", "add", address, "dev", name])
                confirmed.append(name)
                self.save()
        self.inspect(complete=True)
        if self.record["phase"] == "prepared":
            self.record["phase"] = "applied"
            self.save()

    def rollback(self):
        if self.record["phase"] == "rolled-back":
            return
        current = self.inspect(reverting=True)
        self.record["phase"] = "rolling-back"
        self.save()
        if self.record["file_intent"] and self.expected_file() is not None:
            self.config.unlink()
            sync_directory(self.config.parent)
        ambiguous = []
        for row in self.host["interfaces"]:
            name, address = row["name"], row["desired_ipv4"]
            if name in self.record["live_intent"] and current[name] == [address]:
                if name in self.record.get("live_added", []):
                    command(["ip", "-4", "address", "del", address, "dev", name])
                else:
                    ambiguous.append(name)
        require(not ambiguous, "interrupted add has no success receipt; reconcile the preserved live IPv4 "
                               "on " + ", ".join(ambiguous) + " and retry rollback")
        restored = self.inspect(reverting=True)
        require(all(restored[row["name"]] == row["ipv4"] for row in self.host["interfaces"]),
                "live address restoration could not be verified")
        self.record["phase"] = "rolled-back"
        self.save()

    def dispatch(self, req):
        action = req["action"]
        if action == "status":
            return {"gpu_digest": self.identity, "record": self.record}
        spec = req["spec"]
        require(self.identity in spec["hosts"] and spec["port"] == self.port,
                "current GPU identity or port differs from the transaction")
        if action == "verify-existing":
            require(not self.record or self.record["phase"] == "rolled-back",
                    "another fabric transaction owns this port")
            self.record = pending_record(spec, "verified-existing")
            self.inspect(complete=True)
            return {"phase": "verified-existing", "checks": verify_direct(spec, self.identity)}
        elif action == "prepare":
            self.prepare(spec, req["expected"])
        elif action == "rollback" and (self.record is None or
                                       (self.record["phase"] == "rolled-back" and
                                        self.record["spec"]["id"] == req["expected"])):
            # Another endpoint may have recorded prepare just before the controller stopped.
            self.record = pending_record(spec, "rolled-back")
            self.inspect(reverting=True)
            self.save()
        else:
            require(self.record and self.record["spec"] == spec, "the remote transaction changed")
            if action == "apply":
                self.apply()
            elif action == "rollback":
                self.rollback()
            elif action in ("verify", "commit"):
                require(self.record["phase"] in ("applied", "committed"), "the endpoint is not applied")
                self.inspect(complete=True)
                if action == "verify":
                    return {"phase": self.record["phase"], "checks": verify_direct(spec, self.identity)}
                elif self.record["phase"] != "committed":
                    self.record["phase"] = "committed"
                    self.save()
            else:
                raise TransactionError("unknown endpoint operation")
        return {"phase": self.record["phase"]}


def handle(req):
    port = req["port"]
    require(type(port) is int and port in (0, 1), "invalid fabric port")
    _, digest = inspect_spark.gpu_identity()
    require(digest, "stable GPU identity unavailable")
    readonly = req["action"] in ("status", "verify-existing")
    # /var/lib exists before SparkWerx is installed. Lock its directory inode
    # so read-only callers and first-time writers can synchronize without ever
    # creating a lock file, journal or state directory during adoption.
    fd = os.open(STATE.parent.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        lock = fcntl.LOCK_SH if readonly else fcntl.LOCK_EX
        try:
            fcntl.flock(fd, lock | fcntl.LOCK_NB)
        except BlockingIOError:
            raise TransactionError("another operation is active on this host") from None
        for directory in (STATE.parent, STATE):
            if not os.path.lexists(directory):
                if readonly:
                    break
                directory.mkdir(mode=0o700, exist_ok=True)
                sync_directory(directory.parent)
            safe_directory(directory, private=(directory == STATE))
        return Endpoint(port, digest).dispatch(req)
    finally:
        os.close(fd)


def respond(req):
    try:
        result = {"ok": handle(req)}
    except TransactionError as error:
        result = {"error": str(error)}
    except (OSError, KeyError, ValueError, TypeError, StopIteration):
        result = {"error": "could not verify the endpoint inventory, journal or dedicated file"}
    print(json.dumps(result))
