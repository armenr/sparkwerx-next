"""Opt-in virtual capture, including interrupted creation and attached handoff."""

from contextlib import ExitStack
from dataclasses import replace
import json
import os
from pathlib import Path
import socket
import threading
import tempfile
import unittest
from unittest.mock import Mock, patch

from streaming import main, umbriel_ipc, virtual
from streaming.seat import Seat


SEAT = Seat("3", 1001, "user", "wayland", wayland_socket="/run/user/1001/wayland-2", wayland_inode=31)
GREETER = Seat("c2", 122, "gdm", "wayland", wayland_socket="/run/user/122/wayland-0", wayland_inode=43)
OWNER = dict(session="3", uid=1001, pid=444, ticks="54321", inode=31, display="wayland-2", boot="fixture")
NAME = "sparkwerx-" + "a" * 24
MODE = (2560, 1600, 60)
DEVICES = {"card": Path("/dev/dri/card1"), "renderD": Path("/dev/dri/renderD128")}


def output(name, x, width, height, refresh):
    return dict(name=name, enabled=True, powered=True, scale=1, transform="normal", position=dict(x=x, y=0),
                logical_size=dict(width=width, height=height), modes=[dict(width=width, height=height,
                refresh_mhz=refresh, current=True)], serial="private", active_workspace="private")


class VirtualTests(unittest.TestCase):
    def setUp(self):
        self.stack = self.enterContext(ExitStack())
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.record = self.directory / "virtual.json"
        self.mock(virtual, "RECORD", new=self.record)
        boot = self.directory / "boot"
        boot.write_text("fixture")
        self.mock(virtual, "BOOT", new=boot)
        self.mock(virtual, "start_ticks", return_value=OWNER["ticks"])
        self.identity = self.mock(virtual, "compositor", return_value=OWNER)
        self.current = self.mock(virtual, "active_seat", return_value=SEAT)
        self.locked_hint = self.mock(virtual, "run", return_value="no")
        self.mock(virtual.secrets, "token_hex", return_value="a" * 24)
        self.rows = [output("HDMI-A-1", 0, 3840, 1080, 119999)]
        self.actions = []
        self.ipc = self.mock(virtual, "ipc", side_effect=self.respond)

    def mock(self, module, name, **kwargs):
        return self.stack.enter_context(patch.object(module, name, **kwargs))

    def respond(self, owner, command, *args):
        self.assertEqual(owner, OWNER)
        if command == "outputs":
            return list(self.rows)
        self.actions.append((command, *args))
        if command == "output-create":
            name, mode = args
            self.assertEqual(mode, "2560x1600@60")
            self.rows.append(output(name, 3840, 2560, 1600, 60000))
            return name
        self.assertEqual(command, "output-destroy")
        self.rows = [row for row in self.rows if row["name"] != args[0]]

    def public(self):
        package_root = Path("/nix/store/" + "a" * 32 + "-sparkwerx-sunshine-seat/share/sparkwerx")
        self.mock(main, "BASE", new=package_root)
        self.mock(main, "DEPLOY", new=self.directory / "deployment.json").touch()
        self.mock(main, "STATE", new=self.directory)
        self.mock(main, "private_state")
        self.mock(main, "require_installed")
        self.mock(main.os, "geteuid", return_value=0)
        self.mock(main, "target", return_value=(SEAT, "100.64.0.5"))
        return self.mock(main, "tools", return_value={"strictWlrOutput": True})

    def test_public_create_reapply_restore_and_no_kms_grant(self):
        self.public()
        command = ["virtual", "--width", "2560", "--height", "1600", "--fps", "60"]
        self.assertEqual(main.main(command), 0)
        self.assertEqual(main.main(command), 0)
        self.assertNotIn("private", self.record.read_text())
        current, address = main.capture_target()
        self.assertEqual(current, replace(SEAT, virtual_output=NAME))
        config = main.configuration(current, address, DEVICES, "x11").decode()
        self.assertIn("capture = wlr\n", config)
        self.assertIn("output_name = strict:" + NAME + "\n", config)
        self.assertIn("bind_address = 100.64.0.5\n", config)
        with patch.object(Path, "is_char_device", return_value=True):
            args = main.capture_args(current, DEVICES, {"sunshine": "/immutable"}, {})
        for prop in ("AmbientCapabilities=", "CapabilityBoundingSet=", "DeviceAllow=/dev/uinput rw",
                     "DeviceAllow=/dev/dri/renderD128 rw", "RestrictNetworkInterfaces=lo tailscale0"):
            self.assertIn("--property=" + prop, args)
        self.assertIn("--property=DeviceAllow=/dev/dri/card1 rw", args)
        self.assertFalse(any("umbriel-wayland" in arg for arg in args))
        self.assertEqual(main.main(["attached"]), 0)
        self.assertEqual(main.main(["attached"]), 0)
        self.assertEqual(main.capture_target()[0], SEAT)
        self.assertEqual(self.actions, [("output-create", NAME, "2560x1600@60"), ("output-destroy", NAME)])
        self.assertEqual([row["name"] for row in self.rows], ["HDMI-A-1"])

    def test_missing_output_stops_old_client_without_falling_back_then_logout_restores(self):
        virtual.activate(SEAT, *MODE)
        extended = virtual.select(SEAT)
        self.rows.pop()
        with patch.object(main, "target", return_value=(SEAT, "address")), patch.object(main, "stop_capture") as stop, \
                patch.object(main, "capture_args") as launch:
            state, reason = main.reconcile((extended, "address"), {}, {}, "x11")
            self.assertIsNone(state)
            self.assertIn("absent", reason)
            stop.assert_called_once()
            launch.assert_not_called()
            self.assertTrue(self.record.exists())
        self.assertEqual(virtual.select(GREETER), GREETER)
        self.assertFalse(self.record.exists())
        self.assertEqual([c[0] for c in self.actions], ["output-create"])

    def test_logout_removes_owned_output_and_never_targets_reused_pid(self):
        for alive in (True, False):
            with self.subTest(alive=alive):
                self.rows = self.rows[:1]
                self.actions.clear()
                virtual.activate(SEAT, *MODE)
                with patch.object(virtual, "start_ticks", return_value=OWNER["ticks"] if alive else "999"):
                    self.assertEqual(virtual.select(GREETER), GREETER)
                self.assertFalse(self.record.exists())
                self.assertEqual(any(c[0] == "output-destroy" for c in self.actions), alive)

    def test_interrupted_creation_recovers_with_original_name_once(self):
        save = virtual.save
        def interrupt(record):
            if record["phase"] == "active":
                raise KeyboardInterrupt
            save(record)
        with patch.object(virtual, "save", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            virtual.activate(SEAT, *MODE)
        self.assertEqual(virtual.read()["phase"], "creating")
        self.assertEqual(virtual.activate(SEAT, *MODE), NAME)
        self.assertEqual([c[0] for c in self.actions], ["output-create"])

    def test_preserves_foreign_output_and_refuses_physical_mode_drift(self):
        self.rows.append(output(NAME, 3840, 2560, 1600, 60000))
        with self.assertRaisesRegex(ValueError, "occupied"):
            virtual.activate(SEAT, *MODE)
        self.assertFalse(self.actions)
        self.rows.pop()
        def change(owner, cmd, *args):
            result = self.respond(owner, cmd, *args)
            if cmd == "output-create":
                self.rows[0]["modes"][0]["refresh_mhz"] = 60000
            return result
        self.ipc.side_effect = change
        with patch.object(virtual.time, "monotonic", side_effect=[0, 4]), self.assertRaisesRegex(ValueError, "attached output configuration"):
            virtual.activate(SEAT, *MODE)
        self.assertEqual([c[0] for c in self.actions], ["output-create", "output-destroy"])
        self.assertEqual([r["name"] for r in self.rows], ["HDMI-A-1"])
        self.assertFalse(self.record.exists())

    def test_checks_lock_ownership_and_binary_capability_before_mutation(self):
        self.public().return_value = {"strictWlrOutput": False}
        self.assertEqual(main.main(["virtual", "--width", "2560", "--height", "1600", "--fps", "60"]), 1)
        self.identity.assert_not_called()
        with self.assertRaisesRegex(ValueError, "even dimensions"):
            virtual.activate(SEAT, 2561, 1600, 60)
        self.locked_hint.return_value = "yes"
        with self.assertRaisesRegex(ValueError, "unlock"):
            virtual.activate(SEAT, *MODE)
        self.ipc.assert_not_called()
        self.locked_hint.return_value = "no"
        virtual.activate(SEAT, *MODE)
        self.locked_hint.return_value = "yes"
        with self.assertRaisesRegex(ValueError, "locked"):
            virtual.select(SEAT)
        with self.assertRaisesRegex(ValueError, "unlock"):
            virtual.activate(SEAT, 1920, 1080, 60)
        self.locked_hint.return_value = "no"
        with self.assertRaisesRegex(ValueError, "before changing"):
            virtual.activate(SEAT, 1920, 1080, 60)
        self.assertEqual(len(self.actions), 1)


    def test_controller_restart_removes_output_and_holds_same_login_until_explicit_request(self):
        virtual.activate(SEAT, *MODE)
        virtual.suspend()
        self.assertEqual([r["name"] for r in self.rows], ["HDMI-A-1"])
        with self.assertRaisesRegex(ValueError, "suspended"):
            virtual.select(SEAT)
        self.assertEqual(virtual.activate(SEAT, *MODE), NAME)
        self.assertEqual(virtual.select(SEAT).virtual_output, NAME)
        virtual.suspend()
        self.rows.append(output(NAME, 3840, 2560, 1600, 60000))
        with self.assertRaisesRegex(ValueError, "occupied"):
            virtual.activate(SEAT, *MODE)
        self.assertEqual(virtual.select(GREETER), GREETER)
        self.assertEqual(self.rows[-1]["name"], NAME)
        self.assertFalse(self.record.exists())

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid() >= 1000, "requires an ordinary Linux UID")
    def test_real_unix_peer_and_ordinary_uid_before_any_command(self):
        uid = os.geteuid()
        runtime = self.directory / str(uid)
        runtime.mkdir(mode=0o700)
        path = runtime / "umbriel-wayland-2.sock"
        received = []
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(str(path))
            server.listen()
            server.settimeout(3)
            def accept():
                for _ in range(2):
                    with server.accept()[0] as client:
                        client.settimeout(3)
                        with client.makefile("rb") as file:
                            received.append(file.readline())
                        if received[-1]:
                            client.sendall(b'{"ok":[]}\n')
            thread = threading.Thread(target=accept)
            thread.start()
            try:
                with self.assertRaisesRegex(ValueError, "differs"):
                    umbriel_ipc.exchange(uid, os.getpid() + 1, "wayland-2", "outputs", [], runtime_parent=self.directory)
                self.assertEqual(umbriel_ipc.exchange(uid, os.getpid(), "wayland-2", "outputs", [],
                                                      runtime_parent=self.directory), {"ok": []})
            finally:
                thread.join(4)
            self.assertFalse(thread.is_alive())
        self.assertEqual(received[0], b"")
        self.assertEqual(json.loads(received[1]), {"cmd": "outputs", "args": []})


if __name__ == "__main__":
    unittest.main()
