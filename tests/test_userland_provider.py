import contextlib
import json
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from nix.userland import manage, provider


class OfflineAccountPlan(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name).resolve()
        self.source = root / "release"
        self.source.mkdir()
        (self.source / "flake.nix").write_text("source")
        (self.source / "flake.lock").write_text("{}")
        self.account = object.__new__(manage.Account)
        account = self.account
        account.username = "user"
        account.home = root / "home"
        account.home.mkdir()
        account.state = root / "state"
        account.state.mkdir()
        account.current = account.state / "current-home"
        account.selector = account.state / "home-manager"
        account.other_selectors = [account.selector]
        account.pending = account.state / "pending.json"
        account.retained = account.state / "last.json"
        account.default = account.state / "profile"
        self.gen = root / "generation"
        home_path = self.gen / "home-path"
        (home_path / "bin").mkdir(parents=True)
        for name in manage.BASELINE_COMMANDS:
            exe = home_path / "bin" / name
            exe.write_text("test executable")
            exe.chmod(0o755)
        (home_path / "manifest.json").write_text(json.dumps({"elements": {"hm": {
            "storePaths": [str(home_path)]}}}))
        self.leaf = self.gen / "home-files/managed-file"
        self.leaf.parent.mkdir()
        self.leaf.write_text("test")
        self.home_file = account.home / "managed-file"
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.stack.enter_context(patch.object(manage, "release_source", return_value=self.source))
        self.stack.enter_context(patch.object(manage, "Account", return_value=account))
        self.stack.enter_context(patch.object(provider.os, "getuid", return_value=1001))
        self.stack.enter_context(patch.object(provider.bootstrap, "require_platform"))
        self.stack.enter_context(patch.object(provider.bootstrap, "verify_runtime"))
        self.observe = self.stack.enter_context(patch.object(provider.bootstrap, "observe",
                                                             return_value=("current", "2.36.0")))
        self.sudo = self.stack.enter_context(patch.object(provider, "install_runtime",
                                                           side_effect=AssertionError("unexpected sudo")))
        self.build = self.stack.enter_context(patch.object(manage, "build_generation",
                                                           side_effect=AssertionError("unexpected build")))

    def install(self):
        account = self.account
        account.current.symlink_to(self.gen)
        account.selector.symlink_to(self.gen)
        account.default.symlink_to(self.gen / "home-path")
        self.home_file.symlink_to(self.leaf)
        manage.write_receipt(account.retained, {"candidate": str(self.gen), "selection": "baseline",
                                                "verifiedDefault": str(account.default.resolve()),
                                                "files": {"managed-file": {"before": None, "candidate": str(self.leaf)}},
                                                "releaseFingerprint": manage.release_fingerprint(account)})

    def test_fresh_account(self):
        self.observe.return_value = ("install", None)
        self.assertEqual(provider.plan(), "changes")
        self.assertFalse(self.account.pending.exists())
        independent = self.account.home / ".local/share/applications/chatgpt.desktop"
        independent.parent.mkdir(parents=True)
        independent.write_text("existing app")
        self.assertEqual(provider.plan(), "insufficient")
        self.assertEqual(independent.read_text(), "existing app")

    def test_no_change_requires_live_state_and_current_release(self):
        self.install()
        with patch.object(manage.subprocess, "check_output", side_effect=AssertionError("unexpected subprocess")), \
             patch.object(manage, "package_paths", side_effect=AssertionError("unexpected Nix manifest evaluation")):
            self.assertEqual(provider.plan(), "no-change")
            self.assertEqual(provider.apply(), 0)
            (self.source / "flake.nix").write_text("changed recipe")
            self.assertEqual(provider.plan(), "changes")
            (self.source / "flake.nix").write_text("source")
            self.home_file.unlink()
            self.assertEqual(provider.plan(), "changes")
            self.home_file.write_text("operator's edit")
            self.assertEqual(provider.plan(), "insufficient")
        self.sudo.assert_not_called()
        self.build.assert_not_called()

    def test_desktop_cache_drift_requires_account_repair(self):
        self.install()
        registrations = ("[MIME Cache]\nx-scheme-handler/codex=chatgpt.desktop;\n"
                         "x-scheme-handler/claude=com.anthropic.Claude.desktop;\n")
        (self.gen / "assistant-mimeinfo.cache").write_text(registrations)
        self.assertEqual(provider.account_plan(self.account),
                         ("repair", "refresh assistant desktop associations"))
        cache = self.account.desktop_cache()
        cache.parent.mkdir(parents=True)
        cache.write_text(registrations)
        self.assertEqual(provider.plan(), "no-change")
        with cache.open("a") as stream:
            stream.write("x-scheme-handler/https=another-browser.desktop;chatgpt.desktop;\n")
        self.assertEqual(provider.account_plan(self.account),
                         ("repair", "refresh assistant desktop associations"))

    def test_missing_launch_command_or_foreign_account_is_insufficient(self):
        self.install()
        (self.gen / "home-path/bin/claude").unlink()
        self.assertEqual(provider.plan(), "insufficient")
        self.account.retained.unlink()
        self.assertEqual(provider.plan(), "insufficient")

    def test_old_receipt_and_missing_user_profile_need_action(self):
        self.install()
        receipt = json.loads(self.account.retained.read_text())
        del receipt["releaseFingerprint"]
        manage.write_receipt(self.account.retained, receipt)
        self.assertEqual(provider.plan(), "changes")
        (self.gen / "home-path/bin/claude").unlink()
        self.assertEqual(provider.plan(), "changes")
        self.account.default.unlink()
        self.assertEqual(provider.plan(), "changes")

    def test_missing_generation_inventory_blocks_current_claim(self):
        self.install()
        self.leaf.unlink()
        self.assertEqual(provider.plan(), "insufficient")

    def test_changed_default_profile_requires_verification_even_with_identical_commands(self):
        self.install()
        changed = self.gen / "other-user-environment"
        changed.mkdir()
        (changed / "bin").symlink_to(self.gen / "home-path/bin")
        self.account.default.unlink()
        self.account.default.symlink_to(changed)
        with patch.object(manage, "package_paths", side_effect=AssertionError):
            self.assertEqual(provider.plan(), "changes")

    def test_reverify_same_generation_keeps_previous_rollback_record(self):
        self.install()
        receipt = json.loads(self.account.retained.read_text())
        receipt["releaseFingerprint"] = "old release"
        receipt["previous"] = "/old/rollback-point"
        manage.write_receipt(self.account.retained, receipt)
        with patch.object(manage, "build_generation", return_value=str(self.gen)), \
             patch.object(manage, "prepare_nix"), patch.object(self.account, "activate", side_effect=AssertionError):
            self.assertEqual(provider.apply(), 0)
        after = json.loads(self.account.retained.read_text())
        self.assertEqual(after["previous"], receipt["previous"])
        self.assertEqual(after["releaseFingerprint"], manage.release_fingerprint(self.account))
        self.assertEqual(provider.plan(), "no-change")

    def test_ensure_nix_never_builds_an_account_or_touches_its_state(self):
        self.observe.side_effect = [("install", None), ("current", "2.36.0"), ("current", "2.36.0")]
        self.sudo.side_effect = None
        with patch.object(manage, "Account", side_effect=AssertionError):
            self.assertEqual(provider.ensure_nix(), 0)
            self.assertEqual(provider.ensure_nix(), 0)
        self.sudo.assert_called_once()
        self.build.assert_not_called()

    def test_no_root_account_setup(self):
        with patch.object(provider.os, "getuid", return_value=0):
            self.assertEqual(provider.plan(), "insufficient")
            self.assertEqual(provider.apply(), 1)
        self.observe.assert_not_called()


@unittest.skipUnless(os.environ.get("SPARKWERX_TEST_COLD_NODE") == "1",
                     "opt-in clean ARM64 Ubuntu systemd VM and ordinary account required")
class ColdOrdinaryAccount(unittest.TestCase):
    def test_local_provider_from_factory_login(self):
        self.assertNotEqual(os.getuid(), 0)
        self.assertFalse(Path("/nix").exists(), "use a fresh disposable VM")
        with patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
            self.assertEqual(provider.plan(), "changes")
            self.assertFalse(Path("/nix").exists())
            self.assertEqual(provider.ensure_nix(), 0)
            self.assertEqual(manage.Account().ownership(), "unconfigured")
            with patch.object(provider, "install_runtime", side_effect=AssertionError):
                self.assertEqual(provider.apply(), 0)
            self.assertEqual(provider.plan(), "no-change")
            with patch.object(provider, "install_runtime", side_effect=AssertionError), \
                 patch.object(manage, "build_generation", side_effect=AssertionError):
                self.assertEqual(provider.apply(), 0)
            self.assertEqual(manage.main(["rollback"]), 0)
            self.assertEqual(provider.plan(), "changes")
