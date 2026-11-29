"""Validate and publish source releases from the manual Release workflow."""

import argparse
from http.client import HTTPException, HTTPSConnection
import json
import os
import re
import sys
from urllib.parse import urlencode

from work_ids import check_issue, parse_refs


class APIError(RuntimeError):
    def __init__(self, status, path, reason):
        self.status = status
        super().__init__(f"GitHub returned HTTP {status} for {path}: {reason}")


class GitHub:
    def __init__(self, repository, token):
        self.repository = repository
        self.headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "SparkWerx-release",
            "X-GitHub-Api-Version": "2026-03-10",
        }

    def request(self, path, data=None):
        # Issue transfers redirect. Only a response from this repository is valid.
        connection = HTTPSConnection("api.github.com", timeout=30)
        try:
            connection.request(
                "GET" if data is None else "POST",
                f"/repos/{self.repository}/{path}",
                body=None if data is None else json.dumps(data),
                headers=self.headers,
            )
            response = connection.getresponse()
            if response.status not in (200, 201):
                raise APIError(response.status, path, response.reason)
            return json.load(response)
        finally:
            connection.close()

    def find(self, path):
        try:
            return self.request(path)
        except APIError as error:
            if error.status == 404:
                return None
            raise

    def create(self, path, data, lookup):
        try:
            return self.request(path, data)
        except APIError as error:
            if error.status in (409, 422):
                # A concurrent publisher may have won; the caller verifies the object.
                existing = self.find(lookup)
                if existing is not None:
                    return existing
            raise


def release_inputs(env):
    revision = env["RELEASE_REVISION"]
    tag = env["RELEASE_TAG"]
    if (env["GITHUB_EVENT_NAME"], env["GITHUB_REF"]) != ("workflow_dispatch", "refs/heads/main"):
        raise ValueError("Dispatch Release from the main branch.")
    if not re.fullmatch(r"[0-9a-f]{40}", revision) or revision != env["GITHUB_SHA"]:
        raise ValueError("The reviewed revision must equal the full main dispatch SHA.")
    number = r"(?:0|[1-9][0-9]*)"
    if not re.fullmatch(rf"v{number}\.{number}\.{number}", tag):
        raise ValueError("Use a stable release tag such as v1.2.3.")
    return revision, tag, parse_refs(env["RELEASE_WORK_IDS"])


def verify(api, revision, issues):
    for number in issues:
        check_issue(api.request(f"issues/{number}"), number, api.repository)

    query = urlencode({"event": "push", "branch": "main", "head_sha": revision, "per_page": 1})
    result = api.request(f"actions/workflows/ci.yml/runs?{query}")
    for run in result["workflow_runs"]:
        path, _, workflow_ref = run["path"].partition("@")
        head_repository = run.get("head_repository") or {}
        if (
            run["name"] == "CI"
            and path == ".github/workflows/ci.yml"
            and workflow_ref in ("", "main", "refs/heads/main", revision)
            and run["event"] == "push"
            and run["head_branch"] == "main"
            and run["head_sha"] == revision
            and head_repository.get("full_name", "").lower() == api.repository.lower()
            and run["status"] == "completed"
            and run["conclusion"] == "success"
        ):
            print(f"Verified main CI run {run['id']} for {revision}.")
            return
    raise ValueError(f"A successful main push run of CI is required for {revision}.")


def verify_tag(api, ref, tag, revision):
    if ref["ref"] != f"refs/tags/{tag}":
        raise ValueError(f"Expected the exact tag {tag}.")
    obj = ref["object"]
    while obj["type"] == "tag":
        obj = api.request(f"git/tags/{obj['sha']}")["object"]
    if obj["type"] != "commit" or obj["sha"] != revision:
        raise ValueError(f"Tag {tag} already identifies a different object.")


def publish(api, revision, tag, issues):
    refs = ", ".join(f"#{number}" for number in issues)
    metadata = {
        "tag_name": tag,
        "name": tag,
        "body": f"Work-IDs: {refs}\n\nSparkWerx source at commit `{revision}`.",
        "draft": False,
        "prerelease": False,
    }
    release_path = f"releases/tags/{tag}"
    tag_path = f"git/ref/tags/{tag}"
    release = api.find(release_path)
    ref = api.find(tag_path)
    if ref is None:
        if release is not None:
            raise ValueError(f"Release {tag} exists with a missing tag. Inspect it before retrying.")
        ref = api.create("git/refs", {"ref": f"refs/tags/{tag}", "sha": revision}, tag_path)
    verify_tag(api, ref, tag, revision)
    if release is None:
        # GitHub ignores target_commitish for an existing tag. Bind the tag first.
        release = api.create(
            "releases",
            {**metadata, "target_commitish": revision, "make_latest": "legacy"},
            release_path,
        )
    if any(release[key] != value for key, value in metadata.items()) or release["assets"]:
        raise ValueError(f"Existing release {tag} differs from the requested source release.")
    verify_tag(api, api.request(tag_path), tag, revision)
    print(f"Published source release {tag} at {revision}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("verify", "publish"))
    command = parser.parse_args().command
    revision, tag, issues = release_inputs(os.environ)
    api = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GH_TOKEN"])
    if command == "verify":
        verify(api, revision, issues)
    else:
        publish(api, revision, tag, issues)


if __name__ == "__main__":
    try:
        main()
    except (APIError, HTTPException, OSError, ValueError) as error:
        sys.exit(str(error))
