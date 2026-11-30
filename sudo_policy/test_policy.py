"""Evaluate permission proofs and safe publication without changing host sudoers."""

import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import policy


def entry(source="/etc/sudoers", users="ALL", groups="ALL", options="", commands=("ALL",)):
    lines = ["Sudoers entry: " + source, "    RunAsUsers: " + users]
    if groups:
        lines.append("    RunAsGroups: " + groups)
    if options:
        lines.append("    Options: " + options)
    return "\n".join([*lines, "    Commands:", *("\t" + command for command in commands), ""])


class PolicyTests(unittest.TestCase):
    def effective(self, *sections):
        return policy.authority(policy.privileges("\n".join(sections)))

    def test_full_admin_and_wildcard_runas_groups_are_separate_proofs(self):
        self.assertEqual(self.effective(entry()), (True, False))
        self.assertEqual(self.effective(entry(options="!authenticate")), (True, True))
        for groups in ("", "root"):
            self.assertFalse(self.effective(entry(groups=groups, options="!authenticate"))[1])
        self.assertEqual(self.effective(entry(users="root", groups="")), (True, False))
        self.assertEqual(self.effective(entry(users="daemon")), (False, False))
        self.assertEqual(self.effective(entry(commands=("/usr/bin/id",), options="!authenticate")), (False, False))

    def test_later_permissions_and_exceptions(self):
        self.assertEqual(self.effective(entry(), entry(commands=("/trusted/helper enable",), options="!authenticate")),
                         (True, False))
        self.assertEqual(self.effective(entry(options="!authenticate"), entry(commands=("/usr/bin/id",))),
                         (True, False))
        for narrow in (entry(commands=("!/usr/bin/id",)), entry(options="noexec, !authenticate"),
                       entry(commands=("ALL", "!/usr/bin/id"))):
            self.assertEqual(self.effective(entry(), narrow), (False, False))

    def test_own_rule_cannot_prove_preexisting_administrator(self):
        listing = policy.privileges(entry(str(policy.DIRECTORY / policy.NAME), options="!authenticate"))
        with (patch.object(policy, "ordinary_account", return_value=object()), patch.object(policy, "validate"),
              patch.object(policy, "listing", return_value=listing), patch.object(policy.os, "geteuid", return_value=0)):
            with self.assertRaisesRegex(ValueError, "independently verified"):
                policy.plan("owned", True)
        with (patch.object(policy, "ordinary_account", return_value=object()), patch.object(policy, "listing", return_value=listing),
              patch.object(policy.os, "geteuid", return_value=1000)):
            self.assertEqual(policy.plan("unverified", True)["status"], "changes")

    def test_root_refuses_ambiguous_source_or_later_deny(self):
        with (patch.object(policy, "ordinary_account", return_value=object()), patch.object(policy, "validate"),
              patch.object(policy.os, "geteuid", return_value=0)):
            for rules in (entry(""), entry() + entry(commands=("!/usr/bin/id",))):
                with patch.object(policy, "listing", return_value=policy.privileges(rules)), self.assertRaises(ValueError):
                    policy.plan("absent", True)

    def test_ordinary_plan_reports_hidden_directory_without_running_a_privileged_helper(self):
        with (patch.object(policy.sys, "platform", "linux"), patch.object(policy, "policy_directory", side_effect=PermissionError), patch.object(policy, "ordinary_account", return_value=object()),
              patch.object(policy.os, "geteuid", return_value=1000), patch.object(policy, "listing", return_value=[]) as listing):
            for enabled in (True, False):
                record = policy.execute("plan", enabled)
                self.assertEqual((record["status"], record["ownership"]), ("changes", "unverified"))
            listing.assert_called_once()

    def test_existing_hidden_staging_name_is_never_deleted(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            (directory / ".sparkwerx-collision").write_text("foreign")
            fd = policy.os.open(directory, policy.os.O_RDONLY | policy.os.O_DIRECTORY)
            try:
                with self.assertRaises(FileExistsError):
                    policy.stage(fd, ".sparkwerx-collision")
                self.assertEqual((directory / ".sparkwerx-collision").read_text(), "foreign")
            finally:
                policy.os.close(fd)

    def test_changed_rule_is_restored_if_quarantine_verification_fails(self):
        with (patch.object(policy, "inspect_file", side_effect=[("owned", (1, 9)), ValueError("changed")]),
              patch.object(policy, "move_new") as move, self.assertRaisesRegex(ValueError, "changed")):
            policy.withdraw(3, ".pending", (1, 9))
        self.assertEqual([call.args for call in move.call_args_list],
                         [(3, policy.NAME, ".pending"), (3, ".pending", policy.NAME)])

    def test_public_cli_offers_no_account_path_or_command_override(self):
        for args in (["enable", "--user", "other"], ["disable", "--directory", "/tmp"], ["enable", "--", "id"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                policy.main(args)


if __name__ == "__main__":
    unittest.main()
