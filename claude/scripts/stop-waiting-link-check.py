#!/usr/bin/env python3
"""Claude Code Stop hook: block once when a wait on the user names no link (dev-env#1650, #1651).
Purpose: enforce the *User-Actionable References* rule on waits elsewhere: when the final turn
says another session, a Terminal tab, a Switchyard run or a PR waits on the user, the message
must carry the link to get there. Calibrated on ten days of real messages (ADR-184).

The links each kind of wait needs, anywhere in the same surface:

- a Terminal tab: ``[title](#terminal/<id>)``;
- another session (a child, manager, coordinator, successor): ``[title](#local_<id>)``;
- a Switchyard run or escalation: a PR URL, a filled-in ``switchyard`` command, the session
  link, or the Terminal tab link;
- a PR, merge, sign-off or readout: a PR URL or the session link.

This reads the final turn's output (assistant text and the ``wrap_up`` recap and question;
``AskUserQuestion`` questions are the writer's own ask and are not flagged). For each surface with such a wait and no such
link, it appends one line to ``~/.claude/scratch/waiting-link-check/ledger.jsonl``, then exits 2
with an ASCII message on stderr naming each sentence and the link it needs, so the session adds
the link before it stops. A Stop re-fired after any gate blocked (``stop_hook_active``) is
skipped, so it blocks at most once a turn. Whether the question was copied in full is not
checked; only a reader can judge that.

Calibration (experiments/2026-12-waiting-link-calibration/): on the held-out half it flagged
2.9% of fine messages and caught 72% of linkless waits, against a pre-registered bar of at most
5% and at least 50%. A pattern change is scored on a newly labeled corpus with
``score.py --corpus`` before it merges (dev-env#1780): the ten-day corpus has been seen.

A user prompt containing ``skip wait-link`` turns the check off for that turn.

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

import _hookout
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
    r"|\byour\s+next\s+message\b"
    r"|\bI(?:'m|\s+am)?\s+(?:need|waiting)\b",
    re.IGNORECASE,
)
# The writer itself: "this session" or "this PR" is not a wait elsewhere, except in a tab.
_THIS_SESSION_RE = re.compile(r"\bthis\s+(?:session|PR|pull\s+request)\b", re.IGNORECASE)
# A quoted name ("Waiting on you" as a step or notice title) is not a wait.
_QUOTED_RE = re.compile(
    r"\"[^\"\n]{1,80}\"|\N{LEFT DOUBLE QUOTATION MARK}[^\N{RIGHT DOUBLE QUOTATION MARK}\n]{1,80}"
    r"\N{RIGHT DOUBLE QUOTATION MARK}|`[^`\n]{1,80}`"
)
_SESSION_LINK = r"#local_[0-9a-fA-F][0-9a-fA-F-]{7,}"
_PR_LINK = r"https://github\.com/[^/\s)]+/[^/\s)]+/pull/\d+"
_SY_CMD = r"\bswitchyard\s+(?:answer|approve|approve-fallback|merged|resume)\s+\S"
# (kind, what names it in the sentence, the link it needs anywhere in the surface, as told to
# the session). The kind named first in the sentence decides; a Terminal tab named anywhere
# also needs its own link.
_KINDS = (
    ("terminal", r"\bterminal\s+(?:tab|panel)\b|\btab\s+c\d+\b", r"#terminal/\S",
     "the tab link [title](#terminal/<id>)"),
    ("session", r"\b(?:sessions?|child|children|manager|coordinator|successor)\b",
     _SESSION_LINK, "the session link [title](#local_<id>)"),
    # A Switchyard token is typed in a Terminal tab, so the tab link also gets the user there.
    ("switchyard", r"\b(?:switchyard|escalations?)\b",
     f"{_PR_LINK}|{_SY_CMD}|{_SESSION_LINK}|#terminal/\\S",
     "the PR URL or the filled-in switchyard command"),
    ("pr", r"\b(?:PRs?|pull\s+requests?|merge|sign-?offs?|readout)\b", f"{_PR_LINK}|{_SESSION_LINK}",
     "each PR's full URL (or, if another session holds it, that session's link)"),
)
_KINDS = tuple((k, re.compile(s, re.I), re.compile(link, re.I), need) for k, s, link, need in _KINDS)
_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
# Sentences, lines, and clauses after ";" or ", but", so one clause's "no ... waits" can't
# cancel another clause's wait.
_SEGMENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+|;\s+|,\s+but\s+")
# A question dialog is the writer's own ask, not a report of a wait elsewhere.
SKIPPED_SURFACES = ("question",)

SURFACE_NAMES = {"text": "your message", "recap": "the wrap_up recap"}

ASK_TOOL = "AskUserQuestion"
WRAP_UP_SUFFIX = "ccd_turn__wrap_up"  # the app's wrap-up tool, whatever its server prefix


def _is_prompt(rec: dict) -> bool:
    """A genuine user prompt: a user record with typed text, not a tool result or synthetic."""
    if not isinstance(rec, dict) or rec.get("type") != "user" or _is_synthetic_user(rec):
        return False
    return any(isinstance(t, str) and t.strip() for t in _user_message_texts(rec))


SKIP_PHRASE = "skip wait-link"


def _has_text(rec: dict) -> bool:
    return (isinstance(rec, dict) and rec.get("type") == "user"
            and any(isinstance(t, str) and t.strip() for t in _user_message_texts(rec)))


def _is_tool_result(rec: dict) -> bool:
    return (isinstance(rec, dict) and rec.get("type") == "user"
            and any(isinstance(i, dict) and i.get("type") == "tool_result" for i in _content_items(rec)))


def _calls_skill(rec: dict) -> bool:
    return (isinstance(rec, dict) and rec.get("type") == "assistant"
            and any(isinstance(i, dict) and i.get("type") == "tool_use" and i.get("name") == "Skill"
                    for i in _content_items(rec)))


def split_turn(records_newest_first) -> tuple:
    """``(turn, prompt text)``: the records after the last record that started a turn, oldest
    first, and that record's text when the user typed it (else ""). Sidechain records
    (subagents) are not the turn's own output.

    A typed prompt starts a turn. So does an ``isMeta`` record with text (a cross-session
    message, task notification or hook feedback, dev-env#1790), unless it comes straight after
    the Skill tool's result: that is a skill's body, injected mid-turn."""
    turn = []
    prompt = ""
    held = []  # an isMeta text record, then the tool result before it, until decided
    for rec in records_newest_first:
        if not isinstance(rec, dict) or rec.get("isSidechain"):
            continue
        if held and rec.get("type") in ("user", "assistant"):
            if len(held) == 1 and _is_tool_result(rec):
                held.append(rec)
                continue
            if len(held) == 1 or not _calls_skill(rec):
                break
            turn.extend(held)
            held = []
        if _is_prompt(rec):
            prompt = "\n".join(t for t in _user_message_texts(rec) if isinstance(t, str))
            break
        if _has_text(rec):
            held = [rec]
            continue
        turn.append(rec)
    turn.reverse()
    return turn, prompt


def final_turn(records_newest_first) -> list:
    """The records after the last genuine user prompt, oldest first."""
    return split_turn(records_newest_first)[0]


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
    """``(sentence, link needed)`` for the first sentence or clause naming a wait whose link
    the surface lacks; else None. Fenced code (an example, a quoted command) is ignored."""
    prose = _FENCE_RE.sub(" ", text or "")
    for seg in _SEGMENT_SPLIT_RE.split(prose):
        bare = _QUOTED_RE.sub(" ", seg)
        if not _WAIT_RE.search(bare) or _NOT_WAITING_RE.search(bare):
            continue
        named = sorted((m.start(), i) for i, (_k, subject, _l, _n) in enumerate(_KINDS)
                       for m in [subject.search(bare)] if m)
        # About the writer itself, unless it points at one of its Terminal tabs.
        if _THIS_SESSION_RE.search(bare):
            named = [(pos, i) for pos, i in named if i == 0]
        if not named:
            continue
        needed = [_KINDS[named[0][1]]]
        if named[0][1] != 0 and any(i == 0 for _pos, i in named):
            needed.append(_KINDS[0])
        for _kind, _subject, link, need in needed:
            if not link.search(prose):
                return seg.strip()[:SNIPPET_MAX], need
    return None


def surface_flag(text: str, surface: str = "text"):
    """``(sentence, link needed)`` for one surface, or None. The one decision both the hook
    and the calibration scorer make."""
    if surface in SKIPPED_SURFACES:
        return None
    return missing_link(text)


def wait_without_link(text: str, surface: str = "text"):
    """The flagged sentence, or None (the calibration scorer's entry point)."""
    found = surface_flag(text, surface)
    return found[0] if found else None


def flags(turn: list) -> list:
    """One dict per surface that names a wait with no link."""
    found = []
    for kind, text in surfaces(turn):
        hit = surface_flag(text, kind)
        if hit:
            found.append({"surface": kind, "segment": hit[0], "needs": hit[1]})
    return found


def block_message(found: list) -> str:
    """The exit-2 stderr text. ASCII only: hook output is piped in the console code page."""
    lead = any("#local_" in e["needs"] for e in found)
    lines = [
        "[wait-link] This turn tells the user something elsewhere waits on them, without the link "
        "to get there (global rule: User-Actionable References). Add it in a short follow-up "
        "message" + (", leading with the session link:" if lead else ":")
    ]
    for e in found:
        where = SURFACE_NAMES.get(e["surface"], e["surface"])
        lines.append(f'- In {where}: "{e["segment"]}" needs {e["needs"]}.')
    lines.append("If nothing waits on the user, or the link is already shown, say so in one line.")
    return _hookout.ascii_sanitize("\n".join(lines))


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
        turn, prompt = split_turn(_hookutil.iter_records_reverse(tpath))
        if SKIP_PHRASE in prompt.lower():
            sys.exit(0)
        found = flags(turn)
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
