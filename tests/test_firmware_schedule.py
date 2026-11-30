"""Enrollment ownership and recovery using a disposable filesystem and service manager."""

import argparse
import datetime as dt
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from firmware import schedule as fw


class Windows(unittest.TestCase):
    def test_window_boundaries_and_timezone(self):
        p = fw._selected("23:55-00:10")
        for minute, expected in (("23:54", False), ("23:55", True), ("00:09", True), ("00:10", False)):
            now = dt.datetime.fromisoformat("2026-01-17T" + minute + "+00:00")
            self.assertEqual(fw.in_window(p, now), expected)
        self.assertTrue(fw.in_window(p, dt.datetime.fromisoformat("2026-01-17T02:56:00+03:00")))
        self.assertFalse(fw.in_window(fw._selected()))

    def test_invalid_or_insufficient_windows(self):
        for value in ("1:00-02:00", "24:00-01:00", "12:60-13:10", "23:57-00:06", "12:00-12:00"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                fw._selected(value)


class Enrollment(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        store = self.root / "nix/store"
        package = store / ("a" * 32 + "-sparkwerx-firmware")
        paths = {"STORE": store, "PACKAGE": package, "OWNER": os.getuid()}
        for name in ("SYSTEM", "CONFIG", "GCROOT", "DESKTOP"):
            paths[name] = self.root / getattr(fw, name).relative_to("/")
        self.enterContext(mock.patch.multiple(fw, **paths))
        for name in ("bin/sparkwerx-firmware", "share/xdg/autostart/" + fw.DESKTOP.name,
                     *["lib/systemd/system/" + name for name in (fw.SERVICE, *fw.TIMERS)]):
            file = package / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        self.vendor = self.root / "usr/lib/systemd/system"
        for directory in (self.vendor, fw.SYSTEM, fw.GCROOT.parent):
            directory.mkdir(parents=True)
        secure = fw._secure
        self.enterContext(mock.patch.object(fw, "_secure", lambda path, kind:
                                           secure(path, kind) if path.is_relative_to(self.root) else None))
        self.states = {}
        self.observations = {fw.SERVICE: {"Result": "success"}}
        self.calls = []
        self.needs_reload = set()
        self.unloaded = set()
        self.fail_start = False
        self.enterContext(mock.patch.object(fw, "_systemctl", self.systemctl))
        self.enterContext(mock.patch.object(fw, "_pin", lambda package: fw.GCROOT.symlink_to(package)))
        self.parser = argparse.ArgumentParser()
        fw.add_arguments(self.parser.add_subparsers())

    def systemctl(self, action, *args):
        if action == "show" and args[0] == "--property=UnitPath":
            return f"{fw.SYSTEM} {self.vendor}"
        if action == "show":
            name = args[0]
            unit = fw.SYSTEM / name
            loaded = unit.exists() and name not in self.unloaded
            reload = "yes" if name in self.needs_reload else "no"
            state = self.states.get(name, "inactive")
            fields = args[-1].removeprefix("--property=").split(",")
            observations = "".join(f"{k}={v}\n" for k, v in self.observations.get(name, {}).items() if k in fields)
            return (f"LoadState={'loaded' if loaded else 'not-found'}\nActiveState={state}\nJob=\n"
                    f"DropInPaths=\nNeedDaemonReload={reload}\nFragmentPath={unit.resolve() if loaded else ''}\n"
                    + observations)
        self.calls.append((action, *args))
        if action == "daemon-reload":
            self.needs_reload.clear()
            self.unloaded.clear()
        if action == "start":
            if self.fail_start:
                raise ValueError("fixture interrupted activation")
            self.states[args[0]] = "active"
        if action in ("stop", "reset-failed"):
            self.states[args[0]] = "inactive"
        return ""

    def cli(self, *args):
        return fw.dispatch(self.parser.parse_args(["schedule", *args]))

    def test_resume_idempotence_disable_preserves_admin_files(self):
        plan = self.cli("plan")
        self.assertFalse(fw.CONFIG.exists())
        self.assertEqual(plan["change"], "enable")
        self.fail_start = True
        with self.assertRaisesRegex(ValueError, "interrupted"):
            self.cli("enable")
        self.assertFalse(self.cli("status")["active"])
        self.fail_start = False
        self.assertTrue(self.cli("enable")["active"])
        self.assertEqual(fw.policy(), fw._selected())
        self.assertEqual(fw.GCROOT.readlink(), fw.PACKAGE)
        self.assertTrue(fw.notification_enrolled())
        calls = len(self.calls)
        self.assertEqual(self.cli("plan")["change"], "none")
        self.assertTrue(self.cli("enable")["active"])
        self.assertEqual(len(self.calls), calls)
        keep = fw.CONFIG.parent / "unrelated"
        keep.touch()
        self.assertFalse(self.cli("disable")["enrolled"])
        self.assertTrue(keep.is_file())
        self.assertFalse(fw.GCROOT.is_symlink())
        self.assertFalse(fw.DESKTOP.is_symlink())
        self.assertFalse(fw.notification_enrolled())
        self.assertFalse(self.cli("disable")["active"])

    def test_auto_requires_explicit_switch_and_survives_busy_service(self):
        self.cli("enable", "--auto-window", "18:05-18:15")
        self.assertEqual(self.cli("plan")["change"], "disable-first")
        with self.assertRaisesRegex(ValueError, "Disable the previous"):
            self.cli("enable")
        self.states[fw.SERVICE] = "activating"
        with self.assertRaisesRegex(ValueError, "service is running"):
            self.cli("disable")
        self.assertTrue(fw.GCROOT.is_symlink())
        self.assertTrue(self.cli("status")["active"])
        self.states[fw.SERVICE] = "failed"
        self.cli("disable")
        self.assertIn(("reset-failed", fw.SERVICE), self.calls)
        self.assertNotIn(("stop", fw.SERVICE), self.calls)

    def test_does_not_claim_vendors_overrides_or_existing_links(self):
        for path in (self.vendor / fw.TIMERS[1], fw.SYSTEM / (fw.SERVICE + ".d"),
                     fw.DESKTOP, fw.GCROOT):
            with self.subTest(path=path):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
                with self.assertRaises(ValueError):
                    self.cli("enable")
                self.assertTrue(path.is_file())
                self.assertFalse(fw.CONFIG.exists())
                path.unlink()
        self.cli("enable")
        fw.DESKTOP.unlink()
        fw.DESKTOP.symlink_to("/elsewhere")
        with self.assertRaises(ValueError):
            self.cli("disable")
        self.assertTrue(fw.GCROOT.is_symlink())
        self.assertTrue(self.states[fw.TIMERS[0]] == "active")

    def test_partial_install_cannot_authorize_tick(self):
        self.cli("enable")
        fw.GCROOT.unlink()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            fw.policy()
        self.assertFalse(self.cli("status")["complete"])
        self.assertTrue(self.cli("enable")["complete"])
        self.assertEqual(fw.policy(), fw._selected())

    def test_disable_recovers_receipt_after_package_was_collected(self):
        fw._write_receipt(fw.PACKAGE, fw._selected())
        fw.PACKAGE.rename(self.root / "collected")
        self.assertFalse(self.cli("status")["complete"])
        self.assertFalse(self.cli("disable")["enrolled"])
        self.assertFalse(fw.CONFIG.exists())

    def test_pristine_reads_check_existing_ancestors_without_installing_nix(self):
        nix = self.root / "nix"
        nix.rename(self.root / "uninstalled")
        self.assertFalse(self.cli("status")["current"])
        plan = self.cli("plan")
        self.assertEqual(plan["change"], "enable")
        self.assertFalse(plan["units"]["timer"]["loaded"])
        with self.assertRaises(FileNotFoundError):
            self.cli("enable")
        self.assertFalse(nix.exists())
        self.assertFalse(fw.CONFIG.exists())
        nix.symlink_to(self.root / "uninstalled")
        for action in ("status", "plan"):
            with self.assertRaisesRegex(ValueError, "protected root-owned"):
                self.cli(action)

    def test_missing_gcroots_parent_blocks_enrollment_before_receipt(self):
        fw.GCROOT.parent.rmdir()
        self.assertEqual(self.cli("plan")["change"], "enable")
        with self.assertRaises(FileNotFoundError):
            self.cli("enable")
        self.assertFalse(fw.CONFIG.exists())

    def test_status_distinguishes_unrun_timer_and_independent_service_execution(self):
        cold = self.cli("status")
        self.assertEqual(cold["observations"], {
            "timer": {"last_trigger_utc": None, "next_due_utc": None},
            "service": {"active_state": "inactive", "last_start_utc": None, "last_exit_utc": None, "result": None},
        })
        enabled = self.cli("enable")
        self.assertNotIn("observations", enabled)
        due = "Mon 2026-11-30 09:00:00 UTC"
        self.observations[fw.TIMERS[0]] = {"NextElapseUSecRealtime": due}
        armed = self.cli("status")
        self.assertEqual({k: v for k, v in armed.items() if k != "observations"}, enabled)
        self.assertEqual(armed["observations"]["timer"], {"last_trigger_utc": None, "next_due_utc": due})
        self.assertIsNone(armed["observations"]["service"]["result"])
        trigger = "Sun 2026-11-29 09:00:00 UTC"
        self.observations[fw.TIMERS[0]]["LastTriggerUSec"] = trigger
        start, end = "Sun 2026-11-29 14:00:00.000003 UTC", "Sun 2026-11-29 14:00:01.000100 UTC"
        self.observations[fw.SERVICE].update(ExecMainStartTimestamp=start)
        self.states[fw.SERVICE] = "activating"
        self.assertIsNone(self.cli("status")["observations"]["service"]["result"])
        self.observations[fw.SERVICE].update(ExecMainExitTimestamp=end, Result="exit-code")
        self.states[fw.SERVICE] = "failed"
        self.needs_reload.add(fw.SERVICE)
        calls = list(self.calls)
        status = self.cli("status")
        self.assertFalse(status["current"])
        self.assertEqual(status["observations"], {
            "timer": {"last_trigger_utc": trigger, "next_due_utc": due},
            "service": {"active_state": "failed", "last_start_utc": start, "last_exit_utc": end, "result": "exit-code"},
        })
        self.assertEqual(self.calls, calls)

    def test_stale_loaded_units_and_missing_service_require_reload(self):
        self.cli("enable")
        for name, unit in (("timer", fw.TIMERS[0]), ("service", fw.SERVICE)):
            self.needs_reload.add(unit)
            status = self.cli("status")
            self.assertTrue(status["active"])
            self.assertFalse(status["current"])
            self.assertEqual(status["units"][name], {"loaded": True, "need_daemon_reload": True})
            self.assertEqual(self.cli("plan")["change"], "enable")
            count = self.calls.count(("daemon-reload",))
            self.assertTrue(self.cli("enable")["current"])
            self.assertEqual(self.calls.count(("daemon-reload",)), count + 1)
            self.assertEqual(self.cli("plan")["change"], "none")
        self.unloaded.add(fw.SERVICE)
        status = self.cli("status")
        self.assertFalse(status["current"])
        self.assertFalse(status["units"]["service"]["loaded"])
        self.assertEqual(self.cli("plan")["change"], "enable")
        self.assertTrue(self.cli("enable")["current"])
