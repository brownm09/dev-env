#!/usr/bin/env python3
"""Record a desktop session's open AskUserQuestion dialog for the sign-off queue (dev-env#1655).

Purpose: the sign-off queue (`signoff-queue.py`, its page and the `signoff-queue` mod) lists every
Claude session waiting on the user's answer, with its `#local_<id>` link and its questions and
options as asked. The queue runs outside the app and can't see other sessions, so each session
leaves a record while its dialog is open:

- `PreToolUse(AskUserQuestion)` writes `~/.claude/scratch/waiting-sessions/<session id>.json`: the
  app's session id (`CLAUDE_CODE_HOST_SESSION_ID`, the `local_<id>` a link needs), the working
  folder, the time and the tool's `questions` verbatim. A session with no `local_` id (a terminal or
  headless run) writes nothing: there is no session link to give.
- `PostToolUse(AskUserQuestion)` removes it: the question was answered.
- `UserPromptSubmit` removes it: the user is back at that session's prompt, which also covers a
  dialog dismissed with Esc.

The queue also drops a record whose session `claude agents --json` no longer lists, or lists as
idle, so a clear that never ran costs nothing. Writing prunes records older than a week.

Fail direction: fails open. It never blocks and prints nothing; any error exits 0.
Design record: https://github.com/brownm09/dev-env/issues/1655
"""
import json
import os
import sys
import time
from pathlib import Path

import _hookutil
from _hookinput import load_hook_input

TOOL = "AskUserQuestion"
MAX_AGE = 7 * 24 * 3600  # seconds; no dialog stays open this long
DIR_OVERRIDE = "WAITING_SESSIONS_DIR_OVERRIDE"  # tests only


def records_dir() -> Path:
    override = os.environ.get(DIR_OVERRIDE)
    return Path(override) if override else _hookutil.SCRATCH / "waiting-sessions"


def record_path(folder: Path, session_id: str) -> Path | None:
    if not isinstance(session_id, str) or not _hookutil._SAFE_SESSION_ID.match(session_id):
        return None
    return folder / f"{session_id}.json"


def prune(folder: Path, now: float) -> None:
    for p in folder.glob("*.json"):
        try:
            if now - p.stat().st_mtime > MAX_AGE:
                p.unlink()
        except OSError:
            pass


def write(folder: Path, path: Path, data: dict) -> None:
    host = os.environ.get("CLAUDE_CODE_HOST_SESSION_ID", "")
    tool_input = data.get("tool_input")
    questions = tool_input.get("questions") if isinstance(tool_input, dict) else None
    if not host.startswith("local_") or not isinstance(questions, list) or not questions:
        return
    now = time.time()
    record = {"version": 1, "sessionId": data["session_id"], "hostSessionId": host,
              "cwd": data.get("cwd") or os.getcwd(), "askedAt": now, "questions": questions}
    folder.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record), encoding="utf-8")
    os.replace(tmp, path)
    prune(folder, now)


def main() -> None:
    _hookutil.record_heartbeat("waiting-session-record")
    data = load_hook_input()
    if data is None or data.get("agent_id"):
        return  # a subagent's call is not the session's own dialog
    event = data.get("hook_event_name")
    if event in ("PreToolUse", "PostToolUse") and data.get("tool_name") != TOOL:
        return
    folder = records_dir()
    path = record_path(folder, data.get("session_id"))
    if path is None:
        return
    if event == "PreToolUse":
        write(folder, path, data)
    elif event in ("PostToolUse", "UserPromptSubmit"):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(0)
