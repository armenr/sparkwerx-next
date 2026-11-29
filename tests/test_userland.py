import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


MODULE = Path(__file__).resolve().parents[1] / "nix/userland/manage.py"
spec = importlib.util.spec_from_file_location("sparkwerx_userland", MODULE)
userland = importlib.util.module_from_spec(spec)
spec.loader.exec_module(userland)


class UserGenerationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.account = object.__new__(userland.Account)
        self.account.username = "profile-user"
        self.account.home = self.root / "home"
        self.account.home.mkdir()
        self.account.profiles = self.root / "profiles"
        self.account.profiles.mkdir()
        self.account.selector = self.account.profiles / "home-manager"
        self.account.other_selectors = [self.account.selector, self.root / "alternate-home-manager"]
        self.account.default = self.account.profiles / "profile"
        self.account.state = self.root / "state"
        self.account.state.mkdir()
        self.account.current = self.account.state / "current-home"
        self.account.pending = self.account.state / "pending.json"
        self.account.retained = self.account.state / "last.json"
        self.gen = self.root / "new-generation"
        self.leaf = self.gen / "home-files/.config/sample"
        self.leaf.parent.mkdir(parents=True)
        self.leaf.write_text("sample\n")

    def test_private_ref(self):
        self.assertEqual(userland.config_ref("/private/profile#my-spark"),
                         '/private/profile#homeConfigurations."my-spark"')
        for bad in ("missing-profile", "#", "/x#--foo/bar"):
            with self.assertRaises(ValueError):
                userland.config_ref(bad)

    def test_fresh_rollback_restores_only_known_links(self):
        account = self.account
        receipt = account.snapshot(str(self.gen))
        account.current.symlink_to(self.gen)
        account.selector.symlink_to(self.gen)
        leaf = account.home / ".config/sample"
        leaf.parent.mkdir()
        leaf.symlink_to(self.leaf)
        account.restore(receipt)
        self.assertFalse(os.path.lexists(leaf))
        self.assertFalse(os.path.lexists(account.current))
        self.assertFalse(os.path.lexists(account.selector))

    def test_desktop_registration_rollback_preserves_new_unrelated_cache_entries(self):
        account = self.account
        receipt = account.snapshot(str(self.gen))
        cache = account.desktop_cache()
        cache.parent.mkdir(parents=True)
        cache.write_text("[MIME Cache]\nx-scheme-handler/https=browser.desktop;\n"
                         "x-scheme-handler/codex=alternative.desktop;\n")
        config = account.home / ".config/mimeapps.list"
        config.parent.mkdir()
        preferences = "[Default Applications]\nx-scheme-handler/codex=alternative.desktop;\n"
        config.write_text(preferences)
        receipt["desktopCacheBefore"] = {}
        account.update_associations({"x-scheme-handler/codex": ["chatgpt.desktop"],
                                     "x-scheme-handler/claude": ["com.anthropic.Claude.desktop"]})
        installed = userland.read_desktop_cache(cache)[userland.MIME_SECTION]
        self.assertEqual(installed["x-scheme-handler/codex"], "alternative.desktop;chatgpt.desktop;")
        with cache.open("a") as stream:
            stream.write("image/png=other-viewer.desktop;\n")
        account.restore(receipt)
        restored = userland.read_desktop_cache(cache)[userland.MIME_SECTION]
        self.assertEqual(dict(restored), {"x-scheme-handler/https": "browser.desktop;",
                                         "x-scheme-handler/codex": "alternative.desktop;",
                                         "image/png": "other-viewer.desktop;"})
        self.assertEqual(config.read_text(), preferences)

    def test_fresh_rollback_removes_only_generated_desktop_cache(self):
        account = self.account
        receipt = account.snapshot(str(self.gen))
        cache = account.desktop_cache()
        cache.parent.mkdir(parents=True)
        receipt["desktopCacheBefore"] = None
        account.update_associations({"x-scheme-handler/codex": ["chatgpt.desktop"]})
        self.assertTrue(cache.exists())
        account.restore(receipt)
        self.assertFalse(cache.exists())

    def test_changed_leaf_preserved_before_any_rollback_mutation(self):
        receipt = self.account.snapshot(str(self.gen))
        self.account.current.symlink_to(self.gen)
        leaf = self.account.home / ".config/sample"
        leaf.parent.mkdir()
        leaf.write_text("operator edit")
        with self.assertRaises(ValueError):
            self.account.restore(receipt)
        self.assertEqual(leaf.read_text(), "operator edit")
        self.assertTrue(self.account.current.is_symlink())

    def test_refuses_to_link_through_redirected_home_directory(self):
        (self.account.home / ".config").symlink_to(self.root)
        with self.assertRaisesRegex(ValueError, "symlinked parent"):
            self.account.snapshot(str(self.gen))

    def test_unrelated_profile_changes_block_rollback(self):
        receipt = self.account.snapshot(str(self.gen))
        self.account.default.symlink_to(self.root)
        with patch.object(userland, "package_paths", return_value={"/nix/store/other"}):
            with self.assertRaisesRegex(ValueError, "Other Nix packages"):
                self.account.restore(receipt)
        self.assertTrue(self.account.default.is_symlink())

    def test_current_profile_must_match_active_gcroot(self):
        self.account.selector.symlink_to(self.gen)
        with self.assertRaisesRegex(ValueError, "differs from"):
            self.account.snapshot(str(self.gen))

    def test_default_arguments_and_status_never_call_nix(self):
        with patch.object(userland, "run_profile") as run:
            self.assertEqual(userland.main(["apply"]), 0)
            self.assertIsNone(run.call_args.args[0].configuration)
        with patch.object(userland, "Account", return_value=self.account), \
             patch.object(userland.subprocess, "run", side_effect=AssertionError), \
             patch.object(userland.subprocess, "check_output", side_effect=AssertionError):
            self.assertEqual(userland.main(["status", "--json"]), 0)

    def test_only_own_baseline_can_be_updated_without_private_reference(self):
        self.account.require_baseline_scope()
        self.account.current.symlink_to(self.gen)
        self.account.selector.symlink_to(self.gen)
        for kind, record in (
            ("external", None),
            ("private", {"candidate": str(self.gen)}),
            ("private", {"candidate": str(self.gen), "selection": "private"}),
            ("external", {"candidate": "/other", "selection": "baseline"}),
        ):
            if record is not None:
                userland.write_receipt(self.account.retained, record)
            self.assertEqual(self.account.ownership(), kind)
            with self.assertRaisesRegex(ValueError, "existing Home Manager profile"):
                self.account.require_baseline_scope()
        userland.write_receipt(self.account.retained, {"candidate": str(self.gen), "selection": "baseline"})
        self.account.require_baseline_scope()
        self.account.other_selectors[-1].symlink_to(self.gen)
        self.assertEqual(self.account.ownership(), "external")
        self.account.pending.write_text("{}")
        self.assertEqual(self.account.ownership(), "pending")

    def test_old_profile_without_xdg_gcroot_is_protected(self):
        self.account.other_selectors[-1].symlink_to(self.gen)
        with self.assertRaisesRegex(ValueError, "existing Home Manager profile"):
            self.account.require_baseline_scope()

    def test_default_build_passes_account_values_as_command_arguments(self):
        root = self.root / "build-result"
        root.symlink_to(self.gen)
        with patch.object(userland, "release_source", return_value=Path("/release")), \
             patch.object(userland.subprocess, "run") as run:
            self.assertEqual(userland.build_generation(self.account, None, root), str(self.gen))
        args = run.call_args.args[0]
        self.assertEqual(args[-9:], ["--argstr", "releaseRef", "path:/release", "--argstr", "username",
                                     self.account.username, "--argstr", "homeDirectory", str(self.account.home)])
