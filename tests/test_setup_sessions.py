"""Exercise local setup's use of the selected graphical package and registrar."""

from contextlib import contextmanager, redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lib import setup_sessions as setup


class SetupSessionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.export = self.root / "local-sessions"
        self.greeter = self.root / "session-greeter"
        self.greeter.mkdir()
        self.greeter_link = self.export / "share/sparkwerx/greeter-bundle"
        self.greeter_link.parent.mkdir(parents=True)
        self.greeter_link.symlink_to(self.greeter)
        self.operator = Path("/nix/store/" + "1" * 32 + "-sparkwerx")
        self.checked = self.enterContext(patch.object(setup.cli, "preflight", return_value={
            "ready": True, "findings": [], "nvidiaModeset": None,
        }))
        self.host = self.enterContext(patch.object(setup.register, "Host")).return_value
        self.manager = self.enterContext(patch.object(setup.register, "Registration")).return_value
        self.gdm = {"activeState": "active", "observedWaylandBlockers": [],
                    "nvidiaDrmModeset": "Y", "xwaylandExecutable": True}
        self.gdm["sessionRoute"] = setup.register.session_route(self.gdm)
        self.manager.public_status.return_value = {"status": "unregistered", "findings": [], "gdm": self.gdm}
        self.greeter_package = self.enterContext(patch.object(setup.greeter, "Host")).return_value.package
        self.select = self.enterContext(patch.object(setup.setup_artifacts, "selected", return_value=self.export))
        self.live_roots = {}
        self.build = self.enterContext(patch.object(setup.setup_artifacts, "realize", side_effect=self.realize))
        self.sudo = self.enterContext(patch.object(setup.subprocess, "run", side_effect=self.register_sudo))
        self.output = self.enterContext(redirect_stdout(StringIO()))

    @contextmanager
    def realize(self, name):
        path = {"sparkwerx": self.operator, "local-sessions": self.export}[name]
        self.live_roots[name] = path
        try:
            yield path
        finally:
            del self.live_roots[name]

    def register_sudo(self, command, *, check):
        self.assertTrue(check)
        self.assertEqual(self.live_roots, {"sparkwerx": self.operator, "local-sessions": self.export})
        self.assertEqual(command, ["/usr/bin/sudo", "-H", str(self.operator / "bin/sparkwerx"),
                                   "sessions", "register", str(self.export)])
        return subprocess.CompletedProcess(command, 0)

    def report(self, action):
        return {"action": action, "candidate": str(self.export), "currentVerified": action == "unchanged",
                "current": str(self.export) if action == "unchanged" else None, "findings": [], "gdm": self.gdm}

    def test_plan_uses_exact_output_and_never_realizes_or_elevates(self):
        for action, expected in (("register", "changes"), ("reconcile", "changes"), ("unchanged", "no-change")):
            with self.subTest(action=action):
                self.manager.public_plan.return_value = self.report(action)
                self.assertEqual(setup.plan(), expected)
        self.select.assert_called_with("local-sessions")
        self.manager.public_plan.assert_called_with(self.export)
        self.greeter_package.assert_called_with(str(self.greeter))
        self.assertIn("Physical login requires a trial", self.output.getvalue())
        self.build.assert_not_called()
        self.sudo.assert_not_called()

    def test_fresh_plan_can_defer_build_until_nix_is_ready(self):
        self.select.return_value = None
        self.assertEqual(setup.plan(), setup.setup_artifacts.NEEDS_OUTPUT)
        self.select.side_effect = setup.setup_artifacts.OfflineSelectionUnavailable("Locked inputs unavailable offline.")
        self.assertEqual(setup.plan(), setup.setup_artifacts.NEEDS_OUTPUT)
        self.manager.public_status.return_value["status"] = "registered"
        self.assertEqual(setup.plan(), setup.setup_artifacts.NEEDS_OUTPUT)
        self.select.side_effect = ValueError("invalid immutable release")
        self.assertEqual(setup.plan(), "insufficient")
        self.manager.public_plan.assert_not_called()
        self.build.assert_not_called()

    def test_platform_and_conflicts_stop_before_sudo_or_build(self):
        self.checked.return_value = {"ready": False, "findings": ["driver helpers unavailable"]}
        self.assertEqual(setup.plan(), "insufficient")
        self.assertEqual(setup.apply(), 1)
        self.assertIn("driver helpers unavailable", self.output.getvalue())
        self.host.platform.assert_not_called()
        self.checked.return_value = {"ready": True, "findings": []}
        self.host.platform.side_effect = ValueError("factory GDM unavailable")
        self.assertEqual(setup.apply(), 1)
        self.host.platform.side_effect = None
        self.manager.public_status.return_value.update(
            status="drifted", findings=[{"code": "foreign-asset", "message": "session entry has another owner"}])
        self.assertEqual(setup.plan(), "insufficient")
        self.assertEqual(setup.apply(), 1)
        self.assertIn("session entry has another owner", self.output.getvalue())
        self.build.assert_not_called()
        self.sudo.assert_not_called()

    def test_apply_registers_or_reconciles_then_verifies_and_prints_physical_trial(self):
        for action in ("register", "reconcile"):
            with self.subTest(action=action):
                if action == "reconcile":
                    self.manager.public_status.return_value.update(status="unverified", findings=[
                        {"code": "legacy-private-state", "message": "private legacy journal"}])
                self.manager.public_plan.side_effect = [self.report(action), self.report("unchanged")]
                self.assertEqual(setup.apply(), 0)
                self.assertFalse(self.live_roots)
        self.assertEqual(self.sudo.call_count, 2)
        self.assertIn("GDM registration verified", self.output.getvalue())
        self.assertIn("./sparkwerx sessions verify", self.output.getvalue())
        self.assertIn(f"sessions greeter plan --bundle {self.greeter}", self.output.getvalue())

    def test_ready_registration_skips_operator_build_and_sudo(self):
        self.manager.public_plan.return_value = self.report("unchanged")
        self.assertEqual(setup.apply(), 0)
        self.build.assert_called_once_with("local-sessions")
        self.sudo.assert_not_called()
        self.assertIn("At GDM, check for Hyprland (SparkWerx) and Noctalia (Umbriel)", self.output.getvalue())
        self.assertIn("stock Ubuntu GNOME login", self.output.getvalue())
        self.assertNotIn("greeter apply --bundle", self.output.getvalue())

    def test_inactive_gdm_after_registration_routes_to_factory_recovery(self):
        inactive = dict(self.gdm, activeState="inactive")
        inactive["sessionRoute"] = setup.register.session_route(inactive)
        recovered = dict(self.report("unchanged"), gdm=inactive)
        self.manager.public_plan.side_effect = [self.report("register"), recovered]
        self.assertEqual(setup.apply(), 0)
        out = self.output.getvalue()
        self.assertIn("GDM reports inactive", out)
        self.assertIn("Restore factory graphical boot", out)
        self.assertIn("Verify a stock Ubuntu GNOME login and logout", out)
        self.assertIn("./sparkwerx sessions status", out)
        self.assertNotIn("At GDM, check for Hyprland", out)
        self.assertNotIn("greeter apply --bundle", out)

    def test_active_gdm_with_runtime_blocker_offers_guarded_trial_and_xorg_recovery(self):
        self.gdm.update(gdm3RuntimeConfig={"waylandEnable": "false"},
                        observedWaylandBlockers=["gdm3-runtime-config-disables-wayland"])
        self.gdm["sessionRoute"] = setup.register.session_route(self.gdm)
        self.manager.public_plan.return_value = self.report("unchanged")
        self.assertEqual(setup.apply(), 0)
        out = self.output.getvalue()
        self.assertIn("gdm3-runtime-config-disables-wayland", out)
        self.assertIn("verify a stock GNOME login through GDM", out)
        self.assertIn("separate administrative connection", out)
        self.assertIn(f'greeter apply --bundle {self.greeter} --console-ready', out)
        self.assertIn('"$operator" sessions greeter status', out)
        self.assertIn("At Noctalia Greeter, test Hyprland (SparkWerx) and Noctalia (Umbriel)", out)
        self.assertIn("plan finds Ubuntu on Xorg and its native Xorg tools", out)
        self.assertIn("distinct Ubuntu on Xorg", out)
        self.assertIn('echo "$XDG_SESSION_TYPE" prints x11', out)
        sequence = [
            "After every successful trial",
            '"$operator" sessions greeter rollback',
            "Verify the stock GNOME login again after rollback",
            "start a fresh trial",
            'session_id="$(loginctl show-seat seat0 --property=ActiveSession --value)"',
            'confirm --session-id "$session_id" --desktop-visible',
        ]
        cursor = 0
        for step in sequence:
            position = out.find(step, cursor)
            self.assertGreaterEqual(position, cursor, step)
            cursor = position + len(step)
        self.assertNotIn("At GDM, check for Hyprland", out)
        self.sudo.assert_not_called()

    def test_unknown_or_unmet_wayland_prerequisites_offer_inspection(self):
        for action in ("resolve-wayland-prerequisites", "inspect-gdm", "unexpected-future-route"):
            with self.subTest(action=action):
                self.gdm.update(sessionRoute={"action": action, "reasons": []})
                self.manager.public_plan.return_value = self.report("unchanged")
                self.assertEqual(setup.apply(), 0)
        out = self.output.getvalue()
        self.assertIn("./sparkwerx sessions preflight", out)
        self.assertNotIn("greeter apply --bundle", out)
        self.assertNotIn("At GDM, check for Hyprland", out)

    def test_missing_greeter_or_blocked_candidate_cannot_register(self):
        self.manager.public_plan.return_value = dict(self.report("blocked"), findings=[
            {"code": "candidate-unverified", "message": "selected package is incomplete"}])
        self.assertEqual(setup.apply(), 1)
        self.assertIn("selected package is incomplete", self.output.getvalue())
        self.manager.public_plan.return_value = self.report("register")
        self.greeter_link.unlink()
        self.assertEqual(setup.plan(), "insufficient")
        self.assertEqual(setup.apply(), 1)
        self.sudo.assert_not_called()

    def test_post_apply_drift_and_failed_privilege_do_not_claim_registration(self):
        for after in (self.report("register"), dict(self.report("unchanged"), current="/nix/store/other"),
                      dict(self.report("unchanged"), currentVerified=False)):
            with self.subTest(after=after):
                self.manager.public_plan.side_effect = [self.report("register"), after]
                self.assertEqual(setup.apply(), 1)
        self.manager.public_plan.side_effect = [self.report("register")]
        self.sudo.side_effect = subprocess.CalledProcessError(1, "sudo")
        self.assertEqual(setup.apply(), 1)
        self.assertNotIn("GDM registration verified", self.output.getvalue())
        self.assertFalse(self.live_roots)


if __name__ == "__main__":
    unittest.main()
