"""Install the pinned GB10 GPU runtime into a private, release-specific venv."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import venv


# The workstation includes the flake's manifest when streaming this module over SSH.
if __package__:
    from .release import NCCL

VERSION = NCCL["version"]
major, minor, patch = map(int, VERSION.split("."))
NCCL_VERSION_CODE = major * 10000 + minor * 100 + patch
REVISION = NCCL["revision"]
ARCHIVE_SHA256 = NCCL["archiveSha256"]
SOURCE_URL = NCCL["archiveUrl"]
CUDA_ARCH = NCCL["cudaArch"]
RECIPE = f"nccl-{VERSION}-{CUDA_ARCH.replace('_', '')}-venv1"
BUNDLE_RECIPE = f"nccl-{VERSION}-{CUDA_ARCH.replace('_', '')}-bundle-venv1"
BUNDLE_READY = "SPARKWERX-SEND-RUNTIME-BUNDLE/1"
BASE = Path.home() / ".local" / "share" / "sparkwerx"
CUDA = Path("/usr/local/cuda")


def digest(path):
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def prerequisites():
    if platform.machine() != "aarch64":
        raise RuntimeError("This release requires an ARM64 DGX Spark.")
    if sys.version_info < (3, 12):
        raise RuntimeError("This installer requires the DGX OS Python 3.12 runtime.")


def build_prerequisites():
    compiler = CUDA / "bin" / "nvcc"
    if not compiler.is_file() or not shutil.which("make") or not shutil.which("g++"):
        raise RuntimeError("The factory CUDA toolkit, make or C++ compiler is unavailable.")
    if CUDA_ARCH not in subprocess.check_output([compiler, "--list-gpu-code"], text=True).split():
        raise RuntimeError(f"The installed nvcc lacks support for the {CUDA_ARCH} target.")


def current_release():
    link = BASE / "current"
    if not link.is_symlink():
        if link.exists():
            raise RuntimeError("The activation path is occupied by a non-symlink.")
        return None
    resolved = link.resolve()
    if resolved.parent != (BASE / "releases").resolve():
        raise RuntimeError("The active environment is outside the managed releases directory.")
    return resolved


def verified_fingerprint(env, bundle=None):
    if not env:
        return None
    try:
        receipt = json.loads((env / "sparkwerx.json").read_text())
        library = env / "lib" / "libnccl.so.2"
        recipe = receipt["recipe"]
        if (recipe not in (RECIPE, BUNDLE_RECIPE) or receipt["source_revision"] != REVISION
                or receipt["source_sha256"] != ARCHIVE_SHA256
                or receipt["library_sha256"] != digest(library)):
            return None
        if recipe == BUNDLE_RECIPE:
            if (not re.fullmatch(r"[0-9a-f]{64}", receipt["manifest_sha256"])
                    or receipt["license_sha256"] != digest(env / "NCCL-LICENSE.txt")):
                return None
        if bundle and (recipe != BUNDLE_RECIPE or any(receipt.get(key) != bundle[key]
                      for key in ("manifest_sha256", "library_sha256", "license_sha256"))):
            return None
        check_runtime(env)
        return hashlib.sha256(json.dumps(receipt, sort_keys=True).encode()).hexdigest()
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return None


def check_runtime(env):
    check = (
        "import ctypes,sys; from pathlib import Path; "
        "assert Path(sys.prefix).resolve() == Path(sys.argv[1]).resolve(); "
        "lib=ctypes.CDLL(str(Path(sys.prefix)/'lib/libnccl.so.2')); "
        "v=ctypes.c_int(); "
        f"sys.exit(lib.ncclGetVersion(ctypes.byref(v)) != 0 or v.value != {NCCL_VERSION_CODE})"
    )
    subprocess.run([env / "bin" / "python", "-I", "-c", check, env], check=True)


def build(env, work, log):
    source = work / "nccl.tar.gz"
    with urllib.request.urlopen(SOURCE_URL, timeout=120) as download, source.open("wb") as out:
        shutil.copyfileobj(download, out)
    if digest(source) != ARCHIVE_SHA256:
        raise RuntimeError("The NCCL source archive failed SHA-256 verification.")
    with tarfile.open(source, "r:gz") as archive:
        archive.extractall(work, filter="data")
    source_dir = work / f"nccl-{REVISION}"
    build_dir = work / "build"
    with log.open("w") as output:
        subprocess.run([
            "make", "-j", str(min(6, os.cpu_count() or 1)), "src.build",
            f"BUILDDIR={build_dir}", f"CUDA_HOME={CUDA}",
            f"NVCC_GENCODE=-gencode=arch=compute_{CUDA_ARCH.removeprefix('sm_')},code={CUDA_ARCH}",
        ], cwd=source_dir, stdout=output, stderr=subprocess.STDOUT, check=True)
    venv.EnvBuilder(system_site_packages=False, symlinks=True, with_pip=False).create(env)
    target = env / "lib" / "libnccl.so.2"
    shutil.copy2(build_dir / "lib" / "libnccl.so.2", target)
    shutil.copy2(source_dir / "LICENSE.txt", env / "NCCL-LICENSE.txt")
    check_runtime(env)
    receipt = {"recipe": RECIPE, "source_revision": REVISION, "source_sha256": ARCHIVE_SHA256,
               "library_sha256": digest(target)}
    (env / "sparkwerx.json").write_text(json.dumps(receipt, indent=2) + "\n")


def install_bundle(env, bundle, stream):
    venv.EnvBuilder(system_site_packages=False, symlinks=True, with_pip=False).create(env)
    print(BUNDLE_READY, flush=True)
    for label, target in (("library", env / "lib/libnccl.so.2"), ("license", env / "NCCL-LICENSE.txt")):
        remaining = bundle[label + "_size"]
        hasher = hashlib.sha256()
        with target.open("xb") as output:
            while remaining:
                chunk = stream.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise RuntimeError("Incomplete runtime bundle transfer. Retry onboarding with the same bundle.")
                output.write(chunk)
                hasher.update(chunk)
                remaining -= len(chunk)
        if hasher.hexdigest() != bundle[label + "_sha256"]:
            raise RuntimeError(f"Staged bundle {label} failed SHA-256 verification. Rebuild or reselect the bundle.")
    if stream.read(1):
        raise RuntimeError("Unexpected trailing bytes in the runtime bundle transfer.")
    try:
        check_runtime(env)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"The bundle could not load NCCL {VERSION} on this host. Check the loader error above "
                           "and rebuild the release bundle for the DGX OS glibc/CUDA ABI.") from exc
    receipt = {"recipe": BUNDLE_RECIPE, "source_revision": REVISION, "source_sha256": ARCHIVE_SHA256,
               **{key: bundle[key] for key in ("manifest_sha256", "library_sha256", "license_sha256")}}
    (env / "sparkwerx.json").write_text(json.dumps(receipt, indent=2) + "\n")


def configure(mode, bundle=None):
    prerequisites()
    fingerprint = verified_fingerprint(current_release(), bundle)
    if fingerprint is None and not bundle and mode != "adoption-status":
        build_prerequisites()
    if mode in ("status", "adoption-status"):
        print(json.dumps({"status": "no-change" if fingerprint else "changes",
                          "fingerprint": fingerprint}))
        return
    if fingerprint:
        print(f"Standalone changes: none (verified isolated NCCL {VERSION} runtime)", flush=True)
        return
    action = "stage the selected bundle and activate" if bundle else "build and activate"
    print(f"Standalone changes: {action} NCCL {VERSION} in a user-owned venv", flush=True)
    if mode == "plan":
        return
    releases = BASE / "releases"
    releases.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (BASE / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if verified_fingerprint(current_release(), bundle):
            print("Standalone changes: none (another invocation completed)", flush=True)
            return
        recipe = BUNDLE_RECIPE if bundle else RECIPE
        env = Path(tempfile.mkdtemp(prefix=recipe + "-", dir=releases)).resolve()
        log = BASE / "build.log"
        try:
            with tempfile.TemporaryDirectory(prefix="build-", dir=BASE) as tmp:
                work = Path(tmp)
                if bundle:
                    install_bundle(env, bundle, sys.stdin.buffer)
                else:
                    print("Building for GB10. Output is in ~/.local/share/sparkwerx/build.log", flush=True)
                    build(env, work, log)
                staged = work / "activate"
                staged.symlink_to(env)
                os.replace(staged, BASE / "current")
        finally:
            if current_release() != env:
                shutil.rmtree(env)
    print(f"Standalone activation verified: NCCL {VERSION}", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] not in (["plan"], ["apply"], ["status"], ["adoption-status"]):
        sys.exit("Expected plan, apply, status or adoption-status.")
    try:
        configure(sys.argv[1], globals().get("BUNDLE"))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, tarfile.TarError) as error:
        sys.exit(f"Standalone environment: {error}")
