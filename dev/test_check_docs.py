from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECKER = Path(__file__).with_name("check_docs.py")


class MarkdownCheckTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "checkout"
        (self.root / "dev").mkdir(parents=True)
        shutil.copyfile(CHECKER, self.root / "dev/check_docs.py")
        self.git("init", "-q")

    def git(self, *args: str):
        subprocess.run(["git", *args], check=True, cwd=self.root, capture_output=True)

    def write(self, path: str, text: str = ""):
        destination = self.root / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text, encoding="utf-8")

    def run_checker(self) -> subprocess.CompletedProcess[str]:
        # Use the CLI from a different working directory.
        return subprocess.run(
            [sys.executable, "-B", str(self.root / "dev/check_docs.py")],
            capture_output=True,
            cwd=self.root.parent,
            text=True,
            check=False,
        )

    def test_paths_queries_and_fragments(self):
        self.write("assets/diagram.svg", "<svg></svg>")
        self.write("docs/name with spaces.md", "# Some heading!\n")
        self.write("docs/another(one).md", "# Reference\n")
        self.write(
            "docs/guide.md",
            "# First\n\n"
            '[space and title](<name with spaces.md#some-heading> "guide")\n'
            "![diagram](/assets/diagram.svg?v=2#image-fragment)\n"
            "[same page](?view=1#first)\n"
            "[home](/README.md#root) and [external](https://example.invalid/missing#anchor)\n"
            "[network path](//example.invalid/missing) and [email](mailto:spark@example.invalid)\n"
            "[parentheses](another(one).md?raw=1#reference)\n"
            '<img src="/assets/diagram.svg?cache=1&amp;mode=2">\n'
            "[diagram directory](../assets/)\n",
        )
        self.write("README.md", "# Root\n\n[guide](docs/guide.md?raw=1#first)\n")
        result = self.run_checker()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("checked 8 local links", result.stdout)

    def test_github_heading_slugs_and_collisions(self):
        self.write(
            "README.md",
            "# Same\n# Same-1\n# Same\n# Same-1\n\n"
            "### _Helpful_ `__world__` [Link](#same) &amp; Θ! ###\n\n"
            "Setext title\n------------\n\n"
            '<a name="My.anchor"></a>\n\n'
            "[first](#same) [suffix](#same-1) [duplicate](#same-2) [collision](#same-1-1)\n"
            "[Unicode and spaces](#helpful-__world__-link--%CE%B8)\n"
            "[setext](#setext-title) [custom](#My.anchor)\n",
        )
        result = self.run_checker()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_links_and_anchors_report_paths_and_lines(self):
        self.write("docs/guide.md", "# Valid\n\n<!-- <a id='commented-out'></a> -->\n")
        self.write(
            "README.md",
            "# Root\n\n[missing anchor](docs/guide.md?raw=1#valdi)\n"
            "[missing file](does-not-exist.md)\n"
            "[missing custom anchor](docs/guide.md#commented-out)\n",
        )
        result = self.run_checker()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "README.md:3: missing local heading or anchor: docs/guide.md?raw=1#valdi",
            result.stderr,
        )
        self.assertIn(
            "README.md:4: missing local link: does-not-exist.md", result.stderr
        )
        self.assertIn(
            "README.md:5: missing local heading or anchor: docs/guide.md#commented-out",
            result.stderr,
        )

    def test_code_examples_are_ignored_but_real_links_remain(self):
        self.write(
            "README.md",
            "# Root\n\n"
            "````markdown\n# Fenced heading\n[example](missing.md)\n"
            "```\n[example](also-missing.md)\n~~~~\n````\n\n"
            "> ~~~text\n> [example](quoted-missing.md)\n> ~~~~\n\n"
            "Use `[example](inline-missing.md)` and `` `[example](two-ticks.md)` ``.\n"
            "<!-- [comment](comment-missing.md) -->\n"
            "[Use `inline code` in a real link](#root)\n\n"
            "[genuinely broken](#fenced-heading)\n\n"
            "~~~text\n[example](unclosed-fence.md)\n",
        )
        result = self.run_checker()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            result.stderr.splitlines(),
            ["README.md:19: missing local heading or anchor: #fenced-heading"],
        )

    def test_ignored_and_outside_targets_fail(self):
        self.write(".gitignore", "ignored.md\n")
        self.write("ignored.md", "[example](should-not-be-scanned.md)\n")
        (self.root.parent / "outside.md").write_text("# Outside\n", encoding="utf-8")
        (self.root / "outside.md").symlink_to("../outside.md")
        self.write(
            "README.md",
            "[ignored](ignored.md)\n[symlink](outside.md)\n[traversal](../outside.md)\n",
        )
        result = self.run_checker()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "README.md:1: local link points to an ignored file or directory: ignored.md",
            result.stderr,
        )
        self.assertIn(
            "README.md:2: local link escapes the repository: outside.md", result.stderr
        )
        self.assertIn(
            "README.md:3: local link escapes the repository: ../outside.md",
            result.stderr,
        )
        self.assertNotIn("should-not-be-scanned.md", result.stderr)

    def test_optional_skills_symlink_with_empty_submodule(self):
        skills = self.root / ".vendor/elev8-skills"
        skills.mkdir(parents=True)
        # A gitlink records a revision without fetching or opening its repository.
        self.git(
            "update-index",
            "--add",
            "--cacheinfo",
            f"160000,{'1' * 40},.vendor/elev8-skills",
        )
        aliases = self.root / ".agents/skills"
        aliases.mkdir(parents=True)
        (aliases / "review").symlink_to(
            "../../.vendor/elev8-skills/skills/review", target_is_directory=True
        )
        self.write("AGENTS.md", "[review](.agents/skills/review/SKILL.md#how)\n")
        result = self.run_checker()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped 1 (optional skills submodule absent)", result.stdout)

        self.write(
            ".vendor/elev8-skills/skills/review/SKILL.md",
            "# How\n\n[private](private.md)\n",
        )
        result = self.run_checker()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("checked 1 local links", result.stdout)
        self.assertNotIn("skipped", result.stdout)

        self.write("AGENTS.md", "[review](.agents/skills/review/misspelled.md)\n")
        result = self.run_checker()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "missing local link: .agents/skills/review/misspelled.md", result.stderr
        )


if __name__ == "__main__":
    unittest.main()
