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

from streaming import main, presets, umbriel_ipc, virtual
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

    def test_preset_catalog_same_worker_and_physical_hotplug(self):
        detected = self.mock(presets, "connected_outputs", return_value={"HDMI-A-1": {"3840x1080"}})
        self.mock(main, "target", return_value=(SEAT, "100.64.0.5"))
        self.mock(main, "RUNTIME", new=self.directory)
        self.mock(main.graphics, "gpu", return_value=DEVICES)
        kms = self.mock(main.graphics, "require_greeter_kms")
        self.mock(main, "capture_info", return_value={"ActiveState": "active", "MainPID": "42"})
        self.mock(main, "listeners", return_value="verified")
        stop = self.mock(main, "stop_capture")
        start = self.mock(main, "run")
        tools = {"sunshine": "/immutable/bin/sunshine", "moonlightPresets": True}
        attempts = {}
        pair, problem = main.reconcile(None, tools, {}, "x11", attempts)
        self.assertIsNone(problem)
        self.assertEqual(self.actions, [("output-create", NAME, "2560x1600@60")])
        expected = [{"name": "Desktop", "image-path": "desktop.png", "sparkwerx-output": "HDMI-A-1"},
                    {"name": "MacBook Desktop", "sparkwerx-output": NAME}]
        path = self.directory / "presets.json"
        self.assertEqual(json.loads(path.read_bytes()), {"env": {}, "apps": expected})
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)
        self.assertIn("output_name = strict:HDMI-A-1", (self.directory / "sunshine.conf").read_text())
        self.assertIn("--property=BindReadOnlyPaths=" + str(path), start.call_args.args)
        self.assertIn("--property=CapabilityBoundingSet=", start.call_args.args)
        self.assertIn("--property=AmbientCapabilities=", start.call_args.args)
        self.assertIn("--property=User=1001", start.call_args.args)
        self.assertEqual(main.reconcile(pair, tools, {}, "x11", attempts), (pair, None))
        self.assertEqual(start.call_count, 1)
        detected.return_value = {"HDMI-A-1": {"wrong-mode"}}
        only_virtual, problem = main.reconcile(pair, tools, {}, "x11", attempts)
        self.assertIsNone(problem)
        self.assertEqual(json.loads(path.read_bytes())["apps"], expected[1:])
        self.assertIn("output_name = strict:" + NAME, (self.directory / "sunshine.conf").read_text())
        self.assertEqual(start.call_count, 2)
        self.locked_hint.return_value = "yes"
        state, problem = main.reconcile(only_virtual, tools, {}, "x11", attempts)
        self.assertIsNone(state)
        self.assertIn("no verified attached output", problem)
        detected.return_value = {"HDMI-A-1": {"3840x1080"}}
        locked, problem = main.reconcile(None, tools, {}, "x11", attempts)
        self.assertIsNone(problem)
        self.assertEqual(json.loads(path.read_bytes())["apps"], expected[:1])
        self.assertEqual(stop.call_count, 4)
        self.locked_hint.return_value = "no"
        self.assertEqual(main.reconcile(locked, tools, {}, "x11", attempts), (pair, None))
        self.assertEqual(len(self.actions), 1)
        kms.assert_not_called()

    def test_physical_dpms_preserves_both_tiles_and_running_macbook_worker(self):
        detected = self.mock(presets, "connected_outputs", return_value={"HDMI-A-1": {"3840x1080"}})
        self.mock(main, "target", return_value=(SEAT, "100.64.0.5"))
        self.mock(main, "RUNTIME", new=self.directory)
        self.mock(main.graphics, "gpu", return_value=DEVICES)
        self.mock(main, "capture_info", return_value={"ActiveState": "active", "MainPID": "42"})
        self.mock(main, "listeners", return_value="verified")
        stop = self.mock(main, "stop_capture")
        start = self.mock(main, "run")
        tools = {"sunshine": "/immutable/bin/sunshine", "moonlightPresets": True}
        attempts = {}
        pair, problem = main.reconcile(None, tools, {}, "x11", attempts)
        self.assertIsNone(problem)
        self.assertEqual((pair[0].physical_output, pair[0].virtual_output), ("HDMI-A-1", NAME))
        for power in (False, True, False):
            self.rows[0]["powered"] = power
            self.assertEqual(main.reconcile(pair, tools, {}, "x11", attempts), (pair, None))
        start.assert_called_once()
        stop.assert_called_once()
        self.assertEqual(self.actions, [("output-create", NAME, "2560x1600@60")])
        detected.return_value = {}
        only_mac, problem = main.reconcile(pair, tools, {}, "x11", attempts)
        self.assertIsNone(problem)
        self.assertEqual((only_mac[0].physical_output, only_mac[0].virtual_output), ("", NAME))
        self.assertEqual(start.call_count, 2)

    def test_prepare_with_sleeping_hdmi_and_dpms_transition_during_creation(self):
        self.mock(presets, "connected_outputs", return_value={"HDMI-A-1": {"3840x1080"}})
        for switch_during_creation in (False, True):
            with self.subTest(switch_during_creation=switch_during_creation):
                self.rows[0]["powered"] = False
                def respond(owner, command, *args):
                    result = self.respond(owner, command, *args)
                    if switch_during_creation and command == "output-create":
                        self.rows[0]["powered"] = True
                    return result
                self.ipc.side_effect = respond
                selected = presets.select(SEAT, {})
                self.assertEqual((selected.physical_output, selected.virtual_output), ("HDMI-A-1", NAME))
                self.assertEqual(self.rows[0]["powered"], switch_during_creation)
                self.assertEqual(self.actions, [("output-create", NAME, "2560x1600@60")])
                virtual.attached()
                self.actions.clear()

    def test_presets_do_not_create_on_unsupported_ambiguous_or_ineligible_desktop(self):
        detected = self.mock(presets, "connected_outputs", return_value={"HDMI-A-1": {"3840x1080"}})
        self.identity.side_effect = virtual.UnsupportedDesktop
        self.assertEqual(presets.select(GREETER, {}), GREETER)
        self.identity.side_effect = None
        detected.return_value = {}
        with self.assertRaisesRegex(ValueError, "no connected"):
            presets.select(SEAT, {})
        self.assertFalse(self.actions)
        detected.return_value = {"HDMI-A-1": {"3840x1080"}}
        self.rows[0]["scale"] = 2
        attempts = {}
        create = self.mock(virtual, "activate", wraps=virtual.activate)
        for _ in range(3):
            selected = presets.select(SEAT, attempts)
            self.assertEqual((selected.physical_output, selected.virtual_output), ("HDMI-A-1", ""))
        create.assert_called_once()
        self.assertFalse(self.actions)
        self.rows[0]["scale"] = 1
        self.assertEqual(presets.select(SEAT, attempts).virtual_output, NAME)
        self.identity.side_effect = virtual.UnsupportedDesktop
        self.assertEqual(presets.select(GREETER, attempts), GREETER)
        self.assertEqual(self.actions[-1], ("output-destroy", NAME))
        self.assertFalse(self.record.exists())

    def test_package_upgrade_offers_native_tiles_without_removing_live_windows(self):
        pkg = "/nix/store/" + "a" * 32 + "-sparkwerx-sunshine-seat"
        old = pkg.replace("a" * 32, "b" * 32)
        tools = self.public()
        tools.return_value = {"openssl": "fixture", "strictWlrOutput": True, "moonlightPresets": True}
        main.DEPLOY.write_text(json.dumps({"package": old, "x11": "x11"}))
        for name in ("interim_off", "prepare_identity", "check_links", "input_grant", "link_to", "service_group"):
            self.mock(main, name)
        self.mock(main, "child_state", return_value="active")
        self.mock(main, "unit_info", return_value={"ActiveState": "active"})
        self.mock(main, "listeners", return_value="verified")
        self.mock(main, "capture_info", return_value={"MainPID": "12"})
        self.mock(main, "tailscale_address", return_value="address")
        def system(unit, action, *args):
            if action == "stop":
                # Frozen legacy package's real ExecStopPost virtual handling.
                virtual.suspend()
        command = self.mock(main, "run", side_effect=system)
        virtual.activate(SEAT, *MODE)
        original = virtual.read()
        self.assertEqual(main.main(["apply", "--moonlight-presets"]), 0)
        self.assertEqual(virtual.read(), original)
        self.assertEqual(self.actions, [("output-create", NAME, "2560x1600@60")])
        self.assertEqual(main.deployment(), {"package": pkg, "x11": "x11", "moonlightPresets": True})
        command.reset_mock()
        self.assertEqual(main.main(["apply"]), 0)
        command.assert_not_called()
        # A healthy old listener must not hide an interrupted identical-policy upgrade.
        presets.park()
        self.assertEqual(main.main(["apply"]), 0)
        self.assertEqual(virtual.read(), original)
        self.assertFalse(presets.saved_path().exists())
        self.assertEqual(self.actions, [("output-create", NAME, "2560x1600@60")])
        self.assertEqual(main.main(["apply", "--no-moonlight-presets"]), 0)
        self.assertFalse(self.record.exists())
        self.assertEqual(main.deployment(), {"package": pkg, "x11": "x11"})
        self.assertEqual(self.actions[-1], ("output-destroy", NAME))
        tools.return_value["moonlightPresets"] = False
        command.reset_mock()
        self.assertEqual(main.main(["apply", "--moonlight-presets"]), 1)
        command.assert_not_called()

    def test_multiple_verified_physical_connectors_offer_only_one_owned_virtual_tile(self):
        self.mock(presets, "connected_outputs", return_value={"HDMI-A-1": {"3840x1080"}, "DP-1": {"1920x1080"}})
        self.rows.append(output("DP-1", 3840, 1920, 1080, 60000))
        def layout(owner, command, *args):
            result = self.respond(owner, command, *args)
            if command == "output-create":
                self.rows[-1]["position"]["x"] = 5760
            return result
        self.ipc.side_effect = layout
        attempts = {}
        selected = presets.select(SEAT, attempts)
        self.assertEqual((selected.physical_output, selected.virtual_output), ("", NAME))
        self.assertEqual(json.loads(presets.catalog(selected)), {"env": {}, "apps": [
            {"name": "MacBook Desktop", "sparkwerx-output": NAME}]})
        self.rows.pop()  # A transient hot-unplug can make the owned output disappear.
        self.assertEqual(presets.select(SEAT, attempts), selected)
        self.assertEqual(self.actions, [("output-create", NAME, "2560x1600@60")] * 2)

    def test_kernel_connector_check_uses_only_selected_gpu_and_connected_modes(self):
        for card, connector, status, modes in (("card0", "HDMI-A-2", "connected", "800x600"),
                                               ("card1", "HDMI-A-1", "connected", "3840x1080\n1920x1080"),
                                               ("card1", "DP-1", "disconnected", "1920x1080")):
            node = self.directory / (card + "-" + connector)
            node.mkdir()
            (node / "status").write_text(status)
            (node / "modes").write_text(modes)
        self.assertEqual(presets.connected_outputs(Path("/dev/dri/card1"), self.directory),
                         {"HDMI-A-1": {"3840x1080", "1920x1080"}})

    def test_interrupted_upgrade_preserves_same_owned_output(self):
        virtual.activate(SEAT, *MODE)
        record = virtual.read()
        presets.park()
        # Re-entry after an interruption before stop, then after legacy cleanup.
        presets.park()
        virtual.suspend()
        presets.park()
        presets.unpark()
        presets.unpark()
        self.assertEqual(virtual.read(), record)
        self.assertEqual(self.actions, [("output-create", NAME, "2560x1600@60")])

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
