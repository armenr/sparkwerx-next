"""Render allowlisted event names and numeric measurements from root-private evidence."""

import datetime
import json
import math
import os
import re
import stat
import statistics

RECORD = re.compile(r"^\[([0-9T :.\-]+)\]: (Debug|Info|Warning|Error|Fatal): (.*)$")
EVENTS = {
    "CLIENT CONNECTED": "client_connected",
    "CLIENT DISCONNECTED": "client_disconnected",
    "Start capturing Video": "video_capture_started",
    "Waiting for video to end...": "waiting_for_video_end",
    "Waiting for control to end...": "waiting_for_control_end",
    "Resetting Input...": "resetting_input",
    "Session ended": "session_ended",
    "Starting async encoder teardown": "encoder_teardown_started",
    "Async encoder teardown complete": "encoder_teardown_finished",
}
LATENCY = re.compile(
    r"(Frame processing latency|Network: frame's overall network latency)"
    r" \(min/max/avg\): (\d{1,8}(?:\.\d{1,8})?)ms/(\d{1,8}(?:\.\d{1,8})?)ms/(\d{1,8}(?:\.\d{1,8})?)ms"
)


# Raw diagnostics can contain addresses, auth values, paths and arbitrary client text.
# Return only known event classes, elapsed times, and counters.
ISSUES = {
    "unrecognized configurable option": "configuration_rejected",
    "configuration error": "configuration_rejected",
    "permission denied": "access_denied",
    "drm": "drm",
    "encoder": "encoder",
    "nvenc": "encoder",
    "wayland": "wayland",
    "compositor": "compositor",
    "worker exited": "worker_exited",
    "firewall": "firewall",
    "network guard": "firewall",
    "tailscale": "tailscale",
    "timed out": "timeout",
}


def issue_type(message):
    text = message.casefold()
    return next((kind for marker, kind in ISSUES.items() if marker in text), "other")


def summarize(log):
    timeline, canvas = [], []
    diagnostics = {}
    origin = None
    warnings = errors = 0
    for line in log.splitlines():
        if len(line) > 8192:
            continue
        if line.startswith("SPARKWERX_CANVAS_METRICS "):
            try:
                sample = json.loads(line.split(" ", 1)[1])
                fps, commits, window = (sample[key] for key in ("submit_fps", "commits", "window_s"))
                if (
                    type(fps) in (int, float)
                    and type(commits) is int
                    and type(window) in (int, float)
                    and math.isfinite(window)
                    and 5 <= window <= 1800
                    and 0 < commits < 1800000
                    and 0 < fps <= 1000
                    and abs(commits / window - fps) <= 0.1
                ):
                    canvas.append(fps)
            except (KeyError, ValueError, TypeError, RecursionError):
                pass
            continue
        match = RECORD.fullmatch(line)
        if not match:
            continue
        try:
            when = datetime.datetime.fromisoformat(match[1])
        except ValueError:
            continue
        if origin is None:
            origin = when
        row = {"elapsed_s": (when - origin).total_seconds()}
        level, payload = match[2], match[3]
        warnings += level == "Warning"
        errors += level in ("Error", "Fatal")
        if level in ("Error", "Fatal", "Warning"):
            key = f"{level.lower()}_{issue_type(payload)}"
            item = diagnostics.setdefault(key, {"count": 0, "first_elapsed_s": row["elapsed_s"]})
            item["count"] += 1
            item["last_elapsed_s"] = row["elapsed_s"]
        if payload in EVENTS:
            timeline.append({**row, "event": EVENTS[payload]})
        latency = LATENCY.fullmatch(payload)
        if latency:
            low, high, mean = map(float, latency.groups()[1:])
            if 0 <= low <= mean <= high <= 60000:
                name = (
                    "host_processing_ms" if latency[1] == "Frame processing latency" else "host_send_path_ms"
                )
                timeline.append({**row, "event": name, "min": low, "mean": mean, "max": high})
    return {
        "events": timeline if len(timeline) <= 128 else timeline[:64] + timeline[-64:],
        "events_omitted": max(0, len(timeline) - 128),
        "diagnostics": diagnostics,
        "sunshine_warnings": warnings,
        "sunshine_errors": errors,
        "canvas_submit_fps": (
            {
                "windows": len(canvas),
                "min": min(canvas),
                "median": statistics.median(canvas),
                "max": max(canvas),
            }
            if canvas
            else None
        ),
    }


def tail(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("expected a private root-owned streaming log")
        limit = 16 * 1024 * 1024
        offset = max(0, info.st_size - limit)
        stream.seek(offset)
        data = stream.read(limit)
    return data.decode(errors="replace"), offset


def read(history, stamp=None):
    from .controller import STAMP, private_directory

    private_directory(history)
    if stamp is None:
        stamps = sorted(item.name for item in history.iterdir() if STAMP.fullmatch(item.name))
        if not stamps:
            raise ValueError("no saved streaming session")
        stamp = stamps[-1]
    if not STAMP.fullmatch(stamp):
        raise ValueError("expected a saved streaming session ID")
    snapshot = history / stamp
    private_directory(snapshot)
    session, session_offset = tail(snapshot / "session.log")
    guardian, guardian_offset = tail(snapshot / "guardian.log")
    supervisors = {}
    for name, log in (("guardian", guardian), ("worker", session)):
        failures = [issue_type(line) for line in log.splitlines() if line.startswith("Stream: ")]
        if failures:
            supervisors[name] = {kind: failures.count(kind) for kind in sorted(set(failures))}
    return {
        "snapshot": stamp,
        "cleanup_recorded": (snapshot / "finished.json").is_file(),
        "log_prefix_bytes_omitted": {"guardian": guardian_offset, "session": session_offset},
        "supervisor_errors": supervisors,
        **summarize(session),
    }
