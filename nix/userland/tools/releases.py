"""Compare the selected Devbox source and Go dependencies with the official stable release."""

import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.request import Request, urlopen

RELEASES = Path(__file__).with_name("releases.json")
PROJECT = "jetify-com/devbox"
UPSTREAM = f"https://github.com/{PROJECT}"


def fetch(url):
    return urlopen(Request(url, headers={"User-Agent": "SparkWerx-release-review"}), timeout=60)


def parse_version(version):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError(f"Unexpected Devbox release tag {version!r}")
    return tuple(map(int, version.split(".")))


def devbox_pin():
    with fetch(UPSTREAM + "/releases/latest") as response:
        release_url = response.geturl()
    version = release_url.removeprefix(UPSTREAM + "/releases/tag/")
    parse_version(version)
    # The 0.23.0 tag is annotated. Resolve its commit, not the tag object.
    tag = "refs/tags/" + version
    peeled = tag + "^{}"
    rows = subprocess.check_output(["git", "ls-remote", "--tags", UPSTREAM + ".git", tag, peeled],
                                   text=True, timeout=45).splitlines()
    refs = {name: revision for revision, name in (row.split() for row in rows)}
    revision = refs.get(peeled, refs.get(tag, ""))
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("The Devbox release did not resolve to an immutable commit.")
    url = f"https://codeload.github.com/{PROJECT}/tar.gz/{revision}"
    digest = hashlib.sha256()
    with fetch(url) as response:
        for block in iter(lambda: response.read(1024 * 1024), b""):
            digest.update(block)
    with fetch(f"https://raw.githubusercontent.com/{PROJECT}/{revision}/vendor-hash") as response:
        vendor = response.read().decode("ascii").strip()
    if not re.fullmatch(r"sha256-[A-Za-z0-9+/]{43}=", vendor):
        raise ValueError("The Devbox source does not declare a valid Go vendor hash.")
    return {"version": version, "release": release_url, "revision": revision, "url": url,
            "hash": "sha256-" + base64.b64encode(digest.digest()).decode("ascii"), "vendorHash": vendor}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true", help="record a new stable source and Go dependency pin")
    args = parser.parse_args()
    old = json.loads(RELEASES.read_text())["devbox"]
    pin = devbox_pin()
    before, candidate = parse_version(old["version"]), parse_version(pin["version"])
    if candidate < before or (before == candidate and old != pin):
        raise ValueError("Devbox release regressed or its source metadata changed in place.")
    print(f"Devbox {old['version']} -> {pin['version']}")
    if old == pin:
        return 0
    if not args.update:
        return 2
    with tempfile.NamedTemporaryFile("w", dir=RELEASES.parent, delete=False) as handle:
        handle.write(json.dumps({"devbox": pin}, indent=2) + "\n")
    Path(handle.name).replace(RELEASES)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
