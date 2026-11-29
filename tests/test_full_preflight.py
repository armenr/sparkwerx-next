"""Exercise the public role wizard, including the AppArmor helper's ownership decisions."""

from contextlib import ExitStack, redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import subprocess
import unittest
from unittest.mock import patch

import test_setup as wizard
from lib import desktop_policy, setup_artifacts
from nix.userland.manage import release_source


# The packaged operator points at its immutable release source, where the Nix
# recipe's helper lives. Exercise the same file in a development checkout.
policy_module = spec_from_file_location("sparkwerx_test_policy", release_source() / "nix/assistants/desktops/policy.py")
policy = module_from_spec(policy_module)
policy_module.loader.exec_module(policy)


class FullSetupPreflightTests(unittest.TestCase):
    def setUp(self):
        flow = self.flow = wizard.SetupTests()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        flow.ready_cluster_pair()
        flow.actual_providers = True
        self.before = {peer: wizard.snapshot(home / "state") for peer, home in flow.homes.items()
                       if peer in (wizard.FIRST, wizard.JOIN)}
        self.package = flow.store / ("1" * 32 + "-desktop-policy")
        self.package.mkdir()
        self.helper = str(self.package / "bin/sparkwerx-desktop-policy")
        self.profiles = flow.root / "apparmor"
        self.profiles.mkdir()
        (self.profiles / "abi").mkdir()
        (self.profiles / "abi/4.0").touch()
        self.saved = flow.root / "saved-policies"
        self.restriction = flow.root / "restriction"
        self.restriction.write_text("1")
        self.loaded = set()
        self.hidden = False
        self.cold = False
        self.deny_sudo = False
        self.collision_on_ensure = False
        self.hard_provider = None
        self.links = []
        self.commands = []
        flow.events.clear()
        host_boundaries = flow.patch_provider_system_calls
        real_plan, real_apply = desktop_policy.plan, desktop_policy.apply

        def patch_host(stack):
            host_boundaries(stack)
            # Exercise the ordinary and elevated read from the same provider that
            # performs activation. Substitute only the local command/OS boundaries.
            stack.enter_context(patch.object(desktop_policy, "plan", real_plan))
            stack.enter_context(patch.object(desktop_policy, "apply", real_apply))
            if self.hard_provider:
                stack.enter_context(patch(self.hard_provider + ".plan", return_value="insufficient"))
            stack.enter_context(patch("subprocess.run", side_effect=self.command))
            stack.enter_context(patch("nix.userland.provider.ensure_nix", side_effect=self.ensure_nix))

        flow.patch_provider_system_calls = patch_host

    def ensure_nix(self):
        if self.collision_on_ensure:
            (self.profiles / "chatgpt").write_text("arrived while Nix initialized")
        return self.flow.ensure_nix()

    def command(self, args, **kwargs):
        if self.helper in args:
            return self.policy_command(args)
        if args[0] != self.flow.nix or not str(args[-1]).endswith(("desktop-policy", "desktop-policy.outPath")):
            return self.flow.nix_command(args, **kwargs)
        if args[3] == "eval":
            self.assertIn("--offline", args)
            return subprocess.CompletedProcess(args, int(self.cold), str(self.package))
        self.assertEqual(args[3], "build")
        self.flow.events.append(("realize-policy",))
        link = Path(args[args.index("--out-link") + 1])
        link.symlink_to(self.package)
        self.links.append(link)
        self.cold = False
        return subprocess.CompletedProcess(args, 0)

    def policy_command(self, argv):
        sudo = argv[0] == "/usr/bin/sudo"
        action = argv[-1]
        self.commands.append((action, sudo))
        self.flow.events.append(("policy", action, sudo))
        if sudo and self.deny_sudo:
            return subprocess.CompletedProcess(argv, 1, "")
        output = StringIO()
        with ExitStack() as stack:
            stack.enter_context(patch.multiple(policy, PROFILES=self.profiles, STATE=self.saved,
                                               RESTRICTION=self.restriction,
                                               loaded_names=lambda: None if self.hidden and not sudo else self.loaded.copy(),
                                               attachment=lambda pkg, root: (pkg, b"exact " + pkg.encode()),
                                               trusted=self.trusted, run_parser=self.parse))
            stack.enter_context(patch.object(policy.os, "geteuid", return_value=0 if sudo else 1000))
            stack.enter_context(patch.object(policy, "subprocess", SimpleNamespace(
                run=lambda *a, **k: SimpleNamespace(stdout="enabled"), CalledProcessError=subprocess.CalledProcessError)))
            stack.enter_context(redirect_stdout(output))
            rc = policy.main(["/release/chatgpt", "/release/claude-desktop", action])
        return subprocess.CompletedProcess(argv, rc, output.getvalue())

    def trusted(self, path, kind):
        if path.is_symlink() or not kind(path.stat().st_mode):
            raise ValueError("fixture host rejected path")

    def parse(self, action, path):
        self.assertEqual(action, "--add")
        self.loaded.add(path.name)

    def assert_no_activations(self):
        actions = {"apply-step", "repair-management", "runtime", "qualify"}
        self.assertFalse(any(e[0] in actions for e in self.flow.events), self.flow.events)
        self.assertFalse(any(action == "apply" for action, _ in self.commands))

    def assert_pair_intact(self):
        for peer in (wizard.FIRST, wizard.JOIN):
            self.assertEqual(wizard.snapshot(self.flow.homes[peer] / "state"), self.before[peer])
        self.flow.assert_pair_plan("no-change")
        self.flow.local = wizard.FIRST

    def test_foreign_profile_holds_interactive_and_explicit_then_retries(self):
        occupied = self.profiles / "chatgpt"
        occupied.write_text("administrator's independent profile")
        for mode in ("explicit", "interactive"):
            with self.subTest(mode=mode):
                if mode == "interactive":
                    rc, output = self.flow.run_cli(answers=["first"])
                else:
                    rc, output = self.flow.run_cli("setup", "--apply")
                self.assertEqual(rc, 1, output)
                self.assertIn("existing policy is not managed by this helper", output)
                self.assertIn("Local setup plan: insufficient", output)
                self.assert_no_activations()
                self.assertFalse(any(e[0] in ("ensure-nix", "realize-policy") for e in self.flow.events))
                self.assertFalse(any(e[0] == "prompt" and "Apply the local setup plan?" in e[1]
                                     for e in self.flow.events))
                self.assert_pair_intact()
        occupied.rename(occupied.with_suffix(".held"))
        rc, output = self.flow.run_cli("setup", "--role", "first", answers=["yes"])
        self.assertEqual(rc, 0, output)
        self.assertEqual(self.loaded, set(desktop_policy.APPS))
        self.assertEqual(self.flow.state(wizard.FIRST)["ready_scope"], "full")
        self.flow.assert_pair_plan("no-change")

    def test_hidden_kernel_conflict_requires_privileged_read_before_any_changes(self):
        self.hidden = True
        self.loaded.add("chatgpt")
        rc, output = self.flow.run_cli("setup", "--plan")
        self.assertEqual(rc, 0, output)
        self.assertIn("Local setup plan: " + setup_artifacts.NEEDS_ADMIN, output)
        self.assertEqual(self.commands, [("plan", False)])
        rc, output = self.flow.run_cli("setup", "--apply")
        self.assertEqual(rc, 1, output)
        self.assertIn("kernel profile lacks SparkWerx ownership", output)
        self.assertIn(("plan", True), self.commands)
        self.assertNotIn(("ensure-nix", wizard.FIRST), self.flow.events)
        self.assert_no_activations()
        self.assert_pair_intact()

    def test_privileged_read_of_healthy_installed_profiles_allows_full_setup(self):
        self.saved.mkdir()
        for pkg in desktop_policy.APPS:
            (self.saved / pkg).write_bytes(b"exact " + pkg.encode())
            (self.profiles / pkg).symlink_to(self.saved / pkg)
            self.loaded.add(pkg)
        self.hidden = True
        self.deny_sudo = True
        rc, output = self.flow.run_cli("setup", "--apply")
        self.assertEqual(rc, 1, output)
        self.assertIn("administrator access", output)
        self.assert_no_activations()
        self.assert_pair_intact()
        self.deny_sudo = False
        self.commands.clear()
        self.flow.events.clear()
        rc, output = self.flow.run_cli("setup", "--apply")
        self.assertEqual(rc, 0, output)
        self.assertLess(self.flow.events.index(("policy", "plan", True)),
                        self.flow.events.index(("ensure-nix", wizard.FIRST)))
        self.assertTrue(all(action == "plan" for action, _ in self.commands))
        self.flow.assert_pair_plan("no-change")

    def test_cold_cache_resolves_before_activation_and_can_refuse_then_retry(self):
        self.cold = True
        occupied = self.profiles / "chatgpt"
        occupied.write_text("candidate-specific conflict")
        rc, output = self.flow.run_cli("setup", "--plan")
        self.assertEqual(rc, 0, output)
        self.assertIn("realize it on apply", output)
        self.assertEqual(self.commands, [])
        self.assertEqual(self.links, [])
        rc, output = self.flow.run_cli("setup", "--apply")
        self.assertEqual(rc, 1, output)
        self.assertIn("existing policy is not managed", output)
        self.assertIn(("realize-policy",), self.flow.events)
        self.assert_no_activations()
        self.assert_pair_intact()
        self.assertTrue(all(not path.exists() for path in self.links))
        self.cold = True
        occupied.rename(occupied.with_suffix(".held"))
        rc, output = self.flow.run_cli("setup", "--apply")
        self.assertEqual(rc, 0, output)
        self.assertEqual(self.loaded, set(desktop_policy.APPS))
        self.flow.assert_pair_plan("no-change")

    def test_mutable_conflict_introduced_during_prerequisite_is_rechecked(self):
        self.collision_on_ensure = True
        rc, output = self.flow.run_cli("setup", "--apply")
        self.assertEqual(rc, 1, output)
        self.assertIn("Local setup plan: changes", output)
        self.assertIn("existing policy is not managed", output)
        self.assertIn(("ensure-nix", wizard.FIRST), self.flow.events)
        self.assert_no_activations()
        self.assert_pair_intact()

    def test_hard_firmware_or_session_conflict_holds_before_privileged_discovery(self):
        self.hidden = True
        for self.hard_provider in ("lib.setup_firmware", "lib.setup_sessions"):
            with self.subTest(provider=self.hard_provider):
                rc, output = self.flow.run_cli("setup", "--apply")
                self.assertEqual(rc, 1, output)
                self.assertIn("Local setup plan: insufficient", output)
                self.assertNotIn(("plan", True), self.commands)
                self.assert_no_activations()
                self.assert_pair_intact()


if __name__ == "__main__":
    unittest.main()
