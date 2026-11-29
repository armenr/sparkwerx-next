"""Run on an empty disposable systemd container as root with a built Nix output."""

import argparse
import ctypes
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--wait-for-tick", action="store_true",
                        help="Make systemd catch up a missed five-minute check in this isolated container")
    args = parser.parse_args()
    package = args.package.resolve(strict=True)
    cli = package / "bin/sparkwerx-firmware"
    if os.geteuid() != 0 or subprocess.run(["systemd-detect-virt", "--container", "--quiet"]).returncode:
        parser.error("requires a disposable root-owned systemd container")
    pin = Path("/nix/var/nix/gcroots/sparkwerx-firmware")
    desktop = Path("/etc/xdg/autostart/sparkwerx-firmware.desktop")
    if (os.path.lexists(pin) or os.path.lexists(desktop) or Path("/usr/bin/fwupdmgr").exists()
            or Path("/etc/sparkwerx-firmware/schedule.json").exists()):
        parser.error("requires an empty fixture without firmware provider or existing enrollment")
    now = dt.datetime.now(dt.timezone.utc)
    # Exercise the auto timer outside its update window, even across midnight.
    window = "-".join((now + dt.timedelta(hours=h)).strftime("%H:%M") for h in (2, 3))
    for mode, options in (("check", []), ("auto", ["--auto-window", window])):
        timer = f"sparkwerx-firmware-{mode}.timer"
        stamp = Path("/var/lib/systemd/timers") / ("stamp-" + timer)
        if args.wait_for_tick and mode == "auto":
            # Persistent=true dispatches the first missed check without changing the guest clock.
            stamp.parent.mkdir(parents=True, exist_ok=True)
            stamp.touch()
            missed = time.time() - 900
            os.utime(stamp, (missed, missed))
        started_at = time.time_ns()
        run(cli, "schedule", "plan", *options)
        assert not os.path.lexists(pin)
        run(cli, "schedule", "enable", *options)
        try:
            assert run("systemctl", "is-enabled", timer) == "enabled"
            assert run("systemctl", "is-active", timer) == "active"
            assert json.loads(run(cli, "schedule", "status"))["current"]
            if mode == "check":
                # Load an older copy with identical bytes, then restore the exact owned link.
                # systemd now reports a genuinely stale fragment while the timer remains active.
                unit = Path("/etc/systemd/system/sparkwerx-firmware.service")
                target = unit.readlink()
                with tempfile.TemporaryDirectory(dir=unit.parent) as tmp:
                    old = Path(tmp) / unit.name
                    old.write_bytes(target.read_bytes())
                    os.utime(old, (0, 0))
                    old.replace(unit)
                    try:
                        run("systemctl", "daemon-reload")
                    finally:
                        link = Path(tmp) / "restore"
                        link.symlink_to(target)
                        link.replace(unit)
                status = json.loads(run(cli, "schedule", "status"))
                assert status["active"] and not status["current"]
                assert status["units"]["service"] == {"loaded": True, "need_daemon_reload": True}
                assert json.loads(run(cli, "schedule", "plan"))["change"] == "enable"
                assert json.loads(run(cli, "schedule", "enable"))["current"]
                assert json.loads(run(cli, "schedule", "plan"))["change"] == "none"
            assert pin.readlink() == package
            assert str(pin) in run("nix-store", "--gc", "--print-roots")
            run("systemd-analyze", "verify", "--man=no", "--generators=no",
                str(package / "lib/systemd/system" / timer),
                str(package / "lib/systemd/system/sparkwerx-firmware.service"))
            # Parse the actual desktop file using the system GIO desktop entry reader.
            gio = ctypes.CDLL("libgio-2.0.so.0")
            gio.g_desktop_app_info_new_from_filename.argtypes = [ctypes.c_char_p]
            gio.g_desktop_app_info_new_from_filename.restype = ctypes.c_void_p
            gio.g_app_info_get_commandline.argtypes = [ctypes.c_void_p]
            gio.g_app_info_get_commandline.restype = ctypes.c_char_p
            app = gio.g_desktop_app_info_new_from_filename(os.fsencode(desktop))
            assert app and gio.g_app_info_get_commandline(app).decode() == f"{cli} notify --watch"
            if args.wait_for_tick and mode == "auto":
                end = time.monotonic() + 330
                while stamp.stat().st_mtime_ns < started_at:
                    if time.monotonic() >= end:
                        raise RuntimeError("systemd did not dispatch its auto timer")
                    time.sleep(1)
                # Type=oneshot, so completion includes all of ExecStart.
                while run("systemctl", "show", "sparkwerx-firmware.service",
                          "--property=ActiveState", "--value") == "activating":
                    if time.monotonic() >= end:
                        raise RuntimeError("the scheduled fixture check is still running")
                    time.sleep(1)
                assert run("systemctl", "show", "sparkwerx-firmware.service",
                           "--property=Result", "--value") == "success"
        finally:
            run(cli, "schedule", "disable")
        assert not os.path.lexists(pin) and not os.path.lexists(desktop)
        assert run("systemctl", "show", timer, "--property=LoadState", "--value") == "not-found"
        print(mode, "timer enrollment and removal passed", flush=True)


if __name__ == "__main__":
    main()
