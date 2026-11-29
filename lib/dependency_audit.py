"""Compare the release's declared inputs with their upstream channels."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import sys
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]


def fetch_json(url):
    request = Request(url, headers={"User-Agent": "SparkWerx-release-audit", "Accept": "application/json"})
    with urlopen(request, timeout=15) as response:
        return json.load(response)


def manifest_value(manifest, key):
    for part in key.split("."):
        manifest = manifest[part]
    return manifest


def selected_sources(root):
    registry = json.loads((root / "nix/audit-sources.json").read_text())
    for source in registry:
        manifest = json.loads((root / source["manifest"]).read_text())
        yield {
            **source,
            "pin": manifest_value(manifest, source["versionKey"]),
            "revision": manifest_value(manifest, source["revisionKey"]) if "revisionKey" in source else None,
        }
    lock = json.loads((root / "flake.lock").read_text())
    nodes = lock["nodes"]
    for name, key in sorted(nodes[lock["root"]]["inputs"].items()):
        if not isinstance(key, str):  # A follows input has no independent revision.
            continue
        node = nodes[key]
        locked, original = node["locked"], node["original"]
        ref = original.get("ref")
        if locked.get("type") == "github":
            repo = f'{locked["owner"]}/{locked["repo"]}'
            yield {"name": name, "kind": "ref" if ref else "fixed", "repo": repo,
                   "ref": ref, "pin": locked["rev"], "revision": locked["rev"],
                   "source": f"https://github.com/{repo}"}


def numeric_version(value):
    if not re.fullmatch(r"\d+(?:\.\d+){1,3}", value):
        raise ValueError("unrecognized release version")
    return tuple(int(part) for part in value.split("."))


def inspect_source(source, online, fetch=fetch_json):
    row = {key: source[key] for key in ("name", "pin", "source")}
    row.update(upstream=None, status="OFFLINE")
    if not online:
        return row
    repo = source["repo"]
    api = f"https://api.github.com/repos/{repo}"
    try:
        if source["kind"] == "fixed":
            row["status"] = "FIXED_REVISION"
        elif source["kind"] == "ref":
            sha = fetch(f"{api}/commits/{quote(source['ref'], safe='')}")["sha"]
            if not re.fullmatch(r"[0-9a-f]{40}", sha):
                raise ValueError("invalid upstream revision")
            row.update(upstream=sha, status="REF_MATCH" if row["pin"] == sha else "REF_CHANGED")
        else:
            release = fetch(f"{api}/releases/latest")
            tag = release["tag_name"]
            match = re.fullmatch(source["tagPattern"], tag)
            if release["draft"] or release["prerelease"] or not match:
                raise ValueError("unexpected release channel")
            upstream = match.group("version")
            a, b = numeric_version(row["pin"]), numeric_version(upstream)
            row.update(upstream=upstream, status="UPDATE_AVAILABLE" if a < b else "PIN_AHEAD" if a > b else "MATCH")
            if a == b and source.get("revision"):
                sha = fetch(f"{api}/commits/{quote(tag, safe='')}")["sha"]
                if not re.fullmatch(r"[0-9a-f]{40}", sha):
                    raise ValueError("invalid release revision")
                if source["revision"] != sha:
                    row["status"] = "REVISION_CHANGED"
    except (OSError, URLError, KeyError, TypeError, ValueError):
        row["status"] = "UNKNOWN"
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sparkwerx audit", description=__doc__)
    parser.add_argument("--offline", action="store_true", help="print the release pins without contacting upstream")
    parser.add_argument("--json", action="store_true", help="print machine-readable findings")
    args = parser.parse_args(argv)
    try:
        sources = list(selected_sources(ROOT))
    except (OSError, ValueError, KeyError) as error:
        print(f"Cannot read the release inventory: {error}", file=sys.stderr)
        return 1
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(lambda source: inspect_source(source, not args.offline), sources))
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        for row in rows:
            print(f"{row['name']}: {row['status']}  pin={row['pin']}  "
                  f"upstream={row['upstream'] or 'unverified'}  {row['source']}")
    return int(any(row["status"] == "UNKNOWN" for row in rows))
