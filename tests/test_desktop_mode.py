"""Host-local mode lifecycle with a disposable filesystem and fake systemd."""

from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from desktop import mode


class FixtureHost(mode.Host):
    def __init__(self, root):
        super().__init__(root, os.geteuid())
        self.units.mkdir(parents=True)
        self.state.parent.mkdir(parents=True)
        (root / "run").mkdir()
        self.active_units = set((*mode.GRAPHICS, *mode.BASE, "multi-user.target"))
        self.invocations = {unit: f"{number:032x}" for number, unit in enumerate(mode.BASE, 1)}
        self.boot_id = "1" * 32
        self.calls = []
        self.queue = {}
        self.dropins = {}
        self.load_override = None
        self.fail_after_start = False
        self.kms_pending = False
        self.timer_state = "waiting"
        self.graph_needs_reload = False

    def platform(self):
        pass

    def boot(self):
        return self.boot_id

    def unit(self, requested):
        name = "gdm.service" if requested == "display-manager.service" else requested
        known = (*mode.GRAPHICS, *mode.BASE, "multi-user.target")
        managed = self.units / name
        if name in known:
            fragment = f"/usr/lib/systemd/system/{name}"
        else:
            fragment = str(managed) if managed.is_file() else ""
        need_reload = self.graph_needs_reload and name in mode.GRAPHICS
        return mode.Unit(name, "loaded" if fragment else "not-found",
                         "active" if name in self.active_units else "inactive", fragment,
                         self.invocations.get(name, ""), "yes" if need_reload else "no", self.dropins.get(name, ""),
                         self.queue.get(name, "0"), self.timer_state if name == mode.TIMER else "")

    def command(self, program, *args, check=True):
        self.calls.append((program, *args))
        if program == "/usr/bin/nvidia-smi":
            return "NVIDIA GB10"
        if program == "/usr/bin/systemd-run":
            if not self.guard_ready(self.record()):
                raise AssertionError("detached worker launched before rollback was armed")
            return ""
        if args == ("get-default",):
            return self.load_override or (mode.TARGET if self.link(self.default) == mode.TARGET else mode.GRAPHICAL)
        if args == ("is-enabled", mode.TIMER):
            return "enabled" if (self.wants / mode.TIMER).is_symlink() else "disabled"
        if args == ("is-system-running",):
            return "running"
        if args == ("daemon-reload",):
            self.graph_needs_reload = False
            return ""
        if args == ("start", "--no-block", mode.ROLLBACK):
            return ""
        if args[0] == "start":
            if mode.TARGET in args[1:]:
                self.active_units.difference_update(mode.GRAPHICS)
            self.active_units.update(args[1:])
            if mode.TARGET in args[1:] and self.fail_after_start:
                raise mode.ModeError("simulated interruption after the graphical units stopped")
            return ""
        if args[0] == "stop":
            self.active_units.difference_update(args[1:])
            return ""
        raise AssertionError(args)


class DesktopModeTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.host = FixtureHost(Path(directory))
        self.kms_check = self.enterContext(patch.dict(sys.modules, {
            "desktop.kms": type("Kms", (), {"require_quiescent": staticmethod(self.kms_quiescent)}),
        }))

    def kms_quiescent(self):
        if self.host.kms_pending:
            raise RuntimeError("a KMS transition is pending")

    def main(self, *args):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = mode.main(args, self.host)
        return result, out.getvalue(), err.getvalue()

    def launch(self, destination):
        result, _, errors = self.main("apply", destination)
        self.assertEqual(result, 0, errors)
        return self.host.record()["id"]

    def finish(self):
        record = self.host.record()
        self.host.run_worker("_apply", record["id"])
        self.assertEqual(self.host.record()["phase"], "ready")
        result, _, errors = self.main("confirm")
        self.assertEqual(result, 0, errors)
        self.assertEqual(self.host.record()["mode"], record["destination"])
        self.assert_disarmed()

    def assert_disarmed(self):
        self.assertFalse(self.host.worker.exists())
        self.assertFalse((self.host.units / mode.ROLLBACK).exists())
        self.assertFalse((self.host.units / mode.TIMER).exists())
        self.assertFalse(os.path.lexists(self.host.wants / mode.TIMER))

    def test_plan_is_read_only_and_unknown_is_refused(self):
        status, output, _ = self.main("plan", "headless")
        self.assertEqual(status, 0)
        self.assertIn("Verified factory mode and its boot target", output)
        self.assertIn("stop GDM and the Dashboard GUI", output)
        self.assertFalse(self.host.state.exists())
        self.assertFalse(any(call[1] in ("start", "stop", "daemon-reload") for call in self.host.calls))
        self.host.active_units.remove("dgx-dashboard.service")
        status, _, errors = self.main("plan", "headless")
        self.assertEqual(status, 1)
        self.assertIn("dgx-dashboard.service", errors)

    def test_confirmed_round_trip_restores_original_factory_link(self):
        raw_factory_link = "/lib/systemd/system/graphical.target"
        self.host.default.symlink_to(raw_factory_link)
        initial = self.host.protected()
        self.launch("headless")
        self.assertEqual(self.host.link(self.host.default), raw_factory_link)
        with self.assertRaisesRegex(mode.ModeError, "pending"):
            mode.require_quiescent(self.host)
        self.assertEqual(self.main("confirm")[0], 1)
        self.finish()
        self.assertEqual(self.host.link(self.host.default), mode.TARGET)
        target = (self.host.units / mode.TARGET).read_text()
        self.assertIn("Conflicts=graphical.target gdm.service dgx-dashboard.service", target)
        self.assertNotIn("dgx-dashboard-admin.service", target)
        self.assertTrue(set(mode.GRAPHICS).isdisjoint(self.host.active_units))
        self.assertEqual(self.host.protected(), initial)
        mode.require_quiescent(self.host)
        self.assertIn("already in headless", self.main("apply", "headless")[1])
        self.launch("factory")
        self.finish()
        self.assertEqual(self.host.link(self.host.default), raw_factory_link)
        self.assertTrue(set(mode.GRAPHICS).issubset(self.host.active_units))
        self.assertEqual(self.host.protected(), initial)
        self.assertFalse((self.host.units / mode.TARGET).exists())

    def test_automatic_rollback_restores_absent_factory_override_after_reboot(self):
        identifier = self.launch("headless")
        self.host.run_worker("_apply", identifier)
        self.host.boot_id = "2" * 32
        self.host.invocations = dict.fromkeys(mode.BASE, "a" * 32)
        status, _, errors = self.main("confirm")
        self.assertEqual(status, 1)
        self.assertIn("rebooted", errors)
        self.host.run_worker("_rollback", identifier)
        self.assertEqual(self.host.record()["mode"], "factory")
        self.assertFalse(os.path.lexists(self.host.default))
        self.assert_disarmed()

    def test_rollback_reloads_a_graph_left_stale_during_staging(self):
        identifier = self.launch("headless")
        (self.host.units / mode.TARGET).write_bytes(mode.TARGET_UNIT)
        self.host.default.symlink_to(mode.TARGET)
        self.host.graph_needs_reload = True
        self.host.run_worker("_rollback", identifier)
        self.assertEqual(self.host.record()["mode"], "factory")
        self.assertFalse(os.path.lexists(self.host.default))
        self.assert_disarmed()

    def test_restrictive_root_umask_does_not_hide_the_unprivileged_journal(self):
        before = os.umask(0o077)
        try:
            self.launch("headless")
        finally:
            os.umask(before)
        self.assertEqual(stat.S_IMODE(self.host.state.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(self.host.journal.stat().st_mode), 0o644)

    def test_failed_switch_recovers_when_runtime_changed_before_the_error(self):
        identifier = self.launch("headless")
        self.host.fail_after_start = True
        with self.assertRaisesRegex(mode.ModeError, "simulated interruption"):
            self.host.run_worker("_apply", identifier)
        self.assertTrue(set(mode.GRAPHICS).issubset(self.host.active_units))
        self.assertEqual(self.host.record()["mode"], "factory")
        self.assertFalse(os.path.lexists(self.host.default))
        self.assert_disarmed()

    def test_reverse_timeout_retains_committed_headless_mode(self):
        self.launch("headless")
        self.finish()
        identifier = self.launch("factory")
        self.host.run_worker("_apply", identifier)
        self.host.run_worker("_rollback", identifier)
        self.assertEqual(self.host.record()["mode"], "headless")
        self.assertEqual(self.host.link(self.host.default), mode.TARGET)
        self.assertTrue(set(mode.GRAPHICS).isdisjoint(self.host.active_units))
        self.assert_disarmed()

    def test_elapsed_timer_and_restarted_services_refuse_confirmation(self):
        identifier = self.launch("headless")
        self.host.run_worker("_apply", identifier)
        self.host.timer_state = "elapsed"
        self.assertIn("timer is no longer armed", self.main("confirm")[2])
        self.host.timer_state = "waiting"
        self.host.invocations[mode.BASE[0]] = "a" * 32
        self.assertIn("protected service restarted", self.main("confirm")[2])
        with redirect_stderr(StringIO()) as errors:
            self.host.run_worker("_rollback", identifier)
        self.assertIn("prior mode was restored", errors.getvalue())
        self.assertEqual(self.host.record()["mode"], "factory")
        self.assert_disarmed()

    def test_foreign_boot_configuration_and_guard_are_preserved(self):
        self.host.default.symlink_to("custom.target")
        status, _, errors = self.main("apply", "headless")
        self.assertEqual(status, 1)
        self.assertIn("unsupported factory default.target link", errors)
        self.assertEqual(self.host.link(self.host.default), "custom.target")
        self.assertFalse(self.host.state.exists())
        self.host.default.unlink()
        foreign = self.host.units / mode.ROLLBACK
        foreign.write_text("foreign file")
        self.assertEqual(self.main("apply", "headless")[0], 1)
        self.assertEqual(foreign.read_text(), "foreign file")
        self.assertIsNone(self.host.record())

    def test_rollback_refuses_a_foreign_default_installed_mid_change(self):
        identifier = self.launch("headless")
        self.host.run_worker("_apply", identifier)
        self.host.default.unlink()
        self.host.default.symlink_to("custom.target")
        with self.assertRaisesRegex(mode.ModeError, "owned elsewhere"):
            self.host.run_worker("_rollback", identifier)
        self.assertEqual(self.host.link(self.host.default), "custom.target")
        self.assertTrue(mode.pending(self.host.record()))
        self.assertTrue(self.host.guard_ready(self.host.record()))

    def test_incomplete_guard_can_be_cleared_from_original_mode(self):
        with patch.object(self.host, "arm", side_effect=mode.ModeError("interrupted before arm")):
            self.assertEqual(self.main("apply", "headless")[0], 1)
        self.assertTrue(mode.pending(self.host.record()))
        self.assertEqual(self.main("rollback")[0], 0)
        self.assertEqual(self.host.record()["mode"], "factory")
        self.assert_disarmed()

    def test_manual_rollback_preempts_a_previously_queued_apply(self):
        identifier = self.launch("headless")
        self.assertEqual(self.main("rollback")[0], 0)
        self.host.run_worker("_apply", identifier)
        self.assertFalse(os.path.lexists(self.host.default))
        self.assertTrue(set(mode.GRAPHICS).issubset(self.host.active_units))
        self.host.run_worker("_rollback", identifier)
        self.assertEqual(self.host.record()["mode"], "factory")
        self.assert_disarmed()

    def test_accepted_manual_rollback_cannot_be_overridden_by_confirmation(self):
        identifier = self.launch("headless")
        self.host.run_worker("_apply", identifier)
        self.assertEqual(self.main("rollback")[0], 0)
        self.assertNotEqual(self.main("confirm")[0], 0)
        self.host.run_worker("_rollback", identifier)
        self.assertEqual(self.host.record()["mode"], "factory")
        self.assert_disarmed()

    def test_old_detached_worker_cannot_roll_back_new_transition(self):
        old = self.launch("headless")
        self.finish()
        new = self.launch("factory")
        self.assertNotEqual(old, new)
        self.host.run_worker("_rollback", old)
        self.assertEqual(self.host.record()["id"], new)
        self.assertEqual(self.host.record()["phase"], "armed")

    def test_shared_controller_rejects_pending_kms_and_busy_or_queued_streaming(self):
        self.host.active_units.add(mode.STREAM[0])
        self.assertIn("Moonlight session", self.main("apply", "headless")[2])
        self.host.active_units.remove(mode.STREAM[0])
        self.host.queue[mode.STREAM[1]] = "529"
        self.assertIn("Moonlight session", self.main("apply", "headless")[2])
        self.host.queue.clear()
        self.host.kms_pending = True
        self.assertIn("KMS transition", self.main("apply", "headless")[2])
        self.assertIsNone(self.host.record())

    def test_bundled_worker_runs_in_isolated_python(self):
        self.launch("headless")
        with zipfile.ZipFile(BytesIO(self.host.worker.read_bytes())) as archive:
            self.assertEqual(set(archive.namelist()), {
                "__main__.py", "desktop/__init__.py", "desktop/mode.py", "desktop/lock.py",
            })
        invocation = subprocess.run([sys.executable, "-I", "-B", str(self.host.worker), "--help"],
                                    cwd=self.host.root, capture_output=True, text=True, check=True)
        self.assertIn("sparkwerx desktop mode", invocation.stdout)


if __name__ == "__main__":
    unittest.main()
