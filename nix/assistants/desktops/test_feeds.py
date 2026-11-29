import hashlib
import runpy
import unittest
from pathlib import Path


select = runpy.run_path(str(Path(__file__).with_name("check-feeds.py")))["select"]


def record(version):
    return (
        f"Package: chatgpt\nArchitecture: arm64\nVersion: {version}\n"
        f"Filename: pool/main/c/chatgpt/chatgpt_{version}_arm64.deb\n"
        f"SHA256: {'a' * 64}\n"
    )


def release(index):
    digest = hashlib.sha256(index).hexdigest()
    return f"Suite: stable\nSHA256:\n {digest} {len(index)} main/binary-arm64/Packages\n"


class SignedIndexTests(unittest.TestCase):
    def test_numeric_order(self):
        index = (record("1.11.4") + "\n" + record("1.9.2")).encode()
        self.assertEqual(select("chatgpt", "https://vendor", release(index), index)["version"], "1.11.4")

    def test_rejects_replacement_and_expiry(self):
        index = record("1.11.4").encode()
        with self.assertRaisesRegex(ValueError, "differs"):
            select("chatgpt", "https://vendor", release(index), index + b"\n")
        with self.assertRaisesRegex(ValueError, "expired"):
            select("chatgpt", "https://vendor", "Valid-Until: Tue, 01 Dec 2020 00:00:00 UTC\n" + release(index), index)

    def test_review_required_for_ambiguous_version_or_external_filename(self):
        for text in (
            record("1.2.3") + "\n" + record("1.2.3"),
            record("1.2.3").replace("pool/main/", "https://unrelated/"),
            record("1.2.3-beta"),
        ):
            index = text.encode()
            with self.subTest(text=text), self.assertRaises(ValueError):
                select("chatgpt", "https://vendor", release(index), index)


if __name__ == "__main__":
    unittest.main()
