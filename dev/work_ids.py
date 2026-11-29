"""Check one public PR's current body against native issues in the same repository."""

import argparse
import json
import re
import subprocess
import sys
from urllib.parse import urlparse


def parse_refs(text):
    refs = [ref.strip() for ref in text.strip().split(",")]
    if not all(re.fullmatch(r"#[1-9][0-9]*", ref) for ref in refs):
        raise ValueError("Expected a comma-separated list of local issues such as #12, #18")
    if len(set(refs)) != len(refs):
        raise ValueError("Each issue may appear only once in Work-IDs")
    return [int(ref[1:]) for ref in refs]


def body_ids(body):
    declarations = []
    fence = ""
    in_comment = False
    for line in body.splitlines():
        if fence:
            if re.fullmatch(r" {0,3}" + fence[0] + "{" + str(len(fence)) + r",}[ \t]*", line):
                fence = ""
            continue
        if not in_comment:
            marker = re.match(r" {0,3}(`{3,}|~{3,})", line)
            if marker:
                fence = marker[1]
                continue
        # A declaration must occupy a complete visible line.
        if "<!--" in line or in_comment:
            for marker in re.findall(r"<!--|-->", line):
                in_comment = marker == "<!--"
            continue
        declaration = re.fullmatch(r" {0,3}Work-IDs:(.*)", line)
        if declaration:
            declarations.append(declaration[1])
    if len(declarations) != 1:
        raise ValueError("Add exactly one standalone Work-IDs declaration to the PR body")
    return parse_refs(declarations[0])


def check_issue(record, number, repository):
    path = urlparse(record.get("repository_url", "")).path
    if (record.get("number") != number or "pull_request" in record
            or not path.lower().endswith("/repos/" + repository.lower())):
        raise ValueError(f"#{number} is not a native issue in {repository}")


def get_record(endpoint):
    result = subprocess.run(["gh", "api", endpoint], check=True, capture_output=True, text=True)
    return json.loads(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository")
    parser.add_argument("pr_number", type=int)
    args = parser.parse_args()
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", args.repository) or args.pr_number < 1:
        parser.error("Expected OWNER/REPO and a positive PR number")
    prefix = f"repos/{args.repository}"
    try:
        pr = get_record(f"{prefix}/pulls/{args.pr_number}")
        numbers = body_ids(pr.get("body") or "")
        for number in numbers:
            check_issue(get_record(f"{prefix}/issues/{number}"), number, args.repository)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Work-IDs check failed: {error}")
    print("Verified", ", ".join(f"#{number}" for number in numbers), "in", args.repository)


if __name__ == "__main__":
    main()
