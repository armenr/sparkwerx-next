"""Registration contract tests using isolated Ubuntu and Nix directory fixtures."""

import contextlib
import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sessions import greeter, lock, register

A = "/nix/store/" + "a" * 32 + "-sparkwerx-local-sessions"
B = "/nix/store/" + "b" * 32 + "-sparkwerx-local-sessions"
FACTORY = Path("/usr/share/xsessions/ubuntu.desktop")
VENDOR_PORTAL = Path("/usr/share/xdg-desktop-portal/portals/gnome.portal")
GDM_CONFIG = Path("/etc/gdm3/custom.conf")
RUNTIME_CONFIG = Path("/run/gdm/custom.conf")
GDM3_RUNTIME_CONFIG = Path("/run/gdm3/custom.conf")
DRM = Path("/sys/module/nvidia_drm/parameters/modeset")
PRIVATE = "irrelevant fixture setting"


class Fixture(register.Host):
    def __init__(self, root):
        super().__init__(root, owner=os.geteuid())
        for directory in register.ASSET_DIRECTORIES:
            self.path(register.SYSTEM_SHARE / directory).mkdir(
                parents=True, exist_ok=True
            )
        self.path(register.GC_ROOTS.parent).mkdir(parents=True)
        self.path(register.STATE.parent).mkdir(parents=True)
        self.write(FACTORY, "[Desktop Entry]\nName=Ubuntu\nTryExec=gnome-session\n")
        self.write(
            VENDOR_PORTAL,
            "[portal]\nDBusName=org.freedesktop.impl.portal.desktop.gnome\n",
        )
        self.write(GDM_CONFIG, f"[daemon]\n# {PRIVATE}\nAutomaticLoginEnable=false\n")
        self.write(DRM, "Y\n")
        self.calls = []
        self.failure = None
        self.fail_link = None

    def write(self, path, text, mode=0o644):
        path = self.path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)

    def bundle(self, bundle):
        for session, label in register.ENTRIES.items():
            desktop = {"hyprland": "Hyprland;", "noctalia": "Umbriel;"}[session]
            wrapper = f"{bundle}/bin/sparkwerx-session-{session}"
            self.write(wrapper, "#!/bin/sh\nexit 99\n", mode=0o555)
            self.write(
                f"{bundle}/share/wayland-sessions/{register.menu_name(session)}",
                "[Desktop Entry]\nType=Application\n"
                f"Name={label}\nDesktopNames={desktop}\nExec={wrapper}\nTryExec={wrapper}\n",
                mode=0o444,
            )
        self.write(
            f"{bundle}/bin/sparkwerx-session-verify", "#!/bin/sh\nexit 98\n", mode=0o555
        )
        for name, metadata, service in zip(
            register.PORTAL_MODELS,
            register.PORTAL_METADATA,
            register.PORTAL_SERVICES,
        ):
            wrapper = f"{bundle}/bin/sparkwerx-portal-{name}"
            self.write(wrapper, "#!/bin/sh\nexit 99\n", mode=0o555)
            self.write(
                Path(bundle) / "share" / metadata,
                "[portal]\n"
                f"DBusName={service.stem}\nInterfaces=org.freedesktop.impl.portal.Screenshot;\n",
                mode=0o444,
            )
            self.write(
                Path(bundle) / "share" / service,
                f"[D-BUS Service]\nName={service.stem}\nExec={wrapper}\n",
                mode=0o444,
            )
        for file in register.PORTAL_PREFERENCES:
            self.write(
                Path(bundle) / "share" / file, "[preferred]\ndefault=gtk\n", mode=0o444
            )
        top = self.path(bundle)
        for directory in top.rglob("*"):
            if directory.is_dir():
                directory.chmod(0o555)
        top.chmod(0o555)
        return top

    def repair_permissions(self):
        # Read-only store fixture directories need owner-write for deletion.
        for location in self.path(register.STORE).glob("**/*"):
            if location.is_dir():
                location.chmod(0o755)

    def nix(self, *args):
        self.calls.append(args)
        if args[0] == "--check-validity":
            return
        if args[0] != "--add-root" or args[2] != "--realise":
            raise AssertionError("unexpected store operation")
        self.path(args[1]).symlink_to(args[3])

    def set_link(self, name, old, new):
        super().set_link(name, old, new)
        if self.fail_link == name:
            self.fail_link = None
            raise self.failure


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.host = Fixture(Path(temporary.name))
        self.addCleanup(self.host.repair_permissions)
        self.registration = register.Registration(self.host)
        self.bundle_a = self.host.bundle(A)
        self.bundle_b = self.host.bundle(B)
        self.factory = self.host.path(FACTORY).read_bytes()
        self.terminal = self.host.path(GDM_CONFIG).read_bytes()
        self.portal = self.host.path(VENDOR_PORTAL).read_bytes()

    def assert_stock(self):
        self.assertEqual(self.host.path(FACTORY).read_bytes(), self.factory)
        self.assertEqual(self.host.path(GDM_CONFIG).read_bytes(), self.terminal)
        self.assertEqual(self.host.path(VENDOR_PORTAL).read_bytes(), self.portal)

    def assert_links(self, active):
        for asset in register.ASSETS:
            found = self.host.link(register.SYSTEM_SHARE / asset)
            self.assertEqual(found, register.asset_target(asset) if active else None)

    def open_file(self, name):
        path = self.host.path(name)
        path.chmod(0o644)
        return path

    def test_plan_checks_real_bundle_layout_and_reports_read_only_gdm_policy(self):
        alias = self.host.root / "result"
        alias.symlink_to(self.bundle_a)
        self.host.write(
            RUNTIME_CONFIG,
            "[daemon]\nWaylandEnable=false\nPreferredDisplayServer=xorg\n",
        )
        result = self.registration.plan(alias)
        self.assertEqual(result["candidate"], A)
        self.assertEqual(result["factoryEntries"], [str(FACTORY)])
        self.assertEqual(len(result["entries"]), 2)
        self.assertEqual(len(result["portalAssets"]), 8)
        self.assertFalse(result["gdm"]["liveMenuVerified"])
        self.assertEqual(result["gdm"]["gdmRuntimeConfig"]["waylandEnable"], "false")
        self.assertEqual(result["gdm"]["nvidiaDrmModeset"], "Y")
        self.assertEqual(
            result["gdm"]["observedWaylandBlockers"],
            ["gdm-runtime-config-disables-wayland", "xwayland-unavailable"],
        )
        self.assertNotIn(PRIVATE, str(result))
        self.assertFalse(self.host.present(register.STATE))
        self.assertFalse(self.host.present(register.GC_ROOTS))
        self.assertEqual(self.host.calls, [("--check-validity", A)])
        self.assert_links(False)
        self.assert_stock()

    def test_xorg_preference_routes_inactive_and_active_gdm_differently(self):
        self.host.write("/usr/bin/Xwayland", "#!/bin/sh\n", mode=0o755)
        self.host.write(GDM3_RUNTIME_CONFIG, "[daemon]\nPreferredDisplayServer=xorg\n")
        for state, expected in (
            ("inactive", "recover-factory-gdm"),
            ("failed", "recover-factory-gdm"),
            ("not-found", "recover-factory-gdm"),
            ("unknown", "inspect-gdm"),
            ("activating", "inspect-gdm"),
            ("active", "verify-at-gdm"),
        ):
            with (
                self.subTest(activity=state),
                patch.object(self.host, "gdm_activity", return_value=state),
            ):
                evidence = self.registration.public_status()["gdm"]
                route = evidence["sessionRoute"]
                self.assertEqual(route["action"], expected)
                self.assertIn("gdm-prefers-xorg", route["reasons"])
                self.assertFalse(evidence["liveMenuVerified"])
                self.assertEqual(
                    self.registration.public_plan(self.bundle_a)["gdm"], evidence
                )
        self.assertFalse(self.host.present(register.STATE))
        self.assert_stock()

    def test_active_gdm_policy_block_offers_only_guarded_alternate_with_fallback(self):
        self.host.write("/usr/bin/Xwayland", "#!/bin/sh\n", mode=0o755)
        self.host.write(GDM_CONFIG, "[daemon]\nWaylandEnable=true\n")
        runtime = "[daemon]\nWaylandEnable=false\nPreferredDisplayServer=xorg\n"
        self.host.write(GDM3_RUNTIME_CONFIG, runtime)
        self.host.path(DRM).unlink()
        self.registration.change("register", self.bundle_a)
        with patch.object(self.host, "gdm_activity", return_value="active"):
            result = self.registration.public_status()
        self.assertTrue(result["currentVerified"])
        self.assertFalse(result["gdm"]["liveMenuVerified"])
        route = result["gdm"]["sessionRoute"]
        self.assertEqual(route["action"], "offer-guarded-greetd")
        with patch.object(greeter.Host, "registration", return_value=self.registration):
            self.assertTrue(greeter.Host().gdm_requires_xorg())
        self.assertIn("gdm3-runtime-config-disables-wayland", route["reasons"])
        self.assertIn("nvidia-drm-modeset-unverified", route["reasons"])
        self.assertIn("native-gdm-fallback-required", route["reasons"])
        self.assertIn("guarded-greetd-login-unverified", route["reasons"])
        self.assertEqual(self.host.path(GDM3_RUNTIME_CONFIG).read_text(), runtime)

    def test_live_driver_and_missing_xwayland_precede_a_greeter_trial(self):
        self.host.write(GDM3_RUNTIME_CONFIG, "[daemon]\nWaylandEnable=false\n")
        self.host.write(DRM, "N\n")
        with patch.object(self.host, "gdm_activity", return_value="active"):
            route = self.registration.public_status()["gdm"]["sessionRoute"]
            self.assertEqual(route["action"], "resolve-wayland-prerequisites")
            self.assertIn("nvidia-drm-modeset-off", route["reasons"])
            self.assertIn("xwayland-unavailable", route["reasons"])
            self.host.write(DRM, "Y\n")
            route = self.registration.public_status()["gdm"]["sessionRoute"]
            self.assertEqual(route["action"], "resolve-wayland-prerequisites")
            self.assertNotIn("nvidia-drm-modeset-off", route["reasons"])
            self.assertIn("xwayland-unavailable", route["reasons"])

    def test_runtime_permission_overrides_static_disable_and_conflicting_runtime_needs_check(
        self,
    ):
        self.host.write("/usr/bin/Xwayland", "#!/bin/sh\n", mode=0o755)
        self.host.write(GDM_CONFIG, "[daemon]\nWaylandEnable=false\n")
        self.host.write(GDM3_RUNTIME_CONFIG, "[daemon]\nWaylandEnable=true\n")
        with patch.object(self.host, "gdm_activity", return_value="active"):
            route = self.registration.public_status()["gdm"]["sessionRoute"]
            self.assertEqual(route["action"], "verify-at-gdm")
            self.assertIn("gdm-runtime-enables-wayland", route["reasons"])
            with patch.object(
                greeter.Host, "registration", return_value=self.registration
            ):
                self.assertFalse(greeter.Host().gdm_requires_xorg())
            self.host.write(RUNTIME_CONFIG, "[daemon]\nWaylandEnable=false\n")
            route = self.registration.public_status()["gdm"]["sessionRoute"]
            self.assertEqual(route["action"], "inspect-gdm")
            self.assertIn("gdm-wayland-policy-conflict", route["reasons"])
            with patch.object(
                greeter.Host, "registration", return_value=self.registration
            ):
                with self.assertRaisesRegex(
                    greeter.GreeterError, "inspect the effective"
                ):
                    greeter.Host().gdm_requires_xorg()

    def test_register_unregistered_rollback_and_reregister_keep_the_store_root(self):
        result = self.registration.change("register", self.bundle_a)
        self.assertEqual(result["status"], "registered")
        self.assertEqual(result["current"], A)
        self.assertEqual(self.host.link(self.host.pin_path(A)), A)
        self.assertEqual(self.host.link(register.CURRENT), A)
        self.assertEqual(
            stat.S_IMODE(self.host.path(register.RECORD).stat().st_mode), 0o600
        )
        self.assert_links(True)
        self.assert_stock()
        result = self.registration.change("unregister")
        self.assertEqual(result["status"], "unregistered")
        self.assertIsNone(result["current"])
        self.assertEqual(result["previous"], A)
        self.assertEqual(self.host.link(self.host.pin_path(A)), A)
        self.assert_links(False)
        self.assert_stock()
        self.assertEqual(self.registration.change("rollback")["current"], A)
        self.assert_links(True)
        self.assertEqual(sum(row[0] == "--add-root" for row in self.host.calls), 1)

    def test_upgrade_swaps_single_pointer_and_can_roll_back(self):
        self.registration.change("register", self.bundle_a)
        before = {
            asset: self.host.path(register.SYSTEM_SHARE / asset).lstat().st_ino
            for asset in register.ASSETS
        }
        result = self.registration.change("register", self.bundle_b)
        self.assertEqual((result["current"], result["previous"]), (B, A))
        self.assertEqual(result["retained"], [A, B])
        self.assertEqual(self.registration.plan(self.bundle_b)["action"], "unchanged")
        self.assertEqual(self.registration.change("rollback")["current"], A)
        after = {
            asset: self.host.path(register.SYSTEM_SHARE / asset).lstat().st_ino
            for asset in register.ASSETS
        }
        self.assertEqual(after, before)
        self.assert_links(True)
        self.assert_stock()

    def test_foreign_service_file_blocks_registration_before_pin_or_entry_writes(self):
        name = register.SYSTEM_SHARE / register.PORTAL_SERVICES[1]
        self.host.write(name, "foreign portal")
        with self.assertRaisesRegex(
            register.RegistrationError, r"/usr/share/dbus-1/services/"
        ):
            self.registration.change("register", self.bundle_a)
        self.assertEqual(self.host.path(name).read_text(), "foreign portal")
        self.assertFalse(self.host.present(register.STATE))
        self.assertFalse(self.host.present(register.GC_ROOTS))
        self.assert_stock()

    def test_bad_desktop_tryexec_or_portal_dbus_wrapper_refuses_store_export(self):
        for relative, old, new in (
            (
                register.DESKTOP_ASSETS[0],
                f"TryExec={A}/bin/sparkwerx-session-hyprland",
                "TryExec=/usr/bin/true",
            ),
            (
                register.PORTAL_SERVICES[0],
                f"Exec={A}/bin/sparkwerx-portal-hyprland",
                "Exec=/usr/bin/true",
            ),
            (register.PORTAL_PREFERENCES[0], "default=gtk", "bad=gtk"),
        ):
            with self.subTest(relative=relative):
                name = Path(A) / "share" / relative
                path = self.open_file(name)
                original = path.read_text()
                path.write_text(original.replace(old, new))
                path.chmod(0o444)
                with self.assertRaises(register.RegistrationError):
                    self.registration.plan(self.bundle_a)
                path.chmod(0o644)
                path.write_text(original)
                path.chmod(0o444)
        self.assert_links(False)

    def test_marked_foreign_gc_root_and_shadow_desktop_id_are_preserved(self):
        root = self.host.path(register.GC_ROOTS)
        root.mkdir()
        candidate = self.host.path(self.host.pin_path(A))
        candidate.symlink_to(A)
        with self.assertRaisesRegex(
            register.RegistrationError, "GC root already exists"
        ):
            self.registration.plan(self.bundle_a)
        self.assertEqual(os.readlink(candidate), A)
        candidate.unlink()
        other = Path("/usr/local/share/wayland-sessions/sparkwerx-hyprland.desktop")
        self.host.write(other, "a locally owned entry")
        with self.assertRaisesRegex(
            register.RegistrationError, "conflicting GDM identifier"
        ):
            self.registration.plan(self.bundle_a)
        self.assertEqual(self.host.path(other).read_text(), "a locally owned entry")

    def test_partial_publication_is_recovered_after_interruption(self):
        self.host.fail_link = register.SYSTEM_SHARE / register.PORTAL_PREFERENCES[0]
        self.host.failure = SystemExit(9)
        with self.assertRaises(SystemExit):
            self.registration.change("register", self.bundle_a)
        self.assertEqual(self.registration.status()["status"], "recovery-required")
        with self.assertRaisesRegex(register.RegistrationError, "interrupted"):
            self.registration.change("unregister")
        self.assertEqual(self.registration.change("rollback")["status"], "unregistered")
        self.assert_links(False)
        self.assertEqual(self.host.link(self.host.pin_path(A)), A)
        self.assert_stock()

    def test_failed_upgrade_automatically_restores_original_selection(self):
        self.registration.change("register", self.bundle_a)
        self.host.fail_link = register.CURRENT
        self.host.failure = OSError("injected after selection")
        with self.assertRaises(OSError):
            self.registration.change("register", self.bundle_b)
        self.assertEqual(self.registration.status()["current"], A)
        self.assert_links(True)
        self.assert_stock()

    def test_mutation_refuses_to_remove_a_foreign_replacement(self):
        self.registration.change("register", self.bundle_a)
        asset = register.SYSTEM_SHARE / register.DESKTOP_ASSETS[0]
        self.host.path(asset).unlink()
        self.host.path(asset).symlink_to("/var/lib/foreign/current")
        with self.assertRaisesRegex(register.RegistrationError, "foreign or missing"):
            self.registration.change("unregister")
        self.assertEqual(self.host.link(asset), "/var/lib/foreign/current")
        self.assertEqual(self.host.link(register.CURRENT), A)
        self.assert_stock()

    def test_status_dispatch_reads_policy_without_mutation(self):
        with (
            patch.object(register, "Host", return_value=self.host),
            patch.object(self.host, "platform", return_value=None),
            patch.object(register.os, "geteuid", return_value=1000),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(register.main(["status"]), 0)
        self.assertIn('"status": "unregistered"', output.getvalue())
        self.assertFalse(self.host.present(register.STATE))

    def test_unsupported_host_returns_inspectable_json_with_unknown_gdm(self):
        with (
            patch.object(register, "Host", return_value=self.host),
            patch.object(
                self.host,
                "platform",
                side_effect=register.RegistrationError("not Ubuntu"),
            ),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(register.main(["plan", str(self.bundle_a)]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["action"], "blocked")
        self.assertEqual(result["gdm"]["activeState"], "unknown")
        self.assertEqual(result["gdm"]["sessionRoute"]["action"], "inspect-gdm")
        self.assertEqual(result["findings"][0]["code"], "platform-unverified")

    def test_unprivileged_plan_reports_preflight_and_then_exact_registered_rerun(self):
        def plan():
            with (
                patch.object(register, "Host", return_value=self.host),
                patch.object(self.host, "platform", return_value=None),
                patch.object(register.os, "geteuid", return_value=1000),
                patch.object(self.host, "load_record", side_effect=PermissionError),
                contextlib.redirect_stdout(io.StringIO()) as output,
            ):
                self.assertEqual(register.main(["plan", str(self.bundle_a)]), 0)
            return json.loads(output.getvalue())

        preview = plan()
        self.assertEqual(
            (preview["status"], preview["action"]), ("unregistered", "register")
        )
        self.assertEqual(preview["candidate"], A)
        self.assertEqual(preview["factoryEntries"], [str(FACTORY)])
        self.assertFalse(self.host.present(register.STATE))
        self.registration.change("register", self.bundle_a)
        receipt = self.host.path(register.RECEIPT)
        self.assertEqual(stat.S_IMODE(receipt.stat().st_mode), 0o644)
        snapshot = receipt.stat().st_mtime_ns
        rerun = plan()
        self.assertEqual(
            (rerun["status"], rerun["action"]), ("registered", "unchanged")
        )
        self.assertEqual(rerun["current"], A)
        self.assertTrue(rerun["currentVerified"])
        self.assertFalse(rerun["findings"])
        self.assertEqual(receipt.stat().st_mtime_ns, snapshot)

    def test_public_receipt_detects_drift_in_selection_pin_assets_and_vendor_entry(
        self,
    ):
        self.registration.change("register", self.bundle_a)
        self.host.path(register.CURRENT).unlink()
        self.host.path(register.CURRENT).symlink_to(B)
        self.host.path(self.host.pin_path(A)).unlink()
        missing = register.SYSTEM_SHARE / register.DESKTOP_ASSETS[0]
        foreign = register.SYSTEM_SHARE / register.PORTAL_SERVICES[0]
        self.host.path(missing).unlink()
        self.host.path(foreign).unlink()
        self.host.write(foreign, PRIVATE)
        self.host.path(FACTORY).unlink()
        with patch.object(self.host, "load_record", side_effect=PermissionError):
            report = self.registration.public_plan(self.bundle_b)
        self.assertEqual((report["status"], report["action"]), ("drifted", "blocked"))
        self.assertEqual(report["current"], B)
        self.assertEqual(report["expectedCurrent"], A)
        self.assertFalse(report["currentVerified"])
        issues = {item["code"] for item in report["findings"]}
        self.assertTrue(
            {
                "selection-drift",
                "missing-asset",
                "foreign-asset",
                "missing-gc-root",
                "missing-factory-session",
            }
            <= issues
        )
        self.assertNotIn(PRIVATE, str(report))

    def test_legacy_private_registration_requires_authorized_idempotent_reconciliation(
        self,
    ):
        self.registration.change("register", self.bundle_a)
        self.host.path(register.RECEIPT).unlink()
        with patch.object(self.host, "load_record", side_effect=PermissionError):
            legacy = self.registration.public_plan(self.bundle_a)
        self.assertEqual(
            (legacy["status"], legacy["action"]), ("unverified", "reconcile")
        )
        self.assertEqual(legacy["current"], A)
        self.assertFalse(legacy["currentVerified"])
        self.assertFalse(self.host.present(register.RECEIPT))
        missing = register.SYSTEM_SHARE / register.DESKTOP_ASSETS[0]
        self.host.path(missing).unlink()
        blocked = self.registration.public_plan(self.bundle_a)
        self.assertEqual(blocked["action"], "blocked")
        self.assertIn("missing-asset", {item["code"] for item in blocked["findings"]})
        self.host.path(missing).symlink_to(
            register.asset_target(register.DESKTOP_ASSETS[0])
        )
        self.registration.change("register", self.bundle_a)
        self.assertTrue(self.registration.public_status()["currentVerified"])
        self.assertEqual(sum(row[0] == "--add-root" for row in self.host.calls), 1)

    def test_pending_publication_is_visible_before_any_private_transaction(self):
        with patch.object(self.host, "write_record", side_effect=SystemExit(9)):
            with self.assertRaises(SystemExit):
                self.registration.change("register", self.bundle_a)
        self.assertFalse(self.host.present(register.RECORD))
        self.assertEqual(
            self.registration.public_status()["status"], "recovery-required"
        )
        self.registration.change("rollback")
        self.assertEqual(self.registration.public_status()["status"], "unregistered")
        self.assert_links(False)

    def test_receipt_recovery_preserves_the_latest_completed_private_registration(self):
        self.registration.change("register", self.bundle_a)
        write = self.host.write_receipt

        def interrupted(record):
            if record["pending"] is None and record["current"] == B:
                raise SystemExit(9)
            write(record)

        with patch.object(self.host, "write_receipt", side_effect=interrupted):
            with self.assertRaises(SystemExit):
                self.registration.change("register", self.bundle_b)
        self.assertEqual(
            self.registration.public_status()["status"], "recovery-required"
        )
        self.assertEqual(self.registration.change("rollback")["current"], B)
        self.assertTrue(self.registration.public_status()["currentVerified"])
        self.assertEqual(self.registration.change("rollback")["current"], A)

    def test_gdm_activity_distinguishes_active_inactive_missing_and_unknown(self):
        def completed(load, active, code=0):
            return subprocess.CompletedProcess(
                [], code, stdout=f"LoadState={load}\nActiveState={active}\n", stderr=""
            )

        missing = completed("not-found", "inactive", 4)
        for replies, expected, units in (
            ([completed("loaded", "active")], "active", ["gdm.service"]),
            (
                [missing, completed("loaded", "inactive")],
                "inactive",
                ["gdm.service", "gdm3.service"],
            ),
            ([missing, missing], "not-found", ["gdm.service", "gdm3.service"]),
            ([completed("error", "inactive")], "unknown", ["gdm.service"]),
            ([PermissionError()], "unknown", ["gdm.service"]),
        ):
            with (
                self.subTest(expected=expected),
                patch.object(
                    register.subprocess,
                    "run",
                    side_effect=replies,
                ) as run,
            ):
                self.assertEqual(self.host.gdm_activity(), expected)
                self.assertEqual(
                    [call.args[0][-1] for call in run.call_args_list], units
                )
                self.assertIn("--system", run.call_args.args[0])

    def test_dispatch_checks_greeter_ownership_before_writing_any_registration(self):
        guard = greeter.GreeterError(
            "restore vendor GDM before modifying the registered set"
        )
        with (
            patch.object(register, "Host", return_value=self.host),
            patch.object(self.host, "platform", return_value=None),
            patch.object(register.os, "geteuid", return_value=0),
            patch.object(lock, "host_lock", side_effect=contextlib.nullcontext),
            patch.object(
                greeter, "require_registration_idle", side_effect=guard
            ) as inspect,
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            self.assertEqual(register.main(["register", str(self.bundle_a)]), 1)
        inspect.assert_called_once_with()
        self.assertIn("restore vendor GDM", error.getvalue())
        self.assertFalse(self.host.present(register.STATE))
        self.assertFalse(self.host.present(register.GC_ROOTS))

    def test_accepts_ubuntu_owned_nix_client_and_disables_substitution(self):
        self.host.write("/usr/bin/nix", "#!/bin/sh\n", mode=0o755)
        self.host.path(register.UBUNTU_NIX_STORE).symlink_to("nix")
        host = register.Host(self.host.root, owner=self.host.owner)
        completed = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with patch.object(register.subprocess, "run", return_value=completed) as run:
            host.nix("--check-validity", A)
        expected = [
            str(host.path(register.UBUNTU_NIX_STORE)),
            "--store",
            "daemon",
            "--check-validity",
            A,
        ]
        self.assertEqual(run.call_args.args[0], expected)
        self.assertEqual(
            run.call_args.kwargs["executable"], str(host.path("/usr/bin/nix"))
        )
        self.assertIn("substitute = false", run.call_args.kwargs["env"]["NIX_CONFIG"])


if __name__ == "__main__":
    unittest.main()
