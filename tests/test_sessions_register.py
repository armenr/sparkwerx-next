"""Registration contract tests using isolated Ubuntu and Nix directory fixtures."""

import contextlib
import io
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
            patch.object(register.os, "geteuid", return_value=0),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(register.main(["status"]), 0)
        self.assertIn('"status": "unregistered"', output.getvalue())
        self.assertFalse(self.host.present(register.STATE))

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
