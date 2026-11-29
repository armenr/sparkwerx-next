"""Disposable streaming lifecycle, graphics identity and redacted diagnostics."""

from contextlib import ExitStack, redirect_stdout
import copy
from io import StringIO
import json
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from desktop.session import controller, display, firewall, hardware, report, worker


class FirewallFixture:
    def __init__(self):
        self.table = None
        self.operations = []

    def nft(self, program, *argv, data=None):
        if argv == ("--json", "list", "tables"):
            return json.dumps({"nftables": self.table[:1] if self.table else []})
        if argv == ("--json", "list", "table", "inet", firewall.TABLE):
            return json.dumps({"nftables": self.table})
        if argv == ("--json", "--file", "-"):
            batch = json.loads(data)["nftables"]
            assert self.table is None and tuple(batch[0]) == ("create",)
            self.table = [item["create"] if "create" in item else item["add"] for item in batch]
            self.operations.append("guard")
            return ""
        if argv == ("delete", "table", "inet", firewall.TABLE):
            self.table = None
            self.operations.append("unguard")
            return ""
        raise AssertionError(argv)


class StreamLifecycleTests(unittest.TestCase):
    def setUp(self):
        from desktop import kms, mode, lock

        # Production sets a private umask in the launcher process.
        prev = os.umask(0o077)
        self.addCleanup(os.umask, prev)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        path = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stdout = self.stack.enter_context(redirect_stdout(StringIO()))
        self.patch = lambda target, name, **kw: self.stack.enter_context(
            mock.patch.object(target, name, **kw)
        )
        for key in ("HISTORY", "ACTIVE", "PIN"):
            self.patch(controller, key, new=path / key)
        self.patch(
            controller,
            "BUNDLE",
            new=Path("/nix/store/" + "a" * 32 + "-sparkwerx-stream"),
        )
        self.patch(controller, "MANIFEST", new=path / "tools.json")
        controller.MANIFEST.write_text('{"nft":"nft","nixStore":"nix-store"}')
        self.gpu = {
            "driver": "1.2.3",
            "drm": {"card": "/dev/dri/card7", "render": "/dev/dri/renderD129"},
        }
        self.patch(hardware, "preflight", return_value=self.gpu)
        self.patch(controller, "verified_address", return_value="100.64.0.1")
        self.patch(controller.os, "geteuid", return_value=0)
        self.stack.enter_context(mock.patch.dict(os.environ, {"SUDO_UID": "1024"}))
        self.patch(controller.pwd, "getpwuid", return_value=SimpleNamespace(pw_gid=1024))
        self.patch(mode, "require_quiescent")
        self.patch(kms, "require_quiescent")
        self.patch(lock, "host_lock", side_effect=ExitStack)
        self.patch(
            controller,
            "private_directory",
            side_effect=lambda p: self.assertTrue(p.is_dir()),
        )
        self.patch(worker, "small_json", side_effect=lambda p, uid: json.loads(p.read_text()))
        self.patch(controller, "require_unit")
        self.nft = FirewallFixture()
        self.patch(firewall, "command", side_effect=self.nft.nft)
        self.patch(
            controller,
            "assert_ports_free",
            side_effect=lambda: self.nft.operations.append("quiet"),
        )
        self.states = {}

        def unit_info(name, context=None):
            if name in self.states:
                return {"ActiveState": self.states[name], "LoadState": "loaded"}
            return {"ActiveState": "inactive", "LoadState": "not-found"}

        def command(first, *args, **kwargs):
            if first == "nix-store":
                controller.PIN.symlink_to(controller.BUNDLE)
            elif first == "/usr/bin/systemctl" and args[0] == "stop":
                self.nft.operations.append("stop " + args[1])
                self.states[args[1]] = "inactive"
            else:
                raise AssertionError((first, args))

        def launch(unit, context, action, properties, devices=()):
            self.nft.operations.append("launch " + unit)
            self.properties[unit] = properties
            self.states[unit] = "active"

        self.properties = {}
        self.patch(controller, "command", side_effect=command)
        self.patch(controller, "unit_info", side_effect=unit_info)
        self.launch = self.patch(controller, "launch", side_effect=launch)
        self.network = firewall.Network("nft")

    def begin(self):
        controller.main(["start"])
        context = controller.read_context()
        with mock.patch.object(
            controller.time,
            "monotonic",
            return_value=context["started"] + controller.LIMIT,
        ):
            controller.guard(context, self.network)
        return context

    def test_guard_precedes_graphics_and_stops_after_ports(self):
        context = self.begin()
        stack = self.nft.operations
        self.assertLess(stack.index("guard"), stack.index("launch " + controller.WORKER))
        wg = self.properties[controller.WORKER]
        self.assertEqual(wg["BindsTo"], controller.GUARD)
        self.assertEqual(wg["RestrictNetworkInterfaces"], "lo tailscale0")
        self.assertEqual(wg["PrivateDevices"], "yes")
        self.assertIn("/dev/dri/card7", wg["BindPaths"])
        self.assertNotIn("/dev/uinput", wg["BindPaths"])
        self.assertIn("_cleanup", self.properties[controller.GUARD]["ExecStopPost"])
        self.assertEqual(self.properties[controller.GUARD]["RuntimeMaxSec"], "1800s")
        (Path(context["snapshot"]) / "result/ready.json").write_text('{"ready":true}')
        controller.main(["status"])
        self.assertIn("READY_FOR_PAIRING", self.stdout.getvalue())
        controller.main(["stop"])
        self.assertEqual(stack[-3:], ["stop " + controller.WORKER, "quiet", "unguard"])
        self.assertFalse(os.path.lexists(controller.ACTIVE))
        self.assertFalse(os.path.lexists(controller.PIN))
        self.assertTrue((Path(context["snapshot"]) / "finished.json").exists())
        controller.main(["stop"])

    def test_changed_guard_stops_worker_preserves_table_and_can_retry(self):
        self.begin()
        guard = copy.deepcopy(self.nft.table)
        self.nft.table[-1]["rule"]["expr"].pop()
        with self.assertRaisesRegex(RuntimeError, "changed"):
            controller.main(["stop"])
        self.assertEqual(self.states[controller.WORKER], "inactive")
        self.assertTrue(controller.ACTIVE.is_symlink())
        self.assertNotIn("unguard", self.nft.operations)
        self.nft.table = guard
        controller.main(["stop"])
        self.assertIn("unguard", self.nft.operations)

    def test_guard_failure_prevents_graphics(self):
        controller.main(["start"])
        context = controller.read_context()
        self.nft.table = [{"table": {"family": "inet", "name": firewall.TABLE}}]
        with self.assertRaisesRegex(RuntimeError, "already exists"):
            controller.guard(context, self.network)
        self.assertNotIn(controller.WORKER, self.states)

    def test_crash_before_worker_uses_guardian_stop_post(self):
        controller.main(["start"])
        context = controller.read_context()
        self.network.install(context)
        controller.main(["_cleanup"])
        self.assertEqual(self.nft.operations[-2:], ["quiet", "unguard"])

    def test_install_failure_releases_pin_and_state(self):
        self.launch.side_effect = RuntimeError("systemd unavailable")
        with self.assertRaisesRegex(RuntimeError, "systemd unavailable"):
            controller.main(["start"])
        self.assertFalse(os.path.lexists(controller.ACTIVE))
        self.assertFalse(os.path.lexists(controller.PIN))

    def test_occupied_ports_retain_guard_on_cleanup(self):
        self.begin()
        controller.assert_ports_free.side_effect = RuntimeError("occupied")
        with self.assertRaisesRegex(RuntimeError, "occupied"):
            controller.main(["stop"])
        self.assertNotIn("unguard", self.nft.operations)
        self.assertTrue(controller.ACTIVE.is_symlink())

    def test_status_refuses_an_unpinned_superseded_bundle(self):
        controller.main(["start"])
        # Reopen with a different version while the original runtime pin has
        # been removed. No newer code may silently take over the active table.
        controller.PIN.unlink()
        self.patch(controller, "BUNDLE", new=Path("/nix/store/" + "b" * 32 + "-sparkwerx-stream"))
        with self.assertRaisesRegex(RuntimeError, "lost its pinned"):
            controller.main(["status"])

    def test_orphaned_worker_never_reports_stopped(self):
        self.states[controller.WORKER] = "deactivating"
        for action in ("status", "stop"):
            with self.assertRaisesRegex(RuntimeError, "unowned"):
                controller.main([action])

    def test_second_start_does_not_adopt_existing_state(self):
        controller.main(["start"])
        with self.assertRaisesRegex(RuntimeError, "already present"):
            controller.main(["start"])
        self.assertEqual(self.launch.call_count, 1)


class StreamPolicyTests(unittest.TestCase):
    def test_firewall_coverage(self):
        _table, _chain, *rules = firewall.nft_shape("123456789abc")
        self.assertEqual(_table["table"]["family"], "inet")
        self.assertEqual(_chain["chain"]["policy"], "accept")
        coverage = {}
        for rule in rules:
            interface, ports, counter, drop = rule["rule"]["expr"]
            self.assertEqual(interface["match"]["op"], "!=")
            ingress = interface["match"]["right"]
            match_ports = ports["match"]["right"]
            transport = ports["match"]["left"]["payload"]["protocol"]
            for port in [match_ports] if type(match_ports) is int else match_ports["set"]:
                coverage[(transport, port)] = [ingress] if type(ingress) is str else ingress["set"]
            self.assertEqual(counter, {"counter": {"packets": 0, "bytes": 0}})
            self.assertEqual(drop, {"drop": None})
        for proto, ports in (("tcp", firewall.TCP), ("udp", firewall.UDP)):
            for port in ports:
                self.assertEqual(
                    coverage[(proto, port)],
                    ["lo"] if port == 47990 else ["lo", "tailscale0"],
                )

    def test_startup_requires_usable_encoder_results_and_exact_dimensions(self):
        p = display.PRESETS["4k60"]
        log = "Sunshine version: 1.2.3 commit: example\nScreencasting with Wayland's protocol\n[wlgrab] Selected monitor [private]\n[wlgrab] Resolution: 3840x2160\n"
        self.assertCountEqual(display.missing_evidence(log, p, "1.2.3"), list(display.CODECS))
        for name, codec in display.CODECS.items():
            log += f"Found {name} encoder: {codec} [nvenc]\n"
        self.assertEqual(display.missing_evidence(log, p, "1.2.3"), [])
        with self.assertRaisesRegex(RuntimeError, "unexpected display size"):
            display.missing_evidence(log, display.PRESETS["1440p120"], "1.2.3")

    def test_session_configuration_and_render_selection(self):
        directory = Path("/run/sw/user/sunshine")
        config = display.configuration(directory, "100.64.0.1", "/dev/dri/renderD129")
        self.assertEqual(config["adapter_name"], "/dev/dri/renderD129")
        self.assertEqual(config["upnp"], "disabled")
        self.assertEqual(config["address_family"], "ipv4")
        self.assertEqual(config["bind_address"], "100.64.0.1")
        self.assertEqual(config["lan_encryption_mode"], "2")
        for key in ("file_state", "credentials_file", "pkey", "cert", "file_apps"):
            self.assertEqual(Path(config[key]).parent, directory)
        config = display.render_config(display.PRESETS["1440p120"])
        self.assertIn('output = "", disabled = true', config)
        self.assertIn('mode = "2560x1440@120"', config)
        self.assertNotIn("exec", config)
        for address in ("0.0.0.0", "::", "127.0.0.1", "192.0.2.1"):
            with self.assertRaises(ValueError):
                display.configuration(directory, address, "/dev/dri/renderD129")
        hardware.validate_ipc_path(Path("/run/sw/user/r"))
        with self.assertRaisesRegex(ValueError, "too long"):
            hardware.validate_ipc_path(Path("/run") / ("x" * 40))

    def test_virtual_output_never_adopts_another_desktop(self):
        p = display.PRESETS["4k60"]

        def instances():
            return [{"instance": "test", "pid": 42}]

        ctl = mock.Mock(return_value=[{"name": "DP-1", "disabled": False}])
        with self.assertRaisesRegex(ValueError, "another active"):
            display.prepare_output(ctl, instances, "test", 42, p)
        ctl.assert_called_once_with("test", "monitors", "all")
        with self.assertRaisesRegex(ValueError, "does not match"):
            display.prepare_output(ctl, instances, "test", 43, p)

    def test_output_create_failure_rolls_back_only_its_instance(self):
        ctl = mock.Mock(side_effect=[[], "ok", [], "ok"])
        times = iter([1, 1, 20])
        with self.assertRaises(TimeoutError):
            display.prepare_output(
                ctl,
                lambda: [{"instance": "mine", "pid": 22}],
                "mine",
                22,
                display.PRESETS["4k60"],
                clock=lambda: next(times),
                wait=lambda _t: None,
            )
        self.assertEqual(ctl.call_args.args, ("mine", "output", "remove", display.OUTPUT))

    def test_reconnect_report_never_returns_private_text(self):
        log = "\n".join(
            f"[2026-11-20 10:00:0{i}]: {line}"
            for i, line in enumerate(
                (
                    "Info: CLIENT CONNECTED",
                    "Info: CLIENT DISCONNECTED",
                    "Info: CLIENT CONNECTED",
                    "Info: Password=private-value",
                    "Error: INVALID SECRET 12345 /home/private",
                    "Debug: Frame processing latency (min/max/avg): 40ms/60ms/46ms",
                )
            )
        )
        data = report.summarize(log)
        self.assertEqual(
            [e["event"] for e in data["events"]],
            [
                "client_connected",
                "client_disconnected",
                "client_connected",
                "host_processing_ms",
            ],
        )
        self.assertEqual(data["events"][-1]["mean"], 46)
        self.assertEqual(data["sunshine_errors"], 1)
        self.assertIsNone(data["canvas_submit_fps"])
        self.assertNotIn("private", json.dumps(data))
        self.assertNotIn("12345", json.dumps(data))


class DeviceDiscoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.sys_class = self.root / "sys/class/drm"
        self.dev_dri = self.root / "dev/dri"
        self.sys_class.mkdir(parents=True)
        self.dev_dri.mkdir(parents=True)
        self.nodes = {}
        self.real_lstat = Path.lstat
        patcher = mock.patch.object(
            Path,
            "lstat",
            lambda path, *args, **kwargs: self.node_lstat(path, *args, **kwargs),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def node_lstat(self, path, *args, **kwargs):
        if path in self.nodes:
            return self.nodes[path]
        return self.real_lstat(path, *args, **kwargs)

    def gpu(self, card="card0", render="renderD128", slot="0000:01:00.0", driver="nvidia"):
        device = self.root / "sys/devices" / slot
        device.mkdir(parents=True)
        pci = self.root / "sys/bus/pci"
        driver_path = pci / "drivers" / driver
        driver_path.mkdir(parents=True, exist_ok=True)
        (device / "subsystem").symlink_to(pci)
        (device / "driver").symlink_to(driver_path)
        (device / "vendor").write_text("0x10de\n")
        (device / "device").write_text("0x2e12\n")
        for name, minor, group in (
            (card, int(card[4:]), 44),
            (render, int(render[7:]), 993),
        ):
            self.drm_node(name, device, minor, group)
        return device

    def drm_node(self, name, device, minor, group):
        entry = self.sys_class / name
        entry.mkdir()
        (entry / "device").symlink_to(device)
        (entry / "dev").write_text(f"226:{minor}\n")
        node = self.dev_dri / name
        node.touch()
        self.nodes[node] = SimpleNamespace(
            st_mode=stat.S_IFCHR | 0o660,
            st_uid=0,
            st_gid=group,
            st_rdev=os.makedev(226, minor),
        )

    def discover(self):
        return hardware.discover(self.sys_class, self.dev_dri)

    def test_card_zero_and_nondefault_render_number_are_selected_by_identity(self):
        for card, render in (
            ("card0", "renderD128"),
            ("card1", "renderD129"),
            ("card7", "renderD135"),
        ):
            with self.subTest(card=card):
                self.gpu(card, render)
                result = self.discover()
                self.assertEqual(result["card"], str(self.dev_dri / card))
                self.assertEqual(result["render"], str(self.dev_dri / render))
                # Remove only this test's fixture entries before the next case.
                for entry in self.sys_class.iterdir():
                    (entry / "device").unlink()
                    (entry / "dev").unlink()
                    entry.rmdir()
                device = Path(result["pci_device"])
                for path in device.iterdir():
                    path.unlink()
                device.rmdir()

    def test_other_driver_and_connector_entries_do_not_select_a_gpu(self):
        self.gpu("card1")
        self.gpu("card0", "renderD129", slot="0000:00:00.0", driver="simpledrm")
        (self.sys_class / "card1-HDMI-A-1").mkdir()
        self.assertEqual(self.discover()["card"], str(self.dev_dri / "card1"))

    def test_no_nvidia_and_ambiguous_nvidia_cards_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "exactly one NVIDIA"):
            self.discover()
        self.gpu()
        self.gpu("card1", "renderD129", slot="000f:02:00.0")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.discover()

    def test_wrong_vendor_device_or_bus_is_rejected(self):
        device = self.gpu()
        for field, value in (("vendor", "0x8086"), ("device", "0xffff")):
            with self.subTest(field=field):
                original = (device / field).read_text()
                (device / field).write_text(value)
                with self.assertRaisesRegex(ValueError, "GB10 PCI"):
                    self.discover()
                (device / field).write_text(original)
        (device / "subsystem").unlink()
        (device / "subsystem").symlink_to(device)
        with self.assertRaisesRegex(ValueError, "GB10 PCI"):
            self.discover()

    def test_render_node_on_another_gpu_is_not_paired(self):
        self.gpu()
        other = self.root / "different-gpu"
        other.mkdir()
        link = self.sys_class / "renderD128/device"
        link.unlink()
        link.symlink_to(other)
        with self.assertRaisesRegex(ValueError, "same GPU"):
            self.discover()

    def test_duplicate_render_nodes_are_rejected(self):
        device = self.gpu()
        self.drm_node("renderD129", device, 129, 993)
        with self.assertRaisesRegex(ValueError, "one matching render"):
            self.discover()

    def test_device_type_owner_and_kernel_number_must_match(self):
        self.gpu()
        for name in ("card0", "renderD128"):
            info = self.nodes[self.dev_dri / name]
            for field, value in (
                ("st_mode", stat.S_IFREG | 0o660),
                ("st_mode", stat.S_IFLNK | 0o777),
                ("st_uid", 1000),
                ("st_rdev", os.makedev(226, 33)),
            ):
                with self.subTest(name=name, field=field):
                    original = getattr(info, field)
                    setattr(info, field, value)
                    with self.assertRaisesRegex(ValueError, "root-owned device matching sysfs"):
                        self.discover()
                    setattr(info, field, original)

    def test_missing_device_and_invalid_sysfs_number_are_rejected(self):
        self.gpu()
        node = self.dev_dri / "card0"
        node.unlink()
        del self.nodes[node]
        with self.assertRaisesRegex(ValueError, "node is missing"):
            self.discover()
        node.touch()
        (self.sys_class / "card0/dev").write_text("1:3\n")
        with self.assertRaisesRegex(ValueError, "number is unexpected"):
            self.discover()
