"""Exercise the cold-start management lifecycle without a physical Spark or tailnet."""

import hashlib
import io
import json
import os
import select
import signal
import tarfile
from contextlib import redirect_stdout
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import management as m
import package as builder


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(self.tmp)
        self.base = root / "provider"
        self.units = root / "system"
        self.units.mkdir()
        (self.units / "multi-user.target.wants").mkdir()
        self.state = root / "state"
        self.tun = root / "tun"
        self.enterContext(patch.multiple(m, BASE=self.base, SYSTEM=self.units, STATE=self.state, TUNNEL=self.tun))
        # Paths outside the fixture stand for a clean factory installation.
        real_exists = m.exists
        self.enterContext(patch.object(m, "exists", side_effect=lambda p: p.is_relative_to(root) and real_exists(p)))
        self.enterContext(patch.object(m.shutil, "which", return_value=None))
        self.enterContext(patch.object(m, "secure_parents"))
        self.enterContext(patch.object(m, "secure"))
        self.enterContext(patch.object(os, "geteuid", return_value=1000))
        props = {"LoadState": "not-found", "FragmentPath": "", "DropInPaths": "", "MainPID": "0",
                 "ActiveState": "inactive", "UnitFileState": "", "NeedDaemonReload": "no"}
        self.service = self.enterContext(patch.object(m, "system_state", return_value=props))
        self.daemons = self.enterContext(patch.object(
            m, "live_daemons", side_effect=lambda: {props["MainPID"]} if props["ActiveState"] == "active" else set()))
        self.commands = self.enterContext(patch.object(subprocess, "run", side_effect=self.systemctl))
        self.enroll = self.enterContext(patch.object(m, "enroll"))
        self.bundle = self.enterContext(zipfile.ZipFile(io.BytesIO(), "w"))
        pin = {"version": "1.2.3", "files": {}}
        for name in m.FILES:
            value = name.encode()
            self.bundle.writestr(name, value)
            pin["files"][name] = hashlib.sha256(value).hexdigest()
        self.bundle.writestr("release.json", json.dumps(pin))

    def systemctl(self, args, **_kwargs):
        state = self.service.return_value
        if "daemon-reload" in args:
            state["NeedDaemonReload"] = "no"
            if (self.units / m.UNIT).exists():
                state.update(LoadState="loaded", FragmentPath=str(self.base / m.UNIT))
            else:
                state.update(LoadState="not-found", FragmentPath="", UnitFileState="")
        elif "enable" in args:
            link = self.units / "multi-user.target.wants" / m.UNIT
            link.symlink_to(self.base / m.UNIT)
            # Noble systemd 255 marks the unit stale when the wants link is
            # created without reloading. Starting the unit does not clear it.
            state.update(UnitFileState="enabled", NeedDaemonReload="yes" if "--no-reload" in args else "no")
        elif "start" in args:
            state.update(ActiveState="active", MainPID="100")
        elif "stop" in args:
            state.update(ActiveState="inactive", MainPID="0")
        elif "disable" in args:
            state.update(UnitFileState="disabled")

    def test_plan_failure_resume_reapply_and_deactivation(self):
        m.manage(self.bundle, "plan")
        self.assertFalse(self.base.exists())
        self.commands.assert_not_called()
        self.enroll.side_effect = RuntimeError("browser session interrupted")
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            m.manage(self.bundle, "apply")
        inode = (self.base / "tailscaled").stat().st_ino
        self.enroll.side_effect = None
        m.manage(self.bundle, "apply")
        self.assertEqual((self.base / "tailscaled").stat().st_ino, inode)
        self.state.mkdir()
        identity = self.state / "tailscaled.state"
        identity.write_bytes(b"fixture-enrollment")
        m.manage(self.bundle, "rollback")
        self.assertFalse((self.units / m.UNIT).exists())
        self.assertEqual(identity.read_bytes(), b"fixture-enrollment")
        m.manage(self.bundle, "apply")
        self.assertEqual(identity.read_bytes(), b"fixture-enrollment")

    def test_existing_provider_enrollment_and_symlink_are_preserved(self):
        self.state.mkdir()
        with self.assertRaisesRegex(ValueError, "enrollment"):
            m.manage(self.bundle, "apply")
        self.state.rmdir()
        self.daemons.side_effect = None
        self.daemons.return_value = {"42"}
        with self.assertRaisesRegex(ValueError, "different owner"):
            m.manage(self.bundle, "apply")
        self.daemons.return_value = set()
        link = self.units / m.UNIT
        link.symlink_to("/nonexistent")
        with self.assertRaisesRegex(ValueError, "another provider"):
            m.manage(self.bundle, "apply")
        self.assertTrue(link.is_symlink())
        link.unlink()
        self.service.return_value["DropInPaths"] = "/etc/example.conf"
        with self.assertRaisesRegex(ValueError, "override"):
            m.manage(self.bundle, "apply")
        self.commands.assert_not_called()
        self.assertFalse(self.base.exists())

    def test_external_edits_and_later_package_are_preserved(self):
        m.manage(self.bundle, "apply")
        daemon = self.base / "tailscaled"
        daemon.write_bytes(b"other release")
        self.commands.reset_mock()
        with self.assertRaisesRegex(ValueError, "differ"):
            m.manage(self.bundle, "apply")
        with self.assertRaisesRegex(ValueError, "differ"):
            m.manage(self.bundle, "rollback")
        self.assertEqual(daemon.read_bytes(), b"other release")
        self.commands.assert_not_called()

    def test_indirect_unit_links_and_loaded_fragment_cannot_claim_ownership(self):
        m.manage(self.bundle, "apply")
        unit = self.units / m.UNIT
        proxy = Path(self.tmp) / "untrusted"
        proxy.symlink_to(self.base / m.UNIT)
        unit.unlink()
        unit.symlink_to(proxy)
        self.commands.reset_mock()
        with self.assertRaisesRegex(ValueError, "another provider"):
            m.manage(self.bundle, "rollback")
        unit.unlink()
        unit.symlink_to(self.base / m.UNIT)
        self.service.return_value.update(LoadState="loaded", FragmentPath=str(proxy))
        with self.assertRaisesRegex(ValueError, "override"):
            m.manage(self.bundle, "apply")
        self.commands.assert_not_called()

    def test_private_handoff_checks_account_dns_and_stable_id(self):
        def result(account="ada", dns="spark.example.test", stable="fixture-id"):
            return subprocess.CompletedProcess([], 0, json.dumps({"identity": [account, dns, stable]}))
        self.commands.side_effect = None
        self.commands.return_value = result()
        managed = self.base / "tailscale"
        managed.parent.mkdir(parents=True, exist_ok=True)
        managed.write_bytes(b"fixture")
        managed.chmod(0o755)
        m.verify_handoff("ada@spark.example.test", "fixture-id")
        self.assertEqual(self.commands.call_args.args[0][0], str(managed))
        for reported in (result(account="root"), result(stable="prior-id"), result(dns="spark-1.example.test.")):
            self.commands.return_value = reported
            with self.assertRaisesRegex(ValueError, "differs"):
                m.verify_handoff("ada@spark.example.test", "fixture-id")

    def test_dropin_observed_after_reload_prevents_start_and_enrollment(self):
        def changed(args, **kwargs):
            self.systemctl(args, **kwargs)
            if "daemon-reload" in args:
                self.service.return_value["DropInPaths"] = "/etc/foreign.conf"
        self.commands.side_effect = changed
        with self.assertRaisesRegex(ValueError, "override"):
            m.manage(self.bundle, "apply")
        self.assertEqual(self.commands.call_count, 1)
        self.enroll.assert_not_called()

    def test_enable_reloads_and_rechecks_effective_unit_before_start(self):
        def override_on_enable(args, **kwargs):
            self.systemctl(args, **kwargs)
            if "enable" in args and "--no-reload" not in args:
                self.service.return_value["DropInPaths"] = "/etc/foreign.conf"

        self.commands.side_effect = override_on_enable
        with self.assertRaisesRegex(ValueError, "override"):
            m.manage(self.bundle, "apply")
        self.assertEqual([call.args[0] for call in self.commands.call_args_list], [
            [m.SYSTEMCTL, "daemon-reload"], [m.SYSTEMCTL, "enable", m.UNIT],
        ])
        self.enroll.assert_not_called()

    def seed_interrupted_install(self):
        # The old installer started the pinned service, then stopped before
        # enrollment because its final inspection observed NeedDaemonReload=yes.
        m.install(self.bundle, json.loads(self.bundle.read("release.json")))
        (self.units / m.UNIT).symlink_to(self.base / m.UNIT)
        (self.units / "multi-user.target.wants" / m.UNIT).symlink_to(self.base / m.UNIT)
        self.service.return_value.update(LoadState="loaded", FragmentPath=str(self.units / m.UNIT),
                                         ActiveState="active", MainPID="100", UnitFileState="enabled",
                                         NeedDaemonReload="yes")

    def test_plan_and_apply_resume_owned_stale_service_without_restart(self):
        self.seed_interrupted_install()
        with redirect_stdout(io.StringIO()) as output:
            m.manage(self.bundle, "plan")
        self.assertIn("reload", output.getvalue().lower())
        self.commands.assert_not_called()
        self.enroll.assert_not_called()
        m.manage(self.bundle, "apply")
        self.commands.assert_called_once_with([m.SYSTEMCTL, "daemon-reload"], check=True)
        self.enroll.assert_called_once_with()

    def test_resume_refuses_override_revealed_by_reload_before_enrollment(self):
        self.seed_interrupted_install()

        def override_on_reload(args, **kwargs):
            self.systemctl(args, **kwargs)
            if "daemon-reload" in args:
                self.service.return_value["DropInPaths"] = "/etc/foreign.conf"

        self.commands.side_effect = override_on_reload
        with self.assertRaisesRegex(ValueError, "override"):
            m.manage(self.bundle, "apply")
        self.commands.assert_called_once_with([m.SYSTEMCTL, "daemon-reload"], check=True)
        self.enroll.assert_not_called()

    def test_installed_running_release_needs_no_systemd_command(self):
        m.manage(self.bundle, "apply")
        self.service.return_value.update(LoadState="loaded", ActiveState="active",
                                         UnitFileState="enabled", MainPID="100", FragmentPath=str(self.base / m.UNIT))
        self.commands.reset_mock()
        with patch.object(os, "geteuid", return_value=1000):
            m.manage(self.bundle, "apply")
        self.commands.assert_not_called()


@unittest.skipUnless(Path("/usr/bin/sha256sum").is_file() and Path("/usr/bin/python3").is_file(),
                     "requires the target OS checksum tool and Python")
class ActivationCommandTests(unittest.TestCase):
    def test_interrupted_verified_command_cleans_its_private_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "bootstrap"
            root.mkdir()
            (root.parent / "lib").symlink_to(Path(builder.__file__).resolve().parent.parent / "lib", target_is_directory=True)
            (root / "management.py").write_text(
                "import pathlib, signal, sys\nprint(pathlib.Path(sys.argv[0]).parent, flush=True)\nsignal.pause()\n"
            )
            (root / m.UNIT).write_text("fixture")
            archive = root / "vendor.tgz"
            with tarfile.open(archive, "w:gz") as vendor:
                for name in ("tailscale", "tailscaled"):
                    item = tarfile.TarInfo("tailscale_1.2.3_arm64/" + name)
                    item.size = 1
                    vendor.addfile(item, io.BytesIO(b"x"))
            pin = root / "pin.json"
            manifest = {"version": "1.2.3", "archiveSha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                        "files": {name: hashlib.sha256(b"x" if name != m.UNIT else b"fixture").hexdigest()
                                  for name in m.FILES}}
            pin.write_text(json.dumps(manifest))
            with patch.object(builder, "__file__", str(root / "package.py")):
                builder.package(pin, archive, root)
                manifest["files"]["tailscale"] = "0" * 64
                pin.write_text(json.dumps(manifest))
                wrong_output = root / "wrong-output"
                wrong_output.mkdir()
                with self.assertRaisesRegex(ValueError, "pinned release manifest"):
                    builder.package(pin, archive, wrong_output)
            with subprocess.Popen(["/bin/sh", str(root / "plan.txt")], cwd=root, start_new_session=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as proc:
                try:
                    self.assertTrue(select.select([proc.stdout], [], [], 8)[0], "verified command did not start")
                    stage = Path(proc.stdout.readline().strip())
                    self.assertTrue(stage.name.startswith("sparkwerx-bootstrap."))
                    self.assertTrue((stage / "p.pyz").is_file())
                    os.killpg(proc.pid, signal.SIGTERM)
                    proc.communicate(timeout=8)
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertFalse(stage.exists())
                finally:
                    if proc.poll() is None:
                        os.killpg(proc.pid, signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()
