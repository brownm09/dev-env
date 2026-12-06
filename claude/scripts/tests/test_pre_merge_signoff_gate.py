#!/usr/bin/env python3
"""Tests for pre-merge-signoff-gate.py, the design sign-off merge gate (dev-env#1459, ADR-170).

Required when changing `pre-merge-signoff-gate.py`, the readout, checkbox or `design-signoff` marker format in `claude/skills/signoff/SKILL.md`, the `## Design sign-off` section format, or `_gh_rest.pr_view`'s headRefOid/labels fields.
Run: `py -3 claude/scripts/tests/test_pre_merge_signoff_gate.py`

Calibration corpus for the gate (ADR-144): the known-good bodies below must be allowed, the
known-bad ones blocked. End-to-end cases drive the real hook through pre-merge-findings-gate's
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

HOOK = os.path.join(SCRIPTS, "pre-merge-signoff-gate.py")
_spec = importlib.util.spec_from_file_location("pre_merge_signoff_gate", HOOK)
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)

HEAD = "0123456789abcdef0123456789abcdef01234567"
OLD = "fedcba9876543210fedcba9876543210fedcba98"
YES = "## Summary\nx\n\n## Design sign-off\n\nRequired: yes — architecture: new hook\n\n## Testing\nok\n"
NO = "## Design sign-off\nRequired: no — docs only\n"


def readout(sha, ticked):
    box = "x" if ticked else " "
    return {"body": (f"## Sign-off readout for `{sha[:7]}`\n\n- [{box}] **Approve merge** for `{sha[:7]}`\n\n"
                     f"<!-- design-signoff-readout: sha={sha} -->\n\n### Review\n- [x] unrelated task\n")}


def pending_marker(sha):
    return {"body": f"Design sign-off: pending.\n\n<!-- design-signoff: sha={sha} outcome=pending -->"}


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

    def test_missing_section(self):
        self.assertIsNone(gate.required("## Summary\nRequired: yes\n"))

    def test_required_line_in_a_later_section_is_ignored(self):
        self.assertIsNone(gate.required("## Design sign-off\nTBD\n\n## Notes\nRequired: yes\n"))

    def test_empty_body(self):
        self.assertIsNone(gate.required(None))


class Decide(unittest.TestCase):
    # Known-good: must be allowed.
    def test_no_classification_allows(self):
        self.assertTrue(gate.decide(pr("## Summary\nfix\n"))[0])

    def test_not_required_allows(self):
        self.assertTrue(gate.decide(pr(NO))[0])

    def test_ticked_box_for_head_allows(self):
        self.assertTrue(gate.decide(pr(YES, [readout(HEAD, True)]))[0])

    def test_ticked_box_with_capital_x_allows(self):
        body = readout(HEAD, True)["body"].replace("- [x] **Approve", "- [X] **Approve")
        self.assertTrue(gate.decide(pr(YES, [{"body": body}]))[0])

    def test_short_sha_readout_allows(self):
        self.assertTrue(gate.decide(pr(YES, [{"body": readout(HEAD, True)["body"].replace(HEAD, HEAD[:7])}]))[0])

    def test_pending_with_label_allows(self):
        self.assertTrue(gate.decide(pr(YES, [pending_marker(HEAD)], ["signoff-pending"]))[0])

    def test_ticked_after_pending_allows_without_label(self):
        self.assertTrue(gate.decide(pr(YES, [pending_marker(HEAD), readout(HEAD, True)]))[0])

    # Known-bad: must be blocked.
    def test_required_without_readout_blocks(self):
        self.assertFalse(gate.decide(pr(YES))[0])

    def test_unticked_box_blocks(self):
        # The readout's other ticked task-list items must not count as the approval.
        self.assertFalse(gate.decide(pr(YES, [readout(HEAD, False)]))[0])

    def test_ticked_box_for_old_commit_blocks(self):
        self.assertFalse(gate.decide(pr(YES, [readout(OLD, True)]))[0])

    def test_ticked_box_without_readout_marker_blocks(self):
        self.assertFalse(gate.decide(pr(YES, [{"body": "- [x] **Approve merge** for `0123456`"}]))[0])

    def test_pending_without_label_blocks(self):
        self.assertFalse(gate.decide(pr(YES, [pending_marker(HEAD)]))[0])

    def test_pending_for_old_commit_blocks(self):
        self.assertFalse(gate.decide(pr(YES, [pending_marker(OLD)], ["signoff-pending"]))[0])

    def test_missing_head_sha_blocks(self):
        self.assertFalse(gate.decide(pr(YES, [readout(HEAD, True)], head=""))[0])


def run_hook(command, pr_json):
    with tempfile.TemporaryDirectory() as d:
        env = dict(os.environ)
        if pr_json == "FAIL":
            env["MERGE_GATE_TEST_JSON"] = "FAIL"
        else:
            path = os.path.join(d, "pr.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(pr_json, f)
            env["MERGE_GATE_TEST_JSON"] = path
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": d})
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

    def test_gh_failure_fails_open_with_advisory(self):
        r = run_hook("gh pr merge 1 --squash", "FAIL")
        self.assertEqual(r.returncode, 0)
        self.assertIn("signoff-gate", r.stdout)

    def test_non_merge_command_ignored(self):
        r = run_hook("gh pr view 1", pr(YES))
        self.assertEqual(r.returncode, 0)

    def test_merge_help_ignored(self):
        r = run_hook("gh pr merge --help", pr(YES))
        self.assertEqual(r.returncode, 0)


class RestFields(unittest.TestCase):
    """Cloud sessions read the PR over REST; the gate needs headRefOid and labels from it."""

    def test_head_sha_and_labels(self):
        calls = []

        def fake_api(path, cwd, paginate=False):
            calls.append(path)
            if path.endswith("/comments?per_page=100"):
                return []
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


if __name__ == "__main__":
    unittest.main(verbosity=1)
