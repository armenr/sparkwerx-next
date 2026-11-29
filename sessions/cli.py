"""Inspect and manage alternative physical graphical logins on this Spark."""

import argparse
import json
import platform
import re
import subprocess
import sys
from pathlib import Path

from . import graphics


def preflight():
    findings = []
    dmi = Path("/sys/class/dmi/id/product_name")
    model = dmi if dmi.exists() else Path("/proc/device-tree/model")
    if (
        platform.machine() != "aarch64"
        or not Path("/etc/dgx-release").is_file()
        or not model.exists()
    ):
        return {"ready": False, "findings": ["run preflight on the ARM64 DGX OS host"]}
    model_name = model.read_text().strip("\0\n\r\t ")
    if not re.fullmatch(r"nvidia[ _-]*dgx[ _-]*spark", model_name, flags=re.IGNORECASE):
        findings.append("host model was not recognized as NVIDIA DGX Spark")
    for path, finding in (
        ("/etc/pam.d/login", "Ubuntu login PAM policy is missing"),
        (
            "/usr/bin/dbus-update-activation-environment",
            "D-Bus activation update tool is missing",
        ),
        ("/usr/bin/x-terminal-emulator", "factory terminal alternative is missing"),
    ):
        if not Path(path).exists():
            findings.append(finding)
    modeset = graphics.modeset()
    if modeset is False:
        findings.append("the running driver reports DRM modesetting disabled")
    gpu_ready = False
    try:
        graphics.gpu()
        version = subprocess.run(
            [
                "/usr/bin/nvidia-smi",
                "--query-gpu=driver_version",
                "--format=csv,noheader",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=8,
        ).stdout.strip()
        graphics.driver_files(Path("/usr/lib/aarch64-linux-gnu"), version)
        graphics.vulkan_metadata()
        gpu_ready = True
    except (
        KeyError,
        TypeError,
        OSError,
        ValueError,
        subprocess.SubprocessError,
    ) as error:
        findings.append(
            str(error)
            if isinstance(error, graphics.SessionError)
            else "GB10 device or driver libraries unavailable"
        )
    return {
        "ready": not findings,
        "nvidiaModeset": modeset,
        "modesetObservation": "unknown" if modeset is None else "observed",
        "graphicsUserspace": gpu_ready,
        "findings": findings,
    }


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["greeter"]:
        from . import greeter

        return greeter.main(argv[1:])
    if argv and argv[0] in ("status", "plan", "register", "unregister", "rollback"):
        from . import register

        return register.main(argv)
    parser = argparse.ArgumentParser(prog="sparkwerx sessions", description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for name, help_text in (
        ("preflight", "inspect the platform, existing driver and factory tools"),
        ("status", "inspect the installed login choices and GDM eligibility"),
        ("plan", "preview registration of a local-sessions bundle"),
        ("register", "add the reviewed bundle to the local login screen"),
        ("unregister", "remove the registered login choices"),
        ("rollback", "restore the preceding registration"),
        ("verify", "verify an actual logged-in graphical seat, GPU and portals"),
        ("greeter", "manage the optional alternative login manager"),
    ):
        actions.add_parser(name, help=help_text)
    action = parser.parse_args(argv).action
    if action == "preflight":
        facts = preflight()
        print(json.dumps(facts, indent=2))
        return 0 if facts["ready"] else 1
    from .register import CURRENT

    try:
        return subprocess.run(
            [str(CURRENT / "bin/sparkwerx-session-verify")], timeout=110, check=False
        ).returncode
    except (OSError, subprocess.SubprocessError) as error:
        print(
            f"Cannot run verification from the registered bundle: {error}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
