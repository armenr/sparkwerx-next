"""Use the release's pinned AppArmor helper from the on-device setup wizard."""

import json
import os
import subprocess
import sys

from . import setup_artifacts


OUTPUT = "desktop-policy"
APPS = {"chatgpt", "claude-desktop"}


def observe(output, action="plan", *, sudo=False):
    argv = [str(output / "bin/sparkwerx-desktop-policy"), action]
    noninteractive = sudo and not sys.stdin.isatty()
    if sudo:
        argv = ["/usr/bin/sudo", *(["-n"] if noninteractive else []), "--", *argv]
    # This always acts on this Spark. An SSH login can supply a terminal.
    # Only the helper's JSON goes through a pipe; credentials stay with sudo.
    result = subprocess.run(argv, stdout=subprocess.PIPE, text=True)
    if not result.stdout.strip():
        if result.returncode and noninteractive:
            raise ValueError("Desktop policy verification needs administrator access. "
                             "Use an interactive terminal on this Spark or existing noninteractive sudo authorization.")
        raise ValueError(f"Desktop policy {action} returned no evidence (exit {result.returncode}).")
    data = json.loads(result.stdout)
    if not isinstance(data, dict):
        raise ValueError("The desktop policy helper returned an invalid report.")
    status = data.get("status")
    if result.returncode or status == "insufficient":
        raise ValueError(data.get("reason") or "Check the desktop policy helper's AppArmor and boot prerequisites.")
    if status == "no-change" and data.get("required") is False:
        return "unrestricted"
    if data.get("required") is not True or data.get("bootEnabled") is not True:
        raise ValueError("The desktop policy report could not establish Ubuntu's sandbox or boot requirements.")
    rows = data.get("profiles")
    if (not isinstance(rows, list) or len(rows) != len(APPS) or
            not all(isinstance(row, dict) and isinstance(row.get("package"), str) for row in rows) or
            {row["package"] for row in rows} != APPS):
        raise ValueError("The desktop policy report must cover both selected applications.")
    for row in rows:
        if (row.get("disk") not in ("installed", "staged", "absent") or "loaded" not in row or
                (row["loaded"] is not None and type(row["loaded"]) is not bool)):
            raise ValueError("The desktop policy report contains incomplete profile evidence.")
        if row["loaded"] and row["disk"] != "installed":
            raise ValueError("A loaded desktop attachment lacks its installed policy.")
    changes = any(row["disk"] != "installed" or row["loaded"] is False for row in rows)
    unknown = any(row["loaded"] is None for row in rows)
    if action == "apply":
        if status != "applied" or changes or unknown:
            raise ValueError("Desktop policy activation did not verify both saved and loaded attachments.")
        return "no-change"
    if status != ("changes" if changes else "no-change"):
        raise ValueError("The desktop policy plan disagrees with its profile observations.")
    if unknown:
        return "unverified"
    return "changes" if changes else "no-change"


def check(output, *, verify):
    state = observe(output)
    if state == "unverified" and verify:
        print("Check the loaded desktop profiles with local administrator access.", flush=True)
        state = observe(output, sudo=os.geteuid() != 0)
        if state == "unverified":
            raise ValueError("The kernel policy inventory is unavailable even with administrator access.")
    return state


def plan(output=None, *, verify=False):
    try:
        if output is None:
            try:
                output = setup_artifacts.selected(OUTPUT)
            except setup_artifacts.OfflineSelectionUnavailable:
                output = None
        if output is None:
            print("Desktop policy plan requires the pinned Nix helper. Setup will realize it on apply.")
            return setup_artifacts.NEEDS_OUTPUT
        state = check(output, verify=verify)
        if state == "unrestricted":
            print("The kernel permits unprivileged user namespaces. Desktop policies need no changes.")
            return "no-change"
        if state == "unverified":
            print("Kernel load state requires a local administrator read before applying the full baseline.")
            return setup_artifacts.NEEDS_ADMIN
        print("Desktop AppArmor plan  " + state)
        return state
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print("Desktop policy plan incomplete.", exc)
        return "insufficient"


def apply():
    try:
        with setup_artifacts.realize(OUTPUT) as output:
            state = check(output, verify=True)
            if state in ("no-change", "unrestricted"):
                print("Desktop policies need no changes.")
                return 0
            sudo = os.geteuid() != 0
            print("Apply the selected ChatGPT and Claude sandbox attachments with local administrator access.", flush=True)
            observe(output, "apply", sudo=sudo)
            # apply re-reads disk and kernel state for each profile. A separate
            # ordinary-user plan also detects persistent drift or a new conflict.
            if check(output, verify=True) not in ("no-change", "unrestricted"):
                raise ValueError("Desktop policy state changed after activation. Run setup again.")
            print("Desktop policy activation verified.")
            return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print("Desktop policy setup incomplete.", exc)
        return 1
