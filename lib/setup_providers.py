"""Converge the local factory baseline shared by all three setup roles."""

from contextlib import ExitStack
import subprocess

from nix.userland import provider as userland
from . import desktop_policy, management_local, setup_artifacts, setup_sudo


def management_status(observation):
    print(f"Tailscale ({observation['ownership']}): {observation['message']}")
    return observation["status"]


def observe_management(invalidate_readiness=None):
    status = management_status(management_local.inspect())
    if status != "no-change" and invalidate_readiness is not None:
        invalidate_readiness()
    return status


def full_checks(management, outputs, sudo_preference):
    """Ask each owner whether its operation is possible with the available evidence."""
    from . import setup_firmware, setup_sessions
    checks = {
        "firmware": setup_firmware.plan(outputs.get("firmware")),
        "account": userland.plan(),
        "management": management,
        "desktop-policy": desktop_policy.plan(outputs.get("desktop-policy")),
        "local-sessions": setup_sessions.plan(outputs.get("local-sessions")),
    }
    if sudo_preference:
        checks[setup_sudo.OUTPUT] = setup_sudo.plan(sudo_preference.enabled, outputs)
    return checks


def summary(statuses):
    statuses = set(statuses)
    allowed = {"changes", "no-change", setup_artifacts.NEEDS_OUTPUT, setup_artifacts.NEEDS_ADMIN}
    if not statuses or statuses - allowed:
        return "insufficient"
    if setup_artifacts.NEEDS_ADMIN in statuses:
        return setup_artifacts.NEEDS_ADMIN
    return "no-change" if statuses == {"no-change"} else "changes"


def plan(role, *, cluster_only=False, sudo_preference=None):
    status = observe_management()
    if cluster_only:
        print(f"Cluster-only setup for the {role} role")
        if status == "changes":
            try:
                _, message = userland.inspect_runtime()
                print(message)
            except userland.ERRORS as error:
                print(f"Cannot prepare Nix for management enrollment: {error}")
                return "insufficient"
        return status

    print(f"Factory baseline for the {role} role")
    return summary(full_checks(status, {}, sudo_preference).values())


def permitted(checks, outputs, sudo_preference):
    if summary(checks.values()) == "insufficient" or any(
        status == setup_artifacts.NEEDS_ADMIN and name not in ("desktop-policy", setup_sudo.OUTPUT)
        for name, status in checks.items()
    ):
        print("Resolve the reported provider refusal and repeat the setup plan.")
        return False
    if checks["desktop-policy"] == setup_artifacts.NEEDS_ADMIN:
        # This invokes only the helper's read-only plan, with an explicit local
        # sudo prompt when required. Disk changes cannot authorize an unknown kernel attachment.
        if desktop_policy.plan(outputs.get("desktop-policy"), verify=True) not in ("changes", "no-change"):
            return False
    if checks.get(setup_sudo.OUTPUT) in ("changes", setup_artifacts.NEEDS_ADMIN):
        verified = setup_sudo.plan(sudo_preference.enabled, outputs, verify=True)
        if verified not in ("changes", "no-change"):
            return False
        checks[setup_sudo.OUTPUT] = verified
    return True


def apply(role, *, cluster_only=False, invalidate_readiness=None, sudo_preference=None):
    status = observe_management(invalidate_readiness)
    if cluster_only:
        if status == "no-change":
            return 0
        if status != "changes" or userland.ensure_nix():
            return 1
        return int(management_status(management_local.apply()) != "no-change")

    if status not in ("changes", "no-change"):
        return 1
    from . import setup_firmware, setup_sessions
    with ExitStack() as roots:
        outputs = {}
        checks = full_checks(status, outputs, sudo_preference)
        if not permitted(checks, outputs, sudo_preference) or userland.ensure_nix():
            return 1
        # Installing Nix or fetching a cold output may take time. Reinspect all
        # providers after each preparation batch, before changing any enrollment,
        # firmware timer, account, AppArmor attachment or session registration.
        while True:
            checks = full_checks(observe_management(invalidate_readiness), outputs, sudo_preference)
            if not permitted(checks, outputs, sudo_preference):
                return 1
            cold = [name for name, state in checks.items() if state == setup_artifacts.NEEDS_OUTPUT]
            if not cold:
                break
            for name in cold:
                if name in outputs or name not in ("firmware", "desktop-policy", "local-sessions", setup_sudo.OUTPUT):
                    print(f"The {name} provider could not inspect its selected output. Rerun setup.")
                    return 1
                try:
                    outputs[name] = roots.enter_context(setup_artifacts.realize(name))
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    print(f"Could not prepare the locked {name} output: {error}")
                    return 1

        if sudo_preference:
            sudo_preference.remember()
            if (checks[setup_sudo.OUTPUT] == "changes" and
                    setup_sudo.apply(sudo_preference.enabled, outputs[setup_sudo.OUTPUT])):
                return 1
        if checks["management"] == "changes" and management_status(management_local.apply()) != "no-change":
            return 1
        # Each writer rechecks its own mutable state at activation.
        for step in (setup_firmware.apply, userland.apply, desktop_policy.apply, setup_sessions.apply):
            if step():
                return 1
    return 0
