import unittest

from lib.dependency_audit import ROOT, inspect_source, selected_sources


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
