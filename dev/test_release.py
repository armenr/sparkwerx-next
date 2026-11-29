import contextlib
import io
import os
import sys
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import release


REVISION = "a" * 40
TAG = "v1.0.1"
REPO = "example/sparkwerx"
TAG_PATH = f"git/ref/tags/{TAG}"
RELEASE_PATH = f"releases/tags/{TAG}"
ENV = {
    "RELEASE_REVISION": REVISION, "RELEASE_TAG": TAG, "RELEASE_WORK_IDS": "#1, #12",
    "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
    "GITHUB_SHA": REVISION, "GITHUB_REPOSITORY": REPO, "GH_TOKEN": "fixture",
}


class Repository(release.GitHub):
    """In-memory REST responses shared across verification, publication and retries."""

    def __init__(self):
        super().__init__(REPO, "fixture")
        self.records = {
            f"issues/{n}": {"number": n, "repository_url": f"https://api.github.com/repos/{REPO}"}
            for n in (1, 12)
        }
        self.run = {
            "id": 42, "name": "CI", "path": ".github/workflows/ci.yml@main", "event": "push",
            "head_repository": {"full_name": REPO}, "head_branch": "main", "head_sha": REVISION,
            "status": "completed", "conclusion": "success",
        }
        self.creations = []
        self.lose_response = None

    def request(self, path, data=None):
        if data is None:
            if urlsplit(path).path == "actions/workflows/ci.yml/runs":
                self.ci_query = parse_qs(urlsplit(path).query)
                return {"workflow_runs": [self.run] if self.run else []}
            if path not in self.records:
                raise release.APIError(404, path, "Not Found")
            return self.records[path]

        if path == "git/refs":
            lookup = "git/ref/" + data["ref"].removeprefix("refs/")
            record = {"ref": data["ref"], "object": {"type": "commit", "sha": data["sha"]}}
        elif path == "releases":
            lookup = "releases/tags/" + data["tag_name"]
            record = {**data, "assets": []}
        else:
            raise AssertionError(f"Unexpected write to {path}")
        if lookup in self.records:
            raise release.APIError(422, path, "Already exists")
        self.records[lookup] = record
        self.creations.append(path)
        if self.lose_response == path:
            self.lose_response = None
            raise TimeoutError("Lost response after GitHub accepted the write")
        return record


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.api = Repository()

    def command(self, action):
        with (
            patch.dict(os.environ, ENV),
            patch.object(sys, "argv", ["release.py", action]),
            patch.object(release, "GitHub", return_value=self.api),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            release.main()

    def test_dispatch_to_publication_and_repeat(self):
        self.command("verify")
        self.assertEqual(self.api.creations, [])
        self.assertEqual(self.api.ci_query, {
            "event": ["push"], "branch": ["main"], "head_sha": [REVISION], "per_page": ["1"]
        })
        self.command("publish")
        self.command("publish")
        self.assertEqual(self.api.creations, ["git/refs", "releases"])
        published = self.api.records[RELEASE_PATH]
        self.assertEqual(published["target_commitish"], REVISION)
        self.assertEqual(published["body"].splitlines()[0], "Work-IDs: #1, #12")
        self.assertEqual(self.api.records[TAG_PATH]["object"]["sha"], REVISION)

    def test_requires_exact_manual_main_dispatch_and_valid_inputs(self):
        for key, value in [
            ("GITHUB_EVENT_NAME", "push"), ("GITHUB_REF", "refs/heads/MAIN"),
            ("GITHUB_REF", "refs/tags/main"), ("GITHUB_SHA", "b" * 40),
            ("RELEASE_REVISION", "abcd"), ("RELEASE_TAG", "v01.0.0"),
            ("RELEASE_TAG", "v1.0.0\nextra"), ("RELEASE_WORK_IDS", "owner/repo#1"),
        ]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                release.release_inputs({**ENV, key: value})

    def test_requires_native_issue_for_each_work_id(self):
        for fields in [
            {"pull_request": {}}, {"number": 2},
            {"repository_url": "https://api.github.com/repos/elsewhere/project"},
        ]:
            self.api = Repository()
            self.api.records["issues/12"].update(fields)
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.command("verify")
        del self.api.records["issues/12"]
        with self.assertRaises(release.APIError):
            self.command("verify")

    def test_requires_matching_successful_main_push_ci(self):
        for key, value in [
            ("event", "pull_request"), ("event", "workflow_dispatch"), ("head_branch", "feature"),
            ("head_sha", "b" * 40), ("head_repository", {"full_name": "fork/sparkwerx"}),
            ("head_repository", None), ("path", ".github/workflows/ci.yml@feature"),
            ("path", ".github/workflows/unrelated.yml"), ("name", "Another workflow"),
            ("status", "in_progress"), ("conclusion", "failure"),
        ]:
            self.api = Repository()
            self.api.run[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.command("verify")
        self.api.run = None
        with self.assertRaises(ValueError):
            self.command("verify")

    def test_lost_tag_or_release_response_is_recoverable(self):
        for path in ("git/refs", "releases"):
            self.api = Repository()
            self.api.lose_response = path
            with self.subTest(path=path), self.assertRaises(TimeoutError):
                self.command("publish")
            self.command("publish")
            self.assertEqual(self.api.creations, ["git/refs", "releases"])

    def test_annotated_tag_is_resolved_and_never_moved(self):
        tag_object = "f" * 40
        self.api.records[TAG_PATH] = {"ref": f"refs/tags/{TAG}", "object": {"type": "tag", "sha": tag_object}}
        self.api.records[f"git/tags/{tag_object}"] = {"object": {"type": "commit", "sha": "b" * 40}}
        with self.assertRaises(ValueError):
            self.command("publish")
        self.assertEqual(self.api.creations, [])
        self.api.records[f"git/tags/{tag_object}"]["object"]["sha"] = REVISION
        self.command("publish")
        self.assertEqual(self.api.creations, ["releases"])

    def test_conflicting_release_or_missing_tag_stays_untouched(self):
        self.command("publish")
        self.api.creations.clear()
        self.api.records[RELEASE_PATH]["body"] = "Existing release notes"
        with self.assertRaises(ValueError):
            self.command("publish")
        self.assertEqual(self.api.records[RELEASE_PATH]["body"], "Existing release notes")
        del self.api.records[TAG_PATH]
        with self.assertRaises(ValueError):
            self.command("publish")
        self.assertEqual(self.api.creations, [])

    def test_concurrent_tag_creator_is_verified(self):
        # A publisher that lost the create race first observed the tag as absent.
        original_find = self.api.find

        def first_observation(path):
            if path == TAG_PATH:
                self.api.find = original_find
                return None
            return original_find(path)

        self.api.records[TAG_PATH] = {
            "ref": f"refs/tags/{TAG}", "object": {"type": "commit", "sha": "b" * 40}
        }
        self.api.find = first_observation
        with self.assertRaisesRegex(ValueError, "different object"):
            self.command("publish")
        self.assertEqual(self.api.creations, [])


if __name__ == "__main__":
    unittest.main()
