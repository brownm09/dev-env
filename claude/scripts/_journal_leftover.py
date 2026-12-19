#!/usr/bin/env python3
"""Leftover journal edits: which session left a journal file uncommitted, and whether it is idle.

Purpose: shared logic for dev-env#1699. One session's uncommitted edit to a dated journal
file in the shared engineering-journal checkout stops git moving that checkout to another
day's branch, so other sessions can't commit their stubs and the compose liveness check
stops. This module lets the session that made the edit be told at its own Stop, and lets a
later process commit the edit once that session has gone idle, without touching an active
session's edit or another session's content.

How a writer is known. Searching every transcript for a path is far too slow for a hook,
so the writing session identifies itself: at each Stop, `journal-stop-check.py` calls
`claim_own_edits`, which reads the session's transcript and its subagents' transcripts,
finds the dated journal files they wrote with Write/Edit that are still dirty, and records
the session as each file's writer, with the file's content hash and the transcript's size.
A file is claimed only when nothing changed it after the session's own last successful
write (its mtime is no later than that write's tool result, plus a little slack), so a
session that wrote a file earlier never claims another session's newer content.

How idle is decided. Not by age alone: a session can wait inside a turn for hours (an
`AskUserQuestion` answer, a long tool call) without writing to its transcript, so no age
limit separates "paused" from "gone" (the measurement is in ADR-119 Amendment 3). Instead a
writer is idle when its transcript has no `user` or `assistant` record after the offset
recorded at its last Stop, none of its subagent transcripts changed since that Stop, and
that Stop is at least LEFTOVER_IDLE_MINUTES old. Housekeeping records Claude Code appends
after a Stop (titles, hook summaries, queue entries) don't count. A file with no record,
whose transcript can't be read, or whose content no longer matches the recorded hash, is
never acted on.

The decisions (`writer_state`, `plan`) are pure. `claim_own_edits` and `commit_idle_edits`
run git; `journal-stop-check.py`, `commit-idle-journal-edits.py` and
`new-day-journal-check.py` call them.
"""
import _winsubp  # noqa: F401  -- suppress console windows on Windows
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from _hookutil import iter_tool_uses, load_records

# The Stop must be this old before a leftover edit is committed for its session. The
# session has already been told at that Stop (exit 2 makes it continue), so this is only
# headroom for the continuation to commit, and for a user about to type the next prompt.
# Same headroom as new-day-journal-check.py's STALE_CANONICAL_IDLE_MINUTES (dev-env#911),
# whose measured legitimate hops took 9 seconds to 6 minutes.
LEFTOVER_IDLE_MINUTES = 15

# A record older than this is dropped: its edit was committed or discarded long ago.
RECORD_MAX_AGE_DAYS = 14

# A file whose mtime is later than the session's last successful write to it by more than
# this was changed by someone else afterwards. Write and Edit set the mtime before their
# tool result is recorded, so the margin only covers clock rounding between the two.
CLAIM_SLACK_SECONDS = 60

# The commit stage needs this much of the caller's time budget left to start.
MIN_COMMIT_SECONDS = 8

# Dated journal content written by sessions: sessions/<project>/YYYY-MM-DD_HHMMSS.stub.md
# or .manifest.jsonl. The same files check-journal-compose-liveness.py stops on.
DATED_FILE = re.compile(r"^sessions/([^/]+)/(\d{4}-\d{2}-\d{2})_\d{6}\.(?:stub\.md|manifest\.jsonl)$")

WRITE_TOOLS = {"Write", "Edit", "MultiEdit"}
# Record types that mean the session did something after its Stop.
ACTIVITY_TYPES = {"user", "assistant"}
# Files in the git dir that mean a merge, cherry-pick, revert or rebase is in progress.
IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply")
# Never prompt for credentials: these run from hooks and scheduled tasks with no one to answer.
NON_INTERACTIVE = {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}


def default_writers_dir() -> Path:
    return Path.home() / ".claude" / "scratch" / "journal-writers"


def file_date(path: str) -> str | None:
    """The YYYY-MM-DD in a dated journal file's name, or None for any other path."""
    m = DATED_FILE.match(path)
    return m.group(2) if m else None


def file_project(path: str) -> str | None:
    m = DATED_FILE.match(path)
    return m.group(1) if m else None


def dirty_dated_files(porcelain: str) -> list[str]:
    """Dated journal files that `git status --porcelain` shows as added, modified or
    untracked. Deletions are left to the open-PR and tile shard rules, renames to the
    session doing them, and conflicted files (U, AA, DD) to whoever is resolving them."""
    out = []
    for line in porcelain.splitlines():
        if len(line) < 4:
            continue
        code, path = line[:2], line[3:].strip().strip('"')
        if "D" in code or "R" in code or "U" in code or code == "AA" or " -> " in path:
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
    rel = os.path.normpath(file_path)[len(os.path.normpath(str(journal_root))) + 1:]
    return rel.replace("\\", "/")


def _epoch(stamp) -> float | None:
    if not isinstance(stamp, str):
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def paths_written(records: list, journal_root: Path) -> dict[str, float | None]:
    """Dated journal files these records wrote with Write, Edit or MultiEdit, relative to
    the journal root, each mapped to the time of its last successful write: the timestamp
    of the tool result, or None when no successful result is recorded. One transcript
    only: a caller wanting subagents' writes passes their transcripts too."""
    results = {}
    for rec in records:
        if not isinstance(rec, dict) or rec.get("type") != "user":
            continue
        content = (rec.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for item in content:
            if isinstance(item, dict) and item.get("type") == "tool_result" and not item.get("is_error"):
                results[item.get("tool_use_id")] = _epoch(rec.get("timestamp"))
    out: dict[str, float | None] = {}
    for _i, _rec, item in iter_tool_uses(records):
        if item.get("name") not in WRITE_TOOLS:
            continue
        fp = (item.get("input") or {}).get("file_path")
        if not isinstance(fp, str):
            continue
        rel = relative_journal_path(fp, journal_root)
        if not (rel and file_date(rel)):
            continue
        when = results.get(item.get("id"))
        if when is not None or rel not in out:
            out[rel] = when if when is not None else out.get(rel)
    return out


def subagent_transcripts(transcript: Path) -> list[Path]:
    """The session's subagent transcripts: <session-id>/subagents/agent-*.jsonl beside it."""
    folder = transcript.with_suffix("") / "subagents"
    try:
        return sorted(folder.glob("agent-*.jsonl"))
    except OSError:
        return []


def content_hash(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _record_file(path: str, writers_dir: Path) -> Path:
    return writers_dir / (hashlib.sha1(path.encode("utf-8")).hexdigest() + ".json")


def record_writer(path: str, session_id: str, transcript: Path, digest: str,
                  writers_dir: Path, now: float | None = None) -> None:
    """Record `session_id` as the writer of `path` with content `digest`, as of this Stop."""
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
        "sha256": digest,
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


def _all_records(writers_dir: Path) -> list[dict]:
    out = []
    try:
        files = list(writers_dir.glob("*.json"))
    except OSError:
        return out
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("path"), str):
            out.append(data)
    return out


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
    nothing). Reads only the bytes after the offset, a line at a time."""
    try:
        with open(transcript, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            if fh.tell() < offset:
                return None
            fh.seek(offset)
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("type") in ACTIVITY_TYPES:
                    return True
    except OSError:
        return None
    return False


def subagent_activity_after(transcript: Path, since: float) -> bool:
    """True when any of the session's subagent transcripts changed after `since`: a
    subagent still working means the session is not idle."""
    for sub in subagent_transcripts(transcript):
        try:
            if sub.stat().st_mtime > since:
                return True
        except OSError:
            continue
    return False


def writer_state(writer: dict | None, now: float) -> str:
    """'idle', 'active' or 'unknown' for a file's recorded writer.

    unknown: no record, or its transcript can't be read. active: the session or one of its
    subagents did something after its last Stop, or that Stop is under
    LEFTOVER_IDLE_MINUTES old. idle: none of these."""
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
    if after or subagent_activity_after(transcript, stopped_at):
        return "active"
    if now - stopped_at < LEFTOVER_IDLE_MINUTES * 60:
        return "active"
    return "idle"


def plan(dirty: list[str], branch: str | None, writers: dict, composed: set[tuple[str, str]],
         now: float) -> tuple[list[str], list[str]]:
    """Decide which dirty dated files to commit for their idle writers.

    Returns (paths to commit, one note per file left alone). A file is committed only when
    its writer is idle, the canonical is on draft/<its date>, and that project's day isn't
    composed. Every other case leaves it, so no branch is switched and no active session's
    file moves. The content check happens at commit time, against the file on disk.
    """
    commit, notes = [], []
    for path in dirty:
        d = file_date(path)
        state = writer_state(writers.get(path), now)
        if state != "idle":
            notes.append(f"{path}: writer {state}, left alone")
        elif (file_project(path), d) in composed:
            notes.append(f"{path}: {d} is already composed, left for a session to move to today")
        elif branch != f"draft/{d}":
            notes.append(f"{path}: the canonical is on {branch or 'no branch'}, not draft/{d}, left alone")
        else:
            commit.append(path)
    return commit, notes


class _Clock:
    """The caller's time budget. Every git call gets at most what is left of it."""

    def __init__(self, budget: float | None):
        self.deadline = None if budget is None else time.monotonic() + budget

    def left(self, cap: float) -> float:
        if self.deadline is None:
            return cap
        return max(0.5, min(cap, self.deadline - time.monotonic()))

    def remaining(self) -> float:
        return float("inf") if self.deadline is None else self.deadline - time.monotonic()


def _git(repo: Path, *args: str, timeout: float = 15) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout,
                          stdin=subprocess.DEVNULL)


def _git_network(repo: Path, *args: str, timeout: float) -> tuple[int | None, str]:
    """Run a git command that talks to the remote: never prompts, and its output goes to a
    file rather than a pipe, so a credential helper left running can't hold the call open
    past its timeout. Returns (exit code or None on timeout, last line of output)."""
    env = dict(os.environ, **NON_INTERACTIVE)
    with tempfile.TemporaryFile() as out:
        try:
            r = subprocess.run(["git", *args], cwd=repo, stdin=subprocess.DEVNULL,
                               stdout=out, stderr=out, env=env, timeout=timeout)
            code = r.returncode
        except subprocess.TimeoutExpired:
            return None, "timed out"
        out.seek(0)
        lines = out.read().decode("utf-8", errors="replace").strip().splitlines()
    return code, (lines[-1] if lines else "")


def _porcelain(repo: Path, clock: _Clock) -> str | None:
    r = _git(repo, "--no-optional-locks", "status", "--porcelain", "--untracked-files=all",
             "--", "sessions", timeout=clock.left(10))
    return r.stdout if r.returncode == 0 else None


def operation_in_progress(repo: Path, clock: _Clock | None = None) -> bool:
    """True when a merge, cherry-pick, revert or rebase is under way in the checkout, or the
    git dir can't be read: someone is resolving it, so nothing is committed."""
    clock = clock or _Clock(None)
    r = _git(repo, "rev-parse", "--absolute-git-dir", timeout=clock.left(10))
    if r.returncode != 0:
        return True
    git_dir = Path(r.stdout.strip())
    return any((git_dir / name).exists() for name in IN_PROGRESS)


def claim_own_edits(transcript: Path, session_id: str, repo: Path,
                    writers_dir: Path | None = None, now: float | None = None) -> tuple[list[str], bool]:
    """At a Stop: the dated journal files this session (or its subagents) wrote that are still
    uncommitted, recording the session as each one's writer. Returns (claimed paths, whether
    any is new or changed since the session's last Stop), so the caller tells the session
    once per content rather than at every Stop.

    A file is claimed only when its mtime is no later than the session's last successful
    write to it (plus CLAIM_SLACK_SECONDS): later content is someone else's. Records for
    files this session wrote that are now clean are dropped."""
    writers_dir = writers_dir or default_writers_dir()
    now = time.time() if now is None else now
    marker = repo.name.lower().encode("utf-8")
    written: dict[str, float | None] = {}
    for t in [transcript, *subagent_transcripts(transcript)]:
        try:
            if marker not in t.read_bytes().lower():
                continue  # cheap pre-check: never mentions the journal, so wrote nothing there
            for rel, when in paths_written(load_records(t), repo).items():
                prev = written.get(rel)
                if rel not in written or (when is not None and (prev is None or when > prev)):
                    written[rel] = when  # keep the latest successful write across transcripts
        except (OSError, ValueError):
            continue
    if not written:
        return [], False
    clock = _Clock(10)
    porcelain = _porcelain(repo, clock)
    if porcelain is None or operation_in_progress(repo, clock):
        return [], False
    dirty = {_norm(p): p for p in dirty_dated_files(porcelain)}
    claimed, changed = [], False
    for rel, when in written.items():
        git_path = dirty.get(_norm(rel))
        if git_path is None:
            old = read_writer(rel, writers_dir)
            if old and old.get("session_id") == session_id:
                forget_writer(rel, writers_dir)  # committed or reverted since: nothing to track
            continue
        full = repo / git_path
        try:
            mtime = full.stat().st_mtime
        except OSError:
            continue
        if when is None or mtime > when + CLAIM_SLACK_SECONDS:
            continue  # changed after this session's last write: not this session's content
        digest = content_hash(full)
        if digest is None:
            continue
        old = read_writer(git_path, writers_dir)
        if not old or old.get("session_id") != session_id or old.get("sha256") != digest:
            changed = True
        record_writer(git_path, session_id, transcript, digest, writers_dir, now)
        claimed.append(git_path)
    return sorted(claimed), changed


def _composed_pairs(repo: Path, clock: _Clock) -> set[tuple[str, str]] | None:
    """(project, date) pairs with a composed file on origin/main, read from the last fetch:
    a sessions/<project>/<D>-<slug>.md directly in the project directory, the same rule as
    new-day-journal-check.py's composed_project_dates_on_main (dev-env#1206, #1209). None
    when unreadable."""
    r = _git(repo, "ls-tree", "-r", "--name-only", "origin/main", "--", "sessions",
             timeout=clock.left(15))
    if r.returncode != 0:
        return None
    pairs = set()
    for line in r.stdout.splitlines():
        parts = line.split("/")
        if len(parts) != 3:
            continue
        name = parts[2]
        if name.endswith(".stub.md") or not name.endswith(".md"):
            continue
        if re.match(r"\d{4}-\d{2}-\d{2}-", name):
            pairs.add((parts[1], name[:10]))
    return pairs


def _branch(repo: Path, clock: _Clock) -> str | None:
    head = _git(repo, "symbolic-ref", "--short", "-q", "HEAD", timeout=clock.left(10))
    return head.stdout.strip() if head.returncode == 0 else None


def commit_idle_edits(repo: Path, writers_dir: Path | None = None, now: float | None = None,
                      budget: float | None = None) -> list[str]:
    """Commit dated journal files whose writing session is idle to their own day's branch,
    and push it. Returns one line per commit, or per recorded file left alone; empty when
    there was nothing to do. Never raises: a failure is reported in the returned lines.
    `budget` caps the seconds this call may take, for a caller with a time limit."""
    writers_dir = writers_dir or default_writers_dir()
    now = time.time() if now is None else now
    clock = _Clock(budget)
    try:
        prune_writers(writers_dir, now)
        records = _all_records(writers_dir)
        if not records:
            return []
        porcelain = _porcelain(repo, clock)
        if porcelain is None:
            return []
        dirty = set(dirty_dated_files(porcelain))
        writers = {}
        for rec in records:
            if rec["path"] in dirty:
                writers[rec["path"]] = rec
            else:
                forget_writer(rec["path"], writers_dir)  # committed or reverted since
        if not writers:
            return []  # no recorded writer: the 24-hour stale-edit rule still applies
        if operation_in_progress(repo, clock):
            return ["a merge, rebase, cherry-pick or revert is in progress; nothing committed"]
        branch = _branch(repo, clock)
        composed = _composed_pairs(repo, clock)
        if composed is None:
            return ["origin/main can't be read; nothing committed"]
        to_commit, notes = plan(sorted(writers), branch, writers, composed, now)
        lines = [f"left alone: {n}" for n in notes]
        if not to_commit:
            return lines
        if clock.remaining() < MIN_COMMIT_SECONDS:
            return lines + ["too little time left in this run; left for the next one"]
        # Re-read just before committing, so a writer that resumed, content that changed or
        # a branch that moved since the first read is not acted on.
        if _branch(repo, clock) != branch:
            return lines + ["the canonical's branch changed while checking; nothing committed"]
        ready = []
        for p in to_commit:
            rec = read_writer(p, writers_dir)
            if writer_state(rec, time.time()) != "idle":
                lines.append(f"left alone: {p}: writer became active")
            elif not rec or content_hash(repo / p) != rec.get("sha256"):
                lines.append(f"left alone: {p}: changed since its writer's Stop, so not that session's content")
            else:
                ready.append(p)
        if not ready:
            return lines
        sessions = ", ".join(sorted({writers[p]["session_id"] for p in ready}))
        result = _git(repo, "add", "--", *ready, timeout=clock.left(15))
        if result.returncode == 0:
            msg = f"journal: commit leftover edit of idle session {sessions} (dev-env#1699)"
            result = _git(repo, "commit", "-m", msg, "--", *ready, timeout=clock.left(15))
        if result.returncode != 0:
            _git(repo, "reset", "-q", "--", *ready, timeout=clock.left(10))
            err = (result.stderr or result.stdout).strip().splitlines()
            return lines + [f"commit failed on {branch}: {err[-1] if err else 'no output'}"]
        for p in ready:
            forget_writer(p, writers_dir)
        after = _branch(repo, clock)
        if after != branch:
            return lines + [f"committed {', '.join(ready)}, but the canonical is now on "
                            f"{after or 'no branch'}, not {branch}; check where the commit landed"]
        pushed = _push(repo, branch, clock)
        verb = "committed and pushed" if not pushed else "committed"
        lines.append(f"{verb} to {branch} for idle session {sessions}: {', '.join(ready)}")
        return lines + pushed
    except Exception as exc:  # never break the caller
        return [f"leftover-edit check failed: {exc}"]


def _push(repo: Path, branch: str, clock: _Clock) -> list[str]:
    """Push `branch`, but only when it still exists on origin: a draft branch deleted after
    its compose merged must not be re-created."""
    if clock.remaining() < 3:
        return [f"{branch} not pushed (no time left); the next session to push it carries the commit"]
    code, why = _git_network(repo, "ls-remote", "--exit-code", "origin", f"refs/heads/{branch}",
                             timeout=clock.left(10))
    if code == 2:
        return [f"{branch} no longer exists on origin, so it was not pushed; move the commit "
                f"to today's draft branch"]
    if code != 0:
        return [f"push of {branch} skipped (origin unreachable: {why or 'no output'}); the next "
                f"session to push {branch} carries the commit"]
    code, why = _git_network(repo, "push", "origin", branch, timeout=clock.left(20))
    if code != 0:
        return [f"push of {branch} failed ({why or 'no output'}); the next session to push "
                f"{branch} carries the commit"]
    return []
