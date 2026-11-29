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
from .tailscale_cli import tailscale_cli as locate_tailscale


ROOT = Path(__file__).resolve().parents[1]
VERSION = re.compile(r"([0-9]+\.[0-9]+\.[0-9]+)(?:[-+][A-Za-z0-9.+-]+)?")
BACKENDS = {"NoState", "InUseOtherUser", "NeedsLogin", "NeedsMachineAuth", "Stopped", "Starting", "Running"}


def release_source():
    packaged = ROOT / "release-source"
    return packaged.resolve(strict=True) if packaged.is_symlink() else ROOT


def tailscale_cli():
    """Return the pinned local CLI when installed, or the existing installation's CLI."""
    return locate_tailscale(bootstrap.BASE / "tailscale", bootstrap.PATH)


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
    state["auto_updates"] = bootstrap.auto_updates(prefs)
    if type(prefs.get("RunSSH")) is bool:
        state["run_ssh"] = prefs["RunSSH"]


def owned_fragment(service):
    fragment = service["FragmentPath"]
    link = bootstrap.SYSTEM / bootstrap.UNIT
    return fragment == str(bootstrap.BASE / bootstrap.UNIT) or (
        fragment == str(link) and bootstrap.own_unit_link(link)
    )


def kernel_tunnel():
    try:
        return bool(int((bootstrap.TUNNEL / "tun_flags").read_text().strip(), 0) & 1)
    except FileNotFoundError:
        return False


def inspect():
    """Return a sanitized management plan. A plan performs no Nix build or sudo."""
    state = dict(status="insufficient", ownership="unknown", selected_version=None, active_version=None,
                 active=None, enabled=None, enrolled=None, run_ssh=None, backend=None, kernel_tunnel=None, auto_updates=None,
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
        if installed and not owned:
            return dict(state, message="Both a SparkWerx provider directory and a different systemd unit are present.")
        if owned or absent:
            # Check the same file hashes, modes, ownership, links and unit as activation.
            # In particular, never execute an unverified binary from the managed directory.
            try:
                found, state["active"], state["enabled"] = bootstrap.inspect(pin, service=service, allow_pending_reload=owned)
            except (OSError, ValueError, KeyError) as error:
                message = str(error) if isinstance(error, ValueError) else "Could not verify provider files or service ownership."
                return dict(state, ownership="sparkwerx" if owned else "unknown", message=message)
            if found != installed:
                return dict(state, message="The management installation changed during inspection. Repeat the plan.")
            if owned and service["NeedDaemonReload"] == "yes":
                return dict(state, status="changes", message="Reload systemd and verify the pinned management unit before enrollment.")
            if not found:
                if not Path("/dev/net/tun").is_char_device():
                    return dict(state, message="The kernel tunnel device /dev/net/tun is unavailable.")
                return dict(state, status="changes", enrolled=False, run_ssh=False, kernel_tunnel=False,
                            message="Install the pinned system service and enroll this Spark.")
        elif service["LoadState"] != "loaded":
            return dict(state, message="The existing tailscaled.service is not loaded. Inspect systemctl status tailscaled.service.")
        elif service["NeedDaemonReload"] != "no":
            return dict(state, message="systemd could not confirm the current unit matches the on-disk configuration "
                        f"(NeedDaemonReload={service['NeedDaemonReload']}). Review systemctl cat tailscaled.service "
                        "with the provider owner, then rerun the plan.")
        cli = tailscale_cli()
        if not cli:
            return dict(state, message="The existing provider needs an accessible Tailscale CLI.")
        if state["active"]:
            if not owned and not bootstrap.service_processes_match(service, bootstrap.live_daemons()):
                return dict(state, message="Could not match the running Tailscale daemons to one systemd service.")
            daemon_facts(cli, state)
            state["kernel_tunnel"] = kernel_tunnel()
        if owned and state["active"] and state["active_version"] != state["selected_version"]:
            return dict(state, message="The active daemon version could not be matched to the selected SparkWerx release.")
        if (state["enabled"] and state["active_version"] and state["enrolled"] and state["run_ssh"]
                and state["kernel_tunnel"] and (not owned or state["auto_updates"] is False)):
            message = ("The pinned SparkWerx files, service and enrollment are verified." if owned else
                       "Retain the existing systemd provider at its active version and keep its enrollment.")
            return dict(state, status="no-change", message=message)
        if owned:
            return dict(state, status="changes", message="Resume the pinned service, enrollment and management preferences.")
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
    parser.add_argument("action", choices=("plan", "apply", "handoff", "verify"),
                        help="plan or apply the local provider, show the private Spark handoff, or verify it from a workstation")
    args = parser.parse_args(argv)
    if args.action in ("handoff", "verify"):
        try:
            if args.action == "handoff":
                bootstrap.show_handoff()
            else:
                bootstrap.prompt_verify()
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            parser.exit(1, f"Management check stopped. {error}\n")
        return 0
    state = inspect() if args.action == "plan" else apply()
    print("Selected Tailscale " + (state["selected_version"] or "unknown")
          + " | active daemon " + (state["active_version"] or "unknown")
          + " | provider " + state["ownership"])
    for key, label in (("enabled", "Enabled at boot"), ("active", "Service active"), ("enrolled", "Enrolled"),
                       ("run_ssh", "Tailscale SSH"), ("kernel_tunnel", "Kernel tunnel")):
        print(label + "  " + {True: "yes", False: "no", None: "unknown"}[state[key]])
    if state["ownership"] == "sparkwerx":
        print("Automatic updates  " + {True: "on", False: "off", None: "unknown"}[state["auto_updates"]])
    print("Management plan  " + state["status"] + ". " + state["message"])
    return int(state["status"] == "insufficient")


if __name__ == "__main__":
    raise SystemExit(main(None))
