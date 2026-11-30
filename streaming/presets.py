"""Select ordinary Moonlight app tiles from the verified active seat."""

from dataclasses import replace
import json
from pathlib import Path
import re
import subprocess

from sessions import graphics
from sessions.graphics import require
from streaming import virtual
from streaming.storage import atomic


MODE = [2560, 1600, 60]
CONNECTOR = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,62}-[0-9]+")
ERRORS = (ValueError, OSError, subprocess.SubprocessError)


def connected_outputs(card=None, sysfs=Path("/sys/class/drm")):
    card = card or graphics.gpu()["card"]
    outputs = {}
    for node in sysfs.glob(card.name + "-*"):
        name = node.name.removeprefix(card.name + "-")
        try:
            if CONNECTOR.fullmatch(name) and (node / "status").read_text().strip() == "connected":
                outputs[name] = set((node / "modes").read_text().splitlines())
        except FileNotFoundError:
            # The connector can disappear between the kernel directory walk and its mode read.
            continue
    return outputs


def physical_outputs(layout, connected):
    return [name for name, row in layout.items() if row["enabled"] and row["mode"]
               and f'{row["mode"][0]}x{row["mode"][1]}' in connected.get(name, ())]


def unique_output(matches):
    return matches[0] if len(matches) == 1 else ""


def catalog(seat):
    entries = []
    if seat.physical_output:
        require(CONNECTOR.fullmatch(seat.physical_output), "invalid physical output name")
        entries.append({"name": "Desktop", "image-path": "desktop.png", "sparkwerx-output": seat.physical_output})
    if seat.virtual_output:
        require(virtual.NAME.fullmatch(seat.virtual_output), "invalid managed virtual output name")
        entries.append({"name": "MacBook Desktop", "sparkwerx-output": seat.virtual_output})
    require(entries, "no verified Moonlight desktop is available")
    return json.dumps({"env": {}, "apps": entries}).encode()


def select(seat, attempts):
    try:
        owner = virtual.compositor(seat)
    except virtual.UnsupportedDesktop:
        # A greeter or another desktop has its usual attached-only catalog.
        # Retire a prior login's output through its own verified endpoint.
        attempts.clear()
        if virtual.RECORD.exists():
            with virtual.locked():
                if virtual.RECORD.exists():
                    record = virtual.read()
                    require(not virtual.same_login(record, seat), "Umbriel compositor changed in the same login")
                    virtual.retire(record)
        return seat

    connected = connected_outputs()
    lock = virtual.run("/usr/bin/loginctl", "show-session", seat.session, "-p", "LockedHint", "--value")
    require(lock in ("yes", "no"), "the session lock state is unavailable")
    with virtual.locked():
        record = virtual.read() if virtual.RECORD.exists() else None
        if record and record["owner"] != owner:
            virtual.retire(record)
            record = None
        layout = virtual.outputs(owner)
        matches = physical_outputs(layout, connected)
        physical = unique_output(matches)
        if lock == "yes":
            attempts.clear()
            require(physical, "no verified attached output on this locked desktop")
            return replace(seat, preset_catalog=True, physical_output=physical)
        if record and record["phase"] == "active":
            if record["name"] not in layout:
                # Nothing with the recorded name survives to adopt or destroy.
                virtual.save(dict(record, phase="suspended"))
            else:
                try:
                    require(record["mode"] == MODE, "existing virtual display uses another mode")
                    virtual.check_output(record, layout)
                except ValueError:
                    require(physical, "no verified Moonlight target in the current layout")
                    return replace(seat, preset_catalog=True, physical_output=physical)
                attempts.clear()
                return replace(seat, preset_catalog=True, physical_output=physical, virtual_output=record["name"])

    # A changed layout or explicit retry may make creation viable after a refusal.
    # Keep an attached tile usable without repeatedly creating an unusable monitor.
    require(matches, "no connected GB10 output matches the active desktop to extend")
    key = (seat, physical, json.dumps(virtual.output_configuration(layout), sort_keys=True))
    if attempts.get("last") != key:
        attempts["last"] = key
        try:
            virtual.activate(seat, *MODE)
        except ERRORS as error:
            print(f"MacBook Desktop unavailable: {error}", flush=True)
            # Re-read physical state after any attempted compositor mutation.
            physical = unique_output(physical_outputs(virtual.outputs(owner), connected_outputs()))
            require(physical, "attached output changed during preset preparation")
        else:
            with virtual.locked():
                record = virtual.read()
                require(record["owner"] == owner and record["phase"] == "active" and record["mode"] == MODE,
                        "virtual preset ownership changed")
                layout = virtual.outputs(owner)
                virtual.check_output(record, layout)
                attempts.clear()
                return replace(seat, preset_catalog=True, physical_output=unique_output(physical_outputs(layout, connected_outputs())),
                               virtual_output=record["name"])
    require(physical, "no unique verified physical or MacBook output is available")
    return replace(seat, preset_catalog=True, physical_output=physical)


def saved_path():
    return virtual.RECORD.with_name("preset-handoff.json")


def park():
    """Preserve the output even when the previous package's ExecStopPost calls suspend()."""
    with virtual.locked():
        saved = saved_path()
        record = virtual.read() if virtual.RECORD.exists() else None
        if saved.exists():
            original = json.loads(saved.read_text())
            require(record is None or dict(record, phase="active") == original, "virtual handoff receipt changed")
        elif record and record["phase"] == "active":
            if not virtual.owner_alive(record["owner"]):
                virtual.RECORD.unlink()
                return
            require(record["mode"] == MODE, "choose attached before adopting a virtual display with another mode")
            original = record
            atomic(saved, json.dumps(original).encode())
        else:
            return
        # Older controllers understand suspended. Their cleanup will leave this
        # existing monitor in place, and their observer will stop serving the login.
        virtual.save(dict(original, phase="suspended"))


def unpark():
    saved = saved_path()
    if saved.exists():
        with virtual.locked():
            original = json.loads(saved.read_text())
            record = virtual.read() if virtual.RECORD.exists() else None
            require(record is None or dict(record, phase="active") == original, "virtual handoff receipt changed")
            virtual.save(original)
            saved.unlink()
