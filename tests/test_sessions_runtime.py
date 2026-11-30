import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sessions import cli, graphics, greeter, runtime


class RuntimeTest(unittest.TestCase):
    def test_vendor_component_bridge_is_narrow_and_preserves_icd_api_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            icd = root / "nvidia_icd.json"
            icd.write_text(
                json.dumps(
                    {
                        "file_format_version": "1.0.0",
                        "ICD": {
                            "library_path": "libGLX_nvidia.so.0",
                            "api_version": "1.4.0",
                        },
                    }
                )
            )
            libs = {
                key: root / key
                for key in (
                    "libGLX_nvidia.so.0",
                    "libEGL_nvidia.so.0",
                    "libnvidia-allocator.so.1",
                    "libnvidia-egl-wayland.so.1",
                    "libnvidia-egl-gbm.so.1",
                    "libnvidia-egl-xcb.so.1",
                )
            }
            tools = {
                key: str(root / key)
                for key in ("libgbm.so.1", "libdrm.so.2", "libwayland-server.so.0")
            }
            directory = root / "session"
            env = graphics.bridge(directory, libs, tools, vulkan_icd=icd)
            self.assertEqual(env["LD_LIBRARY_PATH"], str(directory))
            self.assertEqual(
                (directory / "libwayland-server.so.0").readlink(),
                Path(tools["libwayland-server.so.0"]),
            )
            self.assertEqual(env["GBM_BACKEND"], "nvidia-drm")
            self.assertEqual(
                [
                    Path(path).stem
                    for path in env["__EGL_EXTERNAL_PLATFORM_CONFIG_FILENAMES"].split(
                        ":"
                    )
                ],
                ["gbm", "wayland", "xcb"],
            )
            self.assertEqual(
                (directory / "nvidia-drm_gbm.so").readlink(),
                libs["libnvidia-allocator.so.1"],
            )
            vk = json.loads(Path(env["VK_DRIVER_FILES"]).read_text())["ICD"]
            self.assertEqual(
                vk,
                {
                    "api_version": "1.4.0",
                    "library_path": str(directory / "libGLX_nvidia.so.0"),
                },
            )
            self.assertNotIn("/usr/lib", env["LD_LIBRARY_PATH"])

    def test_unreadable_modeset_is_distinct_from_disabled(self):
        with patch.object(Path, "read_text", side_effect=PermissionError):
            self.assertIsNone(graphics.modeset())
        for value, expected in (("Y\n", True), ("N\n", False), ("", None)):
            with patch.object(Path, "read_text", return_value=value):
                self.assertIs(graphics.modeset(), expected)

    def test_logout_reaps_the_backend_even_if_socket_path_is_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wayland-1"
            pidfile = Path(tmp) / "pid"
            # The watcher compares filesystem identities. Keep a link to the
            # former entry so inode replacement is deterministic on all hosts.
            path.touch()
            (Path(tmp) / "former-entry").hardlink_to(path)
            program = (
                "import os, pathlib, sys, time\n"
                "path = pathlib.Path(sys.argv[1]); path.unlink()\n"
                "path.touch()\n"
                "pathlib.Path(sys.argv[2]).write_text(str(os.getpid()))\n"
                "time.sleep(30)"
            )
            self.assertEqual(
                runtime.managed_child(
                    [sys.executable, "-c", program, str(path), str(pidfile)],
                    os.environ.copy(),
                    socket_path=path,
                ),
                0,
            )
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pidfile.read_text()), 0)

    def test_portal_handles_native_compositor_desktop_case(self):
        for value, kind in (
            ("umbriel", "noctalia"),
            ("Umbriel", "noctalia"),
            ("Hyprland", "hyprland"),
        ):
            with patch.dict(os.environ, XDG_CURRENT_DESKTOP=value):
                self.assertEqual(runtime.desktop(), kind)
        with (
            patch.dict(os.environ, XDG_CURRENT_DESKTOP="ubuntu:GNOME"),
            self.assertRaises(graphics.SessionError),
        ):
            runtime.portal("luciole", {})

    def test_physical_verification_ignores_disabled_outputs(self):
        rows = [
            {"name": "HDMI-A-1", "enabled": True, "powered": False},
            {"name": "DP-2", "enabled": True, "powered": True},
        ]
        self.assertEqual(runtime.compositor_connectors("noctalia", rows), {"DP-2"})
        rows = [{"name": "DP-2", "width": 1920, "height": 1080, "disabled": True}]
        self.assertEqual(runtime.compositor_connectors("hyprland", rows), set())

    def test_verifier_accepts_only_physical_local_logins(self):
        base = f"User={os.getuid()}\nSeat=seat0\nActive=yes\nClass=user\nService=gdm-password\n"
        with patch.dict(os.environ, XDG_SESSION_ID="c5"):
            with patch.object(
                runtime, "run", return_value=base + "Remote=no\nType=wayland"
            ):
                self.assertEqual(runtime.login_session()["Seat"], "seat0")
            for service in (greeter.USER_PAM, greeter.GREETER_PAM):
                facts = base.replace("gdm-password", service) + "Remote=no\nType=wayland"
                with patch.object(runtime, "run", return_value=facts):
                    if service == greeter.USER_PAM:
                        self.assertEqual(runtime.login_session()["Service"], service)
                    else:
                        with self.assertRaises(graphics.SessionError):
                            runtime.login_session()
            for extra in ("Remote=yes\nType=wayland", "Remote=no\nType=tty"):
                with (
                    patch.object(runtime, "run", return_value=base + extra),
                    self.assertRaises(graphics.SessionError),
                ):
                    runtime.login_session()

    def test_probe_reports_non_spark_without_mutation(self):
        out = io.StringIO()
        with (
            patch("sessions.cli.platform.machine", return_value="x86_64"),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(cli.main(["preflight"]), 1)
        self.assertFalse(json.loads(out.getvalue())["ready"])

    def test_probe_recognizes_factory_smbios_and_device_tree_models(self):
        with (
            patch("sessions.cli.platform.machine", return_value="aarch64"),
            patch.object(Path, "is_file", return_value=True),
            patch.object(Path, "exists", return_value=True),
            patch.object(graphics, "modeset", return_value=None),
            patch.object(graphics, "gpu"),
            patch.object(graphics, "driver_files"),
            patch.object(graphics, "vulkan_metadata"),
            patch("sessions.cli.subprocess.run"),
        ):
            for model in (
                "NVIDIA_DGX_Spark\n",
                "NVIDIA DGX Spark\0",
                "nvidia-dgx-spark",
            ):
                with (
                    self.subTest(model=model),
                    patch.object(Path, "read_text", return_value=model),
                ):
                    self.assertTrue(cli.preflight()["ready"])
            with patch.object(Path, "read_text", return_value="NVIDIA_DGX_H100"):
                self.assertFalse(cli.preflight()["ready"])
