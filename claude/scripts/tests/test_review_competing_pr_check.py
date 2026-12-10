#!/usr/bin/env python3
"""Pins /review's competing-PR check (Step 2h) and its merge-readiness default-branch compare.

Required when changing Step 2g, Step 2h or Step 3 of claude/skills/review/SKILL.md, or its
Notes bullet "Follow-up / merge-readiness checks" (dev-env#957).
Run: py -3 claude/scripts/tests/test_review_competing_pr_check.py

A review once ran in full on a PR another merged PR had already superseded, and the PR was one
merge away from silently reverting that decision. These checks keep the guard in the skill text.
"""
import os
import re
import sys

SKILL = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "..", "..", "skills", "review", "SKILL.md")

GH_LIST = ('gh pr list --repo <OWNER>/<REPO> --search "<N>" --state all '
           '--json number,title,state,mergedAt')


def _section(text, heading_re):
    """Return the body of the first `## ` section whose heading matches heading_re, or None."""
    m = re.search(r"^## " + heading_re + r".*$", text, re.M)
    if not m:
        return None
    nxt = re.search(r"^## ", text[m.end():], re.M)
    return text[m.end():m.end() + nxt.start()] if nxt else text[m.end():]


def check(text):
    """Return a list of failure messages; empty means every assertion holds."""
    fails = []
    pos = {}
    for step in ("2g", "2h", "3"):
        m = re.search(r"^## Step " + step + r" ", text, re.M)
        pos[step] = m.start() if m else None
    if None in pos.values():
        fails.append("missing heading(s): %s" % [k for k, v in pos.items() if v is None])
        return fails
    if not pos["2g"] < pos["2h"] < pos["3"]:
        fails.append("Step 2h is not between Step 2g and Step 3")

    g = _section(text, r"Step 2g ")
    if "Proceed to Step 2h." not in g:
        fails.append("Step 2g does not end with 'Proceed to Step 2h.'")

    h = _section(text, r"Step 2h — Competing-PR check")
    if h is None:
        fails.append("Step 2h is not the competing-PR check")
        return fails
    for needle, why in (
        (GH_LIST, "the gh pr list command"),
        ("closingIssuesReferences", "issue numbers from closingIssuesReferences"),
        ("DIFF_MODE", "the DIFF_MODE skip"),
        ("docs/adr?ref=", "the ADR directory listing on the default branch"),
        ("gh pr diff <N> --name-only", "the open-PR ADR comparison"),
        ("AskUserQuestion", "the open-competitor AskUserQuestion branch"),
        ("Stop (Recommended)", "Stop as the recommended option"),
        ("non-interactive session", "non-interactive sessions stop"),
        ("merged competitor", "the merged-competitor branch"),
        ("docs/adr/125-check-open-pr-before-implementing-issue.md", "the ADR-125 link"),
        ("stop before Step 3", "stopping before Step 3"),
        ("gh pr view <M>", "reading each candidate's closingIssuesReferences and body"),
        ("`Closes`, `Fixes` or `Resolves`", "the closing-keyword competitor definition"),
        ("only mentions N", "a mention alone is not a competitor"),
        ("**Review anyway**", "the override option"),
        ("short PR comment", "a visible comment when the review stops unanswered"),
        ("--no-comment", "the --no-comment fallback"),
        ("`gh pr list --repo <OWNER>/<REPO> --state open --json number`", "the open-PR enumeration"),
        ("leading digits", "how the ADR number is read"),
        ("defaultBranchRef", "the default-branch lookup"),
    ):
        if needle not in h:
            fails.append("Step 2h lacks %s (%r)" % (why, needle))

    notes = _section(text, r"Notes")
    bullet = re.search(r"^- \*\*Follow-up / merge-readiness checks:\*\*.*?(?=^- )", notes or "",
                       re.M | re.S)
    if not bullet:
        fails.append("merge-readiness bullet not found in Notes")
    elif not re.search(r"current default branch.*?git log <head>\.\.origin/<default-branch>",
                       bullet.group(0), re.S):
        fails.append("merge-readiness bullet lacks the default-branch comparison sentence")
    return fails


def main():
    with open(SKILL, encoding="utf-8") as f:
        text = f.read()
    fails = check(text)
    # Self-check: renaming the Step 2h heading must make the check fail.
    renamed = text.replace("## Step 2h — Competing-PR check", "## Step 2x — Competing-PR check")
    if renamed == text or not check(renamed):
        fails.append("self-check: renaming the Step 2h heading did not fail the check")
    for msg in fails:
        print("FAIL:", msg)
    if fails:
        return 1
    print("PASS: /review Step 2h competing-PR check and merge-readiness compare are in place")
    return 0


if __name__ == "__main__":
    sys.exit(main())
