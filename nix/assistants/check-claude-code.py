"""Check or refresh Claude Code's native ARM64 pin from its signed stable feed."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.request import urlopen


BASE = "https://downloads.claude.ai/claude-code-releases"
KEY = "https://downloads.claude.ai/keys/claude-code.asc"
FINGERPRINT = "31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE"
PIN = Path(__file__).with_name("claude-code.json")


def fetch(url):
    with urlopen(url, timeout=30) as response:
        return response.read()


def stable_pin():
    version = fetch(BASE + "/stable").decode("ascii").strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Unexpected stable channel version")
    url = f"{BASE}/{version}/manifest.zst.json"
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        manifest = root / "manifest"
        signature = root / "manifest.sig"
        keyring = root / "release.gpg"
        manifest.write_bytes(fetch(url))
        signature.write_bytes(fetch(url + ".sig"))
        subprocess.run(["gpg", "--homedir", temp, "--batch", "--dearmor", "--output", keyring],
                       input=fetch(KEY), check=True)
        verified = subprocess.check_output(
            ["gpgv", "--homedir", temp, "--keyring", keyring, "--status-fd", "1", signature, manifest],
            text=True,
        )
        if not any(line.startswith("[GNUPG:] VALIDSIG ") and line.split()[-1] == FINGERPRINT
                   for line in verified.splitlines()):
            raise ValueError("The manifest was not signed by the documented Anthropic release key")
        data = json.loads(manifest.read_bytes())
    arm = data["platforms"]["linux-arm64"]
    if (data["version"] != version or arm["binary"] != "claude.zst"
            or not re.fullmatch(r"[a-f0-9]{64}", arm["checksum"]) or not int(arm["size"]) > 0):
        raise ValueError("Unexpected ARM64 release manifest")
    return {"version": version, "platforms": {"linux-arm64": {
        "binary": arm["binary"], "checksum": arm["checksum"], "size": arm["size"],
    }}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="record the verified stable pin")
    args = parser.parse_args()
    try:
        pin = stable_pin()
        if args.write:
            PIN.write_text(json.dumps(pin, indent=2) + "\n")
        elif pin != json.loads(PIN.read_text()):
            print(f"Pin differs from signed upstream stable {pin['version']}.")
            return 2
        print(f"Verified Anthropic's signed Claude Code {pin['version']} ARM64 stable manifest.")
        return 0
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Claude Code release check failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
