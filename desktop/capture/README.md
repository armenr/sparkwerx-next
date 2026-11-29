# Verify saved Sunshine capture

Give the verifier a directory with `h264.video`, `hevc.video`, `av1.video` and a
corresponding `.json` receipt for each. The inputs are elementary H.264 Annex B,
HEVC Annex B and AV1 low-overhead OBU streams. The supported requested presets
are 2560×1440 at 120 Hz (`1440p120`), 3840×2160 at 60 Hz (`4k60`) and
3840×2160 at 120 Hz (`4k120`).

```sh
nix run .#sparkwerx-capture -- verify ./saved-capture --preset 4k120
```

A checkout can run `python3 -m desktop.capture.verify verify ./saved-capture --preset 4k120`
with FFmpeg and ffprobe on its path. The Nix executable supplies both tools.
The verifier reads the files locally and prints a single JSON report after
all three codecs pass.

FFprobe checks the exact codec, every decoded frame's dimensions, full byte
coverage by encoded packets, an initial keyframe, and the association of
decoded frames with encoded packets in presentation order. FFmpeg separately
decodes the frames into 8×8 RGB samples. Each codec needs at least two
predominantly red frames, two predominantly green frames and three red/green
transitions. The count includes frames with a dominant red or green color.
The report describes decoded media and receipt fields. GPU backend,
capture-source provenance and timing require evidence from the producer.
`requestedFps` records the chosen preset.

## Legacy files

Add `--legacy` when the same six filenames were written by the older offline
Sunshine diagnostic. Its sidecars use the exact keys `codec`, `frames`,
`bytes`, `capture_timestamps`, `width`, `height` and `requested_fps`. The
verifier checks these counts and independently derives packet boundaries and
ordering from the streams. The original automatic hardware test removed its
video files after decoding. Replay requires the original video bytes and
sidecars for all three codecs.

## Packet receipt version 1

Each JSON sidecar is a single object with these fields.

| Field | Value |
| --- | --- |
| `schemaVersion` | Integer `1` |
| `sunshineVersion` | Producer-reported `"2026.914.233613"` |
| `codec` | `"h264"`, `"hevc"` or `"av1"`, matching the filename |
| `width`, `height`, `requestedFps` | Integers matching the requested preset |
| `byteCount` | Exact byte length of the companion elementary stream, at most 32 MiB |
| `sha256` | Lowercase SHA-256 hex digest of those bytes |
| `packets` | 20–1024 encoder packets in the order written to the stream |

Each packet row has four fields.

| Field | Value |
| --- | --- |
| `frameIndex` | Nonnegative integer supplied by the encoder, strictly increasing |
| `size` | Positive integer byte count of the written packet, including any payload replacements |
| `captureNs` | Nonnegative monotonic-clock nanoseconds, or `null` when unavailable |
| `keyFrame` | Boolean. The first packet must be a keyframe |

Write the packet payloads consecutively and calculate the digest from the
final video bytes. The complete packet lengths must cover the stream. Available
capture timestamps must be nondecreasing and include at least three distinct
values. FFprobe independently checks the packet boundaries and keyframe flags
against the receipt. This format defines input for a separately qualified
producer. This package runs only the saved-media verifier.
