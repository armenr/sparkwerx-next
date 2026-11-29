"""Transaction ownership/recovery checks and an optional two-Linux-endpoint rehearsal."""

from contextlib import ExitStack
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lib import apply_fabric as worker
from lib import fabric_transaction as controller

PEERS = ["root@first.test.invalid", "root@second.test.invalid"]


def fixture_host(index):
    return {
        "gpu_digest": ("a" if index == 0 else "b") * 64,
        "interfaces": [
            {"name": f"fab{i}", "pci_bdf": f"{domain}:01:00.0", "roce": f"roce{i}",
             "desired_ipv4": f"192.0.{2 + i}.{11 + index}/24", "mtu": 1500,
             "persistent_mtu": None, "ipv4": [], "persistent_ipv4": []}
            for i, domain in enumerate(("0000", "0002"))
        ],
    }


class Host:
    def __init__(self, root, index):
        self.state = root / "state"
        self.netplan = root / "netplan"
        self.netplan.mkdir(parents=True)
        self.plan = fixture_host(index)
        self.live = {"fab0": [], "fab1": []}
        self.drift = {}
        self.commands = []

    @property
    def config(self):
        return self.netplan / "99-sparkwerx-port-0.yaml"

    def observe(self, _port):
        ethernets = {}
        if self.config.exists() and self.config.read_text().startswith("# SparkWerx"):
            ethernets = json.loads(self.config.read_text().split("\n", 1)[1])["network"]["ethernets"]
        persisted = {row["name"]: {"ipv4": ethernets.get(row["name"], {}).get("addresses", row["persistent_ipv4"]),
                                  "mtu": row["persistent_mtu"]} for row in self.plan["interfaces"]}
        rows = [dict(row, qsfp_port=0, carrier=True, speed_mbps=100000, ipv4=self.live[row["name"]], **self.drift)
                for row in self.plan["interfaces"]]
        return {"interfaces": rows, "ordinary_ipv4_default": True,
                "fabric_config": {"reason": None, "routes": [{"dev": "mgmt", "dst": "default"}],
                                  "networks": self.live, "persistent": persisted}}

    def command(self, args):
        self.commands.append(args)
        if args[:3] == ["ip", "-4", "address"]:
            action, address, _, name = args[3:]
            if action == "add":
                self.live[name].append(address)
            else:
                self.live[name].remove(address)
        elif args[:5] == ["ip", "-j", "-4", "route", "get"]:
            name = next(row["name"] for row in self.plan["interfaces"] if row["desired_ipv4"].split("/")[0] == args[-1])
            return json.dumps([{"dev": name}]).encode()
        else:
            assert args[0] == "ping"
        return b""

    def send(self, request):
        with (patch.object(worker, "STATE", self.state), patch.object(worker, "NETPLAN", self.netplan),
              patch.object(worker.inspect_spark, "gpu_identity", return_value=("GPU", self.plan["gpu_digest"])),
              patch.object(worker.inspect_spark, "collect_fabric", self.observe),
              patch.object(worker, "command", self.command)):
            try:
                return worker.handle(request)
            except worker.TransactionError as error:
                raise controller.OperationError(str(error)) from None


class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.hosts = {peer: Host(Path(self.temp.name) / str(i), i) for i, peer in enumerate(PEERS)}
        self.plans = {peer: deepcopy(host.plan) for peer, host in self.hosts.items()}

    def run_pair(self, action, interrupt=None, reverse=False):
        def send(peer, req):
            result = self.hosts[peer].send(req)
            if (peer, req["action"]) == interrupt:
                raise controller.OperationError("lost acknowledgment")
            return result
        with patch("sys.stdout", new_callable=io.StringIO):
            controller.coordinate(PEERS[::-1] if reverse else PEERS, self.plans, action, 0, send)

    def test_interruption_resume_rollback_and_reuse(self):
        a, b = self.hosts.values()
        # Existing manual state for one path has no transaction ownership.
        for key in ("ipv4", "persistent_ipv4"):
            a.plan["interfaces"][0][key] = [a.plan["interfaces"][0]["desired_ipv4"]]
        a.live["fab0"] = a.plan["interfaces"][0]["ipv4"][:]
        self.plans[PEERS[0]] = deepcopy(a.plan)
        with self.assertRaisesRegex(controller.OperationError, "acknowledgment"):
            self.run_pair("apply", (PEERS[0], "apply"))
        self.assertTrue(a.config.exists())
        self.assertFalse(b.config.exists())
        self.run_pair("resume", reverse=True)
        self.assertEqual(sum(c[0] == "ping" for c in (a.commands + b.commands)), 4)
        self.run_pair("rollback", reverse=True)
        self.run_pair("rollback")
        self.assertFalse(a.config.exists() or b.config.exists())
        self.assertEqual(a.live, {"fab0": ["192.0.2.11/24"], "fab1": []})
        self.assertEqual(b.live, {"fab0": [], "fab1": []})
        self.run_pair("apply")

    def test_active_renderer_after_overlay_write_and_before_ip_add(self):
        a, _ = self.hosts.values()
        write = worker.atomic_write
        def activate(path, data, exclusive=False):
            write(path, data, exclusive)
            if exclusive and path == a.config:
                for row in a.plan["interfaces"]:
                    a.live[row["name"]] = [row["desired_ipv4"]]
                raise controller.OperationError("interrupted after publishing overlay")
        with patch.object(worker, "atomic_write", activate), self.assertRaises(controller.OperationError):
            self.run_pair("apply")
        self.run_pair("resume")
        with self.assertRaisesRegex(controller.OperationError, "no success receipt"):
            self.run_pair("rollback")
        self.assertFalse(a.config.exists())
        self.assertTrue(all(a.live.values()))
        # Once ownership has been reconciled, rollback can verify the original state.
        a.live = {"fab0": [], "fab1": []}
        self.run_pair("rollback")

    def test_adoption_verifies_both_directions_without_creating_files(self):
        for peer, host in self.hosts.items():
            for row in host.plan["interfaces"]:
                row["persistent_ipv4"] = row["ipv4"] = [row["desired_ipv4"]]
                host.live[row["name"]] = row["ipv4"][:]
            self.plans[peer] = deepcopy(host.plan)
        root = Path(self.temp.name)
        original = sorted(root.rglob("*"))
        self.run_pair("apply")
        self.assertEqual(sorted(root.rglob("*")), original)
        for host in self.hosts.values():
            self.assertEqual(sum(command[0] == "ping" for command in host.commands), 2)
            self.assertFalse(host.state.exists())

    def test_concurrent_external_add_is_preserved_on_rollback(self):
        a, _ = self.hosts.values()
        def lose_race(args):
            command, family, address_cmd, verb, address, dev, name = args
            self.assertEqual((command, family, address_cmd, verb, dev), ("ip", "-4", "address", "add", "dev"))
            a.live[name] = [address]
            raise worker.TransactionError("address already exists")
        with patch.object(a, "command", lose_race), self.assertRaisesRegex(controller.OperationError, "already exists"):
            self.run_pair("apply")
        with self.assertRaisesRegex(controller.OperationError, "no success receipt"):
            self.run_pair("rollback")
        self.assertEqual(a.live["fab0"], ["192.0.2.11/24"])
        self.assertFalse(a.config.exists())

    def test_unsafe_state_directory_is_refused_before_journal_write(self):
        a, _ = self.hosts.values()
        unrelated = Path(self.temp.name) / "unrelated"
        unrelated.mkdir()
        a.state.symlink_to(unrelated, target_is_directory=True)
        with self.assertRaisesRegex(controller.OperationError, "unsafe ownership or permissions"):
            self.run_pair("apply")
        self.assertEqual(list(unrelated.iterdir()), [])

    def test_interrupted_prepare_can_resume_or_rollback(self):
        for step in ("resume", "rollback"):
            with self.subTest(step=step):
                with self.assertRaises(controller.OperationError):
                    self.run_pair("apply", (PEERS[0], "prepare"))
                self.run_pair(step)
                if step == "resume":
                    self.run_pair("rollback")

    def test_unowned_and_changed_overlays_are_preserved(self):
        a, _ = self.hosts.values()
        a.config.write_text("externally managed data")
        with self.assertRaisesRegex(controller.OperationError, "occupied"):
            self.run_pair("apply")
        self.assertEqual(a.config.read_text(), "externally managed data")
        a.config.unlink()
        self.run_pair("apply")
        a.config.write_text("edited externally")
        with self.assertRaisesRegex(controller.OperationError, "changed"):
            self.run_pair("rollback")
        self.assertEqual(a.config.read_text(), "edited externally")

    def test_conflicting_route_or_changed_hardware_blocks_apply(self):
        a, b = self.hosts.values()
        with self.assertRaises(controller.OperationError):
            self.run_pair("apply", (PEERS[1], "prepare"))
        b.live["ordinary"] = ["192.0.2.30/24"]
        with self.assertRaisesRegex(controller.OperationError, "routing conflict"):
            self.run_pair("resume", reverse=True)
        self.assertFalse(a.config.exists() or b.config.exists())
        del b.live["ordinary"]
        b.plan["interfaces"][0]["roce"] = "replacement"
        with self.assertRaisesRegex(controller.OperationError, "identity changed"):
            self.run_pair("resume", reverse=True)
        self.assertFalse(a.config.exists() or b.config.exists())

    def test_reversed_operators_reserve_the_same_host_first(self):
        first = self.hosts[PEERS[0]]
        with self.assertRaises(controller.OperationError):
            self.run_pair("apply", (PEERS[0], "prepare"), reverse=True)
        self.assertTrue((first.state / "port-0.json").exists())
        self.assertFalse(self.hosts[PEERS[1]].state.exists())

    def test_rollback_partial_reservation_with_busy_other_node(self):
        a, b = self.hosts.values()
        with self.assertRaises(controller.OperationError):
            self.run_pair("apply", (PEERS[0], "prepare"))
        foreign = deepcopy(a.send({"action": "status", "port": 0})["record"]["spec"])
        foreign["id"] = uuid.uuid4().hex
        foreign["hosts"]["c" * 64] = foreign["hosts"].pop(a.plan["gpu_digest"])
        b.send({"action": "prepare", "port": 0, "spec": foreign, "expected": None})
        self.run_pair("rollback")
        self.assertEqual(a.send({"action": "status", "port": 0})["record"]["phase"], "rolled-back")
        self.assertEqual(b.send({"action": "status", "port": 0})["record"]["phase"], "prepared")

    def test_recovery_requires_same_pair(self):
        self.run_pair("apply")
        b = self.hosts[PEERS[1]]
        b.plan["gpu_digest"] = "c" * 64
        with self.assertRaisesRegex(controller.OperationError, "pair or socket"):
            self.run_pair("rollback")
        self.assertTrue(b.config.exists())

    def test_controller_delivers_isolated_program_without_password_in_source(self):
        with patch("lib.fabric_transaction.run_root") as send:
            send.return_value = subprocess.CompletedProcess([], 0, b'{"ok": {}}', b'')
            controller.remote(PEERS[0], {"action": "status", "port": 0}, password="private-sentinel")
            args, kwargs = send.call_args
            self.assertEqual(kwargs["password"], "private-sentinel")
            self.assertNotIn(b"private-sentinel", args[1])
            compile(args[1], "<transaction>", "exec")

# Exercise the public CLI, real scoped Netplan reads, kernel address operations
# and direct ICMP. The only synthetic inventory is the DGX-specific hardware.
# Set SPARKWERX_TEST_NETPLAN_IMAGE to an ARM64 image with Python 3, PyYAML,
# netplan, iproute2 and iputils-ping. All container networks are isolated.
IMAGE = os.environ.get("SPARKWERX_TEST_NETPLAN_IMAGE")
HARDWARE = """
def fixture_network():
    rows = []
    for i, domain in enumerate(('0000', '0002')):
        name = 'fab' + str(i)
        dev = Path('/sys/class/net') / name
        rows.append(dict(name=name, pci_bdf=domain + ':01:00.0', roce='roce' + str(i),
                         qsfp_port=0, mtu=int((dev/'mtu').read_text()), carrier=(dev/'carrier').read_text().strip()=='1',
                         speed_mbps=100000))
    return rows, b'dev mgmt0' in subprocess.check_output(['ip', '-4', 'route', 'show', 'default'])
"""


def transport():
    # The temporary tailscale executable invokes this function; only the two
    # test account names map to containers created by this rehearsal.
    verb, peer, command = sys.argv[2:]
    container = json.loads(os.environ["SW_TEST_ENDPOINTS"])[peer]
    digest = ("a" if peer == PEERS[0] else "b") * 64
    source = sys.stdin.read()
    if verb != "ssh":
        raise RuntimeError("unexpected transport operation")
    if command == "python3 - --fabric-port 0":
        source = "__name__ = 'fixture_probe'\n" + source + HARDWARE + """
network = fixture_network
print(json.dumps(dict(boot_digest=DIGEST, gpu_digest=DIGEST, account='root', hostname='spark.test.invalid',
                      architecture='aarch64', model='NVIDIA DGX Spark', dgx_release='7.5.0',
                      kernel='6.17.0', gpu='NVIDIA GB10', nix=False, **collect_fabric(0))))
""".replace("DIGEST", repr(digest))
        fail_after = False
    elif command == "python3 - status":
        compile(source, "<standalone worker>", "exec")
        print(json.dumps({"status": "no-change", "fingerprint": "e" * 64}))
        return 0
    elif command in ("python3 - plan", "python3 - apply"):
        # CUDA and the accepted standalone environment are outside this network rehearsal.
        compile(source, "<standalone worker>", "exec")
        print("Standalone environment: existing (fixture)")
        return 0
    elif command == "sudo -n -- /usr/bin/python3 -I -B -":
        body, trailer = source.rsplit("\n", 1)
        fail_after = (peer == PEERS[0] and '"action": "apply"' in trailer
                      and os.environ.get("SW_TEST_INTERRUPT") == "1")
        source = (body + "\nfrom pathlib import Path\nimport subprocess\n" + HARDWARE +
                  "\npackage.inspect_spark.network = fixture_network\n" +
                  f"package.inspect_spark.gpu_identity = lambda: ('NVIDIA GB10', {digest!r})\n" + trailer)
    else:
        raise RuntimeError("unexpected remote command")
    result = subprocess.run(["docker", "exec", "-i", container, "/usr/bin/python3", "-I", "-B", "-"],
                            input=source.encode())
    return 255 if fail_after and result.returncode == 0 else result.returncode


@unittest.skipUnless(IMAGE, "set SPARKWERX_TEST_NETPLAN_IMAGE for the two-endpoint Docker rehearsal")
class LinuxRehearsal(unittest.TestCase):
    def test_operator_interruption_resume_empty_plan_and_rollback(self):
        prefix = "sw-txn-" + uuid.uuid4().hex[:12]

        def docker(*args):
            return subprocess.check_output(["docker", *args], text=True, timeout=60).strip()

        def management(container):
            return docker("exec", container, "sh", "-ec",
                          "ip -4 route show default; sha256sum /etc/netplan/01-mgmt.yaml")

        with ExitStack() as cleanup:
            directory = Path(cleanup.enter_context(tempfile.TemporaryDirectory()))
            transport_file = directory / "tailscale"
            transport_file.write_text(f"#!{sys.executable}\nimport os,sys\nos.execv(sys.executable,"
                                      f"[sys.executable,{str(Path(__file__).resolve())!r},'transport',*sys.argv[1:]])\n")
            transport_file.chmod(0o700)
            interfaces = []
            for i in range(2):
                network = f"{prefix}-net{i}"
                docker("network", "create", "--internal", "--subnet", f"10.20.{i}.0/24", network)
                cleanup.callback(docker, "network", "rm", network)
                interfaces += ["--network", f"name={network},driver-opt=com.docker.network.endpoint.ifname=fab{i}"]
            peers = {}
            originals = {}
            for index, peer in enumerate(PEERS):
                container = f"{prefix}-node{index}"
                docker("run", "--rm", "-d", "--name", container, "--cap-add", "NET_ADMIN",
                       *interfaces, IMAGE, "sleep", "900")
                cleanup.callback(docker, "rm", "-f", container)
                docker("exec", container, "sh", "-ec", """
ip -4 address flush dev fab0
ip -4 address flush dev fab1
ip link add mgmt0 type dummy
ip link set mgmt0 up
ip address add 192.0.2.10/24 dev mgmt0
ip route add default via 192.0.2.1 dev mgmt0
umask 077
mkdir -p /etc/netplan
printf 'network:\n  version: 2\n  renderer: networkd\n  ethernets:\n    mgmt0:\n      dhcp4: true\n' > /etc/netplan/01-mgmt.yaml
""")
                peers[peer] = container
                originals[peer] = management(container)

            env = dict(os.environ, PATH=str(directory) + os.pathsep + os.environ["PATH"],
                       SW_TEST_ENDPOINTS=json.dumps(peers), PYTHONDONTWRITEBYTECODE="1")

            def onboard(action, reverse=False, interrupt=False):
                process = subprocess.run(
                    [sys.executable, str(ROOT / "tests/fleet_cli_fixture.py"), "onboard", "--managed-ipv4", "--" + action,
                     *(PEERS[::-1] if reverse else PEERS)], timeout=240, text=True, capture_output=True,
                    env=dict(env, SW_TEST_INTERRUPT="1" if interrupt else "0"))
                self.assertEqual(process.returncode, int(interrupt), process.stdout + process.stderr)
                return process.stdout

            # An already configured pair can be verified without creating
            # SparkWerx state. It remains entirely owned by its existing setup.
            manual = "/etc/netplan/02-manual-fabric.yaml"
            for index, container in enumerate(peers.values()):
                links = {}
                for path in range(2):
                    name = f"fab{path}"
                    address = f"10.20.{path}.{11 + index}/24"
                    links[name] = {"addresses": [address]}
                    docker("exec", container, "ip", "address", "add", address, "dev", name)
                data = json.dumps({"network": {"version": 2, "ethernets": links}}).encode()
                subprocess.run(["docker", "exec", "-i", container, "sh", "-c", f"umask 077; cat > {manual}"],
                               input=data, check=True)
            self.assertIn("existing managed IPv4 configuration passed", onboard("apply"))
            for container in peers.values():
                docker("exec", container, "test", "!", "-e", "/var/lib/sparkwerx")
                docker("exec", container, "test", "!", "-e", "/etc/netplan/99-sparkwerx-port-0.yaml")
                docker("exec", container, "unlink", manual)
                for name in ("fab0", "fab1"):
                    docker("exec", container, "ip", "-4", "address", "flush", "dev", name)
            self.assertIn("Configuration plan: changes", onboard("plan"))
            self.assertIn("recorded progress", onboard("apply", interrupt=True))
            for index, container in enumerate(peers.values()):
                record = json.loads(docker("exec", container, "cat", "/var/lib/sparkwerx/fabric/port-0.json"))
                self.assertEqual(record["phase"], "applied" if index == 0 else "prepared")
            self.assertEqual(onboard("resume", reverse=True).count("interface-bound ping passed"), 2)
            self.assertIn("Configuration plan: no-change", onboard("plan"))
            for index, container in enumerate(peers.values()):
                docker("exec", container, "netplan", "generate")
                for path in range(2):
                    rendered = docker("exec", container, "cat", f"/run/systemd/network/10-netplan-fab{path}.network")
                    self.assertIn(f"Address=10.20.{path}.{11 + index}/24", rendered)
            self.assertIn("rollback verified", onboard("rollback"))
            for peer, container in peers.items():
                self.assertEqual(originals[peer], management(container))
                for name in ("fab0", "fab1"):
                    self.assertEqual(docker("exec", container, "ip", "-4", "-o", "address", "show", "dev", name), "")
                docker("exec", container, "test", "!", "-e", "/etc/netplan/99-sparkwerx-port-0.yaml")
            self.assertIn("Configuration plan: changes", onboard("plan"))


if __name__ == "__main__":
    if sys.argv[1:2] == ["transport"]:
        sys.exit(transport())
    unittest.main()
