"""First-run firmware discovery, timer selection and privilege boundary."""

from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import types
import unittest
from unittest.mock import Mock, patch

from lib import setup_firmware as setup


PACKAGE = Path("/nix/store/" + "a" * 32 + "-sparkwerx-firmware")


def enrolled(mode="check", *, current=True, package=PACKAGE):
    return {"enrolled": True, "package": str(package), "current": current,
            "policy": {"mode": mode, "window": "02:00-03:00" if mode == "auto" else None}}


class FirmwareSetup(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.out = stack.enter_context(redirect_stdout(io.StringIO()))
        self.err = stack.enter_context(redirect_stderr(io.StringIO()))
        self.platform = stack.enter_context(patch.object(setup, "factory_platform", return_value="founders-edition"))
        self.nix = stack.enter_context(patch.object(setup, "NIX"))
        self.nix.is_file.return_value = True
        self.status = stack.enter_context(patch.object(setup, "schedule_status", return_value={"enrolled": False}))
        self.selected = Mock(return_value=PACKAGE)
        self.realize = Mock(return_value=nullcontext(PACKAGE))
        artifacts = types.SimpleNamespace(selected=self.selected, realize=self.realize)
        stack.enter_context(patch.dict(sys.modules, {"lib.setup_artifacts": artifacts}))
        self.run = stack.enter_context(patch.object(setup.subprocess, "run"))

    def test_clean_factory_before_nix_plans_without_realization_or_sudo(self):
        self.nix.is_file.return_value = False
        self.assertEqual(setup.plan(), "changes")
        self.assertIn("After Nix installation", self.out.getvalue())
        self.status.assert_called_once_with()
        self.selected.assert_not_called()
        self.realize.assert_not_called()
        self.run.assert_not_called()

    def test_existing_conflict_is_visible_before_nix(self):
        self.nix.is_file.return_value = False
        self.status.side_effect = ValueError("Conflicting systemd configuration at /etc/systemd/system/test.timer")
        self.assertEqual(setup.plan(), "insufficient")
        self.assertEqual(setup.apply(), 1)
        self.assertIn("test.timer", self.err.getvalue())
        self.realize.assert_not_called()
        self.run.assert_not_called()

    def test_enable_uses_only_immutable_check_timer_then_verifies(self):
        self.status.side_effect = [{"enrolled": False}, {"enrolled": False}, enrolled()]
        self.assertEqual(setup.apply(), 0)
        self.realize.assert_called_once_with("firmware")
        self.run.assert_called_once_with(["/usr/bin/sudo", "--", str(PACKAGE / "bin/sparkwerx-firmware"),
                                         "schedule", "enable"], check=True)
        self.assertIn("notifications are active", self.out.getvalue())

    def test_auto_and_check_current_skip_all_writes(self):
        for mode in ("auto", "check"):
            with self.subTest(mode=mode):
                self.status.return_value = enrolled(mode)
                self.assertEqual(setup.plan(), "no-change")
                self.assertEqual(setup.apply(), 0)
        self.assertIn("02:00-03:00 UTC", self.out.getvalue())
        self.realize.assert_not_called()
        self.run.assert_not_called()

    def test_recheck_preserves_auto_enrolled_during_realization(self):
        self.status.side_effect = [{"enrolled": False}, enrolled("auto")]
        self.assertEqual(setup.apply(), 0)
        self.run.assert_not_called()
        self.assertIn("02:00-03:00", self.out.getvalue())

    def test_missing_offline_inputs_can_be_realized_to_verify_existing_timer(self):
        self.selected.side_effect = ValueError("Locked inputs unavailable offline.")
        self.status.return_value = enrolled("auto")
        self.assertEqual(setup.plan(), "changes")
        self.realize.assert_not_called()
        self.assertEqual(setup.apply(), 0)
        self.realize.assert_called_once_with("firmware")
        self.run.assert_not_called()

    def test_stale_package_or_inactive_auto_preserves_existing_enrollment(self):
        states = [enrolled("auto", current=False), enrolled(package=Path("/nix/store/previous-release"))]
        for state in states:
            with self.subTest(state=state):
                self.status.return_value = state
                self.assertEqual(setup.plan(), "insufficient")
                self.assertEqual(setup.apply(), 1)
        self.assertIn("schedule status", self.err.getvalue())
        self.realize.assert_not_called()
        self.run.assert_not_called()

    def test_partial_check_enrollment_can_resume_and_failed_verification_fails(self):
        self.status.return_value = enrolled(current=False)
        self.assertEqual(setup.plan(), "changes")
        self.assertEqual(setup.apply(), 1)
        self.assertIn("did not verify", self.err.getvalue())
        self.run.assert_called_once()

    def test_declined_local_sudo_fails_enrollment(self):
        self.run.side_effect = subprocess.CalledProcessError(1, "/usr/bin/sudo")
        self.assertEqual(setup.apply(), 1)
        self.assertIn("stopped", self.err.getvalue())

    def test_missing_firmware_module_is_an_incomplete_release(self):
        self.platform.side_effect = ModuleNotFoundError("No module named 'firmware'")
        self.assertEqual(setup.plan(), "insufficient")
        self.assertEqual(setup.apply(), 1)
        self.status.assert_not_called()
        self.run.assert_not_called()


class FactoryInventory(unittest.TestCase):
    def test_real_oem_discovery_prints_manufacturer_guidance_and_continues(self):
        from firmware import discovery, host, schedule

        files = {discovery.DMI + "/sys_vendor": "Example OEM", discovery.DMI + "/product_name": "DGX Spark",
                 discovery.IDENTITY: json.dumps({"company": "Example OEM", "deviceType": "DGX Spark"})}

        def read(_host, name):
            if name in files:
                return files[name]
            raise FileNotFoundError(name)

        with patch.object(host.Host, "read", read), patch.object(host.Host, "run", side_effect=AssertionError), \
             patch.object(schedule, "dispatch", return_value={"enrolled": False}) as status, \
             patch.object(setup.subprocess, "run", side_effect=AssertionError), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(setup.plan(), "no-change")
            self.assertEqual(setup.apply(), 0)
        self.assertEqual(status.call_args.args[0].schedule_action, "status")
        self.assertIn("manufacturer's firmware instructions", out.getvalue())
        self.assertIn("unsupported", out.getvalue())
