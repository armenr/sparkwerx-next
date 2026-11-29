import unittest

from work_ids import body_ids, check_issue, parse_refs


class WorkIDTests(unittest.TestCase):
    def test_validate_current_body(self):
        body = """Example:
````text
Work-IDs: #9
```
Work-IDs: #19
````
<!--
Work-IDs: #10
-->
    Work-IDs: #11

Work-IDs: #12, #18
"""
        self.assertEqual(body_ids(body), [12, 18])

    def test_reject_missing_duplicate_or_malformed(self):
        for body in ("", "Work-IDs: #1\nWork-IDs: #2", "Work-IDs: #1\nWork-IDs: #unknown",
                     "Work-IDs: #2, #2", "Work-IDs: owner/repo#2", "> Work-IDs: #12",
                     "<!-- Work-IDs: #1 -->", "Work-IDs: #0"):
            with self.subTest(body=body), self.assertRaises(ValueError):
                body_ids(body)
        self.assertEqual(parse_refs(" #1, #3 "), [1, 3])

    def test_only_an_issue_in_the_expected_repo_qualifies(self):
        record = {"number": 7, "repository_url": "https://api.github.com/repos/owner/repo"}
        check_issue(record, 7, "Owner/Repo")
        for changed in ({"pull_request": {}}, {"number": 8},
                        {"repository_url": "https://api.github.com/repos/other/repo"}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                check_issue(record | changed, 7, "owner/repo")
