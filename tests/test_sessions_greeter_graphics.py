import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sessions import graphics, greeter_graphics


class GreeterKmsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.sysfs = self.root / "sys/class/drm"
        self.sysfs.mkdir(parents=True)
        self.parameter = self.root / "sys/module/nvidia_drm/parameters/modeset"
        self.parameter.parent.mkdir(parents=True)
        self.parameter.write_text("Y\n")
        self.nodes = {"card": self.root / "dev/dri/card1", "renderD": self.root / "dev/dri/renderD128"}
        self.detect = self.enterContext(patch.object(graphics, "gpu", return_value=self.nodes))

    def connector(self, name, status, modes):
        port = self.sysfs / name
        port.mkdir()
        (port / "status").write_text(status)
        (port / "modes").write_text(modes)

    def test_factory_framebuffer_cannot_qualify_the_selected_nvidia_card(self):
        self.connector("card0-Unknown-1", "connected\n", "1920x1080\n")
        self.connector("card10-HDMI-A-1", "connected\n", "3840x2160\n")
        self.parameter.write_text("N\n")
        with self.assertRaisesRegex(graphics.SessionError, "modesetting is disabled"):
            graphics.require_greeter_kms(self.root)
        self.parameter.write_text("Y\n")
        with self.assertRaisesRegex(graphics.SessionError, "card1 has no connected KMS output"):
            graphics.require_greeter_kms(self.root)
        self.detect.assert_called_once_with(self.sysfs, self.root / "dev/dri")

    def test_requires_connection_and_mode_on_the_same_gb10_output(self):
        self.connector("card1-DP-1", "disconnected\n", "1920x1080\n")
        self.connector("card1-HDMI-A-1", "connected\n", "\n")
        with self.assertRaisesRegex(graphics.SessionError, "advertised mode"):
            graphics.require_greeter_kms(self.root)
        (self.sysfs / "card1-HDMI-A-1/modes").write_text("1920x1080\n")
        self.assertEqual(graphics.require_greeter_kms(self.root), self.nodes)

    def test_root_requires_modeset_evidence_and_unprivileged_preview_can_use_connector(self):
        self.connector("card1-HDMI-A-1", "connected\n", "1920x1080\n")
        self.parameter.unlink()
        with patch.object(graphics.os, "geteuid", return_value=0):
            with self.assertRaisesRegex(graphics.SessionError, "as root"):
                graphics.require_greeter_kms(self.root)
        with patch.object(graphics.os, "geteuid", return_value=1000):
            self.assertEqual(graphics.require_greeter_kms(self.root), self.nodes)

    def test_missing_connector_information_fails_closed(self):
        self.connector("card1-DP-1", "connected\n", "")
        (self.sysfs / "card1-DP-1/modes").unlink()
        with self.assertRaisesRegex(graphics.SessionError, "cannot inspect GB10 display"):
            graphics.require_greeter_kms(self.root)

    def test_greeter_supplies_wayland_server_to_the_shared_vendor_bridge(self):
        with (
            patch.dict(greeter_graphics.os.environ, GREETD_SOCK="/run/test-greetd.sock"),
            patch.object(greeter_graphics.os, "getuid", return_value=999),
            patch.object(greeter_graphics, "require_greeter_kms", return_value=self.nodes),
            patch.object(greeter_graphics, "factory_environment", return_value=(self.nodes, {})) as bridge,
            patch.object(greeter_graphics, "managed_child", return_value=0) as launch,
        ):
            self.assertEqual(greeter_graphics.main("upstream", "greeter", "compositor", "gbm", "drm", "server"), 0)
        self.assertEqual(bridge.call_args.args[1], {
            "libgbm.so.1": "gbm", "libdrm.so.2": "drm", "libwayland-server.so.0": "server",
        })
        self.assertEqual(bridge.call_args.kwargs["devices"], self.nodes)
        self.assertEqual(launch.call_args.args[1]["WLR_DRM_DEVICES"], str(self.nodes["card"]))
