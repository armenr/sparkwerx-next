import base64
import hashlib
import io
import unittest
from unittest.mock import MagicMock, patch

from nix.userland.tools import releases


class SourcePin(unittest.TestCase):
    def test_annotated_tag_pins_peeled_source_and_its_vendor_hash(self):
        release = MagicMock()
        release.__enter__.return_value.geturl.return_value = releases.UPSTREAM + "/releases/tag/0.23.0"
        revision, tag = "a" * 40, "refs/tags/0.23.0"
        source = b"fixed source archive"
        vendor = "sha256-" + base64.b64encode(b"v" * 32).decode()
        with patch.object(releases, "fetch", side_effect=[release, io.BytesIO(source),
                                                         io.BytesIO((vendor + "\n").encode())]) as fetch, \
             patch.object(releases.subprocess, "check_output",
                          return_value=f"{'b' * 40}\t{tag}\n{revision}\t{tag}^{{}}\n"):
            pin = releases.devbox_pin()
        self.assertEqual(pin["revision"], revision)
        self.assertEqual(pin["hash"], "sha256-" + base64.b64encode(hashlib.sha256(source).digest()).decode())
        self.assertEqual(pin["vendorHash"], vendor)
        self.assertEqual(pin["url"], f"https://codeload.github.com/{releases.PROJECT}/tar.gz/{revision}")
        self.assertEqual(fetch.call_args_list[-1].args, (
            f"https://raw.githubusercontent.com/{releases.PROJECT}/{revision}/vendor-hash",))

    def test_release_redirect_requires_an_official_stable_numeric_tag(self):
        for url in (releases.UPSTREAM + "/releases/tag/0.24.0-pre", "https://example.invalid/releases/tag/0.23.0"):
            with self.subTest(url=url), patch.object(releases, "fetch") as fetch, \
                 patch.object(releases.subprocess, "check_output", side_effect=AssertionError):
                fetch.return_value.__enter__.return_value.geturl.return_value = url
                with self.assertRaisesRegex(ValueError, "release tag"):
                    releases.devbox_pin()
