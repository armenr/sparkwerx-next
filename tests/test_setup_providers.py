from contextlib import ExitStack
import unittest
from unittest.mock import patch

from lib import setup_providers as providers


class SetupBaselineTests(unittest.TestCase):
    def test_apply_orders_enrollment_before_user_build_and_stops_on_failure(self):
        calls = []

        def record(name, result):
            def run(*args):
                calls.append(name)
                return result
            return run

        ready = {"status": "no-change", "ownership": "existing", "message": "verified"}
        with ExitStack() as stack:
            for name, result in (
                ("setup_firmware.plan", "changes"), ("desktop_policy.plan", "no-change"),
                ("setup_sessions.plan", "changes"), ("userland.plan", "changes"), ("management_local.inspect", ready),
                ("userland.ensure_nix", 0), ("management_local.apply", ready), ("setup_firmware.apply", 0),
                ("userland.apply", 0), ("desktop_policy.apply", 1), ("setup_sessions.apply", 0),
            ):
                module, function = name.split(".")
                prefix = "lib." if module.startswith("setup_") else "lib.setup_providers."
                stack.enter_context(patch(prefix + name, side_effect=record(function + "/" + module, result)))
            self.assertEqual(providers.apply("join"), 1)
        checked = ["inspect/management_local", "plan/setup_firmware", "plan/userland",
                   "plan/desktop_policy", "plan/setup_sessions"]
        self.assertEqual(calls, checked + ["ensure_nix/userland"] + checked + [
            "apply/setup_firmware", "apply/userland", "apply/desktop_policy"])


    def test_incomplete_management_never_activates_the_account(self):
        with (patch.object(providers.userland, "plan", return_value="changes"),
              patch.object(providers.management_local, "inspect", return_value={
                  "ownership": "existing", "message": "unverified", "status": "insufficient"}),
              patch.object(providers.userland, "ensure_nix") as install):
            self.assertEqual(providers.apply("standalone"), 1)
            install.assert_not_called()

    def test_core_adopts_verified_management_without_probing_legacy_or_absent_nix(self):
        ready = {"status": "no-change", "ownership": "existing", "message": "verified"}
        with ExitStack() as stack:
            stack.enter_context(patch.object(providers.management_local, "inspect", return_value=ready))
            for path in ("lib.setup_providers.userland.inspect_runtime", "lib.setup_providers.userland.plan",
                         "lib.setup_providers.userland.ensure_nix", "lib.setup_providers.userland.apply",
                         "lib.setup_providers.management_local.apply", "lib.setup_providers.desktop_policy.plan",
                         "lib.setup_firmware.plan", "lib.setup_sessions.plan", "lib.setup_firmware.apply",
                         "lib.setup_providers.desktop_policy.apply", "lib.setup_sessions.apply"):
                stack.enter_context(patch(path, side_effect=AssertionError(path)))
            self.assertEqual(providers.plan("first", cluster_only=True), "no-change")
            self.assertEqual(providers.apply("first", cluster_only=True), 0)
            ready["status"] = "insufficient"
            self.assertEqual(providers.plan("first", cluster_only=True), "insufficient")
            self.assertEqual(providers.apply("first", cluster_only=True), 1)

    def test_core_missing_management_uses_only_pinned_nix_runtime_and_enrollment(self):
        fresh = {"status": "changes", "ownership": "none", "message": "enroll"}
        ready = dict(fresh, status="no-change")
        with (patch.object(providers.management_local, "inspect", return_value=fresh),
              patch.object(providers.management_local, "apply", return_value=ready) as enroll,
              patch.object(providers.userland, "plan", side_effect=AssertionError("account plan")),
              patch.object(providers.userland, "inspect_runtime", return_value=("install", "pinned Nix")) as inspect,
              patch.object(providers.userland, "ensure_nix", return_value=0) as install):
            self.assertEqual(providers.plan("join", cluster_only=True), "changes")
            install.assert_not_called()
            enroll.assert_not_called()
            self.assertEqual(providers.apply("join", cluster_only=True), 0)
            install.assert_called_once_with()
            enroll.assert_called_once_with()
            inspect.side_effect = ValueError("unsupported legacy Nix")
            self.assertEqual(providers.plan("join", cluster_only=True), "insufficient")
            install.return_value = 1
            self.assertEqual(providers.apply("join", cluster_only=True), 1)
            enroll.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
