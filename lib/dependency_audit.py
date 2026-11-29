"""Compare selected release inputs with their upstream channels without changing pins."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
SEMVER_TAG = r"v?(?P<version>[0-9]+\.[0-9]+\.[0-9]+)"
SHA = re.compile(r"[0-9a-f]{40}")


def fetch_json(url):
    request = Request(url, headers={"User-Agent": "SparkWerx-release-audit", "Accept": "application/json"})
    with urlopen(request, timeout=15) as response:
        return json.load(response)


def fetch_github_cli(url):
    prefix = "https://api.github.com/repos/"
    if not url.startswith(prefix):
        raise ValueError("The authenticated metadata reader accepts GitHub repository endpoints only.")
    endpoint = "repos/" + url.removeprefix(prefix)
    result = subprocess.run(["gh", "api", "--hostname", "github.com", "--method", "GET", endpoint],
                            capture_output=True, text=True, timeout=30,
                            env={**os.environ, "GH_PROMPT_DISABLED": "1"})
    if result.returncode:
        raise ValueError("GitHub CLI could not read the upstream metadata. Check gh auth status.")
    return json.loads(result.stdout)


def manifest_value(manifest, key):
    for part in key.split("."):
        manifest = manifest[part]
    return manifest


def selected_sources(root):
    # The installed operator retains its exact source, including the package recipes.
    packaged = root / "release-source"
    if packaged.is_symlink():
        root = packaged.resolve(strict=True)
    registry = json.loads((root / "nix/audit-sources.json").read_text())
    for spec in registry:
        source = dict(spec, root=root, revision=None)
        content = (root / spec["manifest"]).read_text()
        if "nixVersionAssertion" in spec:
            attr = re.escape(spec["nixVersionAssertion"])
            pins = re.findall(rf'^assert {attr}\.version == "([0-9.]+)";$', content, re.MULTILINE)
            if len(pins) != 1:
                raise ValueError(f"Expected one {spec['name']} version assertion")
            source["pin"] = pins[0]
        elif spec["kind"] == "session":
            component = json.loads(content)[spec["component"]]
            kind = {"stable-release": "release", "stable-tag": "tags",
                    "untagged-development": "untagged"}[component["channel"]]
            pin = component["revision"] if kind == "untagged" else component["version"]
            repo = component["repository"]
            source.update(kind=kind, pin=pin, revision=component["revision"], repo=repo,
                          source=f"https://github.com/{repo}/" + ("releases" if kind == "release" else "tags"),
                          tagPattern=SEMVER_TAG)
        else:
            manifest = json.loads(content)
            source["pin"] = manifest_value(manifest, spec["versionKey"])
            if "revisionKey" in spec:
                source["revision"] = manifest_value(manifest, spec["revisionKey"])
            if "artifactKey" in spec:
                source["artifact"] = manifest_value(manifest, spec["artifactKey"])
        yield source
    lock = json.loads((root / "flake.lock").read_text())
    nodes = lock["nodes"]
    inputs = nodes[lock["root"]]["inputs"]
    selections = dict(inputs)
    if isinstance(inputs.get("system-manager"), str):
        # The opt-in canary retains upstream's own Nixpkgs compatibility lock.
        selections["system-manager/nixpkgs"] = nodes[inputs["system-manager"]]["inputs"]["nixpkgs"]
    for name, key in sorted(selections.items()):
        if not isinstance(key, str):
            continue
        node = nodes[key]
        locked, original = node["locked"], node["original"]
        ref = original.get("ref")
        if locked.get("type") != "github":
            continue
        repo = f'{locked["owner"]}/{locked["repo"]}'
        kind = "ref" if ref else "fixed"
        if name == "system-manager" and ref:
            kind = "system-manager"
        if name == "home-manager" and not ref:
            # The fixed compatible commit can predate the matching release branch.
            channel = nodes[inputs["nixpkgs"]]["original"].get("ref", "")
            match = re.fullmatch(r"nixos-(\d{2}\.\d{2})", channel)
            if match:
                kind, ref = "home-manager", "release-" + match[1]
        yield {"name": name, "kind": kind, "repo": repo, "ref": ref, "pin": locked["rev"],
               "revision": locked["rev"], "source": f"https://github.com/{repo}"}


def numeric_version(value):
    if not re.fullmatch(r"\d+(?:\.\d+){1,3}", value):
        raise ValueError("unrecognized release version")
    return tuple(int(part) for part in value.split("."))


def compare(row, upstream):
    a, b = numeric_version(row["pin"]), numeric_version(upstream)
    row.update(upstream=upstream, status="UPDATE_AVAILABLE" if a < b else "PIN_AHEAD" if a > b else "MATCH")


def tag_versions(api, pattern, fetch):
    versions = {}
    for page in range(1, 11):
        tags = fetch(f"{api}/tags?per_page=100&page={page}")
        if not isinstance(tags, list):
            raise ValueError("unexpected tags response")
        for tag in tags:
            match = re.fullmatch(pattern, tag["name"])
            if match:
                key = numeric_version(match["version"])
                sha = tag["commit"]["sha"]
                if not SHA.fullmatch(sha) or key in versions:
                    raise ValueError("ambiguous stable tag or invalid commit")
                versions[key] = (match["version"], sha)
        if len(tags) < 100:
            return versions
    raise ValueError("tag inventory exceeded the audit page limit")


def release_branches(api, fetch):
    branches = {}
    for entry in fetch(f"{api}/git/matching-refs/heads/release-"):
        match = re.fullmatch(r"refs/heads/(release-(\d{2}\.\d{2}))", entry["ref"])
        if match:
            sha = entry["object"]["sha"]
            if entry["object"]["type"] != "commit" or not SHA.fullmatch(sha):
                raise ValueError("invalid stable release branch")
            branches[match[1]] = sha
    if not branches:
        raise ValueError("no stable release branches found")
    return branches


def github_observation(source, row, fetch):
    api = f"https://api.github.com/repos/{source['repo']}"
    kind = source["kind"]

    def revision(ref):
        sha = fetch(f"{api}/commits/{quote(ref, safe='')}")["sha"]
        if not SHA.fullmatch(sha):
            raise ValueError("invalid upstream revision")
        return sha

    if kind == "fixed":
        resolved = revision(source["pin"])
        if resolved != source["pin"]:
            raise ValueError("fixed commit could not be resolved")
        row.update(upstream=resolved, status="FIXED_REVISION", detail="immutable commit")
    elif kind == "ref":
        sha = revision(source["ref"])
        row.update(upstream=sha, status="REF_MATCH" if row["pin"] == sha else "REF_CHANGED", detail=source["ref"])
    elif kind in ("home-manager", "system-manager"):
        branches = release_branches(api, fetch)
        target = source["ref"]
        latest = max(branches, key=lambda ref: numeric_version(ref.removeprefix("release-")))
        if target in branches:
            sha = branches[target]
            row.update(upstream=sha, status="REF_MATCH" if row["pin"] == sha else "REF_CHANGED",
                       detail=f"selected {target}. Newest release branch {latest}")
            if kind == "system-manager":
                release = fetch(f"{api}/releases/latest")
                tag = release["tag_name"]
                if not re.fullmatch(SEMVER_TAG, tag) or release["draft"] is not False or release["prerelease"] is not False:
                    raise ValueError("unexpected System Manager stable release")
                row.update(stable_tag=tag, detail=row["detail"] + f". Latest stable tag {tag}")
        elif kind == "home-manager":
            if revision(source["pin"]) != source["pin"]:
                raise ValueError("pinned Home Manager commit could not be resolved")
            row.update(upstream=branches[latest], status="PINNED_EXCEPTION",
                       detail=f"{target} unavailable. Latest stable branch is {latest}")
        else:
            raise ValueError("selected compatibility branch is absent")
    elif kind in ("tags", "untagged"):
        tags = tag_versions(api, source["tagPattern"], fetch)
        if tags:
            latest, sha = tags[max(tags)]
            if kind == "untagged":
                row.update(upstream=latest, status="STABLE_TAG_AVAILABLE", detail=f"tag commit {sha}")
            else:
                compare(row, latest)
                if row["status"] == "MATCH" and source["revision"] != sha:
                    row["status"] = "REVISION_CHANGED"
        elif kind == "untagged":
            head = revision("HEAD")
            if head != source["pin"] and revision(source["pin"]) != source["pin"]:
                raise ValueError("pinned development commit could not be resolved")
            row.update(upstream=head, status="PINNED_EXCEPTION",
                       detail="no stable version tag. Development HEAD " + ("matches" if row["pin"] == head else "differs"))
        else:
            raise ValueError("no stable version tag")
    elif kind == "release":
        release = fetch(f"{api}/releases/latest")
        tag = release["tag_name"]
        match = re.fullmatch(source["tagPattern"], tag)
        if release["draft"] is not False or release["prerelease"] is not False or not match:
            raise ValueError("unexpected release channel")
        compare(row, match["version"])
        if source.get("revision") and row["status"] == "MATCH" and revision(tag) != source["revision"]:
            row["status"] = "REVISION_CHANGED"
    else:
        raise ValueError("unsupported GitHub check")


def nix_channel(source):
    runtime = source["asset"] == "runtime"
    name = "install" if runtime else "nix-installer"
    with urlopen(source["source"], timeout=20) as reply:
        match = re.fullmatch(r"https://releases\.nixos\.org/nix/nix-(\d+\.\d+\.\d+)/" + name, reply.geturl())
        script = reply.read(262145)
    if not match or len(script) > 262144:
        raise ValueError("unexpected Nix channel redirect or response size")
    selector, variable = ("Linux.aarch64", "hash") if runtime else ("aarch64-linux", "_hash")
    blocks = re.findall(rf"^\s*{re.escape(selector)}\)([^;]*);;", script.decode("utf-8"), re.MULTILINE)
    if len(blocks) != 1:
        raise ValueError("missing or ambiguous Nix ARM64 case")
    hashes = re.findall(rf"^\s*{variable}=([0-9a-f]{{64}})\s*$", blocks[0], re.MULTILINE)
    if len(hashes) != 1:
        raise ValueError("missing or ambiguous Nix ARM64 archive checksum")
    return match[1], hashes[0]


def artifact_observation(source):
    root = source["root"]
    kind = source["kind"]
    if kind == "nix-channel":
        version, sha = nix_channel(source)
        return version, sha, {}
    if kind == "signed-desktop":
        helper = runpy.run_path(str(root / "nix/assistants/desktops/check-feeds.py"))
        name = source["asset"]
        result = helper["check"](name, *helper["FEEDS"][name])
        return result["version"], result, {}
    if kind == "devbox":
        helper = runpy.run_path(str(root / "nix/userland/tools/releases.py"))
        result = helper["devbox_pin"]()
        return result["version"], result, {}
    if kind == "claude-code":
        helper = runpy.run_path(str(root / "nix/assistants/check-claude-code.py"))
        result = helper["stable_pin"]()
        # The latest channel is informative and does not select the installed
        # binary. A failure there does not invalidate a signed stable result.
        extra = {}
        try:
            latest = helper["fetch"](helper["BASE"] + "/latest").decode("ascii").strip()
            numeric_version(latest)
            extra.update(latest_channel=latest, detail=f"signed stable selection. Separate latest channel {latest}")
        except (OSError, URLError, ValueError):
            extra.update(latest_channel=None, detail="signed stable selection. Separate latest channel unavailable")
        return result["version"], result["platforms"]["linux-arm64"], extra
    raise ValueError("unsupported artifact check")


def inspect_source(source, online, fetch=fetch_json, artifact=artifact_observation):
    row = {key: source[key] for key in ("name", "pin", "source")}
    row.update(upstream=None, status="OFFLINE")
    if not online:
        return row
    try:
        if "artifact" in source:
            version, metadata, extra = artifact(source)
            compare(row, version)
            row.update(extra)
            if row["status"] == "MATCH" and metadata != source["artifact"]:
                row["status"] = "ARTIFACT_CHANGED"
        else:
            github_observation(source, row, fetch)
    except (OSError, URLError, KeyError, TypeError, ValueError, IndexError, subprocess.SubprocessError) as exc:
        row.update(status="UNKNOWN", detail=str(exc))
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sparkwerx audit", description=__doc__)
    parser.add_argument("--offline", action="store_true", help="print the release pins without contacting upstream")
    parser.add_argument("--json", action="store_true", help="print machine-readable findings")
    parser.add_argument("--github-cli", action="store_true",
                        help="use the workstation's authenticated gh CLI for GitHub metadata")
    args = parser.parse_args(argv)
    try:
        sources = list(selected_sources(ROOT))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Cannot read the release inventory: {error}", file=sys.stderr)
        return 1
    with ThreadPoolExecutor(max_workers=4) as pool:
        fetch = fetch_github_cli if args.github_cli else fetch_json
        rows = list(pool.map(lambda source: inspect_source(source, not args.offline, fetch=fetch), sources))
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        for row in rows:
            detail = "  " + row["detail"] if row.get("detail") else ""
            print(f"{row['name']}: {row['status']}  pin={row['pin']}  "
                  f"upstream={row['upstream'] or 'unverified'}  {row['source']}{detail}")
    return int(any(row["status"] == "UNKNOWN" for row in rows))
