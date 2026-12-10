#!/usr/bin/env python3
"""idle-refresher.py

UserPromptSubmit hook: when the user returns to a session after a long idle
gap, inject a cue telling Claude to open its reply with a brief refresher
(what we were working on, current state, pending to-dos/tiles) before
addressing the new prompt. This is the code half of the "Open with a refresher
after a long idle gap" rule in the global CLAUDE.md "Session Summaries & Tile
Tracking" section — Claude cannot observe elapsed idle time on its own, so a
hook has to measure the wall-clock gap and inject the cue. See
docs/adr/095-session-boundary-summaries-and-idle-refresher.md and dev-env#655.

The cue also states the context size this return re-caches and suggests /clear
with a hand-off if the task has changed (dev-env#1217). The hook fires after
submit, so it cannot prevent this call's re-cache, only inform the next decision.
The size comes from a second tail read, made only once the gap has fired. Past the
default 60 minutes the cache has expired; a lower idle_refresher_minutes override
can fire inside the cache's lifetime, where the statement overstates the cost.

Output contract: stdout JSON `{"hookSpecificOutput": {"hookEventName":
"UserPromptSubmit", "additionalContext": "..."}}` + exit 0 — the same
additionalContext injection session-mode-prompt.py uses (ADR-027). The prompt
is NOT erased and the user does not need to re-submit; the cue is added context
Claude sees before it answers.

Measuring the gap — anchor on the last ASSISTANT record's timestamp, not the
last record of any type. The user's just-submitted prompt (and a preceding
queue-operation record) are appended to the transcript around submit time, so
"the last record" would be ~now and the gap would always be ~0. The last
assistant record is the end of Claude's previous turn — the true idle anchor —
and its absence cleanly means "first prompt / no prior turn", which is exactly
when the refresher should be skipped. A *resumed* session (--continue/--resume)
after a long break DOES have prior assistant records, so it fires correctly,
which is a primary intended case.

Skips (all exit 0, silent):
  - automated/XML-prefixed prompts (scheduled tasks, CI monitors) — no human
    returning to orient;
  - the first prompt of a session (no prior assistant turn);
  - gap at or below the threshold (default 60 min; per-project override
    `idle_refresher_minutes` in `.claude/hook-config.json`).

Fail-open: any error exits 0 and emits nothing — a refresher cue is a nicety
and must never block or disrupt the user's prompt. The injected text is kept
ASCII-only so it survives Claude Code's cp1252-encoded hook-stdout pipe on
Windows (the vanishing-output failure class posttooluse-inert-advisory.py
guards against). Stateless by design: the gap is self-limiting (once the user
is active, inter-prompt gaps fall below the threshold), so no per-session
marker is needed to avoid re-firing.

Reading the transcript: this hook only ever needs the newest records, so it
sources them via _hookutil.iter_records_reverse (a bounded tail read, chunked
from the end of the file) instead of _hookutil.load_records (a full parse) -- a
multi-MB transcript normally costs a couple of chunk reads here, not a full parse
on every prompt submit (dev-env#679, ADR-090 Amendment 1). Each read stops at its
first match; one walks further only past records it skips, and the whole file only
when none matches. last_activity_epoch takes an already most-recent-first iterable
for exactly this reason -- see its docstring.
"""
from __future__ import annotations

import datetime
import json
import os
import sys
import time

import _hookutil

DEFAULT_MINUTES = 60
CONFIG_FILE = ".claude/hook-config.json"

# Automated triggers use XML-tagged prompts; human prompts never start with <tag>.
_AUTOMATED_PREFIX = _hookutil.AUTOMATED_PROMPT


def parse_iso_to_epoch(ts):
    """Parse a transcript record's ISO-8601 timestamp into epoch seconds (UTC).

    Transcript timestamps look like "2026-07-09T17:53:30.670Z". `fromisoformat`
    does not accept a bare trailing "Z" before Python 3.11, so normalise it to
    "+00:00" first; a timestamp with no zone is assumed UTC (all real records
    carry the Z). Returns None on missing/blank/unparseable input.
    """
    if not isinstance(ts, str) or not ts.strip():
        return None
    s = ts.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.timestamp()


def last_activity_epoch(records_reverse):
    """Epoch of the last activity: the last assistant record with a parseable
    timestamp, or a compaction after it (see the last paragraph), or None.

    *records_reverse* must yield records most-recent-first — a materialized
    list built via ``reversed(records)``, or (the live path) a lazy generator
    like ``_hookutil.iter_records_reverse`` that reads the transcript file
    from the end in bounded chunks. Consuming *records_reverse* lazily (a
    plain ``for`` loop, no eager ``reversed()`` call in here) is what lets a
    bounded generator short-circuit as soon as a match is found instead of
    first reading a session's whole transcript into memory. A record with an
    unparseable/missing timestamp is skipped in favor of an earlier one. None
    means no assistant record carried a parseable timestamp (typically: the
    first prompt of a fresh session, where no assistant turn exists yet).

    A caller that mistakenly passes a forward-chronological (oldest-first)
    sequence does NOT get an error here -- laziness means this function can't
    verify the order it's handed, so the failure is silent: it would return
    the OLDEST matching timestamp instead of the newest, which reads as a
    too-large idle gap rather than a crash.

    A ``compact_boundary`` record met before any assistant record is the
    anchor instead (dev-env#1125): ``/compact`` re-appends older records with
    their original timestamps and writes the boundary after them, so file
    order is not time order there. The boundary is when the compaction ran,
    which is activity, and it sits at the end of the file where the bounded
    read reaches it at once.
    """
    for rec in records_reverse:
        if isinstance(rec, dict) and rec.get("subtype") == "compact_boundary":
            ep = parse_iso_to_epoch(rec.get("timestamp"))
            if ep is not None:
                return ep
        if isinstance(rec, dict) and rec.get("type") == "assistant":
            ep = parse_iso_to_epoch(rec.get("timestamp"))
            if ep is not None:
                return ep
    return None


def last_context_tokens(records_reverse):
    """Context size on the newest main-thread assistant turn, or None.

    *records_reverse* is most-recent-first, as for last_activity_epoch. A compaction
    reached first means no turn has reported the size since it: the turn behind it
    carries the larger context the compaction replaced, so the size is unknown
    rather than that figure.
    """
    for rec in records_reverse:
        if isinstance(rec, dict) and rec.get("subtype") == "compact_boundary":
            return None
        tokens = _hookutil.record_context_tokens(rec)
        if tokens is not None:
            return tokens
    return None


def compute_gap_seconds(now, last_activity):
    """Seconds elapsed since the last activity, or None when unknown."""
    if last_activity is None:
        return None
    return now - last_activity


def load_threshold_minutes(cwd):
    """Idle threshold in minutes from the project's hook-config.json, else the
    default. Mirrors turn-count-hook.py's load_prompt_threshold: any read/parse
    problem falls back to DEFAULT_MINUTES rather than raising. A configured
    non-positive value also falls back to the default -- otherwise
    should_refresh's strict gap > threshold check would fire on nearly every
    prompt, turning an occasional orientation cue into per-turn noise."""
    path = os.path.join(cwd or "", CONFIG_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            config = json.load(f)
        minutes = int(config.get("idle_refresher_minutes", DEFAULT_MINUTES))
    except (FileNotFoundError, OSError, json.JSONDecodeError, ValueError, TypeError):
        return DEFAULT_MINUTES
    return minutes if minutes > 0 else DEFAULT_MINUTES


def is_automated_prompt(prompt):
    """True for machine-generated (XML-tagged) prompts — no human returning."""
    return bool(_AUTOMATED_PREFIX.match(prompt or ""))


def should_refresh(gap_seconds, threshold_seconds):
    """Fire only when the gap strictly exceeds the threshold ("extended idle")."""
    return gap_seconds is not None and gap_seconds > threshold_seconds


def humanize_gap(gap_seconds):
    """Coarse ASCII duration for the cue ("72 minutes" / "3 hours")."""
    minutes = int(gap_seconds // 60)
    if minutes < 120:
        return f"{minutes} minutes"
    return f"{minutes // 60} hours"


def build_refresher_context(gap_seconds, context_tokens):
    """The additionalContext cue. ASCII-only (hyphens, "about" — never an
    em-dash or a math sign) so it survives the cp1252 hook-stdout pipe.
    *context_tokens* None (size unknown) drops only the size sentence."""
    span = humanize_gap(gap_seconds)
    size = (
        f"This session's context is about {context_tokens:,} tokens, and after a gap "
        "this long most of that is written to the prompt cache again on this turn. "
        "State that size in the refresher. "
        if context_tokens
        else ""
    )
    return (
        f"[idle-refresher] The user is returning to this session after about "
        f"{span} away. Before addressing their new message, open your reply with "
        "a short refresher so they can re-orient: what we were working on, the "
        "current state (what is done and what is still in flight), and any "
        "pending to-dos or spawned tiles. Keep it to a few sentences - an "
        f"orientation, not a full report - then address their request. {size}If "
        "their message starts a different task, suggest /clear with a short "
        "hand-off so later turns stop carrying this context. (Session Summaries & "
        "Tile Tracking rule; ADR-095.)"
    )


def _context_tokens_from_path(path):
    """last_context_tokens from a bounded tail read of *path*; None on any
    failure, since the size is optional in the cue (fail-open)."""
    try:
        return last_context_tokens(_hookutil.iter_records_reverse(path))
    except Exception:
        return None


def _last_activity_epoch_from_path(path):
    """last_activity_epoch, sourced from a bounded tail read of *path* instead
    of a fully materialized record list -- None on any failure (fail-open),
    matching the old _read_records contract this replaces (dev-env#679)."""
    if not path:
        return None
    try:
        return last_activity_epoch(_hookutil.iter_records_reverse(path))
    except Exception:
        return None


def main():
    _hookutil.record_heartbeat("idle-refresher")
    try:
        data = json.loads(sys.stdin.read() or "{}")
        if not isinstance(data, dict):
            sys.exit(0)
    except Exception:
        sys.exit(0)

    try:
        prompt = data.get("prompt", "") or ""
        # Automated sessions (scheduled tasks, CI monitors, etc.) — no human to orient.
        if is_automated_prompt(prompt):
            sys.exit(0)

        path = data.get("transcript_path", "") or ""
        if not path:
            found = _hookutil.find_transcript(data.get("session_id", "") or "")
            path = str(found) if found else ""

        last = _last_activity_epoch_from_path(path)
        if last is None:
            # No assistant record with a parseable timestamp: either the first
            # prompt of a fresh session (no assistant turn yet) or a corrupted
            # transcript. Either way there is nothing reliable to compare
            # against -> skip. (The transcript file's mtime is NOT a usable
            # substitute here: the user's just-submitted prompt is written to
            # the transcript around submit time -- confirmed against a real
            # transcript -- so by hook-fire time mtime is already ~now,
            # collapsing the gap to ~0 in exactly the case this branch exists
            # to handle.)
            sys.exit(0)

        gap = compute_gap_seconds(time.time(), last)
        threshold_seconds = load_threshold_minutes(data.get("cwd", "") or os.getcwd()) * 60
        if not should_refresh(gap, threshold_seconds):
            sys.exit(0)

        payload = {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": build_refresher_context(gap, _context_tokens_from_path(path)),
            }
        }
        sys.stdout.write(json.dumps(payload))
        sys.stdout.flush()
    except Exception:
        # Fail open: a refresher cue is a nicety; never block or disrupt the prompt.
        pass
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(0)
