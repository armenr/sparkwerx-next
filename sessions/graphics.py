"""Expose the existing GB10 userspace driver to native Nix Wayland sessions."""

import json
import os
import re
import stat
import subprocess
from pathlib import Path


class SessionError(ValueError):
    pass


def require(value, detail):
    if not value:
        raise SessionError(detail)


def modeset(parameter=Path("/sys/module/nvidia_drm/parameters/modeset")):
    try:
        value = parameter.read_text().strip()
    except (PermissionError, FileNotFoundError):
        return None
    return {"Y": True, "N": False}.get(value)


def gpu(sysfs=Path("/sys/class/drm"), devices=Path("/dev/dri")):
    pairs = {}
    for entry in sysfs.iterdir():
        match = re.fullmatch(r"(card|renderD)\d+", entry.name)
        if not match:
            continue
        pci = (entry / "device").resolve()
        if not (
            (pci / "driver").resolve().name == "nvidia"
            and (pci / "subsystem").resolve().name == "pci"
            and (pci / "vendor").read_text().strip() == "0x10de"
            and (pci / "device").read_text().strip() == "0x2e12"
        ):
            continue
        node = devices / entry.name
        info = node.lstat()
        require(
            stat.S_ISCHR(info.st_mode)
            and info.st_uid == 0
            and (entry / "dev").read_text().strip()
            == f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}",
            "a GB10 DRM node differs from its kernel device",
        )
        group = pairs.setdefault(pci, {})
        require(match[1] not in group, "ambiguous GB10 DRM device nodes")
        group[match[1]] = node
    require(
        len(pairs) == 1 and set(next(iter(pairs.values()))) == {"card", "renderD"},
        "expected one GB10 with a matching DRM card and render node",
    )
    return next(iter(pairs.values()))


def require_greeter_kms(root=Path("/")):
    """Check the card the greeter will hand to wlroots without taking the seat."""
    sysfs = root / "sys/class/drm"
    try:
        enabled = modeset(root / "sys/module/nvidia_drm/parameters/modeset")
        require(
            enabled is not False,
            "NVIDIA DRM modesetting is disabled on this boot. Keep Ubuntu GDM.",
        )
        require(
            enabled is True or os.geteuid() != 0,
            "cannot verify NVIDIA DRM modesetting as root. Keep Ubuntu GDM.",
        )
        devices = gpu(sysfs, root / "dev/dri")
        card = devices["card"].name
        for connector in sorted(sysfs.glob(f"{card}-*")):
            if (connector / "status").read_text().strip() == "connected" and (
                connector / "modes"
            ).read_text().strip():
                return devices
    except OSError as error:
        raise SessionError(f"cannot inspect GB10 display devices: {error}") from error
    raise SessionError(
        f"GB10 {card} has no connected KMS output with an advertised mode. "
        "Check the physical display connection and keep Ubuntu GDM."
    )


def driver_files(driver_dir, release):
    require(
        re.fullmatch(r"\d+(?:\.\d+){1,3}", release), "unexpected NVIDIA driver release"
    )
    # GLVND and Vulkan dlopen these factory components. Keep libc, libstdc++,
    # Mesa and unrelated Ubuntu libraries out of the Nix process search path.
    stems = (
        "libEGL_nvidia",
        "libGLX_nvidia",
        "libGLESv1_CM_nvidia",
        "libGLESv2_nvidia",
        "libnvidia-",
    )
    files = {}
    for source in driver_dir.iterdir():
        if not source.name.startswith(stems) or not re.fullmatch(
            r"lib[A-Za-z0-9_-]+\.so(?:\.\d+)+", source.name
        ):
            continue
        dest = source.resolve(strict=True)
        if not dest.name.endswith(".so." + release) and not re.fullmatch(
            r"libnvidia-egl-(?:gbm|wayland|xlib|xcb)\.so\.\d+(?:\.\d+)+", dest.name
        ):
            continue
        require(
            dest.is_relative_to(driver_dir.resolve()) and dest.is_file(),
            "unexpected location of an NVIDIA library",
        )
        for ancestor in (dest, *dest.parents):
            info = ancestor.stat()
            require(
                info.st_uid == 0 and not info.st_mode & 0o022,
                "NVIDIA driver path is writable by a non-root account",
            )
        files[source.name] = dest
    for name in (
        "libEGL_nvidia.so.0",
        "libGLX_nvidia.so.0",
        "libnvidia-allocator.so.1",
        "libnvidia-egl-gbm.so.1",
        "libnvidia-egl-wayland.so.1",
    ):
        require(
            name in files,
            f"factory NVIDIA graphics library missing or mismatched: {name}",
        )
    return files


def vulkan_metadata(path=Path("/usr/share/vulkan/icd.d/nvidia_icd.json")):
    metadata = json.loads(path.read_text())
    library = Path(metadata["ICD"]["library_path"]).name
    require(
        library in ("libGLX_nvidia.so.0", "libEGL_nvidia.so.0"),
        "unrecognized NVIDIA Vulkan ICD",
    )
    return metadata


def bridge(
    directory,
    files,
    tools,
    *,
    vulkan_icd=Path("/usr/share/vulkan/icd.d/nvidia_icd.json"),
):
    directory.mkdir(mode=0o700)
    for name, source in files.items():
        (directory / name).symlink_to(source)
    (directory / "nvidia-drm_gbm.so").symlink_to(files["libnvidia-allocator.so.1"])
    # Ubuntu's EGL Wayland plugin needs the server ABI even in a client-only
    # process. The compositor already has it loaded; Noctalia and Luciole don't.
    for name in ("libgbm.so.1", "libdrm.so.2", "libwayland-server.so.0"):
        (directory / name).symlink_to(tools[name])

    def icd(name, library):
        path = directory / (name + ".json")
        path.write_text(
            json.dumps(
                {
                    "file_format_version": "1.0.0",
                    "ICD": {"library_path": str(directory / library)},
                }
            )
        )
        return str(path)

    external = []
    for platform in ("gbm", "wayland", "xcb", "xlib"):
        library = f"libnvidia-egl-{platform}.so.1"
        if library in files:
            external.append(icd(platform, library))
    # The Vulkan ICD's api_version and other vendor metadata come from Ubuntu.
    # Preserve them and use the exact validated GLX library inside this bridge.
    vk = vulkan_metadata(vulkan_icd)
    vk["ICD"]["library_path"] = str(directory / Path(vk["ICD"]["library_path"]).name)
    (directory / "vulkan.json").write_text(json.dumps(vk))
    return {
        "LD_LIBRARY_PATH": str(directory),
        "GBM_BACKEND": "nvidia-drm",
        "GBM_BACKENDS_PATH": str(directory),
        "__EGL_VENDOR_LIBRARY_FILENAMES": icd("egl", "libEGL_nvidia.so.0"),
        "__EGL_EXTERNAL_PLATFORM_CONFIG_FILENAMES": ":".join(external),
        "VK_DRIVER_FILES": str(directory / "vulkan.json"),
    }


def factory_environment(directory, tools, *, devices=None):
    require(os.getuid() != 0, "graphics must run as the login or greeter account")
    require(
        modeset() is not False,
        "the running NVIDIA driver reports DRM modesetting disabled",
    )
    if devices is None:
        devices = gpu()
    result = subprocess.run(
        ["/usr/bin/nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
        check=True,
        capture_output=True,
        text=True,
        timeout=12,
    )
    libraries = driver_files(Path("/usr/lib/aarch64-linux-gnu"), result.stdout.strip())
    return devices, bridge(directory, libraries, tools)
