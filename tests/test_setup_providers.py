from contextlib import ExitStack
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from lib import setup_providers as providers


class SetupBaselineTests(unittest.TestCase):
    def test_apply_orders_enrollment_before_user_build_and_stops_on_failure(self):
        calls = []

        def record(name, result):
            def run():
                calls.append(name)
                return result
            return run

        ready = {"status": "no-change", "ownership": "existing", "message": "verified"}
        with ExitStack() as stack:
            for name, result in (
                ("userland.plan", "changes"), ("management_local.inspect", ready),
                ("userland.ensure_nix", 0), ("management_local.apply", ready), ("setup_firmware.apply", 0),
                ("userland.apply", 0), ("desktop_policy.apply", 1), ("setup_sessions.apply", 0),
            ):
                module, function = name.split(".")
                prefix = "lib." if module.startswith("setup_") else "lib.setup_providers."
                stack.enter_context(patch(prefix + name, side_effect=record(function + "/" + module, result)))
            self.assertEqual(providers.apply("join"), 1)
        self.assertEqual(calls, ["plan/userland", "inspect/management_local", "ensure_nix/userland",
                                 "apply/management_local", "apply/setup_firmware", "apply/userland",
                                 "apply/desktop_policy"])

    def test_incomplete_management_never_activates_the_account(self):
        with (patch.object(providers.userland, "plan", return_value="changes"),
              patch.object(providers.management_local, "inspect", return_value={
                  "ownership": "existing", "message": "unverified", "status": "insufficient"}),
              patch.object(providers.userland, "ensure_nix") as install):
            self.assertEqual(providers.apply("standalone"), 1)
            install.assert_not_called()

    def test_handoff_uses_this_accounts_actual_enrollment(self):
        with (patch.object(providers.management_local, "inspect", return_value={"status": "no-change"}),
              patch.object(providers.management_local, "tailscale_cli", return_value="/managed/tailscale"),
              patch.object(providers.management_local, "query") as query,
              patch.object(providers.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="alice", pw_uid=1001))):
            query.return_value = {"BackendState": "Running", "Self": {"ID": "n1234", "DNSName": "a.example.ts.net."}}
            self.assertEqual(providers.local_destination(), "alice@a.example.ts.net")
            query.assert_called_once_with("/managed/tailscale", "status", "--json", "--peers=false")
            query.return_value["BackendState"] = "NeedsLogin"
            self.assertIsNone(providers.local_destination())


if __name__ == "__main__":
    unittest.main()
