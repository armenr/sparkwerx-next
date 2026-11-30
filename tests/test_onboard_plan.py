"""Exercise public onboarding commands with disposable Tailscale SSH peers."""

from contextlib import redirect_stdout
from io import StringIO
from ipaddress import IPv4Interface
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import textwrap
from types import SimpleNamespace
import unittest
from unittest.mock import patch


REPO = Path(__file__).resolve().parents[1]
PILOT = "ada@pilot.test.invalid"
SIBLING = "sam@sibling.test.invalid"
SSH_DIAGNOSTIC = "PRIVATE_FIXTURE_SSH_DIAGNOSTIC"
MANAGED_IPV4 = ("--managed-ipv4",)


def factory_ports(qsfp_port=0, carrier=False):
    rows = []
    for domain, prefix in (("0000", "enp"), ("0002", "enP2p")):
        rows.append({
            "name": f"{prefix}1s0f{qsfp_port}np{qsfp_port}",
            "qsfp_port": qsfp_port,
            "pci_bdf": f"{domain}:01:00.{qsfp_port}",
            "roce": f"roce{domain}_{qsfp_port}",
            "carrier": carrier,
            "speed_mbps": 200000 if carrier else None,
            "mtu": 1500,
            "ipv4": [],
        })
    return rows


def inventory(hostname, account, boot_digest, gpu_digest, dgx_release, kernel, nix):
    ports = factory_ports() + factory_ports(1)
    return {
        "hostname": hostname,
        "account": account,
        "boot_digest": boot_digest,
        "gpu_digest": gpu_digest,
        "architecture": "aarch64",
        "model": "NVIDIA_DGX_Spark",
        "dgx_release": dgx_release,
        "kernel": kernel,
        "gpu": "NVIDIA GB10",
        "nix": nix,
        "interfaces": ports,
        "ordinary_ipv4_default": True,
        "fabric_config": {
            "routes": [{"dev": "eth0", "dst": "default"}, {"dev": "eth0", "dst": "192.0.2.0/24"}],
            "networks": {"eth0": ["192.0.2.1/24"], **{port["name"]: [] for port in ports}},
            "persistent": {port["name"]: {"ipv4": [], "mtu": None} for port in ports},
            "reason": None,
        },
    }


def configure_endpoint(peer, port, address, mtu=9000):
    """Model a static address in live kernel state and effective persistent settings."""
    name = port["name"]
    port.update(ipv4=[address], mtu=mtu)
    config = peer["fabric_config"]
    config["networks"][name] = [address]
    config["persistent"][name] = {"ipv4": [address], "mtu": mtu}
    config["routes"].append({"dev": name, "dst": str(IPv4Interface(address).network)})


def read_sysfs_ports(root, devices):
    """Run the shipped sysfs collector against a disposable Linux class tree."""
    sysnet = root / "sys/class/net"
    sysnet.mkdir(parents=True)
    for name, label, bdf, carrier in devices:
        pci = root / "sys/devices" / bdf
        pci.mkdir(parents=True, exist_ok=True)
        (pci / "vendor").write_text("0x15b3\n")
        (pci / "device").write_text("0x1021\n")
        netdev = sysnet / name
        netdev.mkdir()
        (netdev / "device").symlink_to(pci, target_is_directory=True)
        (netdev / "type").write_text("1\n")
        (netdev / "carrier").write_text("1" if carrier else "0")
        (netdev / "mtu").write_text("1500")
        if label is not None:
            (netdev / "phys_port_name").write_text(label)

    def fixture_path(value):
        path = Path(value)
        if root in path.parents:
            return path
        return root / path.relative_to("/")

    network = runpy.run_path(str(REPO / "lib" / "inspect_spark.py"))["network"]
    with patch.dict(network.__globals__, Path=fixture_path):
        ports, _ = network()
    return ports


def probe_cloned_install(facts, boot_id, gpu_uuid):
    """Run the actual probe with simulated OS, GPU, login and network observations."""
    files = {
        "/etc/machine-id": "0123456789abcdef" * 2,
        "/proc/sys/kernel/random/boot_id": boot_id,
        "/sys/class/dmi/id/product_name": facts["model"],
        "/etc/dgx-release": "DGX_OTA_VERSION=" + facts["dgx_release"],
    }

    def query_gpu(command, **_kwargs):
        if command[0] != "nvidia-smi":
            raise AssertionError(f"unexpected host command in the fixture: {command[0]}")
        fields = next(arg.split("=", 1)[1] for arg in command if arg.startswith("--query-gpu="))
        values = {"name": facts["gpu"], "uuid": gpu_uuid}
        output = ", ".join(values[field] for field in fields.split(","))
        return subprocess.CompletedProcess(command, 0, output + "\n", "")

    main = runpy.run_path(str(REPO / "lib" / "inspect_spark.py"))["main"]
    host = {
        "read": lambda path: files.get(str(path)),
        "network": lambda: (facts["interfaces"], True),
        "os": SimpleNamespace(getuid=lambda: 1000, access=lambda *_: facts["nix"], X_OK=os.X_OK),
        "pwd": SimpleNamespace(getpwuid=lambda _: SimpleNamespace(pw_name=facts["account"])),
        "shutil": SimpleNamespace(which=lambda _: None),
        "socket": SimpleNamespace(gethostname=lambda: facts["hostname"]),
        "platform": SimpleNamespace(machine=lambda: facts["architecture"], release=lambda: facts["kernel"]),
    }
    output = StringIO()
    with patch.dict(main.__globals__, host), patch.object(subprocess, "run", query_gpu):
        with redirect_stdout(output):
            main()
    return json.loads(output.getvalue())


class OnboardPlanTests(unittest.TestCase):
    def test_factory_build_and_ota_release_metadata(self):
        probe = runpy.run_path(str(REPO / "lib" / "inspect_spark.py"))["dgx_release"]
        factory = 'DGX_SWBUILD_VERSION="7.6.0"'
        ota = 'DGX_OTA_VERSION="7.6.1"'
        for contents, expected in (
            (factory, "7.6.0"),
            (factory + '\nDGX_OTA_VERSION=""', "7.6.0"),
            (ota + "\n" + factory, "7.6.1"),
            (factory + "\n" + ota, "7.6.1"),
            ("DGX_NAME=DGX Spark", None),
        ):
            with self.subTest(contents=contents), patch.dict(probe.__globals__, read=lambda _: contents):
                self.assertEqual(probe(), expected)

    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.work = Path(workspace.name)
        self.peers = {
            PILOT: inventory("first-os-host", "ada", "a" * 64, "f" * 64,
                             "7.5.0", "6.17.0-1031-nvidia", True),
            SIBLING: inventory("other-os-host", "sam", "b" * 64, "c" * 64,
                               "7.6.0", "7.0.0-1019-nvidia", False),
        }
        self.peers[SIBLING]["fabric_config"]["networks"]["eth0"] = ["192.0.2.2/24"]
        self.fixtures = self.work / "peers.json"
        self.calls = self.work / "calls.jsonl"
        for index, facts in enumerate(self.peers.values()):
            for path in facts["interfaces"]:
                port = self.work / facts["account"] / path["roce"] / "ports/1"
                for slot, address, kind in ((index, "fe80::1", "IB/RoCE v1"), (3, "fe80::3", "RoCE v2")):
                    for group, value in (("gids", address), ("gid_attrs/types", kind), ("gid_attrs/ndevs", path["name"])):
                        (port / group).mkdir(parents=True, exist_ok=True)
                        (port / group / str(slot)).write_text(value)
        tailscale = self.work / "tailscale"
        tailscale.write_text(f"#!{sys.executable}\n" + textwrap.dedent("""\
            import ast
            import base64
            import hashlib
            import json
            import os
            import sys
            from pathlib import Path

            args = sys.argv[1:]
            with Path(os.environ["SPARK_TEST_CALLS"]).open("a") as log:
                print(json.dumps(args), file=log)
            if len(args) != 3 or args[0] != "ssh":
                sys.exit("unexpected invocation of the fixture transport")
            peer, command = args[1:]
            expected_probe = os.environ["SPARK_TEST_PROBE"]
            action = os.environ["SPARK_TEST_ACTION"]
            environment_apply = action == "apply" and command == "python3 - apply"
            environment_status = command == "python3 - status"
            workload = command == "python3 -u -"
            if command != expected_probe and not environment_apply and not environment_status and not workload:
                sys.exit("unexpected command for the fixture transport")
            # Check the shipped program before supplying fixture observations.
            program = sys.stdin.read()
            if not program.strip():
                sys.exit("empty remote program")
            compile(program, "<remote program>", "exec")
            peers = Path(os.environ["SPARK_TEST_PEERS"])
            response = json.loads(peers.read_text())[peer]
            if response is None:
                print("PRIVATE_FIXTURE_SSH_DIAGNOSTIC", file=sys.stderr)
                sys.exit(255)
            installed = peers.parent / f"environment-{response['account']}"
            if environment_status:
                fingerprint = installed.read_text() if installed.exists() else None
                print(json.dumps({"status": "no-change" if fingerprint else "changes",
                                  "fingerprint": fingerprint}))
                sys.exit(0)
            if environment_apply:
                installed.write_text(hashlib.sha256(peer.encode()).hexdigest())
                print("Standalone activation verified: NCCL fixture")
                sys.exit(0)
            if workload:
                tree = ast.parse(program)
                job = tree.body.pop().value
                assert job.func.id == "serve" and job.args[0].func.attr == "loads"
                request = json.loads(job.args[0].args[0].value)
                rank = request["rank"]
                port = int(os.environ["SPARK_TEST_PORT"])
                paths = sorted((path for path in response["interfaces"] if path["qsfp_port"] == port),
                               key=lambda path: path["pci_bdf"])
                assert request["paths"] == paths and request["linklocal"] is True
                assert request["nccl_version"] == 23207
                # Run the shipped GID survey and NCCL selection against both fixture rails.
                worker = {}
                exec(compile(tree, "<rank worker>", "exec"), worker)
                mappings = [(path["name"], path["roce"]) for path in paths]
                addresses = [{"family": "inet6", "local": "fe80::3"}] if response.get("v2_assigned", True) else []
                worker.update(Path=lambda _: peers.parent / response["account"], current_addresses=lambda _: addresses,
                              checked_paths=lambda _: mappings, bootstrap_interface=lambda _: ("tailscale0", "AF_INET"))
                if request.get("probe_roce"):
                    print(json.dumps({"result": worker["run"](request)}))
                    sys.exit(0)
                assert action in ("apply", "qualify")
                version, index, digest = worker["configure_transport"](request, mappings, sys.stderr)
                token = base64.b64encode(bytes(range(128))).decode()
                if rank == 0:
                    print(json.dumps({"id": token, "roce_version": version}), flush=True)
                else:
                    assert request["id"] == token
                record = {"rank": rank, "verified_elements": 1048576, "bytes": 4194304,
                          "gpu": response["gpu_digest"], "cuda_runtime": 13000, "cuda_driver": 13000,
                          "iterations": 8, "seconds": 0.02, "nccl_version": 23207,
                          "transport": "NET/IB", "roce_version": version, "gid_index": index, "gid_fingerprint": digest,
                          "channels": {"send": 1, "receive": 1},
                          "roce_tx_rx_bytes": {path["roce"]: [16777216, 16777216] for path in paths}}
                print(json.dumps({"result": record}))
                sys.exit(0)
            if command.endswith(" --runtime-only") and isinstance(response.get("fabric_config"), dict):
                response["fabric_config"].update(
                    persistent={}, reason="The merged Netplan configuration could not be inspected.")
            print(json.dumps(response))
            """))
        tailscale.chmod(0o755)

    def cli(self, *targets, port=None, cluster_alias=False, action="plan", flags=()):
        self.calls.unlink(missing_ok=True)
        self.fixtures.write_text(json.dumps(self.peers))
        search_path = os.pathsep.join((str(self.work), str(Path(sys.executable).parent), os.defpath))
        env = dict(os.environ, PATH=search_path, SPARK_TEST_CALLS=str(self.calls),
                   SPARK_TEST_PEERS=str(self.fixtures), SPARK_TEST_ACTION=action,
                   SPARK_TEST_PORT=str(0 if port is None else port), XDG_STATE_HOME=str(self.work / "state"))
        env["SPARK_TEST_PROBE"] = "python3 -"
        if len(targets) == 2:
            env["SPARK_TEST_PROBE"] += f" --fabric-port {env['SPARK_TEST_PORT']}"
            if "--managed-ipv4" not in flags:
                env["SPARK_TEST_PROBE"] += " --runtime-only"
        if action == "qualify":
            subcommands = ["qualify"]
        else:
            subcommands = ["onboard", f"--{action}"]
            if cluster_alias:
                subcommands.insert(0, "cluster")
        options = [] if port is None else ["--port", str(port)]
        result = subprocess.run(
            [sys.executable, str(REPO / "tests/fleet_cli_fixture.py"), *subcommands, *options, *flags, *targets],
            cwd=self.work, env=env, text=True, capture_output=True, timeout=15,
        )
        report = result.stdout + result.stderr
        for peer in self.peers.values():
            if peer is not None:
                for field in ("boot_digest", "gpu_digest"):
                    if peer.get(field):
                        self.assertNotIn(peer[field], report)
        self.assertNotIn(SSH_DIAGNOSTIC, report)
        return result.returncode, report

    def cable_pair(self, qsfp_port=0):
        for peer in self.peers.values():
            for path in peer["interfaces"]:
                if path["qsfp_port"] == qsfp_port:
                    path.update(carrier=True, speed_mbps=200000)

    def port_paths(self, peer, qsfp_port=0):
        return [path for path in self.peers[peer]["interfaces"] if path["qsfp_port"] == qsfp_port]

    def configured_pair(self):
        self.cable_pair()
        for peer, host_number in ((PILOT, 17), (SIBLING, 29)):
            facts = self.peers[peer]
            for octet, port in enumerate(self.port_paths(peer), start=40):
                configure_endpoint(facts, port, f"10.31.{octet}.{host_number}/24")

    def assert_plan(self, report, status, label="Configuration"):
        self.assertRegex(report, rf"(?m)^{label} plan: {status}\b")

    def environment_receipt(self, peer):
        return self.work / f"environment-{self.peers[peer]['account']}"

    def ssh_calls(self):
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        for call in calls:
            self.assertEqual(call[:1], ["ssh"])
            self.assertEqual(len(call), 3)
        return [call[1:] for call in calls]

    def assert_existing_fabric_calls(self, port=0, environment=(), qualification=False):
        probes = [[peer, f"python3 - --fabric-port {port} --runtime-only"] for peer in (PILOT, SIBLING)]
        calls = self.ssh_calls()
        self.assertCountEqual(calls[:2], probes)
        expected = []
        for mode in environment:
            expected.extend([peer, f"python3 - {mode}"] for peer in (PILOT, SIBLING))
        if qualification:
            expected.extend([peer, "python3 -u -"] for peer in (SIBLING, PILOT, SIBLING))
        self.assertEqual(calls[2:], expected)

    def assert_endpoint(self, report, peer, path, *changes):
        prefix = f"{peer} {path['name']} ({path['pci_bdf']}, {path['roce']}):"
        lines = [line.strip() for line in report.splitlines() if line.strip().startswith(prefix)]
        self.assertEqual(len(lines), 1, report)
        for change in changes:
            self.assertIn(change, lines[0])

    def test_distinct_hosts_and_accounts_with_mixed_software_and_link_down(self):
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 0, report)
        self.assert_existing_fabric_calls(environment=("status",))
        pilot_section, _, sibling_section = report.partition("Peer: sibling.test.invalid")
        for value in ("Peer: pilot.test.invalid", "Unix account: ada", "OS hostname: first-os-host",
                      "7.5.0", "6.17.0-1031-nvidia", "Nix: present"):
            self.assertIn(value, pilot_section)
        for value in ("Unix account: sam", "OS hostname: other-os-host",
                      "7.6.0", "7.0.0-1019-nvidia", "Nix: absent"):
            self.assertIn(value, sibling_section)
        self.assertRegex(report, r"(?im)^Link: disconnected\b")
        self.assertRegex(report, r"(?im)^Next: .*\b(cable|QSFP|port 0)\b")

    def test_unreachable_peer(self):
        self.peers[SIBLING] = None
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 1, report)
        self.assertIn("sibling.test.invalid", report)
        self.assertRegex(report, r"(?i)(unreachable|connection|connect|ssh|transport)")

    def test_cluster_alias_uses_same_two_host_plan(self):
        canonical = self.cli(PILOT, SIBLING)
        alias = self.cli(PILOT, SIBLING, cluster_alias=True)
        self.assertEqual(canonical[0], 0, canonical[1])
        self.assertEqual(alias, canonical)

    def test_standalone_inspects_one_spark_with_no_cluster_nics_or_nix(self):
        self.peers[SIBLING]["interfaces"] = []
        self.peers[SIBLING].pop("boot_digest")
        code, report = self.cli(SIBLING)
        self.assertEqual(code, 0, report)
        self.assertEqual(self.ssh_calls(), [[SIBLING, "python3 -"], [SIBLING, "python3 - status"]])
        self.assertIn("Unix account: sam", report)
        self.assertIn("OS hostname: other-os-host", report)
        self.assertIn("Nix: absent", report)
        self.assertRegex(report, r"(?im)^Standalone: inspected\b")
        self.assertIn("Standalone changes: build and activate", report)
        self.assert_plan(report, "changes")
        self.assertNotRegex(report, r"(?im)^Link:|^Fabric plan:|^Next: .*\b(cable|port 0|second Spark)\b")

    def test_standalone_unreachable(self):
        self.peers[PILOT] = None
        code, report = self.cli(PILOT)
        self.assertEqual(code, 1, report)
        self.assertIn("pilot.test.invalid", report)
        self.assertRegex(report, r"(?im)^Standalone: unknown\b")
        self.assertNotRegex(report, r"(?im)^Link:")
        self.assertEqual(self.ssh_calls(), [[PILOT, "python3 -"]])

    def test_three_destinations_are_rejected_before_any_inspection(self):
        code, report = self.cli(PILOT, SIBLING, "lee@third.test.invalid")
        self.assertEqual(code, 2, report)
        self.assertIn("usage", report.lower())
        self.assertFalse(self.calls.exists())

    def test_qualify_local_uses_local_inspection_and_the_existing_gpu_worker(self):
        from lib.transport import LOCAL

        node = {"peer": LOCAL, "issues": []}
        with (patch.object(sys, "argv", ["sparkwerx", "qualify", "local"]),
              patch("lib.commission.inspect_nodes", return_value=[node]) as inspect,
              patch("lib.qualify.qualify", return_value=1) as qualify,
              redirect_stdout(StringIO())):
            self.assertEqual(runpy.run_path(str(REPO / "sparkwerx"))["main"](), 1)
        self.assertEqual(inspect.call_args.args[0], [LOCAL])
        qualify.assert_called_once_with([LOCAL], None)

    def test_local_is_only_accepted_for_single_target_qualification(self):
        for action, peers in (("plan", ("local",)), ("qualify", (PILOT, "local")),
                              ("qualify", ("local", SIBLING))):
            with self.subTest(action=action, peers=peers):
                code, report = self.cli(*peers, action=action)
                self.assertEqual(code, 2, report)
                self.assertFalse(self.calls.exists())

    def test_invalid_port_is_rejected_before_any_inspection(self):
        code, report = self.cli(PILOT, SIBLING, port=2)
        self.assertEqual(code, 2, report)
        self.assertIn("--port", report)
        self.assertFalse(self.calls.exists())

    def test_standalone_does_not_accept_port_selection(self):
        code, report = self.cli(PILOT, port=1)
        self.assertEqual(code, 2, report)
        self.assertFalse(self.calls.exists())

    def test_privileged_network_operations_require_the_managed_profile(self):
        for action, flags in (("plan", ("--ask-sudo",)), ("resume", ()), ("rollback", ())):
            with self.subTest(action=action, flags=flags):
                code, report = self.cli(PILOT, SIBLING, action=action, flags=flags)
                self.assertEqual(code, 2, report)
                self.assertIn("require the --managed-ipv4 profile", report)
                self.assertFalse(self.calls.exists())

    def test_fabric_profiles_are_mutually_exclusive(self):
        code, report = self.cli(PILOT, SIBLING, flags=(*MANAGED_IPV4, "--existing-fabric"))
        self.assertEqual(code, 2, report)
        self.assertFalse(self.calls.exists())

    def test_login_is_required_before_contacting_either_peer(self):
        code, report = self.cli(PILOT, "sibling.test.invalid")
        self.assertEqual(code, 2, report)
        self.assertFalse(self.calls.exists())

    def test_two_different_destinations_can_be_the_same_machine(self):
        self.peers[SIBLING]["boot_digest"] = self.peers[PILOT]["boot_digest"]
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 1, report)
        self.assertRegex(report, r"(?i)(same machine|same host|distinct|duplicate|same physical)")

    def test_two_nodes_need_at_least_one_comparable_identity_source(self):
        self.peers[PILOT].pop("gpu_digest")
        self.peers[SIBLING]["gpu_digest"] = self.peers[SIBLING].pop("boot_digest")
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 1, report)
        self.assertRegex(report, r"(?im)^Link: unknown\b")

    def test_cloned_os_machine_id_does_not_conflate_two_sparks(self):
        raw_ids = [
            ("00000000-0000-4000-8000-000000000001", "GPU-11111111-1111-4111-8111-111111111111"),
            ("00000000-0000-4000-8000-000000000002", "GPU-22222222-2222-4222-8222-222222222222"),
        ]
        for peer, ids in zip((PILOT, SIBLING), raw_ids):
            self.peers[peer] = probe_cloned_install(self.peers[peer], *ids)
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 0, report)
        self.assertRegex(report, r"(?im)^Link: disconnected\b")
        for boot_id, gpu_uuid in raw_ids:
            self.assertNotIn(boot_id, report)
            self.assertNotIn(gpu_uuid, report)

    def test_gpu_identity_detects_same_hardware_across_boots(self):
        gpu_uuid = "GPU-11111111-1111-4111-8111-111111111111"
        for index, peer in enumerate((PILOT, SIBLING), start=1):
            boot_id = f"00000000-0000-4000-8000-{index:012d}"
            self.peers[peer] = probe_cloned_install(self.peers[peer], boot_id, gpu_uuid)
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 1, report)
        self.assertRegex(report, r"(?i)(same|distinct|duplicate)")

    def test_management_reachability_alone_does_not_qualify_a_gpu(self):
        self.peers[SIBLING]["gpu"] = None
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 1, report)
        self.assertRegex(report, r"(?i)(GPU|GB10)")

    def test_unknown_carrier_is_not_negative_evidence(self):
        self.port_paths(SIBLING)[0]["carrier"] = None
        _, report = self.cli(PILOT, SIBLING)
        self.assertRegex(report, r"(?im)^Link: unknown\b")
        self.assertRegex(report, r"(?im)^Next: .*\b(incomplete|ambiguous|asymmetric|unknown)\b")

    def test_adding_a_sibling_checks_both_endpoints_in_either_argument_order(self):
        self.peers[PILOT]["interfaces"][0]["carrier"] = True
        code, report = self.cli(PILOT)
        self.assertEqual(code, 0, report)
        self.assertIn("Standalone: inspected", report)

        # Only the original Spark sees carrier. Neither argument can decide link status alone.
        for targets in ((PILOT, SIBLING), (SIBLING, PILOT)):
            with self.subTest(targets=targets):
                code, report = self.cli(*targets)
                self.assertEqual(code, 0, report)
                self.assertRegex(report, r"(?im)^Link: unknown\b")

    def test_invisible_interfaces_on_both_hosts_do_not_prove_a_disconnection(self):
        for peer in self.peers.values():
            peer["interfaces"] = []
        _, report = self.cli(PILOT, SIBLING)
        self.assertRegex(report, r"(?im)^Link: unknown\b")

    def test_hidden_port_zero_with_only_port_one_down_is_unknown(self):
        devices = [
            ("hidden0", None, "0000:01:00.0", False),
            ("fabric1", "p1", "0000:01:00.1", False),
            ("enP2p1s0f1np1", None, "0002:01:00.1", False),
        ]
        rows = read_sysfs_ports(self.work / "hidden", devices)
        visible = {(row["name"], row["pci_bdf"]) for row in rows if row["qsfp_port"] == 1}
        self.assertEqual(visible, {("fabric1", "0000:01:00.1"), ("enP2p1s0f1np1", "0002:01:00.1")})
        self.assertFalse(any(row["qsfp_port"] == 0 for row in rows))
        for peer in self.peers.values():
            peer["interfaces"] = rows
        for targets in ((PILOT, SIBLING), (SIBLING, PILOT)):
            with self.subTest(targets=targets):
                code, report = self.cli(*targets)
                self.assertEqual(code, 0, report)
                self.assertRegex(report, r"(?im)^Link: unknown\b")
                self.assert_plan(report, "insufficient")

    def test_carrier_on_opposite_sockets_cannot_establish_either_link(self):
        self.peers[PILOT]["interfaces"] = factory_ports(carrier=True) + factory_ports(1)
        self.peers[SIBLING]["interfaces"] = factory_ports() + factory_ports(1, carrier=True)
        for port in (0, 1):
            with self.subTest(port=port):
                code, report = self.cli(PILOT, SIBLING, port=port)
                self.assertEqual(code, 0, report)
                self.assertRegex(report, r"(?im)^Link: unknown\b")
                self.assert_plan(report, "insufficient")

    def test_one_observed_pci_path_is_insufficient_for_a_socket(self):
        self.cable_pair()
        self.peers[SIBLING]["interfaces"].remove(self.port_paths(SIBLING)[1])
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 0, report)
        self.assertRegex(report, r"(?im)^Link: unknown\b")
        self.assert_plan(report, "insufficient")

    def test_empty_cabled_pair_assigns_stable_addresses_in_either_order(self):
        self.cable_pair()
        self.peers[SIBLING]["interfaces"].reverse()
        for targets in ((PILOT, SIBLING), (SIBLING, PILOT)):
            with self.subTest(targets=targets):
                code, report = self.cli(*targets, flags=MANAGED_IPV4)
                self.assertEqual(code, 0, report)
                self.assert_plan(report, "changes", label="Fabric")
                for peer, last_octet in ((PILOT, 12), (SIBLING, 11)):
                    paths = sorted(self.port_paths(peer), key=lambda path: path["pci_bdf"])
                    for subnet, path in enumerate(paths):
                        address = f"10.20.{subnet}.{last_octet}/24"
                        self.assert_endpoint(report, peer, path, f"add live IPv4 {address}",
                                             f"add Netplan IPv4 {address}", "keep live MTU 1500")

    def test_alternate_socket_uses_only_the_selected_pci_functions(self):
        self.cable_pair(qsfp_port=1)
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 0, report)
        self.assertRegex(report, r"(?im)^Link: disconnected\b")
        self.assert_plan(report, "insufficient", label="Fabric")

        code, report = self.cli(PILOT, SIBLING, port=1, flags=MANAGED_IPV4)
        self.assertEqual(code, 0, report)
        self.assertRegex(report, r"(?im)^Link: connected-unverified\b")
        self.assert_plan(report, "changes", label="Fabric")
        changes = report.partition("Fabric plan: changes")[2]
        for path in self.port_paths(PILOT, 1):
            self.assertIn(path["name"], changes)
        for path in self.port_paths(PILOT):
            self.assertNotIn(path["name"], changes)

    def test_new_subnets_skip_prefixes_already_routed_on_either_peer(self):
        self.cable_pair()
        self.peers[PILOT]["fabric_config"]["routes"].append({"dev": "eth0", "dst": "10.20.0.0/24"})
        self.peers[SIBLING]["fabric_config"]["routes"].append({"dev": "eth0", "dst": "10.20.1.128/25"})
        code, report = self.cli(PILOT, SIBLING, flags=MANAGED_IPV4)
        self.assertEqual(code, 0, report)
        self.assert_plan(report, "changes", label="Fabric")
        for subnet in (2, 3):
            for last_octet in (11, 12):
                self.assertIn(f"10.20.{subnet}.{last_octet}/24", report)
        self.assertNotRegex(report, r"\b10\.20\.[01]\.1[12]/24\b")

    def test_existing_compatible_configuration_has_an_empty_plan(self):
        self.configured_pair()
        for targets in ((PILOT, SIBLING), (SIBLING, PILOT)):
            with self.subTest(targets=targets):
                code, report = self.cli(*targets, flags=MANAGED_IPV4)
                self.assertEqual(code, 0, report)
                self.assert_plan(report, "no-change", label="Fabric")
                for peer in targets:
                    for path in self.port_paths(peer):
                        address, = path["ipv4"]
                        self.assert_endpoint(report, peer, path, f"keep live IPv4 {address}",
                                             f"keep Netplan IPv4 {address}", "keep live MTU 9000")

    def test_partial_configuration_reuses_the_existing_host_address(self):
        self.cable_pair()
        pilot_path, pilot_empty = self.port_paths(PILOT)
        sibling_path, sibling_empty = self.port_paths(SIBLING)
        configure_endpoint(self.peers[PILOT], pilot_path, "10.31.40.17/24", mtu=8000)
        sibling_path["mtu"] = 8000
        for targets in ((PILOT, SIBLING), (SIBLING, PILOT)):
            with self.subTest(targets=targets):
                code, report = self.cli(*targets, flags=MANAGED_IPV4)
                self.assertEqual(code, 0, report)
                self.assert_plan(report, "changes", label="Fabric")
                self.assert_endpoint(report, PILOT, pilot_path, "keep live IPv4 10.31.40.17/24",
                                     "keep Netplan IPv4 10.31.40.17/24", "keep live MTU 8000")
                self.assert_endpoint(report, SIBLING, sibling_path, "add live IPv4 10.31.40.11/24",
                                     "add Netplan IPv4 10.31.40.11/24", "keep live MTU 8000")
                self.assert_endpoint(report, PILOT, pilot_empty, "add live IPv4 10.20.0.12/24")
                self.assert_endpoint(report, SIBLING, sibling_empty, "add live IPv4 10.20.0.11/24")

    def test_live_only_address_is_kept_and_added_to_netplan(self):
        self.configured_pair()
        path = self.port_paths(SIBLING)[0]
        self.peers[SIBLING]["fabric_config"]["persistent"][path["name"]]["ipv4"] = []
        code, report = self.cli(PILOT, SIBLING, flags=MANAGED_IPV4)
        self.assertEqual(code, 0, report)
        self.assert_plan(report, "changes", label="Fabric")
        self.assert_endpoint(report, SIBLING, path, "keep live IPv4 10.31.40.29/24",
                             "add Netplan IPv4 10.31.40.29/24", "keep live MTU 9000")

    def test_unreadable_configuration_is_insufficient(self):
        self.configured_pair()
        config = self.peers[SIBLING]["fabric_config"]
        for source in ("routes", "networks", "persistent"):
            with self.subTest(source=source), patch.dict(config, {source: None, "reason": "test permission failure"}):
                code, report = self.cli(PILOT, SIBLING, flags=MANAGED_IPV4)
                self.assertEqual(code, 0, report)
                self.assert_plan(report, "insufficient", label="Fabric")

    def test_conflicting_live_and_persistent_static_addresses_require_resolution(self):
        self.configured_pair()
        sibling = self.peers[SIBLING]
        name = sibling["interfaces"][0]["name"]
        sibling["fabric_config"]["persistent"][name]["ipv4"] = ["10.31.40.99/24"]
        code, report = self.cli(PILOT, SIBLING, flags=MANAGED_IPV4)
        self.assertEqual(code, 0, report)
        self.assert_plan(report, "insufficient", label="Fabric")

    def test_overlap_with_management_route_blocks_adoption(self):
        self.configured_pair()
        self.peers[PILOT]["fabric_config"]["routes"].append({"dev": "eth0", "dst": "10.31.0.0/16"})
        code, report = self.cli(PILOT, SIBLING, flags=MANAGED_IPV4)
        self.assertEqual(code, 0, report)
        self.assert_plan(report, "insufficient", label="Fabric")

    def test_missing_ordinary_management_route_blocks_fabric_plan(self):
        self.cable_pair()
        self.peers[SIBLING]["ordinary_ipv4_default"] = False
        code, report = self.cli(PILOT, SIBLING, flags=MANAGED_IPV4)
        self.assertEqual(code, 0, report)
        self.assert_plan(report, "insufficient", label="Fabric")
        self.assertIn("management default route", report)

    def test_virtual_carrier_on_shared_connectx_parent_cannot_qualify_the_cable(self):
        devices = [
            ("fabric0", "p0", "0000:01:00.0", False),
            ("representor0", "pf0sf1", "0000:01:00.0", True),
            ("enp1s0f0np0", "p0pf0vf2", "0000:01:00.0", True),
            ("enP2p1s0f0np0", None, "0002:01:00.0", False),
        ]
        ports = read_sysfs_ports(self.work / "representors", devices)
        self.assertEqual({p["name"]: p["carrier"] for p in ports},
                         {"fabric0": False, "enP2p1s0f0np0": False})
        for peer in self.peers.values():
            peer["interfaces"] = ports
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 0, report)
        self.assertRegex(report, r"(?im)^Link: disconnected\b")

    def test_default_cabled_pair_previews_and_qualifies_without_network_writes(self):
        self.cable_pair()
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 0, report)
        self.assertRegex(report, r"(?im)^Link: connected-unverified\b")
        self.assertRegex(report, r"(?i)RDMA.*NCCL.*unverified")
        self.assert_plan(report, "no-change", label="Fabric")
        self.assert_plan(report, "changes")
        self.assertIn("zero managed network changes", report)
        self.assertIn("Qualification record for this boot and setup: absent", report)
        self.assert_existing_fabric_calls(environment=("status",))

        code, report = self.cli(PILOT, SIBLING, action="apply")
        self.assertEqual(code, 0, report)
        self.assert_plan(report, "no-change", label="Fabric")
        self.assertIn("Qualification: two-GPU all-reduce verified", report)
        self.assertIn("RoCE v1, local GID index 0", report)
        self.assertIn("RoCE v1, local GID index 1", report)
        self.assertIn("NET/IB", report)
        self.assert_existing_fabric_calls(environment=("apply", "status"), qualification=True)

        code, report = self.cli(SIBLING, PILOT, flags=("--existing-fabric",))
        self.assertEqual(code, 0, report)
        self.assert_plan(report, "no-change", label="Fabric")
        self.assert_plan(report, "no-change")
        self.assertIn("Qualification record for this boot and setup: present", report)

        receipt = next((self.work / "state/sparkwerx/operator-fabric").glob("*.json"))
        accepted = receipt.read_bytes()
        for pilot_v2, sibling_v2 in ((False, False), (True, False), (False, True), (True, True)):
            self.peers[PILOT]["v2_assigned"] = pilot_v2
            self.peers[SIBLING]["v2_assigned"] = sibling_v2
            code, report = self.cli(SIBLING, PILOT)
            self.assertEqual(code, 0, report)
            self.assert_plan(report, "no-change")
            self.assertIn("Qualification record for this boot and setup: present", report)
            self.assertEqual(receipt.read_bytes(), accepted)

        pilot_gid = self.work / "ada" / self.port_paths(PILOT)[0]["roce"] / "ports/1/gids/0"
        sibling_gid = self.work / "sam" / self.port_paths(SIBLING)[1]["roce"] / "ports/1/gids/1"
        pilot_gid.write_text("fe80::9")
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 0, report)
        self.assertIn("Qualification record for this boot and setup: absent", report)
        self.assertIn("The eligible RoCE GIDs differ from the saved receipt on destination 1", report)
        code, report = self.cli(SIBLING, PILOT)
        self.assertEqual(code, 0, report)
        self.assertIn("The eligible RoCE GIDs differ from the saved receipt on destination 2", report)
        sibling_gid.write_text("fe80::8")
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 0, report)
        self.assertIn("The eligible RoCE GIDs differ from the saved receipt on both destinations", report)
        sibling_gid.write_text("fe80::1")
        pilot_gid.write_text("fe80::1")
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 0, report)
        self.assertIn("Qualification record for this boot and setup: present", report)

        self.environment_receipt(PILOT).write_text("e" * 64)
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 0, report)
        self.assert_plan(report, "no-change")
        self.assertIn("Qualification record for this boot and setup: absent", report)
        self.assertIn("The saved setup fingerprint differs", report)
        self.assert_existing_fabric_calls(environment=("status",))

    def test_one_v2_only_member_qualifies_and_loss_of_its_address_invalidates_its_receipt(self):
        self.cable_pair()
        rail = self.port_paths(SIBLING)[0]["roce"]
        (self.work / "sam" / rail / "ports/1/gid_attrs/ndevs/1").write_text("unrelated")
        code, report = self.cli(PILOT, SIBLING, action="apply")
        self.assertEqual(code, 0, report)
        self.assertEqual(report.count("RoCE v2, local GID index 3"), 2)
        self.assertIn("record for this boot and setup: present", self.cli(SIBLING, PILOT)[1])
        self.peers[SIBLING]["v2_assigned"] = False
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 0, report)
        self.assertIn("record for this boot and setup: absent", report)
        self.assertIn("GIDs differ from the saved receipt on destination 2", report)
        self.assertNotIn("fe80", report)

    def test_unreadable_user_environment_blocks_overall_plan_without_changing_fabric_plan(self):
        self.cable_pair()
        self.environment_receipt(SIBLING).write_text("invalid fixture fingerprint")
        code, report = self.cli(PILOT, SIBLING)
        self.assertEqual(code, 0, report)
        self.assert_plan(report, "no-change", label="Fabric")
        self.assert_plan(report, "insufficient")
        self.assert_existing_fabric_calls(environment=("status",))

    def test_default_qualify_checks_only_selected_existing_fabric(self):
        self.cable_pair(qsfp_port=1)
        self.environment_receipt(PILOT).write_text("d" * 64)
        code, report = self.cli(PILOT, SIBLING, port=1, action="qualify")
        self.assertEqual(code, 1, report)
        self.assertIn("requires the verified pinned runtime on both nodes", report)
        self.assert_existing_fabric_calls(port=1, environment=("status",))

        self.environment_receipt(SIBLING).write_text("e" * 64)
        code, report = self.cli(PILOT, SIBLING, port=1, action="qualify")
        self.assertEqual(code, 0, report)
        self.assertIn("Qualification: two-GPU all-reduce verified", report)
        self.assert_existing_fabric_calls(port=1, environment=("status",), qualification=True)


if __name__ == "__main__":
    unittest.main()
