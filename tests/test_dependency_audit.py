import unittest

from lib.dependency_audit import ROOT, fetch_github_cli, inspect_source, selected_sources


class DependencyAuditTests(unittest.TestCase):
    def setUp(self):
        self.source = next(source for source in selected_sources(ROOT) if source["name"] == "NCCL")

    def upstream(self, tag, revision=None, prerelease=False):
        def read(url):
            if url.endswith("/releases/latest"):
                return {"tag_name": tag, "draft": False, "prerelease": prerelease}
            return {"sha": revision or self.source["revision"]}
        return read

    def test_compares_source_commit_for_a_matching_version(self):
        tag = "v" + self.source["pin"] + "-1"
        self.assertEqual(inspect_source(self.source, True, self.upstream(tag))["status"], "MATCH")
        changed = self.upstream(tag, "a" * 40)
        self.assertEqual(inspect_source(self.source, True, changed)["status"], "REVISION_CHANGED")

    def test_unavailable_unrecognized_or_prerelease_metadata_is_unknown(self):
        for fetch in (lambda _: {}, self.upstream("unrecognized"), self.upstream("v1.2.3-1", prerelease=True)):
            self.assertEqual(inspect_source(self.source, True, fetch)["status"], "UNKNOWN")

    def test_offline_reads_only_local_manifests(self):
        self.assertEqual(inspect_source(self.source, False, self.fail)["status"], "OFFLINE")

    def test_authenticated_github_transport_only_reads_repository_metadata(self):
        from unittest.mock import patch

        with patch("lib.dependency_audit.subprocess.run") as invoke:
            with self.assertRaises(ValueError):
                fetch_github_cli("https://api.example.org/repos/public/tool/tags")
            invoke.assert_not_called()
            invoke.return_value.returncode = 0
            invoke.return_value.stdout = '[]'
            self.assertEqual(fetch_github_cli("https://api.github.com/repos/example/tool/tags?page=2"), [])
            self.assertEqual(invoke.call_args.args[0],
                             ["gh", "api", "--hostname", "github.com", "--method", "GET",
                              "repos/example/tool/tags?page=2"])


class ChannelTests(unittest.TestCase):
    def setUp(self):
        self.sources = {s["name"]: s for s in selected_sources(ROOT)}

    def test_full_inventory_needs_only_the_checkout_offline(self):
        for name in ("Nix runtime", "Nix installer", "Codex CLI", "Claude Code", "ChatGPT Desktop",
                     "Claude Desktop", "home-manager", "Hyprland", "Noctalia Shell", "Umbriel", "Devbox"):
            with self.subTest(name=name):
                row = inspect_source(self.sources[name], False, fetch=self.fail, artifact=self.fail)
                self.assertEqual(row["status"], "OFFLINE")
                self.assertIsNone(row["upstream"])

    def test_same_version_with_changed_signed_bytes_is_drift(self):
        source = self.sources["Claude Code"]
        def observed(_):
            return source["pin"], dict(source["artifact"], checksum="0" * 64), {"latest_channel": "9.9.9"}
        row = inspect_source(source, True, artifact=observed)
        self.assertEqual(row["status"], "ARTIFACT_CHANGED")
        self.assertEqual(row["upstream"], source["pin"])
        self.assertEqual(row["latest_channel"], "9.9.9")

    def test_failed_signed_check_cannot_report_a_match(self):
        def bad_signature(_):
            raise ValueError("unexpected signer")
        self.assertEqual(inspect_source(self.sources["ChatGPT Desktop"], True, artifact=bad_signature)["status"], "UNKNOWN")

    def test_numbered_tags_are_sorted_across_pages_and_repointing_is_detected(self):
        source = dict(self.sources["Noctalia Greeter"], pin="1.10.0", revision="b" * 40)
        def tags(url):
            if url.endswith("page=1"):
                return [{"name": f"v1.0.{i}", "commit": {"sha": "a"*40}} for i in range(100)]
            return [{"name": "v1.10.0", "commit": {"sha": "c"*40}},
                    {"name": "v2.0.0-beta", "commit": {"sha": "a"*40}}]
        self.assertEqual(inspect_source(source, True, tags)["status"], "REVISION_CHANGED")

    def test_development_pin_distinguishes_advancing_head_from_new_stable_tag(self):
        source = self.sources["Umbriel"]
        def untagged(url):
            if "/tags?" in url:
                return []
            return {"sha": "a" * 40 if url.endswith("/HEAD") else source["pin"]}
        row = inspect_source(source, True, untagged)
        self.assertEqual(row["status"], "PINNED_EXCEPTION")
        self.assertIn("HEAD differs", row["detail"])
        row = inspect_source(source, True, lambda _: [{"name": "v1.0.0", "commit": {"sha": "a" * 40}}])
        self.assertEqual(row["status"], "STABLE_TAG_AVAILABLE")

    def test_compatible_home_manager_branch_and_canary_tag_are_independent(self):
        def refs(url):
            if "/matching-refs/" in url:
                return [{"ref": "refs/heads/release-26.05", "object": {"type": "commit", "sha": "b" * 40}}]
            if url.endswith("/releases/latest"):
                return {"tag_name": "v1.1.0", "draft": False, "prerelease": False}
            return {"sha": "a" * 40}
        base = dict(name="management input", source="https://github.com/example/fixture",
                    repo="example/fixture", pin="a"*40)
        row = inspect_source(dict(base, kind="home-manager", ref="release-26.11"), True, refs)
        self.assertEqual(row["status"], "PINNED_EXCEPTION")
        self.assertIn("release-26.05", row["detail"])
        row = inspect_source(dict(base, kind="system-manager", ref="release-26.05"), True, refs)
        self.assertEqual(row["status"], "REF_CHANGED")
        self.assertEqual(row["stable_tag"], "v1.1.0")

    def test_nix_channel_requires_exact_official_redirect_and_arm64_checksum(self):
        from io import BytesIO
        from unittest.mock import patch
        from lib.dependency_audit import nix_channel

        class Reply(BytesIO):
            def geturl(self):
                return self.location
        source = self.sources["Nix installer"]
        good = ("aarch64-linux)\n_hash=" + "a" * 64 + "\n;;").encode()
        official = "https://releases.nixos.org/nix/nix-2.36.0/nix-installer"
        for payload, url, ok in ((good, official, True), (good, "https://example.org/nix-installer", False),
                                  (good.replace(b"aarch64-linux", b"x86_64-linux"), official, False)):
            reply = Reply(payload)
            reply.location = url
            with self.subTest(url=url), patch("lib.dependency_audit.urlopen", return_value=reply):
                if ok:
                    self.assertEqual(nix_channel(source), ("2.36.0", "a"*64))
                else:
                    with self.assertRaises(ValueError):
                        nix_channel(source)
