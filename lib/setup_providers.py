"""Converge the local factory baseline shared by all three setup roles."""

import os
import pwd
import subprocess
import sys

from bootstrap.management import enrollment_identity
from nix.userland import provider as userland
from . import desktop_policy, management_local
from .transport import valid_login


def management_status(observation):
    print(f"Tailscale ({observation['ownership']}): {observation['message']}")
    return observation["status"]


def plan(role, *, cluster_only=False):
    if cluster_only:
        print(f"Cluster-only setup for the {role} role")
        status = management_status(management_local.inspect())
        if status == "changes":
            # Enrollment builds the pinned management bundle with Nix. Existing
            # verified management does not need this runtime or account setup.
            try:
                _, message = userland.inspect_runtime()
                print(message)
            except userland.ERRORS as error:
                print(f"Cannot prepare Nix for management enrollment: {error}")
                return "insufficient"
        return status

    from . import setup_firmware, setup_sessions

    print(f"Factory baseline for the {role} role")
    statuses = [
        setup_firmware.plan(),
        userland.plan(),
        management_status(management_local.inspect()),
        desktop_policy.plan(),
        setup_sessions.plan(),
    ]
    if any(status not in ("no-change", "changes") for status in statuses):
        return "insufficient"
    return "changes" if "changes" in statuses else "no-change"


def apply(role, *, cluster_only=False):
    if cluster_only:
        status = management_status(management_local.inspect())
        if status == "no-change":
            return 0
        if status != "changes" or userland.ensure_nix():
            return 1
        return int(management_status(management_local.apply()) != "no-change")

    from . import setup_firmware, setup_sessions

    # Detect account or management conflicts before installing the runtime.
    if userland.plan() == "insufficient" or management_status(management_local.inspect()) == "insufficient":
        return 1
    if userland.ensure_nix():
        return 1
    if management_status(management_local.apply()) != "no-change":
        return 1
    # Make the management handoff and firmware checks available before the
    # longer native application and graphical-session builds.
    for step in (setup_firmware.apply, userland.apply, desktop_policy.apply, setup_sessions.apply):
        if step():
            return 1
    return 0


def local_destination():
    """Use the enrolled daemon's own DNS name and the account running setup."""
    try:
        if management_local.inspect()["status"] != "no-change":
            return None
        cli = management_local.tailscale_cli()
        if not cli:
            return None
        state = management_local.query(cli, "status", "--json", "--peers=false")
        if state.get("BackendState") != "Running":
            return None
        dns, _ = enrollment_identity(state.get("Self"))
        user = pwd.getpwuid(os.getuid())
        login = f"{user.pw_name}@{dns}"
        return login if user.pw_uid != 0 and valid_login(login) else None
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"Could not verify the local management handoff ({type(error).__name__}).", file=sys.stderr)
        return None
