"""Exercise account selection, preference persistence and the immutable helper via the public wizard."""

from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_setup as wizard
from lib import setup_artifacts, setup_state, setup_sudo


class SetupSudoTests(unittest.TestCase):
    def setUp(self):
        self.flow = flow = wizard.SetupTests()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        flow.actual_providers = True
        self.login = "sparkle"
        self.policy = flow.store / ("1" * 32 + "-sudo-policy")
        self.policy.mkdir()
        self.build_output = self.policy
        self.helper = str(self.policy / "bin/sparkwerx-sudo-policy")
        self.grant = "absent"
        self.cold = False
        self.refuse_read = False
        self.fail_write = False
        self.commands = []
        self.preference = flow.homes[wizard.FIRST] / "state/sparkwerx/sudo-preference.json"
        host_boundaries = flow.patch_provider_system_calls

        def patch_host(stack):
            host_boundaries(stack)
            stack.enter_context(patch("pwd.getpwuid", return_value=SimpleNamespace(pw_name=self.login)))
            stack.enter_context(patch("subprocess.run", side_effect=self.command))

        flow.patch_provider_system_calls = patch_host

    def command(self, argv, **kwargs):
        if self.helper in argv:
            sudo = argv[0] == "/usr/bin/sudo"
            args = argv[argv.index(self.helper) + 1:]
            self.assertEqual(args[-1], "--json")
            action = args[0]
            self.assertIn(action, ("plan", "enable", "disable"))
            self.assertEqual(argv[:argv.index(self.helper)], ["/usr/bin/sudo", "-n", "--"] if sudo else [])
            self.commands.append((action, sudo, "--disable" in args))
            wanted = action == "enable" or (action == "plan" and "--disable" not in args)
            status = "no-change"
            if action != "plan":
                self.assertTrue(sudo)
                if self.fail_write:
                    status = "insufficient"
                else:
                    self.grant = "owned" if wanted else "absent"
            elif self.refuse_read and sudo:
                status = "insufficient"
            elif self.grant != "external" and wanted != (self.grant == "owned"):
                status = "changes"
            owner = "unverified" if not sudo and status == "changes" else self.grant
            data = {"status": status, "ownership": owner, "message": f"Fixture policy {owner}, {status}."}
            return subprocess.CompletedProcess(argv, int(status == "insufficient"), json.dumps(data))
        if argv[0] == self.flow.nix and str(argv[-1]).endswith((".sudo-policy", ".sudo-policy.outPath")):
            if argv[3] == "eval":
                self.assertIn("--offline", argv)
                return subprocess.CompletedProcess(argv, int(self.cold), str(self.policy))
            self.assertEqual(argv[3], "build")
            Path(argv[argv.index("--out-link") + 1]).symlink_to(self.build_output)
            self.cold = False
            return subprocess.CompletedProcess(argv, 0)
        return self.flow.nix_command(argv, **kwargs)

    def run_setup(self, mode, *extra, rc=0):
        actual, output = self.flow.run_cli("setup", mode, "--role", "standalone", *extra)
        self.assertEqual(actual, rc, output)
        return output

    def test_default_plan_is_read_only_then_apply_enables_only_once(self):
        home = self.flow.homes[wizard.FIRST]
        before = wizard.snapshot(home)
        output = self.run_setup("--plan")
        self.assertIn("enabled (default)", output)
        self.assertIn(setup_artifacts.NEEDS_ADMIN, output)
        self.assertEqual(wizard.snapshot(home), before)
        self.assertEqual(self.commands, [("plan", False, False)])
        self.run_setup("--apply")
        self.assertEqual(self.grant, "owned")
        self.assertFalse(self.preference.exists())
        self.assertLess(self.commands.index(("plan", True, False)), self.commands.index(("enable", True, False)))
        self.commands.clear()
        self.run_setup("--apply")
        self.assertTrue(all(action == "plan" and not sudo for action, sudo, _ in self.commands))

    def test_remembers_opt_out_before_interrupted_writer_and_resumes_without_flags(self):
        self.grant = "owned"
        self.run_setup("--plan", "--no-passwordless-sudo")
        self.assertFalse(self.preference.exists())
        self.fail_write = True
        self.run_setup("--apply", "--no-passwordless-sudo", rc=1)
        self.assertEqual(json.loads(self.preference.read_text()), {"passwordless_sudo": False})
        self.assertEqual(self.grant, "owned")
        self.fail_write = False
        self.assertIn("disabled (saved choice)", self.run_setup("--apply"))
        self.assertEqual(self.grant, "absent")
        self.assertNotIn(("enable", True, False), self.commands)
        self.assertNotIn("passwordless_sudo", self.flow.state(wizard.FIRST))
        self.run_setup("--apply", "--passwordless-sudo")
        self.assertTrue(json.loads(self.preference.read_text())["passwordless_sudo"])
        self.assertEqual(self.grant, "owned")

    def test_existing_external_grant_is_reported_and_preserved_on_opt_out(self):
        self.grant = "external"
        self.assertIn("external", self.run_setup("--apply", "--no-passwordless-sudo"))
        self.run_setup("--apply")
        self.assertTrue(all(action == "plan" and not sudo and disabled for action, sudo, disabled in self.commands))
        self.assertEqual(self.grant, "external")

    def test_other_logins_and_cluster_only_skip_the_policy_and_preference(self):
        self.preference.parent.mkdir(parents=True)
        self.preference.write_text("corrupt")
        self.login = "sibling"
        self.run_setup("--apply")
        self.run_setup("--apply", "--passwordless-sudo", rc=1)
        self.login = "sparkle"
        self.run_setup("--apply", "--cluster-only")
        self.run_setup("--apply", "--cluster-only", "--no-passwordless-sudo", rc=1)
        self.run_setup("--plan", rc=1)
        self.assertEqual(self.preference.read_text(), "corrupt")
        self.assertEqual(self.commands, [])

    def test_all_providers_pass_even_after_cold_selection_before_sudo_or_preference_changes(self):
        self.grant = "owned"
        launcher = self.flow.occupy_launcher()
        self.run_setup("--apply", "--no-passwordless-sudo", rc=1)
        self.assertEqual(self.commands, [("plan", False, True)])
        launcher.unlink()
        self.cold = self.refuse_read = True
        self.run_setup("--apply", "--no-passwordless-sudo", rc=1)
        self.assertIn(("plan", True, True), self.commands)
        self.assertTrue(all(action == "plan" for action, _, _ in self.commands))
        self.assertFalse(self.preference.exists())
        self.assertFalse(any(e[0] in ("apply-step", "repair-management", "qualify") for e in self.flow.events))

    def test_concurrent_opt_out_invalidates_an_earlier_default_preview(self):
        lock = setup_state.local_apply_lock

        @contextmanager
        def after_other_apply():
            with lock():
                setup_state.save_sudo_preference(False)
                yield

        with patch.object(setup_state, "local_apply_lock", after_other_apply):
            output = self.run_setup("--apply", rc=1)
        self.assertIn("preference changed since preview", output)
        self.assertTrue(all(action == "plan" and not sudo for action, sudo, _ in self.commands))
        self.assertEqual(self.grant, "absent")

    def test_nonstore_helper_is_rejected_before_privileged_execution(self):
        with patch("subprocess.run", side_effect=AssertionError("unexpected helper")):
            with self.assertRaisesRegex(ValueError, "immutable"):
                setup_sudo.observe(self.flow.root, True, write=True)

    def test_write_requires_the_same_selected_output_as_privileged_preflight(self):
        self.build_output = self.flow.store / ("2" * 32 + "-sudo-policy")
        self.build_output.mkdir()
        self.assertIn("helper changed since preflight", self.run_setup("--apply", rc=1))
        self.assertEqual(self.grant, "absent")
        self.assertTrue(all(action == "plan" for action, _, _ in self.commands))
