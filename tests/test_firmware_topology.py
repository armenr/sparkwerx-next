"""Exercise the firmware owner permission against the wizard and rolling-report ABI."""

from argparse import ArgumentParser
from contextlib import contextmanager, redirect_stdout
from copy import deepcopy
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from lib import firmware_topology as topology


OWNER = ("one", "two", "three")
DNS = tuple(n + ".example.test" for n in OWNER)
GPU = tuple(str(i) * 64 for i in (1, 2, 3))
NODE = tuple(topology.digest(name) for name in DNS)
CLUSTER = "c3ad0e2b-0feb-4666-b209-71d94bb9bb37"


class Host:
    def __init__(self, fixture, rank):
        self.fixture, self.rank = fixture, rank
        self.state = {"schema": 1}
        self.locked = False
        self.writes = 0

    @contextmanager
    def lock(self):
        assert not self.locked
        self.locked = True
        try:
            yield
        finally:
            self.locked = False

    def load(self):
        return deepcopy(self.state)

    def save(self, value):
        assert self.locked
        self.state = deepcopy(value)
        self.writes += 1

    def remote(self, peer, owner):
        rank = OWNER.index(peer.split("@")[0])
        assert peer == self.fixture.login(rank)
        assert owner == OWNER[self.rank]
        self.fixture.contacts.append(rank)
        if rank in self.fixture.unreachable:
            raise ValueError("peer unreachable")
        return self.fixture.hosts[rank].load()


class TopologyTest(unittest.TestCase):
    def setUp(self):
        self.hosts = [Host(self, i) for i in range(3)]
        self.policies, self.contacts, self.canonical = {}, [], []
        self.nodes = list(NODE)
        self.peer_gpus = list(GPU)
        self.unreachable = set()
        self.uid = [2000, 2001, 2002]
        self.other = [1, 0, 0]
        self.roles = ["first", "join", "join"]
        self.facts = [self.pair(i) for i in range(3)]
        self.parser = ArgumentParser()
        topology.add_arguments(self.parser.add_subparsers())
        for name, replacement in (
            ("protected_package", Mock(return_value=Path("/immutable"))),
            ("sys", SimpleNamespace(flags=SimpleNamespace(isolated=True))),
            ("ordinary_account", lambda name: SimpleNamespace(pw_uid=self.uid[OWNER.index(name)])),
            ("observe", self.observe),
            ("policies_present", lambda: any(rank == self.rank for rank, _ in self.policies)),
            ("load_policy", lambda gen: deepcopy(self.policies[(self.rank, gen)])),
            ("save_policy", lambda rec: self.policies.__setitem__((self.rank, rec["generation"]), deepcopy(rec))),
        ):
            patcher = patch.object(topology, name, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.rank = 0

    @staticmethod
    def login(rank):
        return OWNER[rank] + "@" + DNS[rank]

    def pair(self, rank):
        other = self.other[rank]
        return dict(mode="pair", local_gpu=GPU[rank], role=self.roles[rank], peer_gpu=GPU[other],
                    cluster=CLUSTER, port=0, destination=self.login(other))

    def observe(self, host, owner, peer, operation):
        rank = host.rank
        self.assertEqual(OWNER[rank], owner)
        if operation == "network":
            net = dict(local_node=self.nodes[rank], local_dns=DNS[rank], local_gpu=GPU[rank])
            if peer:
                other = OWNER.index(peer.split("@")[0])
                self.assertEqual(peer, self.login(other))
                net["peer_node"] = self.nodes[other]
            return net
        if operation == "peer-gpu":
            return {"gpu": self.peer_gpus[OWNER.index(peer.split("@")[0])]}
        self.canonical.append(peer)
        return self.facts[rank]

    def command(self, rank, action="allow", peer=True, ready=False):
        self.rank = rank
        args = ["access", action]
        if action != "hold":
            args.extend(["--owner", OWNER[rank]])
            if peer:
                args.extend(["--peer", self.login(self.other[rank])])
            if ready:
                args.append("--recovery-ready")
        with redirect_stdout(io.StringIO()):
            return topology.dispatch(self.parser.parse_args(args), self.hosts[rank])

    def scope(self, rank):
        self.rank = rank
        try:
            return topology.current(self.hosts[rank])
        except topology.ERRORS:
            return None

    def test_pair_generation_and_scope_from_both_canonical_observations(self):
        self.command(0, "plan")
        self.assertEqual(self.hosts[0].writes, 0)
        self.assertIsNone(self.scope(0))
        self.command(0)
        self.command(1, ready=True)
        first, second = self.scope(0), self.scope(1)
        self.assertEqual(first["generation"], second["generation"])
        self.assertEqual(first["member_id"], second["peer_id"])
        self.assertEqual(first["coordinator_id"], GPU[0])
        self.assertEqual(second["coordinator_id"], GPU[0])
        self.assertFalse(first["recovery_ready"])
        self.assertTrue(second["recovery_ready"])
        self.command(1, ready=True)
        self.assertEqual(self.hosts[1].writes, 2)

    def test_boot_or_receipt_drift_departs_replacement_and_port_drift(self):
        self.command(0, ready=True)
        original = self.facts[0]
        for changes in ({"mode": "unknown"}, {"peer_gpu": GPU[2]}, {"port": 1},
                        {"role": "join"}, {"local_gpu": GPU[2]}, {"cluster": CLUSTER[::-1]}):
            self.facts[0] = dict(original, **changes)
            self.assertIsNone(self.scope(0), changes)
        self.facts[0] = original
        self.nodes[1] = NODE[2]
        self.canonical.clear()
        self.assertIsNone(self.scope(0))
        self.assertEqual(self.canonical, [])
        self.nodes[1] = NODE[1]
        self.uid[0] += 1
        self.assertIsNone(self.scope(0))
        with self.assertRaisesRegex(ValueError, "old firmware allowance"):
            self.command(0, ready=True)
        self.facts[0]["destination"] = "user@unapproved.example.test"
        self.uid[0] -= 1
        self.assertIsNone(self.scope(0))
        self.assertNotIn("user@unapproved.example.test", self.canonical)

    def test_unbound_first_and_pending_join_cannot_receive_standalone_access(self):
        for role in ("first", "join"):
            self.facts[0] = dict(mode=role, role=role, local_gpu=GPU[0], peer_gpu=None, destination=None)
            with self.assertRaises(ValueError):
                self.command(0, peer=False)
            self.assertIsNone(self.scope(0))
        self.facts[0].update(mode="standalone", role="standalone")
        self.command(0, peer=False)
        self.assertEqual(self.scope(0)["mode"], "standalone")
        self.assertEqual(self.contacts, [])
        self.facts[0] = self.pair(0)
        self.assertIsNone(self.scope(0))
        with self.assertRaisesRegex(ValueError, "hold"):
            self.command(0)
        self.command(0, "hold")
        self.command(0)
        self.assertEqual(self.scope(0)["mode"], "pair")

    def test_outstanding_grants_even_expired_and_unreconciled_receipts_block_changes(self):
        self.command(0)
        self.command(1)
        for rank in (0, 1):
            report = self.hosts[rank].state
            for key, val in (("grant", {"expires": 1}), ("receipt", {"phase": "applying"}),
                             ("receipt", {"phase": "verification-pending"}), ("receipt", {"phase": "unknown"}),
                             ("receipt", {"phase": "staged"}), ("receipt", {})):
                report[key] = val
                before = deepcopy(self.hosts[0].state)
                with self.assertRaisesRegex(ValueError, "outstanding"):
                    self.command(0, "hold")
                self.assertEqual(self.hosts[0].state, before)
                report.pop(key)
        self.hosts[1].state["receipt"] = {"phase": "verified"}
        self.command(0, "hold")
        self.assertIsNone(self.scope(0))

    def test_replacement_needs_quiescence_on_original_members_and_new_sibling(self):
        self.command(0)
        self.command(1)
        with self.assertRaisesRegex(ValueError, "original coordinator first"):
            self.command(1, "hold")
        self.command(0, "hold")
        self.other[0] = 2
        self.facts[0] = self.pair(0)
        with self.assertRaisesRegex(ValueError, "original coordinator first"):
            self.command(0)
        self.command(1, "hold")
        self.peer_gpus[1] = GPU[2]
        with self.assertRaisesRegex(ValueError, "physical identity changed"):
            self.command(0)
        self.peer_gpus[1] = GPU[1]
        self.unreachable.add(1)
        with self.assertRaisesRegex(ValueError, "unreachable"):
            self.command(0)
        self.unreachable.clear()
        self.hosts[2].state["grant"] = {"expires": 1}
        with self.assertRaisesRegex(ValueError, "outstanding"):
            self.command(0)
        self.hosts[2].state.pop("grant")
        self.command(0)
        self.command(2)
        self.assertEqual(self.scope(0)["peer_id"], GPU[2])
        self.assertEqual(self.scope(0)["generation"], self.scope(2)["generation"])
        self.assertIsNone(self.scope(1))

    def test_second_member_can_move_after_old_coordinator_published_retirement(self):
        self.command(0)
        self.command(1)
        self.command(0, "hold")
        self.command(1, "hold")
        for rank in (0, 1):
            self.facts[rank] = dict(mode="standalone", role="standalone", local_gpu=GPU[rank])
            self.command(rank, peer=False)
            self.assertEqual(self.scope(rank)["mode"], "standalone")

    def test_missing_journal_and_interrupted_first_permission(self):
        with patch.object(topology, "save_policy", side_effect=OSError("interrupted write")):
            with self.assertRaises(OSError):
                self.command(0)
        self.assertTrue(self.hosts[0].state["permission"]["held"])
        self.assertIsNone(self.scope(0))
        self.command(0)
        self.assertIsNotNone(self.scope(0))
        self.hosts[0].state = {"schema": 1}
        self.assertIsNone(self.scope(0))
        with self.assertRaisesRegex(ValueError, "lost its allowance"):
            self.command(0)
        self.assertNotIn("permission", self.hosts[0].state)

    def test_mutable_checkout_cannot_launch_the_observer(self):
        original = protected_test_package
        with self.assertRaisesRegex(ValueError, "immutable"):
            original()


protected_test_package = topology.protected_package


if __name__ == "__main__":
    unittest.main()
