"""Run the public CLI with the fleet test's SSH shim, including on a provisioned Spark."""

from pathlib import Path
import runpy
import sys
from unittest.mock import patch


root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
entrypoint = root / "sparkwerx"
sys.argv[0] = str(entrypoint)
with patch("lib.tailscale_cli.MANAGED_TAILSCALE", Path("/dev/null/tailscale")):
    runpy.run_path(str(entrypoint), run_name="__main__")
