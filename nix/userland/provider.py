"""The on-node setup wizard's Nix and user-account provider."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys

from . import manage
from .bootstrap import nix_bootstrap as bootstrap


ERRORS = (ValueError, KeyError, TypeError, OSError, bootstrap.BootstrapError,
          subprocess.SubprocessError)
SCOPE = ("Factory DGX OS, ARM64 Ubuntu with systemd and the NVIDIA GNOME session. "
         "Account packages: ncdu, lazydocker, Devbox, Codex CLI, Claude Code, ChatGPT Desktop and Claude Desktop.")


@dataclass(frozen=True)
class Observation:
    runtime: str
    account: str
    message: str

    @property
    def status(self):
        return "no-change" if self.runtime == "current" and self.account == "current" else "changes"


def account_plan(account):
    if account.require_baseline_scope() == "unconfigured":
        # Catch known fresh-account collisions before requesting a Nix install.
        for name in (".cache/.keep", ".local/state/.keep",
                     ".local/share/applications/chatgpt.desktop",
                     ".local/share/applications/com.anthropic.Claude.desktop"):
            if os.path.lexists(account.managed_file(name)):
                raise ValueError(f"An existing account file occupies {name}.")
        manage.read_desktop_cache(account.desktop_cache())
        return "install", "build and activate the shared user environment"

    receipt = json.loads(account.retained.read_text())
    # Derive the complete set of expected links from the actual immutable
    # generation, independent of omissions in an older receipt.
    snapshot = account.snapshot(receipt["candidate"])
    proof_current = receipt.get("releaseFingerprint") == manage.release_fingerprint(account)
    if proof_current:
        snapshot["selection"] = "baseline"
        source_files = {name for name, spec in snapshot["files"].items() if spec["candidate"]}
        recorded = {name for name, spec in receipt["files"].items() if spec["candidate"]}
        if source_files != recorded:
            raise ValueError("The active generation differs from its recorded managed file inventory.")
    # Activation verified Nix membership before retaining this immutable
    # profile path. Offline planning does not evaluate a user's manifest.
    snapshot["verifiedDefault"] = receipt.get("verifiedDefault")
    differences = account.differences(snapshot, offline=True)
    if differences:
        return "repair", ", ".join(differences)
    if not proof_current:
        return "verify", "build this release and verify its account generation"
    return "current", "selected release, account generation, commands and launchers verified"


def inspect_runtime():
    if os.getuid() == 0:
        raise ValueError("Start setup from the ordinary account that will use the applications.")
    bootstrap.require_platform()
    release = bootstrap.load_json(bootstrap.RELEASE)
    # Check the release source before offering to modify the system runtime.
    manage.release_source()
    runtime, version = bootstrap.observe(release)
    if runtime == "current":
        bootstrap.verify_runtime(release, version)
    target = release["runtime"]["version"]
    runtime_message = {
        "install": f"install Nix {target}, its store, build accounts and systemd daemon",
        "upgrade": f"upgrade the Nix default profile from {version} to {target}",
        "current": f"Nix {target} and the local daemon verified",
    }[runtime]
    return runtime, f"Nix: {runtime_message}."


def inspect_state():
    runtime, runtime_message = inspect_runtime()
    account, account_message = account_plan(manage.Account())
    return Observation(runtime, account, f"{runtime_message}\nAccount: {account_message}.")


def plan():
    print(SCOPE)
    try:
        observation = inspect_state()
    except ERRORS as error:
        print(f"Cannot plan local user setup: {error}")
        return "insufficient"
    print(observation.message)
    return observation.status


def install_runtime():
    # Sudo reads credentials from the user's controlling terminal. No
    # passwords, elevation session or environment is shared with account setup.
    with open("/dev/tty", "r") as terminal:
        helper = Path(bootstrap.__file__).resolve()
        subprocess.run(["/usr/bin/sudo", "--", "/usr/bin/python3", "-IB", str(helper), "apply"],
                       stdin=terminal, check=True)


def converge_runtime(action):
    if action != "current":
        install_runtime()
        action, message = inspect_runtime()
        if action != "current":
            raise ValueError("The selected Nix runtime did not verify after bootstrap.")
        print(message)


def ensure_nix():
    """Establish the verified machine runtime before management enrollment."""
    try:
        runtime, message = inspect_runtime()
        print(message)
        converge_runtime(runtime)
        return 0
    except ERRORS as error:
        print(f"Local Nix setup stopped: {error}", file=sys.stderr)
        return 1


def apply():
    print(SCOPE)
    try:
        observation = inspect_state()
        print(observation.message)
        if observation.runtime != "current":
            converge_runtime(observation.runtime)
            observation = inspect_state()
        if observation.account != "current":
            if manage.main(["apply"]):
                return 1
            final = inspect_state()
            if final.status != "no-change":
                raise ValueError("The local release or account changed during setup. Run setup again.")
        return 0
    except ERRORS as error:
        print(f"Local user setup stopped: {error}", file=sys.stderr)
        return 1
