import contextlib
import copy
import io
import json
import os
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from firmware import cli
from firmware.host import Host, PATH, verified_scope
from firmware.provider import ProviderError
from firmware.updates import Updates


class PeerReaderTests(unittest.TestCase):
    def test_standalone_recovery_uses_the_packaged_operator_as_the_owner(self):
        host = Host()
        operator = "/nix/store/test-sparkwerx/bin/sparkwerx"
        scope = {"mode": "standalone", "local_account": "reader"}
        for status in (0, 1):
            with (self.subTest(status=status),
                  patch.dict(sys.modules, {"firmware.package_paths": SimpleNamespace(QUALIFIER=operator)}),
                  patch.object(host, "user_command", return_value=subprocess.CompletedProcess([], status)) as launch):
                self.assertEqual(host.qualify(scope), status == 0)
                launch.assert_called_once_with([operator, "qualify", "local"], "reader", 300)

    def test_effective_root_always_drops_to_the_verified_account(self):
        owner = SimpleNamespace(pw_uid=1001, pw_gid=1002, pw_name="reader", pw_dir="/fixture")
        with (patch("firmware.host.os.getuid", return_value=1001),
              patch("firmware.host.os.geteuid", return_value=0),
              patch("firmware.host.pwd.getpwnam", return_value=owner),
              patch("firmware.host.os.getgrouplist", return_value=[1002]),
              patch("firmware.host.subprocess.run") as launch):
            Host().user_command(["/usr/bin/true"], "reader", 5)
        options = launch.call_args.kwargs
        self.assertEqual((options["user"], options["group"], options["extra_groups"]), (1001, 1002, [1002]))
        self.assertEqual(options["env"]["PATH"], PATH)

    def test_privileged_reader_uses_only_the_managed_and_system_directories(self):
        ambient = Mock(return_value="/untrusted/bin/tailscale")
        locator = SimpleNamespace(tailscale_cli=ambient)
        host = Host()
        response = subprocess.CompletedProcess([], 0, '{"schema": 1}', "")
        with (patch.dict(sys.modules, {"lib.tailscale_cli": locator}),
              patch.dict(os.environ, {"PATH": "/untrusted/bin"}),
              patch("firmware.host.os.geteuid", return_value=0),
              patch("firmware.host.shutil.which", side_effect=["/usr/bin/tailscale", None]) as fixed,
              patch.object(host, "user_command", return_value=response) as launch):
            self.assertEqual(host.remote("reader@peer", "reader"), {"schema": 1})
            with self.assertRaisesRegex(ValueError, "Tailscale CLI is unavailable"):
                host.remote("reader@peer", "reader")
        self.assertEqual(fixed.call_count, 2)
        for call in fixed.call_args_list:
            self.assertEqual(call.kwargs["path"], "/opt/sparkwerx-tailscale:" + PATH)
        launch.assert_called_once()
        self.assertEqual(launch.call_args.args[0][:3], ["/usr/bin/tailscale", "ssh", "reader@peer"])
        ambient.assert_not_called()


def report(name):
    return {"platform": "founders-edition", "provider": "ready", "power": "ac", "dashboard": "enabled",
            "state": "available", "reasons": [], "devices": [{
                "id": "a" * 40 if name == "one" else "b" * 40, "installed": "1.0", "target": "1.1",
                "component_id": "test-component", "remote_id": "lvfs", "checksums": ["a" * 64],
                "name": "Embedded controller", "activation": "none", "state": "available",
                "eligible": True, "automatic": True, "reasons": [],
            }]}


class Node:
    def __init__(self, name):
        self.name = name
        self.peer_node = None
        self.membership = {"mode": "standalone", "member_id": name, "generation": "fleet-1",
                           "local_account": "operator", "local_destination": "operator@" + name,
                           "recovery_ready": True}
        self.actual = report(name)
        self.document = {"schema": 1}
        self.time = 2_000_000_000
        self.boot_id = "first-boot"
        self.is_idle = self.healthy = self.reachable = True
        self.quals = []
        self.discoveries = 0
        self.locked = False

    def scope(self):
        return self.membership

    def now(self):
        return self.time

    def boot(self):
        return self.boot_id

    def remote(self, peer, owner):
        if not self.reachable:
            raise OSError("peer offline")
        assert owner == "operator" and peer == "operator@" + self.peer_node.name
        return self.peer_node.load()

    def qualify(self, scope):
        self.quals.append(scope["mode"])
        return self.healthy

    def idle(self, automatic):
        return self.is_idle

    def load(self):
        return copy.deepcopy(self.document)

    def save(self, state):
        assert self.locked
        self.document = copy.deepcopy(state)

    @contextlib.contextmanager
    def lock(self):
        assert not self.locked
        self.locked = True
        try:
            yield
        finally:
            self.locked = False

    def inspect(self, host, now=None):
        self.discoveries += 1
        return copy.deepcopy(self.actual)


class Factory:
    def __init__(self, host):
        self.host = host
        self.calls = []
        self.error = None
        self.metadata_error = False

    def probe(self):
        return {"apply_supported": True, "only_trusted": True, "idle": True}

    def refresh(self):
        if self.metadata_error:
            raise ProviderError("metadata refresh failed")
        return {"status": "fresh"}

    def apply(self, device, version, **details):
        assert self.host.load()["receipt"]["phase"] == "applying"
        self.calls.append((device, version, details))
        if self.error:
            raise self.error
        target = self.host.actual["devices"][0]
        target.update(installed=version, target=None, state="current", eligible=False, automatic=False)
        self.host.actual["state"] = "current"


class RollingTests(unittest.TestCase):
    def setUp(self):
        self.a, self.b = Node("one"), Node("two")
        self.pa, self.pb = Factory(self.a), Factory(self.b)
        self.first = Updates(self.a, self.pa, self.a.inspect)
        self.second = Updates(self.b, self.pb, self.b.inspect)
        self.on = True
        self.enterContext(patch("firmware.schedule.policy", return_value={"mode": "auto", "window": "00:00-01:00"}))
        self.enterContext(patch("firmware.schedule.in_window", side_effect=lambda policy: self.on))

    def pair(self):
        for node, peer in ((self.a, self.b), (self.b, self.a)):
            node.peer_node = peer
            node.membership.update(mode="pair", coordinator_id="one", peer_id=peer.name,
                                   peer_destination="operator@" + peer.name, port=0)
            node.document["permission"] = {"binding": "fleet-1", "member_id": node.name, "held": False}
        self.second.process("tick")

    def test_public_read_only_check_runs_before_membership_or_nix(self):
        self.a.membership = None
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.assertEqual(cli.main(["check", "--json"], host=self.a, provider=self.pa, inspect=self.a.inspect), 0)
        self.assertEqual(json.loads(stdout.getvalue())["state"], "available")
        self.assertEqual(self.a.document, {"schema": 1})

    def test_no_verified_scope_or_recovery_no_write(self):
        self.a.membership["recovery_ready"] = False
        self.first.process("tick")
        self.assertFalse(self.pa.calls)
        self.a.membership = None
        self.assertIn("discovery only", self.first.process("tick")["deferred"])
        self.assertFalse(self.pa.calls)
        self.assertIsNone(verified_scope({"mode": "standalone", "verified": False}))

    def test_exact_attended_selection_and_block_running_work(self):
        device = self.a.actual["devices"][0]["id"]
        with self.assertRaisesRegex(ValueError, "not currently eligible"):
            self.first.process("apply", device, "wrong")
        self.a.is_idle = False
        self.assertEqual(self.first.process("apply", device, "1.1")["receipt"]["phase"], "declined")
        self.assertFalse(self.pa.calls)
        self.a.is_idle = True
        self.assertEqual(self.first.process("apply", device, "1.1")["receipt"]["phase"], "verified")
        self.assertEqual(self.a.quals, ["standalone"])
        self.assertEqual(self.pa.calls[0][2]["checksums"], ["a" * 64])

    def test_staged_reboot_and_fresh_fabric_verification_before_sibling(self):
        self.a.actual["devices"][0]["activation"] = "reboot"
        self.pair()
        self.assertEqual(self.first.process("tick")["receipt"]["phase"], "staged")
        self.second.process("tick")
        self.assertFalse(self.pb.calls)
        self.a.boot_id = "user-rebooted"
        self.a.healthy = False
        self.assertEqual(self.first.process("tick")["receipt"]["phase"], "verification-pending")
        self.assertFalse(self.pb.calls)
        self.a.healthy = True
        self.first.process("tick")
        self.assertEqual(self.a.quals, ["pair", "pair"])
        self.assertEqual(self.a.document["grant"]["member_id"], "two")
        self.assertEqual(self.second.process("tick")["receipt"]["phase"], "verified")
        self.first.process("tick")
        self.assertIsNone(self.a.document["grant"])
        self.assertEqual((len(self.pa.calls), len(self.pb.calls)), (1, 1))

    def test_uncertain_provider_reply_retains_grant_on_outage_and_past_expiry(self):
        self.pa.error = ProviderError("lost daemon response", attempted=True)
        self.pair()
        self.assertEqual(self.first.process("tick")["receipt"]["phase"], "unknown")
        grant = self.a.document["grant"]
        self.a.time += 3600
        self.a.reachable = False
        self.first.process("tick")
        self.assertEqual(self.a.document["grant"], grant)
        self.second.process("tick")
        self.assertEqual((len(self.pa.calls), len(self.pb.calls)), (1, 0))

    def test_network_partition_or_nonreciprocal_membership_blocks_new_grant(self):
        self.pair()
        self.a.reachable = False
        self.first.process("tick")
        self.assertFalse(self.pa.calls)
        self.a.reachable = True
        self.b.document["scope"]["generation"] = "other"
        self.first.process("tick")
        self.assertFalse(self.pa.calls)
        self.assertNotIn("grant", self.a.document)

    def test_peer_reads_one_grant_and_refuses_a_changed_offer(self):
        self.pair()
        device = self.b.actual["devices"][0]["id"]
        self.first.process("apply", device, "1.1", peer=True)
        self.b.actual["devices"][0]["checksums"] = ["c" * 64]
        self.second.process("tick")  # automatic policy cannot consume an attended grant
        self.assertFalse(self.pb.calls)
        self.assertEqual(self.second.process("apply", device, "1.1")["receipt"]["phase"], "declined")
        self.assertFalse(self.pb.calls)

    def test_window_and_refresh_failure_block_automatic_dispatch(self):
        self.on = False
        self.first.process("tick")
        checks = self.a.discoveries
        self.first.process("tick")
        self.assertEqual(self.a.discoveries, checks)
        self.assertFalse(self.pa.calls)
        self.on = True
        self.a.time += 86400
        self.pa.metadata_error = True
        self.assertEqual(self.first.process("tick")["refresh"]["result"], "failed")
        self.assertFalse(self.pa.calls)

    def test_daily_check_observes_new_offers_when_timer_fires_under_24h_apart(self):
        updates = Updates(self.a, self.pa, self.a.inspect)
        with patch("firmware.schedule.policy", return_value={"mode": "check", "window": None}):
            first = updates.process("tick")
            self.a.time += 86400 - 30
            self.a.actual["devices"][0]["target"] = "1.2"
            second = updates.process("tick")
        self.assertEqual(second["observed_at"], self.a.time)
        self.assertEqual(second["observation"]["devices"][0]["target"], "1.2")
        self.assertEqual(second["refresh"], first["refresh"])
        self.assertFalse(self.pa.calls)

    def test_power_cycle_must_be_acknowledged_after_changed_boot_before_verification(self):
        self.a.actual["devices"][0]["activation"] = "power-cycle"
        self.assertEqual(self.first.process("tick")["receipt"]["phase"], "staged")
        self.a.boot_id = "another-boot"
        self.assertEqual(self.first.process("reconcile")["receipt"]["phase"], "staged")
        self.assertEqual(self.first.process("reconcile", power_cycled=True)["receipt"]["phase"], "verified")

    def test_dead_window_rechecked_just_before_provider_dispatch(self):
        with patch("firmware.schedule.in_window", side_effect=[True, False]):
            self.assertEqual(self.first.process("tick")["receipt"]["phase"], "declined")
        self.assertFalse(self.pa.calls)

    def test_expired_attended_grant_declined_without_dispatch_by_peer_reconcile(self):
        self.pair()
        device = self.b.actual["devices"][0]["id"]
        self.first.process("apply", device, "1.1", peer=True)
        self.a.time += 3600
        self.b.time += 3600
        self.on = False
        self.assertEqual(self.second.process("reconcile")["receipt"]["phase"], "declined")
        self.first.process("reconcile")
        self.assertIsNone(self.a.document["grant"])
        self.assertFalse(self.pb.calls)

    def test_grant_expiring_during_final_preflight_never_reaches_installer(self):
        def slow_idle(automatic):
            self.a.time += 1000
            return True
        self.a.idle = slow_idle
        self.assertEqual(self.first.process("tick")["receipt"]["phase"], "declined")
        self.assertFalse(self.pa.calls)

    def test_stricter_activation_requirement_from_staged_observation_survives_warm_boot(self):
        def stage(device, version, **details):
            self.a.actual["state"] = "staged"
            self.a.actual["devices"][0].update(state="staged", activation="power-cycle")
        self.pa.apply = stage
        self.first.process("tick")
        self.a.boot_id = "warm-reboot"
        self.a.actual["devices"][0].update(state="current", installed="1.1", target=None, activation="none")
        self.a.actual["state"] = "current"
        self.assertEqual(self.first.process("reconcile")["receipt"]["phase"], "staged")
        self.assertEqual(self.first.process("reconcile", power_cycled=True)["receipt"]["phase"], "verified")

    def test_manual_refresh_does_not_advertise_an_active_desktop_as_automatic_idle(self):
        self.pair()
        self.b.idle = lambda automatic: not automatic
        self.second.process("refresh")
        self.assertTrue(self.b.document["gpu_idle"])
        self.assertFalse(self.b.document["work_idle"])
        self.first.process("tick")
        self.assertFalse(self.pa.calls)

    def test_matching_verified_receipt_retires_after_same_members_reattested(self):
        self.pair()
        device = self.b.actual["devices"][0]["id"]
        self.first.process("apply", device, "1.1", peer=True)
        self.second.process("apply", device, "1.1")
        self.a.membership["generation"] = self.b.membership["generation"] = "renewed"
        # Publishing the new membership is independent of availability of the other report.
        with self.assertRaisesRegex(ValueError, "membership disagrees"):
            self.second.process("reconcile")
        self.first.process("reconcile")
        self.assertIsNone(self.a.document["grant"])
        self.assertEqual((len(self.pa.calls), len(self.pb.calls)), (0, 1))

    def test_unsupported_native_client_displays_offer_and_blocks_managed_apply(self):
        self.pa.probe = lambda: {"apply_supported": False, "problem": "unavailable factory ABI"}
        status = self.first.process("tick")
        self.assertEqual(status["observation"]["devices"][0]["target"], "1.1")
        self.assertFalse(status["observation"]["devices"][0]["eligible"])
        self.assertFalse(self.pa.calls)

    def test_held_peer_can_supply_final_ack_without_authorizing_a_new_update(self):
        self.pair()
        device = self.b.actual["devices"][0]["id"]
        self.first.process("apply", device, "1.1", peer=True)
        self.second.process("apply", device, "1.1")
        self.b.document.update(scope=None, permission={"held": True, "binding": "fleet-1", "member_id": "two"})
        self.first.process("tick")
        self.assertIsNone(self.a.document["grant"])
        self.assertFalse(self.pa.calls)
