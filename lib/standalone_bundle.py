"""Validate a local flake output and stream its files only when the node requests them."""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess

from .release import NCCL
from .standalone_node import BUNDLE_READY, digest
from .transport import python_command


@dataclass(frozen=True)
class RuntimeBundle:
    library: Path
    license: Path
    spec: dict


def read_bundle(directory):
    manifest_file = directory / "runtime.json"
    library = directory / "lib/libnccl.so.2"
    license = directory / "share/licenses/nccl/LICENSE.txt"
    with manifest_file.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Runtime bundle manifest exceeds 64 KiB.")
    manifest = json.loads(raw)
    expected = {key: NCCL[key] for key in ("version", "revision", "archiveSha256", "cudaArch")}
    expected.update(schemaVersion=1, system="aarch64-linux", soname="libnccl.so.2")
    if (not isinstance(manifest, dict) or type(manifest.get("schemaVersion")) is not int
            or any(manifest.get(k) != v for k, v in expected.items())):
        raise ValueError("Runtime bundle manifest does not match the pinned SparkWerx ARM64 release.")
    sha = manifest.get("librarySha256")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ValueError("Runtime bundle requires a lowercase librarySha256 digest.")
    if not library.is_file() or not license.is_file():
        raise ValueError("Runtime bundle requires lib/libnccl.so.2 and share/licenses/nccl/LICENSE.txt.")
    library_size, license_size = library.stat().st_size, license.stat().st_size
    if not 64 <= library_size <= 1024**3 or not 0 < license_size <= 1024**2:
        raise ValueError("Runtime bundle must contain a library of at most 1 GiB and a license of at most 1 MiB.")
    with library.open("rb") as stream:
        header = stream.read(64)
    # ELF64, little-endian, ET_DYN, EM_AARCH64. The node verifies the NCCL ABI
    # with its own runtime loader before moving the active symlink.
    if header[:7] != b"\x7fELF\x02\x01\x01" or header[16:20] != b"\x03\x00\xb7\x00":
        raise ValueError("Runtime bundle library is not a little-endian AArch64 ELF shared object.")
    if digest(library) != sha:
        raise ValueError("Runtime bundle library failed its manifest SHA-256 check.")
    # Retain the digest of the exact producer manifest, including its build
    # recipe, downstream patch metadata and any future provenance fields.
    return RuntimeBundle(library, license, {"manifest_sha256": hashlib.sha256(raw).hexdigest(),
                         "library_sha256": sha, "library_size": library_size,
                         "license_sha256": digest(license), "license_size": license_size})


# The command is constant. Paths, manifest data and artifact bytes travel on
# stdin. A length prefix separates the Python worker from the optional upload.
BUNDLE_LOADER = ('import sys; s=sys.stdin.buffer; '
                 'exec(compile(s.read(int(s.readline())), "<sparkwerx>", "exec"))')


def activate_bundle(peer, worker, bundle):
    with subprocess.Popen(python_command(peer, "-I", "-c", BUNDLE_LOADER, "apply"),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            proc.stdin.write(str(len(worker)).encode() + b"\n" + worker)
            proc.stdin.flush()
            for line in proc.stdout:
                if line == BUNDLE_READY.encode() + b"\n" and not proc.stdin.closed:
                    for label, path in (("library", bundle.library), ("license", bundle.license)):
                        remaining = bundle.spec[label + "_size"]
                        with path.open("rb") as stream:
                            while remaining:
                                chunk = stream.read(min(remaining, 1024 * 1024))
                                if not chunk:
                                    raise OSError("The selected bundle changed during transfer. Reselect its flake output.")
                                proc.stdin.write(chunk)
                                remaining -= len(chunk)
                    proc.stdin.close()
                else:
                    print(line.decode(errors="replace").rstrip("\n"), flush=True)
        finally:
            if not proc.stdin.closed:
                proc.stdin.close()
        return proc.wait()
