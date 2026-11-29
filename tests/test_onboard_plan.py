"""Exercise the public plan commands with disposable Tailscale SSH peers."""

from contextlib import redirect_stdout
from io import StringIO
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


def inventory(hostname, account, digest, dgx_release, kernel, nix):
    return {
        "hostname": hostname,
        "account": account,
        "boot_digest": digest,
        "architecture": "aarch64",
        "model": "NVIDIA_DGX_Spark",
        "dgx_release": dgx_release,
        "kernel": kernel,
        "gpu": "NVIDIA GB10",
        "nix": nix,
        "interfaces": [
            {"name": "enp1s0f0np0", "carrier": False, "speed_mbps": None}
        ],
    }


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
    with patch.dict(main.__globals__, host), patch.object(subprocess, "run", query_gpu), redirect_stdout(output):
        main()
    return json.loads(output.getvalue())


class OnboardPlanTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.work = Path(workspace.name)
        self.peers = {
            PILOT: inventory("first-os-host", "ada", "a" * 64,
                             "7.5.0", "6.17.0-1031-nvidia", True),
            SIBLING: inventory("other-os-host", "sam", "b" * 64,
                               "7.6.0", "7.0.0-1019-nvidia", False),
        }
        self.fixtures = self.work / "peers.json"
        self.calls = self.work / "calls.jsonl"
        tailscale = self.work / "tailscale"
        tailscale.write_text(f"#!{sys.executable}\n" + textwrap.dedent("""\
            import json
            import os
            import sys
            from pathlib import Path

            args = sys.argv[1:]
            if len(args) < 3 or args[0] != "ssh" or " ".join(args[2:]) != "python3 -":
                sys.exit("unexpected invocation of the fixture transport")
            # Parse the real probe to catch truncation, without executing it on this machine.
            probe = sys.stdin.read()
            if not probe.strip():
                sys.exit("empty probe")
            compile(probe, "<remote probe>", "exec")
            with Path(os.environ["SPARK_TEST_CALLS"]).open("a") as log:
                print(json.dumps(args[1]), file=log)
            response = json.loads(Path(os.environ["SPARK_TEST_PEERS"]).read_text())[args[1]]
            if response is None:
                print("PRIVATE_FIXTURE_SSH_DIAGNOSTIC", file=sys.stderr)
                sys.exit(255)
            print(json.dumps(response))
            """))
        tailscale.chmod(0o755)

    def plan(self, *targets, cluster_alias=False):
        self.fixtures.write_text(json.dumps(self.peers))
        search_path = os.pathsep.join((str(self.work), str(Path(sys.executable).parent), os.defpath))
        env = dict(os.environ, PATH=search_path, SPARK_TEST_CALLS=str(self.calls),
                   SPARK_TEST_PEERS=str(self.fixtures))
        subcommands = ["cluster", "onboard"] if cluster_alias else ["onboard"]
        result = subprocess.run(
            [str(REPO / "sparkwerx"), *subcommands, "--plan", *targets],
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

    def test_distinct_hosts_and_accounts_with_mixed_software_and_link_down(self):
        code, report = self.plan(PILOT, SIBLING)
        self.assertEqual(code, 0, report)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertCountEqual(calls, [PILOT, SIBLING])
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
        code, report = self.plan(PILOT, SIBLING)
        self.assertEqual(code, 1, report)
        self.assertIn("sibling.test.invalid", report)
        self.assertRegex(report, r"(?i)(unreachable|connection|connect|ssh|transport)")

    def test_cluster_alias_uses_same_two_host_plan(self):
        canonical = self.plan(PILOT, SIBLING)
        alias = self.plan(PILOT, SIBLING, cluster_alias=True)
        self.assertEqual(canonical[0], 0, canonical[1])
        self.assertEqual(alias, canonical)

    def test_standalone_inspects_one_spark_with_no_cluster_nics_or_nix(self):
        self.peers[SIBLING]["interfaces"] = []
        self.peers[SIBLING].pop("boot_digest")
        code, report = self.plan(SIBLING)
        self.assertEqual(code, 0, report)
        self.assertEqual([json.loads(line) for line in self.calls.read_text().splitlines()], [SIBLING])
        self.assertIn("Unix account: sam", report)
        self.assertIn("OS hostname: other-os-host", report)
        self.assertIn("Nix: absent", report)
        self.assertRegex(report, r"(?im)^Standalone: inspected\b")
        self.assertNotRegex(report, r"(?im)^Link:|^Next: .*\b(cable|port 0|second Spark)\b")

    def test_standalone_unreachable(self):
        self.peers[PILOT] = None
        code, report = self.plan(PILOT)
        self.assertEqual(code, 1, report)
        self.assertIn("pilot.test.invalid", report)
        self.assertRegex(report, r"(?im)^Standalone: unknown\b")
        self.assertNotRegex(report, r"(?im)^Link:")

    def test_three_destinations_are_rejected_before_any_inspection(self):
        code, report = self.plan(PILOT, SIBLING, "lee@third.test.invalid")
        self.assertEqual(code, 2, report)
        self.assertIn("usage", report.lower())
        self.assertFalse(self.calls.exists())

    def test_login_is_required_before_contacting_either_peer(self):
        code, report = self.plan(PILOT, "sibling.test.invalid")
        self.assertEqual(code, 2, report)
        self.assertFalse(self.calls.exists())

    def test_two_different_destinations_can_be_the_same_machine(self):
        self.peers[SIBLING]["boot_digest"] = self.peers[PILOT]["boot_digest"]
        code, report = self.plan(PILOT, SIBLING)
        self.assertEqual(code, 1, report)
        self.assertRegex(report, r"(?i)(same machine|same host|distinct|duplicate|same physical)")

    def test_two_nodes_need_at_least_one_comparable_identity_source(self):
        self.peers[SIBLING]["gpu_digest"] = self.peers[SIBLING].pop("boot_digest")
        code, report = self.plan(PILOT, SIBLING)
        self.assertEqual(code, 1, report)
        self.assertRegex(report, r"(?im)^Link: unknown\b")

    def test_cloned_os_machine_id_does_not_conflate_two_sparks(self):
        raw_ids = [
            ("00000000-0000-4000-8000-000000000001", "GPU-11111111-1111-4111-8111-111111111111"),
            ("00000000-0000-4000-8000-000000000002", "GPU-22222222-2222-4222-8222-222222222222"),
        ]
        for peer, ids in zip((PILOT, SIBLING), raw_ids):
            self.peers[peer] = probe_cloned_install(self.peers[peer], *ids)
        code, report = self.plan(PILOT, SIBLING)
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
        code, report = self.plan(PILOT, SIBLING)
        self.assertEqual(code, 1, report)
        self.assertRegex(report, r"(?i)(same|distinct|duplicate)")

    def test_management_reachability_alone_does_not_qualify_a_gpu(self):
        self.peers[SIBLING]["gpu"] = None
        code, report = self.plan(PILOT, SIBLING)
        self.assertEqual(code, 1, report)
        self.assertRegex(report, r"(?i)(GPU|GB10)")

    def test_unknown_carrier_is_not_negative_evidence(self):
        self.peers[SIBLING]["interfaces"] = None
        _, report = self.plan(PILOT, SIBLING)
        self.assertRegex(report, r"(?im)^Link: unknown\b")
        self.assertRegex(report, r"(?im)^Next: .*\b(incomplete|ambiguous|asymmetric|unknown)\b")

    def test_adding_a_sibling_checks_both_endpoints_in_either_argument_order(self):
        self.peers[PILOT]["interfaces"][0]["carrier"] = True
        code, report = self.plan(PILOT)
        self.assertEqual(code, 0, report)
        self.assertIn("Standalone: inspected", report)

        # Only the original Spark sees carrier. Neither argument can decide link status alone.
        for targets in ((PILOT, SIBLING), (SIBLING, PILOT)):
            with self.subTest(targets=targets):
                code, report = self.plan(*targets)
                self.assertEqual(code, 0, report)
                self.assertRegex(report, r"(?im)^Link: unknown\b")

    def test_invisible_interfaces_on_both_hosts_do_not_prove_a_disconnection(self):
        for peer in self.peers.values():
            peer["interfaces"] = []
        _, report = self.plan(PILOT, SIBLING)
        self.assertRegex(report, r"(?im)^Link: unknown\b")

    def test_virtual_carrier_on_shared_connectx_parent_cannot_qualify_the_cable(self):
        pci = self.work / "pci-parent"
        pci.mkdir()
        (pci / "vendor").write_text("0x15b3\n")
        (pci / "device").write_text("0x1021\n")
        sysnet = self.work / "sys/class/net"
        sysnet.mkdir(parents=True)
        devices = [
            ("fabric0", "p0", "0"),                  # Renamed physical port.
            ("representor0", "pf0sf1", "1"),         # SF representor on the same parent.
            ("enp1s0f0np0", "p0pf0vf2", "1"),       # Factory name cannot override a VF label.
            ("enP2p1s0f1np1", None, "0"),           # Factory fallback when the label is absent.
        ]
        for name, port_label, carrier in devices:
            device = sysnet / name
            device.mkdir()
            (device / "device").symlink_to(pci, target_is_directory=True)
            (device / "type").write_text("1\n")
            (device / "carrier").write_text(carrier)
            if port_label is not None:
                (device / "phys_port_name").write_text(port_label)

        def fixture_path(value):
            path = Path(value)
            if self.work in path.parents:
                return path
            return self.work / path.relative_to("/")

        network = runpy.run_path(str(REPO / "lib" / "inspect_spark.py"))["network"]
        with patch.dict(network.__globals__, Path=fixture_path):
            ports, _ = network()
        self.assertEqual({p["name"]: p["carrier"] for p in ports},
                         {"fabric0": False, "enP2p1s0f1np1": False})
        for peer in self.peers.values():
            peer["interfaces"] = ports
        code, report = self.plan(PILOT, SIBLING)
        self.assertEqual(code, 0, report)
        self.assertRegex(report, r"(?im)^Link: disconnected\b")

    def test_carrier_on_both_ports_does_not_verify_the_peer_or_fabric(self):
        for peer in self.peers.values():
            port = peer["interfaces"][0]
            port.update(carrier=True, speed_mbps=200000)
        code, report = self.plan(PILOT, SIBLING)
        self.assertEqual(code, 0, report)
        self.assertRegex(report, r"(?im)^Link: connected-unverified\b")
        self.assertRegex(report, r"(?i)RDMA.*NCCL.*unverified")


if __name__ == "__main__":
    unittest.main()
