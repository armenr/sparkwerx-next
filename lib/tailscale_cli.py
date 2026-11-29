"""Locate the managed Tailscale executable or the operator's existing CLI."""

import os
from pathlib import Path
import shutil


MANAGED_TAILSCALE = Path("/opt/sparkwerx-tailscale/tailscale")


def tailscale_cli(managed=None, system_path=None):
    installed = MANAGED_TAILSCALE if managed is None else managed
    if installed.is_file() and os.access(installed, os.X_OK):
        return str(installed)
    found = shutil.which("tailscale")
    if found or system_path is None:
        return found
    return shutil.which("tailscale", path=system_path)


def require_tailscale():
    cli = tailscale_cli()
    if cli is None:
        raise FileNotFoundError("Tailscale CLI unavailable")
    return cli
