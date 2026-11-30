"""Prove per-account role ownership, crash recovery and the shipped remote worker."""

import concurrent.futures
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid

from lib import setup_state as state
from lib import transport
from lib.fabric_profile import evidence_path, member_evidence_path
from lib.inspect_spark import private_digest


GPU = "a" * 64
PARTNER = "b" * 64
OTHER = "c" * 64
CLUSTER = str(uuid.UUID(int=111))
PEER = "spark@first.test.invalid"


def evidence(gpu=GPU, partner=PARTNER, marker="first"):
    receipt = {"ranks": [{"gpu": gpu}, {"gpu": partner}], "fingerprint": "1" * 64, "marker": marker}
    return state.receipt_digest(receipt), receipt


class SetupStateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.xdg = self.root / "state"
        self.env = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.xdg)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def prepare(self, role="first"):
        peer = PEER if role == "join" else None
        state.save_intent(GPU, role, CLUSTER, peer=peer)
        return state.mark_ready(GPU, CLUSTER)

    def accept(self, partner=PARTNER, marker="first", **opts):
        proof, receipt = evidence(partner=partner, marker=marker)
        return state.accept_pair(GPU, CLUSTER, partner, 0, proof, receipt, **opts)

    def test_readonly_first_use_then_idempotent_first(self):
        self.assertIsNone(state.read())
        self.assertFalse(self.xdg.exists())
        first = state.save_intent(GPU, "first", name="Workshop", port=1)
        self.assertEqual(uuid.UUID(first["cluster"]).version, 4)
        with patch.object(state, "_store", side_effect=AssertionError("unexpected state mutation")):
            self.assertEqual(state.save_intent(GPU, "first"), first)
        self.assertEqual((self.xdg / "sparkwerx/setup.json").stat().st_mode & 0o777, 0o600)
        self.assertFalse(first["ready"])
        self.assertTrue(state.mark_ready(GPU, first["cluster"])["ready"])

    def test_preview_generates_no_state_and_apply_cannot_clobber_competing_uuid(self):
        proposed = state.propose_intent(None, GPU, "first", name="Lab")
        other = state.propose_intent(None, GPU, "first", name="Lab")
        self.assertNotEqual(proposed["cluster"], other["cluster"])
        self.assertFalse(self.xdg.exists())
        saved = state.save_intent(GPU, "first", cluster=proposed["cluster"], name="Lab")
        self.assertEqual(proposed, saved)
        with self.assertRaisesRegex(ValueError, "cluster conflicts"):
            state.save_intent(GPU, "first", cluster=other["cluster"], name="Lab")
        verified = state.mark_ready(GPU, saved["cluster"], boot=GPU, environment=OTHER)
        self.assertEqual((verified["boot"], verified["environment"]), (GPU, OTHER))
        self.assertEqual(verified, state.read())

    def test_promote_standalone_resets_baseline_and_pins_first(self):
        state.save_intent(GPU, "standalone")
        state.mark_ready(GPU, None)
        binding = state.save_intent(GPU, "join", CLUSTER, "Lab", PEER, 0, expected_first=PARTNER)
        self.assertFalse(binding["ready"])
        self.assertEqual(binding["expected_first"], PARTNER)
        for fields in ({"gpu": OTHER}, {"cluster": str(uuid.UUID(int=222))}, {"port": 1},
                       {"peer": "bad@different.test.invalid"}, {"expected_first": OTHER}, {"role": "first"}):
            args = dict(gpu=GPU, role="join", cluster=CLUSTER)
            args.update(fields)
            with self.assertRaises(ValueError):
                state.save_intent(**args)
        self.assertEqual(state.read(), binding)
        state.mark_ready(GPU, CLUSTER)
        with self.assertRaises(ValueError):
            self.accept(OTHER)

    def test_first_after_recovery_can_reuse_uuid_and_join_recognizes_gpu(self):
        self.prepare("join")
        joined = self.accept()
        with patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "factory-recovered")}):
            state.save_intent(PARTNER, "first", cluster=joined["cluster"])
            state.mark_ready(PARTNER, CLUSTER)
            proof, receipt = evidence()
            first = state.accept_pair(PARTNER, CLUSTER, GPU, 0, proof, receipt)
        self.assertEqual(first["partner"], GPU)
        self.assertEqual(state.read()["partner"], PARTNER)
        self.assertEqual(first["proof"], joined["proof"])

    def test_unbound_login_swap_refused_and_recovered_first_login_published_with_proof(self):
        original = self.prepare("join")
        recovered = "newuser@restored-first.test.invalid"
        with self.assertRaisesRegex(ValueError, "previously pinned"):
            self.accept(first_login=recovered)
        self.assertEqual(state.read(), original)
        self.accept(first_login=PEER)
        for partner, locator in ((PARTNER, "not a login"), (OTHER, recovered)):
            snapshot = state.read()
            with self.assertRaises(ValueError):
                self.accept(partner=partner, first_login=locator)
            self.assertEqual(state.read(), snapshot)
        store = state._store
        def lose_acknowledgement(path, value):
            store(path, value)
            if "_accepting" in value:
                raise OSError("lost acknowledgement before proof publication")
        with patch.object(state, "_store", lose_acknowledgement), self.assertRaises(OSError):
            self.accept(marker="recovered", first_login=recovered)
        self.assertEqual((state.read()["peer"], state.read()["proof"]), (PEER, None))
        accepted = self.accept(marker="recovered")
        self.assertEqual((accepted["peer"], accepted["partner"]), (recovered, PARTNER))
        with patch.object(state, "_store", side_effect=AssertionError("unexpected state mutation")):
            self.assertEqual(self.accept(marker="recovered", first_login=recovered), accepted)
        with self.assertRaisesRegex(ValueError, "peer conflicts"):
            state.save_intent(GPU, "join", CLUSTER, peer=PEER)

    def test_first_role_rejects_a_first_login_override(self):
        previous = self.prepare()
        with self.assertRaisesRegex(ValueError, "Invalid first-node login"):
            self.accept(first_login=PEER)
        self.assertEqual(state.read(), previous)

    def test_refuse_unready_alternate_role_forged_receipt_and_wrong_port(self):
        state.save_intent(GPU, "first", CLUSTER)
        with self.assertRaises(ValueError):
            self.accept()
        self.prepare()
        proof, receipt = evidence()
        for args in [(GPU, CLUSTER, OTHER, 0, proof, receipt), (GPU, CLUSTER, PARTNER, 1, proof, receipt),
                     (GPU, CLUSTER, PARTNER, 0, "0"*64, receipt)]:
            with self.assertRaises(ValueError):
                state.accept_pair(*args)
        with self.assertRaises(ValueError):
            self.accept(role="join")
        self.assertIsNone(state.read()["partner"])

    def test_crash_after_reservation_and_after_evidence_write(self):
        for fail_after in (1, 2):
            with self.subTest(fail_after=fail_after), patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / str(fail_after))}):
                self.prepare()
                store, calls = state._store, []
                def interrupted(path, value):
                    store(path, value)
                    calls.append(path)
                    if len(calls) == fail_after:
                        raise OSError("lost connection")
                with patch.object(state, "_store", interrupted), self.assertRaises(OSError):
                    self.accept(boot=GPU, environment=OTHER)
                reserved = state.read()
                self.assertEqual(reserved["partner"], PARTNER)
                self.assertIsNone(reserved["proof"])
                with self.assertRaises(ValueError):
                    self.accept(OTHER)
                accepted = self.accept()
                proof, receipt = evidence()
                path = member_evidence_path([{"gpu_digest": GPU}, {"gpu_digest": PARTNER}], 0)
                self.assertEqual(json.loads(path.read_bytes()), receipt)
                self.assertEqual(accepted["proof"], proof)
                self.assertEqual((accepted["boot"], accepted["environment"]), (GPU, OTHER))
                with patch.object(state, "_store", side_effect=AssertionError("unexpected state mutation")):
                    self.assertEqual(self.accept(expected_proof=None), accepted)

    def test_competing_partners_have_only_one_winner_and_refresh_uses_cas(self):
        self.prepare()
        barrier = threading.Barrier(2)
        def compete(partner):
            barrier.wait()
            try:
                return self.accept(partner)
            except ValueError:
                return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(compete, (PARTNER, OTHER)))
        winners = [r for r in results if r is not None]
        self.assertEqual(len(winners), 1)
        winner = winners[0]
        second = self.accept(winner["partner"], "second", expected_proof=winner["proof"])
        with self.assertRaisesRegex(ValueError, "proof changed"):
            self.accept(winner["partner"], "late", expected_proof=winner["proof"])
        self.assertEqual(state.read()["proof"], second["proof"])

    def test_accept_retry_replaces_python_equal_receipt_with_wrong_digest(self):
        self.prepare()
        self.accept(marker=1)
        proof, receipt = evidence(marker=1)
        path = member_evidence_path([{"gpu_digest": GPU}, {"gpu_digest": PARTNER}], 0)
        path.write_text(json.dumps(dict(receipt, marker=True)))
        self.assertIsNone(state._accepted_receipt(GPU, CLUSTER, PARTNER, 0))
        self.assertEqual(self.accept(marker=1, expected_proof=proof)["proof"], proof)
        self.assertEqual(state.receipt_digest(json.loads(path.read_bytes())), proof)

    def test_streamed_worker_checks_actual_gpu_and_never_enrolls(self):
        device = str(uuid.UUID(int=42))
        gpu = private_digest("gpu", device)
        fake = self.root / "nvidia-smi"
        fake.write_text(f"#!/bin/sh\necho 'NVIDIA GB10, GPU-{device}'\n")
        fake.chmod(0o700)
        with patch.dict(os.environ, {"PATH": str(self.root) + os.pathsep + os.environ["PATH"]}), \
                patch.object(transport, "FACTORY_PYTHON", sys.executable):
            self.assertIsNone(state.request(transport.LOCAL, "read"))
            self.assertFalse(self.xdg.exists())
            with self.assertRaisesRegex(ValueError, "GPU identity changed"):
                state.request(transport.LOCAL, "read", gpu=OTHER)
            with self.assertRaisesRegex(ValueError, "Unsupported"):
                state.request(transport.LOCAL, "save_intent", gpu=gpu, role="join")
            state.save_intent(gpu, "join", CLUSTER, peer=PEER, expected_first=PARTNER)
            state.mark_ready(gpu, CLUSTER)
            proof, receipt = evidence(gpu=gpu)
            final = state.request(transport.LOCAL, "accept", gpu=gpu, role="join", cluster=CLUSTER,
                                  partner=PARTNER, port=0, proof=proof, receipt=receipt,
                                  first_login="restored@first.test.invalid")
            self.assertEqual(final["peer"], "restored@first.test.invalid")
            self.assertEqual(final["proof"], proof)
            self.assertEqual(final, state.request(transport.LOCAL, "read", gpu=gpu))
            params = dict(gpu=gpu, cluster=CLUSTER, partner=PARTNER, port=0)
            self.assertEqual(state.request(transport.LOCAL, "receipt", **params), receipt)
            nodes = [{"gpu_digest": gpu}, {"gpu_digest": PARTNER}]
            operator = evidence_path(nodes, 0)
            operator.parent.mkdir()
            operator.write_text(json.dumps(dict(receipt, marker="operator qualification")))
            self.assertEqual(state.request(transport.LOCAL, "receipt", **params), receipt)
            path = member_evidence_path(nodes, 0)
            path.write_text(json.dumps(dict(receipt, marker="unaccepted member receipt")))
            self.assertIsNone(state.request(transport.LOCAL, "receipt", **params))
            self.assertEqual(json.loads(operator.read_bytes())["marker"], "operator qualification")
            self.assertIsNone(state.request(transport.LOCAL, "receipt", **dict(params, partner=OTHER)))

    def test_begin_apply_keeps_member_and_proof_but_clears_local_verification(self):
        self.prepare()
        accepted = self.accept()
        state.mark_ready(GPU, CLUSTER, boot=OTHER, environment=PARTNER)
        started = state.begin_apply(GPU, CLUSTER)
        self.assertEqual((started["ready"], started["boot"], started["environment"]), (False, None, None))
        self.assertEqual((started["partner"], started["proof"]), (accepted["partner"], accepted["proof"]))
        with self.assertRaisesRegex(ValueError, "unready"):
            self.accept()
        self.assertTrue(state.mark_ready(GPU, CLUSTER, GPU, PARTNER)["ready"])

    def test_existing_full_receipts_load_without_writes_and_scope_clears_on_failure(self):
        self.prepare()
        path = self.xdg / "sparkwerx/setup.json"
        raw = json.loads(path.read_text())
        del raw["ready_scope"]
        path.write_text(json.dumps(raw))
        self.assertEqual(state.read()["ready_scope"], "full")
        self.assertEqual(json.loads(path.read_text()), raw)
        state.begin_apply(GPU, CLUSTER)
        self.assertIsNone(state.read()["ready_scope"])
        ready = state.mark_ready(GPU, CLUSTER, GPU, OTHER, scope="cluster-only")
        self.assertEqual(ready["ready_scope"], "cluster-only")
        with self.assertRaisesRegex(ValueError, "scope"):
            state.mark_ready(GPU, CLUSTER, GPU, OTHER, scope="other")
        self.assertEqual(state.read(), ready)

    def test_long_running_apply_lock_refuses_concurrent_runs_and_checks_mode(self):
        with state.local_apply_lock():
            with self.assertRaisesRegex(RuntimeError, "Retry"), state.local_apply_lock():
                self.fail("competing apply acquired the same lock")
            self.prepare()  # Per-operation updates use a separate lock.
        with state.local_apply_lock():
            lock = self.xdg / "sparkwerx/setup-apply.lock"
            self.assertEqual(lock.stat().st_mode & 0o777, 0o600)
        lock.chmod(0o640)
        with self.assertRaisesRegex(ValueError, "Unsafe setup lock"), state.local_apply_lock():
            self.fail("unsafe file permissions")

    def test_requalification_refreshes_boot_and_environment_only_from_ready_role(self):
        self.prepare()
        state.mark_ready(GPU, CLUSTER, boot=GPU, environment=PARTNER)
        accepted = self.accept(boot=OTHER, environment=GPU)
        self.assertEqual((accepted["boot"], accepted["environment"]), (OTHER, GPU))
        self.assertEqual(accepted["ready_scope"], "cluster-only")
        self.assertEqual(state.read(), accepted)
        with self.assertRaisesRegex(ValueError, "both"):
            self.accept(boot=GPU)
        state.begin_apply(GPU, CLUSTER)
        with self.assertRaisesRegex(ValueError, "unready"):
            self.accept(boot=GPU, environment=GPU)

    def test_denied_remote_accept_does_not_create_state_directory(self):
        proof, receipt = evidence()
        with self.assertRaisesRegex(ValueError, "unready"):
            state.accept_pair(GPU, CLUSTER, PARTNER, 0, proof, receipt)
        self.assertFalse(self.xdg.exists())

    def test_corrupt_record_refuses_reenrollment(self):
        state.save_intent(GPU, "first", CLUSTER)
        path = self.xdg / "sparkwerx" / "setup.json"
        path.write_text("null")
        with self.assertRaisesRegex(ValueError, "Unreadable"):
            state.save_intent(GPU, "standalone")
        self.assertEqual(path.read_text(), "null")
