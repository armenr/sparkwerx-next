"""Inspect factory firmware and enroll the default local notification timer."""

from argparse import Namespace
from pathlib import Path
import subprocess
import sys

from nix.userland.bootstrap.nix_bootstrap import NIX


ERRORS = (ImportError, OSError, ValueError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError)


def factory_platform():
    from firmware.cli import render
    from firmware.host import Host
    from firmware.updates import Updates

    observation = Updates(Host()).check()
    print(render(observation))
    platform = observation["platform"]
    if platform not in ("founders-edition", "oem", "unknown"):
        raise ValueError("Unrecognized factory firmware platform result.")
    return platform


def schedule_status():
    from firmware.schedule import dispatch

    try:
        return dispatch(Namespace(schedule_action="status"))
    except ValueError as error:
        raise ValueError(f"{error}. Review the existing systemd configuration and run "
                         "sparkwerx firmware schedule status before retrying setup.") from error


def timer_plan(platform, package=None):
    state = schedule_status()
    if not state["enrolled"]:
        if platform == "founders-edition":
            if not NIX.is_file():
                return "changes", "After Nix installation, enable the daily check-only firmware timer and login notifications."
            return "changes", "Enable the daily check-only firmware timer and graphical login notifications."
        return "no-change", "Firmware timer enrollment is available on confirmed NVIDIA Founders Edition systems."

    if not NIX.is_file():
        raise ValueError("An enrolled firmware timer exists but its Nix runtime is unavailable. "
                         "Review sparkwerx firmware schedule status and the local Nix installation.")
    if package is None:
        from .setup_artifacts import selected
        try:
            package = selected("firmware")
        except ValueError as error:
            # On a rerun the enrolled closure can still be pinned after Nix
            # collected inputs needed to evaluate the current checkout.
            return "changes", f"{error} Setup must verify the existing timer against this release."
    if package is None or str(package) != state["package"]:
        raise ValueError("The enrolled firmware timer uses a different release. Review its package and policy "
                         "with sparkwerx firmware schedule status before changing enrollment.")
    policy = state["policy"]["mode"]
    if policy not in ("auto", "check"):
        raise ValueError("Unrecognized enrolled firmware policy.")
    if state["current"]:
        if policy == "auto":
            return "no-change", f"Existing automatic firmware window {state['policy']['window']} UTC is active."
        return "no-change", "The selected release's check-only firmware timer and notifications are active."
    if policy == "auto" or platform != "founders-edition":
        raise ValueError("The enrolled firmware timer needs attention. Inspect sparkwerx firmware schedule status "
                         "and review the existing maintenance policy.")
    return "changes", "Restore the selected release's existing check-only firmware timer and notifications."


def plan():
    try:
        status, detail = timer_plan(factory_platform())
        print(detail)
        return status
    except ERRORS as error:
        print(f"Firmware setup inspection failed. {error}", file=sys.stderr)
        return "insufficient"


def apply():
    try:
        platform = factory_platform()
        status, detail = timer_plan(platform)
        print(detail)
        if status == "no-change":
            return 0
        if not NIX.is_file():
            raise ValueError("Complete local Nix installation before enabling the firmware timer.")
        from .setup_artifacts import realize
        with realize("firmware") as package:
            # Keep the output rooted across the local sudo prompt. Recheck the
            # policy in case someone enrolled a different timer during the build.
            status, detail = timer_plan(platform, package)
            if status == "changes":
                binary = Path(package) / "bin/sparkwerx-firmware"
                subprocess.run(["/usr/bin/sudo", "--", str(binary), "schedule", "enable"], check=True)
                status, detail = timer_plan(platform, package)
                if status != "no-change":
                    raise ValueError("Firmware timer enrollment did not verify. Inspect sparkwerx firmware schedule status.")
            print(detail)
        return 0
    except ERRORS as error:
        print(f"Firmware setup stopped. {error}", file=sys.stderr)
        return 1
