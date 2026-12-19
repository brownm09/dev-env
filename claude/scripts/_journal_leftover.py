#!/usr/bin/env python3
"""Leftover journal edits: which session left a journal file uncommitted, and whether it is idle.

Purpose: shared logic for dev-env#1699. One session's uncommitted edit to a dated journal
file in the shared engineering-journal checkout keeps that checkout on its draft branch,
so other sessions can't commit their stubs and the compose liveness check stops. This
module lets the session that made the edit be told at its own Stop, and lets a later
process commit the edit once that session has gone idle, without touching an active
session's edit.

How a writer is known. Searching every transcript for a path is far too slow for a hook,
so the writing session identifies itself: at each Stop, `journal-stop-check.py` reads its
own transcript, finds the journal files it wrote with Write/Edit that are still dirty, and
records itself as each file's writer here, with the transcript's size at that moment.

How idle is decided. Not by age alone: a session can wait inside a turn for hours (an
`AskUserQuestion` answer, a long tool call) without writing to its transcript, so no age
limit separates "paused" from "gone" (the measurement is in ADR-119 Amendment 3). Instead a
writer is idle when its transcript has no `user` or `assistant` record after the offset
recorded at its last Stop, and that Stop is at least LEFTOVER_IDLE_MINUTES old. A session
that does anything after its Stop, including resuming for a new prompt or waiting on a
question mid-turn, appends such a record and so counts as active until its next Stop
records it again. Housekeeping records Claude Code appends after a Stop (titles, hook
summaries, queue entries) don't count. A file with no record, or whose transcript can't be
read, is never acted on.

The decisions (`writer_state`, `plan`) are pure. `commit_idle_edits` is the one function
that runs git; `commit-idle-journal-edits.py` and `new-day-journal-check.py` call it.
"""
import _winsubp  # noqa: F401  -- suppress console windows on Windows
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

from _hookutil import iter_tool_uses

# The Stop must be this old before a leftover edit is committed for its session. The
# session has already been told at that Stop (exit 2 makes it continue), so this is only
# headroom for the continuation to commit, and for a user about to type the next prompt.
# Same headroom as new-day-journal-check.py's STALE_CANONICAL_IDLE_MINUTES (dev-env#911),
# whose measured legitimate hops took 9 seconds to 6 minutes.
LEFTOVER_IDLE_MINUTES = 15

# A record older than this is dropped: its edit was committed or discarded long ago.
RECORD_MAX_AGE_DAYS = 14

# Dated journal content written by sessions: sessions/<project>/YYYY-MM-DD_HHMMSS.stub.md
# or .manifest.jsonl. The same files check-journal-compose-liveness.py stops on.
DATED_FILE = re.compile(r"^sessions/[^/]+/(\d{4}-\d{2}-\d{2})_\d{6}\.(?:stub\.md|manifest\.jsonl)$")

WRITE_TOOLS = {"Write", "Edit", "MultiEdit"}
# Record types that mean the session did something after its Stop.
ACTIVITY_TYPES = {"user", "assistant"}


def default_writers_dir() -> Path:
    """Where writer records live; JOURNAL_WRITERS_DIR overrides it so tests never touch the
    real records."""
    override = os.environ.get("JOURNAL_WRITERS_DIR")
    return Path(override) if override else Path.home() / ".claude" / "scratch" / "journal-writers"


def file_date(path: str) -> str | None:
    """The YYYY-MM-DD in a dated journal file's name, or None for any other path."""
    m = DATED_FILE.match(path)
    return m.group(1) if m else None


def dirty_dated_files(porcelain: str) -> list[str]:
    """Dated journal files that `git status --porcelain` shows as added, modified or
    untracked. Deletions are left to the open-PR and tile shard rules, and renames to the
    session doing them."""
    out = []
    for line in porcelain.splitlines():
        if len(line) < 4:
            continue
        code, path = line[:2], line[3:].strip().strip('"')
        if "D" in code or "R" in code or " -> " in path:
            continue
        if file_date(path):
            out.append(path)
    return out


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def relative_journal_path(file_path: str, journal_root: Path) -> str | None:
    """`file_path` relative to the journal root, with forward slashes, or None when it is
    outside the root."""
    root = _norm(str(journal_root))
    full = _norm(file_path)
    if not full.startswith(root + os.sep):
        return None
    # Slice the original spelling so the result keeps the real case git reports.
    rel = os.path.normpath(file_path)[len(os.path.normpath(str(journal_root))) + 1:]
    return rel.replace("\\", "/")


def paths_written(records: list, journal_root: Path) -> set[str]:
    """Dated journal files this transcript wrote with Write, Edit or MultiEdit, relative to
    the journal root. Subagent (sidechain) calls count too: the session owns their edits."""
    out = set()
    for _i, _rec, item in iter_tool_uses(records):
        if item.get("name") not in WRITE_TOOLS:
            continue
        fp = (item.get("input") or {}).get("file_path")
        if not isinstance(fp, str):
            continue
        rel = relative_journal_path(fp, journal_root)
        if rel and file_date(rel):
            out.add(rel)
    return out


def _record_file(path: str, writers_dir: Path) -> Path:
    return writers_dir / (hashlib.sha1(path.encode("utf-8")).hexdigest() + ".json")


def record_writer(path: str, session_id: str, transcript: Path, writers_dir: Path,
                  now: float | None = None) -> None:
    """Record `session_id` as the writer of `path`, as of this Stop. Overwrites an older
    record: the latest session to stop with the file dirty is the one to ask."""
    try:
        offset = transcript.stat().st_size
    except OSError:
        return
    writers_dir.mkdir(parents=True, exist_ok=True)
    _record_file(path, writers_dir).write_text(json.dumps({
        "path": path,
        "session_id": session_id,
        "transcript": str(transcript),
        "offset": offset,
        "stopped_at": time.time() if now is None else now,
    }), encoding="utf-8")


def read_writer(path: str, writers_dir: Path) -> dict | None:
    try:
        data = json.loads(_record_file(path, writers_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("path") == path else None


def forget_writer(path: str, writers_dir: Path) -> None:
    try:
        _record_file(path, writers_dir).unlink()
    except OSError:
        pass


def prune_writers(writers_dir: Path, now: float | None = None) -> None:
    """Drop records older than RECORD_MAX_AGE_DAYS. Best-effort."""
    limit = (time.time() if now is None else now) - RECORD_MAX_AGE_DAYS * 86400
    try:
        for f in writers_dir.glob("*.json"):
            try:
                if f.stat().st_mtime < limit:
                    f.unlink()
            except OSError:
                pass
    except OSError:
        pass


def activity_after(transcript: Path, offset: int) -> bool | None:
    """True when the transcript has a user or assistant record after `offset`, False when it
    has none, None when it can't be read or has shrunk (rewritten, so the offset means
    nothing). Reads only the bytes after the offset."""
    try:
        with open(transcript, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            if fh.tell() < offset:
                return None
            fh.seek(offset)
            tail = fh.read()
    except OSError:
        return None
    for line in tail.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("type") in ACTIVITY_TYPES:
            return True
    return False


def writer_state(writer: dict | None, now: float) -> str:
    """'idle', 'active' or 'unknown' for a file's recorded writer.

    unknown: no record, or its transcript can't be read. active: the session did something
    after its last Stop, or that Stop is under LEFTOVER_IDLE_MINUTES old. idle: neither."""
    if not writer:
        return "unknown"
    try:
        transcript = Path(writer["transcript"])
        offset = int(writer["offset"])
        stopped_at = float(writer["stopped_at"])
    except (KeyError, TypeError, ValueError):
        return "unknown"
    after = activity_after(transcript, offset)
    if after is None:
        return "unknown"
    if after or now - stopped_at < LEFTOVER_IDLE_MINUTES * 60:
        return "active"
    return "idle"


def plan(dirty: list[str], branch: str | None, writers: dict, composed: set[str],
         now: float) -> tuple[list[str], list[str]]:
    """Decide which dirty dated files to commit for their idle writers.

    Returns (paths to commit, one note per file left alone). A file is committed only when
    its writer is idle, the canonical is on draft/<its date>, and that day isn't composed.
    Every other case leaves it, so no branch is switched and no active session's file moves.
    """
    commit, notes = [], []
    for path in dirty:
        d = file_date(path)
        state = writer_state(writers.get(path), now)
        if state != "idle":
            notes.append(f"{path}: writer {state}, left alone")
        elif d in composed:
            notes.append(f"{path}: {d} is already composed, left for a session to move to today")
        elif branch != f"draft/{d}":
            notes.append(f"{path}: the canonical is on {branch or 'no branch'}, not draft/{d}, left alone")
        else:
            commit.append(path)
    return commit, notes


def _git(repo: Path, *args: str, timeout: int = 15) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def _composed_dates(repo: Path, dates: set[str]) -> set[str]:
    """Which of `dates` already have a composed file on origin/main
    (sessions/<project>/<D>-<slug>.md), read from the last fetch."""
    r = _git(repo, "ls-tree", "-r", "--name-only", "origin/main", "--", "sessions")
    if r.returncode != 0:
        return set(dates)  # unreadable: treat as composed, which leaves the file alone
    names = r.stdout.splitlines()
    return {d for d in dates if any(f"/{d}-" in n for n in names)}


def _branch(repo: Path) -> str | None:
    head = _git(repo, "symbolic-ref", "--short", "-q", "HEAD")
    return head.stdout.strip() if head.returncode == 0 else None


def commit_idle_edits(repo: Path, writers_dir: Path | None = None, push: bool = True,
                      now: float | None = None, push_timeout: int = 20) -> list[str]:
    """Commit dated journal files whose writing session is idle to their own day's branch,
    and push it. Returns one line per commit, or per recorded file left alone; empty when
    there was nothing to do. Never raises: a failure is reported in the returned lines."""
    writers_dir = writers_dir or default_writers_dir()
    now = time.time() if now is None else now
    try:
        prune_writers(writers_dir, now)
        status = _git(repo, "status", "--porcelain", "--untracked-files=all", "--", "sessions")
        if status.returncode != 0:
            return []
        writers = {p: read_writer(p, writers_dir) for p in dirty_dated_files(status.stdout)}
        writers = {p: w for p, w in writers.items() if w}
        if not writers:
            return []  # no recorded writer: the 24-hour stale-edit rule still applies
        branch = _branch(repo)
        composed = _composed_dates(repo, {file_date(p) for p in writers})
        to_commit, notes = plan(sorted(writers), branch, writers, composed, now)
        lines = [f"left alone: {n}" for n in notes]
        # Re-read just before committing, so a writer that resumed or a branch that moved
        # since the first read is not acted on.
        if to_commit and _branch(repo) != branch:
            return lines + ["the canonical's branch changed while checking; nothing committed"]
        to_commit = [p for p in to_commit
                     if writer_state(read_writer(p, writers_dir), time.time()) == "idle"]
        if not to_commit:
            return lines
        sessions = ", ".join(sorted({writers[p]["session_id"] for p in to_commit}))
        result = _git(repo, "add", "--", *to_commit)
        if result.returncode == 0:
            msg = f"journal: commit leftover edit of idle session {sessions} (dev-env#1699)"
            result = _git(repo, "commit", "-m", msg, "--", *to_commit)
        if result.returncode != 0:
            err = (result.stderr or result.stdout).strip().splitlines()
            return lines + [f"commit failed on {branch}: {err[-1] if err else 'no output'}"]
        for p in to_commit:
            forget_writer(p, writers_dir)
        lines.append(f"committed to {branch} for idle session {sessions}: {', '.join(to_commit)}")
        if push:
            try:
                pushed = _git(repo, "push", "origin", branch, timeout=push_timeout)
                why = "" if pushed.returncode == 0 else (pushed.stderr.strip().splitlines() or ["failed"])[-1]
            except subprocess.TimeoutExpired:
                why = "timed out"
            if why:
                lines.append(f"push of {branch} failed ({why}); the next session to push "
                             f"{branch} carries the commit")
        return lines
    except Exception as exc:  # never break the caller
        return [f"leftover-edit check failed: {exc}"]
