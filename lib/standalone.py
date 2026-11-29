"""Run the standalone user-environment transaction over the existing SSH login."""

import json
from pathlib import Path
import re
import subprocess

from .release import NCCL


def worker_source():
    source = Path(__file__).with_name("standalone_node.py").read_bytes()
    return f"NCCL = {NCCL!r}\n".encode() + source


def configure(peer, mode):
    if mode not in ("plan", "apply"):
        raise ValueError("unsupported standalone operation")
    worker = worker_source()
    try:
        return subprocess.run(
            ["tailscale", "ssh", peer, f"python3 - {mode}"], input=worker,
        ).returncode
    except OSError as error:
        print(f"Could not start Tailscale SSH: {error}")
        return 1


def inspect_environment(peer):
    """Return a receipt fingerprint only after checking the installed bytes and ABI."""
    worker = worker_source()
    try:
        reply = subprocess.run(["tailscale", "ssh", peer, "python3 - status"], input=worker,
                               capture_output=True, check=True, timeout=30)
        report = json.loads(reply.stdout)
        status = report["status"]
        fingerprint = report["fingerprint"]
        if status == "no-change" and isinstance(fingerprint, str) and re.fullmatch(r"[a-f0-9]{64}", fingerprint):
            print("Standalone changes: none (verified isolated NCCL runtime)", flush=True)
            return status, fingerprint
        if status == "changes" and fingerprint is None:
            print("Standalone changes: build and activate the pinned user-owned venv", flush=True)
            return status, None
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    print("Standalone plan: insufficient (check SSH and the factory build prerequisites)", flush=True)
    return "insufficient", None
