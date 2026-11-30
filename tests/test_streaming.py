"""Attached-seat controller contracts without opening a display or an input device."""

from contextlib import ExitStack
from dataclasses import replace
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch

from streaming import main, seat, storage


GDM = seat.Seat("c1", 120, "gdm", "x11", ":0", "/run/user/120/gdm/Xauthority")
USER = seat.Seat("3", 1001, "ordinary", "wayland", wayland_socket="/run/user/1001/wayland-1", wayland_inode=23)
ADDRESS = "100.100.10.2"
DEVICES = {"card": Path("/dev/dri/card1"), "renderD": Path("/dev/dri/renderD128")}
TOOLS = {"sunshine": "/nix/store/fixture/bin/sunshine"}


class StreamingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_encoder_bridge_uses_only_the_active_factory_cuda_and_nvcuvid(self):
        release = "580.178.04"
        driver = self.root / "driver"
        driver.mkdir()
        stems = ("libcuda", "libnvcuvid")
        for stem in stems:
            target = driver / f"{stem}.so.{release}"
            target.touch(mode=0o644)
            (driver / f"{stem}.so.1").symlink_to(target.name)
        (driver / "libunrelated.so.1").touch()
        nvcuvid = driver / f"libnvcuvid.so.{release}"
        original_stat = Path.stat
        owner = 0

        def fixture_stat(path, *args, **kwargs):
            fields = list(original_stat(path, *args, **kwargs))
            fields[stat.ST_UID] = owner if path == nvcuvid else 0
            return os.stat_result(fields)

        work = self.root / "bridge"
        work.mkdir()
        encoder = {"libnvidia-encode.so.1": driver / f"libnvidia-encode.so.{release}"}
        with patch.object(main, "run", return_value=release), patch.object(Path, "stat", fixture_stat), \
                patch.object(main.graphics, "driver_files", side_effect=lambda *_: encoder.copy()), \
                patch.object(main.graphics, "bridge") as bridge:
            main.prepare_bridge(work, {"graphics": {}}, driver_dir=driver)
            expected = {**encoder, **{f"{stem}.so.1": driver / f"{stem}.so.{release}" for stem in stems}}
            bridge.assert_called_once_with(work, expected, {})
            bridge.reset_mock()
            owner = 1000
            with self.assertRaisesRegex(ValueError, "libnvcuvid.so.1"):
                main.prepare_bridge(work, {"graphics": {}}, driver_dir=driver)
            owner = 0
            nvcuvid.chmod(0o666)
            with self.assertRaisesRegex(ValueError, "libnvcuvid.so.1"):
                main.prepare_bridge(work, {"graphics": {}}, driver_dir=driver)
            nvcuvid.chmod(0o644)
            soname = driver / "libnvcuvid.so.1"
            for wrong in (driver / "libnvcuvid.so.570.1", self.root / nvcuvid.name):
                wrong.touch()
                soname.unlink()
                soname.symlink_to(wrong)
                with self.assertRaisesRegex(ValueError, "libnvcuvid.so.1"):
                    main.prepare_bridge(work, {"graphics": {}}, driver_dir=driver)
            soname.unlink()
            with self.assertRaises(FileNotFoundError):
                main.prepare_bridge(work, {"graphics": {}}, driver_dir=driver)
            bridge.assert_not_called()

    def login(self, root, kind="wayland", desktop="Hyprland", compositor=None, **overrides):
        current = {"Id": "3", "Seat": "seat0", "Active": "yes", "Remote": "no", "Type": kind,
                   "Scope": "session-3.scope", "VTNr": "2", "Class": "user", "Service": "gdm-password",
                   "User": "1001", "Name": "ordinary", "Desktop": desktop, "Display": ""}
        current.update(overrides)
        account = Mock(pw_name=current["Name"])
        env = {"DISPLAY": current["Display"], "XAUTHORITY": ""}
        with patch.object(seat, "run", side_effect=["3", "\n".join(f"{k}={v}" for k, v in current.items())]), \
                patch.object(seat.pwd, "getpwuid", return_value=account), \
                patch.object(seat, "compositor_environment", return_value=(compositor, env)), \
                patch.object(seat, "wayland_endpoint", return_value=(USER.wayland_socket, USER.wayland_inode)):
            return seat.active_seat(root)

    def test_wayland_selects_registered_desktops_or_current_compositor(self):
        for desktop in ("ubuntu", "gnome", "Hyprland", "Umbriel", "sparkwerx-hyprland", "sparkwerx-noctalia"):
            with self.subTest(desktop=desktop):
                self.assertEqual(self.login(self.root, desktop=desktop), USER)
        for compositor in ("hyprland", "umbriel", "gnome"):
            self.assertEqual(self.login(self.root, desktop="", compositor=compositor, Service="sparkwerx-greetd"), USER)
        with self.assertRaisesRegex(ValueError, "Noctalia login frontend"):
            self.login(self.root, desktop="", Name="sparkwerx-greeter", User="389", Class="greeter",
                       Service="sparkwerx-greetd-greeter")
        for changes in ({"Seat": ""}, {"Remote": "yes"}, {"VTNr": "0"}, {"Scope": "session-7.scope"},
                        {"Active": "no"}, {"Class": "background"}, {"Service": "sshd"}, {"kind": "tty"},
                        {"desktop": "unrecognized"}, {"kind": "x11", "desktop": "Umbriel"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.login(self.root, **changes)

    def test_user_service_compositor_must_name_this_session(self):
        proc = self.root / "proc/18"
        proc.mkdir(parents=True)
        (proc / "exe").symlink_to("/nix/store/" + "a" * 32 + "-hyprland/bin/Hyprland")
        (proc / "status").write_text("Uid:\t1001\t1001\t1001\t1001\n")
        (proc / "cgroup").write_text("0::/user.slice/user-1001.slice/user@1001.service/app.slice/desktop.service\n")
        for identifier, expected in (("other", None), ("3", "hyprland")):
            (proc / "environ").write_bytes(b"XDG_SESSION_ID=" + identifier.encode() + b"\0")
            self.assertEqual(seat.compositor_environment("3", 1001, self.root)[0], expected)

    def test_gdm_x11_uses_only_existing_private_account_authority(self):
        uid = os.geteuid()
        # Production requires the session's UID; make the filesystem fixture portable.
        authority = self.root / "run/user/120/gdm/Xauthority"
        authority.parent.mkdir(parents=True)
        authority.write_bytes(b"fixture-only")
        authority.chmod(0o600)
        real_stat = Path.stat
        def owner(path, *args, **kwargs):
            info = real_stat(path, *args, **kwargs)
            if path == authority and info.st_uid == uid:
                return Mock(st_uid=120, st_mode=info.st_mode)
            return info
        params = dict(kind="x11", desktop="", Class="greeter", Service="gdm-launch-environment",
                      Name="gdm", User="120", Display=":0")
        with patch.object(Path, "stat", owner):
            result = self.login(self.root, **params)
            self.assertEqual((result.display, result.authority), (":0", GDM.authority))
            authority.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "private GDM"):
                self.login(self.root, **params)
            with self.assertRaisesRegex(ValueError, "local X display"):
                self.login(self.root, **dict(params, Display="other:0"))

    def test_transition_drops_prior_capture_first_and_fails_closed_on_races(self):
        events = []
        def start(*args):
            events.append(("start", args))
        with ExitStack() as stack:
            stack.enter_context(patch.object(main, "RUNTIME", self.root))
            stack.enter_context(patch.object(main, "stop_capture", side_effect=lambda: events.append(("stop",))))
            xgpu = stack.enter_context(patch.object(main.graphics, "gpu", return_value=DEVICES))
            kms = stack.enter_context(patch.object(main.graphics, "require_greeter_kms", return_value=DEVICES))
            stack.enter_context(patch.object(main, "run", side_effect=start))
            observation = stack.enter_context(patch.object(main, "target"))
            previous = None
            gn = seat.Seat("2", USER.uid, USER.account, "x11", ":1", "/run/user/1001/gdm/Xauthority")
            hyprland = self.login(self.root, desktop="sparkwerx-hyprland")
            umbriel = replace(USER, session="4", wayland_inode=24)
            sessions = (GDM, gn, hyprland, umbriel, GDM)
            for active in sessions:
                observation.side_effect = [(active, ADDRESS)] * 2
                previous, reason = main.reconcile(previous, TOOLS, {}, "x11")
                self.assertIsNone(reason)
                self.assertEqual(previous, (active, ADDRESS))
                command = events[-1][1]
                self.assertIn("--property=User=" + str(active.uid), command)
                self.assertIn("--property=AmbientCapabilities=" + ("CAP_SYS_ADMIN" if active.kind == "wayland" else ""), command)
                self.assertEqual([arg for arg in command if arg.startswith("--property=IPAddressAllow=")],
                                 ["--property=IPAddressAllow=127.0.0.1/32", "--property=IPAddressAllow=100.64.0.0/10"])
                self.assertEqual(any(arg.startswith("--setenv=XAUTHORITY=") for arg in command), active.kind == "x11")
                if active.kind == "wayland":
                    self.assertIn("--setenv=WAYLAND_DISPLAY=" + active.wayland_socket, command)
                    self.assertIn("--property=BindReadOnlyPaths=" + active.wayland_socket, command)
                else:
                    self.assertFalse(any(arg.startswith("--setenv=WAYLAND_DISPLAY=") for arg in command))
                config = (self.root / "sunshine.conf").read_text()
                self.assertIn("capture = " + ("kms" if active.kind == "wayland" else "x11"), config)
                self.assertIn("bind_address = " + ADDRESS, config)
            self.assertEqual([e[0] for e in events], ["stop", "start"] * len(sessions))
            self.assertEqual(xgpu.call_count, 3)
            self.assertEqual(kms.call_count, 2)
            observation.side_effect = [(USER, ADDRESS), (GDM, ADDRESS)]
            self.assertIsNone(main.reconcile(previous, TOOLS, {}, "x11")[0])
            self.assertEqual(events[-1], ("stop",))
            observation.side_effect = ValueError("seat detached")
            self.assertEqual(main.reconcile(previous, TOOLS, {}, "x11"), (None, "seat detached"))

    def test_gdm_listener_is_proved_by_compositor_pid_without_exported_display(self):
        uid = os.getuid()
        directory = self.root / f"run/user/{uid}"
        directory.mkdir(mode=0o700, parents=True)
        proc = self.root / "proc/41"
        proc.mkdir(parents=True)
        (proc / "exe").symlink_to("/usr/bin/gnome-shell")
        (proc / "status").write_text(f"Uid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        (proc / "environ").write_bytes(b"")
        (proc / "cgroup").write_text(f"0::/user.slice/user-{uid}.slice/session-c1.scope\n")
        foreign = f"/run/user/{uid + 1}/wayland-0"
        path = f"/run/user/{uid}/wayland-0"
        (directory / "wayland-0").touch()
        real_lstat = Path.lstat
        def socket_metadata(entry):
            info = real_lstat(entry)
            if entry.parent == directory and stat.S_ISREG(info.st_mode):
                return Mock(st_mode=stat.S_IFSOCK | 0o775, st_uid=uid, st_ino=info.st_ino)
            return info
        self.enterContext(patch.object(Path, "lstat", socket_metadata))
        def row(name, pid):
            return f'u_str LISTEN 0 4096 {name} 755 * 0 users:(("gnome-shell",pid={pid},fd=42))'
        family, facts = seat.compositor_environment("c1", uid, self.root)
        self.assertEqual((family, facts["compositor_pid"]), ("gnome", "41"))
        with patch.object(seat, "run") as listing:
            listing.return_value = "\n".join((row(path, "412"), row(foreign, "41"), row(path, "41")))
            self.assertEqual(seat.wayland_endpoint(uid, "41", self.root),
                             (path, (directory / "wayland-0").lstat().st_ino))
            listing.return_value = row(path, "412")
            with self.assertRaisesRegex(ValueError, "one Wayland listener"):
                seat.wayland_endpoint(uid, "41", self.root)
            (directory / "wayland-1").symlink_to(directory / "wayland-0")
            listing.return_value = row(f"/run/user/{uid}/wayland-1", "41")
            with self.assertRaisesRegex(ValueError, "one Wayland listener"):
                seat.wayland_endpoint(uid, "41", self.root)
            (directory / "wayland-1").unlink()
            (directory / "wayland-1").touch()
            listing.return_value = "\n".join(row(f"/run/user/{uid}/wayland-{n}", "41") for n in (0, 1))
            with self.assertRaisesRegex(ValueError, "one Wayland listener"):
                seat.wayland_endpoint(uid, "41", self.root)

    def test_apps_include_required_environment_and_preserve_the_stock_desktop_id(self):
        self.assertEqual(json.loads((main.BASE / "streaming/apps.json").read_text()),
                         {"env": {}, "apps": [{"name": "Desktop", "image-path": "desktop.png"}]})

    def test_stopped_worker_does_not_restart_on_same_seat(self):
        previous = (GDM, ADDRESS)
        with patch.object(main, "target", return_value=previous), \
                patch.object(main, "capture_info", return_value={"ActiveState": "failed"}), \
                patch.object(main, "run", side_effect=AssertionError("unexpected restart")):
            self.assertIn("exited", main.reconcile(previous, TOOLS, {}, "x11")[1])

    def test_reapply_when_stalled_or_unavailable_and_cleanup_on_start_failure(self):
        package = "/nix/store/" + "0" * 32 + "-sparkwerx-sunshine-seat"
        with ExitStack() as stack:
            def mock(name, *args, **kwargs):
                return stack.enter_context(patch.object(main, name, *args, **kwargs))
            mock("DEPLOY", self.root / "deployment.json")
            main.DEPLOY.write_text(json.dumps({"package": package, "x11": "nvfbc"}))
            mock("check_links")
            mock("interim_off")
            child = mock("child_state", return_value="active")
            controller = mock("unit_info", return_value={"ActiveState": "active", "LoadState": "loaded"})
            mock("capture_info", return_value={"MainPID": "4"})
            mock("tailscale_address", return_value=ADDRESS)
            sockets = mock("listeners", return_value="verified")
            mock("tools", return_value={"openssl": "fixture"})
            mock("service_group", return_value=400)
            mock("prepare_identity")
            mock("link_to")
            grant = mock("input_grant")
            run = mock("run")
            main.apply(package, None)
            run.assert_not_called()
            for retry, health in ((True, "verified"), (False, "waiting")):
                with self.subTest(retry=retry, health=health):
                    sockets.return_value = health
                    main.apply(package, None, retry=retry)
                    self.assertEqual([call.args[1] for call in run.call_args_list],
                                     ["reset-failed", "stop", "daemon-reload", "enable"])
                    self.assertEqual(json.loads(main.DEPLOY.read_text())["x11"], "nvfbc")
                    run.reset_mock()
            child.return_value = "inactive"
            controller.return_value = {"ActiveState": "inactive", "LoadState": "loaded"}
            def fail(*args):
                if args[1] == "enable":
                    raise ValueError("activation refused")
            run.side_effect = fail
            grant.reset_mock()
            with self.assertRaisesRegex(ValueError, "activation refused"):
                main.apply(package, None)
            self.assertEqual([call.args[-1] for call in grant.call_args_list], [True, False])

    def test_listeners_distinguish_binding_ownership_and_actual_client_proof(self):
        def row(host, port, pid):
            return f'LISTEN 0 10 {host}:{port} 0.0.0.0:* users:(("sunshine",pid={pid},fd=3))'
        good = [row(ADDRESS, 47989, 7), row("127.0.0.1", 47990, 7)]
        for rows, status in ((good, "verified"), (good[:1], "waiting"),
                             ([r.replace("pid=7", "pid=8") for r in good], "ownership unverified"),
                             (good + [row("0.0.0.0", 47990, 7)], "unsafe")):
            with self.subTest(status=status), patch.object(main, "run", return_value="\n".join(rows)):
                self.assertEqual(main.listeners(ADDRESS, "7"), status)

    def test_normal_uinput_grant_preserves_prior_effective_rights(self):
        original = {"user:": "rw-", "group:": "---", "other:": "---"}
        self.assertEqual(storage.with_input_grant(original, 400),
                         {**original, "group:400": "rw-", "mask:": "rw-"})
        with self.assertRaisesRegex(ValueError, "broaden"):
            storage.with_input_grant({**original, "user:1005": "rw-", "mask:": "---"}, 400)
        with self.assertRaisesRegex(ValueError, "pre-existing"):
            storage.with_input_grant({**original, "group:400": "rw-"}, 400)

    def test_interim_active_or_enabled_is_never_adopted(self):
        for active, enabled in (("active", "disabled"), ("inactive", "enabled"), ("activating", "enabled-runtime")):
            with patch.object(main, "unit_info", return_value={"ActiveState": active, "UnitFileState": enabled}), \
                    patch.object(main, "prepare_identity") as copy, self.assertRaisesRegex(ValueError, "interim"):
                main.apply("/fixture", None)
            copy.assert_not_called()

    def test_interim_identity_is_copied_once_and_retained(self):
        interim, state = self.root / "old", self.root / "state"
        interim.mkdir(mode=0o700)
        state.mkdir(mode=0o700)
        private = {name: ("fixture: " + name).encode() for name in storage.FILES}
        for name, data in private.items():
            (interim / name).write_bytes(data)
        with patch.object(storage, "INTERIM", interim), patch.object(storage, "STATE", state), \
                patch.object(storage, "verify_identity"), patch.object(os, "chown"), \
                patch.object(storage, "read_private", wraps=storage.read_private) as read:
            # Local CI owns the temp directory. Simulate root ownership only for the committed destination.
            real_lstat = Path.lstat
            def owner(path):
                st = real_lstat(path)
                return Mock(st_uid=0, st_gid=400, st_mode=st.st_mode) if state / "identity" in (path, *path.parents) else st
            with patch.object(Path, "lstat", owner):
                storage.prepare_identity(400, "openssl")
                self.assertEqual(read.call_count, 4)
                self.assertEqual({n: (state / "identity" / n).read_bytes() for n in private}, private)
                (interim / "admin-state.json").write_text("later change")
                storage.prepare_identity(400, "openssl")
                self.assertEqual(read.call_count, 4)
                self.assertEqual((state / "identity/admin-state.json").read_bytes(), private["admin-state.json"])


if __name__ == "__main__":
    unittest.main()
