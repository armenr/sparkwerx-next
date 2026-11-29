import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sessions import cli, graphics, runtime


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
                )
            }
            tools = {key: str(root / key) for key in ("libgbm.so.1", "libdrm.so.2")}
            directory = root / "session"
            env = graphics.bridge(directory, libs, tools, vulkan_icd=icd)
            self.assertEqual(env["LD_LIBRARY_PATH"], str(directory))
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
