"""Discover, schedule and verify vendor-supported DGX Spark firmware updates."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from .discovery import discover
from .host import Host, destination
from .updates import Updates


def render(report):
    observation = report.get("observation", report)
    lines = []
    if "platform" in observation:
        lines.append(f"Firmware {observation['state']}  |  {observation['platform']}  |  "
                     f"provider {observation['provider']}  |  power {observation['power']}")
        for device in observation["devices"]:
            target = f" → {device['target']}" if device["target"] else ""
            lines.append(f"{device['name']}  {device['installed'] or 'unknown'}{target}  [{device['state']}]")
            if device["target"] or device["state"] == "staged":
                path = "automatic eligible" if device.get("automatic") else (
                    "attended eligible" if device.get("eligible") else "review in manufacturer interface")
                lines.append(f"  {device['id']}  |  {path}  |  activation {device['activation']}")
                if device.get("reasons"):
                    lines.append("  " + ", ".join(device["reasons"]))
                if device.get("guidance"):
                    lines.append("  " + device["guidance"])
                if device.get("urgency") not in (None, "unknown"):
                    lines.append("  Urgency " + device["urgency"])
        if observation["reasons"]:
            lines.append("Check " + ", ".join(observation["reasons"]))
        if observation["platform"] == "founders-edition":
            lines.append("Open the factory DGX Dashboard locally at http://localhost:11000.")
        elif observation["platform"] == "oem":
            lines.append("Use the system manufacturer's firmware instructions.")
    if report.get("observed_at"):
        lines.append("Observed " + time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(report["observed_at"])))
    if report.get("refresh"):
        lines.append("Metadata refresh " + report["refresh"]["result"])
    if "scope" in report and report["scope"] is None:
        lines.append("Managed updates await verified fleet membership.")
    if report.get("grant"):
        g = report["grant"]
        lines.append(f"Scheduled {g['release']['target']} for {g['member_id']}.")
    if report.get("receipt"):
        r = report["receipt"]
        lines.append(f"Update {r['phase']}. {r['detail']}")
        if r.get("provider_error") and r["provider_error"] != r["detail"]:
            lines.append("Factory provider reported " + r["provider_error"])
    if report.get("deferred"):
        lines.append("Deferred. " + report["deferred"])
    if not lines:
        lines.append("No periodic firmware report yet. Run sparkwerx firmware check for current observations.")
    return "\n".join(lines)


def notify(host, watch=False):
    if os.geteuid() == 0:
        raise ValueError("desktop notifications run in the ordinary graphical session")
    try:
        from .package_paths import NOTIFY_SEND
    except ImportError:
        NOTIFY_SEND = "/usr/bin/notify-send"
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "sparkwerx" / "firmware-notice"
    while True:
        if watch:
            from .schedule import notification_enrolled
            if not notification_enrolled():
                return 0
        state = host.load()
        observation = state.get("observation", {})
        receipt = state.get("receipt", {})
        important = observation.get("state") in {"available", "unknown", "staged", "unsupported"} or bool(
            receipt or state.get("deferred") or state.get("refresh", {}).get("result") == "failed")
        if important:
            # Exclude check time so persistent or repeated timer events do not send duplicates.
            notice = {"state": observation.get("state"), "provider": observation.get("provider"),
                      "offers": sorted((d["id"], d["target"]) for d in observation.get("devices", []) if d["target"]),
                      "receipt": (receipt.get("token"), receipt.get("phase")), "deferred": state.get("deferred"),
                      "refresh_failed": state.get("refresh", {}).get("result") == "failed"}
            digest = hashlib.sha256(json.dumps(notice, sort_keys=True).encode()).hexdigest()
            previous = cache.read_text() if cache.exists() else ""
            if previous != digest:
                summary = receipt.get("detail") or state.get("deferred")
                if not summary and notice["refresh_failed"]:
                    summary = "The firmware metadata refresh failed. Check the factory firmware provider."
                if not summary:
                    summary = f"Firmware {notice['state']}. {len(notice['offers'])} offered or staged releases."
                try:
                    sent = subprocess.run([NOTIFY_SEND, "--app-name=SparkWerx", "--", "SparkWerx firmware",
                                           summary + " Open DGX Dashboard or run sparkwerx firmware status."],
                                          timeout=10, check=False).returncode == 0
                except (OSError, subprocess.SubprocessError):
                    sent = False
                if sent:
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    cache.write_text(digest)
                elif not watch:
                    return 1
        elif cache.exists():
            cache.unlink()
        if not watch:
            return 0
        time.sleep(60)


def main(argv=None, *, host=None, provider=None, inspect=discover):
    from . import schedule
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="verb", required=True)
    for verb, help_text in (
        ("check", "inspect factory firmware and cached metadata without changes"),
        ("status", "read the most recent scheduled or attended report"),
        ("refresh", "refresh trusted factory metadata and publish a new observation"),
        ("apply", "apply one offered device version after draining work"),
        ("reconcile", "recheck an interrupted or staged update and qualify the hardware"),
        ("tick", "run the installed local schedule"),
    ):
        sub = commands.add_parser(verb, help=help_text, allow_abbrev=False)
        sub.add_argument("--json", action="store_true", help="emit a machine-readable report")
        if verb == "apply":
            sub.add_argument("device")
            sub.add_argument("version")
            sub.add_argument("--peer", action="store_true", help="authorize this release for the paired sibling")
            sub.add_argument("--work-drained", action="store_true", required=True,
                             help="confirm work is saved, applications drained and the recovery route available")
        if verb == "status":
            sub.add_argument("--node", type=destination, metavar="USER@TAILSCALE-NAME")
        if verb == "reconcile":
            sub.add_argument("--power-cycled", action="store_true", help="confirm the required physical power cycle")
    notification = commands.add_parser("notify", help="show new firmware actions in the graphical session")
    notification.add_argument("--watch", action="store_true")
    schedule.add_arguments(commands)
    try:
        from lib import firmware_topology
    except ImportError:
        firmware_topology = None
    if firmware_topology is not None:
        firmware_topology.add_arguments(commands)
    args = parser.parse_args(argv)
    h = Host() if host is None else host
    try:
        if args.verb == "check":
            result = Updates(h, provider, inspect).check()
        elif args.verb == "status":
            result = h.remote(args.node, None) if args.node else h.load()
        elif args.verb == "schedule":
            print(json.dumps(schedule.dispatch(args), sort_keys=True))
            return 0
        elif args.verb == "access":
            return firmware_topology.dispatch(args, h)
        elif args.verb == "notify":
            return notify(h, args.watch)
        else:
            result = Updates(h, provider, inspect).process(
                args.verb, getattr(args, "device", None), getattr(args, "version", None),
                getattr(args, "peer", False), getattr(args, "power_cycled", False))
        print(json.dumps(result, sort_keys=True) if args.json else render(result))
        if args.verb == "refresh":
            return int(result.get("refresh", {}).get("result") == "failed")
        if args.verb == "apply":
            receipt = result.get("receipt", {})
            if args.peer and result.get("grant") and result["grant"]["token"] != receipt.get("token"):
                return 0
            return int(receipt.get("phase") in {"declined", "unknown", "applying"})
        if args.verb == "reconcile":
            return int(bool(result.get("receipt")) and result["receipt"]["phase"] not in {"verified", "declined"})
        return 0
    except (KeyError, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Firmware: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
