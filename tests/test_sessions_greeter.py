"""Exercise local greeter ownership without changing the host display manager."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sessions import greeter


BUNDLE = "/nix/store/" + "7" * 32 + "-sparkwerx-session-greeter-1.7.1"
GUI = "/nix/store/" + "6" * 32 + "-noctalia-greeter-1.7.1/bin/noctalia-greeter-session"
FACTORY = "/usr/lib/systemd/system/gdm.service"
PAM_BYTES = b"#%PAM-1.0\n@include login\n"


class Fixture(greeter.Host):
    def __init__(self, root):
        super().__init__(root, os.geteuid())
        self.events = []
        self.running = {"gdm.service"}
        self.timers = set()
        self.fail_start = False
        self.boot_id = "1" * 32
        self.active_login = {}
        self.console_busy = False
        self.registration_ready = True
        self.graphics_ready = True
        self.login_during_preparation = False
        self.gdm_xorg = False
        for item in (greeter.GCREL.parent, greeter.SELECTOR.parent, greeter.PAM[0].parent,
                     greeter.STATE.parent, greeter.LOCK.parent, greeter.NATIVE_SELECTOR.parent):
            self.path(item).mkdir(parents=True, exist_ok=True)
        self.path(greeter.SELECTOR).symlink_to(FACTORY)
        self.path(greeter.NATIVE_SELECTOR).write_text(greeter.GDM_EXEC + "\n")
        self.path("/etc/pam.d/login").write_bytes(PAM_BYTES)
        stock = self.path("/usr/share/wayland-sessions/ubuntu.desktop")
        stock.parent.mkdir(parents=True)
        stock.write_text("[Desktop Entry]\nName=Ubuntu\nType=Application\nExec=/usr/bin/gnome-session --session=ubuntu\n")
        stock_xorg = self.path(greeter.UBUNTU_XORG)
        stock_xorg.parent.mkdir(parents=True)
        stock_xorg.write_text("[Desktop Entry]\nName=Ubuntu on Xorg\nType=Application\n"
                              "Exec=env GNOME_SHELL_SESSION_MODE=ubuntu /usr/bin/gnome-session --session=ubuntu\n")
        for tool in (*greeter.XORG_TOOLS, "/usr/bin/gnome-session", "/usr/bin/gnome-shell"):
            binary = self.path(tool)
            binary.parent.mkdir(parents=True, exist_ok=True)
            binary.touch(mode=0o755)
        store = self.path(BUNDLE)
        store.mkdir(parents=True)
        for name in greeter.SUPPORTED:
            target = store / name
            target.write_text("[Desktop Entry]\nName=SparkWerx desktop\nType=Application\nExec=/nix/store/session/bin/start\n")
            stock.with_name(name).symlink_to(target)
        package_dir = store / "share/sparkwerx"
        (package_dir / "pam").mkdir(parents=True)
        for name in ("user", "greeter"):
            (package_dir / "pam" / name).write_bytes(PAM_BYTES)
        scope = f"{BUNDLE}/share/sparkwerx/pam/session-env.conf"
        search = f"{BUNDLE}/bin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        (package_dir / "pam/session-env.conf").write_text(f"PATH DEFAULT={search} OVERRIDE={search}\n")
        (package_dir / "pam/user").write_bytes(PAM_BYTES + f"\nsession required pam_env.so conffile={scope} readenv=0\n".encode())
        (package_dir / "greeter.json").write_text(f'{{"schema":1,"greeter":"{GUI}","nativeXorg":"/usr/bin/X"}}')
        bridge = store / "bin/noctalia-greeter-xsession"
        bridge.parent.mkdir()
        bridge.touch(mode=0o755)
        executable = self.path(GUI)
        executable.parent.mkdir(parents=True)
        executable.touch(mode=0o755)

    def platform(self):
        pass

    def boot(self):
        return self.boot_id

    def clock_ticks(self):
        return 100

    def identity(self):
        self.events.append("identity")

    def idle(self):
        greeter.require(not self.console_busy, "close the desktop first")

    def arm(self, record):
        super().arm(record)
        if self.login_during_preparation:
            self.console_busy = True

    def settled_registration(self):
        greeter.require(self.registration_ready, "finish or recover native session registration before switching greeters")

    def gdm_requires_xorg(self):
        return self.gdm_xorg

    def prove_graphics(self, uid, identifier, kind, start_ticks):
        greeter.require(self.graphics_ready and start_ticks == 100, "no live compositor for the verified login")
        return "gnome-shell"

    def session(self, identifier):
        self.assert_session(identifier)
        return self.active_login

    def assert_session(self, identifier):
        greeter.require(identifier == "c5", "unexpected session in fixture")

    def unit(self, name):
        if name == "display-manager.service":
            name = Path(self.link(greeter.SELECTOR)).name
        if name == "gdm3.service":
            name = "gdm.service"
        if name == "gdm.service":
            fragment = FACTORY
        elif name == greeter.UNIT and self.path(greeter.UNIT_PATH).exists():
            fragment = str(self.path(greeter.UNIT_PATH))
        elif name.endswith(".timer") and name in self.timers:
            return {"LoadState": "loaded", "ActiveState": "active", "SubState": "waiting"}
        else:
            return {"LoadState": "not-found", "ActiveState": "inactive"}
        return {"Id": name, "LoadState": "loaded", "FragmentPath": fragment,
                "ActiveState": "active" if name in self.running else "inactive"}

    def command(self, program, *args, check=True):
        if program == "/lib/ld-linux-aarch64.so.1":
            return "libpam.so.0 => /lib/aarch64-linux-gnu/libpam.so.0"
        if program == "/usr/bin/systemd-run":
            unit = next(value.split("=", 1)[1] for value in args if value.startswith("--unit="))
            self.events.append("arm")
            self.timers.add(unit + ".timer")
            return ""
        self.events.append(args)
        if args == ("get-default",):
            return "graphical.target"
        if args == ("daemon-reload",):
            return ""
        if args == ("start", greeter.UNIT):
            if not self.timer_waiting(self.record()):
                raise AssertionError("no recovery timer before GDM is stopped")
            self.running.discard("gdm.service")
            if self.fail_start:
                raise greeter.GreeterError("simulated greetd failure after GDM stop")
            self.running.add(greeter.UNIT)
            return ""
        if args[0] == "start":
            self.running.add("gdm.service" if args[1] == "gdm3.service" else args[1])
            return ""
        if args[0] == "stop":
            self.running.discard(args[1])
            self.timers.discard(args[1])
            return ""
        raise AssertionError((program, args, check))

    def physical_login(self):
        self.active_login = {"Seat": "seat0", "Class": "user", "Remote": "no", "VTNr": "1", "Active": "yes",
                             "Service": greeter.USER_PAM, "Scope": "session-c5.scope", "Name": "operator",
                             "User": "1000", "Type": "wayland"}


class GreeterTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.host = Fixture(Path(directory))

    def main(self, *args):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = greeter.main(args, self.host)
        return code, out.getvalue(), err.getvalue()

    def trial(self):
        code, _, error = self.main("apply", "--bundle", BUNDLE, "--console-ready")
        self.assertEqual(code, 0, error)
        return self.host.record()

    def assert_restored(self):
        self.assertIsNone(self.host.record())
        self.assertEqual(self.host.link(greeter.SELECTOR), FACTORY)
        self.assertEqual(self.host.regular(greeter.NATIVE_SELECTOR), b"/usr/sbin/gdm3\n")
        self.assertEqual(self.host.running, {"gdm.service"})
        self.assertEqual(self.host.timers, set())
        for path in (*greeter.MANAGED, greeter.GCREL):
            self.assertFalse(os.path.lexists(self.host.path(path)))

    def test_preview_never_installs_pam_unit_or_accounts(self):
        status, message, error = self.main("plan", "--bundle", BUNDLE)
        self.assertEqual(status, 0, error)
        self.assertIn("Ubuntu GDM is active", message)
        self.assertNotIn("identity", self.host.events)
        self.assertFalse(self.host.path(greeter.STATE).exists())

    def test_activation_refuses_an_interrupted_registration(self):
        self.host.registration_ready = False
        status, _, error = self.main("apply", "--bundle", BUNDLE, "--console-ready")
        self.assertEqual(status, 1)
        self.assertIn("registration", error)
        self.assertFalse(self.host.path(greeter.STATE).exists())

    def test_xorg_factory_policy_needs_native_tools_and_a_named_entry(self):
        self.host.gdm_xorg = True
        self.assertEqual(self.main("plan", "--bundle", BUNDLE)[0], 0)
        self.host.path("/usr/bin/startx").unlink()
        status, message, _ = self.main("plan", "--bundle", BUNDLE)
        self.assertEqual(status, 1)
        self.assertIn("missing native Xorg session tools (/usr/bin/startx)", message)
        self.assertIn("Rollback restores GDM's own session menu", message)
        self.assertEqual(self.main("apply", "--bundle", BUNDLE, "--console-ready")[0], 1)
        self.assert_restored()

    def test_an_installed_wayland_title_cannot_shadow_ubuntu_on_xorg(self):
        other = self.host.path("/usr/local/share/wayland-sessions/other.desktop")
        other.parent.mkdir(parents=True)
        other.write_text("[Desktop Entry]\nName=ubuntu on xorg\nExec=/usr/bin/something\n")
        self.assertIn("conflicts with another installed entry", self.host.xorg_finding())
        with other.open("a") as stream:
            stream.write("Hidden=true\n")
        self.assertIsNone(self.host.xorg_finding())

    def test_disabled_wayland_requires_a_fresh_visible_gnome_xorg_login(self):
        self.host.gdm_xorg = True
        self.assertTrue(self.trial()["requireXorg"])
        self.host.physical_login()
        self.host.gdm_xorg = False  # The factory runtime file can vanish while stopped.
        confirmation = ("confirm", "--session-id", "c5", "--desktop-visible")
        status, _, error = self.main(*confirmation)
        self.assertEqual(status, 1)
        self.assertIn("visible Ubuntu on Xorg login", error)
        self.assertEqual(self.host.link(greeter.SELECTOR), FACTORY)
        self.host.active_login["Type"] = "x11"
        self.assertEqual(self.main(*confirmation)[0], 0)
        self.assertEqual(self.host.record()["proof"]["type"], "x11")

    def test_selected_bundle_must_scope_the_xsession_helper_to_native_pam(self):
        self.host.path(BUNDLE + "/share/sparkwerx/pam/session-env.conf").write_text("PATH DEFAULT=/usr/bin\n")
        status, _, error = self.main("apply", "--bundle", BUNDLE, "--console-ready")
        self.assertEqual(status, 1)
        self.assertIn("cannot resolve the packaged X11 helper", error)
        self.assert_restored()

    def test_accepts_and_restores_nobles_actual_gdm3_alias(self):
        fragment = self.host.path(FACTORY)
        fragment.parent.mkdir(parents=True)
        fragment.touch()
        fragment.with_name("gdm3.service").symlink_to("gdm.service")
        self.host.path("/lib").symlink_to("usr/lib")
        original = "/lib/systemd/system/gdm3.service"
        selector = self.host.path(greeter.SELECTOR)
        selector.unlink()
        selector.symlink_to(original)
        self.assertEqual(self.main("status")[0], 0)
        self.trial()
        self.host.physical_login()
        self.assertEqual(self.main("confirm", "--session-id", "c5", "--desktop-visible")[0], 0)
        self.assertEqual(self.main("rollback")[0], 0)
        self.assertEqual(self.host.link(greeter.SELECTOR), original)

    def test_trial_generated_configs_and_rollback_worker(self):
        record = self.trial()
        self.assertEqual(self.host.link(greeter.SELECTOR), FACTORY)
        self.assertEqual(self.host.running, {greeter.UNIT})
        self.assertEqual(self.host.link(greeter.GCREL), BUNDLE)
        self.assertIn("trial active", self.main("status")[1])
        config = tomllib.loads(self.host.regular(greeter.CONFIG).decode())
        self.assertEqual(config["terminal"], {"vt": 1, "switch": True})
        self.assertNotIn("initial_session", config)
        self.assertEqual(config["general"]["service"], greeter.USER_PAM)
        self.assertEqual(config["default_session"]["service"], greeter.GREETER_PAM)
        self.assertIn("XDG_DATA_DIRS=/usr/local/share:/usr/share", config["default_session"]["command"])
        self.assertEqual(config["default_session"]["user"], greeter.USER)
        worker = subprocess.run([sys.executable, "-I", "-B", str(self.host.path(greeter.WORKER)), "--help"],
                                cwd=self.host.root, check=True, text=True, capture_output=True)
        self.assertIn("sparkwerx sessions greeter", worker.stdout)
        self.assertNotEqual(record["id"], "f" * 32)
        self.assertEqual(self.main("_rollback", "f" * 32)[0], 0)
        self.assertEqual(self.host.running, {greeter.UNIT})
        self.assertEqual(self.main("_rollback", record["id"])[0], 0)
        self.assert_restored()

    def test_confirm_rejects_remote_tty_and_another_login_manager(self):
        self.trial()
        for key, wrong in (("Remote", "yes"), ("Type", "tty"), ("VTNr", "2"),
                           ("User", "998"), ("Service", "gdm-password")):
            with self.subTest(key=key):
                self.host.physical_login()
                self.host.active_login[key] = wrong
                self.assertEqual(self.main("confirm", "--session-id", "c5", "--desktop-visible")[0], 1)
                self.assertEqual(self.host.link(greeter.SELECTOR), FACTORY)
        self.assertEqual(self.host.record()["phase"], "trial")

    def test_confirmed_alias_and_manual_factory_return(self):
        record = self.trial()
        self.host.physical_login()
        self.assertEqual(self.main("confirm", "--session-id", "c5", "--desktop-visible")[0], 0)
        self.assertEqual(self.host.link(greeter.SELECTOR), greeter.UNIT)
        self.assertEqual(self.host.regular(greeter.NATIVE_SELECTOR), b"/usr/sbin/gdm3\n")
        self.assertEqual(self.host.record()["phase"], "confirmed")
        self.assertEqual(self.host.record()["proof"], {
            "seat": "seat0", "vt": 1, "type": "wayland", "pam": greeter.USER_PAM,
            "compositor": "gnome-shell", "desktopVisible": True,
        })
        with self.assertRaisesRegex(greeter.GreeterError, "registered session set"):
            greeter.require_registration_idle(self.host)
        self.assertEqual(self.main("_rollback", record["id"])[0], 0)
        self.assertEqual(self.host.running, {greeter.UNIT})
        self.host.console_busy = True
        self.assertEqual(self.main("rollback")[0], 1)
        self.host.console_busy = False
        self.assertEqual(self.main("rollback")[0], 0)
        self.assert_restored()
        greeter.require_registration_idle(self.host)

    def test_immediate_failure_rolls_back_after_gdm_stopped(self):
        self.host.fail_start = True
        code, _, error = self.main("apply", "--bundle", BUNDLE, "--console-ready")
        self.assertEqual(code, 1)
        self.assertIn("simulated greetd failure", error)
        self.assert_restored()

    def test_aborts_if_a_vendor_login_appears_after_the_guard_armed(self):
        self.host.login_during_preparation = True
        code, _, error = self.main("apply", "--bundle", BUNDLE, "--console-ready")
        self.assertEqual(code, 1)
        self.assertIn("close the desktop", error)
        self.assertNotIn(("start", greeter.UNIT), self.host.events)
        self.assert_restored()

    def test_unconfirmed_reboot_keeps_gdm_and_cleanup_is_repeatable(self):
        self.trial()
        self.host.boot_id = "2" * 32
        self.host.running = {"gdm.service"}
        self.host.timers.clear()
        self.host.physical_login()
        self.assertEqual(self.main("confirm", "--session-id", "c5", "--desktop-visible")[0], 1)
        self.assertIn("Ubuntu GDM is active and selected following reboot", self.main("status")[1])
        self.assertEqual(self.main("rollback")[0], 0)
        self.assert_restored()

    def test_foreign_pam_policy_and_foreign_alias_are_never_replaced(self):
        pam = self.host.path(greeter.PAM[0])
        pam.write_text("foreign PAM rules")
        self.assertEqual(self.main("apply", "--bundle", BUNDLE, "--console-ready")[0], 1)
        self.assertEqual(pam.read_text(), "foreign PAM rules")
        pam.unlink()
        self.trial()
        selector = self.host.path(greeter.SELECTOR)
        selector.unlink()
        selector.symlink_to("lightdm.service")
        self.assertEqual(self.main("rollback")[0], 1)
        self.assertEqual(self.host.link(greeter.SELECTOR), "lightdm.service")

    def test_confirm_needs_operator_attestation_and_a_live_renderer(self):
        self.trial()
        self.host.physical_login()
        with self.assertRaises(SystemExit):
            self.main("confirm", "--session-id", "c5")
        self.host.graphics_ready = False
        status, _, error = self.main("confirm", "--session-id", "c5", "--desktop-visible")
        self.assertEqual(status, 1)
        self.assertIn("no live compositor", error)
        self.assertEqual(self.host.link(greeter.SELECTOR), FACTORY)

    def test_rendering_proof_requires_current_process_socket_and_session(self):
        with tempfile.TemporaryDirectory(prefix="sv-", dir="/tmp") as directory:
            host = greeter.Host(Path(directory), os.geteuid())
            uid = os.geteuid()
            process = host.path("/proc/121")
            path = f"/run/user/{uid}/wayland-0"
            socket_file = host.path(path)
            socket_file.parent.mkdir(parents=True)
            (process / "fd").mkdir(parents=True)
            tcp = host.path("/proc/net/unix")
            tcp.parent.mkdir()
            tcp.write_text("Num RefCount Protocol Flags Type St Inode Path\n"
                           f"0: 00000002 00000000 00010000 0001 01 15 {path}\n")
            (process / "fd/5").symlink_to("socket:[15]")
            (process / "exe").symlink_to("/usr/bin/gnome-shell")
            (process / "status").write_text(f"Uid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
            (process / "stat").write_text("121 (gnome-shell) " + "0 " * 19 + "200\n")
            group = process / "cgroup"
            group.write_text(f"0::/user.slice/user-{uid}.slice/user@{uid}.service/session.slice/gnome.service\n")
            lstat = Path.lstat

            def pretend_socket(path):
                return SimpleNamespace(st_mode=stat.S_IFSOCK, st_uid=uid) if path == socket_file else lstat(path)

            with patch.object(Path, "lstat", pretend_socket):
                self.assertEqual(host.prove_graphics(uid, "c5", "wayland", 100), "gnome-shell")
                with self.assertRaisesRegex(greeter.GreeterError, "no live compositor"):
                    host.prove_graphics(uid, "c5", "wayland", 201)
                group.write_text(f"0::/user.slice/user-{uid}.slice/session-c7.scope\n")
                with self.assertRaisesRegex(greeter.GreeterError, "no live compositor"):
                    host.prove_graphics(uid, "c5", "wayland", 100)

    def test_native_x11_proof_pairs_the_shell_with_its_session_xorg_display(self):
        uid = self.host.owner
        shell = self.host.path("/proc/110")
        server = self.host.path("/proc/112")
        scope = f"/user.slice/user-{uid}.slice/session-c5.scope"
        for process, executable in ((shell, "/usr/bin/gnome-shell"), (server, "/usr/lib/xorg/Xorg")):
            (process / "fd").mkdir(parents=True)
            (process / "exe").symlink_to(executable)
            (process / "status").write_text(f"Uid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
            (process / "stat").write_text(f"{process.name} (fixture) " + "0 " * 19 + "200\n")
            (process / "cgroup").write_text(f"0::{scope}\n")
        (shell / "environ").write_bytes(b"DISPLAY=:0\0")
        (server / "fd/5").symlink_to("socket:[17]")
        table = self.host.path("/proc/net/unix")
        table.parent.mkdir()
        table.write_text("Num RefCount Protocol Flags Type St Inode Path\n"
                         "0: 00000002 00000000 00010000 0001 01 17 /tmp/.X11-unix/X0\n")
        host = greeter.Host(self.host.root, uid)
        self.assertEqual(host.prove_graphics(uid, "c5", "x11", 100), "gnome-shell")
        (shell / "environ").write_bytes(b"DISPLAY=:1\0")
        with self.assertRaisesRegex(greeter.GreeterError, "no live compositor"):
            host.prove_graphics(uid, "c5", "x11", 100)


if __name__ == "__main__":
    unittest.main()
