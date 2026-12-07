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
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)

from _heartbeat_isolation import isolate_heartbeat  # noqa: E402

isolate_heartbeat()

import _gh_rest  # noqa: E402
import _signoff_gate as gate  # noqa: E402

HOOK = os.path.join(SCRIPTS, "pre-merge-findings-gate.py")
AUTO_HOOK = os.path.join(SCRIPTS, "pre-auto-merge-checkpoint-gate.py")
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


def carried_marker(sha, frm, mine=True, wrap=None):
    marker = f"<!-- design-signoff-carried: sha={sha} from={frm} -->"
    return {"viewerDidAuthor": mine,
            "body": (f"## Sign-off carried forward to `{sha[:7]}`\n\nYour approval of `{frm[:7]}` "
                     f"carries forward: review fixes only.\n\n{wrap(marker) if wrap else marker}")}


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

    def test_backtick_inside_a_real_comment_does_not_reach_past_it(self):
        # GitHub ends the comment at its first `-->`; the section after it is shown.
        body = ("<!-- template: wrap code in ` marks --> see `x`\n\n" + YES
                + "\n<!-- findings-disposed -->\n")
        self.assertIs(gate.required(body), True)

    def test_code_span_across_a_line_break_does_not_hide_the_section(self):
        body = "Intro `<!--\nopener` text.\n\n" + YES + "\n<!-- findings-disposed -->\n"
        self.assertIs(gate.required(body), True)

    def test_backticked_comment_opener_does_not_hide_the_section(self):
        # GitHub shows both as text; stripped as a real comment they would hide the section.
        body = "## Summary\nThe readout carries a `<!--` marker.\n\n" + YES + "\nSee `-->` in the skill.\n"
        self.assertIs(gate.required(body), True)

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

    def test_yes_hidden_in_an_html_comment_still_requires_sign_off(self):
        # Hiding text must never turn the check off: any reading's yes wins.
        self.assertIs(gate.required("<!--\n## Design sign-off\nRequired: yes\n-->\n## Summary\n"), True)

    def test_hidden_yes_beats_a_visible_no(self):
        body = NO + "\n<!--\n## Design sign-off\nRequired: yes — architecture\n-->\n"
        self.assertIs(gate.required(body), True)

    def test_scan_keeps_text_after_a_midline_opener_visible(self):
        # Review 4: a literal mid-line `<!--` plus a later backticked `-->` hid the section.
        visible, _ = gate.split_comments("Note: a <!-- here.\n\n" + YES + "\nUse `-->` to close.\n")
        self.assertIn("Required: yes", visible)

    def test_scan_reads_short_empty_comments(self):
        for opener in ("<!-->", "<!--->"):
            with self.subTest(opener=opener):
                visible, comments = gate.split_comments(f"x {opener}\n\n" + YES + "\n-->\n")
                self.assertEqual(comments, [opener])
                self.assertIn("Required: yes", visible)

    def test_inline_code_that_looks_like_a_fence_is_not_stripped(self):
        # A backtick fence's info string can't contain a backtick, so this line is inline code.
        self.assertIn("Required: yes", gate.strip_fences("```foo``` bar\n\n" + YES))

    def test_fence_misread_cannot_hide_the_section(self):
        # Review 5: GitHub shows these sections, but the fence pattern strips them; the body as
        # written still counts.
        for body in ("<!--\n```\n-->\n## Design sign-off\nRequired: yes\n```\n",
                     "- item\n  ```\n\n## Design sign-off\nRequired: yes\n\n```\n"):
            with self.subTest(body=body):
                self.assertIs(gate.required(body), True)

    def test_scan_keeps_an_inline_opener_inside_its_paragraph(self):
        # A mid-line `<!--` with no `-->` in its paragraph is plain text, as GitHub shows it.
        visible, comments = gate.split_comments("a <!-- b\n\nc --> d")
        self.assertEqual((visible, comments), ("a <!-- b\n\nc --> d", []))

    def test_scan_reads_block_and_short_comments(self):
        visible, comments = gate.split_comments("x <!--> y\n<!--\n\nhidden\n\n-->\nz")
        self.assertEqual(visible, "x  y\n\nz")
        self.assertEqual(comments, ["<!-->", "<!--\n\nhidden\n\n-->"])

    def test_fenced_yes_with_a_real_no_still_requires_sign_off(self):
        self.assertIs(gate.required(f"{FENCE}\n## Design sign-off\nRequired: yes\n{FENCE}\n\n" + NO), True)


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

    def test_ticked_box_with_crlf_line_endings_allows(self):
        # GitHub can store a comment edited on the web with CRLF line endings.
        c = readout(HEAD, True)
        c["body"] = c["body"].replace("\n", "\r\n")
        self.assertEqual(gate.decide(pr(YES.replace("\n", "\r\n"), [c])), (True, "signed off"))

    def test_backticked_html_comment_delimiters_in_the_quoted_review_allow(self):
        # The readout puts the box first; the review quoted below it may show `<!--` and `-->`.
        c = readout(HEAD, True, extra="\nMarkers look like `<!--` ... `-->`, e.g. `<!-- x -->`.\n")
        self.assertTrue(gate.decide(pr(YES, [c]))[0])

    def test_readout_with_decisions_and_folded_review_allows_only_when_ticked(self):
        # The layout the user asked for at PR #1463's first sign-off: decisions up front, the
        # review (with its own markers and backticked delimiters) folded into <details>.
        folded = ("\n## Design decisions\n#### 1. A checkbox is the record\n- **Tradeoff:** x\n\n"
                  "<details>\n<summary>Full review, findings disposition and tests</summary>\n\n"
                  "### Summary\nSee `<!--` and `-->`.\n\n"
                  "<!-- acceptance-criteria: issue=1 outcome=parsed total=1 met=1 -->\n\n</details>\n")
        self.assertEqual(gate.decide(pr(YES, [readout(HEAD, True, extra=folded)])), (True, "signed off"))
        self.assertFalse(gate.decide(pr(YES, [readout(HEAD, False, extra=folded)]))[0])

    def test_each_signoff_comment_is_scanned_once_and_others_not_at_all(self):
        # Review 4: long /review comments were scanned twice, risking the hook's timeout.
        calls, real = [], gate.split_comments
        review = {"viewerDidAuthor": True, "body": "| `a` | b |\n" * 2000}
        with mock.patch.object(gate, "split_comments", side_effect=lambda t: calls.append(t) or real(t)):
            self.assertTrue(gate.decide(pr(YES, [review, review, readout(HEAD, True)]))[0])
        self.assertEqual(len(calls), 2)  # the PR body, and the readout once

    # Known-bad: must be blocked.
    def test_required_without_readout_blocks(self):
        self.assertFalse(gate.decide(pr(YES))[0])

    def test_unticked_box_blocks(self):
        # The readout's other ticked task-list items must not count as the approval.
        self.assertFalse(gate.decide(pr(YES, [readout(HEAD, False)]))[0])

    def test_ticked_box_for_old_commit_blocks(self):
        self.assertFalse(gate.decide(pr(YES, [readout(OLD, True)]))[0])

    def test_readout_marker_quoted_in_backticks_blocks(self):
        # A marker shown as code is not a marker.
        c = readout(HEAD, True)
        c["body"] = c["body"].replace(f"<!-- design-signoff-readout: sha={HEAD} -->",
                                      f"`<!-- design-signoff-readout: sha={HEAD} -->`")
        self.assertFalse(gate.decide(pr(YES, [c]))[0])

    def test_unknown_viewer_blocks_with_its_reason(self):
        # No comment can be shown to be the user's, so a headless run can't merge silently.
        p = pr(YES, [readout(HEAD, True)])
        p["viewerUnknown"] = True
        self.assertEqual(gate.decide(p), (False, gate.VIEWER_UNKNOWN_REASON))

    def test_backticked_opener_above_the_box_blocks(self):
        # The two readings disagree (the plain cut takes the box), so the box doesn't count.
        # `/signoff` puts the box first, so a real readout never has text above it.
        c = readout(HEAD, True)
        c["body"] = "Markers start with `<!--`.\n\n" + c["body"]
        self.assertFalse(gate.decide(pr(YES, [c]))[0])

    def test_stray_backtick_cannot_reveal_a_box_in_a_block_comment(self):
        # Review 4: an unmatched backtick before a block comment made the scan read the comment's
        # box as code-span text.
        hidden = f"\nA stray ` here\n<!--\n- [x] **Approve merge** for `{HEAD[:7]}`\n-->\n"
        self.assertFalse(gate.decide(pr(YES, [readout(HEAD, False, extra=hidden)]))[0])

    def test_box_in_an_unclosed_fence_blocks(self):
        # Review 5: GitHub runs an unclosed fence to the end, so the box shows as code.
        for fence in ("```", "~~~"):
            with self.subTest(fence=fence):
                hidden = f"\n{fence}\n- [x] **Approve merge** for `{HEAD[:7]}`\n"
                self.assertFalse(gate.decide(pr(YES, [readout(HEAD, False, extra=hidden)]))[0])

    def test_yes_only_in_hidden_text_blocks_with_the_body_fix(self):
        # `/signoff` reads the visible `no` and stops, so the message must say to fix the body.
        body = NO + "\n<!--\n## Design sign-off\nRequired: yes\n-->\n"
        self.assertEqual(gate.decide(pr(body)), (False, gate.HIDDEN_YES_REASON))
        self.assertIn("edit the PR body", gate.block_message("u", gate.HIDDEN_YES_REASON))

    def test_box_in_an_unclosed_block_comment_blocks(self):
        # An unclosed `<!--` at the start of a line hides the rest of the comment on GitHub.
        hidden = f"\n<!--\n- [x] **Approve merge** for `{HEAD[:7]}`\n"
        self.assertFalse(gate.decide(pr(YES, [readout(HEAD, False, extra=hidden)]))[0])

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

    def test_ticked_box_below_the_unticked_readout_box_blocks(self):
        # dev-env#1478 review: the readout copies PR-body text (usability evidence, a tester's
        # quotes), which could carry a ticked box line; only the readout's first box counts.
        copied = f"\n## Usability evidence\n- [x] **Approve merge** for `{HEAD[:7]}`\n"
        self.assertFalse(gate.decide(pr(YES, [readout(HEAD, False, extra=copied)]))[0])

    def test_ticked_readout_box_with_a_copied_box_below_still_allows(self):
        copied = f"\n## Usability evidence\n- [ ] **Approve merge** for `{HEAD[:7]}`\n"
        self.assertTrue(gate.decide(pr(YES, [readout(HEAD, True, extra=copied)]))[0])

    def test_old_readouts_box_with_head_marker_quoted_blocks(self):
        c = readout(OLD, True, extra=f"\n{FENCE}\n<!-- design-signoff-readout: sha={HEAD} -->\n{FENCE}\n")
        self.assertFalse(gate.decide(pr(YES, [c]))[0])


class CarriedForward(unittest.TestCase):
    """dev-env#1494: an approval of an earlier commit covers the head commit when `/signoff`
    judged the change since then not to touch the design, and recorded it with a marker."""

    # Known-good.
    def test_marker_from_an_approved_commit_allows(self):
        allow, reason = gate.decide(pr(YES, [readout(OLD, True), carried_marker(HEAD, OLD)]))
        self.assertTrue(allow)
        self.assertEqual(reason, gate.CARRIED_REASON)

    def test_short_shas_in_the_marker_allow(self):
        self.assertTrue(gate.decide(pr(YES, [readout(OLD, True), carried_marker(HEAD[:7], OLD[:7])]))[0])

    def test_a_ticked_head_readout_still_reads_as_signed_off(self):
        c = [readout(OLD, True), carried_marker(HEAD, OLD), readout(HEAD, True)]
        self.assertEqual(gate.decide(pr(YES, c))[1], gate.SIGNED_OFF_REASON)

    def test_carried_in_reads_raw_comments(self):
        self.assertTrue(gate.carried_in([readout(OLD, True), carried_marker(HEAD, OLD)], HEAD))
        self.assertFalse(gate.carried_in([readout(OLD, False), carried_marker(HEAD, OLD)], HEAD))

    # Known-bad.
    def test_marker_alone_blocks(self):
        self.assertFalse(gate.decide(pr(YES, [carried_marker(HEAD, OLD)]))[0])

    def test_marker_from_an_unticked_readout_blocks(self):
        self.assertFalse(gate.decide(pr(YES, [readout(OLD, False), carried_marker(HEAD, OLD)]))[0])

    def test_marker_from_a_strangers_ticked_readout_blocks(self):
        c = [readout(OLD, True, mine=False), carried_marker(HEAD, OLD)]
        self.assertFalse(gate.decide(pr(YES, c))[0])

    def test_strangers_marker_blocks(self):
        c = [readout(OLD, True), carried_marker(HEAD, OLD, mine=False)]
        self.assertFalse(gate.decide(pr(YES, c))[0])

    def test_marker_for_another_commit_blocks(self):
        other = "1111111111111111111111111111111111111111"
        self.assertFalse(gate.decide(pr(YES, [readout(OLD, True), carried_marker(other, OLD)]))[0])

    def test_marker_quoted_in_a_fence_blocks(self):
        c = [readout(OLD, True), carried_marker(HEAD, OLD, wrap=lambda m: f"{FENCE}\n{m}\n{FENCE}")]
        self.assertFalse(gate.decide(pr(YES, c))[0])

    def test_marker_in_backticks_blocks(self):
        c = [readout(OLD, True), carried_marker(HEAD, OLD, wrap=lambda m: f"`{m}`")]
        self.assertFalse(gate.decide(pr(YES, c))[0])


def _hook_timeouts(scripts):
    """The `timeout` each named hook is wired with in claude/settings.shared.json."""
    with open(os.path.join(SCRIPTS, "..", "settings.shared.json"), encoding="utf-8") as f:
        settings = json.load(f)
    found = [h.get("timeout") for groups in settings["hooks"].values() for g in groups
             for h in g.get("hooks", []) if any(s in h.get("command", "") for s in scripts)]
    assert found and all(isinstance(t, (int, float)) for t in found), found
    return found


def run_hook(command, pr_json, cwd=None, hook=None):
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
        return subprocess.run([sys.executable, hook or HOOK], input=payload, capture_output=True,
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

    def test_merge_with_an_unreadable_target_blocks_with_the_fix(self):
        # dev-env#1465: the hook can't expand a variable, so it can't read the PR; it used to skip
        # (a REST merge) or fail open on a PR read that failed (`gh pr merge "$N"`, review finding).
        for cmd in ('gh api -X PUT "repos/o/r/pulls/$N/merge" -f merge_method=squash',
                    'gh api -X PUT "repos/o/r/pulls/${N}/merge"', 'gh api -X PUT "repos/o/r/pulls/$(cat n)/merge"',
                    'gh api -X PUT "repos/o/r/pulls/"$N"/merge"', 'gh api -X PUT "repos/$OWNER/r/pulls/5/merge"',
                    "gh api -X PUT repositories/123/pulls/5/merge",
                    "gh api -X PUT repos/o/r/pulls/5/merge; gh api -X PUT repos/o/r/pulls/$N/merge",
                    'gh pr merge "$N" --squash', "gh pr merge $N", 'gh pr merge 5 --repo "$R"',
                    "GH_REPO=$R gh pr merge 5",
                    # A merge path outside quotes that the endpoint parse doesn't follow.
                    "gh api -X PUT -F x=@repos/o/r/pulls/9/merge"):
            with self.subTest(cmd=cmd):
                r = run_hook(cmd, pr(NO))
                self.assertEqual(r.returncode, 2, r.stdout)
                self.assertIn("write them literally", r.stderr)
        # Re-review findings: a `%` in a branch name isn't a variable, and a query string on a
        # literal endpoint is still readable, so these reach the sign-off check.
        for cmd in ("gh pr merge feat/100%-fix --squash", "gh api -X PUT repos/o/r/pulls/1/merge?x=1"):
            with self.subTest(cmd=cmd):
                r = run_hook(cmd, pr(YES))
                self.assertNotIn("write them literally", r.stderr)
                self.assertIn("/signoff", r.stderr)

    def test_two_merges_in_one_command_block_with_the_fix(self):
        # dev-env#1474: the gate read only one of the PRs, so the other merged unchecked.
        for cmd in ("gh pr merge 5; gh api -X PUT repos/o/r/pulls/6/merge",
                    "gh api -X PUT repos/o/r/pulls/5/merge && gh api -X PUT repos/o/r/pulls/6/merge",
                    "gh pr merge 5 --squash && gh pr merge 6 --squash",
                    "gh pr merge 5 & gh pr merge 6"):
            with self.subTest(cmd=cmd):
                r = run_hook(cmd, pr(NO))
                self.assertEqual(r.returncode, 2, r.stdout)
                self.assertIn("one merge per command", r.stderr)
        # A `--help` isn't a merge, so the one real merge reaches the sign-off check.
        r = run_hook("gh pr merge --help; gh api -X PUT repos/o/r/pulls/6/merge", pr(YES))
        self.assertNotIn("one merge per command", r.stderr)
        self.assertIn("/signoff", r.stderr)

    def test_rest_read_or_field_mention_is_not_a_merge(self):
        # A GET of the merge path checks whether it merged; a PUT to another endpoint that only
        # mentions the path in a field value isn't a merge either (review finding).
        for cmd in ('gh api "repos/o/r/pulls/$N/merge"',
                    "gh api -X PUT repos/o/r/contents/x.md -f message='doc /pulls/$N/merge' -f content=YQ=="):
            with self.subTest(cmd=cmd):
                r = run_hook(cmd, pr(YES))
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_merge_in_a_subshell_or_if_block_is_gated(self):
        # dev-env#1468: neither gate ran on these.
        for cmd in ("(gh pr merge 1 --squash)", "if true; then gh pr merge 1; fi",
                    'gh pr merge 1 --squash --subject "docs (alias -h)"'):
            with self.subTest(cmd=cmd):
                r = run_hook(cmd, pr(YES))
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("/signoff", r.stderr)

    def test_gh_repo_and_attached_r_name_the_repo(self):
        # dev-env#1468: naming the repo makes an unfollowable cd irrelevant, so these reach the
        # sign-off check instead of the "can't follow the directory change" block.
        for cmd in ('cd "$X" && GH_REPO=o/r gh pr merge 1', 'cd "$X" && gh pr merge 1 -Ro/r'):
            with self.subTest(cmd=cmd):
                r = run_hook(cmd, pr(YES))
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("/signoff", r.stderr)
                self.assertNotIn("directory change", r.stderr)

    def test_auto_merge_in_a_subshell_is_gated(self):
        r = run_hook("(gh pr merge 1 --squash --auto)", pr(YES), hook=AUTO_HOOK)
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("[auto-merge-gate]", r.stderr)

    def test_findings_and_signoff_block_together(self):
        p = pr(YES, [{"viewerDidAuthor": True, "body": "<!-- review-findings: blocking=1 non_blocking=0 -->"}])
        r = run_hook("gh pr merge 1 --squash", p)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("merge-gate", r.stderr)
        self.assertIn("signoff-gate", r.stderr)

    def test_blocked_unattended_merge_says_to_remove_the_pending_label(self):
        p = pr(YES, [pending_marker(HEAD), {"viewerDidAuthor": True, "body": "<!-- review-findings: blocking=1 non_blocking=0 -->"}],
               ["signoff-pending"])
        r = run_hook("gh pr merge 1 --squash", p)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("--remove-label signoff-pending", r.stderr)

    def test_unattended_merge_without_other_blocks_has_no_stale_note(self):
        r = run_hook("gh pr merge 1 --squash", pr(YES, [pending_marker(HEAD)], ["signoff-pending"]))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("remove-label", r.stdout + r.stderr)

    def test_unknown_viewer_blocks_with_the_fix(self):
        p = pr(YES, [readout(HEAD, True)])
        p["viewerUnknown"] = True
        r = run_hook("gh pr merge 1 --squash", p)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("GET /user", r.stderr)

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
    """A failed GraphQL read is retried over REST before the gate gives up, within the hook's timeout."""

    def setUp(self):
        self.mod = _load_findings_gate()
        saved = os.environ.pop("MERGE_GATE_TEST_JSON", None)
        if saved is not None:
            self.addCleanup(os.environ.__setitem__, "MERGE_GATE_TEST_JSON", saved)
        self.rest_calls = []

        def rest(cmd, cwd, deadline=None):
            self.rest_calls.append(deadline)
            return {"number": 1}
        # The gate shares these modules with the rest of the suite, so every patch is undone.
        for target, name, value in ((self.mod._gh_rest, "pr_view_from_cmd", rest),
                                    (self.mod._gh_rest, "is_cloud", lambda: False)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def patch_run(self, fake):
        p = mock.patch.object(self.mod.subprocess, "run", fake)
        p.start()
        self.addCleanup(p.stop)

    def test_graphql_failure_retries_over_rest_within_the_budget(self):
        self.patch_run(lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "API rate limit exceeded"))
        start = time.monotonic()
        self.assertEqual(self.mod._fetch_pr_json(["gh", "pr", "view", "1"], None), {"number": 1})
        self.assertEqual(len(self.rest_calls), 1)
        # The retry's deadline leaves room under each gate's hook timeout for interpreter start-up.
        for timeout in _hook_timeouts(("pre-merge-findings-gate.py", "pre-auto-merge-checkpoint-gate.py")):
            self.assertLessEqual(self.rest_calls[0] - start, timeout - 5)

    def test_graphql_timeout_is_not_retried(self):
        def slow(*a, **k):
            raise subprocess.TimeoutExpired(a[0], k.get("timeout"))
        self.patch_run(slow)
        self.assertIsNone(self.mod._fetch_pr_json(["gh", "pr", "view", "1"], None))
        self.assertEqual(self.rest_calls, [])

    def test_rest_merge_reads_over_rest_only(self):
        # A recorder, not self.fail: _fetch_pr_json catches every exception, which would hide it.
        runs = []
        self.patch_run(lambda *a, **k: runs.append(a) or subprocess.CompletedProcess(a, 0, "{}", ""))
        self.assertEqual(self.mod._fetch_pr_json(["gh", "pr", "view", "1"], None, rest=True), {"number": 1})
        self.assertEqual(runs, [])
        self.assertEqual(len(self.rest_calls), 1)


class MergeDir(unittest.TestCase):
    """Which directory the merge's PR is read from."""

    def setUp(self):
        self.mod = _load_findings_gate()
        self.session = tempfile.mkdtemp()
        self.other = tempfile.mkdtemp()
        self.addCleanup(os.rmdir, self.session)
        self.addCleanup(os.rmdir, self.other)

    def test_cd_before_gh_pr_merge_is_followed(self):
        cmd = f'cd "{self.other}" && gh pr merge --squash'
        self.assertEqual(os.path.normcase(self.mod._merge_dir(cmd, self.session, False)),
                         os.path.normcase(self.other))

    def test_git_bash_drive_path_is_translated(self):
        drive, rest = os.path.splitdrive(self.other)
        if not drive:
            self.skipTest("Windows drive paths only")
        cmd = f"cd /{drive[0].lower()}{rest.replace(os.sep, '/')} && gh pr merge 5 --squash"
        self.assertEqual(os.path.normcase(self.mod._merge_dir(cmd, self.session, False)),
                         os.path.normcase(self.other))

    def test_home_is_expanded(self):
        self.assertEqual(os.path.normcase(self.mod._merge_dir("cd ~ && gh pr merge 5", self.session, False)),
                         os.path.normcase(os.path.expanduser("~")))

    def test_cd_this_hook_cant_follow_is_unresolved(self):
        # Reading the session repo instead would check an unrelated PR with the same number.
        for cmd in ("cd /c/no/such/dir && gh pr merge 5 --squash",
                    "cd ~/no-such-dir && gh pr merge 5",
                    'cd "$REPO" && gh pr merge 5',
                    "cd - && gh pr merge 5",
                    "cd /c/no/such/dir ; gh pr merge 5",
                    "cd /c/no/such/dir\ngh pr merge 5",
                    # A real directory, but the `cd` may not run.
                    f'if cd "{self.other}"; then gh pr merge 5; fi',
                    f'cd /c/no/such/dir || cd "{self.other}"; gh pr merge 5'):
            with self.subTest(cmd=cmd):
                self.assertIs(self.mod._merge_dir(cmd, self.session, False), self.mod.UNRESOLVED_DIR)

    def test_cd_in_a_subshell_lasts_until_it_closes(self):
        # Review finding: `(cd X && gh pr merge 5)` merges in X and was blocked; a subshell that
        # closes before the merge leaves the session directory.
        self.assertEqual(self.mod._merge_dir(f'(cd "{self.other}" && gh pr merge 5)', self.session, False),
                         self.other)
        self.assertEqual(self.mod._merge_dir(f'(cd "{self.other}" && ls) && gh pr merge 5', self.session, False),
                         self.session)

    def test_chained_directory_changes_apply_in_order(self):
        # Review 5: a relative cd after another resolved against the session directory.
        parent, name = os.path.split(self.other)
        for cmd in (f'cd "{parent}" && cd {name} && gh pr merge 5',
                    f'cd "$X"; cd "{self.other}" && gh pr merge 5'):
            with self.subTest(cmd=cmd):
                self.assertEqual(os.path.normcase(self.mod._merge_dir(cmd, self.session, False)),
                                 os.path.normcase(self.other))

    def test_other_directory_commands_are_followed(self):
        # Review 5: these were ignored, so the session repo's PR was read.
        for cmd in (f'Set-Location "{self.other}"; gh pr merge 5',
                    f'pushd "{self.other}" && gh pr merge 5',
                    f'builtin cd "{self.other}" && gh pr merge 5',
                    f'cd "{self.other}" 2>/dev/null && gh pr merge 5',
                    f'cd -P "{self.other}" && gh pr merge 5'):
            with self.subTest(cmd=cmd):
                self.assertEqual(os.path.normcase(self.mod._merge_dir(cmd, self.session, False)),
                                 os.path.normcase(self.other))

    def test_directory_commands_this_hook_cant_follow_are_unresolved(self):
        for cmd in (f'cd "{self.other}" && popd && gh pr merge 5',
                    "pushd && gh pr merge 5",
                    f'Set-Location -Path "{self.other}"; gh pr merge 5'):
            with self.subTest(cmd=cmd):
                self.assertIs(self.mod._merge_dir(cmd, self.session, False), self.mod.UNRESOLVED_DIR)

    def test_text_that_only_mentions_cd_is_not_a_cd(self):
        # Review 4: the old regex matched these and skipped every merge check.
        for cmd in ('git commit -m "run cd build; make" && gh pr merge 5',
                    "echo abcd foo; gh pr merge 5",
                    "cat <<'EOF'\ncd /c/no/such/dir\nEOF\ngh pr merge 5"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.mod._merge_dir(cmd, self.session, False), self.session)

    def test_merge_that_names_its_repo_ignores_the_cd(self):
        # The directory doesn't decide which PR these merge, so the read goes ahead.
        for cmd, rest in (('cd "$REPO" && gh pr merge https://github.com/o/r/pull/5', False),
                          ('cd "$REPO" && gh pr merge 5 --repo o/r', False),
                          ("cd $X && gh api -X PUT repos/o/r/pulls/5/merge", True)):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.mod._merge_dir(cmd, self.session, rest), self.session)

    def test_unresolved_cd_blocks_with_the_fix(self):
        r = run_hook("cd /c/no/such/dir && gh pr merge 1 --squash", pr(NO))
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("name the PR by URL", r.stderr)

    def test_unresolved_cd_with_a_named_repo_is_read(self):
        r = run_hook('cd "$REPO" && gh pr merge https://github.com/o/r/pull/1 --squash', pr(YES))
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("/signoff", r.stderr)

    def test_auto_merge_gate_blocks_on_an_unresolved_cd(self):
        r = run_hook("cd /c/no/such/dir && gh pr merge 1 --squash --auto", pr(YES), hook=AUTO_HOOK)
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("[auto-merge-gate] BLOCKED", r.stderr)
        self.assertIn("name the PR by URL", r.stderr)

    def test_cd_after_a_rest_merge_is_ignored(self):
        cmd = (f'gh api -X PUT "repos/{{owner}}/{{repo}}/pulls/5/merge" -f merge_method=squash '
               f'&& cd "{self.other}" && git fetch')
        self.assertEqual(self.mod._merge_dir(cmd, self.session, True), self.session)

    def test_cd_before_a_rest_merge_is_followed(self):
        cmd = f'cd "{self.other}" && gh api -X PUT "repos/{{owner}}/{{repo}}/pulls/5/merge"'
        self.assertEqual(os.path.normcase(self.mod._merge_dir(cmd, self.session, True)),
                         os.path.normcase(self.other))


class RestFields(unittest.TestCase):
    """Cloud sessions and REST merges read the PR over REST; the check needs these fields from it."""

    def test_head_sha_labels_and_viewer_authorship(self):
        def fake_api(path, cwd, paginate=False, deadline=None):
            if path == "user":
                return {"login": "me"}
            if path.endswith("/comments?per_page=100"):
                return [{"body": "a", "user": {"login": "me"}}, {"body": "b", "user": {"login": "stranger"}}]
            return {"number": 1, "html_url": "u", "body": "b", "state": "open", "merged_at": None,
                    "head": {"sha": HEAD}, "labels": [{"name": "signoff-pending", "color": "x"}]}

        with mock.patch.object(_gh_rest, "_api", fake_api):
            out = _gh_rest.pr_view("https://github.com/o/r/pull/1", None, None,
                                   {"body", "comments", "headRefOid", "labels"})
        self.assertEqual(out["headRefOid"], HEAD)
        self.assertEqual(out["labels"], [{"name": "signoff-pending"}])
        self.assertEqual([c["viewerDidAuthor"] for c in out["comments"]], [True, False])

    def test_unreadable_viewer_keeps_the_read_and_counts_no_comment_as_mine(self):
        # A token that can't read GET /user must not turn off the findings check over REST.
        def fake_api(path, cwd, paginate=False, deadline=None):
            if path == "user":
                raise RuntimeError("Resource not accessible by integration (HTTP 403)")
            if path.endswith("/comments?per_page=100"):
                return [{"body": "<!-- review-findings: blocking=1 non_blocking=0 -->", "user": {"login": "me"}}]
            return {"number": 1, "html_url": "u", "body": "b", "state": "open", "merged_at": None,
                    "head": {"sha": HEAD}, "labels": []}

        with mock.patch.object(_gh_rest, "_api", fake_api):
            out = _gh_rest.pr_view("https://github.com/o/r/pull/1", None, None, {"body", "comments"})
        self.assertIsNotNone(out)
        self.assertEqual([c["viewerDidAuthor"] for c in out["comments"]], [False])
        self.assertIs(out["viewerUnknown"], True)

    def test_viewer_lookup_rate_limit_or_not_found_fails_the_read(self):
        # Review 4: only GitHub's "Resource not accessible" refusal means an unknown viewer.
        for err in ("API rate limit exceeded for user (HTTP 403)", "Not Found (HTTP 404)"):
            def fake_api(path, cwd, paginate=False, deadline=None, err=err):
                if path == "user":
                    raise RuntimeError(err)
                if path.endswith("/comments?per_page=100"):
                    return []
                return {"number": 1, "html_url": "u", "body": YES, "state": "open", "merged_at": None,
                        "head": {"sha": HEAD}, "labels": []}

            with self.subTest(err=err), mock.patch.object(_gh_rest, "_api", fake_api):
                self.assertIsNone(_gh_rest.pr_view("https://github.com/o/r/pull/1", None, None,
                                                   {"body", "comments"}))

    def test_viewer_lookup_timeout_fails_the_read(self):
        # A slow read must reach the "could not read" advisory, not a false "no approval" block.
        def fake_api(path, cwd, paginate=False, deadline=None):
            if path == "user":
                raise TimeoutError("read deadline passed")
            if path.endswith("/comments?per_page=100"):
                return [readout(HEAD, True)]
            return {"number": 1, "html_url": "u", "body": YES, "state": "open", "merged_at": None,
                    "head": {"sha": HEAD}, "labels": []}

        with mock.patch.object(_gh_rest, "_api", fake_api):
            self.assertIsNone(_gh_rest.pr_view("https://github.com/o/r/pull/1", None, None, {"body", "comments"}))

    def test_passed_deadline_ends_the_read(self):
        # A recorder, not self.fail: pr_view catches every exception, which would hide it.
        runs = []

        def fake(*a, **k):
            runs.append(a[0])
            return subprocess.CompletedProcess(a[0], 0, '{"number": 1}', "")
        with mock.patch.object(_gh_rest.subprocess, "run", fake):
            self.assertIsNone(_gh_rest.pr_view("https://github.com/o/r/pull/1", None, None, {"body"},
                                               deadline=time.monotonic() - 1))
            # The git calls for a branch ref honour the deadline too.
            self.assertIsNone(_gh_rest.pr_view(None, None, None, {"body"}, deadline=time.monotonic() - 1))
        self.assertEqual(runs, [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
