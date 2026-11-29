import copy
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


MODULE = Path(__file__).resolve().parents[1] / "nix/userland/bootstrap/nix_bootstrap.py"
SPEC = importlib.util.spec_from_file_location("nix_bootstrap", MODULE)
bootstrap = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bootstrap)


class NixBootstrapTests(unittest.TestCase):
    def test_system_manager_can_provision_during_factory_startup(self):
        with patch.object(bootstrap.platform, "system", return_value="Linux"), \
             patch.object(bootstrap.platform, "machine", return_value="aarch64"), \
             patch.object(bootstrap, "run") as run:
            for state in ("starting", "running", "degraded", "maintenance", "stopping", "offline", ""):
                with self.subTest(state=state):
                    run.return_value = state
                    if state in ("starting", "running", "degraded"):
                        bootstrap.require_platform()
                    else:
                        with self.assertRaisesRegex(bootstrap.BootstrapError, state or "unknown"):
                            bootstrap.require_platform()
                    run.assert_called_with("systemctl", "--system", "show", "--property=SystemState", "--value")

    def test_release_and_legacy_pins_are_separate(self):
        release = bootstrap.load_json(bootstrap.RELEASE)
        self.assertEqual(release["system"], "aarch64-linux")
        version = release["runtime"]["version"]
        self.assertEqual(release["installer"]["version"], version)
        self.assertTrue(release["runtime"]["storePath"].endswith(f"-nix-{version}"))
        self.assertNotEqual(release["legacyInstaller"]["version"], version)

    def test_plan_policy_rejects_unreviewed_settings(self):
        planner = {"planner": "linux", "init": {"init": "Systemd", "start_daemon": True},
                   "settings": copy.deepcopy(bootstrap.SETTINGS)}
        document = {"version": "2.36.0", "planner": planner}
        bootstrap.plan_base(document, "2.36.0")
        planner["settings"]["extra_conf"] = ["trusted-users = *"]
        with self.assertRaisesRegex(bootstrap.BootstrapError, "planner settings"):
            bootstrap.plan_base(document, "2.36.0")

    def test_plan_policy_rejects_escaping_and_unreviewed_action_paths(self):
        actions = [{"action_name": name, "path": "/nix"} for name in bootstrap.ACTIONS]
        bootstrap.validate_actions({"actions": actions})
        for path in ("/etc/systemd/system/ssh.service", "/nix/../etc/passwd"):
            with self.subTest(path=path):
                with self.assertRaisesRegex(bootstrap.BootstrapError, "action paths"):
                    bootstrap.validate_actions({"actions": [*actions, {"dest": path}]})
        with self.assertRaisesRegex(bootstrap.BootstrapError, "action types"):
            bootstrap.validate_actions({"actions": [*actions, {"action_name": "foreign"}]})

    def test_uninstall_refuses_changed_store_before_any_action(self):
        key = "/nix/store"
        state = {"phase": "installed", "installer": {}, "after": {key: "previous"}}
        with patch.object(bootstrap, "snapshot", return_value={key: "changed"}), \
             patch.object(bootstrap, "run") as run, patch.object(bootstrap, "save") as save:
            with self.assertRaisesRegex(bootstrap.BootstrapError, "changed: /nix/store"):
                bootstrap.rollback_install(state)
        run.assert_not_called()
        save.assert_not_called()

    def test_unverified_partial_install_never_runs_uninstaller(self):
        state = {"phase": "installing", "before": {}}
        with patch.object(bootstrap, "clean_surface", return_value=False), \
             patch.object(bootstrap, "run") as run:
            with self.assertRaisesRegex(bootstrap.BootstrapError, "unverified surface"):
                bootstrap.rollback_install(state)
        run.assert_not_called()

    def test_upgrade_rollback_rejects_different_active_generation(self):
        state = {"phase": "upgraded", "profile": str(bootstrap.PROFILE),
                 "previous_gen": "default-1-link", "next_gen": "default-2-link",
                 "previous_target": "expected"}
        with patch.object(bootstrap, "profile_link", return_value=bootstrap.PROFILE), \
             patch.object(bootstrap, "generation", return_value="default-3-link"), \
             patch.object(bootstrap, "profile_target", return_value="expected"), \
             patch.object(bootstrap, "run") as run:
            with self.assertRaisesRegex(bootstrap.BootstrapError, "generation has changed"):
                bootstrap.rollback_upgrade({}, state)
        run.assert_not_called()

    def test_legacy_default_alias_and_generation_are_preserved(self):
        with patch.object(bootstrap.os, "readlink", side_effect=[str(bootstrap.LEGACY_PROFILE),
                                                                 "profile-1-link"]):
            profile = bootstrap.profile_link()
            self.assertEqual(profile, bootstrap.LEGACY_PROFILE)
            self.assertEqual(bootstrap.generation(profile), "profile-1-link")

    def test_mounted_nix_store_is_detected_without_matching_other_paths(self):
        sibling = "30 23 0:27 / /nixos rw,nosuid - ext4 /dev/sda rw"
        nix = "31 23 0:27 / /nix/store rw,nosuid - ext4 /dev/sdb rw"
        self.assertFalse(bootstrap.mounted_in_nix(sibling))
        self.assertTrue(bootstrap.mounted_in_nix(sibling + "\n" + nix))

    def test_file_fingerprint_includes_symlink_target_without_traversal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "config"
            target = root / "target"
            target.write_text("first", encoding="utf-8")
            path.symlink_to(target)
            before = bootstrap.stat_tree(path)
            target.write_text("second", encoding="utf-8")
            self.assertEqual(bootstrap.stat_tree(path), before)
            path.unlink()
            path.symlink_to(root / "different")
            self.assertNotEqual(bootstrap.stat_tree(path), before)


if __name__ == "__main__":
    unittest.main()
