"""Select factory GB10 devices and bridge only the running NVIDIA userspace libraries."""

import json
import os
import platform
import re
import stat
import subprocess
from pathlib import Path

CUDA_DEVICE = Path("/dev/nvidia-uvm")
DRIVER_DEVICES = Path("/proc/devices")
KMS_MODESET = Path("/sys/module/nvidia_drm/parameters/modeset")
RUNTIME = Path("/run/sw")
FORBIDDEN = (
    "/dev/input",
    "/dev/uinput",
    "/dev/tty0",
    "/dev/nvidia-uvm-tools",
    "/run/systemd/private",
    "/run/dbus/system_bus_socket",
)
DRIVER_LIBRARIES = ("libcuda", "libnvcuvid", "libnvidia-encode")


def discover(sys_class=Path("/sys/class/drm"), dev_dri=Path("/dev/dri")):
    # cardN/renderDN are enumeration results, not GPU identities. Select one
    # NVIDIA PCI device, then require its unique primary/render pair. Do not
    # create aliases or use a colon-containing by-path name in AQ_DRM_DEVICES.
    cards = []
    for entry in sorted(sys_class.iterdir()):
        if not re.fullmatch(r"card\d+", entry.name):
            continue
        driver = entry / "device/driver"
        if driver.exists() and driver.resolve(strict=True).name == "nvidia":
            cards.append(entry)
    if len(cards) != 1:
        raise ValueError("expected exactly one NVIDIA DRM card; refusing absent or ambiguous GPUs")
    card = cards[0]
    device = (card / "device").resolve(strict=True)
    if (
        (device / "subsystem").resolve(strict=True).name != "pci"
        or (device / "vendor").read_text().strip() != "0x10de"
        or (device / "device").read_text().strip() != "0x2e12"
    ):
        raise ValueError("NVIDIA DRM card is not the reviewed GB10 PCI device")
    renders = [
        entry
        for entry in sorted(sys_class.iterdir())
        if re.fullmatch(r"renderD\d+", entry.name)
        and (entry / "device").resolve(strict=True) == device
        and (entry / "device/driver").resolve(strict=True).name == "nvidia"
    ]
    if len(renders) != 1:
        raise ValueError("NVIDIA DRM card lacks one matching render node on the same GPU")
    result = {"pci_device": str(device)}
    for role, entry in (("card", card), ("render", renders[0])):
        node = dev_dri / entry.name
        try:
            info = node.lstat()
        except FileNotFoundError as error:
            raise ValueError(f"selected NVIDIA DRM node is missing: {node}") from error
        numbers = (entry / "dev").read_text().strip()
        if not re.fullmatch(r"226:\d+", numbers):
            raise ValueError("NVIDIA DRM sysfs device number is unexpected")
        major, minor = map(int, numbers.split(":"))
        if not stat.S_ISCHR(info.st_mode) or info.st_uid != 0 or info.st_rdev != os.makedev(major, minor):
            raise ValueError(f"DRM node is not a root-owned device matching sysfs: {node}")
        result[role] = str(node)
        result[role + "_rdev"] = [major, minor]
    return result


def kms_enabled():
    # Read the loaded module, not a config file that might have been overridden
    # or changed after boot. In particular, NVIDIA ships a modeset=0 package.
    value = KMS_MODESET.read_text(encoding="ascii").strip()
    if value not in ("Y", "N"):
        raise ValueError("unexpected NVIDIA DRM modeset value; no graphics started")
    return value == "Y"


def validate_ipc_path(runtime_dir):
    # Match the pinned constructor's 40-char commit, time_t, and 31-bit random
    # suffix. Reserve 20 timestamp digits rather than depending on today's date.
    signature = "f" * 40 + "_" + "9" * 20 + "_" + "9" * 10
    for name in (".socket.sock", ".socket2.sock"):
        if len(os.fsencode(runtime_dir / "hypr" / signature / name)) > 107:
            raise ValueError("private runtime path is too long for Hyprland IPC")


def validate_cuda_device():
    try:
        info = CUDA_DEVICE.lstat()
    except FileNotFoundError as error:
        raise ValueError(
            "required CUDA device /dev/nvidia-uvm is absent; this test never loads modules "
            "or creates device nodes"
        ) from error
    majors = re.findall(
        r"^\s*(\d+)\s+nvidia-uvm$",
        DRIVER_DEVICES.read_text(encoding="ascii"),
        re.MULTILINE,
    )
    if (
        not stat.S_ISCHR(info.st_mode)
        or info.st_uid != 0
        or len(majors) != 1
        or os.major(info.st_rdev) != int(majors[0])
        or os.minor(info.st_rdev) != 0
    ):
        raise ValueError("CUDA device does not match the loaded factory nvidia-uvm driver")


def device_nodes(selection):
    return (
        selection["card"],
        selection["render"],
        "/dev/nvidia0",
        "/dev/nvidiactl",
        "/dev/nvidia-modeset",
        str(CUDA_DEVICE),
    )


def device_groups(selection):
    groups = set()
    for name in ("card", "render"):
        info = Path(selection[name]).lstat()
        if info.st_uid != 0 or info.st_gid == 0 or info.st_mode & 0o060 != 0o060:
            raise ValueError("DRM devices need existing group read/write access")
        groups.add(info.st_gid)
    return sorted(groups)


def preflight():
    if platform.machine() != "aarch64" or not kms_enabled():
        raise ValueError("streaming requires GB10 with the loaded NVIDIA DRM modeset enabled")
    drm = discover()
    validate_cuda_device()
    device_groups(drm)
    for node in device_nodes(drm):
        info = Path(node).lstat()
        if not stat.S_ISCHR(info.st_mode) or info.st_uid != 0:
            raise ValueError("expected an existing factory GPU character device")
    for comm in Path("/proc").glob("[0-9]*/comm"):
        try:
            if comm.read_text().strip() in (
                "Hyprland",
                "gnome-shell",
                "Xorg",
                "Xwayland",
                "weston",
                "sway",
                "sunshine",
            ):
                raise ValueError("a compositor or streaming server already owns this desktop")
        except (FileNotFoundError, ProcessLookupError):
            continue
    value = subprocess.run(
        ["/usr/bin/nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    ).stdout.strip()
    if not re.fullmatch(r"[0-9]+(?:[.][0-9]+){1,3}", value):
        raise ValueError("expected one physical GPU with a numeric driver release")
    return {"drm": drm, "driver": value}


def trusted_driver_file(path, stem, version):
    resolved = path.resolve(strict=True)
    if resolved.name != f"{stem}.so.{version}":
        raise ValueError(f"{stem} does not match the running driver version")
    for part in (resolved, *resolved.parents):
        info = part.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError(f"untrusted driver library or ancestor: {part}")
    if not stat.S_ISREG(resolved.stat().st_mode):
        raise ValueError(f"driver library is not a regular file: {resolved}")
    with resolved.open("rb") as stream:
        header = stream.read(20)
    if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\xb7\x00":
        raise ValueError(f"driver library is not AArch64 ELF64: {resolved}")
    return resolved


def driver_bridge(directory, version):
    # Do not add /usr/lib to LD_LIBRARY_PATH: that would also mix Ubuntu's
    # libc/C++ runtime into the Nix process. Expose only the matching NVIDIA
    # driver libraries, in a temporary private directory. No driver is installed.
    libraries = {
        stem: trusted_driver_file(Path(f"/usr/lib/aarch64-linux-gnu/{stem}.so.1"), stem, version)
        for stem in DRIVER_LIBRARIES
    }
    libraries = {f"{stem}.so.1": target for stem, target in libraries.items()}
    for stem, suffix in (
        ("libEGL_nvidia", "0"),
        ("libnvidia-glsi", version),
        ("libnvidia-eglcore", version),
        ("libnvidia-gpucomp", version),
    ):
        libraries[f"{stem}.so.{suffix}"] = trusted_driver_file(
            Path(f"/usr/lib/aarch64-linux-gnu/{stem}.so.{suffix}"), stem, version
        )
    directory.mkdir(mode=0o700)
    for name, target in libraries.items():
        (directory / name).symlink_to(target)
    vendor = directory / "nvidia.json"
    vendor.write_text(
        json.dumps(
            {
                "file_format_version": "1.0.0",
                "ICD": {"library_path": str(directory / "libEGL_nvidia.so.0")},
            }
        )
    )
    return {
        "LD_LIBRARY_PATH": str(directory),
        "__EGL_VENDOR_LIBRARY_FILENAMES": str(vendor),
        "__GL_SHADER_DISK_CACHE": "0",
        "CUDA_CACHE_DISABLE": "1",
    }


def session_environment(directory, version, tools, selection):
    bridge = directory / "driver"
    # Load the factory NVIDIA EGL/GBM components alongside the Nix graphics stack.
    env = driver_bridge(bridge, version)
    allocator = trusted_driver_file(
        Path("/usr/lib/aarch64-linux-gnu/libnvidia-allocator.so.1"),
        "libnvidia-allocator",
        version,
    )
    platform_file = Path("/usr/lib/aarch64-linux-gnu/libnvidia-egl-gbm.so.1").resolve(strict=True)
    match = re.fullmatch(r"libnvidia-egl-gbm\.so\.(\d+\.\d+\.\d+)", platform_file.name)
    if not match:
        raise ValueError("unexpected factory EGL GBM platform version")
    platform_file = trusted_driver_file(platform_file, "libnvidia-egl-gbm", match[1])
    (bridge / "nvidia-drm_gbm.so").symlink_to(allocator)
    (bridge / "libnvidia-allocator.so.1").symlink_to(allocator)
    # Resolve only the platform's two non-driver dependencies through the
    # locked Nix libraries, never a blanket /usr/lib search path.
    for name in ("libgbm.so.1", "libdrm.so.2"):
        (bridge / name).symlink_to(tools[name])
    platform_json = bridge / "gbm.json"
    platform_json.write_text(
        json.dumps(
            {
                "file_format_version": "1.0.0",
                "ICD": {
                    "library_path": str(platform_file),
                },
            }
        )
    )
    env.update(
        {
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "HOME": str(directory),
            "XDG_RUNTIME_DIR": str(directory / "r"),
            "XDG_CONFIG_HOME": str(directory / "config"),
            "XDG_CACHE_HOME": str(directory / "cache"),
            "XDG_DATA_HOME": str(directory / "data"),
            "XDG_STATE_HOME": str(directory / "state"),
            "LIBSEAT_BACKEND": "seatd",
            "SEATD_SOCK": "/run/seatd.sock",
            "AQ_DRM_DEVICES": selection["card"],
            "GBM_BACKEND": "nvidia-drm",
            "GBM_BACKENDS_PATH": str(bridge),
            "__EGL_EXTERNAL_PLATFORM_CONFIG_FILENAMES": str(platform_json),
            "HYPRLAND_NO_SD_VARS": "1",
            "HYPRLAND_NO_SD_NOTIFY": "1",
            "HYPRLAND_NO_RT": "1",
            "HYPRLAND_NO_CRASHREPORTER": "1",
        }
    )
    return env
