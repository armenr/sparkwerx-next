"""Register the release's graphical login choices during local Spark setup."""

import subprocess

from sessions import cli, greeter, register

from . import setup_artifacts


def registration():
    facts = cli.preflight()
    if not facts["ready"]:
        raise ValueError("; ".join(facts["findings"]) or "Graphical session preflight is incomplete.")
    host = register.Host()
    host.platform()
    return register.Registration(host)


def findings(report):
    return " ".join(item["message"] for item in report["findings"])


def inspect_host(manager):
    report = manager.public_status()
    # An exact candidate can reconcile the older private registration through
    # the registrar's normal transaction and publish its public receipt.
    legacy = [item["code"] for item in report["findings"]] == ["legacy-private-state"]
    if report["status"] not in ("registered", "unregistered") and not legacy:
        raise ValueError(findings(report) or "The current session registration needs review.")
    blockers = report["gdm"]["observedWaylandBlockers"]
    if blockers:
        print("GDM reports Wayland login blockers: " + ", ".join(blockers)
              + ". Review them before the physical login trial.")
    return report


def registration_action(manager, export):
    report = manager.public_plan(export)
    action = report["action"]
    if action not in ("register", "reconcile", "unchanged") or report["candidate"] != str(export):
        raise ValueError(findings(report) or "The selected session package could not be verified.")
    if action == "unchanged" and (not report["currentVerified"] or report["current"] != str(export)):
        raise ValueError("The published sessions do not match the selected release.")
    return action


def greeter_bundle(export):
    package = (export / "share/sparkwerx/greeter-bundle").resolve(strict=True)
    # Validate the executable and the factory PAM ABI without activating a greeter.
    greeter.Host().package(str(package))
    return package


def plan():
    """Return the configuration status without building or changing the host."""
    try:
        manager = registration()
        observed = inspect_host(manager)
        try:
            export = setup_artifacts.selected("local-sessions")
        except ValueError as error:
            if observed["status"] != "unregistered":
                raise
            print(error)
            export = None
        if export is None:
            print("Graphical sessions: realize the release's local-sessions package and review its GDM registration.")
            return "changes"
        action = registration_action(manager, export)
        greeter_bundle(export)
        if action == "unchanged":
            print("Graphical sessions: both login choices are registered at the selected release. Physical login requires a trial.")
            return "no-change"
        print(f"Graphical sessions: {action} Hyprland (SparkWerx) and Noctalia (Umbriel) with GDM.")
        return "changes"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Graphical session plan incomplete. {error}")
        return "insufficient"


def apply():
    """Use the immutable registrar, then recheck the selected bundle as the ordinary user."""
    try:
        manager = registration()
        inspect_host(manager)
        with setup_artifacts.realize("local-sessions") as export:
            action = registration_action(manager, export)
            package = greeter_bundle(export)
            if action != "unchanged":
                with setup_artifacts.realize("sparkwerx") as operator:
                    subprocess.run(["/usr/bin/sudo", "-H", str(operator / "bin/sparkwerx"),
                                    "sessions", "register", str(export)], check=True)
                if registration_action(manager, export) != "unchanged":
                    raise ValueError("Registration did not verify for the selected session package.")
            print("GDM registration verified for Hyprland (SparkWerx) and Noctalia (Umbriel).")
            print("To test each desktop, save your work, log out, select it at GDM and run "
                  "./sparkwerx sessions verify from the release checkout in that desktop's terminal. "
                  "Test lock and unlock, then log out and select Ubuntu.")
            print("The optional Noctalia Greeter is installed. To preview a separate console trial, run "
                  f"./sparkwerx sessions greeter plan --bundle {package} from the checkout.")
            print("After testing the desktops and console recovery, follow the guarded trial and rollback in "
                  "docs/local-sessions.md under Optional Noctalia Greeter.")
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Graphical session setup incomplete. {error}")
        return 1
