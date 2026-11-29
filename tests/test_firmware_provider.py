import ctypes as c
import json
import subprocess
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, mock_open, patch

from firmware import provider


DEVICE_ID = "a" * 40
COMPONENT = "com.nvidia.dgx.spark.ec.firmware"
DIGEST = "b" * 64
SELECTION = {
    "device_id": DEVICE_ID, "version": "3.13.7", "installed": "3.13.6",
    "component_id": COMPONENT, "remote_id": "lvfs", "checksums": [DIGEST], "automatic": False,
}
LVFS = {
    "Id": "lvfs", "Enabled": True, "Kind": "download",
    "MetadataUri": "https://cdn.fwupd.org/downloads/firmware.xml.zst",
    "MetadataUriSig": "https://cdn.fwupd.org/downloads/firmware.xml.zst.jcat",
    "FirmwareBaseUri": "https://fwupd.org/downloads",
}


def completed(code, stdout="", stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def release_array(*records):
    elements = (c.c_void_p * len(records))(*records)
    return c.pointer(provider._GPtrArray(elements, len(records)))


class ProviderCommandTests(unittest.TestCase):
    def test_native_policy_refusal_reported_during_discovery(self):
        client = provider.FactoryFwupd()
        with patch.object(client, "_call", side_effect=provider.ProviderError("remote disabled")):
            self.assertFalse(client.probe()["apply_supported"])

    def test_native_worker_disconnect_after_launch_is_uncertain(self):
        with patch.object(provider, "_wait_for_install", return_value=completed(-15)) as spawned:
            with self.assertRaises(provider.ProviderError) as error:
                provider.FactoryFwupd().apply(
                    DEVICE_ID, SELECTION["version"], installed=SELECTION["installed"],
                    component_id=COMPONENT, remote_id="lvfs", checksums=[DIGEST],
                )
        self.assertTrue(error.exception.attempted)
        argv, data = spawned.call_args.args
        self.assertEqual(argv[:3], [provider.SYSTEM_PYTHON, "-I", "-B"])
        self.assertEqual(json.loads(data), {"action": "apply", **SELECTION})

    def test_explicit_preflight_rejection_does_not_claim_install_attempt(self):
        reply = {"ok": False, "error": "The daemon is busy.", "attempted": False}
        with patch.object(provider, "_wait_for_install", return_value=completed(1, json.dumps(reply))):
            with self.assertRaisesRegex(provider.ProviderError, "busy") as error:
                provider.FactoryFwupd()._call("apply")
        self.assertFalse(error.exception.attempted)

    def test_waiting_for_flash_survives_terminal_interrupt(self):
        process = Mock(returncode=0)
        process.communicate.side_effect = [KeyboardInterrupt, ("receipt", "diagnostic")]
        with patch.object(provider.subprocess, "Popen", return_value=process) as spawn:
            result = provider._wait_for_install(["factory-helper"], "request")
        self.assertEqual(result.stdout, "receipt")
        self.assertTrue(spawn.call_args.kwargs["start_new_session"])
        self.assertEqual([call.args for call in process.communicate.call_args_list], [("request",), (None,)])
        process.kill.assert_not_called()
        process.terminate.assert_not_called()

    def test_stable_remote_requires_enabled_signed_official_endpoint(self):
        self.assertTrue(provider.stable_remote(LVFS))
        self.assertTrue(provider.stable_remote(dict(LVFS, Enabled="true")))
        for change in (
            {"Enabled": False}, {"Enabled": 1}, {"Enabled": "false"}, {"Id": "lvfs-testing"},
            {"Kind": "directory"}, {"MetadataUriSig": None}, {"KeyringKind": "none"},
            {"FirmwareBaseUri": "https://firmware.example/downloads"},
            {"MetadataUri": "https://cdn.fwupd.org.example/downloads/firmware.xml.zst"},
        ):
            with self.subTest(change=change):
                self.assertFalse(provider.stable_remote(dict(LVFS, **change)))

    def test_dashboard_policy_requires_root_ownership_and_respects_disable(self):
        policy = Mock()
        policy.lstat.return_value = Mock(st_mode=0o100644, st_uid=0, st_size=64)
        policy.open = mock_open(read_data='{"update": {"enabled": false}}')
        with patch.object(provider, "DASHBOARD_POLICY", policy):
            with self.assertRaisesRegex(provider.ProviderError, "administrator disabled"):
                provider._dashboard_policy()
            policy.lstat.return_value.st_uid = 1000
            with self.assertRaisesRegex(provider.ProviderError, "could not be verified"):
                provider._dashboard_policy()


class NativeInstallTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(provider.os, "geteuid", return_value=0))
        self.client = object.__new__(provider._NativeFwupd)
        self.client.stack = self.stack
        self.client.client = 123
        self.client._check_trust = Mock()
        self.client._remote = Mock()
        self.client.status = Mock(return_value=1)
        self.client.status_name = Mock(return_value=b"idle")
        self.client._device = Mock(return_value=456)
        self.client.upgrades = Mock(return_value=release_array(101, 102))
        self.client.unref_array = Mock()
        self.client.install = Mock(return_value=1)
        self.client.release_component = Mock(return_value=COMPONENT.encode())
        self.client.release_remote = Mock(return_value=b"lvfs")
        self.client.release_version = Mock(side_effect=lambda role: b"3.13.7" if role == 101 else b"3.13.8")
        self.client.release_vendor = Mock(return_value=b"NVIDIA")
        self.client.release_branch = Mock(return_value=b"stable")
        self.client.release_message = Mock(return_value=None)
        self.client.release_detach = Mock(return_value=None)
        self.client.release_flags = Mock(return_value=0b11)
        self.client.release_flag = Mock(side_effect=lambda flag: {b"trusted-metadata": 1, b"is-upgrade": 2, b"is-community": 4}.get(flag, 2**64-1))
        self.client.release_checksums = Mock(return_value="checksums")
        self.client.release_locations = Mock(return_value="Locations")
        self.client._array_strings = Mock(side_effect=lambda kind: [DIGEST] if kind == "checksums" else [f"https://fwupd.org/downloads/{DIGEST}-ec_fused.cab"])

    def test_passes_exact_release_from_get_upgrades_without_override_flags(self):
        receipt = self.client.apply(SELECTION)
        self.assertEqual(receipt["status"], "submitted")
        self.client.upgrades.assert_called_once()
        self.assertEqual(self.client.upgrades.call_args.args[:2], (123, DEVICE_ID.encode()))
        self.assertEqual(self.client.install.call_args.args[:-2], (123, 456, 101, 0, 0))

    def test_rejects_duplicate_exact_release(self):
        self.client.release_version = Mock(return_value=b"3.13.7")
        with self.assertRaisesRegex(provider.ProviderError, "ambiguous") as error:
            self.client.apply(SELECTION)
        self.assertFalse(error.exception.attempted)
        self.client.install.assert_not_called()

    def test_release_that_requires_operator_action_uses_dashboard(self):
        self.client.release_detach.return_value = b"Unplug the cable now."
        with self.assertRaises(provider.ProviderError):
            self.client.apply(SELECTION)
        self.client.install.assert_not_called()

    def test_non_manufacturer_release_is_rejected(self):
        self.client.release_vendor.return_value = b"Unknown vendor"
        with self.assertRaises(provider.ProviderError):
            self.client.apply(SELECTION)
        self.client.install.assert_not_called()

    def test_rejects_changed_checksums_or_remote_and_unsupported_devices(self):
        for outcome in ({"checksums": ["c" * 64]}, {"remote_id": "lvfs-testing"}, {"device_id": "*"}):
            with self.subTest(outcome=outcome), self.assertRaises(provider.ProviderError):
                self.client.apply(dict(SELECTION, **outcome))
        self.client.install.assert_not_called()

    def test_rejects_insecure_or_untrusted_release(self):
        self.client.release_flags.return_value = 0b10
        with self.assertRaises(provider.ProviderError):
            self.client.apply(SELECTION)
        self.client.release_flags.return_value = 0b11
        self.client._array_strings.side_effect = lambda kind: [DIGEST] if kind == "checksums" else ["file:///tmp/unsigned.cab"]
        with self.assertRaises(provider.ProviderError):
            self.client.apply(SELECTION)
        self.client.install.assert_not_called()

    def test_install_failure_is_marked_attempted(self):
        self.client.install.return_value = 0
        with self.assertRaises(provider.ProviderError) as error:
            self.client.apply(SELECTION)
        self.assertTrue(error.exception.attempted)

    def test_unconfirmed_daemon_signature_verification_blocks_install(self):
        self.client._check_trust = provider._NativeFwupd._check_trust.__get__(self.client)
        self.client.tainted = Mock(return_value=False)
        self.client.only_trusted = Mock(return_value=False)
        with self.assertRaisesRegex(provider.ProviderError, "trusted-only installation") as error:
            self.client.apply(SELECTION)
        self.assertFalse(error.exception.attempted)
        self.client.install.assert_not_called()

    def test_refresh_uses_only_factory_remote_and_respects_interval(self):
        self.client._remote.return_value = 99
        self.client.remote_age = Mock(return_value=3599)
        self.client.refresh_interval = Mock(return_value=3600)
        self.client.refresh = Mock(return_value=1)
        self.assertEqual(self.client.refresh_metadata()["status"], "fresh")
        self.client.refresh.assert_not_called()
        self.client.remote_age.return_value = 3601
        self.assertEqual(self.client.refresh_metadata()["status"], "refreshed")
        self.assertEqual(self.client.refresh.call_args.args[:-2], (123, 99, 0))


if __name__ == "__main__":
    unittest.main()
