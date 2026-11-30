"""Exercise the active graphical login while another login uses the same Unix account."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from streaming import main, seat


class LoginTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.compositor = self.root / "proc/580"
        self.compositor.mkdir(parents=True)
        (self.compositor / "exe").symlink_to("/usr/bin/gnome-shell")
        (self.compositor / "status").write_text("Uid:\t1001\t1001\t1001\t1001\n")
        (self.compositor / "cgroup").write_text(
            "0::/user.slice/user-1001.slice/user@1001.service/session.slice/org.gnome.Shell@wayland.service\n")
        (self.compositor / "environ").write_bytes(b"")
        self.display = "4"
        self.other = {}
        self.vanished = False
        self.read_fail = False
        self.enterContext(patch.object(seat.pwd, "getpwuid", return_value=Mock(pw_name="ordinary")))
        self.enterContext(patch.object(seat, "run", side_effect=self.logind))
        self.socket = self.enterContext(patch.object(seat, "wayland_endpoint", side_effect=self.endpoint))

    def endpoint(self, uid, pid, root):
        if uid == 1001 and pid == "580" and root == self.root:
            return "/run/user/1001/wayland-0", 748
        raise ValueError("unverified compositor")

    def logind(self, command, action, name, *options):
        self.assertEqual(command, "/usr/bin/loginctl")
        if action == "show-seat":
            return "4"
        if action == "show-user":
            ids = "4 9" if self.other else "4"
            if "--value" in options:
                return ids
            return f"Sessions={ids}\nDisplay={self.display}"
        self.assertEqual(action, "show-session")
        if name == "4":
            fields = dict(Id="4", User="1001", Name="ordinary", Type="wayland", Seat="seat0", Scope="session-4.scope",
                          VTNr="2", Active="yes", Remote="no", Service="gdm-password", Class="user", Desktop="")
        else:
            self.assertEqual(name, "9")
            if self.vanished:
                self.other = {}
            if self.read_fail or not self.other:
                raise ValueError("session inspection failed")
            fields = self.other
        return "\n".join(f"{key}={value}" for key, value in fields.items())

    def ssh(self):
        return dict(Id="9", User="1001", Remote="yes", Type="tty", Class="user", Service="tailscaled", Seat="")

    def test_opening_and_closing_admin_ssh_preserves_the_same_capture(self):
        wanted = seat.active_seat(self.root)
        result = (wanted, "100.100.10.2")
        with patch.object(main, "active_seat", side_effect=lambda: seat.active_seat(self.root)), \
                patch.object(main, "tailscale_address", return_value=result[1]), \
                patch.object(main, "capture_info", return_value={"ActiveState": "active", "MainPID": "720"}), \
                patch.object(main, "listeners", return_value="verified"), patch.object(main, "run") as launch, \
                patch.object(main, "stop_capture") as stop:
            for extra in (self.ssh(), {}):
                self.other = extra
                self.assertEqual(main.reconcile(result, {}, {}, "x11"), (result, None))
            self.other = self.ssh()
            self.vanished = True  # SSH exits between listing sessions and querying its properties.
            self.assertEqual(main.reconcile(result, {}, {}, "x11"), (result, None))
            stop.assert_not_called()
            launch.assert_not_called()
            self.assertEqual(self.socket.call_count, 4)

    def test_additional_local_console_and_remote_shell_without_pty(self):
        wanted = seat.active_seat(self.root)
        for extra in (dict(Remote="no", Seat="seat0", Type="tty", Service="login"),
                      dict(Remote="yes", Seat="", Type="unspecified", Service="sshd")):
            self.other = {**self.ssh(), **extra}
            self.assertEqual(seat.active_seat(self.root), wanted)

    def test_requires_graphical_ownership_keeps_explicit_stale_session_out(self):
        for extra in (dict(Type="x11", Seat="seat1", Remote="no"), dict(Type="wayland", Seat="seat0", Remote="no"),
                      dict(Type="unknown"), dict(User="1002")):
            self.other = {**self.ssh(), **extra}
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                seat.active_seat(self.root)
        self.other = self.ssh()
        self.read_fail = True
        with self.assertRaises(ValueError):
            seat.active_seat(self.root)
        self.read_fail = False
        self.display = "8"
        with self.assertRaises(ValueError):
            seat.active_seat(self.root)
        self.display = "4"
        (self.compositor / "environ").write_bytes(b"XDG_SESSION_ID=8\0")
        with self.assertRaises(ValueError):
            seat.active_seat(self.root)
