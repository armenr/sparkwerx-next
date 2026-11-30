"""Explicit DPMS and stale-encoder recovery; the ordinary observer never wakes the seat."""

from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from streaming import main, wake
from streaming.seat import Seat


SEAT = Seat("c1", 127, "gdm", "wayland", wayland_socket="/run/user/127/wayland-0", wayland_inode=72)
BUS = "unix:abstract=/tmp/dbus-fixture"
ENV = {"compositor_pid": "51", "DBUS_SESSION_BUS_ADDRESS": BUS}


class WakeTests(unittest.TestCase):
    def setUp(self):
        self.stack = self.enterContext(ExitStack())

    def mock(self, module, name, **kwargs):
        return self.stack.enter_context(patch.object(module, name, **kwargs))

    def display(self, replies):
        self.mock(wake, "compositor_environment", return_value=("gnome", ENV))
        self.mock(wake, "wayland_endpoint", return_value=(SEAT.wayland_socket, SEAT.wayland_inode))
        self.mock(wake, "require_greeter_kms", return_value={"card": Path("/dev/dri/card1")})
        self.current = self.mock(wake, "active_seat", return_value=SEAT)
        self.scanout = self.mock(wake, "active_scanout", return_value=True)
        return self.mock(wake, "session_bus", side_effect=replies)

    def test_sleeping_display_wakes_once_at_the_proved_unique_owner(self):
        bus = self.display(['s ":1.99"', "u 51", "i 3", "", "i 0", "i 0"])
        self.scanout.side_effect = [False, True]
        self.mock(wake.time, "sleep")
        wake.wake_display(SEAT)
        writes = [c.args for c in bus.call_args_list if c.args[2] == "set-property"]
        self.assertEqual(writes, [(SEAT, BUS, "set-property", ":1.99", wake.DISPLAY, wake.MUTTER,
                                   "PowerSaveMode", "i", "0")])
        self.assertEqual(self.scanout.call_count, 2)

    def test_already_awake_checks_framebuffer_without_writing(self):
        bus = self.display(['s ":1.99"', "u 51", "i 0", "i 0"])
        wake.wake_display(SEAT)
        self.assertNotIn("set-property", [c.args[2] for c in bus.call_args_list])
        self.scanout.assert_called_once()

    def test_inactive_framebuffer_times_out_without_restarting(self):
        self.display(['s ":1.99"', "u 51", "i 0", "i 0"])
        self.scanout.return_value = False
        self.mock(wake.time, "monotonic", side_effect=[0, 7])
        with self.assertRaisesRegex(ValueError, "active GB10 framebuffer"):
            wake.wake_display(SEAT)

    def test_foreign_owner_unsupported_mode_and_seat_turnover_refuse_write(self):
        bus = self.display([])
        for replies, observed, message in ((['s ":1.2"', "u 52"], SEAT, "different compositor"),
                                           (['s ":1.2"', "u 51", "i -1"], SEAT, "does not support"),
                                           (['s ":1.2"', "u 51", "i 3"], None, "active seat changed")):
            bus.reset_mock()
            bus.side_effect = replies
            self.current.return_value = observed
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                wake.wake_display(SEAT)
            self.assertNotIn("set-property", [c.args[2] for c in bus.call_args_list])

    def test_bus_accepts_local_session_address_and_drops_all_login_groups(self):
        account = self.mock(wake.pwd, "getpwuid", return_value=Mock(pw_name="gdm", pw_gid=127))
        proc = self.mock(wake.subprocess, "run", return_value=Mock(returncode=0, stdout="i 3"))
        for bad in ("", "tcp:host=localhost", "unix:path=/run/user/1000/bus", BUS + ";tcp:host=localhost",
                    "unix:path=/tmp/dbus-dir/../other", BUS + ",guid=wrong"):
            with self.assertRaisesRegex(ValueError, "local session bus"):
                wake.session_bus(SEAT, bad, "get-property")
        account.assert_not_called()
        self.assertEqual(wake.session_bus(SEAT, BUS, "get-property"), "i 3")
        self.assertEqual(proc.call_args.kwargs["user"], SEAT.uid)
        self.assertEqual(proc.call_args.kwargs["group"], 127)
        self.assertEqual(proc.call_args.kwargs["extra_groups"], [])
        self.assertIn("--address=" + BUS, proc.call_args.args[0])

    def test_cached_failure_uses_worker_permitted_set_and_same_login(self):
        proc = Path(self.enterContext(tempfile.TemporaryDirectory()))
        worker = proc / "40/task/41"
        worker.mkdir(parents=True)
        (worker / "comm").write_text("drm_worker\n")
        (proc / "40/status").write_text("Uid:\t127\t127\t127\t127\nCapPrm:\t0\n")
        (proc / "40/environ").write_bytes(b"XDG_SESSION_ID=c1\0XDG_SESSION_TYPE=wayland\0")
        child = {"ActiveState": "active", "MainPID": "40"}
        for bits, expected in (("00200000", True), ("00000000", False)):
            (worker / "status").write_text(f"CapPrm:\t{bits}\nCapEff:\t00000000\n")
            self.assertEqual(wake.retained_capture(SEAT, child, proc), expected)
        (proc / "40/environ").write_bytes(b"XDG_SESSION_ID=c2\0XDG_SESSION_TYPE=wayland\0")
        with self.assertRaisesRegex(ValueError, "active login"):
            wake.retained_capture(SEAT, child, proc)
        self.assertFalse(wake.retained_capture(SEAT, {"ActiveState": "failed"}, proc))

    def test_explicit_request_only_restarts_owned_stale_capture(self):
        self.mock(main, "deployment", return_value={"package": "package"})
        self.mock(main, "check_links")
        self.mock(main, "interim_off")
        self.mock(main, "unit_info", return_value={"ActiveState": "active"})
        self.mock(main, "target", return_value=(SEAT, "fixture"))
        self.mock(main, "capture_info", return_value={"ActiveState": "active"})
        display = self.mock(main, "wake_display")
        self.mock(main, "current")
        kept = self.mock(main, "retained_capture", return_value=True)
        system = self.mock(main, "run")
        main.wake("package")
        system.assert_not_called()
        kept.return_value = False
        main.wake("package")
        self.assertEqual([c.args for c in system.call_args_list],
                         [(main.CTL, "reset-failed", main.MASTER), (main.CTL, "restart", main.MASTER)])
        display.side_effect = ValueError("no scanout")
        system.reset_mock()
        with self.assertRaises(ValueError):
            main.wake("package")
        system.assert_not_called()
