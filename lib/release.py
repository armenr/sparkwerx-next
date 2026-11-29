"""Read the release selected by the SparkWerx flake."""

import json
from pathlib import Path


def read_nccl_release():
    manifest = Path(__file__).resolve().parents[1] / "nix" / "release.json"
    release = json.loads(manifest.read_text())
    if release["schemaVersion"] != 1:
        raise ValueError("Unsupported SparkWerx release manifest")
    return release["nccl"]


NCCL = read_nccl_release()
