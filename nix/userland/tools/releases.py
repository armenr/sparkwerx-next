"""Compare ARM64 user applications with the publishers' stable releases."""

import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import sys
import subprocess
import tempfile
from urllib.request import Request, urlopen

RELEASES = Path(__file__).with_name("releases.json")
GITHUB = {
    "devbox": ("jetify-com/devbox", "", "devbox_{version}_linux_arm64.tar.gz"),
    "codex": ("openai/codex", "rust-v", "codex-package-aarch64-unknown-linux-musl.tar.gz"),
    "zed": ("zed-industries/zed", "v", "zed-linux-aarch64.tar.gz"),
}
LM_CHANNEL = "https://lmstudio.ai/download/latest/linux/arm64"


def sri(raw):
    return "sha256-" + base64.b64encode(raw).decode()


def parse_version(version):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9]+)?", version):
        raise ValueError(f"Unexpected stable version {version!r}")
    return tuple(map(int, re.split(r"[.-]", version)))


def github_pin(project, prefix, asset):
    url = f"https://api.github.com/repos/{project}/releases/latest"
    with urlopen(Request(url, headers={"User-Agent": "SparkWerx-release-review"}), timeout=30) as response:
        data = json.load(response)
    tag = data["tag_name"]
    version = tag.removeprefix(prefix)
    parse_version(version)
    if tag != prefix + version or data["draft"] or data["prerelease"]:
        raise ValueError(f"Unexpected release from {project}")
    name = asset.format(version=version)
    [item] = [entry for entry in data["assets"] if entry["name"] == name]
    expected_url = f"https://github.com/{project}/releases/download/{tag}/{name}"
    if item["browser_download_url"] != expected_url or not re.fullmatch(r"sha256:[0-9a-f]{64}", item["digest"]):
        raise ValueError(f"Unexpected asset metadata from {project}")
    return {"version": version, "release": data["html_url"], "url": expected_url,
            "hash": sri(bytes.fromhex(item["digest"].split(":")[1]))}


def studio_pin(old, hash_new):
    curl = ["curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https"]
    url = subprocess.check_output([*curl, "--head", "--max-time", "30", "--output", "/dev/null",
                                   "--write-out", "%{url_effective}", LM_CHANNEL], text=True)
    match = re.fullmatch(r"https://installers\.lmstudio\.ai/linux/arm64/([\d.]+-\d+)/LM-Studio-\1-arm64\.AppImage", url)
    if not match:
        raise ValueError("Unexpected LM Studio stable ARM64 redirect")
    version = match.group(1)
    if url == old["url"]:
        return old
    entry = {"version": version, "release": LM_CHANNEL, "url": url}
    if hash_new:
        digest = hashlib.sha256()
        with subprocess.Popen([*curl, "--max-time", "1800", url], stdout=subprocess.PIPE) as process:
            for block in iter(lambda: process.stdout.read(1024 * 1024), b""):
                digest.update(block)
            if process.wait():
                raise IOError("LM Studio download failed")
        entry["hash"] = sri(digest.digest())
    return entry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true", help="record candidate versions and verified artifact hashes")
    args = parser.parse_args()
    old = json.loads(RELEASES.read_text())
    pins = {name: github_pin(*spec) for name, spec in GITHUB.items()}
    pins["lmstudio"] = studio_pin(old["lmstudio"], args.update)
    for name, pin in pins.items():
        before, candidate = parse_version(old[name]["version"]), parse_version(pin["version"])
        if candidate < before or (before == candidate and old[name] != pin):
            raise ValueError(f"{name} release regressed or its published metadata changed in place.")
        print(f"{name}: {old[name]['version']} -> {pin['version']}")
    if pins == old:
        return 0
    if not args.update:
        return 2
    with tempfile.NamedTemporaryFile("w", dir=RELEASES.parent, delete=False) as handle:
        handle.write(json.dumps(pins, indent=2) + "\n")
    Path(handle.name).replace(RELEASES)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
