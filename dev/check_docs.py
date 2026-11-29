#!/usr/bin/env python3
"""Check local Markdown links and heading anchors in a Git checkout."""

from __future__ import annotations

import html
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
OPTIONAL_SKILLS = Path(".vendor/elev8-skills")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
QUOTE = re.compile(r"^(?: {0,3}>[ \t]?)+")
CODE = (
    r"(?<![\\`])(?P<ticks>`+)(?!`)(?P<code>(?:(?!\n[ \t]*\n).)*?)(?<!`)(?P=ticks)(?!`)"
)
CODE_OR_COMMENT = re.compile(CODE + r"|<!--.*?(?:-->|\Z)", re.DOTALL)
LINK = re.compile(
    r"(?<!\\)\[(?P<label>[^\[\]]*)\]\(\s*"
    r"(?P<target><[^<>\n]*>|(?:\\[()]|\([^()\s]*\)|[^()\s])+)?"
    r"(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^()]*\)))?\s*\)"
)
HEADING = re.compile(
    r"^ {0,3}(?:#{1,6}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$"
    r"|([^\s#<>].*)\n {0,3}(?:=+|-+)[ \t]*$)",
    re.MULTILINE,
)
TAG = re.compile(r"</?[a-zA-Z][\w.-]*(?:\s+[^<>]*?)?\s*/?>")
ATTRIBUTE = re.compile(r"\s+(href|src|id|name)\s*=\s*(['\"])(.*?)\2", re.IGNORECASE)
HEADING_MARKUP = re.compile(
    CODE + r"|(?<![\w\\])(?P<mark>_+)(?=\S)(?P<emphasis>.+?)(?<=\S)(?P=mark)(?!\w)"
)


def blank(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)


def read_prose(path: Path) -> str:
    lines = []
    opener = ""
    quote_depth = 0
    for line in path.read_text(encoding="utf-8").splitlines(keepends=True):
        quote = QUOTE.match(line)
        depth = quote[0].count(">") if quote else 0
        fence = FENCE.match(line[quote.end() :] if quote else line)
        if depth < quote_depth:
            opener = ""
        if opener:
            lines.append(blank(line))
            if (
                fence
                and depth == quote_depth
                and fence[1].startswith(opener)
                and not fence[2].strip()
            ):
                opener = ""
        elif fence and (fence[1][0] == "~" or "`" not in fence[2]):
            opener, quote_depth = fence[1], depth
            lines.append(blank(line))
        else:
            lines.append(line)
    return CODE_OR_COMMENT.sub(
        lambda match: match[0] if match["code"] is not None else blank(match[0]),
        "".join(lines),
    )


def attributes(text: str, names: set[str]):
    for tag in TAG.finditer(text):
        for match in ATTRIBUTE.finditer(tag[0]):
            if match[1].lower() in names:
                yield tag.start() + match.start(1), html.unescape(match[3])


def links(text: str):
    text = CODE_OR_COMMENT.sub(lambda match: blank(match[0]), text)
    for link in LINK.finditer(text):
        target = (link["target"] or "").removeprefix("<").removesuffix(">")
        target = html.unescape(re.sub(r"\\([()])", r"\1", target))
        yield text.count("\n", 0, link.start()) + 1, target
    for start, target in attributes(text, {"href", "src"}):
        yield text.count("\n", 0, start) + 1, target


def anchors(text: str) -> set[str]:
    headings: set[str] = set()
    counts: dict[str, int] = {}
    for heading in HEADING.finditer(text):
        label = LINK.sub(r"\g<label>", heading[1] or heading[2])
        label = TAG.sub("", label)
        label = HEADING_MARKUP.sub(
            lambda match: match["code"] or match["emphasis"] or "", label
        )
        label = html.unescape(label).strip().lower()
        base = slug = "".join(
            char
            for char in label
            if char in "-_ " or unicodedata.category(char)[0] in "LNM"
        ).replace(" ", "-")
        count = counts.get(base, 0)
        while slug in headings:
            count += 1
            slug = f"{base}-{count}"
        counts[base] = count
        headings.add(slug)
    text = CODE_OR_COMMENT.sub(lambda match: blank(match[0]), text)
    headings.update(anchor for _, anchor in attributes(text, {"id", "name"}))
    return headings


def check(root: Path) -> int:
    try:
        names = subprocess.check_output(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=root,
        )
    except (OSError, subprocess.CalledProcessError):
        print("Cannot list Markdown files in the checkout with Git", file=sys.stderr)
        return 1

    files = {root / os.fsdecode(name) for name in names.split(b"\0") if name}
    published = files | {parent for path in files for parent in path.parents}
    skills = root / OPTIONAL_SKILLS
    # The public checkout retains the gitlink and symlinks without the private files.
    skills_pinned = skills in files
    skills_absent = skills_pinned and (
        not skills.exists() or skills.is_dir() and not any(skills.iterdir())
    )
    documents = {
        path: read_prose(path)
        for path in sorted(files)
        if path.suffix.lower() == ".md" and path.is_file() and not path.is_symlink()
    }
    anchor_cache: dict[Path, set[str]] = {}
    failures = checked = skipped = 0

    for path, document in documents.items():
        for line, target in sorted(links(document)):
            url = urlsplit(target)
            if url.scheme or url.netloc:
                continue
            relative = unquote(url.path)
            base = root if relative.startswith("/") else path.parent
            destination = (base / relative.lstrip("/")).resolve() if relative else path
            in_skills = skills_pinned and destination.is_relative_to(skills)
            if skills_absent and in_skills:
                skipped += 1
                continue

            checked += 1
            error = None
            if not destination.is_relative_to(root):
                error = "local link escapes the repository"
            elif not destination.exists():
                error = "missing local link"
            elif not in_skills and destination not in published:
                error = "local link points to an ignored file or directory"
            elif (
                url.fragment
                and destination.is_file()
                and destination.suffix.lower() == ".md"
            ):
                if destination not in anchor_cache:
                    anchor_cache[destination] = anchors(
                        documents.get(destination) or read_prose(destination)
                    )
                if unquote(url.fragment) not in anchor_cache[destination]:
                    error = "missing local heading or anchor"
            if error:
                failures += 1
                print(
                    f"{path.relative_to(root)}:{line}: {error}: {target}",
                    file=sys.stderr,
                )

    if failures:
        return 1
    print(
        f"Markdown links: checked {checked} local links across {len(documents)} files"
    )
    if skipped:
        print(f"Markdown links: skipped {skipped} (optional skills submodule absent)")
    return 0


if __name__ == "__main__":
    raise SystemExit(check(ROOT))
