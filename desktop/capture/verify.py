"""Decode saved elementary video and verify the changing-frame capture receipt."""

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

DEMUXERS = {"h264": "h264", "hevc": "hevc", "av1": "obu"}
SOURCE_VERSION = "2026.914.233613"
MAX_VIDEO_BYTES = 32 * 1024 * 1024
MAX_RECEIPT_BYTES = 256 * 1024
MIN_PACKETS = 20
MAX_PACKETS = 1024
SIDE = 8
RGB_BYTES = 3 * SIDE**2


class VerificationError(ValueError):
    pass


@dataclass(frozen=True)
class Preset:
    width: int
    height: int
    fps: int


PRESETS = {
    "1440p120": Preset(2560, 1440, 120),
    "4k60": Preset(3840, 2160, 60),
    "4k120": Preset(3840, 2160, 120),
}


def require(condition, diagnostic):
    if not condition:
        raise VerificationError(diagnostic)


def unique_keys(pairs):
    fields = dict(pairs)
    require(len(fields) == len(pairs), "JSON has repeated fields")
    return fields


def read_member(directory, name, maximum):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    fd = os.open(name, flags, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(
            stat.S_ISREG(info.st_mode) and 0 < info.st_size <= maximum,
            "capture input must be a regular file inside its size limit",
        )
        data = stream.read(maximum + 1)
        require(len(data) == info.st_size, "capture input changed while reading")
    return data


def receipt(record, codec, preset, video):
    require(
        isinstance(record, dict)
        and record.keys()
        == {
            "schemaVersion",
            "sunshineVersion",
            "codec",
            "width",
            "height",
            "requestedFps",
            "byteCount",
            "sha256",
            "packets",
        },
        "unexpected capture receipt fields",
    )
    expected = {
        "schemaVersion": 1,
        "width": preset.width,
        "height": preset.height,
        "requestedFps": preset.fps,
        "byteCount": len(video),
    }
    require(
        all(
            type(record[key]) is int and record[key] == value
            for key, value in expected.items()
        )
        and record["sunshineVersion"] == SOURCE_VERSION
        and record["codec"] == codec,
        "capture receipt does not match the supported source, codec or preset",
    )
    require(
        record["sha256"] == hashlib.sha256(video).hexdigest(),
        "video differs from its capture receipt",
    )
    packets = record["packets"]
    require(
        isinstance(packets, list) and MIN_PACKETS <= len(packets) <= MAX_PACKETS,
        "capture receipt packet count is outside the permitted range",
    )
    boundaries = []
    offset = 0
    previous_frame = -1
    previous_capture = -1
    distinct_captures = 0
    for packet in packets:
        require(
            isinstance(packet, dict)
            and packet.keys() == {"frameIndex", "size", "captureNs", "keyFrame"},
            "unexpected capture packet fields",
        )
        index, length = packet["frameIndex"], packet["size"]
        captured, key = packet["captureNs"], packet["keyFrame"]
        require(
            type(index) is int
            and previous_frame < index <= 2**63 - 1
            and type(length) is int
            and 0 < length <= len(video) - offset
            and type(key) is bool
            and (offset > 0 or key),
            "capture packet sequence, size or initial keyframe is invalid",
        )
        if captured is not None:
            require(
                type(captured) is int
                and 0 <= captured <= 2**63 - 1
                and captured >= previous_capture,
                "capture timestamps are out of order",
            )
            distinct_captures += captured != previous_capture
            previous_capture = captured
        boundaries.append((offset, length, key))
        offset += length
        previous_frame = index
    require(
        offset == len(video) and distinct_captures >= 3,
        "capture receipt does not cover the video or enough captured timestamps",
    )
    return boundaries, distinct_captures


def legacy_receipt(record, codec, preset, video):
    """Read the exact sidecar emitted by the 2026.516.143833 diagnostic."""
    expected = {
        "width": preset.width,
        "height": preset.height,
        "requested_fps": preset.fps,
        "bytes": len(video),
    }
    require(
        isinstance(record, dict)
        and record.keys() == expected.keys() | {"codec", "frames", "capture_timestamps"}
        and record["codec"] == codec
        and all(
            type(record[key]) is int and record[key] == value
            for key, value in expected.items()
        ),
        "legacy sidecar does not match the codec, size or preset",
    )
    count, captures = record["frames"], record["capture_timestamps"]
    require(
        type(count) is int
        and MIN_PACKETS <= count <= MAX_PACKETS
        and type(captures) is int
        and 3 <= captures <= count,
        "legacy sidecar packet or capture count is outside the permitted range",
    )
    return count, captures


def common(codec, preset):
    # Allow room for decoder-coded sizes aligned above the visible geometry.
    pixel_limit = ((preset.width + 63) // 64 * 64) * ((preset.height + 63) // 64 * 64)
    return [
        "-v",
        "error",
        "-max_alloc",
        str(128 * 1024 * 1024),
        "-max_pixels",
        str(pixel_limit),
        "-threads",
        "2",
        "-err_detect",
        "explode",
        "-protocol_whitelist",
        "pipe",
        "-f",
        DEMUXERS[codec],
        "-i",
        "pipe:0",
    ]


def native(binary, args, video):
    result = subprocess.run(
        [binary, *args],
        input=video,
        capture_output=True,
        timeout=90,
        check=False,
    )
    require(
        result.returncode == 0 and not result.stderr.strip(),
        f"{Path(binary).name} reported a decode error",
    )
    return result.stdout


def probe_integer(value):
    if (
        isinstance(value, str)
        and value.isascii()
        and value.isdecimal()
        and len(value) <= 10
    ):
        return int(value)
    return value if type(value) is int else -1


def check_decoded_order(probe, codec, preset, count, video_bytes, expected=None):
    require(
        probe.get("streams")
        == [{"codec_name": codec, "width": preset.width, "height": preset.height}],
        "decoded video has unexpected codec or geometry",
    )
    records = probe.get("packets_and_frames", [])
    packets = [row for row in records if row.get("type") == "packet"]
    frames = [row for row in records if row.get("type") == "frame"]
    require(
        len(records) == 2 * count and len(packets) == len(frames) == count,
        "decoder did not observe the expected packet and frame counts",
    )
    offset = 0
    observed = []
    for packet, frame in zip(packets, frames):
        size = probe_integer(packet.get("size"))
        flags = packet.get("flags", "")
        key = flags.startswith("K")
        require(
            probe_integer(packet.get("pos")) == offset
            and 0 < size <= video_bytes - offset
            and (offset > 0 or key)
            and "D" not in flags
            and "C" not in flags,
            "decoded packet coverage, integrity or initial keyframe is invalid",
        )
        require(
            probe_integer(frame.get("pkt_pos")) == offset
            and probe_integer(frame.get("pkt_size")) == size
            and probe_integer(frame.get("key_frame")) == int(key),
            "decoded presentation order or keyframe flag disagrees with packets",
        )
        require(
            frame.get("width") == preset.width and frame.get("height") == preset.height,
            "decoded frame geometry changes inside the capture",
        )
        observed.append((offset, size, key))
        offset += size
    require(
        offset == video_bytes, "decoded packet coverage does not match the saved video"
    )
    require(
        expected is None or observed == expected,
        "decoded packet boundaries disagree with receipt",
    )


def changing_colors(samples, frame_count):
    require(
        len(samples) == frame_count * RGB_BYTES,
        "color decode did not produce the expected number of frames",
    )
    colors = []
    for index in range(0, len(samples), RGB_BYTES):
        block = samples[index : index + RGB_BYTES]
        red = green = 0
        for r, g, b in zip(block[::3], block[1::3], block[2::3]):
            red += r >= 180 and g <= 65 and b <= 65
            green += g >= 180 and r <= 65 and b <= 65
        if red >= SIDE**2 * 3 // 4:
            colors.append("red")
        elif green >= SIDE**2 * 3 // 4:
            colors.append("green")
    transitions = sum(left != right for left, right in zip(colors, colors[1:]))
    red, green = colors.count("red"), colors.count("green")
    require(
        red >= 2 and green >= 2 and transitions >= 3,
        "decoded video lacks repeated red and green frame changes",
    )
    return {"redFrames": red, "greenFrames": green, "colorTransitions": transitions}


def decode(ffmpeg, ffprobe, codec, preset, record, video, *, legacy=False):
    if legacy:
        count, captures = legacy_receipt(record, codec, preset, video)
        boundaries = None
    else:
        boundaries, captures = receipt(record, codec, preset, video)
        count = len(boundaries)
    probe = native(
        ffprobe,
        [
            *common(codec, preset),
            "-read_intervals",
            f"%+#{count + 1}",
            "-show_packets",
            "-show_frames",
            "-show_entries",
            (
                "stream=codec_name,width,height:packet=pos,size,flags:"
                "frame=width,height,pkt_pos,pkt_size,key_frame"
            ),
            "-of",
            "json",
        ],
        video,
    )
    check_decoded_order(json.loads(probe), codec, preset, count, len(video), boundaries)
    pixels = native(
        ffmpeg,
        [
            "-xerror",
            "-hwaccel",
            "none",
            *common(codec, preset),
            "-filter_threads",
            "1",
            "-vf",
            # Raw streams may lack time stamps; assign an output tick per
            # frame in order after the independent packet/timing checks.
            f"scale={SIDE}:{SIDE}:flags=area,setpts=N/TB",
            "-fps_mode",
            "passthrough",
            "-map",
            "0:v:0",
            "-frames:v",
            str(count + 1),
            "-threads",
            "1",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        ],
        video,
    )
    return {
        "frames": count,
        "bytes": len(video),
        "receiptDistinctCaptureTimestamps": captures,
        **changing_colors(pixels, count),
    }


def verify(directory, preset, ffmpeg, ffprobe, *, legacy=False):
    results = {}
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        for codec in DEMUXERS:
            try:
                video = read_member(fd, f"{codec}.video", MAX_VIDEO_BYTES)
                record = json.loads(
                    read_member(fd, f"{codec}.json", MAX_RECEIPT_BYTES),
                    object_pairs_hook=unique_keys,
                )
                results[codec] = decode(
                    ffmpeg, ffprobe, codec, preset, record, video, legacy=legacy
                )
            except VerificationError as exc:
                raise VerificationError(f"{codec}: {exc}") from None
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                raise VerificationError(
                    f"{codec}: capture verification failed ({type(exc).__name__})"
                ) from None
    finally:
        os.close(fd)
    return {
        "schemaVersion": 1,
        "kind": "decoded-changing-frame-capture",
        "receiptFormat": "legacy-counts" if legacy else "packet-receipt-v1",
        "receiptSunshineVersion": None if legacy else SOURCE_VERSION,
        "width": preset.width,
        "height": preset.height,
        "requestedFps": preset.fps,
        "codecs": results,
    }


def main(argv=None, *, ffmpeg=None, ffprobe=None):
    parser = argparse.ArgumentParser(prog="sparkwerx-capture", description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    check = actions.add_parser(
        "verify", help="verify three saved captures and their packet receipts"
    )
    check.add_argument("directory", type=Path)
    check.add_argument("--preset", choices=PRESETS, required=True)
    check.add_argument(
        "--legacy",
        action="store_true",
        help="accept saved raw video and count sidecars from the legacy Sunshine diagnostic",
    )
    args = parser.parse_args(argv)
    try:
        ffmpeg = ffmpeg or shutil.which("ffmpeg")
        ffprobe = ffprobe or shutil.which("ffprobe")
        require(ffmpeg and ffprobe, "FFmpeg and ffprobe are required")
        result = verify(
            args.directory, PRESETS[args.preset], ffmpeg, ffprobe, legacy=args.legacy
        )
    except (OSError, VerificationError) as exc:
        diagnostic = (
            str(exc) if isinstance(exc, VerificationError) else type(exc).__name__
        )
        print(f"Capture verification failed. {diagnostic}", file=sys.stderr)
        return 1
    print(json.dumps({"preset": args.preset, **result}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
