"""Run the local generation CLI against disposable Linux host state."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from system import generations


MARKER = "/etc/sparkwerx/system-canary"
UNIT_DIR = "/etc/systemd/system"
CANARY = "sparkwerx-system-canary.service"
MANAGER = "system-manager.target"
UNITS = (CANARY, MANAGER, "sysinit-reactivation.target")
CANARY_WANT = f"{UNIT_DIR}/{MANAGER}.wants/{CANARY}"
BOOT_WANT = f"{UNIT_DIR}/default.target.wants/{MANAGER}"
SERVICE = "sparkwerx-system-guard.service"
TIMER = "sparkwerx-system-guard.timer"
TIMER_WANT = f"{UNIT_DIR}/timers.target.wants/{TIMER}"
PROFILE = "/nix/var/nix/profiles/system-manager-profiles/system-manager"
CURRENT_ROOT = "/nix/var/nix/gcroots/system-manager-current"
RETAINED_ROOTS = "/nix/var/nix/gcroots/sparkwerx-system-generations"
JOURNAL = "/var/lib/sparkwerx/system-generations/state.json"
MANAGER_STATE = "/var/lib/system-manager/state/system-manager-state.json"


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def link(path, target):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        path.unlink()
    path.symlink_to(target)


class Interrupted(BaseException):
    """Represent losing the command process before it can handle the failure."""


class FixtureHost(generations.Host):
    def __init__(self, root):
        super().__init__(root=root)
        self.at = 1_800_000_000
        self.elapsed = 600
        self.boot = "72908a6a-54a6-4672-ad76-e7ec99659b30"
        self.units = set()
        self.systemd_properties = {}
        self.manifests = {}
        self.guard_checks = []
        self.interrupt = None
        self.disable_arming = False
        for directory in (UNIT_DIR, "/nix/store", "/nix/var/nix/profiles", "/nix/var/nix/gcroots", "/var/lib"):
            self.path(directory).mkdir(parents=True, exist_ok=True)

    def now(self):
        return self.at

    def uptime(self):
        return self.elapsed

    def boot_id(self):
        return self.boot

    def candidate(self, fingerprint, marker, *, boot=False):
        target = self.path(f"/nix/store/{fingerprint * 32}-system-manager")
        (target / "bin").mkdir(parents=True)
        for operation in ("register-profile", "activate", "deactivate", "preActivationAssertions", "system-manager-engine"):
            tool = target / "bin" / operation
            tool.write_text("#!/bin/sh\nexit 127\n")
            tool.chmod(0o755)
        payload = target / "payload"
        marker_file = payload / MARKER.removeprefix("/etc/")
        marker_file.parent.mkdir(parents=True)
        marker_file.write_text(f"owner=SparkWerx\nmarker={marker}\n")
        unit_map = {}
        for unit in UNITS:
            source = payload / unit
            source.write_text("[Unit]\nDescription=Fixture\n")
            unit_map[unit] = {"storePath": str(source), "masked": False}
        write_json(target / "services/services.json", unit_map)
        etc_dir = target / "etc"
        unit_tree = etc_dir / "systemd/system"
        unit_tree.mkdir(parents=True)
        for unit in UNITS:
            link(unit_tree / unit, unit_map[unit]["storePath"])
        link(unit_tree / f"{MANAGER}.wants/{CANARY}", f"../{CANARY}")
        if boot:
            link(unit_tree / f"default.target.wants/{MANAGER}", f"../{MANAGER}")
        link(etc_dir / "sparkwerx/system-canary", marker_file)
        entries = {}
        for name, source in (("sparkwerx/system-canary", payload), ("systemd/system", etc_dir)):
            entries[name] = {
                "enable": True, "target": name, "source": str(source), "mode": "symlink",
                "replaceExisting": False, "uid": 0, "gid": 0, "user": "+0", "group": "+0",
            }
        write_json(target / "etcFiles/etcFiles.json", {"entries": entries, "staticEnv": str(etc_dir)})
        paths = {MARKER: marker_file, CANARY_WANT: Path(unit_map[CANARY]["storePath"])}
        paths.update({f"{UNIT_DIR}/{unit}": Path(row["storePath"]) for unit, row in unit_map.items()})
        if boot:
            paths[BOOT_WANT] = Path(unit_map[MANAGER]["storePath"])
        self.manifests[target] = paths, unit_map
        return target

    def register(self, target):
        profile = self.path(PROFILE)
        if profile.resolve() != target:
            history = profile.parent.glob(f"{profile.name}-*-link")
            number = max((int(path.name.split("-")[-2]) for path in history), default=0) + 1
            entry = profile.with_name(f"{profile.name}-{number}-link")
            link(entry, target)
            link(profile, entry.name)
        if self.interrupt == "profile":
            self.interrupt = None
            raise Interrupted("profile selected before upstream GC root update")
        link(self.path(CURRENT_ROOT), target)

    def tracked_paths(self):
        state = self.path(MANAGER_STATE)
        return set(json.loads(state.read_text())["fileTree"]["files"]) if state.exists() else set()

    def activate(self, target):
        paths, units = self.manifests[target]
        if self.interrupt == "link":
            name = BOOT_WANT if BOOT_WANT in paths else MARKER
            link(self.path(name), paths[name])
            self.interrupt = None
            raise Interrupted("linked candidate file before upstream state publication")
        tracked = self.tracked_paths()
        if any(os.path.lexists(self.path(name)) for name in paths.keys() - tracked):
            raise subprocess.CalledProcessError(1, ("activate", str(target)), stderr="fixture untracked path collision")
        for name in tracked - paths.keys():
            self.path(name).unlink(missing_ok=True)
        for name, value in paths.items():
            link(self.path(name), value)
        write_json(self.path(MANAGER_STATE), {
            "fileTree": {"files": list(paths), "backedUpFiles": []},
            "services": units,
            "version": 1,
        })
        self.units.update(UNITS)
        if self.interrupt == "activate":
            self.interrupt = None
            raise Interrupted("lost worker after upstream activation")

    def deactivate(self):
        for name in self.tracked_paths():
            self.path(name).unlink(missing_ok=True)
        write_json(self.path(MANAGER_STATE), {
            "fileTree": {"files": [], "backedUpFiles": []}, "services": {}, "version": 0,
        })
        self.units.difference_update(UNITS)

    def record_guard(self, target):
        journal = json.loads(self.path(JOURNAL).read_text())
        self.guard_checks.append({
            "target": target,
            "pending": journal.get("pending"),
            "retained": {path.resolve() for path in self.path(RETAINED_ROOTS).iterdir()},
            "enabled": self.path(TIMER_WANT).is_symlink(),
            "active": TIMER in self.units,
            "service": self.path(f"{UNIT_DIR}/{SERVICE}").read_text(),
            "timer": self.path(f"{UNIT_DIR}/{TIMER}").read_text(),
        })

    def run(self, *argv):
        argv = tuple(map(str, argv))
        program = Path(argv[0])
        if program.name in {"activate", "deactivate", "register-profile"}:
            target = program.parent.parent
            self.record_guard(target)
            if program.name == "register-profile":
                self.register(target)
            elif program.name == "activate":
                self.activate(target)
            else:
                self.deactivate()
            return ""
        if program.name == "systemctl":
            return self.run_systemctl(*argv[1:]).strip()
        if argv[:2] == ("nix-store", "--check-validity") and len(argv) == 3:
            if Path(argv[2]) not in self.manifests:
                raise subprocess.CalledProcessError(1, argv)
            return ""
        if argv[:5] == ("nix-store", "--option", "substitute", "false", "--add-root") and len(argv) == 8:
            root, operation, target = argv[5:]
            if operation != "--realise" or Path(target) not in self.manifests:
                raise subprocess.CalledProcessError(1, argv)
            Path(root).symlink_to(target)
            return root
        raise AssertionError(f"Unmodeled host command {argv!r}")

    def run_systemctl(self, operation, *args):
        unit = args[-1] if args else ""
        if operation == "daemon-reload":
            return ""
        if operation == "enable" and unit == TIMER:
            if self.disable_arming:
                raise subprocess.CalledProcessError(1, ("systemctl", operation, *args), stderr="fixture arming failure")
            link(self.path(TIMER_WANT), self.path(f"{UNIT_DIR}/{TIMER}"))
            if "--now" in args:
                self.units.add(TIMER)
            return ""
        if operation == "disable" and unit == TIMER:
            self.path(TIMER_WANT).unlink(missing_ok=True)
            if "--now" in args:
                self.units.discard(TIMER)
            return ""
        if operation == "start" and unit in {TIMER, *UNITS}:
            self.units.add(unit)
            return ""
        if operation == "stop" and unit in {TIMER, *UNITS}:
            self.units.discard(unit)
            return ""
        if operation in {"is-active", "is-enabled"}:
            state = unit in self.units if operation == "is-active" else self.path(TIMER_WANT).is_symlink()
            if not state:
                raise subprocess.CalledProcessError(3, ("systemctl", operation, *args))
            return "active\n" if operation == "is-active" else "enabled\n"
        if operation == "show":
            return self.show_systemd(args)
        raise AssertionError(f"Unmodeled systemctl {operation} {args!r}")

    def show_systemd(self, args):
        unit = next((arg for arg in args if arg.endswith((".service", ".timer", ".target"))), "")
        file = self.path(f"{UNIT_DIR}/{unit}")
        values = {
            "ActiveState": "active" if unit in self.units else "inactive",
            "DropInPaths": "",
            "FragmentPath": str(file) if file.exists() else "",
            "LoadState": "loaded" if file.exists() else "not-found",
            "NeedDaemonReload": "no",
            "SubState": "waiting" if unit == TIMER and unit in self.units else "dead",
            "UnitFileState": "enabled" if unit == TIMER and self.path(TIMER_WANT).is_symlink() else "",
            "WantedBy": "timers.target" if unit == TIMER and self.path(TIMER_WANT).is_symlink() else "",
            "Triggers": SERVICE if unit == TIMER and file.exists() else "",
            "TriggeredBy": TIMER if unit == SERVICE and file.exists() else "",
        }
        values.update(self.systemd_properties.get(unit, {}))
        properties = [arg.split("=", 1)[1] for arg in args if arg.startswith(("-p=", "--property="))]
        properties += [arg for index, arg in enumerate(args) if index and args[index - 1] in {"-p", "--property"}]
        properties = [key for group in properties for key in group.split(",")] or values.keys()
        if "--value" in args:
            return "".join(f"{values.get(key, '')}\n" for key in properties)
        return "".join(f"{key}={values.get(key, '')}\n" for key in properties)


class GenerationTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.host = FixtureHost(Path(workspace.name).resolve())
        self.first = self.host.candidate("a", "first")
        self.second = self.host.candidate("b", "second", boot=True)

    def cli(self, action, *args, uid=0, success=True):
        output, error = StringIO(), StringIO()
        with patch.object(generations.os, "geteuid", return_value=uid), redirect_stdout(output), redirect_stderr(error):
            code = generations.main([action, *map(str, args)], host=self.host)
        if success:
            self.assertEqual(code, 0, error.getvalue())
            return output.getvalue()
        self.assertNotEqual(code, 0, output.getvalue())
        return error.getvalue() + output.getvalue()

    def snapshot(self):
        result = {}
        for path in self.host.root.rglob("*"):
            if path.is_symlink():
                value = path.readlink()
            elif path.is_file():
                value = path.read_bytes()
            else:
                value = None
            result[path.relative_to(self.host.root)] = value
        return result

    def json_cli(self, action, *args, **kwargs):
        return json.loads(self.cli(action, *args, **kwargs))

    def assert_selected_active(self, target):
        host = self.host
        self.assertEqual(host.path(PROFILE).resolve(strict=True), target)
        self.assertEqual(host.path(CURRENT_ROOT).resolve(strict=True), target)
        self.assertEqual(host.path(MARKER).resolve(strict=True), host.manifests[target][0][MARKER])
        self.assertEqual(host.path(BOOT_WANT).is_symlink(), target == self.second)
        self.assertTrue(set(UNITS) <= host.units)

    def accept_first(self):
        self.cli("apply", self.first)
        self.cli("confirm")
        self.assert_selected_active(self.first)

    def test_plan_and_status_read_only_and_writes_require_root(self):
        before = self.snapshot()
        self.assertIsInstance(self.json_cli("plan", self.first, uid=65534), dict)
        self.assertIsInstance(self.json_cli("status", uid=65534), dict)
        for action, args in (("apply", (self.first,)), ("confirm", ()), ("rollback", ()), ("boot-guard", ())):
            with self.subTest(action=action):
                self.assertRegex(self.cli(action, *args, uid=65534, success=False), r"(?i)(root|permission)")
        self.assertEqual(self.snapshot(), before)

    def test_guard_and_gc_roots_precede_each_upstream_mutation(self):
        self.accept_first()
        self.host.guard_checks.clear()
        self.cli("apply", self.second)
        self.assertEqual(len(self.host.guard_checks), 2)
        for observation in self.host.guard_checks:
            self.assertEqual(observation["target"], self.second)
            self.assertTrue(observation["pending"])
            self.assertTrue(observation["enabled"] and observation["active"])
            self.assertTrue({self.first, self.second} <= observation["retained"])
            self.assertIn("boot-guard", observation["service"])
            self.assertIn(SERVICE, observation["timer"])
        self.assert_selected_active(self.second)
        status = self.json_cli("status")
        self.assertEqual(status["accepted"], str(self.first))
        self.assertEqual(status["active"], str(self.second))
        self.assertEqual(status["selected"], str(self.second))
        self.assertEqual(set(status["registered"].values()), {str(self.first), str(self.second)})
        self.assertIsNotNone(status["pending"])
        self.cli("confirm")
        self.assertFalse(self.host.path(TIMER_WANT).is_symlink())
        self.assertNotIn(TIMER, self.host.units)
        self.assertEqual({p.resolve() for p in self.host.path(RETAINED_ROOTS).iterdir()}, {self.first, self.second})
        status = self.json_cli("status")
        self.assertEqual(status["accepted"], str(self.second))
        self.assertIsNone(status["pending"])
        self.assertEqual(set(status["retained"]), {str(self.first), str(self.second)})

    def test_interrupted_partial_registration_recovers_after_deadline(self):
        self.accept_first()
        self.host.interrupt = "profile"
        with self.assertRaisesRegex(Interrupted, "profile selected"):
            self.cli("apply", self.second)
        self.assertEqual(self.host.path(PROFILE).resolve(strict=True), self.second)
        self.assertEqual(self.host.path(CURRENT_ROOT).resolve(strict=True), self.first)
        self.assertEqual(self.host.path(MARKER).read_text(), "owner=SparkWerx\nmarker=first\n")
        self.assertIn(TIMER, self.host.units)
        self.cli("boot-guard")
        self.assertEqual(self.host.path(PROFILE).resolve(strict=True), self.second)
        self.host.at += 3600
        self.cli("boot-guard")
        self.assert_selected_active(self.first)
        self.assertFalse(self.host.path(PROFILE + "-2-link").is_symlink())
        self.assertFalse(self.host.path(f"{RETAINED_ROOTS}/{self.second.name}").is_symlink())
        self.assertEqual(self.host.path(f"{RETAINED_ROOTS}/{self.first.name}").resolve(strict=True), self.first)
        self.cli("boot-guard")
        self.assert_selected_active(self.first)

    def test_interrupted_activation_can_be_recovered_after_reboot(self):
        self.accept_first()
        self.host.interrupt = "activate"
        with self.assertRaisesRegex(Interrupted, "after upstream activation"):
            self.cli("apply", self.second)
        self.assert_selected_active(self.second)
        self.host.boot = "380bc132-a1ab-4a20-b55c-0f8118a6fea2"
        self.cli("boot-guard")
        self.assert_selected_active(self.first)
        self.assertNotIn(TIMER, self.host.units)

    def test_deadline_expires_by_boot_clock_if_wall_clock_runs_backwards(self):
        self.accept_first()
        self.cli("apply", self.second)
        self.host.at -= 3600
        self.host.elapsed += 3600
        self.cli("boot-guard")
        self.assert_selected_active(self.first)

    def test_unrecorded_canary_link_does_not_survive_first_rollback(self):
        self.host.interrupt = "link"
        with self.assertRaisesRegex(Interrupted, "before upstream state"):
            self.cli("apply", self.first)
        self.assertTrue(self.host.path(MARKER).is_symlink())
        self.assertFalse(self.host.path(MANAGER_STATE).exists())
        self.cli("rollback")
        self.assertFalse(self.host.path(MARKER).is_symlink())
        self.assertFalse(self.host.path(PROFILE).is_symlink())
        self.assertFalse(self.host.path(TIMER_WANT).is_symlink())

    def test_unrecorded_boot_edge_does_not_survive_switch_rollback(self):
        self.accept_first()
        self.host.interrupt = "link"
        with self.assertRaisesRegex(Interrupted, "before upstream state"):
            self.cli("apply", self.second)
        self.assertTrue(self.host.path(BOOT_WANT).is_symlink())
        self.assertNotIn(BOOT_WANT, self.host.tracked_paths())
        self.cli("rollback")
        self.assert_selected_active(self.first)

    def test_retry_clears_unrecorded_boot_edge_before_upstream_activation(self):
        self.accept_first()
        self.host.interrupt = "link"
        with self.assertRaisesRegex(Interrupted, "before upstream state"):
            self.cli("apply", self.second)
        self.assertTrue(self.host.path(BOOT_WANT).is_symlink())
        self.assertNotIn(BOOT_WANT, self.host.tracked_paths())
        self.cli("apply", self.second)
        self.cli("confirm")
        self.assert_selected_active(self.second)

    def test_retry_finishes_partial_registration_without_duplicate_generation(self):
        self.accept_first()
        self.host.interrupt = "profile"
        with self.assertRaises(Interrupted):
            self.cli("apply", self.second)
        self.assertEqual(self.json_cli("plan", self.second)["plan"], "resume")
        self.cli("apply", self.second)
        self.cli("confirm")
        self.assert_selected_active(self.second)
        self.assertEqual(len(self.json_cli("status")["registered"]), 2)

    def test_arm_failure_stops_before_upstream_changes_and_can_retry(self):
        self.host.disable_arming = True
        self.cli("apply", self.first, success=False)
        self.assertFalse(self.host.guard_checks)
        self.assertFalse(self.host.path(PROFILE).exists())
        self.assertFalse(self.host.path(MARKER).exists())
        self.host.disable_arming = False
        self.cli("apply", self.first)
        self.cli("confirm")
        self.assert_selected_active(self.first)

    def test_first_rollback_removes_selection_and_active_state(self):
        self.cli("apply", self.first)
        self.cli("rollback")
        for name in (PROFILE, CURRENT_ROOT, MARKER, TIMER_WANT, CANARY_WANT, BOOT_WANT):
            path = self.host.path(name)
            self.assertFalse(path.exists() or path.is_symlink(), name)
        self.assertFalse(set(UNITS) & self.host.units)
        self.assertFalse(self.host.path(PROFILE + "-1-link").is_symlink())
        self.assertFalse(self.host.path(f"{RETAINED_ROOTS}/{self.first.name}").is_symlink())
        self.cli("rollback")

    def test_existing_foreign_profile_is_refused_before_mutation(self):
        self.host.register(self.first)
        before = self.snapshot()
        self.cli("apply", self.second, success=False)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.host.guard_checks)

    def test_foreign_managed_paths_and_guard_unit_are_preserved(self):
        for name in (MARKER, f"{UNIT_DIR}/{SERVICE}", f"{UNIT_DIR}/{TIMER}", TIMER_WANT):
            with self.subTest(name=name):
                foreign = self.host.path(name)
                foreign.parent.mkdir(parents=True, exist_ok=True)
                foreign.write_text("existing owner\n")
                before = self.snapshot()
                self.cli("apply", self.first, success=False)
                self.assertEqual(self.snapshot(), before)
                self.assertFalse(self.host.guard_checks)
                foreign.unlink()

    def test_foreign_drift_blocks_rollback_without_replacing_it(self):
        self.accept_first()
        self.cli("apply", self.second)
        foreign = self.host.path(MARKER)
        foreign.unlink()
        foreign.write_text("someone else's marker\n")
        before = self.snapshot()
        self.cli("rollback", success=False)
        self.assertEqual(self.snapshot(), before)
        self.assertIn(TIMER, self.host.units)

    def test_foreign_binding_to_guard_is_refused_before_arming(self):
        self.host.systemd_properties[TIMER] = {"BoundBy": "unrelated-owner.service"}
        before = self.snapshot()
        self.cli("apply", self.first, success=False)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.host.guard_checks)

    def test_unbounded_manifest_is_refused_before_any_mutation(self):
        config = self.first / "etcFiles/etcFiles.json"
        body = json.loads(config.read_text())
        body["entries"]["passwd"] = {"source": str(self.first / "payload")}
        write_json(config, body)
        before = self.snapshot()
        self.cli("apply", self.first, success=False)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.host.guard_checks)
