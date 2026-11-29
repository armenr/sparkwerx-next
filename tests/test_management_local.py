import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lib import management_local as local


class ManagementPlanTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.base = self.root / "opt"
        self.tunnel = self.root / "tailscale0"
        self.tunnel.mkdir()
        (self.tunnel / "tun_flags").write_text("0x1001\n")
        self.enterContext(patch.multiple(local.bootstrap, BASE=self.base, SYSTEM=self.root / "units", TUNNEL=self.tunnel))
        self.enterContext(patch.object(local.platform, "system", return_value="Linux"))
        self.enterContext(patch.object(local.platform, "machine", return_value="aarch64"))
        self.service = dict(LoadState="loaded", FragmentPath="/etc/systemd/system/tailscaled.service",
                            ActiveState="active", UnitFileState="enabled", DropInPaths="", NeedDaemonReload="no",
                            MainPID="42", ControlGroup="/system.slice/tailscaled.service")
        self.enterContext(patch.object(local.bootstrap, "system_state", return_value=self.service))
        self.pids = self.enterContext(patch.object(local.bootstrap, "live_daemons", return_value={"42"}))
        self.real_inspect = local.bootstrap.inspect
        self.integrity = self.enterContext(patch.object(local.bootstrap, "inspect", return_value=(False, False, False)))
        self.enterContext(patch.object(Path, "is_char_device", return_value=True))
        self.report = dict(BackendState="Running", Version="1.88.4-tabcdef012",
                           Self=dict(ID="private-id", DNSName="private.example.test.", Online=True),
                           TailscaleIPs=["100.64.0.50"])
        self.prefs = dict(RunSSH=True, PrivateNodeKey="private-key")
        self.which = self.enterContext(patch.object(local.shutil, "which", return_value="/usr/bin/tailscale"))
        self.run = self.enterContext(patch.object(local.subprocess, "run", side_effect=self.run_command))

    def run_command(self, cmd, **kwargs):
        cmd = list(map(str, cmd))
        if cmd[1:] == ["status", "--json", "--peers=false"]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps(self.report).encode())
        if cmd[1:] == ["debug", "prefs"]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps(self.prefs).encode())
        self.fail("Unexpected command: " + repr(cmd))

    def no_service(self):
        self.service.update(LoadState="not-found", FragmentPath="", UnitFileState="", ActiveState="inactive", MainPID="0")
        self.pids.return_value = set()

    def installed_release(self):
        pin = json.loads((local.ROOT / "nix/tailscale-release.json").read_bytes())
        self.base.mkdir()
        pin["files"] = {}
        for name, mode in local.bootstrap.FILES.items():
            target = self.base / name
            target.write_bytes(name.encode())
            target.chmod(mode)
            pin["files"][name] = hashlib.sha256(target.read_bytes()).hexdigest()
        (self.root / "nix").mkdir()
        (self.root / "nix/tailscale-release.json").write_text(json.dumps(pin))
        self.enterContext(patch.object(local, "ROOT", self.root))
        self.integrity.side_effect = self.real_inspect
        self.which.return_value = None
        # Model the root-owned fixture layout without requiring root on the test runner.
        self.enterContext(patch.object(local.bootstrap, "secure_parents"))
        self.enterContext(patch.object(local.bootstrap, "secure"))
        self.enterContext(patch.object(local.os, "geteuid", return_value=1000))
        exists = local.bootstrap.exists
        self.enterContext(patch.object(local.bootstrap, "exists", side_effect=lambda p: p.is_relative_to(self.root) and exists(p)))
        wants = local.bootstrap.SYSTEM / "multi-user.target.wants"
        wants.mkdir(parents=True)
        unit = self.base / local.bootstrap.UNIT
        for directory in (local.bootstrap.SYSTEM, wants):
            (directory / local.bootstrap.UNIT).symlink_to(unit)
        self.service["FragmentPath"] = str(unit)
        self.report["Version"] = pin["version"]
        self.prefs["AutoUpdate"] = {"Apply": False}

    def test_clean_plan_omits_build_and_detects_foreign_state(self):
        self.no_service()
        self.assertEqual(local.inspect()["status"], "changes")
        self.assertEqual(set(self.integrity.call_args.args[0]["files"]), set(local.bootstrap.FILES))
        self.run.assert_not_called()
        self.integrity.side_effect = ValueError("unowned enrollment")
        self.assertEqual(local.apply()["status"], "insufficient")
        self.run.assert_not_called()

    def test_running_provider_adopts_older_version_and_keeps_private_values_local(self):
        for action in ("plan", "apply"):
            with self.subTest(action=action):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(local.main([action]), 0)
                report = out.getvalue()
                self.assertIn("active daemon 1.88.4 | provider existing", report)
                self.assertIn("no-change", report)
                for private in ("private-id", "private.example.test", "100.64.0.50", "private-key"):
                    self.assertNotIn(private, report)
        self.assertEqual(self.run.call_count, 4)

    def test_existing_broken_provider_never_uses_sudo_or_build(self):
        for changes in (dict(RunSSH=False), dict(RunSSH="yes"), {}):
            with self.subTest(prefs=changes):
                self.prefs = changes
                state = local.apply()
                self.assertEqual((state["status"], state["ownership"]), ("insufficient", "existing"))
        self.prefs = dict(RunSSH=True)
        for key, value in (("UnitFileState", "disabled"), ("ActiveState", "inactive"), ("NeedDaemonReload", "yes")):
            with self.subTest(key=key), patch.dict(self.service, {key: value}):
                self.assertEqual(local.apply()["status"], "insufficient")
        self.report["BackendState"] = "NeedsMachineAuth"
        self.assertIs(local.apply()["enrolled"], False)
        self.report["BackendState"] = "Running"
        self.report["Self"] = {}
        self.assertEqual(local.apply()["status"], "insufficient")

    def test_active_service_requires_main_daemon_and_kernel_tunnel(self):
        self.pids.return_value = {"84"}
        self.assertEqual(local.inspect()["status"], "insufficient")
        self.run.assert_not_called()
        self.pids.return_value = {"42"}
        (self.tunnel / "tun_flags").unlink()
        self.assertEqual(local.inspect()["status"], "insufficient")

    def test_external_service_pending_reload_reports_systemd_evidence(self):
        self.service["NeedDaemonReload"] = "yes"
        state = local.apply()
        self.assertEqual(state["status"], "insufficient")
        self.assertIn("NeedDaemonReload=yes", state["message"])
        self.assertIn("systemctl cat tailscaled.service", state["message"])
        self.run.assert_not_called()

    def process(self, path, parent, uid, group, argv):
        path.mkdir(exist_ok=True, parents=True)
        (path / "cgroup").write_text("0::" + group + "\n")
        (path / "status").write_text(f"PPid:\t{parent}\nUid:\t" + "\t".join([str(uid)] * 4) + "\n")
        (path / "stat").write_text(f"{path.name} (tailscaled) S {parent} " + "0 " * 17 + "123456 0\n")
        (path / "cmdline").write_bytes(b"\0".join([b"/opt/provider/tailscaled", *argv]) + b"\0")

    def ssh_worker(self, monitored=False):
        proc = self.root / "proc"
        self.enterContext(patch.object(local.bootstrap, "PROC", proc))
        main, child = proc / self.service["MainPID"], proc / "43"
        self.pids.return_value = {main.name, child.name}
        group = self.service["ControlGroup"]
        self.process(main, "1", 0, group, [b"--state=example"])
        parent = main
        if monitored:
            parent = proc / "44"
            self.process(parent, main.name, 0, group, [b"be-child", b"ssh-monitor", b"--uid=1001", b"--gid=1001"])
            self.pids.return_value.add(parent.name)
        self.process(child, parent.name, 1001, "/user.slice/user-1001.slice/session-55.scope",
                     [b"be-child", b"ssh", b"--private-argument"])
        return main, child

    def test_existing_provider_with_ssh_worker_in_logind_session(self):
        _, child = self.ssh_worker()
        self.assertEqual(local.inspect()["status"], "no-change")
        (child / "cgroup").write_text("0::" + self.service["ControlGroup"] + "/subgroup\n")
        self.assertEqual(local.inspect()["status"], "no-change")

    def test_owned_provider_with_ssh_worker_still_verifies_release(self):
        self.installed_release()
        self.ssh_worker()
        self.assertEqual(local.inspect()["status"], "no-change")
        self.run.reset_mock()
        (self.base / "tailscaled").write_bytes(b"changed")
        self.assertEqual(local.inspect()["status"], "insufficient")
        self.run.assert_not_called()

    def test_outside_process_requires_positive_ssh_worker_evidence(self):
        main, child = self.ssh_worker()
        for target, value in (
            (child / "cgroup", b"0::/system.slice/other.service\n"),
            (child / "cgroup", b"0::/user.slice/user-1002.slice/session-55.scope\n"),
            (child / "status", b"PPid:\t1\nUid:\t1001\t1001\t1001\t1001\n"),
            (child / "status", b"PPid:\t42\nUid:\t0\t0\t0\t0\n"),
            (child / "cmdline", b"/opt/provider/tailscaled\0--state=second\0"),
            (child / "cmdline", b"/tmp/tailscaled\0be-child\0ssh\0"),
            (child / "cmdline", b"/opt/provider/tailscaled\0be-child\0ssh"),
            (main / "cgroup", b"0::/system.slice/different.service\n"),
        ):
            with self.subTest(file=target.name, value=value):
                original = target.read_bytes()
                target.write_bytes(value)
                self.assertEqual(local.inspect()["status"], "insufficient")
                target.write_bytes(original)
        (child / "cmdline").unlink()
        self.assertEqual(local.inspect()["status"], "insufficient")
        self.run.assert_not_called()

    def test_second_daemon_alongside_valid_session_worker_blocks_plan(self):
        main, _ = self.ssh_worker()
        other = main.parent / "44"
        self.pids.return_value.add(other.name)
        other.mkdir()
        (other / "cgroup").write_text("0::/system.slice/other.service\n")
        self.assertEqual(local.inspect()["status"], "insufficient")
        self.run.assert_not_called()
        (other / "cgroup").unlink()
        self.assertEqual(local.inspect()["status"], "insufficient")
        other.rmdir()
        self.assertEqual(local.inspect()["status"], "insufficient")
        self.pids.return_value.remove(other.name)
        self.assertEqual(local.inspect()["status"], "no-change")

    def test_pinned_monitor_tree_matches_for_managed_and_adopted_providers(self):
        main, _ = self.ssh_worker(monitored=True)
        # The enrolled session is a grandchild, including when several
        # simultaneous SSH connections or sibling session processes coexist.
        second = main.parent / "45"
        self.process(second, "44", 1001, "/user.slice/user-1001.slice/session-56.scope", [b"be-child", b"ssh"])
        self.pids.return_value.add(second.name)
        self.assertEqual(local.inspect()["status"], "no-change")
        self.installed_release()
        self.assertEqual(local.inspect()["status"], "no-change")
        (self.base / "tailscaled").write_bytes(b"unexpected replacement")
        self.assertEqual(local.inspect()["status"], "insufficient")

    def test_ambiguous_or_unrelated_monitor_never_explains_an_external_session(self):
        main, child = self.ssh_worker(monitored=True)
        monitor = main.parent / "44"
        commands = [
            b"/opt/provider/tailscaled\0be-child\0ssh-fwd\0--uid=1001\0",
            b"/opt/provider/tailscaled\0be-child\0ssh-monitor\0--uid=1002\0",
            b"/opt/provider/tailscaled\0be-child\0ssh-monitor\0--uid=1001",
            b"/tmp/tailscaled\0be-child\0ssh-monitor\0--uid=1001\0",
            b"/opt/provider/tailscaled\0--state=other\0",
        ]
        changes = [(monitor / "cmdline", cmd) for cmd in commands]
        changes.extend([
            (monitor / "status", b"PPid:\t42\nUid:\t1001\t1001\t1001\t1001\n"),
            (monitor / "cgroup", b"0::/system.slice/other.service\n"),
            (monitor / "cgroup", ("0::" + self.service["ControlGroup"] + "/child\n").encode()),
            (child / "cgroup", b"0::/user.slice/user-1002.slice/session-55.scope\n"),
            (child / "status", b"PPid:\t44\nUid:\t0\t1001\t1001\t1001\n"),
        ])
        for path, value in changes:
            with self.subTest(file=path.name, value=value):
                original = path.read_bytes()
                path.write_bytes(value)
                self.assertEqual(local.inspect()["status"], "insufficient")
                path.write_bytes(original)
        self.pids.return_value.remove(monitor.name)
        self.assertEqual(local.inspect()["status"], "insufficient")
        self.pids.return_value.add(monitor.name)
        self.process(monitor, "1", 0, self.service["ControlGroup"],
                     [b"be-child", b"ssh-monitor", b"--uid=1001"])
        self.assertEqual(local.inspect()["status"], "insufficient")
        self.run.assert_not_called()

    def test_competing_daemon_even_inside_a_valid_sessions_unit_is_refused(self):
        main, _ = self.ssh_worker(monitored=True)
        competing = main.parent / "45"
        self.process(competing, main.name, 0, self.service["ControlGroup"], [b"--state=other"])
        self.pids.return_value.add(competing.name)
        self.assertEqual(local.inspect()["status"], "insufficient")
        self.run.assert_not_called()

    def test_changing_lifetime_parent_or_census_requires_a_fresh_plan(self):
        main, _ = self.ssh_worker(monitored=True)
        monitor = main.parent / "44"
        read = local.bootstrap.daemon_process
        for path, before, after in ((monitor / "stat", b"123456", b"123457"),
                                    (monitor / "status", b"PPid:\t42", b"PPid:\t1")):
            original = path.read_bytes()
            def change(pid):
                facts = read(pid)
                if pid == monitor.name:
                    path.write_bytes(original.replace(before, after))
                return facts
            with self.subTest(file=path.name), patch.object(local.bootstrap, "daemon_process", side_effect=change):
                self.assertEqual(local.inspect()["status"], "insufficient")
            path.write_bytes(original)
        self.pids.side_effect = [self.pids.return_value, self.pids.return_value | {"45"}]
        self.assertEqual(local.inspect()["status"], "insufficient")
        self.pids.side_effect = None
        with patch.object(local.bootstrap, "system_state", side_effect=[self.service, dict(self.service, MainPID="44")]):
            self.assertEqual(local.inspect()["status"], "insufficient")
        self.run.assert_not_called()

    def test_owned_release_verified_and_active_version_required(self):
        self.installed_release()
        self.assertEqual(local.tailscale_cli(), str(self.base / "tailscale"))
        state = local.apply()
        self.assertEqual((state["status"], state["ownership"], state["auto_updates"]), ("no-change", "sparkwerx", False))
        self.report["Version"] = "1.88.4"
        stale = local.apply()
        self.assertEqual(stale["status"], "insufficient")
        self.assertEqual(stale["active_version"], "1.88.4")

    def test_tampered_owned_files_unit_links_and_overrides_never_execute_cli(self):
        self.installed_release()
        for name in local.bootstrap.FILES:
            with self.subTest(name=name):
                target = self.base / name
                original = target.read_bytes()
                target.write_bytes(b"modified")
                self.assertEqual(local.apply()["status"], "insufficient")
                target.write_bytes(original)
        with patch.dict(self.service, DropInPaths="/etc/systemd/system/tailscaled.service.d/altered.conf"):
            self.assertEqual(local.apply()["status"], "insufficient")
        (local.bootstrap.SYSTEM / "multi-user.target.wants" / local.bootstrap.UNIT).unlink()
        self.assertEqual(local.apply()["status"], "insufficient")
        self.run.assert_not_called()

    def test_owned_release_needs_pinned_updates_and_can_resume(self):
        self.installed_release()
        for updates in ({"Apply": True}, {}, None, {"Apply": "false"}):
            with self.subTest(updates=updates), patch.dict(self.prefs, AutoUpdate=updates):
                self.assertEqual(local.inspect()["status"], "changes")
        self.no_service()
        (self.tunnel / "tun_flags").unlink()
        self.tunnel.rmdir()
        self.assertEqual(local.inspect()["status"], "changes")

    def test_owned_pending_reload_previews_repair_only_after_integrity_checks(self):
        self.installed_release()
        self.service["NeedDaemonReload"] = "yes"
        self.assertEqual(local.inspect()["status"], "changes")
        (self.base / "tailscaled").write_bytes(b"different")
        self.assertEqual(local.inspect()["status"], "insufficient")
        self.run.assert_not_called()

    def test_broken_systemd_read_is_not_an_empty_host(self):
        with patch.object(local.bootstrap, "system_state", side_effect=ValueError("no system bus")):
            self.assertEqual(local.apply()["status"], "insufficient")
        self.run.assert_not_called()


class ReleaseSourceTests(unittest.TestCase):
    def test_checkout_and_packaged_source_are_independent_of_caller_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            package = root / "package"
            package.mkdir()
            with patch.object(local, "ROOT", package):
                self.assertEqual(local.release_source(), package)
                checkout = root / "release"
                checkout.mkdir()
                (package / "release-source").symlink_to(checkout)
                self.assertEqual(local.release_source(), checkout)


class ManagementApplyTests(unittest.TestCase):
    def setUp(self):
        self.start = dict(status="changes")
        self.done = dict(status="no-change")
        self.observe = self.enterContext(patch.object(local, "inspect", side_effect=[self.start, self.start, self.done]))
        self.enterContext(patch.object(local, "nix_cli", return_value="/nix/bin/nix"))
        self.source = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.source / "flake.lock").write_text("{}")
        self.enterContext(patch.object(local, "release_source", return_value=self.source))

    def test_pinned_build_lives_through_activation_and_verification(self):
        bundle = Path("/nix/store/test-managed-tailscale")
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            if command[0] == "/nix/bin/nix":
                self.link = Path(command[command.index("--out-link") + 1])
                self.link.symlink_to(bundle)
                self.assertEqual(command[-1], str(self.source) + "#tailscale-bootstrap")
                self.assertIn("--no-update-lock-file", command)
            else:
                self.assertEqual(command, ["/bin/sh", str(bundle / "apply.txt")])
                self.assertEqual(kwargs["cwd"], bundle)
                self.assertTrue(self.link.is_symlink())
            return subprocess.CompletedProcess(command, 0)

        with patch.object(Path, "resolve", return_value=bundle), patch.object(local.subprocess, "run", side_effect=run):
            self.assertEqual(local.apply(), self.done)
        self.assertFalse(self.link.is_symlink())
        self.assertEqual(len(calls), 2)

    def test_competing_success_and_non_store_artifact(self):
        self.observe.side_effect = [self.start, self.done]
        with patch.object(Path, "resolve", return_value=Path("/nix/store/test-output")), patch.object(
            local.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)
        ) as run:
            self.assertEqual(local.apply(), self.done)
            self.assertEqual(run.call_count, 1)
        self.observe.side_effect = [self.start]
        with patch.object(Path, "resolve", return_value=Path("/tmp/user-built")), patch.object(
            local.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)
        ) as run:
            self.assertEqual(local.apply()["status"], "insufficient")
            self.assertEqual(run.call_count, 1)

    def test_enrollment_timeout_and_interruption_can_resume(self):
        for backend, expected in (("NeedsLogin", ["--ssh", "--accept-dns=false"]), ("NeedsMachineAuth", [])):
            with self.subTest(backend=backend), patch.object(
                local.bootstrap, "tail_json", return_value={"BackendState": backend}
            ), patch.object(local.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)) as run:
                with self.assertRaisesRegex(ValueError, "retry apply"):
                    local.bootstrap.enroll()
                self.assertEqual(run.call_args.args[0], [local.bootstrap.BASE / "tailscale", "up", *expected,
                                                          "--timeout=5m"])
        with patch.object(Path, "resolve", return_value=Path("/nix/store/test-output")), patch.object(
            local.subprocess, "run", side_effect=[subprocess.CompletedProcess([], 0), KeyboardInterrupt]
        ):
            state = local.apply()
            self.assertEqual(state["status"], "insufficient")
            self.assertIn("resume", state["message"])

    def test_apply_failure_cannot_claim_complete(self):
        with patch.object(Path, "resolve", return_value=Path("/nix/store/test-output")), patch.object(
            local.subprocess, "run", side_effect=[subprocess.CompletedProcess([], 0), subprocess.CompletedProcess([], 1)]
        ):
            self.assertEqual(local.apply()["status"], "insufficient")


if __name__ == "__main__":
    unittest.main()
