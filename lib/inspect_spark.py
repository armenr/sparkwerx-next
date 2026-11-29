"""Read-only remote probe. The management command sends this file on SSH stdin."""

import hashlib
import json
import os
from pathlib import Path
import platform
import pwd
import shutil
import socket
import subprocess
import uuid


# DGX Spark has two PCIe paths to each physical QSFP port.
FACTORY_UPLINKS = {"enp1s0f0np0", "enP2p1s0f0np0", "enp1s0f1np1", "enP2p1s0f1np1"}


def read(path):
    try:
        return Path(path).read_text().strip(" \t\r\n\0")
    except (OSError, UnicodeError):
        return None


def private_digest(source, value):
    try:
        identifier = uuid.UUID(value or "")
    except ValueError:
        return None
    if identifier.int == 0:
        return None
    return hashlib.sha256(b"sparkwerx:" + source.encode() + b":" + identifier.bytes).hexdigest()


def dgx_release():
    for line in (read("/etc/dgx-release") or "").splitlines():
        key, _, value = line.partition("=")
        if key == "DGX_OTA_VERSION":
            return value.strip().strip("\"'")
    return None


def gpu_identity():
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,uuid", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=8, check=True,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None, None
    rows = result.stdout.strip().splitlines()
    if len(rows) != 1:
        return None, None
    name, _, raw_uuid = rows[0].partition(",")
    gpu_uuid = raw_uuid.strip()
    digest = private_digest("gpu", gpu_uuid[4:]) if gpu_uuid.startswith("GPU-") else None
    return name.strip(), digest


def network():
    sysnet = Path("/sys/class/net")
    try:
        devices = list(sysnet.iterdir())
    except OSError:
        return None, None
    ports = []
    ordinary = set()
    for device in sorted(devices):
        pci = device / "device"
        if not pci.is_dir() or read(device / "type") != "1":
            continue
        vendor, product = read(pci / "vendor"), read(pci / "device")
        if vendor == "0x15b3" and product == "0x1021" and not (pci / "physfn").exists():
            # Switchdev VF/SF representors can share the uplink's PCI parent.
            # Only a physical port's carrier is evidence about its cable.
            port_name = read(device / "phys_port_name")
            uplink = port_name in {"p0", "p1"} if port_name else device.name in FACTORY_UPLINKS
            if not uplink:
                continue
            carrier = {"1": True, "0": False}.get(read(device / "carrier"))
            speed = read(device / "speed") or ""
            ports.append({
                "name": device.name, "carrier": carrier,
                "speed_mbps": int(speed) if carrier and speed.isdigit() and int(speed) > 0 else None,
            })
        elif vendor and vendor != "0x15b3":
            ordinary.add(device.name)
    routes = read("/proc/net/route")
    default_route = None
    if routes is not None:
        default_route = any(
            len(fields) >= 4 and fields[0] in ordinary and fields[1] == "00000000"
            and int(fields[3], 16) & 1
            for fields in (line.split() for line in routes.splitlines()[1:])
        )
    return ports, default_route


def main():
    interfaces, ordinary_route = network()
    gpu, gpu_digest = gpu_identity()
    nix = shutil.which("nix") or os.access("/nix/var/nix/profiles/default/bin/nix", os.X_OK)
    print(json.dumps({
        "boot_digest": private_digest("boot", read("/proc/sys/kernel/random/boot_id")),
        "gpu_digest": gpu_digest,
        "account": pwd.getpwuid(os.getuid()).pw_name,
        "hostname": socket.gethostname(),
        "architecture": platform.machine(),
        "model": read("/sys/class/dmi/id/product_name") or read("/proc/device-tree/model"),
        "dgx_release": dgx_release(),
        "kernel": platform.release(),
        "gpu": gpu,
        "nix": bool(nix),
        "interfaces": interfaces,
        "ordinary_ipv4_default": ordinary_route,
    }))


if __name__ == "__main__":
    main()
