"""Resolve the local admin's full-setup preference and configure its selected sudo policy."""

from __future__ import annotations

from dataclasses import dataclass
import json
import subprocess
import sys

from . import setup_artifacts, setup_state


OUTPUT = "sudo-policy"


@dataclass(frozen=True)
class Preference:
    saved: bool | None
    requested: bool | None

    @property
    def enabled(self):
        if self.requested is not None:
            return self.requested
        return self.saved is not False

    @property
    def changed(self):
        return self.requested is not None and self.requested != self.saved

    def check_current(self):
        if self.saved != setup_state.sudo_preference():
            raise ValueError("The saved sudo preference changed since preview. Run setup again.")

    def remember(self):
        if self.changed:
            setup_state.save_sudo_preference(self.enabled)


def select(account, requested):
    # The local hardware probe already matched this login against the effective UID's passwd entry.
    if account != "sparkle":
        if requested is True:
            raise ValueError("Passwordless sudo setup requires the existing local administrator named sparkle.")
        print("Passwordless sudo setup applies only to the local sparkle administrator. Skipping for this login.")
        return None
    preference = Preference(setup_state.sudo_preference(), requested)
    mode = "enabled" if preference.enabled else "disabled"
    origin = "requested" if requested is not None else ("saved choice" if preference.saved is not None else "default")
    print(f"SparkWerx passwordless sudo for sparkle: {mode} ({origin}).")
    if preference.enabled:
        print("This allows sparkle to run any command with sudo without entering a password. "
              "Use --no-passwordless-sudo to opt out.")
    if preference.changed:
        print("Applying this plan saves the choice for later full setup runs.")
    return preference


def observe(output, enabled, *, write=False, privileged=False):
    helper = setup_artifacts.store_output(output) / "bin/sparkwerx-sudo-policy"
    if write:
        args = [str(helper), "enable" if enabled else "disable", "--json"]
    else:
        args = [str(helper), "plan", *([] if enabled else ["--disable"]), "--json"]
    if privileged or write:
        args = ["/usr/bin/sudo", *([] if sys.stdin.isatty() else ["-n"]), "--", *args]
    result = subprocess.run(args, stdout=subprocess.PIPE, text=True)
    if not result.stdout.strip():
        raise ValueError("The sudo policy helper returned no evidence. Apply may require existing local "
                         "administrator authorization in an interactive terminal.")
    report = json.loads(result.stdout)
    if not isinstance(report, dict) or not isinstance(report.get("message"), str):
        raise ValueError("The sudo policy helper returned an invalid report.")
    print(report["message"])
    status, ownership = report.get("status"), report.get("ownership")
    if result.returncode or status not in ("changes", "no-change"):
        raise ValueError("Could not verify the selected sudo policy for the local sparkle account.")
    if ownership not in ("absent", "owned", "external", "unverified"):
        raise ValueError("The sudo policy helper returned unknown ownership.")
    if privileged or write:
        if ownership == "unverified" or (write and status != "no-change"):
            raise ValueError("Administrator verification of the selected sudo policy did not complete.")
    elif ownership == "unverified" and status == "changes":
        return setup_artifacts.NEEDS_ADMIN
    return status


def plan(enabled, outputs, *, verify=False):
    try:
        output = outputs.get(OUTPUT)
        if output is None:
            try:
                output = setup_artifacts.selected(OUTPUT)
            except setup_artifacts.OfflineSelectionUnavailable:
                output = None
            if output is None:
                print("Setup will realize the release's sudo policy helper on apply.")
                return setup_artifacts.NEEDS_OUTPUT
            outputs[OUTPUT] = output
        return observe(output, enabled, privileged=verify)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print("Passwordless sudo plan incomplete.", error)
        return "insufficient"


def apply(enabled, approved):
    try:
        with setup_artifacts.realize(OUTPUT) as output:
            if output != approved:
                raise ValueError("The release's sudo policy helper changed since preflight. Run setup again.")
            # The immutable writer rechecks sudoers ownership and existing administrative access itself.
            observe(output, enabled, write=True)
            after = observe(output, enabled)
            if after == setup_artifacts.NEEDS_ADMIN:
                after = observe(output, enabled, privileged=True)
            if after != "no-change":
                raise ValueError("The selected sudo policy changed after activation. Run setup again.")
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print("Passwordless sudo setup incomplete.", error)
        return 1
