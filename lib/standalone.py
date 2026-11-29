"""Run the standalone user-environment transaction on the selected Spark."""

import json
from pathlib import Path
import re
import subprocess

from .release import NCCL
from .transport import LOCAL, python_command


def worker_source(bundle=None):
    source = Path(__file__).with_name("standalone_node.py").read_bytes()
    release = f"NCCL = {NCCL!r}\n".encode()
    if bundle:
        release += f"BUNDLE = {bundle.spec!r}\n".encode()
    return release + source


def configure(peer, mode, bundle=None):
    if mode not in ("plan", "apply"):
        raise ValueError("unsupported standalone operation")
    worker = worker_source(bundle)
    try:
        if bundle and mode == "apply":
            from .standalone_bundle import activate_bundle
            return activate_bundle(peer, worker, bundle)
        return subprocess.run(
            python_command(peer, "-", mode), input=worker,
        ).returncode
    except OSError as error:
        print(f"Standalone environment transfer failed: {error}")
        return 1


def inspect_environment(peer, bundle=None):
    """Return a receipt fingerprint only after checking the installed bytes and ABI."""
    worker = worker_source(bundle)
    try:
        reply = subprocess.run(python_command(peer, "-", "status"), input=worker,
                               capture_output=True, check=True, timeout=30)
        report = json.loads(reply.stdout)
        status = report["status"]
        fingerprint = report["fingerprint"]
        if status == "no-change" and isinstance(fingerprint, str) and re.fullmatch(r"[a-f0-9]{64}", fingerprint):
            print("Standalone changes: none (verified isolated NCCL runtime)", flush=True)
            return status, fingerprint
        if status == "changes" and fingerprint is None:
            action = "stage and activate the selected flake bundle" if bundle else "build and activate the pinned user-owned venv"
            print(f"Standalone changes: {action}", flush=True)
            return status, None
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    requirements = "the ARM64 DGX Python runtime" if bundle else "the factory build prerequisites"
    reason = requirements if peer == LOCAL else "SSH and " + requirements
    print(f"Standalone plan: insufficient (check {reason})", flush=True)
    return "insufficient", None
