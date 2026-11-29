"""Read the local DGX factory firmware state. Never refresh a remote or stage an update."""

import json
import re
import subprocess
import time

from firmware.provider import (CHECKSUM, DEVICE_BLOCKED, FWUPDMGR, QUERY_FLAGS, RELEASE_BLOCKED,
                               REQUIRED_DEVICE_FLAGS, VENDOR_COMPONENTS, stable_remote)


BUSCTL = "/usr/bin/busctl"
FWUPD_BUS = ("org.freedesktop.fwupd", "/", "org.freedesktop.fwupd")
DMI = "/sys/class/dmi/id"
IDENTITY = "/opt/nvidia/dgx-oobe-customizations/customize.json"
SETTINGS = "/opt/nvidia/dgx-dashboard/settings.json"
DASHBOARD_URL = "http://localhost:11000"
# fwupdmgr's own stale-metadata warning threshold in 1.9 and 2.0.
MAX_METADATA_AGE = 30 * 24 * 60 * 60
DEVICE_ID = re.compile(r"[0-9a-f]{40}")
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+~-]{0,95}")
NAMES = {
    "com.nvidia.dgx.spark.socfw.firmware": "DGX Spark SoC firmware",
    "com.nvidia.dgx.spark.ec.firmware": "DGX Spark embedded controller",
    "com.nvidia.dgx.spark.usbpd2.firmware": "DGX Spark USB-C power delivery",
}
# Also published on modern LVFS catalogs. Show these in Dashboard for operator review.
REVIEW_NAMES = {
    "0eb9bda9-3010-493a-a6a8-b5e80eddf870": "DGX Spark trusted platform module",
    "1a2b3c4d-5e6f-7a8b-9cad-becfd1e2f304": "DGX Spark unfused embedded controller",
}
UEFI_NAMES = {name.casefold(): name for name in (
    "UEFI Device Firmware", "UEFI db", "UEFI dbx", "UEFI KEK", "UEFI PK",
    "UEFI Secure Boot", "UEFI Key Exchange Key", "System Firmware",
)}
PENDING = {1, 4, "pending", "needs-reboot"}
FAILED = {3, 5, "failed", "failed-transient"}


def _read(host, path):
    try:
        return host.read(path).strip(), "present"
    except FileNotFoundError:
        return "", "missing"
    except (OSError, UnicodeError):
        return "", "unknown"


def _object(text):
    try:
        value = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _platform(host):
    vendor = _read(host, DMI + "/sys_vendor")[0].casefold()
    product = _read(host, DMI + "/product_name")[0].replace("_", " ").casefold()
    family = _read(host, DMI + "/product_family")[0].replace("_", " ").casefold()
    text, status = _read(host, IDENTITY)
    identity = _object(text)
    company, model = identity.get("company"), identity.get("deviceType")
    vendor_match = vendor in {"nvidia", "nvidia corporation"}
    product_match = product in {"dgx spark", "nvidia dgx spark"}
    spark = product_match or family in {"dgx spark", "nvidia dgx spark"} or model == "DGX Spark"
    if vendor and not vendor_match and spark:
        return "oem", "other-system-manufacturer"
    if company == "NVIDIA" and model == "DGX Spark" and vendor_match and product_match:
        return "founders-edition", "nvidia-oobe-and-dmi"
    if status == "missing" and vendor_match and product_match:
        return "founders-edition", "nvidia-system-manufacturer-and-product"
    if isinstance(company, str) and company and company != "NVIDIA" and spark:
        return "oem", "other-oobe-manufacturer"
    if (vendor and not vendor_match and isinstance(company, str) and company and company != "NVIDIA"
            and isinstance(model, str) and model.strip()):
        return "oem", "partner-oobe-with-other-system-manufacturer"
    return "unknown", "unconfirmed-or-conflicting-model"


def _dashboard(host):
    text, status = _read(host, SETTINGS)
    if status == "missing":
        return "enabled"  # NVIDIA's documented default
    try:
        policy = json.loads(text)
        enabled = policy.get("update", {}).get("enabled", True)
    except (AttributeError, ValueError, RecursionError):
        return "unknown"
    return {True: "enabled", False: "disabled"}[enabled] if type(enabled) is bool else "unknown"


def _run(host, *argv):
    try:
        proc = host.run(*argv)
        return proc.returncode, proc.stdout or ""
    except FileNotFoundError:
        return 127, ""
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def _list(host, verb, key):
    code, text = _run(host, FWUPDMGR, *QUERY_FLAGS, verb)
    data = _object(text)
    error = data.get("Error")
    if (verb in ("get-devices", "get-history", "get-updates") and code == 2 and isinstance(error, dict)
            and error.get("Domain") == "FwupdError" and error.get("Code") == 9):
        return [], None
    rows = data.get(key)
    if code or not _rows(rows):
        return [], "missing" if code == 127 else "unknown"
    return rows, None


def _rows(value):
    return isinstance(value, list) and all(isinstance(x, dict) for x in value)


def _strings(value):
    if isinstance(value, list) and all(isinstance(x, str) for x in value):
        return set(value)
    return set()


def _safe_string(value, regex):
    return value if isinstance(value, str) and regex.fullmatch(value) else None


def _daemon_policy(host):
    code, text = _run(host, BUSCTL, "--system", "get-property", *FWUPD_BUS, "OnlyTrusted")
    return {"b true": True, "b false": False}.get(text.strip()) if code == 0 else None


def _power(host):
    # Read fwupd's existing power observation. GetReportMetadata does not upload a report.
    code, text = _run(host, BUSCTL, "--system", "--json=short", "call", *FWUPD_BUS,
                      "GetReportMetadata")
    response = _object(text)
    fields = response.get("data")
    state = (fields[0].get("PowerState") if code == 0 and response.get("type") == "a{ss}"
             and _rows(fields) and len(fields) == 1 else None)
    if state in ("ac", "ac-charging", "ac-fully-charged"):
        return "ac"
    if state in ("battery", "battery-empty", "battery-discharging"):
        return "battery"
    supply_reader = getattr(host, "power_supplies", None)
    if supply_reader is None:
        return "unknown"
    try:
        supplies = supply_reader()
    except OSError:
        return "unknown"
    online = False
    for supply in supplies:
        kind = _read(host, supply + "/type")[0]
        if kind == "Battery" and _read(host, supply + "/status")[0] == "Discharging":
            return "battery"
        system_pd = kind in ("USB_PD", "USB_PD_DRP") and _read(host, supply + "/scope")[0] == "System"
        if (kind == "Mains" or system_pd) and _read(host, supply + "/online")[0] == "1":
            online = True
    if online:
        return "ac"
    return "unknown"


def _provider(remotes, failure, now):
    if failure:
        return failure
    matches = [r for r in remotes if r.get("Id") == "lvfs"]
    if not matches:
        return "missing"
    if len(matches) != 1:
        return "unknown"
    remote = matches[0]
    if remote.get("Enabled") is False or remote.get("Enabled") == "false":
        return "disabled"
    if not stable_remote(remote):
        return "unknown"
    timestamp = remote.get("Mtime")
    if type(timestamp) is not int or not 0 < timestamp <= now:
        return "stale"
    return "ready" if now - timestamp < MAX_METADATA_AGE else "stale"


def _by_id(rows):
    indexed = {}
    for row in rows:
        device_id = _safe_string(row.get("DeviceId"), DEVICE_ID)
        if not device_id or device_id in indexed:
            raise ValueError("ambiguous device inventory")
        indexed[device_id] = row
    return indexed


def _latest_history(rows):
    # fwupd orders history from oldest to newest by the device modification time.
    latest = {}
    for row in rows:
        device_id = _safe_string(row.get("DeviceId"), DEVICE_ID)
        if not device_id or type(row.get("Modified", 0)) is not int:
            raise ValueError("unusable history")
        if row.get("Modified", 0) >= latest.get(device_id, {}).get("Modified", 0):
            latest[device_id] = row
    return latest


def _changed_between_queries(device, update):
    # get-updates returns the entire device again. If its safeguards or version
    # changed since get-devices, there is no single consistent selection to publish.
    for key in ("Version", "UpdateState", "UpdateError"):
        if device.get(key) != update.get(key):
            return True
    for key in ("Guid", "Flags", "Problems"):
        if _strings(device.get(key)) != _strings(update.get(key)):
            return True
    return False


def _component(row):
    guids = _strings(row.get("Guid"))
    matches = [name for name, guid in VENDOR_COMPONENTS.items() if guid in guids]
    return matches[0] if len(matches) == 1 else None


def _device_name(row, component):
    if component:
        return NAMES[component]
    for guid in _strings(row.get("Guid")):
        if guid in REVIEW_NAMES:
            return REVIEW_NAMES[guid]
    name = row.get("Name")
    if isinstance(name, str) and name.casefold() in UEFI_NAMES:
        return UEFI_NAMES[name.casefold()]
    if "org.uefi.capsule" in _strings(row.get("Protocols")):
        return "UEFI device firmware"
    return "Internal device" if "internal" in _strings(row.get("Flags")) else "Other device"


def _state(row):
    value = row.get("UpdateState")
    return value if type(value) in (int, str) else None


def _activation(flags, pending):
    if "needs-shutdown" in flags:
        return "power-cycle"
    if "needs-reboot" in flags or "only-offline" in flags:
        return "reboot"
    return "unknown" if pending else "none"


def _guidance(item, row, release):
    # Emit actions and prerequisites from the factory flags. Custom messages can contain
    # URLs, HTML and host-specific values; direct the operator to the original message.
    flags = _strings(row.get("Flags"))
    messages = []
    if item["requires_ac"]:
        messages.append("Keep stable AC power connected during the update.")
    if item["activation"] == "power-cycle":
        messages.append("After staging, follow the manufacturer's shutdown and power-on procedure.")
    elif item["activation"] == "reboot":
        messages.append("After staging, schedule a reboot to activate the update.")
    if "affects-fde" in flags:
        messages.append("Have the disk recovery key available and review the encryption warning in DGX Dashboard.")
    if row.get("UpdateMessage") or release.get("UpdateMessage") or release.get("DetachCaption"):
        messages.append("Read the manufacturer's device-specific instructions in DGX Dashboard before updating.")
    elif not item["component_id"]:
        messages.append("Review this component in DGX Dashboard or with its manufacturer.")
    return " ".join(messages)


def _urgency(value):
    names = ("unknown", "low", "medium", "high", "critical")
    if type(value) is int and 0 <= value < len(names):
        return names[value]
    return value if isinstance(value, str) and value in names else "unknown"


def _stable_release(release, component):
    return (component is not None and release.get("AppstreamId") == component
            and release.get("RemoteId") == "lvfs"
            and release.get("Vendor") == "NVIDIA"
            and release.get("Branch") in (None, "default", "stable")
            and "trusted-metadata" in _strings(release.get("Flags")))


def _device(row, upgrade, history, catalog_ready, history_ok):
    flags = _strings(row.get("Flags"))
    problems = row.get("Problems", [])
    hist_flags = _strings(history.get("Flags"))
    component = _component(row)
    installed = _safe_string(row.get("Version"), VERSION)
    history_state = _state(history)
    live_state = _state(row)
    pending = (live_state in PENDING or history_state in PENDING
               or "needs-activation" in flags or "update-pending" in _strings(problems))
    item = dict(id=row["DeviceId"], name=_device_name(row, component),
                component_id=component, remote_id=None, checksums=[], installed=installed,
                target=None, state="unknown", eligible=False, automatic=False,
                requires_ac="require-ac" in flags, guidance="", urgency="unknown",
                activation=_activation(flags | (hist_flags if pending else set()), pending),
                reasons=[])
    why = item["reasons"]
    if pending:
        item["state"] = "staged"
        hist_releases = history.get("Releases")
        staged_release = hist_releases[0] if _rows(hist_releases) and len(hist_releases) == 1 else {}
        item["target"] = _safe_string(staged_release.get("Version"), VERSION)
        item["guidance"] = _guidance(item, row, staged_release)
        why.append("activation-required")
        return item
    if not catalog_ready or not history_ok:
        why.append("incomplete-provider-observation")
        return item
    if live_state in FAILED or history_state in FAILED or row.get("UpdateError"):
        why.append("previous-update-failed")
        return item
    offers = upgrade.get("Releases", []) if upgrade else []
    if not _rows(offers) or (upgrade and upgrade.get("Version") != installed):
        why.append("inconsistent-update-inventory")
        return item
    if offers:
        item["urgency"] = _urgency(offers[0].get("Urgency"))
        item["guidance"] = _guidance(item, row, offers[0])
    if not component:
        item["state"] = "unsupported"
        if offers:
            item["target"] = _safe_string(offers[0].get("Version"), VERSION)
            item["state"] = "available"
        why.append("outside-spark-component-catalog")
        return item
    releases = row.get("Releases", [])
    if not _rows(releases) or not installed or "supported" not in flags:
        why.append("installed-release-unconfirmed")
        return item
    if not offers:
        matching = [r for r in releases if _stable_release(r, component)]
        if any("is-upgrade" in _strings(r.get("Flags")) for r in matching):
            why.append("newer-release-withheld-by-fwupd")
        elif (any(r.get("Version") == installed for r in matching) and not problems
              and live_state in (None, 0, 2, "unknown", "success")):
            item["state"] = "current"
        else:
            why.append("installed-release-unconfirmed")
        return item

    # get-updates orders candidates by fwupd's version-format-aware comparator.
    # Never fall back to a different or older offer when the selected one fails checks.
    release = offers[0]
    target = _safe_string(release.get("Version"), VERSION)
    item["target"] = target
    item["state"] = "available"
    release_flags = _strings(release.get("Flags"))
    checksums = sorted(x.lower() for x in _strings(release.get("Checksum"))
                       if CHECKSUM.fullmatch(x.lower()))
    if not _stable_release(release, component):
        why.append("manufacturer-or-source-unconfirmed")
    else:
        item["remote_id"] = "lvfs"
        item["checksums"] = checksums
    if (not target or target == installed or not checksums or "is-upgrade" not in release_flags
            or release_flags & RELEASE_BLOCKED):
        why.append("unapproved-or-unpinned-release")
    if (not REQUIRED_DEVICE_FLAGS <= flags
            or flags & DEVICE_BLOCKED or problems or row.get("UpdateMessage")
            or release.get("UpdateMessage") or release.get("DetachCaption")):
        why.append("device-requires-dashboard-review")
    item["eligible"] = not why
    item["automatic"] = item["eligible"] and "only-explicit-updates" not in flags
    if item["eligible"] and not item["automatic"]:
        why.append("explicit-device-selection-required")
    return item


def discover(host, *, now=None):
    """Return an allowlisted report using only local, read-only factory interfaces.

    host.run(*argv) returns a text CompletedProcess. Optional host.power_supplies()
    lists sysfs supply paths for fallback power evidence. host.read(path) reads UTF-8
    or raises OSError. Callers must distinguish a missing Dashboard policy from
    read failure. now optionally supplies Unix seconds for a deterministic test.
    """
    platform, evidence = _platform(host)
    dashboard = _dashboard(host)
    report = dict(platform=platform, platform_evidence=evidence, dashboard=dashboard,
                  dashboard_url=DASHBOARD_URL, only_trusted=None, provider="unknown",
                  power="unknown", state="unknown", reasons=[], devices=[])
    reasons = report["reasons"]
    if platform != "founders-edition":
        report["state"] = "unsupported" if platform == "oem" else "unknown"
        reasons.append("consult-system-manufacturer" if platform == "oem" else "platform-unconfirmed")
        return report
    code, load_state = _run(host, "/usr/bin/systemctl", "show", "--property=LoadState",
                            "--value", "fwupd.service")
    if code == 0 and load_state.strip() in {"masked", "not-found"}:
        report["provider"] = "disabled" if load_state.strip() == "masked" else "missing"
        reasons.append("factory-fwupd-" + report["provider"])
        return report
    remotes, error = _list(host, "get-remotes", "Remotes")
    provider = _provider(remotes, error, time.time() if now is None else now)
    report["provider"] = provider
    if provider != "ready":
        reasons.append("stable-lvfs-" + provider)
    if error == "missing":
        return report
    only_trusted, power = _daemon_policy(host), _power(host)
    report.update(only_trusted=only_trusted, power=power)
    if only_trusted is not True:
        reasons.append("factory-payload-signature-policy-unconfirmed")
    if power != "ac":
        reasons.append("ac-power-unconfirmed")
    if dashboard != "enabled":
        reasons.append("dashboard-policy-" + dashboard)
    devices, dev_error = _list(host, "get-devices", "Devices")
    updates, up_error = _list(host, "get-updates", "Devices")
    history, hist_error = _list(host, "get-history", "Devices")
    if dev_error or up_error or hist_error:
        reasons.append("incomplete-fwupd-inventory")
    try:
        live, upgrades, previous = _by_id(devices), _by_id(updates), _latest_history(history)
    except ValueError:
        reasons.append("ambiguous-fwupd-inventory")
        return report
    if any(device_id not in live or _changed_between_queries(live[device_id], update)
           for device_id, update in upgrades.items()):
        reasons.append("device-inventory-changed")
        return report
    for device_id, row in live.items():
        item = _device(row, upgrades.get(device_id), previous.get(device_id, {}),
                       provider == "ready" and not (dev_error or up_error), not hist_error)
        report["devices"].append(item)
    # An earlier staged write can outlive device disappearance or provider failure.
    absent_pending = any(_state(previous[key]) in PENDING for key in previous.keys() - live.keys())
    states = {d["state"] for d in report["devices"]}
    if absent_pending or "staged" in states:
        report["state"] = "staged"
        reasons.append("activation-pending")
    elif "available" in states:
        report["state"] = "available"
    elif "current" in states and "unknown" not in states:
        report["state"] = "current"
    elif not reasons:
        reasons.append("no-confirmed-spark-firmware-status")
    if reasons:
        for item in report["devices"]:
            item["eligible"] = item["automatic"] = False
    return report
