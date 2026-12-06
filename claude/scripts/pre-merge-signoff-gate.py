#!/usr/bin/env python3
"""Claude Code PreToolUse hook: design sign-off merge gate (ADR-170, dev-env#1459).

Purpose: PreToolUse (Bash, PowerShell) on `gh pr merge`; blocks a design or UI/UX PR the user
hasn't signed off on.

Blocks `gh pr merge` when the PR body's `## Design sign-off` section says `Required: yes` and the
user hasn't signed off on the head commit. `/signoff` posts a readout comment on the PR carrying

    - [ ] **Approve merge** for `<sha7>`
    <!-- design-signoff-readout: sha=<head commit> -->

The approval is that box ticked: by the user on the PR page, or by `/signoff` when the user picks
Approve merge in its dialog, so both ways leave the same record. When no one can answer (a routine
or background session), `/signoff` instead posts `<!-- design-signoff: sha=<head> outcome=pending -->`
and adds the `signoff-pending` label ("merge, then flag").

How it decides (structural, not a content judgment), in `decide()`:
  1. No `## Design sign-off` section, or no `Required:` line in it -> allow. `/review` reports a
     missing classification; a failed extraction must never hold up a merge.
  2. `Required: no` -> allow.
  3. `Required: yes` -> allow when a readout comment for the head commit has its Approve merge box
     ticked, or a pending marker for the head commit exists and the PR carries the
     `signoff-pending` label. Otherwise block.

Limit (ADR-170): Claude runs `gh` with the user's token, so it could tick the box itself. The gate
proves the sign-off record exists for this commit, not that a human made it.

Fails OPEN on any error resolving or fetching the PR (advisory systemMessage), like
`pre-merge-findings-gate.py`, whose `_parse_merge_target` and `_fetch_pr_json` (with its
MERGE_GATE_TEST_JSON test seam) it reuses. Registered for both the Bash and PowerShell
PreToolUse matchers.

Exit 2 - block the merge (stderr shown to Claude). Exit 0 - allow.
"""
import importlib.util
import json
import os
import re
import sys

import _winsubp  # noqa: F401  -- suppress console windows on Windows
import _hookout
import _hookutil
from _hookio import (
    SHELL_TOOLS,
    is_merge_help_only,
    is_pr_merge_command,
    load_hook_input,
    read_command,
    read_cwd,
)

PENDING_LABEL = "signoff-pending"

_SECTION_RE = re.compile(r"^(#{2,3})\s+design sign-off\b.*$", re.IGNORECASE | re.MULTILINE)
_REQUIRED_RE = re.compile(r"^\s*[-*]?\s*\**required\**\s*:\s*\**\s*(yes|no)\b", re.IGNORECASE | re.MULTILINE)
_READOUT_RE = re.compile(r"<!--\s*design-signoff-readout:\s*sha=([0-9a-fA-F]{7,40})\s*-->")
_APPROVED_BOX_RE = re.compile(r"^\s*[-*]\s+\[[xX]\]\s+\**approve merge\b", re.IGNORECASE | re.MULTILINE)
_PENDING_RE = re.compile(r"<!--\s*design-signoff:\s*sha=([0-9a-fA-F]{7,40})\s+outcome=pending\s*-->")


def _same_commit(sha, head):
    sha, head = sha.lower(), (head or "").lower()
    return bool(head) and (head.startswith(sha) or sha.startswith(head))


def required(body):
    """Return True/False from the `## Design sign-off` section's `Required:` line, or None."""
    body = body or ""
    m = _SECTION_RE.search(body)
    if not m:
        return None
    level = len(m.group(1))
    rest = body[m.end():]
    # The section runs until the next heading of the same or a higher level.
    nxt = re.search(r"^#{1,%d}\s" % level, rest, re.MULTILINE)
    section = rest[: nxt.start()] if nxt else rest
    r = _REQUIRED_RE.search(section)
    if not r:
        return None
    return r.group(1).lower() == "yes"


def approved(comments, head_sha):
    """True when a readout comment for head_sha has its Approve merge box ticked."""
    for c in comments or []:
        body = (c or {}).get("body", "") or ""
        if any(_same_commit(sha, head_sha) for sha in _READOUT_RE.findall(body)) and _APPROVED_BOX_RE.search(body):
            return True
    return False


def pending(comments, head_sha):
    """True when a pending marker for head_sha exists."""
    return any(_same_commit(sha, head_sha)
               for c in comments or [] for sha in _PENDING_RE.findall((c or {}).get("body", "") or ""))


def decide(pr):
    """Return (allow, reason) for a PR dict with body, comments, headRefOid, labels."""
    req = required(pr.get("body"))
    if req is None:
        return True, "no Design sign-off classification"
    if not req:
        return True, "sign-off not required"
    comments, head = pr.get("comments"), pr.get("headRefOid")
    labels = {(l or {}).get("name", "") for l in (pr.get("labels") or [])}
    if approved(comments, head):
        return True, "signed off"
    if pending(comments, head):
        if PENDING_LABEL in labels:
            return True, "unattended merge, flagged for sign-off"
        return False, f"a pending sign-off marker without the `{PENDING_LABEL}` label"
    return False, "no approval recorded for the head commit"


def _load_findings_gate():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pre-merge-findings-gate.py")
    spec = importlib.util.spec_from_file_location("pre_merge_findings_gate", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> None:
    _hookutil.record_heartbeat("pre-merge-signoff-gate")
    data = load_hook_input(SHELL_TOOLS)
    if data is None:
        sys.exit(0)
    command = read_command(data)
    if not is_pr_merge_command(command) or is_merge_help_only(command):
        sys.exit(0)

    pmfg = _load_findings_gate()
    ref, repo = pmfg._parse_merge_target(command)
    view_cmd = ["gh", "pr", "view"] + ([ref] if ref else []) + (["--repo", repo] if repo else [])
    view_cmd += ["--json", "body,comments,number,url,headRefOid,labels"]
    pr = pmfg._fetch_pr_json(view_cmd, read_cwd(data) or None)
    if pr is None:
        print(json.dumps({"systemMessage": (
            "[signoff-gate] Could not read the PR (gh/network error). Merge allowed: if its "
            "body says `Required: yes` under Design sign-off, confirm the user signed off.")}))
        sys.exit(0)

    allow, reason = decide(pr)
    if allow:
        sys.exit(0)
    url = pr.get("url") or ref or "this PR"
    _hookout.emit_block(
        f"[signoff-gate] BLOCKED: {url} says `Required: yes` under Design sign-off, and there is "
        f"{reason}.\n\n"
        f"Design and UI/UX PRs wait for the user's sign-off (ADR-170).\n\n"
        f"To proceed: run `/signoff {url}`. It posts the readout for the head commit, notifies the "
        f"user, and asks them to approve in the session or by ticking the readout's Approve merge "
        f"box on GitHub. Then re-run `gh pr merge`. If no one "
        f"can answer (a routine or background session), `/signoff` records a pending sign-off and "
        f"adds the `{PENDING_LABEL}` label, which this gate accepts."
    )


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(0)
