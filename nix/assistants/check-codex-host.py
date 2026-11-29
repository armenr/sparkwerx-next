"""Exercise the installed code-mode host using the upstream UI isolate protocol."""

import json
import struct
import subprocess
import sys
from pathlib import Path


def read_frame(stream):
    length_bytes = stream.read(4)
    if len(length_bytes) != 4:
        raise EOFError("Code-mode host exited before the next frame")
    length = struct.unpack("<I", length_bytes)[0]
    if length > 1024 * 1024:
        raise ValueError(f"Unexpected code-mode frame size {length}")
    payload = stream.read(length)
    if len(payload) != length:
        raise EOFError("Code-mode host returned a partial frame")
    return payload


def main(program):
    process = subprocess.Popen(
        [program, "--codex-ui-plugin-process"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        cwd=program.parent,
        env={},
    )
    with process:
        try:
            if read_frame(process.stdout) != b"codex-ui-plugin-process/3":
                raise ValueError("Unexpected code-mode host handshake")
            requests = [
                (
                    {"type": "initialize", "source": "export default () => String(6 * 7);"},
                    {"type": "initialized"},
                ),
                (
                    {"type": "dispatch", "id": 0, "export": "default", "returnMode": "sync"},
                    {"type": "reply", "id": 0, "value": "42"},
                ),
                ({"type": "close"}, {"type": "closed"}),
            ]
            for request, expected in requests:
                payload = json.dumps({"instance": 1, "message": request}).encode()
                process.stdin.write(struct.pack("<I", len(payload)) + payload)
                process.stdin.flush()
                reply = json.loads(read_frame(process.stdout))
                if reply != {"instance": 1, "message": expected}:
                    raise ValueError(f"Unexpected reply to {request['type']}: {reply!r}")
        finally:
            # Closing an isolate leaves the helper ready for another one.
            # Its owning supervisor terminates it at the end of its lifetime.
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
