import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("desktop_policy", Path(__file__).with_name("policy.py"))
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)


class PolicyOwnershipTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.profiles = self.root / "profiles"
        self.profiles.mkdir()
        (self.profiles / "abi").mkdir()
        (self.profiles / "abi/4.0").touch()
        self.state = self.root / "state"
        self.restriction = self.root / "restriction"
        self.restriction.write_text("1")
        self.loaded = set()
        self.apps = {"chatgpt": Path("/release/chatgpt"), "claude-desktop": Path("/release/claude")}
        self.ops = []
        for key, value in {
            "PROFILES": self.profiles, "STATE": self.state, "RESTRICTION": self.restriction,
            "trusted": self.trusted_for_fixture, "loaded_names": lambda: self.loaded.copy(),
            "attachment": lambda name, path: (name, f"exact {path}".encode()), "run_parser": self.parse,
        }.items():
            replacement = patch.object(policy, key, value)
            replacement.start()
            self.addCleanup(replacement.stop)
        for replacement in (
            patch.object(os, "geteuid", return_value=0),
            patch.object(policy.subprocess, "run", return_value=type("Enabled", (), {"stdout": "enabled"})()),
        ):
            replacement.start()
            self.addCleanup(replacement.stop)

    def trusted_for_fixture(self, path, kind):
        if path.is_symlink() or not kind(path.stat().st_mode):
            raise ValueError("unsafe")

    def parse(self, action, path):
        self.ops.append((action, path.name))
        if action == "--add":
            self.loaded.add(path.name)
        else:
            self.loaded.remove(path.name)

    def test_resume_partial_and_rollback(self):
        def interrupted(action, path):
            if path.name == "claude-desktop":
                raise OSError("interrupted before load")
            self.parse(action, path)

        self.loaded.add("foreign")
        with patch.object(policy, "run_parser", interrupted), self.assertRaises(OSError):
            policy.operate("apply", self.apps)
        self.assertEqual(self.loaded, {"chatgpt", "foreign"})
        policy.operate("apply", self.apps)
        policy.operate("apply", self.apps)
        self.assertEqual(policy.operate("plan", self.apps)["status"], "no-change")
        self.assertEqual(len(self.ops), 2)
        policy.operate("rollback", self.apps)
        policy.operate("rollback", self.apps)
        self.assertEqual(self.loaded, {"foreign"})
        self.assertEqual(set(self.state.iterdir()), set())

    def test_foreign_targets_and_kernel_profiles_refused_before_any_write(self):
        destination = self.profiles / "claude-desktop"
        destination.symlink_to(self.root / "unknown")
        with self.assertRaises(ValueError):
            policy.operate("apply", self.apps)
        self.assertFalse(self.state.exists())
        destination.unlink()
        self.loaded.add("claude-desktop")
        with self.assertRaises(ValueError):
            policy.operate("rollback", self.apps)
        self.assertFalse(self.state.exists())

    def test_plan_never_requires_privilege_or_writes(self):
        with patch.object(os, "geteuid", return_value=1000), patch.object(policy, "loaded_names", return_value=None):
            result = policy.operate("plan", self.apps)
            self.assertEqual(result["status"], "changes")
            self.assertIsNone(result["profiles"][0]["loaded"])
            self.assertFalse(self.state.exists())
            with self.assertRaisesRegex(ValueError, "administrator"):
                policy.operate("apply", self.apps)


if __name__ == "__main__":
    unittest.main()
