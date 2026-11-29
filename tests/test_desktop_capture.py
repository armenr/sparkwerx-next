"""Verify offline media receipts against real CPU-produced H.264, HEVC, and AV1."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

try:
    from desktop.capture import verify
except ModuleNotFoundError:
    # The base Nix operator intentionally excludes the optional capture package.
    verify = None

ENCODERS = {
    "h264": ("libx264", ["-preset", "ultrafast", "-tune", "zerolatency"]),
    "hevc": (
        "libx265",
        ["-preset", "ultrafast", "-tune", "zerolatency", "-x265-params", "pools=2"],
    ),
    "av1": ("libsvtav1", ["-preset", "12", "-svtav1-params", "lp=2:pred-struct=1"]),
}
FFMPEG = os.getenv("SPARKWERX_TEST_FFMPEG") or shutil.which("ffmpeg")
FFPROBE = os.getenv("SPARKWERX_TEST_FFPROBE") or shutil.which("ffprobe")


@unittest.skipIf(verify is None, "optional capture module not installed")
class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.preset = verify.Preset(64, 64, 30)
        self.video = b"x" * 100
        self.record = {
            "schemaVersion": 1,
            "sunshineVersion": verify.SOURCE_VERSION,
            "codec": "h264",
            "width": 64,
            "height": 64,
            "requestedFps": 30,
            "byteCount": len(self.video),
            "sha256": hashlib.sha256(self.video).hexdigest(),
            "packets": [
                {
                    "frameIndex": i + 1,
                    "size": 5,
                    "captureNs": i * 1000,
                    "keyFrame": i == 0,
                }
                for i in range(20)
            ],
        }

    def test_receipt_requires_matching_source_codec_dimensions_and_content(self):
        boundaries, captures = verify.receipt(
            self.record, "h264", self.preset, self.video
        )
        self.assertEqual(boundaries[:2], [(0, 5, True), (5, 5, False)])
        self.assertEqual(captures, 20)
        for name, value in (
            ("schemaVersion", True),
            ("sunshineVersion", "2026.516.143833"),
            ("codec", "hevc"),
            ("width", 128),
            ("height", 128),
            ("requestedFps", 60),
            ("byteCount", 99),
            ("sha256", "0" * 64),
        ):
            with self.subTest(name=name), self.assertRaises(verify.VerificationError):
                verify.receipt(
                    {**self.record, name: value}, "h264", self.preset, self.video
                )

    def test_receipt_requires_ordered_complete_packets_and_captures(self):
        for index, name, value in (
            (2, "frameIndex", 1),
            (0, "keyFrame", False),
            (1, "keyFrame", 1),
            (19, "size", 4),
            (19, "size", 6),
            (2, "captureNs", 1),
        ):
            self.setUp()
            self.record["packets"][index][name] = value
            with self.subTest(name=name), self.assertRaises(verify.VerificationError):
                verify.receipt(self.record, "h264", self.preset, self.video)
        for packet in self.record["packets"]:
            packet["captureNs"] = 0
        with self.assertRaises(verify.VerificationError):
            verify.receipt(self.record, "h264", self.preset, self.video)

    def test_checks_every_decoded_frame_geometry_and_independent_packet_order(self):
        decoded = {
            "streams": [{"codec_name": "h264", "width": 64, "height": 64}],
            "packets_and_frames": [
                {"type": "packet", "pos": "0", "size": "5", "flags": "K__"},
                {"type": "packet", "pos": "5", "size": "5", "flags": "___"},
                {
                    "type": "frame",
                    "pkt_pos": "0",
                    "pkt_size": "5",
                    "key_frame": 1,
                    "width": 64,
                    "height": 64,
                },
                {
                    "type": "frame",
                    "pkt_pos": "5",
                    "pkt_size": "5",
                    "key_frame": 0,
                    "width": 64,
                    "height": 64,
                },
            ],
        }
        packets = [(0, 5, True), (5, 5, False)]
        verify.check_decoded_order(decoded, "h264", self.preset, 2, 10, packets)
        decoded["packets_and_frames"][3]["width"] = 32
        with self.assertRaisesRegex(verify.VerificationError, "geometry"):
            verify.check_decoded_order(decoded, "h264", self.preset, 2, 10, packets)
        decoded["packets_and_frames"][3]["width"] = 64
        decoded["packets_and_frames"][2:4] = reversed(
            decoded["packets_and_frames"][2:4]
        )
        with self.assertRaisesRegex(verify.VerificationError, "order"):
            verify.check_decoded_order(decoded, "h264", self.preset, 2, 10, packets)

    def test_requires_repeated_dominant_color_changes(self):
        red = bytes((235, 16, 16)) * (verify.SIDE**2)
        green = bytes((16, 235, 16)) * (verify.SIDE**2)
        black = bytes(verify.RGB_BYTES)
        valid = (red * 4 + black + green * 5) * 2
        self.assertEqual(
            verify.changing_colors(valid, 20),
            {"redFrames": 8, "greenFrames": 10, "colorTransitions": 3},
        )
        invalid = [
            red * 20,
            green * 20,
            black * 20,
            (black + red) * 10,
            red * 10 + green * 10,
            valid[:-1],
        ]
        for samples in invalid:
            with self.assertRaises(verify.VerificationError):
                verify.changing_colors(samples, 20)

    def test_refuses_symlinked_members_and_duplicate_json_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "other").write_text("generator evidence")
            (directory / "h264.video").symlink_to("other")
            with self.assertRaises(verify.VerificationError):
                verify.verify(directory, self.preset, "never", "never")
        with self.assertRaises(verify.VerificationError):
            json.loads(
                '{"codec":"h264","codec":"av1"}', object_pairs_hook=verify.unique_keys
            )


@unittest.skipIf(verify is None, "optional capture module not installed")
@unittest.skipUnless(
    FFMPEG and FFPROBE, "FFmpeg and ffprobe are needed for codec fixtures"
)
class DecodeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        commands = subprocess.check_output(
            [FFMPEG, "-hide_banner", "-encoders"], text=True
        )
        if missing := [
            family for family, _ in ENCODERS.values() if family not in commands
        ]:
            diagnostic = "fixture encoders unavailable: " + ", ".join(missing)
            if os.getenv("SPARKWERX_TEST_FFMPEG"):
                raise RuntimeError(diagnostic)
            raise unittest.SkipTest(diagnostic)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.preset = verify.Preset(64, 64, 120)

    def encode(self, codec, static=False):
        red = bytes((255, 0, 0)) * 4096
        green = bytes((0, 255, 0)) * 4096
        pixels = red * 32 if static else (red * 8 + green * 8) * 2
        encoder, flags = ENCODERS[codec]
        video = self.directory / f"{codec}.video"
        subprocess.run(
            [
                FFMPEG,
                "-y",
                "-v",
                "error",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-s",
                "64x64",
                "-r",
                str(self.preset.fps),
                "-i",
                "pipe:0",
                "-threads",
                "2",
                "-c:v",
                encoder,
                *flags,
                "-pix_fmt",
                "yuv420p",
                "-f",
                verify.DEMUXERS[codec],
                str(video),
            ],
            input=pixels,
            capture_output=True,
            check=True,
            timeout=20,
        )
        data = video.read_bytes()
        packet_info = subprocess.run(
            [
                FFPROBE,
                "-v",
                "error",
                "-f",
                verify.DEMUXERS[codec],
                "-i",
                str(video),
                "-show_packets",
                "-show_entries",
                "packet=size,flags",
                "-of",
                "json",
            ],
            capture_output=True,
            check=True,
            timeout=10,
        )
        packets = json.loads(packet_info.stdout)["packets"]
        record = {
            "schemaVersion": 1,
            "sunshineVersion": verify.SOURCE_VERSION,
            "codec": codec,
            "width": 64,
            "height": 64,
            "requestedFps": self.preset.fps,
            "byteCount": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "packets": [
                {
                    "frameIndex": i + 1,
                    "size": int(row["size"]),
                    "captureNs": i * 30000000,
                    "keyFrame": row["flags"].startswith("K"),
                }
                for i, row in enumerate(packets)
            ],
        }
        (self.directory / f"{codec}.json").write_text(json.dumps(record))
        return record

    def test_three_real_codecs_pass_and_a_static_codec_rejects_the_complete_capture(
        self,
    ):
        for codec in ENCODERS:
            self.encode(codec)
        result = verify.verify(self.directory, self.preset, FFMPEG, FFPROBE)
        self.assertEqual(set(result["codecs"]), set(ENCODERS))
        self.assertEqual(result["receiptSunshineVersion"], verify.SOURCE_VERSION)
        for stats in result["codecs"].values():
            self.assertEqual(stats["frames"], 32)
            self.assertEqual(stats["colorTransitions"], 3)
        self.encode("av1", static=True)
        with self.assertRaisesRegex(verify.VerificationError, "av1.*repeated"):
            verify.verify(self.directory, self.preset, FFMPEG, FFPROBE)

    def test_self_consistent_fabricated_packet_boundaries_fail_independent_decode(self):
        record = self.encode("h264")
        video = (self.directory / "h264.video").read_bytes()
        record["packets"][0]["size"] -= 1
        record["packets"][1]["size"] += 1
        verify.receipt(record, "h264", self.preset, video)
        with self.assertRaisesRegex(verify.VerificationError, "boundaries"):
            verify.decode(FFMPEG, FFPROBE, "h264", self.preset, record, video)

    def test_actual_legacy_sidecars_work_with_all_three_elementary_streams(self):
        def write_legacy(codec, record, count):
            legacy = {
                "codec": codec,
                "frames": count,
                "bytes": record["byteCount"],
                "capture_timestamps": 12,
                "width": 64,
                "height": 64,
                "requested_fps": self.preset.fps,
            }
            (self.directory / f"{codec}.json").write_text(json.dumps(legacy))

        for codec in ENCODERS:
            record = self.encode(codec)
            write_legacy(codec, record, 32)
        result = verify.verify(
            self.directory, self.preset, FFMPEG, FFPROBE, legacy=True
        )
        self.assertEqual(result["receiptFormat"], "legacy-counts")
        self.assertIsNone(result["receiptSunshineVersion"])
        self.assertEqual(set(result["codecs"]), set(ENCODERS))
        write_legacy("av1", record, 31)
        with self.assertRaisesRegex(verify.VerificationError, "av1.*counts"):
            verify.verify(self.directory, self.preset, FFMPEG, FFPROBE, legacy=True)


if __name__ == "__main__":
    unittest.main()
