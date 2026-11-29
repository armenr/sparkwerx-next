"""Print reviewable release pins from both vendors' authenticated ARM64 APT indexes."""

import datetime
import hashlib
import json
import re
import subprocess
import tempfile
from email.parser import Parser
from email.utils import parsedate_to_datetime
from pathlib import Path


OPENAI = "https://persistent.oaistatic.com/codex-app-prod/linux"
ANTHROPIC = "https://downloads.claude.ai/claude-desktop"
FEEDS = {
    "chatgpt": (
        f"{OPENAI}/deb",
        f"{OPENAI}/arch/26.1120.50957/repository-signing-key.gpg",
        "3BFA0E4AE8B8CC16A2D9BA684A3B4A566C4660E4",
    ),
    "claude-desktop": (
        f"{ANTHROPIC}/apt/stable",
        f"{ANTHROPIC}/key.asc",
        "31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE",
    ),
}
INDEX = "main/binary-arm64/Packages"


def fetch(url):
    return subprocess.check_output(["curl", "--proto", "=https", "-fsSL", "--max-time", "45", url])


def select(name, base, release, index):
    fields = Parser().parsestr(release)
    if fields["Suite"] != "stable":
        raise ValueError("unexpected release suite")
    if fields["Valid-Until"]:
        if parsedate_to_datetime(fields["Valid-Until"]) < datetime.datetime.now(datetime.timezone.utc):
            raise ValueError("expired release")
    digest = hashlib.sha256(index).hexdigest()
    rows = [line.split() for line in fields["SHA256"].splitlines() if line.strip()]
    if [row for row in rows if row[-1] == INDEX] != [[digest, str(len(index)), INDEX]]:
        raise ValueError("index differs from signed release")
    versions = {}
    for paragraph in index.decode().strip().split("\n\n"):
        package = Parser().parsestr(paragraph)
        if package["Package"] != name or package["Architecture"] != "arm64":
            continue
        version = package["Version"]
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
            raise ValueError("review changed upstream version format")
        path = f"pool/main/{name[0]}/{name}/{name}_{version}_arm64.deb"
        if package["Filename"] != path or not re.fullmatch(r"[0-9a-f]{64}", package["SHA256"]):
            raise ValueError("invalid package record")
        key = tuple(map(int, version.split(".")))
        if key in versions:
            raise ValueError("duplicate version in vendor index")
        versions[key] = {"version": version, "url": f"{base}/{path}", "sha256": package["SHA256"]}
    if not versions:
        raise ValueError(f"no ARM64 release for {name}")
    return versions[max(versions)]


def check(name, base, key_url, fingerprint):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        key = root / "key.gpg"
        subprocess.run(
            ["gpg", "--homedir", tmp, "--batch", "--dearmor", "--output", key],
            input=fetch(key_url),
            check=True,
        )
        signed = root / "InRelease"
        signed.write_bytes(fetch(f"{base}/dists/stable/InRelease"))
        release = root / "Release"
        status = subprocess.check_output(
            ["gpgv", "--homedir", tmp, "--keyring", key, "--status-fd", "1", "--output", release, signed],
            text=True,
        )
        signers = [line.split()[-1] for line in status.splitlines() if line.startswith("[GNUPG:] VALIDSIG ")]
        if signers != [fingerprint]:
            raise ValueError("unexpected release signing key")
        return select(name, base, release.read_text(), fetch(f"{base}/dists/stable/{INDEX}"))


if __name__ == "__main__":
    print(json.dumps({name: check(name, *source) for name, source in FEEDS.items()}, indent=2))
