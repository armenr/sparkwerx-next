"""Private Hyprland output selection and Sunshine startup evidence."""

import ipaddress
import math
import re
import time

OUTPUT = "SPARKWERX-REMOTE"
PRESETS = {
    "1440p120": {"width": 2560, "height": 1440, "fps": 120},
    "4k60": {"width": 3840, "height": 2160, "fps": 60},
    "4k120": {"width": 3840, "height": 2160, "fps": 120},
}
CODECS = {"H.264": "h264_nvenc", "HEVC": "hevc_nvenc", "AV1": "av1_nvenc"}
MAX_LOG_BYTES = 1024 * 1024


def validate_preset(preset):
    for field, maximum in (("width", 3840), ("height", 2160), ("fps", 120)):
        if type(preset.get(field)) is not int or not 1 <= preset[field] <= maximum:
            raise ValueError(f"invalid virtual-display {field}")
    if preset["width"] % 2 or preset["height"] % 2:
        raise ValueError("virtual-display dimensions must be even")


def assert_dedicated_instance(instances, signature, pid):
    if not isinstance(signature, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,200}", signature):
        raise ValueError("invalid explicit Hyprland instance signature")
    if type(pid) is not int or pid <= 1:
        raise ValueError("expected the compositor child PID")
    if not isinstance(instances, list) or any(not isinstance(item, dict) for item in instances):
        raise ValueError("invalid Hyprland instance inventory")
    matches = [item for item in instances if item.get("instance") == signature]
    if len(matches) != 1 or matches[0].get("pid") != pid:
        raise ValueError("Hyprland instance does not match the compositor child")


def validate_monitors(monitors, preset, *, ready):
    if not isinstance(monitors, list) or any(not isinstance(item, dict) for item in monitors):
        raise ValueError("invalid Hyprland monitor inventory")
    for monitor in monitors:
        if monitor.get("name") != OUTPUT and monitor.get("disabled") is not True:
            raise ValueError("another active output exists; refusing to change an existing desktop")
    outputs = [item for item in monitors if item.get("name") == OUTPUT]
    if len(outputs) > 1:
        raise ValueError("duplicate remote output")
    if not outputs:
        return False
    output = outputs[0]
    if not ready:
        raise ValueError("remote output already exists; refusing to adopt it without ownership")
    return (
        output.get("disabled") is False
        and output.get("width") == preset["width"]
        and output.get("height") == preset["height"]
        and type(output.get("refreshRate")) in (int, float)
        and abs(output["refreshRate"] - preset["fps"]) < 0.1
        and output.get("scale") == 1
    )


def prepare_output(
    control,
    instances,
    signature,
    pid,
    preset,
    *,
    timeout=15,
    clock=time.monotonic,
    wait=time.sleep,
):
    validate_preset(preset)
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 60:
        raise ValueError("virtual-output startup timeout must be between zero and 60 seconds")
    assert_dedicated_instance(instances(), signature, pid)
    validate_monitors(control(signature, "monitors", "all"), preset, ready=False)
    deadline = clock() + timeout
    # Creation and mode-setting failures are not retried against another
    # instance. No global environment import or physical-output reconfiguration.
    if control(signature, "output", "create", "headless", OUTPUT) != "ok":
        raise RuntimeError("virtual-output creation failed")
    try:
        while clock() < deadline:
            assert_dedicated_instance(instances(), signature, pid)
            if validate_monitors(control(signature, "monitors", "all"), preset, ready=True):
                return
            wait(0.1)
        raise TimeoutError("virtual output did not become ready at the exact requested mode")
    except BaseException:
        # Only our successfully created output may be removed, and only while
        # its original process still owns this instance. Never select instance 0.
        assert_dedicated_instance(instances(), signature, pid)
        control(signature, "output", "remove", OUTPUT)
        raise


def configuration(directory, address, render_node):
    if not re.fullmatch(r"/dev/dri/renderD[0-9]+", render_node):
        raise ValueError("Sunshine requires the selected NVIDIA render node")
    ip = ipaddress.IPv4Address(address)
    if ip not in ipaddress.ip_network("100.64.0.0/10"):
        raise ValueError("streaming requires a Tailscale IPv4 address")
    output = OUTPUT
    return {
        "capture": "wlr",
        "encoder": "nvenc",
        "adapter_name": render_node,
        "nvenc_preset": "1",
        "nvenc_twopass": "quarter_res",
        "output_name": output,
        "hevc_mode": "2",
        "av1_mode": "2",
        "dd_configuration_option": "disabled",
        "keyboard": "enabled",
        "mouse": "enabled",
        "controller": "disabled",
        "native_pen_touch": "disabled",
        "stream_audio": "disabled",
        "install_steam_audio_drivers": "disabled",
        "system_tray": "disabled",
        "upnp": "disabled",
        "notify_pre_releases": "disabled",
        "address_family": "ipv4",
        "bind_address": address,
        "port": "47989",
        "wan_encryption_mode": "2",
        "lan_encryption_mode": "2",
        "origin_web_ui_allowed": "wan",
        "sunshine_name": "SparkWerx private stream",
        "file_apps": str(directory / "apps.json"),
        "file_state": str(directory / "state.json"),
        "credentials_file": str(directory / "credentials.json"),
        "pkey": str(directory / "key.pem"),
        "cert": str(directory / "cert.pem"),
        "log_path": str(directory / "console.log"),
        "min_log_level": "debug",
    }


def missing_evidence(log, preset, version):
    # Never treat exit status, "Trying encoder", or an advertised capability as
    # success. These are the pinned source's final successful-probe messages.
    if "Unrecognized configurable option" in log:
        raise RuntimeError("Sunshine rejected a diagnostic configuration option")
    if re.search(r"Found .+ encoder: .+ \[(?!nvenc\])", log):
        raise RuntimeError("Sunshine selected an unexpected encoder backend")
    evidence = {
        "Wayland backend": "Screencasting with Wayland's protocol",
        "selected display": "[wlgrab] Selected monitor [",
    }
    evidence.update({name: f"Found {name} encoder: {codec} [nvenc]" for name, codec in CODECS.items()})
    missing = [name for name, marker in evidence.items() if marker not in log]
    if not re.search(r"Sunshine version: " + re.escape(version) + r"(?:\s|$)", log):
        missing.append("package version")
    dimensions = re.findall(r"\[wlgrab\] Resolution: (\d+)x(\d+)\b", log)
    expected = (str(preset["width"]), str(preset["height"]))
    if not dimensions:
        missing.append("display dimensions")
    elif any(pair != expected for pair in dimensions):
        raise RuntimeError("Sunshine initialized an unexpected display size")
    return missing


def read_log(path):
    with path.open("rb") as stream:
        data = stream.read(MAX_LOG_BYTES + 1)
    if len(data) > MAX_LOG_BYTES:
        raise RuntimeError("Sunshine startup log exceeded the diagnostic size limit")
    return data.decode("utf-8", errors="replace")


def render_config(preset):
    validate_preset(preset)
    mode = f"{preset['width']}x{preset['height']}@{preset['fps']}"
    return f"""hl.monitor({{ output = "", disabled = true }})
hl.monitor({{ output = "{OUTPUT}", mode = "{mode}", position = "0x0", scale = 1 }})
hl.config({{
    xwayland = {{ enabled = false }},
    animations = {{ enabled = false }},
    ecosystem = {{ no_update_news = true, no_donation_nag = true }},
    debug = {{ disable_logs = false, colored_stdout_logs = false }},
}})
"""
