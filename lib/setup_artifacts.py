"""Select and retain this release's local ARM64 Nix outputs during setup."""

from contextlib import contextmanager
from pathlib import Path
import re
import subprocess
import tempfile

from nix.userland import manage
from nix.userland.bootstrap.nix_bootstrap import NIX


NEEDS_OUTPUT = "needs-realization"
NEEDS_ADMIN = "needs-privileged-read"

STORE = Path("/nix/store")
OUTPUT = re.compile(r"[0-9a-df-np-sv-z]{32}-[A-Za-z0-9+._?=-]+")


class OfflineSelectionUnavailable(ValueError):
    """The locked inputs could not be evaluated without fetching them."""


def reference(name):
    if not re.fullmatch(r"[a-z][a-z0-9-]*", name):
        raise ValueError("Invalid SparkWerx package name.")
    return f"{manage.release_ref(manage.release_source())}#packages.aarch64-linux.{name}"


def store_output(path):
    if path.parent != STORE or not OUTPUT.fullmatch(path.name):
        raise ValueError("Nix did not return an immutable package output.")
    return path


def selected(name):
    """Inspect a realized output without building, fetching inputs or elevating."""
    if not NIX.is_file():
        return None
    result = subprocess.run(
        [NIX, "--extra-experimental-features", "nix-command flakes", "eval", "--offline",
         "--no-update-lock-file", "--no-write-lock-file", "--raw", reference(name) + ".outPath"],
        capture_output=True, text=True,
    )
    if result.returncode:
        raise OfflineSelectionUnavailable(f"Cannot evaluate {name} with the locked inputs available offline. "
                                          "Apply from this checkout to fetch the locked inputs.")
    path = store_output(Path(result.stdout.strip()))
    return path if path.is_dir() else None


@contextmanager
def realize(name):
    """Keep a GC root alive through activation, including any local sudo prompt."""
    with tempfile.TemporaryDirectory(prefix="sparkwerx-setup-") as tmp:
        link = Path(tmp) / "package"
        subprocess.run(
            [NIX, "--extra-experimental-features", "nix-command flakes", "build",
             "--no-update-lock-file", "--no-write-lock-file", "--out-link", str(link), reference(name)],
            check=True,
        )
        yield store_output(link.resolve(strict=True))
