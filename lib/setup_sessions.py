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
    return report


def registration_plan(manager, export):
    report = manager.public_plan(export)
    action = report["action"]
    if action not in ("register", "reconcile", "unchanged") or report["candidate"] != str(export):
        raise ValueError(findings(report) or "The selected session package could not be verified.")
    if action == "unchanged" and (not report["currentVerified"] or report["current"] != str(export)):
        raise ValueError("The published sessions do not match the selected release.")
    return report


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
        route = observed["gdm"].get("sessionRoute", {})
        if route.get("action") not in (None, "verify-at-gdm"):
            print("Physical login route: " + route["action"] + ". " + ", ".join(route.get("reasons", [])))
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
        report = registration_plan(manager, export)
        action = report["action"]
        greeter_bundle(export)
        if action == "unchanged":
            print("Graphical sessions: both login choices are registered at the selected release. Physical login requires a trial.")
            return "no-change"
        print(f"Graphical sessions: {action} Hyprland (SparkWerx) and Noctalia (Umbriel) with GDM.")
        return "changes"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Graphical session plan incomplete. {error}")
        return "insufficient"


def physical_handoff(gdm, package):
    route = gdm.get("sessionRoute", {})
    action = route.get("action", "inspect-gdm")
    print("GDM registration verified for Hyprland (SparkWerx) and Noctalia (Umbriel). "
          "Verification on the attached display is pending.")
    if action == "recover-factory-gdm":
        print(f"GDM reports {gdm['activeState']}. Restore factory graphical boot and the vendor GDM service "
              "before a greeter trial. Inspect systemctl get-default and systemctl status display-manager.service.")
        print("Verify a stock Ubuntu GNOME login and logout on the attached display, then rerun "
              "./sparkwerx sessions status to see the current login route.")
        return
    if action == "offer-guarded-greetd":
        reasons = ", ".join(route.get("reasons", []))
        print("GDM's effective policy disables its Wayland login choices. " + reasons)
        print('First verify a stock GNOME login through GDM on the attached display and check that '
              'echo "$XDG_SESSION_TYPE" prints x11. Keep a working console recovery path and a separate '
              'administrative connection. From the release checkout in the administrative terminal, run')
        print('  operator="$(nix build .#sparkwerx --out-link result-session-operator --print-out-paths)/bin/sparkwerx"')
        print(f'  "$operator" sessions greeter plan --bundle {package}')
        print("Proceed only when the plan finds Ubuntu on Xorg and its native Xorg tools. Save work and "
              "log out of all local user sessions before starting the guarded trial. Run")
        print(f'  sudo -H "$operator" sessions greeter apply --bundle {package} --console-ready')
        print('  sudo -H "$operator" sessions greeter status')
        print("Use a fresh ten-minute trial for each login. At Noctalia Greeter, test Hyprland (SparkWerx) "
              "and Noctalia (Umbriel) separately. Run ./sparkwerx sessions verify in each desktop, "
              "exercise Files and both portals, then lock, unlock and log out. "
              "Follow docs/local-sessions.md for the local portal check and the trial sequence.")
        print('Require the distinct Ubuntu on Xorg choice at Noctalia Greeter. Log in to the stock GNOME '
              'desktop, check that echo "$XDG_SESSION_TYPE" prints x11, and verify logout. '
              'After every successful trial, log out and return to factory GDM with the recovery command. '
              'If a login fails, the same command or the timer restores GDM. Run')
        print('  sudo -H "$operator" sessions greeter rollback')
        print("Verify the stock GNOME login again after rollback and log out. Keeping GDM finishes "
              "the console procedure. To retain Noctalia Greeter after all three logins and factory "
              "recovery pass, start a fresh trial, sign into Ubuntu on Xorg and stay signed in. "
              "While that desktop is visible, run in the administrative terminal")
        print('  session_id="$(loginctl show-seat seat0 --property=ActiveSession --value)"')
        print('  sudo -H "$operator" sessions greeter confirm --session-id "$session_id" --desktop-visible')
        return
    if action != "verify-at-gdm":
        print("Inspect ./sparkwerx sessions preflight and ./sparkwerx sessions status for the current GDM "
              "policy and Wayland prerequisites. Verify the factory GNOME console before attempting a trial.")
        return
    print("Save work and log out. At GDM, check for Hyprland (SparkWerx) and Noctalia (Umbriel) and "
          "test each available choice. From the release checkout in each desktop run ./sparkwerx sessions "
          "verify, test lock and unlock, then log out and verify the stock Ubuntu GNOME login.")
    print("Follow docs/local-sessions.md for the portal exercise and the explicit return to GDM. "
          "The optional Noctalia Greeter is installed. To preview its separate console trial, run "
          f"./sparkwerx sessions greeter plan --bundle {package} from the checkout.")


def apply():
    """Use the immutable registrar, then recheck the selected bundle as the ordinary user."""
    try:
        manager = registration()
        inspect_host(manager)
        with setup_artifacts.realize("local-sessions") as export:
            report = registration_plan(manager, export)
            package = greeter_bundle(export)
            if report["action"] != "unchanged":
                with setup_artifacts.realize("sparkwerx") as operator:
                    subprocess.run(["/usr/bin/sudo", "-H", str(operator / "bin/sparkwerx"),
                                    "sessions", "register", str(export)], check=True)
                report = registration_plan(manager, export)
                if report["action"] != "unchanged":
                    raise ValueError("Registration did not verify for the selected session package.")
            physical_handoff(report["gdm"], package)
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Graphical session setup incomplete. {error}")
        return 1
