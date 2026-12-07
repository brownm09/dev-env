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
merge. Ticking the box edits the user's own comment, so it keeps counting. The box must be the
exact line `/signoff` writes, name the head commit, and be the readout's first box line: the readout
copies text from the PR body, which could carry a ticked box below it (dev-env#1478).

Reading Markdown as GitHub renders it is approximate here, so each check leans the safe way when
two readings disagree. Code fences are removed first (an unclosed one to the end). `split_comments`
reads the rest left to right (inline code spans, inline and block HTML comments); `_naive_visible`
just cuts every `<!-- ... -->`. The classification is `yes` when either reading, or the body as
written (fences and comments left in), says yes, so hiding text can't turn a sign-off off; a yes
that only hidden text carries blocks with a message to fix the body, since `/signoff` would read
`no`. The box counts only when both readings show it, so revealing text can't approve. Markers count
only inside comments the scan finds.

How it decides, in `decide()`:
  1. No `## Design sign-off` section with a `Required:` line in any reading -> allow. `/review`
     reports a missing classification; a failed extraction must never hold up a merge.
  2. `Required: no` in every reading that has one -> allow.
  3. `Required: yes`, but the viewer couldn't be read (`viewerUnknown`, a token refused
     `GET /user`) -> block: no comment can be shown to be the user's.
  4. `Required: yes` -> allow when the viewer's readout for the head commit has its box ticked; or
     the viewer's carried-forward marker for the head commit names a `from` commit whose readout
     has its box ticked; or the viewer's pending marker for the head commit exists and the PR
     carries the `signoff-pending` label. Otherwise block.

A carried-forward marker, `<!-- design-signoff-carried: sha=<head> from=<approved commit> -->`, is
what `/signoff` posts when the commits since the user's approval change no design decision, no
format other tools read and nothing a person sees (dev-env#1494): the approval of `from` then covers the head commit. The gate
can't judge that; it checks that the approval being carried exists.

Limit (ADR-170): Claude runs `gh` with the user's token, so it could tick the box itself. The gate
proves the sign-off record exists for this commit, not that a human made it.

`signoff-queue.py` (dev-env#1462) reads approvals through this module's public `approved_in`,
`readout_comment` and `UNTICKED_BOX_RE`, so the queue and the gate read the record the same way.
"""
import re

PENDING_LABEL = "signoff-pending"

PENDING_REASON = "unattended merge, flagged for sign-off"
SIGNED_OFF_REASON = "signed off"
CARRIED_REASON = "signed off on an earlier commit, carried forward"
NO_APPROVAL_REASON = "no approval recorded for the head commit"
VIEWER_UNKNOWN_REASON = ("no way to tell which comments are the user's: GitHub refused to say "
                         "which account `gh` runs as")
HIDDEN_YES_REASON = ("a `Required: yes` only in text GitHub may not show (a code fence or HTML "
                     "comment), so `/signoff` would read the section as `no`")

# A fence opens with 3+ backticks (whose info string has no backtick) or tildes, indented at most
# 3 spaces, and closes with a run of the same character at least as long.
_FENCE_RE = re.compile(
    r"^ {0,3}(`{3,})[^`\n]*\n.*?^ {0,3}\1`*[ \t]*$|^ {0,3}(~{3,})[^\n]*\n.*?^ {0,3}\2~*[ \t]*$",
    re.MULTILINE | re.DOTALL)
_SECTION_RE = re.compile(r"^(#{2,3})\s+design sign-off\b.*$", re.IGNORECASE | re.MULTILINE)
_REQUIRED_RE = re.compile(r"^\s*[-*]?\s*\**required\**\s*:\s*\**\s*`?(yes|no)\b", re.IGNORECASE | re.MULTILINE)
_READOUT_RE = re.compile(r"<!--\s*design-signoff-readout:\s*sha=([0-9a-fA-F]{7,40})\s*-->")
# The box line `/signoff` writes. `\r?` matters only for a raw comment body: the gate reads text
# with line endings already normalized.
_BOX_LINE = r"^- \[%s\] \*\*Approve merge\*\* for `([0-9a-fA-F]{7,40})`[ \t]*\r?$"
_BOX_RE = re.compile(_BOX_LINE % "[xX]", re.MULTILINE)
# The same line unticked, as posted; `signoff-queue.py` ticks it.
UNTICKED_BOX_RE = re.compile(_BOX_LINE % " ", re.MULTILINE)
# Either state. Only a readout's first box line counts: text the readout copies from the PR body
# (the usability evidence, a tester's quotes) could carry a ticked box line below it (dev-env#1478).
_ANY_BOX_RE = re.compile(_BOX_LINE % "[ xX]", re.MULTILINE)
_PENDING_RE = re.compile(r"<!--\s*design-signoff:\s*sha=([0-9a-fA-F]{7,40})\s+outcome=pending\s*-->")
_CARRIED_RE = re.compile(
    r"<!--\s*design-signoff-carried:\s*sha=([0-9a-fA-F]{7,40})\s+from=([0-9a-fA-F]{7,40})\s*-->")
# An opener left unclosed: GitHub runs the fence to the end of the text.
_OPEN_FENCE_RE = re.compile(r"^ {0,3}(?:`{3,}[^`\n]*|~{3,}[^\n]*)$.*", re.MULTILINE | re.DOTALL)
_NAIVE_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_PARA_END_RE = re.compile(r"\n[ \t]*\n")
_closers = {}


def _lf(text):
    # GitHub can store an edited comment with CRLF line endings, which `$` wouldn't match.
    return (text or "").replace("\r\n", "\n")


def strip_fences(text):
    """Normalize line endings and remove fenced code blocks (``` or ~~~), an unclosed one to the
    end of the text: a fenced example is never content."""
    return _OPEN_FENCE_RE.sub("", _FENCE_RE.sub("", _lf(text)))


def _para_end(text, i):
    m = _PARA_END_RE.search(text, i)
    return m.start() if m else len(text)


def _closer(run):
    if run not in _closers:
        _closers[run] = re.compile(r"(?<!`)%s(?!`)" % re.escape(run))
    return _closers[run]


def split_comments(text):
    """Return (visible text, list of HTML comments), reading left to right as GitHub renders.

    Whichever starts first wins. An inline code span (a backtick run up to the same run, within
    its paragraph) is visible text, so a backticked `<!--` hides nothing and a quoted marker is not
    a comment. `<!-->` and `<!--->` are empty comments. A `<!--` that starts a line (indented at
    most 3 spaces) opens a block comment, which runs to the first `-->` or, unclosed, to the end.
    Any other `<!--` is inline: it needs a `-->` in the same paragraph, or it is plain text.
    """
    visible, comments, i, n = [], [], 0, len(text)
    while i < n:
        if text.startswith("<!--", i):
            short = next((s for s in ("<!-->", "<!--->") if text.startswith(s, i)), None)
            if short:
                comments.append(short)
                i += len(short)
                continue
            line = text[text.rfind("\n", 0, i) + 1:i]
            block = len(line) <= 3 and not line.strip(" ")
            end = text.find("-->", i + 4, n if block else _para_end(text, i))
            if end != -1 or block:
                stop = n if end == -1 else end + 3
                comments.append(text[i:stop])
                i = stop
                continue
        elif text[i] == "`":
            k = i
            while k < n and text[k] == "`":
                k += 1
            closer = _closer(text[i:k]).search(text, k, _para_end(text, k))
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


def _naive_visible(text):
    """`text` with every `<!-- ... -->` cut, ignoring code spans: the second reading."""
    return _NAIVE_COMMENT_RE.sub("", text)


def _same_commit(sha, head):
    sha, head = sha.lower(), (head or "").lower()
    return bool(head) and (head.startswith(sha) or sha.startswith(head))


def _required_values(text):
    """The `Required:` value of every `## Design sign-off` section in `text`."""
    values = []
    for m in _SECTION_RE.finditer(text):
        level = len(m.group(1))
        rest = text[m.end():]
        # The section runs until the next heading of the same or a higher level.
        nxt = re.search(r"^#{1,%d}\s" % level, rest, re.MULTILINE)
        r = _REQUIRED_RE.search(rest[: nxt.start()] if nxt else rest)
        if r:
            values.append(r.group(1).lower() == "yes")
    return values


def required(body):
    """True if any reading of the body says `Required: yes`, False if the readings that classify
    all say no, None if none does.

    The readings: the body as written (fences and comments left in, since this module's fence
    parsing can be wrong too), with fences removed, the left-to-right scan, and the plain cut.
    """
    text = strip_fences(body)
    values = []
    for view in (_lf(body), text, split_comments(text)[0], _naive_visible(text)):
        values += _required_values(view)
    if not values:
        return None
    return any(values)


def _yes_is_hidden(body):
    """True when no `Required: yes` shows in the scanned reading, i.e. the only yes is in text
    GitHub may not show. `/signoff` then reads the section as `no` and stops."""
    return True not in _required_values(split_comments(strip_fences(body))[0])


def _signoff_bodies(comments):
    """(visible, comments, naive visible) for each viewer comment carrying a sign-off marker.

    Other comments (long `/review` bodies, chat) are skipped before any scan.
    """
    out = []
    for c in comments or []:
        c = c or {}
        body = c.get("body", "") or ""
        if c.get("viewerDidAuthor") is True and "design-signoff" in body:
            text = strip_fences(body)
            visible, markers = split_comments(text)
            out.append((visible, markers, _naive_visible(text)))
    return out


def _is_readout_for(markers, head_sha):
    """True when one of a comment's HTML comments is the readout marker for head_sha."""
    return any(_same_commit(sha, head_sha) for m in markers for sha in _READOUT_RE.findall(m))


def _first_box_ticked_for(text, head_sha):
    """True when the first Approve merge box line in `text`, ticked or not, is ticked for head_sha."""
    m = _ANY_BOX_RE.search(text)
    return bool(m) and _BOX_RE.match(m.group(0)) is not None and _same_commit(m.group(1), head_sha)


def approved(bodies, head_sha):
    """True when the viewer's readout for head_sha has its Approve merge box ticked, shown in both
    readings. Only the first box line counts, so a ticked one further down can't approve."""
    for visible, markers, naive in bodies:
        if not _is_readout_for(markers, head_sha):
            continue
        if _first_box_ticked_for(visible, head_sha) and _first_box_ticked_for(naive, head_sha):
            return True
    return False


def approved_in(comments, head_sha):
    """`approved` over raw comments ({body, viewerDidAuthor}), as `decide` reads them."""
    return approved(_signoff_bodies(comments), head_sha)


def carried(bodies, head_sha):
    """True when the viewer's carried-forward marker for head_sha names a commit the viewer's
    readout approves. The marker alone approves nothing."""
    return any(_same_commit(sha, head_sha) and approved(bodies, frm)
               for _, markers, _ in bodies for m in markers for sha, frm in _CARRIED_RE.findall(m))


def carried_in(comments, head_sha):
    """`carried` over raw comments ({body, viewerDidAuthor}), as `decide` reads them."""
    return carried(_signoff_bodies(comments), head_sha)


def readout_comment(comments, head_sha):
    """The viewer's latest comment carrying the readout marker for head_sha, or None."""
    for c in reversed(comments or []):
        if (c or {}).get("viewerDidAuthor") is True and "design-signoff" in (c.get("body") or ""):
            if _is_readout_for(split_comments(strip_fences(c["body"]))[1], head_sha):
                return c
    return None


def pending(bodies, head_sha):
    """True when the viewer's pending marker for head_sha exists."""
    return any(_same_commit(sha, head_sha)
               for _, markers, _ in bodies for m in markers for sha in _PENDING_RE.findall(m))


def decide(pr):
    """Return (allow, reason) for a PR dict with body, comments, headRefOid, labels."""
    req = required(pr.get("body"))
    if req is None:
        return True, "no Design sign-off classification"
    if not req:
        return True, "sign-off not required"
    if pr.get("viewerUnknown"):
        return False, VIEWER_UNKNOWN_REASON
    bodies, head = _signoff_bodies(pr.get("comments")), pr.get("headRefOid")
    labels = {(lb or {}).get("name", "") for lb in (pr.get("labels") or [])}
    if approved(bodies, head):
        return True, SIGNED_OFF_REASON
    if carried(bodies, head):
        return True, CARRIED_REASON
    if _yes_is_hidden(pr.get("body")):
        return False, HIDDEN_YES_REASON
    if pending(bodies, head):
        if PENDING_LABEL in labels:
            return True, PENDING_REASON
        return False, f"a pending sign-off marker without the `{PENDING_LABEL}` label"
    return False, NO_APPROVAL_REASON


def block_message(url, reason):
    if reason == VIEWER_UNKNOWN_REASON:
        fix = (f"To proceed: merge from a session whose `gh` token can read `GET /user` (a local "
               f"session signed in as the user), or have the user merge {url} on GitHub.")
    elif reason == HIDDEN_YES_REASON:
        fix = (f"To proceed: edit the PR body. If the PR needs sign-off, make the visible "
               f"`## Design sign-off` section say `Required: yes` and run `/signoff {url}`; if it "
               f"doesn't, remove the hidden `Required: yes`. Then re-run the merge.")
    else:
        fix = (f"To proceed: run `/signoff {url}`. It posts the readout for the head commit, "
               f"notifies the user, and asks them to approve in the session or by ticking the "
               f"readout's Approve merge box on GitHub. Then re-run the merge. Only a scheduled "
               f"routine or headless run, with no one to answer, records a pending sign-off and "
               f"adds the `{PENDING_LABEL}` label instead.")
    return (
        f"[signoff-gate] BLOCKED: {url} says `Required: yes` under Design sign-off, and there is "
        f"{reason}.\n\n"
        f"Design and UI/UX PRs wait for the user's sign-off (ADR-170).\n\n"
        f"{fix}"
    )


def stale_pending_message(url):
    """Added to a block when the sign-off check passed only on a pending record: the merge it was
    recorded for didn't happen, so the record must not pass a later merge."""
    return (
        f"[signoff-gate] This merge was blocked, so the pending sign-off recorded for it is stale. "
        f"Run `gh pr edit {url} --remove-label {PENDING_LABEL}`, then fix the block above and run "
        f"`/signoff {url}` again before merging."
    )
