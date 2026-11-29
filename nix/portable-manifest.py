"""Check Ubuntu 24.04 ABI requirements and describe the exact shipped library."""

import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys


def check_abi(library):
    # Ubuntu 24.04's glibc 2.39 and libstdc++ 14.2 on ARM64.
    ceilings = {"GLIBC": (2, 39), "GLIBCXX": (3, 4, 33), "CXXABI": (1, 3, 15)}
    symbols = subprocess.check_output(["readelf", "--version-info", library], text=True)
    if "GLIBC_PRIVATE" in symbols:
        raise ValueError("library requires private glibc symbols")
    for family, version in re.findall(r"Name: (GLIBC|GLIBCXX|CXXABI)_([0-9.]+)\b", symbols):
        if tuple(map(int, version.split("."))) > ceilings[family]:
            raise ValueError(f"library requires {family}_{version} beyond the factory ABI")


def main(release_path, output):
    release = json.loads(release_path.read_text())
    nccl = release["nccl"]
    soname = "libnccl.so.2"
    library = output / "lib" / soname
    check_abi(library)
    with library.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    manifest = {
        "schemaVersion": release["schemaVersion"],
        **{key: nccl[key] for key in ("version", "revision", "archiveSha256", "cudaArch")},
        "system": "aarch64-linux",
        "soname": soname,
        "librarySha256": digest,
        "buildRecipe": "gb10-portable-v1",
        "patches": ["fortify-inet-pton"],
    }
    (output / "runtime.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
