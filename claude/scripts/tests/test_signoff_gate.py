#!/usr/bin/env python3
"""Tests for the design sign-off check (dev-env#1459, ADR-170): `_signoff_gate.py`, run by the merge gate.

Required when changing `_signoff_gate.py`, the sign-off parts of `pre-merge-findings-gate.py`, the readout, checkbox or `design-signoff` marker format in `claude/skills/signoff/SKILL.md`, the `## Design sign-off` section format, or `_gh_rest.pr_view`'s headRefOid/labels/viewerDidAuthor fields.
Run: `py -3 claude/scripts/tests/test_signoff_gate.py`

Calibration corpus for the check (ADR-144): the known-good PRs below must be allowed, the known-bad
ones blocked. The known-bad set includes each way PR #1463's review found to release the merge
without the user's own ticked box. End-to-end cases drive `pre-merge-findings-gate.py` through its
MERGE_GATE_TEST_JSON seam, so no gh runs.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)

from _heartbeat_isolation import isolate_heartbeat  # noqa: E402

isolate_heartbeat()

import _gh_rest  # noqa: E402
import _signoff_gate as gate  # noqa: E402

HOOK = os.path.join(SCRIPTS, "pre-merge-findings-gate.py")
HEAD = "0123456789abcdef0123456789abcdef01234567"
OLD = "fedcba9876543210fedcba9876543210fedcba98"
YES = "## Summary\nx\n\n## Design sign-off\n\nRequired: yes — architecture: new hook\n\n## Testing\nok\n"
NO = "## Design sign-off\nRequired: no — docs only\n"
FENCE = "```"


def readout(sha, ticked, mine=True, extra=""):
    box = "x" if ticked else " "
    return {"viewerDidAuthor": mine,
            "body": (f"## Sign-off readout for `{sha[:7]}`\n\n- [{box}] **Approve merge** for `{sha[:7]}`\n\n"
                     f"<!-- design-signoff-readout: sha={sha} -->\n\n### Review\n- [x] unrelated task\n{extra}")}


def pending_marker(sha, mine=True):
    return {"viewerDidAuthor": mine,
            "body": f"Design sign-off: pending.\n\n<!-- design-signoff: sha={sha} outcome=pending -->"}


def pr(body, comments=(), labels=(), head=HEAD):
    return {"body": body, "comments": list(comments), "labels": [{"name": n} for n in labels],
            "headRefOid": head, "url": "https://github.com/o/r/pull/1", "number": 1}


class Required(unittest.TestCase):
    def test_yes_with_dash_reason(self):
        self.assertIs(gate.required(YES), True)

    def test_no(self):
        self.assertIs(gate.required(NO), False)

    def test_bold_and_bullet_forms(self):
        self.assertIs(gate.required("### Design sign-off\n- **Required:** yes (ui-ux)\n"), True)

    def test_backticked_value(self):
        self.assertIs(gate.required("## Design sign-off\nRequired: `yes` — ui-ux\n"), True)

    def test_missing_section(self):
        self.assertIsNone(gate.required("## Summary\nRequired: yes\n"))

    def test_required_line_in_a_later_section_is_ignored(self):
        self.assertIsNone(gate.required("## Design sign-off\nTBD\n\n## Notes\nRequired: yes\n"))

    def test_empty_body(self):
        self.assertIsNone(gate.required(None))

    def test_fenced_example_before_the_real_section_is_ignored(self):
        body = f"## How\n{FENCE}\n## Design sign-off\nRequired: no — example\n{FENCE}\n\n" + YES
        self.assertIs(gate.required(body), True)

    def test_hash_line_inside_a_fence_does_not_end_the_section(self):
        body = f"## Design sign-off\n{FENCE}sh\n# a comment\n{FENCE}\nRequired: yes — architecture\n"
        self.assertIs(gate.required(body), True)

    def test_section_inside_an_html_comment_is_ignored(self):
        self.assertIsNone(gate.required("<!--\n## Design sign-off\nRequired: yes\n-->\n## Summary\n"))


class Decide(unittest.TestCase):
    # Known-good: must be allowed.
    def test_no_classification_allows(self):
        self.assertTrue(gate.decide(pr("## Summary\nfix\n"))[0])

    def test_not_required_allows(self):
        self.assertTrue(gate.decide(pr(NO))[0])

    def test_ticked_box_for_head_allows(self):
        self.assertTrue(gate.decide(pr(YES, [readout(HEAD, True)]))[0])

    def test_ticked_box_with_capital_x_allows(self):
        c = readout(HEAD, True)
        c["body"] = c["body"].replace("- [x] **Approve", "- [X] **Approve")
        self.assertTrue(gate.decide(pr(YES, [c]))[0])

    def test_full_sha_in_box_and_marker_allows(self):
        c = readout(HEAD, True)
        c["body"] = c["body"].replace(f"for `{HEAD[:7]}`", f"for `{HEAD}`")
        self.assertTrue(gate.decide(pr(YES, [c]))[0])

    def test_pending_with_label_allows(self):
        self.assertTrue(gate.decide(pr(YES, [pending_marker(HEAD)], ["signoff-pending"]))[0])

    def test_ticked_after_pending_allows_without_label(self):
        self.assertTrue(gate.decide(pr(YES, [pending_marker(HEAD), readout(HEAD, True)]))[0])

    def test_string_labels_do_not_crash(self):
        p = pr(YES, [pending_marker(HEAD)])
        p["labels"] = ["signoff-pending"]
        self.assertTrue(gate.decide(p)[0])

    # Known-bad: must be blocked.
    def test_required_without_readout_blocks(self):
        self.assertFalse(gate.decide(pr(YES))[0])

    def test_unticked_box_blocks(self):
        # The readout's other ticked task-list items must not count as the approval.
        self.assertFalse(gate.decide(pr(YES, [readout(HEAD, False)]))[0])

    def test_ticked_box_for_old_commit_blocks(self):
        self.assertFalse(gate.decide(pr(YES, [readout(OLD, True)]))[0])

    def test_ticked_box_without_readout_marker_blocks(self):
        c = {"viewerDidAuthor": True, "body": f"- [x] **Approve merge** for `{HEAD[:7]}`"}
        self.assertFalse(gate.decide(pr(YES, [c]))[0])

    def test_pending_without_label_blocks(self):
        self.assertFalse(gate.decide(pr(YES, [pending_marker(HEAD)]))[0])

    def test_pending_for_old_commit_blocks(self):
        self.assertFalse(gate.decide(pr(YES, [pending_marker(OLD)], ["signoff-pending"]))[0])

    def test_missing_head_sha_blocks(self):
        self.assertFalse(gate.decide(pr(YES, [readout(HEAD, True)], head=""))[0])

    def test_strangers_ticked_readout_blocks(self):
        self.assertFalse(gate.decide(pr(YES, [readout(HEAD, True, mine=False)]))[0])

    def test_comment_without_author_field_blocks(self):
        c = readout(HEAD, True)
        del c["viewerDidAuthor"]
        self.assertFalse(gate.decide(pr(YES, [c]))[0])

    def test_strangers_pending_marker_blocks(self):
        self.assertFalse(gate.decide(pr(YES, [pending_marker(HEAD, mine=False)], ["signoff-pending"]))[0])

    def test_box_quoted_in_a_fence_blocks(self):
        quoted = f"\n{FENCE}\n- [x] **Approve merge** for `{HEAD[:7]}`\n{FENCE}\n"
        self.assertFalse(gate.decide(pr(YES, [readout(HEAD, False, extra=quoted)]))[0])

    def test_box_inside_an_html_comment_blocks(self):
        hidden = f"\n<!--\n- [x] **Approve merge** for `{HEAD[:7]}`\n-->\n"
        self.assertFalse(gate.decide(pr(YES, [readout(HEAD, False, extra=hidden)]))[0])

    def test_lookalike_lines_block(self):
        for line in ("- [x] Approve merge: NOT yet, holding",
                     f"- [x] **Approve merge-later** for `{HEAD[:7]}`",
                     "- [x] **Approve merge**"):
            with self.subTest(line=line):
                self.assertFalse(gate.decide(pr(YES, [readout(HEAD, False, extra=f"\n{line}\n")]))[0])

    def test_old_readouts_box_with_head_marker_quoted_blocks(self):
        c = readout(OLD, True, extra=f"\n{FENCE}\n<!-- design-signoff-readout: sha={HEAD} -->\n{FENCE}\n")
        self.assertFalse(gate.decide(pr(YES, [c]))[0])


def run_hook(command, pr_json, cwd=None):
    with tempfile.TemporaryDirectory() as d:
        env = dict(os.environ)
        if pr_json == "FAIL":
            env["MERGE_GATE_TEST_JSON"] = "FAIL"
        else:
            path = os.path.join(d, "pr.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(pr_json, f)
            env["MERGE_GATE_TEST_JSON"] = path
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd or d})
        return subprocess.run([sys.executable, HOOK], input=payload, capture_output=True,
                              text=True, encoding="utf-8", env=env, timeout=60)


class EndToEnd(unittest.TestCase):
    def test_blocks_required_without_signoff(self):
        r = run_hook("gh pr merge 1 --squash", pr(YES))
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("/signoff", r.stderr)

    def test_allows_signed_off(self):
        r = run_hook("gh pr merge 1 --squash", pr(YES, [readout(HEAD, True)]))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_rest_merge_is_gated(self):
        r = run_hook("gh api -X PUT repos/o/r/pulls/1/merge -f merge_method=squash", pr(YES))
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("/signoff", r.stderr)

    def test_findings_and_signoff_block_together(self):
        p = pr(YES, [{"body": "<!-- review-findings: blocking=1 non_blocking=0 -->"}])
        r = run_hook("gh pr merge 1 --squash", p)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("merge-gate", r.stderr)
        self.assertIn("signoff-gate", r.stderr)

    def test_gh_failure_fails_open_with_advisory(self):
        r = run_hook("gh pr merge 1 --squash", "FAIL")
        self.assertEqual(r.returncode, 0)
        self.assertIn("Design sign-off", r.stdout)

    def test_internal_error_fails_open_with_a_message(self):
        r = run_hook("gh pr merge 1 --squash", pr(YES, [None]))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Internal error", r.stdout)

    def test_signoff_check_error_fails_open_with_a_message(self):
        r = run_hook("gh pr merge 1 --squash", pr(YES, [readout(HEAD, True)], head=12345))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("[signoff-gate] Internal error", r.stdout)

    def test_non_merge_command_ignored(self):
        r = run_hook("gh pr view 1", pr(YES))
        self.assertEqual(r.returncode, 0)

    def test_merge_help_ignored(self):
        r = run_hook("gh pr merge --help", pr(YES))
        self.assertEqual(r.returncode, 0)


def _load_findings_gate():
    spec = importlib.util.spec_from_file_location("pre_merge_findings_gate", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Fetch(unittest.TestCase):
    """A failed GraphQL read is retried over REST before the gate gives up."""

    def setUp(self):
        self.mod = _load_findings_gate()
        self.saved = os.environ.pop("MERGE_GATE_TEST_JSON", None)
        self.addCleanup(lambda: self.saved is not None and os.environ.__setitem__("MERGE_GATE_TEST_JSON", self.saved))
        self.rest_calls = []
        self.mod._gh_rest.pr_view_from_cmd = lambda cmd, cwd: self.rest_calls.append(cmd) or {"number": 1}
        self.mod._gh_rest.is_cloud = lambda: False

    def test_graphql_failure_retries_over_rest(self):
        self.mod.subprocess.run = lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "API rate limit exceeded")
        self.assertEqual(self.mod._fetch_pr_json(["gh", "pr", "view", "1"], None), {"number": 1})
        self.assertEqual(len(self.rest_calls), 1)

    def test_rest_merge_reads_over_rest_only(self):
        self.mod.subprocess.run = lambda *a, **k: self.fail("gh pr view must not run for a REST merge")
        self.assertEqual(self.mod._fetch_pr_json(["gh", "pr", "view", "1"], None, rest=True), {"number": 1})


class RestFields(unittest.TestCase):
    """Cloud sessions and REST merges read the PR over REST; the check needs these fields from it."""

    def test_head_sha_labels_and_viewer_authorship(self):
        def fake_api(path, cwd, paginate=False):
            if path == "user":
                return {"login": "me"}
            if path.endswith("/comments?per_page=100"):
                return [{"body": "a", "user": {"login": "me"}}, {"body": "b", "user": {"login": "stranger"}}]
            return {"number": 1, "html_url": "u", "body": "b", "state": "open", "merged_at": None,
                    "head": {"sha": HEAD}, "labels": [{"name": "signoff-pending", "color": "x"}]}

        orig = _gh_rest._api
        _gh_rest._api = fake_api
        try:
            out = _gh_rest.pr_view("https://github.com/o/r/pull/1", None, None,
                                   {"body", "comments", "headRefOid", "labels"})
        finally:
            _gh_rest._api = orig
        self.assertEqual(out["headRefOid"], HEAD)
        self.assertEqual(out["labels"], [{"name": "signoff-pending"}])
        self.assertEqual([c["viewerDidAuthor"] for c in out["comments"]], [True, False])


if __name__ == "__main__":
    unittest.main(verbosity=1)
