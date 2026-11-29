import contextlib
import io
import json
import unittest
from unittest.mock import Mock, patch

from desktop import cli


class DesktopInventoryTest(unittest.TestCase):
    def test_factory_and_partial_state(self):
        host, boot = Mock(), Mock()
        host.record.return_value = None
        host.mode.return_value = ("factory", "/private/example", {"private": "value"})
        boot.loaded.return_value = "N"
        result = cli.inventory(host, boot)
        self.assertEqual(result, {"schemaVersion": 1, "dgxSpark": True, "mode": "factory", "loadedModeset": False})
        host.mode.side_effect = PermissionError
        self.assertEqual(cli.inventory(host, boot)["mode"], "unverified")

    def test_pending_change_and_other_platform(self):
        host, boot = Mock(), Mock()
        host.record.return_value = {"phase": "ready"}
        self.assertEqual(cli.inventory(host, boot)["mode"], "transition")
        host.mode.assert_not_called()
        host.platform.side_effect = ValueError
        self.assertEqual(cli.inventory(host, boot), {
            "schemaVersion": 1, "dgxSpark": False, "mode": "unverified", "loadedModeset": None,
        })

    def test_entry_points(self):
        with patch("desktop.mode.main", return_value=3) as command:
            self.assertEqual(cli.main(["mode", "plan", "headless"]), 3)
            command.assert_called_once_with(["plan", "headless"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["kms", "plan"]), 0)
        self.assertFalse(json.loads(out.getvalue())["rebootPerformed"])
