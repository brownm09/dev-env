#!/usr/bin/env python3
"""`_hookio.confirm_merge_via_gh` falls back to REST when GraphQL is rate-limited (dev-env#999).

Required when changing the non-cloud branch of `_hookio.confirm_merge_via_gh`, or `_gh_rest.pr_view`.
Run: `py -3 claude/scripts/tests/test_confirm_merge_rate_limit.py`

`subprocess.run` is replaced by an injected fake, so no real gh or git runs. The fake answers
`gh pr view` with GraphQL's rate-limit error (or another error), and `gh api` with canned REST
payloads. Every hook that confirms a merge (`usage-snapshot.py` and its five siblings) calls
`confirm_merge_via_gh`, so this covers them all.
"""
import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import _hookio  # noqa: E402

RATE_LIMIT = "GraphQL: API rate limit already exceeded for user ID 36768444.\n"


class FakeRun:
    def __init__(self, view_stderr, merged_at="2026-01-01T00:00:00Z"):
        self.view_stderr = view_stderr
        self.merged_at = merged_at
        self.calls = []

    def __call__(self, args, **kw):
        self.calls.append(list(args))
        ok = lambda out: subprocess.CompletedProcess(args, 0, out, "")  # noqa: E731
        if args[:3] == ["gh", "pr", "view"]:
            return subprocess.CompletedProcess(args, 1, "", self.view_stderr)
        if args[:3] == ["git", "remote", "get-url"]:
            return ok("https://github.com/o/r.git\n")
        if args[:2] == ["git", "branch"]:
            return ok("feat\n")
        if args[:2] == ["gh", "api"]:
            pr = {"number": 7, "html_url": "https://github.com/o/r/pull/7", "state": "closed",
                  "merged_at": self.merged_at}
            return ok(json.dumps([pr] if "/pulls?" in args[-1] else pr))
        raise AssertionError(f"unexpected call {args}")

    def rest_calls(self):
        return [c for c in self.calls if c[:2] == ["gh", "api"]]


class ConfirmMergeRateLimit(unittest.TestCase):
    def setUp(self):
        self._run = subprocess.run
        self._remote = os.environ.pop("CLAUDE_CODE_REMOTE", None)

    def tearDown(self):
        subprocess.run = self._run
        if self._remote is not None:
            os.environ["CLAUDE_CODE_REMOTE"] = self._remote

    def confirm(self, fake, pr_number, repo):
        subprocess.run = fake
        return _hookio.confirm_merge_via_gh(pr_number, repo, ".")

    def test_rate_limited_bare_form_confirms_via_rest(self):
        fake = FakeRun(RATE_LIMIT)
        self.assertEqual(self.confirm(fake, None, ""), 7)
        self.assertIn(["gh", "api", "repos/o/r/pulls/7"], fake.rest_calls())

    def test_rate_limited_explicit_number_confirms_via_rest(self):
        fake = FakeRun(RATE_LIMIT)
        self.assertEqual(self.confirm(fake, 7, "o/r"), 7)
        self.assertEqual(fake.rest_calls(), [["gh", "api", "repos/o/r/pulls/7"]])

    def test_rate_limited_but_not_merged_is_none(self):
        self.assertIsNone(self.confirm(FakeRun(RATE_LIMIT, merged_at=None), 7, "o/r"))

    def test_other_error_does_not_call_rest(self):
        fake = FakeRun("GraphQL: Could not resolve to a PullRequest\n")
        self.assertIsNone(self.confirm(fake, 7, "o/r"))
        self.assertEqual(fake.rest_calls(), [])


if __name__ == "__main__":
    unittest.main()
