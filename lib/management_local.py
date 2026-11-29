"""Inspect or activate Tailscale management from the Spark's own console."""

import argparse
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile

from bootstrap import management as bootstrap


ROOT = Path(__file__).resolve().parents[1]
VERSION = re.compile(r"([0-9]+\.[0-9]+\.[0-9]+)(?:[-+][A-Za-z0-9.+-]+)?")
BACKENDS = {"NoState", "InUseOtherUser", "NeedsLogin", "NeedsMachineAuth", "Stopped", "Starting", "Running"}


def release_source():
    packaged = ROOT / "release-source"
    return packaged.resolve(strict=True) if packaged.is_symlink() else ROOT


def tailscale_cli():
    """Return the pinned local CLI when installed, or the existing installation's CLI."""
    installed = bootstrap.BASE / "tailscale"
    if installed.is_file() and os.access(installed, os.X_OK):
        return str(installed)
    return shutil.which("tailscale") or shutil.which("tailscale", path=bootstrap.PATH)


def query(cli, *args):
    # The JSON can include private tailnet identities, addresses and preferences.
    result = subprocess.run([cli, *args], capture_output=True, timeout=10)
    if result.returncode:
        return {}
    data = json.loads(result.stdout)
    return data if isinstance(data, dict) else {}


def version(value):
    match = VERSION.fullmatch(value) if isinstance(value, str) else None
    return match.group(1) if match else None


def daemon_facts(cli, state):
    report = query(cli, "status", "--json", "--peers=false")
    backend = report.get("BackendState")
    state["backend"] = backend if isinstance(backend, str) and backend in BACKENDS else None
    state["active_version"] = version(report.get("Version"))
    if backend in ("NeedsLogin", "NeedsMachineAuth"):
        state["enrolled"] = False
    elif backend == "Running":
        try:
            bootstrap.enrollment_identity(report.get("Self"))
            state["enrolled"] = True
        except ValueError:
            pass
    prefs = query(cli, "debug", "prefs")
    if type(prefs.get("RunSSH")) is bool:
        state["run_ssh"] = prefs["RunSSH"]


def owned_fragment(service):
    fragment = service["FragmentPath"]
    link = bootstrap.SYSTEM / bootstrap.UNIT
    return fragment == str(bootstrap.BASE / bootstrap.UNIT) or (
        fragment == str(link) and bootstrap.own_unit_link(link)
    )


def same_service(service):
    main = service["MainPID"]
    pids = bootstrap.live_daemons()
    if main == "0" or main not in pids:
        return False
    # Tailscale SSH children can share the daemon executable and its service cgroup.
    group = service["ControlGroup"]
    for pid in pids - {main}:
        try:
            lines = (Path("/proc") / pid / "cgroup").read_text().splitlines()
        except FileNotFoundError:
            continue
        if not group or not any(line == "0::" + group or line.startswith("0::" + group + "/") for line in lines):
            return False
    return True


def kernel_tunnel():
    try:
        return bool(int((bootstrap.TUNNEL / "tun_flags").read_text().strip(), 0) & 1)
    except FileNotFoundError:
        return False


def inspect():
    """Return a sanitized management plan. A plan performs no Nix build or sudo."""
    state = dict(status="insufficient", ownership="unknown", selected_version=None, active_version=None,
                 active=None, enabled=None, enrolled=None, run_ssh=None, backend=None, kernel_tunnel=None,
                 message="Could not inspect the local management provider.")
    try:
        pin = json.loads((ROOT / "nix/tailscale-release.json").read_bytes())
        state["selected_version"] = version(pin["version"])
        if state["selected_version"] is None:
            return state
        if platform.system() != "Linux" or platform.machine() != "aarch64":
            return dict(state, message="Run local management on the ARM64 Linux Spark.")
        service = bootstrap.system_state()
        absent = service["LoadState"] == "not-found"
        installed = bootstrap.exists(bootstrap.BASE)
        owned = installed and (absent or owned_fragment(service))
        state.update(ownership="sparkwerx" if owned else "none" if absent else "existing",
                     active=service["ActiveState"] == "active", enabled=service["UnitFileState"] == "enabled")
        if absent and not installed:
            # Reuse the installer's cold-start checks for existing binaries, unit links,
            # prior enrollment, tunnel and competing daemons. No installed files to hash.
            try:
                bootstrap.inspect({})
            except (ValueError, KeyError):
                return dict(state, ownership="unknown", message="Existing Tailscale files, state or service need review.")
            if not Path("/dev/net/tun").is_char_device():
                return dict(state, message="The kernel tunnel device /dev/net/tun is unavailable.")
            return dict(state, status="changes", enrolled=False, run_ssh=False, kernel_tunnel=False,
                        message="Install the pinned system service and enroll this Spark.")
        if not absent and (service["LoadState"] != "loaded" or service["NeedDaemonReload"] != "no"):
            return dict(state, message="Review the loaded Tailscale systemd service and its on-disk unit.")
        if installed and not owned:
            return dict(state, message="Both a SparkWerx provider directory and a different systemd unit are present.")
        cli = tailscale_cli()
        if not cli:
            return dict(state, message="The existing provider needs an accessible Tailscale CLI.")
        if state["active"]:
            if not same_service(service):
                return dict(state, message="Could not match the running Tailscale daemons to one systemd service.")
            daemon_facts(cli, state)
            state["kernel_tunnel"] = kernel_tunnel()
        if (state["enabled"] and state["active_version"] and state["enrolled"] and state["run_ssh"]
                and state["kernel_tunnel"]):
            return dict(state, status="no-change", message="Keep the running Tailscale provider and its enrollment.")
        if owned:
            if service["DropInPaths"]:
                return dict(state, message="An existing systemd override needs its owner's review.")
            binary = bootstrap.BASE / "tailscale"
            if cli == str(binary):
                result = subprocess.run([binary, "version"], capture_output=True, text=True, timeout=10)
                lines = result.stdout.splitlines()
                if result.returncode == 0 and lines and version(lines[0]) == state["selected_version"]:
                    return dict(state, status="changes", message="Verify the pinned files and resume activation or enrollment.")
            return dict(state, message="The installed SparkWerx provider needs attention from its owning release.")
        return dict(state, message="Restore the existing provider's boot activation, kernel tunnel, enrollment and SSH, then retry.")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return state


def nix_cli():
    return shutil.which("nix") or shutil.which("nix", path="/nix/var/nix/profiles/default/bin")


def apply():
    """Return the verified final plan, or an insufficient result with a local recovery hint."""
    state = inspect()
    if state["status"] != "changes":
        return state
    nix = nix_cli()
    if not nix:
        return dict(state, status="insufficient", message="Complete local Nix setup, then retry management apply.")
    try:
        source = release_source()
        if not (source / "flake.lock").is_file():
            return dict(state, status="insufficient", message="The installed operator needs its matching locked flake source.")
        with tempfile.TemporaryDirectory(prefix="sparkwerx-management-") as tmp:
            # Keep the indirect GC root until the activation helper and its sudo child return.
            link = Path(tmp) / "bundle"
            command = [nix, "--extra-experimental-features", "nix-command flakes", "build",
                       "--no-update-lock-file", "--no-write-lock-file", "--out-link", str(link),
                       str(source) + "#tailscale-bootstrap"]
            if subprocess.run(command).returncode:
                return dict(state, status="insufficient", message="The pinned Tailscale bundle build failed. Retry from this release.")
            bundle = link.resolve(strict=True)
            if bundle.parent != Path("/nix/store"):
                return dict(state, status="insufficient", message="The built provider did not resolve to a Nix store output.")
            # Another invocation can finish enrollment while this build waits.
            state = inspect()
            if state["status"] != "changes":
                return state
            print("Approve local sudo to activate Tailscale. Complete any browser sign-in shown in this terminal.", flush=True)
            # The release's generated command verifies the archive in a protected
            # directory before invoking isolated factory Python. Keep stdin/tty local.
            code = subprocess.run(["/bin/sh", str(bundle / "apply.txt")], cwd=bundle,
                                  env={**os.environ, "PATH": bootstrap.PATH}).returncode
            after = inspect()
            if code or after["status"] != "no-change":
                return dict(after, status="insufficient", message="Activation or enrollment is incomplete. Check the local message and retry.")
            return after
    except KeyboardInterrupt:
        return dict(inspect(), status="insufficient", message="Management setup was interrupted. Run apply again to resume.")
    except (OSError, ValueError, subprocess.SubprocessError):
        return dict(state, status="insufficient", message="Could not build or activate the pinned local management provider.")


def main(argv):
    parser = argparse.ArgumentParser(prog="sparkwerx management", description=__doc__)
    parser.add_argument("action", choices=("plan", "apply"))
    args = parser.parse_args(argv)
    state = inspect() if args.action == "plan" else apply()
    print("Selected Tailscale " + (state["selected_version"] or "unknown")
          + " | active daemon " + (state["active_version"] or "unknown")
          + " | provider " + state["ownership"])
    for key, label in (("enabled", "Enabled at boot"), ("active", "Service active"), ("enrolled", "Enrolled"),
                       ("run_ssh", "Tailscale SSH"), ("kernel_tunnel", "Kernel tunnel")):
        print(label + "  " + {True: "yes", False: "no", None: "unknown"}[state[key]])
    print("Management plan  " + state["status"] + ". " + state["message"])
    return int(state["status"] == "insufficient")


if __name__ == "__main__":
    raise SystemExit(main(None))
