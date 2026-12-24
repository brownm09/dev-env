#!/usr/bin/env python3
"""Claude Code Stop hook: block once when a wait on the user names no link (dev-env#1650, #1651).
Purpose: enforce the *User-Actionable References* rule on waits elsewhere: when the final turn
says another session, a Terminal tab, a Switchyard run or a PR waits on the user, the message
must carry the link to get there. Calibrated on ten days of real messages (ADR-184).

The links each kind of wait needs, anywhere in the same surface:

- a Terminal tab: ``[title](#terminal/<id>)``;
- another session (a child, manager, coordinator, successor): ``[title](#local_<id>)``;
- a Switchyard run or escalation: a PR URL, a filled-in ``switchyard`` command, or the session
  link;
- a PR, merge, sign-off or readout: a PR URL or the session link.

This reads the final turn's output (assistant text, each ``AskUserQuestion`` question with its
options, and the ``wrap_up`` recap and question). For each surface with such a wait and no such
link, it appends one line to ``~/.claude/scratch/waiting-link-check/ledger.jsonl``, then exits 2
with an ASCII message on stderr naming each sentence and the link it needs, so the session adds
the link before it stops. A Stop re-fired after any gate blocked (``stop_hook_active``) is
skipped, so it blocks at most once a turn. Whether the question was copied in full is not
checked; only a reader can judge that.

Calibration (experiments/2026-12-waiting-link-calibration/): on the held-out half it flagged
3.9% of fine messages and caught 72% of linkless waits, against a pre-registered bar of at most
5% and at least 50%. A pattern change re-runs that scorer before it merges.

Usage: wired as a Stop hook through hook-dispatch.py; reads the Stop payload on stdin.
``WAITING_LINK_LEDGER_DIR`` overrides the ledger directory (tests). Pure transcript scan: no
``gh``, network or subprocess. Fail-open on every error.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

import _hookutil
from _hookinput import load_hook_input
from _hookutil import _content_items, _is_synthetic_user, _user_message_texts

LEDGER_ENV = "WAITING_LINK_LEDGER_DIR"
LEDGER_NAME = "ledger.jsonl"
SNIPPET_MAX = 240

# A wait on the user, in one sentence or line. Kept narrow: the user is the object.
_WAIT_RE = re.compile(
    r"\b(?:needs?|needing)\s+your\s+(?:answer|input|approval|sign-?off|decision|reply|review|go-ahead|ok)\b"
    r"|\b(?:waiting|waits?)\s+(?:on|for)\s+(?:you|your|the\s+(?:\S+\s+)?token)\b"
    r"|\bawaiting\s+your\b"
    r"|\b(?:is|are)\s+asking\s+you\b"
    r"|\bneeds?\s+you\b"
    r"|\btype\s+(?:the|your)\s+(?:\S+\s+){0,2}token\b"
    r"|\bneeds_input\b",
    re.IGNORECASE,
)
# Not a wait now: "no session is waiting", a future or conditional wait, a start held for the
# user's next message (the app's refusal, answered by typing here).
_NOT_WAITING_RE = re.compile(
    r"\b(?:no|nothing|none)\s+(?:\w+\s+){0,3}?(?:is\s+|are\s+)?(?:still\s+|now\s+)?(?:waiting|waits|needs?)\b"
    r"|\b(?:will|shouldn't|won't|wouldn't|without|then)\s+(?:\w+\s+){0,2}?(?:wait|waits|need|needs|needing)\b"
    r"|\b(?:when|whenever|if|once)\s+(?:\S+\s+){0,4}?(?:wait|waits|waiting|need|needs)\b"
    r"|\byour\s+next\s+message\b",
    re.IGNORECASE,
)
# A quoted name ("Waiting on you" as a step or notice title) is not a wait.
_QUOTED_RE = re.compile(
    r"\"[^\"\n]{1,80}\"|\N{LEFT DOUBLE QUOTATION MARK}[^\N{RIGHT DOUBLE QUOTATION MARK}\n]{1,80}"
    r"\N{RIGHT DOUBLE QUOTATION MARK}|`[^`\n]{1,80}`"
)
_SESSION_LINK = r"#local_[0-9a-fA-F][0-9a-fA-F-]{7,}"
_PR_LINK = r"https://github\.com/[^/\s)]+/[^/\s)]+/pull/\d+"
_SY_CMD = r"\bswitchyard\s+(?:answer|approve|approve-fallback|merged|resume)\s+\S"
# (kind, what names it in the sentence, the link it needs anywhere in the surface, as told to
# the session). The first kind a sentence names decides; "this session" is the writer itself.
_KINDS = (
    ("terminal", r"\bterminal\b|\btab\s+c\d+\b", r"#terminal/\S", "the tab link [title](#terminal/<id>)"),
    ("session", r"(?<!this )\b(?:sessions?|child|children|manager|coordinator|successor)\b",
     _SESSION_LINK, "the session link [title](#local_<id>)"),
    ("switchyard", r"\b(?:switchyard|escalations?)\b", f"{_PR_LINK}|{_SY_CMD}|{_SESSION_LINK}",
     "the PR URL or the filled-in switchyard command"),
    ("pr", r"\b(?:PRs?|pull\s+requests?|merge|sign-?offs?|readout)\b", f"{_PR_LINK}|{_SESSION_LINK}",
     "each PR's full URL, or the session holding it"),
)
_KINDS = tuple((k, re.compile(s, re.I), re.compile(link, re.I), need) for k, s, link, need in _KINDS)
_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_SEGMENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")

ASK_TOOL = "AskUserQuestion"
WRAP_UP_SUFFIX = "ccd_turn__wrap_up"  # the app's wrap-up tool, whatever its server prefix


def _is_prompt(rec: dict) -> bool:
    """A genuine user prompt: a user record with typed text, not a tool result or synthetic."""
    if not isinstance(rec, dict) or rec.get("type") != "user" or _is_synthetic_user(rec):
        return False
    return any(isinstance(t, str) and t.strip() for t in _user_message_texts(rec))


def final_turn(records_newest_first) -> list:
    """The records after the last genuine user prompt, oldest first. Sidechain records
    (subagents) are not the turn's own output and are skipped."""
    turn = []
    for rec in records_newest_first:
        if _is_prompt(rec):
            break
        if isinstance(rec, dict) and not rec.get("isSidechain"):
            turn.append(rec)
    turn.reverse()
    return turn


def surfaces(turn: list) -> list:
    """``(kind, text)`` for each place the turn spoke to the user."""
    out = []
    for rec in turn:
        if not isinstance(rec, dict) or rec.get("type") != "assistant":
            continue
        for item in _content_items(rec):
            if not isinstance(item, dict):
                continue
            if item.get("type") == "text":
                out.append(("text", item.get("text") or ""))
            elif item.get("type") == "tool_use":
                name = item.get("name") or ""
                inp = item.get("input") if isinstance(item.get("input"), dict) else {}
                if name == ASK_TOOL:
                    for q in inp.get("questions") or []:
                        if not isinstance(q, dict):
                            continue
                        parts = [str(q.get("question") or "")]
                        for opt in q.get("options") or []:
                            if isinstance(opt, dict):
                                parts.append(f"{opt.get('label') or ''}: {opt.get('description') or ''}")
                        out.append(("question", "\n".join(parts)))
                elif name.endswith(WRAP_UP_SUFFIX):
                    text = "\n".join(str(inp.get(k) or "") for k in ("ask", "recap"))
                    out.append(("recap", text))
    return out


def missing_link(text: str):
    """``(sentence, link needed)`` for the first sentence or line naming a wait whose link the
    surface lacks; else None. Fenced code (an example, a quoted command) is ignored."""
    prose = _FENCE_RE.sub(" ", text or "")
    for seg in _SEGMENT_SPLIT_RE.split(prose):
        bare = _QUOTED_RE.sub(" ", seg)
        if not _WAIT_RE.search(bare) or _NOT_WAITING_RE.search(bare):
            continue
        for _kind, subject, link, need in _KINDS:
            if subject.search(seg):
                if not link.search(prose):
                    return seg.strip()[:SNIPPET_MAX], need
                break
    return None


def wait_without_link(text: str):
    """The flagged sentence, or None (the calibration scorer's entry point)."""
    found = missing_link(text)
    return found[0] if found else None


def flags(turn: list) -> list:
    """One dict per surface that names a wait with no link."""
    found = []
    for kind, text in surfaces(turn):
        hit = missing_link(text)
        if hit:
            found.append({"surface": kind, "segment": hit[0], "needs": hit[1]})
    return found


def block_message(found: list) -> str:
    """The exit-2 stderr text. ASCII only: hook output is piped in the console code page."""
    lines = [
        "[wait-link] This turn tells the user something elsewhere waits on them, without the link "
        "to get there (global rule: User-Actionable References). Add it in a short follow-up "
        "message, leading with the session link:"
    ]
    for e in found:
        seg = e["segment"].encode("ascii", "replace").decode("ascii")
        lines.append(f'- ({e["surface"]}) "{seg}" needs {e["needs"]}.')
    lines.append("If nothing waits on the user, or the link is already shown, say so in one line.")
    return "\n".join(lines)


def ledger_path() -> Path:
    root = os.environ.get(LEDGER_ENV)
    base = Path(root) if root else _hookutil.SCRATCH / "waiting-link-check"
    return base / LEDGER_NAME


def append(entries: list, session_id: str) -> None:
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(path, "a", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps({"ts": stamp, "session_id": session_id,
                                "surface": e["surface"], "segment": e["segment"]}) + "\n")


def main() -> None:
    _hookutil.record_heartbeat("stop-waiting-link-check")
    data = load_hook_input()
    if data is None:
        sys.exit(0)
    # A Stop re-fired after a gate blocked: the session already had its one chance. Blocking
    # again could loop, and text added in that continuation goes unscanned, an accepted gap.
    if data.get("stop_hook_active"):
        sys.exit(0)
    session_id = data.get("session_id") or ""
    tpath = _hookutil.resolve_transcript(data.get("transcript_path") or "", session_id)
    if tpath is None:
        sys.exit(0)
    try:
        found = flags(final_turn(_hookutil.iter_records_reverse(tpath)))
        if not found:
            sys.exit(0)
        try:
            append(found, session_id)
        except OSError:
            pass
        message = block_message(found)
    except Exception:
        sys.exit(0)
    sys.stderr.write(message + "\n")
    sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
