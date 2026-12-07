#!/usr/bin/env python3
"""Design sign-off decision for the merge gate (ADR-170, dev-env#1459).

Purpose: decides whether a PR whose body says `Required: yes` under `## Design sign-off` has the
user's sign-off for its head commit. Import-only; `pre-merge-findings-gate.py` runs it on the PR it
already reads, so a merge costs one process and one fetch.

`/signoff` posts a readout comment on the PR carrying

    - [ ] **Approve merge** for `<sha7>`
    <!-- design-signoff-readout: sha=<head commit> -->

The approval is that box ticked: by the user on the PR page, or by `/signoff` when the user picks
Approve merge in its dialog. When no one can answer (a routine or headless run), `/signoff`
instead posts `<!-- design-signoff: sha=<head> outcome=pending -->` and adds the `signoff-pending`
label ("merge, then flag").

Only comments the viewer wrote count (`viewerDidAuthor`, the account `gh` runs as, which is the
user's): on a public repo anyone can comment, and a stranger's ticked box must not release the
merge. Ticking the box edits the user's own comment, so it keeps counting. Code fences and HTML
comments are removed before anything is matched, so a review quoted in the readout, or an example
in the PR body, can't approve or classify. The box must be the exact line `/signoff` writes and
name the head commit.

How it decides, in `decide()`:
  1. No `## Design sign-off` section, or no `Required:` line in it -> allow. `/review` reports a
     missing classification; a failed extraction must never hold up a merge.
  2. `Required: no` -> allow.
  3. `Required: yes`, but the viewer couldn't be read (`viewerUnknown`, a token without
     `GET /user`) -> allow; the gate prints a note that the sign-off wasn't verified.
  4. `Required: yes` -> allow when the viewer's readout for the head commit has its box ticked, or
     the viewer's pending marker for the head commit exists and the PR carries the
     `signoff-pending` label. Otherwise block.

Limit (ADR-170): Claude runs `gh` with the user's token, so it could tick the box itself. The gate
proves the sign-off record exists for this commit, not that a human made it.
"""
import re

PENDING_LABEL = "signoff-pending"

PENDING_REASON = "unattended merge, flagged for sign-off"
VIEWER_UNKNOWN_REASON = "the account gh runs as couldn't be read, so the sign-off wasn't verified"

_FENCE_RE = re.compile(r"^[ \t]*(```|~~~).*?^[ \t]*\1[^\n]*$", re.MULTILINE | re.DOTALL)
_SECTION_RE = re.compile(r"^(#{2,3})\s+design sign-off\b.*$", re.IGNORECASE | re.MULTILINE)
_REQUIRED_RE = re.compile(r"^\s*[-*]?\s*\**required\**\s*:\s*\**\s*`?(yes|no)\b", re.IGNORECASE | re.MULTILINE)
_READOUT_RE = re.compile(r"<!--\s*design-signoff-readout:\s*sha=([0-9a-fA-F]{7,40})\s*-->")
_BOX_RE = re.compile(r"^- \[[xX]\] \*\*Approve merge\*\* for `([0-9a-fA-F]{7,40})`[ \t]*$", re.MULTILINE)
_PENDING_RE = re.compile(r"<!--\s*design-signoff:\s*sha=([0-9a-fA-F]{7,40})\s+outcome=pending\s*-->")


def strip_fences(text):
    """Normalize line endings and remove fenced code blocks (``` or ~~~).

    GitHub can store an edited comment with CRLF line endings, which `$` wouldn't match, and a
    fenced example is never content.
    """
    return _FENCE_RE.sub("", (text or "").replace("\r\n", "\n"))


def split_comments(text):
    """Return (visible text, list of HTML comments), reading left to right as GitHub renders.

    Whichever starts first wins: an inline code span (a backtick run up to the same run, within
    its paragraph) is visible text, so a backticked `<!--` hides nothing and a marker quoted in
    backticks is not a comment; `<!--` starts a comment that ends at the first `-->`, so a
    backtick inside a comment doesn't reach past it. An unclosed `<!--` is plain text.
    """
    visible, comments, i, n = [], [], 0, len(text)
    while i < n:
        if text.startswith("<!--", i):
            end = text.find("-->", i + 4)
            if end != -1:
                comments.append(text[i:end + 3])
                i = end + 3
                continue
        elif text[i] == "`":
            k = i
            while k < n and text[k] == "`":
                k += 1
            para_end = text.find("\n\n", k)
            closer = re.compile(r"(?<!`)%s(?!`)" % re.escape(text[i:k])).search(
                text, k, n if para_end == -1 else para_end)
            if closer:
                visible.append(text[i:closer.end()])
                i = closer.end()
                continue
            visible.append(text[i:k])
            i = k
            continue
        visible.append(text[i])
        i += 1
    return "".join(visible), comments


def _same_commit(sha, head):
    sha, head = sha.lower(), (head or "").lower()
    return bool(head) and (head.startswith(sha) or sha.startswith(head))


def required(body):
    """Return True/False from the `## Design sign-off` section's `Required:` line, or None."""
    body = split_comments(strip_fences(body))[0]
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


def _viewer_bodies(comments):
    """Bodies of the comments the viewer wrote, with code fences removed."""
    return [strip_fences((c or {}).get("body", "") or "")
            for c in comments or [] if (c or {}).get("viewerDidAuthor") is True]


def approved(comments, head_sha):
    """True when the viewer's readout for head_sha has its Approve merge box ticked."""
    for body in _viewer_bodies(comments):
        visible, markers = split_comments(body)
        if not any(_same_commit(sha, head_sha) for m in markers for sha in _READOUT_RE.findall(m)):
            continue
        if any(_same_commit(sha, head_sha) for sha in _BOX_RE.findall(visible)):
            return True
    return False


def pending(comments, head_sha):
    """True when the viewer's pending marker for head_sha exists."""
    return any(_same_commit(sha, head_sha)
               for body in _viewer_bodies(comments)
               for m in split_comments(body)[1] for sha in _PENDING_RE.findall(m))


def decide(pr):
    """Return (allow, reason) for a PR dict with body, comments, headRefOid, labels."""
    req = required(pr.get("body"))
    if req is None:
        return True, "no Design sign-off classification"
    if not req:
        return True, "sign-off not required"
    if pr.get("viewerUnknown"):
        # A token that can't read GET /user: no comment can be shown to be the user's, so the
        # check can't run. Allow with a note, as for any other read failure.
        return True, VIEWER_UNKNOWN_REASON
    comments, head = pr.get("comments"), pr.get("headRefOid")
    labels = {(lb or {}).get("name", "") for lb in (pr.get("labels") or [])}
    if approved(comments, head):
        return True, "signed off"
    if pending(comments, head):
        if PENDING_LABEL in labels:
            return True, PENDING_REASON
        return False, f"a pending sign-off marker without the `{PENDING_LABEL}` label"
    return False, "no approval recorded for the head commit"


def block_message(url, reason):
    return (
        f"[signoff-gate] BLOCKED: {url} says `Required: yes` under Design sign-off, and there is "
        f"{reason}.\n\n"
        f"Design and UI/UX PRs wait for the user's sign-off (ADR-170).\n\n"
        f"To proceed: run `/signoff {url}`. It posts the readout for the head commit, notifies the "
        f"user, and asks them to approve in the session or by ticking the readout's Approve merge "
        f"box on GitHub. Then re-run the merge. Only a scheduled routine or headless run, with no "
        f"one to answer, records a pending sign-off and adds the `{PENDING_LABEL}` label instead."
    )


def stale_pending_message(url):
    """Added to a block when the sign-off check passed only on a pending record: the merge it was
    recorded for didn't happen, so the record must not pass a later merge."""
    return (
        f"[signoff-gate] This merge was blocked, so the pending sign-off recorded for it is stale. "
        f"Run `gh pr edit {url} --remove-label {PENDING_LABEL}`, then fix the block above and run "
        f"`/signoff {url}` again before merging."
    )
