import contextlib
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
        self.cold = self.enterContext(patch.object(local.bootstrap, "inspect"))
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
        if cmd[1:] == ["version"]:
            return subprocess.CompletedProcess(cmd, 0, self.local_version)
        self.fail("Unexpected command: " + repr(cmd))

    def no_service(self):
        self.service.update(LoadState="not-found", FragmentPath="", UnitFileState="", ActiveState="inactive", MainPID="0")
        self.pids.return_value = set()

    def install_cli(self):
        self.local_version = local.inspect()["selected_version"] + "\n"
        self.base.mkdir()
        (self.base / "tailscale").touch(mode=0o755)

    def test_clean_plan_omits_build_and_detects_foreign_state(self):
        self.no_service()
        self.assertEqual(local.inspect()["status"], "changes")
        self.cold.assert_called_once_with({})
        self.run.assert_not_called()
        self.cold.side_effect = ValueError("unowned enrollment")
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

    def test_own_cli_resume_and_older_release(self):
        self.no_service()
        self.install_cli()
        self.assertEqual(local.tailscale_cli(), str(self.base / "tailscale"))
        self.assertEqual(local.inspect()["status"], "changes")
        self.local_version = "1.88.4\n"
        self.assertEqual(local.apply()["status"], "insufficient")
        self.service.update(LoadState="loaded", FragmentPath=str(self.base / local.bootstrap.UNIT), MainPID="42",
                            UnitFileState="enabled", ActiveState="active")
        self.pids.return_value = {"42"}
        self.assertEqual(local.apply()["status"], "no-change")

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
