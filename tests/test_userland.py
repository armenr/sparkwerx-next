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
        self.account.home = self.root / "home"
        self.account.home.mkdir()
        self.account.profiles = self.root / "profiles"
        self.account.profiles.mkdir()
        self.account.selector = self.account.profiles / "home-manager"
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
