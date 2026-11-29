from contextlib import contextmanager, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from lib import desktop_policy as adapter


OUTPUT = Path("/nix/store/00000000000000000000000000000000-sparkwerx-desktop-policy")
HELPER = str(OUTPUT / "bin/sparkwerx-desktop-policy")


def report(status="no-change", disk="installed", loaded=True):
    return {
        "required": True, "bootEnabled": True, "status": status,
        "profiles": [{"package": app, "disk": disk, "loaded": loaded} for app in sorted(adapter.APPS)],
    }


class DesktopPolicyAdapterTests(unittest.TestCase):
    def setUp(self):
        self.pending = []
        self.commands = []
        self.retained = False
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.selected = self.enterContext(patch.object(adapter.setup_artifacts, "selected", return_value=OUTPUT))
        self.realize = self.enterContext(patch.object(adapter.setup_artifacts, "realize", side_effect=self.retain))
        self.enterContext(patch.object(adapter.subprocess, "run", side_effect=self.run_helper))
        self.enterContext(patch.object(adapter.os, "geteuid", return_value=1000))
        self.tty = self.enterContext(patch.object(adapter.sys.stdin, "isatty", return_value=True))
        self.env = self.enterContext(patch.dict(adapter.os.environ, {}, clear=True))

    @contextmanager
    def retain(self, name):
        self.assertEqual(name, "desktop-policy")
        self.retained = True
        try:
            yield OUTPUT
        finally:
            self.retained = False

    def run_helper(self, argv, *, stdout, text):
        # stdin and stderr stay inherited for a local sudo prompt.
        self.assertIs(stdout, subprocess.PIPE)
        self.assertTrue(text)
        if self.realize.called:
            self.assertTrue(self.retained)
        self.commands.append(argv)
        data = self.pending.pop(0)
        if data is None:
            return subprocess.CompletedProcess(argv, 1, "")
        code = int(isinstance(data, dict) and data.get("status") == "insufficient")
        return subprocess.CompletedProcess(argv, code, json.dumps(data))

    def test_cold_plan_and_offline_evaluation_error(self):
        self.selected.return_value = None
        self.assertEqual(adapter.plan(), adapter.setup_artifacts.NEEDS_OUTPUT)
        self.selected.side_effect = ValueError("Locked source unavailable offline.")
        self.assertEqual(adapter.plan(), "insufficient")
        self.assertIn("Locked source unavailable", self.output.getvalue())
        self.realize.assert_not_called()
        self.assertEqual(self.commands, [])

    def test_verified_and_unrestricted_plans_and_apply_stay_unprivileged(self):
        for data in (report(), {"required": False, "profiles": [], "status": "no-change"}):
            self.pending = [data, data]
            self.assertEqual(adapter.plan(), "no-change")
            self.assertEqual(adapter.apply(), 0)
            self.realize.reset_mock()
        self.assertEqual(self.commands, [[HELPER, "plan"]] * 4)

    def test_inaccessible_kernel_is_not_a_successful_plan(self):
        self.pending = [report(loaded=None)]
        self.assertEqual(adapter.plan(), adapter.setup_artifacts.NEEDS_ADMIN)
        self.assertIn("Kernel load state", self.output.getvalue())
        self.assertEqual(self.commands, [[HELPER, "plan"]])
        self.realize.assert_not_called()

    def test_installed_unreadable_uses_only_privileged_plan_if_already_loaded(self):
        self.pending = [report(loaded=None), report()]
        self.assertEqual(adapter.apply(), 0)
        self.assertEqual(self.commands, [[HELPER, "plan"], ["/usr/bin/sudo", "--", HELPER, "plan"]])
        self.assertFalse(self.retained)

    def test_privileged_discovery_of_drift_applies_and_rereads(self):
        self.pending = [report(loaded=None), report("changes", loaded=False), report("applied"), report(loaded=None), report()]
        self.assertEqual(adapter.apply(), 0)
        self.assertEqual(self.commands, [
            [HELPER, "plan"], ["/usr/bin/sudo", "--", HELPER, "plan"],
            ["/usr/bin/sudo", "--", HELPER, "apply"], [HELPER, "plan"], ["/usr/bin/sudo", "--", HELPER, "plan"],
        ])

    def test_partial_apply_and_post_apply_drift_fail_closed(self):
        missing = report("changes", disk="absent", loaded=None)
        self.pending = [missing, report("changes", disk="absent", loaded=False), report("applied", loaded=None)]
        self.assertEqual(adapter.apply(), 1)
        self.pending = [missing, report("changes", disk="absent", loaded=False), report("applied"), missing,
                        report("changes", disk="absent", loaded=False)]
        self.assertEqual(adapter.apply(), 1)
        self.assertFalse(self.retained)

    def test_missing_or_conflicting_profile_reports_never_elevate(self):
        malformed = report()
        malformed["profiles"].pop()
        for bad in (malformed, report(loaded=1), report("changes"), {"status": "insufficient", "reason": "foreign file"}):
            self.pending = [bad]
            self.assertEqual(adapter.apply(), 1)
        self.assertEqual(self.commands, [[HELPER, "plan"]] * 4)

    def test_noninteractive_sudo_uses_existing_authorization(self):
        self.env["SSH_CONNECTION"] = "test session"
        self.pending = [report("changes", disk="staged", loaded=None), report("changes", disk="staged", loaded=False),
                        report("applied"), report(loaded=None), report()]
        self.tty.return_value = False
        self.assertEqual(adapter.apply(), 0)
        self.assertEqual(self.commands, [[HELPER, "plan"], ["/usr/bin/sudo", "-n", "--", HELPER, "plan"],
                                         ["/usr/bin/sudo", "-n", "--", HELPER, "apply"], [HELPER, "plan"],
                                         ["/usr/bin/sudo", "-n", "--", HELPER, "plan"]])

    def test_noninteractive_denial_reports_how_to_authorize(self):
        self.pending = [report(loaded=None), None]
        self.tty.return_value = False
        self.assertEqual(adapter.apply(), 1)
        self.assertIn("interactive terminal", self.output.getvalue())
        self.assertEqual(self.commands, [[HELPER, "plan"], ["/usr/bin/sudo", "-n", "--", HELPER, "plan"]])

    def test_authenticated_ssh_terminal_and_automation_can_verify_current_node(self):
        self.env["SSH_CONNECTION"] = "test session"
        self.pending = [report(loaded=None), report(), report()]
        self.assertEqual(adapter.apply(), 0)
        self.tty.return_value = False
        self.assertEqual(adapter.apply(), 0)
        self.assertEqual(self.commands, [[HELPER, "plan"], ["/usr/bin/sudo", "--", HELPER, "plan"], [HELPER, "plan"]])
