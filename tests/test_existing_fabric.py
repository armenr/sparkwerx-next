"""Acceptance of the no-network-write profile requires a fresh successful GPU job."""

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
import json
import os
import runpy
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

from lib.fabric_profile import evidence_path, prior_evidence, record_qualification


ROOT = Path(__file__).resolve().parents[1]
HANDLE = runpy.run_path(str(ROOT / "sparkwerx"))["handle_pair"]
PEERS = ["ada@lab-one.test", "sam@lab-two.test"]


def nodes():
    base = {
        "issues": [], "kernel": "vendor-kernel", "dgx_release": "7.6.0",
        "interfaces": [
            {"qsfp_port": 0, "pci_bdf": f"{domain}:01:00.0", "name": f"fab{i}",
             "roce": f"roce{i}", "carrier": True, "mtu": 1500, "ipv4": [], "speed_mbps": 200000}
            for i, domain in enumerate(("0000", "0002"))
        ],
        "fabric_config": {"reason": "effective Netplan unavailable"},
    }
    return [dict(deepcopy(base), peer=peer, gpu_digest=str(i)*64, boot_digest=str(3+i)*64)
            for i, peer in enumerate(PEERS, 1)]


class ExistingFabricTests(unittest.TestCase):
    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.enter_or_clean(patch.dict(os.environ, XDG_STATE_HOME=state.name))
        self.nodes = nodes()
        self.rows = [node["interfaces"] for node in self.nodes]
        self.gids = {peer: str(index) * 64 for index, peer in enumerate(PEERS)}
        self.survey = Mock(side_effect=lambda peers, _paths, _selections: [self.gids[peer] for peer in peers])
        self.results = [
            {"rank": index, "gpu": n["gpu_digest"], "verified_elements": 10, "bytes": 40, "iterations": 2,
             "transport": "NET/IB", "roce_tx_rx_bytes": {"roce0": [64, 64], "roce1": [64, 64]},
             "nccl_version": 123, "seconds": 0.1, "roce_version": 1, "gid_index": index,
             "gid_fingerprint": self.gids[n["peer"]]}
            for index, n in enumerate(self.nodes)
        ]
        self.configure = Mock(return_value=0)
        self.inspect_environment = Mock(return_value=("no-change", "a" * 64))
        self.qualify = Mock(side_effect=self.success)
        self.enter_or_clean(patch.dict(sys.modules, {
            "lib.standalone": types.SimpleNamespace(configure=self.configure,
                                                   inspect_environment=self.inspect_environment),
            "lib.qualify": types.SimpleNamespace(qualify=self.qualify, survey_gid_fingerprints=self.survey),
        }))

    def enter_or_clean(self, context):
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def success(self, peers, endpoints, on_success=None):
        self.assertEqual(peers, PEERS)
        self.assertEqual(endpoints, self.rows)
        if on_success:
            on_success(self.results)
        return 0

    def invoke(self, action, existing=True):
        with redirect_stdout(StringIO()) as output:
            code = HANDLE(PEERS, self.nodes, 0, action, b"", False, existing)
        return code, output.getvalue()

    def test_adoption_records_only_after_success_and_reboot_invalidates(self):
        code, report = self.invoke("plan")
        self.assertEqual(code, 0)
        self.assertIn("record for this boot and setup: absent", report)
        self.assertEqual(self.qualify.call_count, 0)
        self.survey.assert_not_called()
        self.assertEqual(self.inspect_environment.call_count, 2)
        self.configure.assert_not_called()
        self.assertEqual(self.invoke("apply")[0], 0)
        self.assertTrue(prior_evidence(self.nodes, self.rows, 0))
        self.assertTrue(prior_evidence(self.nodes[::-1], self.rows[::-1], 0))
        receipt = evidence_path(self.nodes, 0)
        self.assertEqual(receipt.stat().st_mode & 0o777, 0o600)
        self.assertIn("roce_tx_rx_bytes", receipt.read_text())
        ranks = json.loads(receipt.read_text())["ranks"]
        self.assertEqual([(rank["roce_version"], rank["gid_index"]) for rank in ranks], [(1, 0), (1, 1)])
        self.inspect_environment.return_value = ("no-change", "c" * 64)
        self.assertIn("record for this boot and setup: absent", self.invoke("plan")[1])
        self.inspect_environment.return_value = ("no-change", "a" * 64)
        self.invoke("plan")
        self.survey.reset_mock()
        self.nodes[0]["boot_digest"] = "e" * 64
        self.assertFalse(prior_evidence(self.nodes, self.rows, 0))
        self.survey.assert_not_called()

    def test_same_boot_gid_drift_and_unavailable_survey_invalidate_plan(self):
        self.assertEqual(self.invoke("apply")[0], 0)
        receipt = evidence_path(self.nodes, 0)
        original = receipt.read_bytes()
        self.assertIn("record for this boot and setup: present", self.invoke("plan")[1])
        self.gids[PEERS[1]] = "e" * 64
        for unavailable in (False, True):
            with self.subTest(unavailable=unavailable):
                if unavailable:
                    self.survey.side_effect = None
                    self.survey.return_value = None
                code, report = self.invoke("plan")
                self.assertEqual(code, 0)
                self.assertIn("Configuration plan: no-change", report)
                self.assertIn("record for this boot and setup: absent", report)
                reason = ("The live RoCE GID tables could not be verified" if unavailable
                          else "The eligible RoCE GIDs differ from the saved receipt on destination 2")
                self.assertIn(reason, report)
                self.assertNotIn(self.gids[PEERS[1]], report)
                self.assertEqual(receipt.read_bytes(), original)
        self.qualify.assert_called_once()

    def test_legacy_gid_receipt_needs_new_qualification(self):
        self.assertEqual(self.invoke("apply")[0], 0)
        receipt = evidence_path(self.nodes, 0)
        old = json.loads(receipt.read_text())
        del old["ranks"][0]["gid_fingerprint"]
        receipt.write_text(json.dumps(old))
        self.assertIn("record for this boot and setup: absent", self.invoke("plan")[1])
        self.survey.assert_not_called()

    def test_failed_qualification_never_writes_a_receipt(self):
        self.qualify.side_effect = None
        self.qualify.return_value = 1
        self.assertEqual(self.invoke("apply")[0], 1)
        self.assertFalse(evidence_path(self.nodes, 0).exists())

    def test_protocol_evidence_must_match_the_address_mode(self):
        dest = evidence_path(self.nodes, 0)
        self.results[1]["roce_version"] = 2
        with self.assertRaises(ValueError):
            record_qualification(self.nodes, self.rows, 0, self.results)
        self.assertFalse(dest.exists())
        self.results[0]["roce_version"] = 2
        self.results[0]["gid_index"] = True
        with self.assertRaises(ValueError):
            record_qualification(self.nodes, self.rows, 0, self.results)
        for paths, rank in zip(self.rows, self.results):
            for path in paths:
                path["ipv4"] = ["192.0.2.11/24"]
            rank["gid_index"] = None
        record_qualification(self.nodes, self.rows, 0, self.results)
        self.assertTrue(prior_evidence(self.nodes, self.rows, 0))
        incomplete = json.loads(dest.read_text())
        del incomplete["ranks"][0]["gid_index"]
        dest.write_text(json.dumps(incomplete))
        self.assertFalse(prior_evidence(self.nodes, self.rows, 0))

    def test_unnumbered_qualify_runs_without_persistent_inventory(self):
        self.assertEqual(self.invoke("qualify")[0], 0)
        self.qualify.assert_called_once()
        self.configure.assert_not_called()
        self.assertFalse(evidence_path(self.nodes, 0).exists())

    def test_pending_environment_means_combined_changes_even_with_existing_profile(self):
        self.inspect_environment.side_effect = [("changes", None), ("no-change", "a" * 64)]
        code, report = self.invoke("plan")
        self.assertEqual(code, 0)
        self.assertIn("Fabric plan: no-change", report)
        self.assertIn("Configuration plan: changes", report)
        self.assertIn("record for this boot and setup: absent", report)

    def test_qualify_holds_if_either_environment_needs_repair(self):
        self.inspect_environment.side_effect = [("no-change", "a" * 64), ("changes", None)]
        self.assertEqual(self.invoke("qualify")[0], 1)
        self.qualify.assert_not_called()

    def test_ambiguous_port_does_not_provision_or_qualify(self):
        self.nodes[0]["interfaces"].pop()
        code, report = self.invoke("apply")
        self.assertEqual(code, 1)
        self.assertIn("Link: unknown", report)
        self.configure.assert_not_called()
        self.qualify.assert_not_called()
