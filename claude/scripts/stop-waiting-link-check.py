#!/usr/bin/env python3
"""Claude Code Stop hook: log a wait on the user that names no link (dev-env#1650).
Purpose: advisory, ledger-only check for the *User-Actionable References* rule on waits in
another session or in Switchyard. Never shown, never blocks: it is uncalibrated (ADR-144).

The rule: when the user must act on something in another Claude session or a Switchyard run,
the message carries the session's link ``[title](#local_<id>)``, or for Switchyard the PR URL
or the filled-in ``switchyard`` command, and the question copied in full. This reads the final
turn's output (assistant text, each ``AskUserQuestion`` question with its options, and the
``wrap_up`` recap and question) and, for each of those surfaces that says a session, child or
Switchyard run waits on the user but carries no such link, appends one line to
``~/.claude/scratch/waiting-link-check/ledger.jsonl``. Whether the question was copied is not
checked; only a reader can judge that.

It always exits 0. A Stop hook's exit-0 output is never shown (ADR-091), which is the point:
until a calibration against known-good and known-bad messages exists, the ledger is the corpus
for it, and no false positive reaches the user or the session (dev-env#1637 held new gates).

Usage: wired as a Stop hook through hook-dispatch.py; reads the Stop payload on stdin. The
ledger is plain JSONL (``ts``, ``session_id``, ``surface``, ``segment``), read directly; a wired
hook may not print (test_hook_output_contract.py), so there is no report mode.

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
    r"|\b(?:waiting|waits)\s+(?:on|for)\s+(?:you|your)\b"
    r"|\bawaiting\s+your\b"
    r"|\b(?:is|are)\s+asking\s+you\b"
    r"|\bneeds_input\b",
    re.IGNORECASE,
)
# What the wait is in: another session or a Switchyard run.
_SUBJECT_RE = re.compile(r"\b(?:sessions?|child|children|switchyard|escalations?)\b", re.IGNORECASE)
# Where to act: a session link, a PR URL, or a filled-in switchyard command.
_LINK_RE = re.compile(
    r"#local_[0-9a-fA-F][0-9a-fA-F-]{7,}"
    r"|https://github\.com/[^/\s)]+/[^/\s)]+/pull/\d+"
    r"|\bswitchyard\s+(?:answer|approve|approve-fallback|merged|resume)\s+\S",
    re.IGNORECASE,
)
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


def wait_without_link(text: str):
    """The first sentence or line naming a wait in another session or Switchyard, when the
    surface carries no link; else None. Fenced code (an example, a quoted command) is ignored."""
    prose = _FENCE_RE.sub(" ", text or "")
    if _LINK_RE.search(prose):
        return None
    for seg in _SEGMENT_SPLIT_RE.split(prose):
        if _WAIT_RE.search(seg) and _SUBJECT_RE.search(seg):
            return seg.strip()[:SNIPPET_MAX]
    return None


def flags(turn: list) -> list:
    """One dict per surface that names a wait with no link."""
    found = []
    for kind, text in surfaces(turn):
        seg = wait_without_link(text)
        if seg:
            found.append({"surface": kind, "segment": seg})
    return found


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
            f.write(json.dumps({"ts": stamp, "session_id": session_id, **e}) + "\n")


def main() -> None:
    _hookutil.record_heartbeat("stop-waiting-link-check")
    data = load_hook_input()
    if data is None:
        sys.exit(0)
    # A Stop re-fired after another gate blocked scans the same turn again; skip it so the
    # calibration corpus (dev-env#1651) holds each flag once. Text added in that continuation
    # goes unscanned, an accepted gap.
    if data.get("stop_hook_active"):
        sys.exit(0)
    session_id = data.get("session_id") or ""
    tpath = _hookutil.resolve_transcript(data.get("transcript_path") or "", session_id)
    if tpath is None:
        sys.exit(0)
    try:
        found = flags(final_turn(_hookutil.iter_records_reverse(tpath)))
        if found:
            append(found, session_id)
    except Exception:
        pass
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
