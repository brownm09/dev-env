#!/usr/bin/env python3
"""Shared state for the background worktree npm install (dev-env#1072).

Purpose: the install lock and the recorded install outcome, shared by worktree-npm-install.py, worktree-npm-notice.py and reclaim-worktree-disk.py.

Kept apart from the installer so a reader of this state (reclamation, the notice)
depends only on this small module, not on the installer's scanner and gate.

The lock file, `nm_install_lock_<digest>.flag` in the scratch directory, is the
contract all three share. It is created with O_CREAT | O_EXCL and holds one
`<pid> <start>` line per holder: the hook process, then the install shell it
starts. `<start>` is the process start time (0 when unreadable), so a PID that
Windows has reused for another process doesn't count as the holder. The result
file, `nm_install_result_<digest>.flag`, is JSON:
{"ok", "kind", "empty", "text", "at", "inputs", "reported"}.
"""
import hashlib
import json
import os
import time
from pathlib import Path

import _hookutil

INSTALL_LOCK_PREFIX = "nm_install_lock_"
INSTALL_RESULT_PREFIX = "nm_install_result_"

# Upper bound on npm itself. The hook runs async (dev-env#1072), so this, not the
# wired `timeout`, is what bounds it. Measured 2026-12-09 on ANGSTROM-B: a full
# lifting-logbook `npm ci` with the installer's flags took 495 s while other
# worktrees were installing; 1200 s leaves a 2.4x margin.
INSTALL_TIMEOUT_SECONDS = 1200
# The free-space gate's reclaim ladder runs inside the lock before npm starts:
# Tier 1 up to 300 s, Tier 2 up to 60 s.
RECLAIM_TIER1_SECONDS = 300
RECLAIM_TIER2_SECONDS = 60
# After a timeout, taskkill gets 30 s and the final wait 30 s.
KILL_SECONDS = 60
# The longest a live install can hold its lock.
LOCK_HOLD_MAX_SECONDS = (
    RECLAIM_TIER1_SECONDS + RECLAIM_TIER2_SECONDS + INSTALL_TIMEOUT_SECONDS + KILL_SECONDS
)
# A lock older than this is stale whatever its holders say. It must stay above
# LOCK_HOLD_MAX_SECONDS, or a live install's lock could be taken over.
INSTALL_LOCK_STALE_SECONDS = 1800

# A lock is created empty and its holder line written a moment later. An empty lock
# younger than this is being written; an older one was left by the pre-#1072 hook.
LOCK_WRITE_GRACE_SECONDS = 10

# After a refused or failed install, no new one starts for this long, so a failing
# `npm ci` doesn't rerun in the background on every prompt.
FAILED_RETRY_SECONDS = 3600
# Result files are swept after this many days.
RESULT_KEEP_DAYS = 30


def worktree_digest(cwd: str) -> str:
    """Short stable key for one worktree path.

    The path is resolved and case-folded first, so the hook's payload `cwd` and
    `git worktree list`'s path for the same worktree get the same key, whatever
    their slashes, case or junctions. Hashed so the key is a fixed length and free
    of path separators; collisions are not a security boundary here.
    """
    try:
        norm = str(Path(cwd).resolve())
    except (OSError, RuntimeError, ValueError):
        norm = os.path.abspath(cwd)
    norm = os.path.normcase(norm)
    return hashlib.sha1(norm.encode("utf-8", "replace")).hexdigest()[:12]


def scratch_marker(prefix: str, key: str, scratch: "Path | None" = None) -> Path:
    root = scratch if scratch is not None else _hookutil.SCRATCH
    return root / f"{prefix}{key}.flag"


def marker_age_seconds(path: Path) -> "float | None":
    """Age of a marker file, or None when it is absent or unreadable."""
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return None


def write_marker(path: Path, content: str = "") -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return True
    except OSError:
        return False


# --- the lock ------------------------------------------------------------------

def lock_path(cwd_path: Path, scratch: "Path | None" = None) -> Path:
    return scratch_marker(INSTALL_LOCK_PREFIX, worktree_digest(str(cwd_path)), scratch)


def process_start(pid: int) -> "int | None":
    """Start time of running process *pid*; None when it isn't running.

    Returns 0 when the process exists but its start time can't be read. The start
    time is what tells a live holder from an unrelated process that was given the
    same PID after the holder died: Windows reuses PIDs quickly.
    """
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        # use_last_error=True and declared types, per the ctypes docs: windll's
        # GetLastError can be overwritten between calls, and an undeclared HANDLE
        # return is truncated to a C int.
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetProcessTimes.restype = wintypes.BOOL
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            # 87 (invalid parameter) means no such process; anything else, such as
            # access denied, means it exists and we can't look inside.
            return None if ctypes.get_last_error() == 87 else 0
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return 0
            if code.value != 259:  # STILL_ACTIVE
                return None
            times = [wintypes.FILETIME() for _ in range(4)]
            if not k32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
                return 0
            return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except OSError:
        return 0
    return 0


def holder_line(pid: int) -> str:
    return f"{pid} {process_start(pid) or 0}\n"


def _holder_alive(pid: int, start: int) -> bool:
    now = process_start(pid)
    if now is None:
        return False
    return now == 0 or start == 0 or now == start


def lock_holders(text: str) -> "list[tuple[int, int]]":
    """Parse `<pid> <start>` lines; malformed lines (a write in progress) are skipped."""
    holders = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            holders.append((int(parts[0]), int(parts[1])))
    return holders


def lock_is_live(lock: Path) -> bool:
    """A lock counts while it is younger than the stale window and a holder lives.

    The lock lists its holders, the hook process and then the install shell it
    started, each with its process start time. So a lock whose holders have died
    (a session closed mid-install) stops counting at once, a reused PID doesn't keep
    it alive, and the lock stays live while npm runs even if the hook process dies.

    A lock with no holder lines is either being written right now (an exclusive
    create followed by a write) or was left by the pre-dev-env#1072 hook, whose
    installs were all killed at 30 s. Its age tells the two apart.
    """
    age = marker_age_seconds(lock)
    if age is None or age > INSTALL_LOCK_STALE_SECONDS:
        return False
    try:
        text = lock.read_text(encoding="utf-8")
    except OSError:
        return True
    holders = lock_holders(text)
    if not holders:
        return age < LOCK_WRITE_GRACE_SECONDS
    return any(_holder_alive(pid, start) for pid, start in holders)


def acquire_install_lock(cwd_path: Path, scratch: "Path | None" = None) -> bool:
    """Claim the right to run npm in this worktree. True when claimed.

    `npm ci` deletes node_modules before installing, and since dev-env#1072 the
    install is started by two events (SessionStart and UserPromptSubmit) that fire
    moments apart, so two runs routinely race for this lock. It is created with
    O_CREAT | O_EXCL, which the filesystem grants to exactly one of them. A dead or
    stale lock is removed and the exclusive create retried, so of two runs that
    both find it dead, only one wins the create. One narrow race remains: a run that
    judged the old lock dead can remove a lock a faster run created in between. It
    needs a dead lock and two triggers within milliseconds of each other.

    Any error claiming the lock returns False: unable to coordinate means unable to
    install.
    """
    lock = lock_path(cwd_path, scratch)
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    for _ in range(2):
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if lock_is_live(lock):
                return False
            try:
                os.unlink(str(lock))
            except FileNotFoundError:
                pass
            except OSError:
                return False
            continue
        except OSError:
            return False
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(holder_line(os.getpid()))
        return True
    return False


def add_lock_holder(cwd_path: Path, pid: int, scratch: "Path | None" = None) -> None:
    """Add the install shell to the lock, so the lock outlives a dead hook process."""
    try:
        with open(lock_path(cwd_path, scratch), "a", encoding="utf-8") as f:
            f.write(holder_line(pid))
    except OSError:
        pass


def release_install_lock(cwd_path: Path, scratch: "Path | None" = None) -> None:
    """Remove the lock, but only if this process is its first holder.

    Another run's lock is never deleted: that would make the notice report an
    install as finished while npm is still extracting.
    """
    lock = lock_path(cwd_path, scratch)
    try:
        holders = lock_holders(lock.read_text(encoding="utf-8"))
        if holders and holders[0][0] == os.getpid():
            lock.unlink()
    except OSError:
        pass


def install_running(cwd_path: Path, scratch: "Path | None" = None) -> bool:
    """True while a live install lock is held for this worktree."""
    return lock_is_live(lock_path(cwd_path, scratch))


def other_install_running(cwd_path: Path, scratch: "Path | None" = None) -> bool:
    """True when a live install lock is held for any worktree other than *cwd_path*."""
    root = scratch if scratch is not None else _hookutil.SCRATCH
    own = lock_path(cwd_path, scratch).name
    try:
        locks = [p for p in root.glob(INSTALL_LOCK_PREFIX + "*.flag") if p.name != own]
    except OSError:
        return True  # can't tell: assume one is running, so nothing destructive runs
    return any(lock_is_live(p) for p in locks)


def sweep_stale_install_locks(scratch: "Path | None" = None) -> int:
    """Delete stale install locks. Returns how many went.

    Before dev-env#1072 every killed install left its lock behind, so scratch filled
    with them. A stale lock is already ignored by acquire_install_lock(); this only
    stops them piling up. Called just before an install, never on every prompt.
    """
    root = scratch if scratch is not None else _hookutil.SCRATCH
    removed = 0
    try:
        locks = list(root.glob(INSTALL_LOCK_PREFIX + "*.flag"))
    except OSError:
        return 0
    for path in locks:
        age = marker_age_seconds(path)
        if age is not None and age > INSTALL_LOCK_STALE_SECONDS:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    return removed


# --- the recorded outcome --------------------------------------------------------

def result_path(cwd_path: Path, scratch: "Path | None" = None) -> Path:
    return scratch_marker(INSTALL_RESULT_PREFIX, worktree_digest(str(cwd_path)), scratch)


def _inputs(cwd_path: Path) -> "list[float | None]":
    """mtimes of the files an install reads, so a recorded result can go stale."""
    out = []
    for name in ("package.json", "package-lock.json"):
        try:
            out.append((cwd_path / name).stat().st_mtime)
        except OSError:
            out.append(None)
    return out


def read_install_result(cwd_path: Path, scratch: "Path | None" = None) -> "dict | None":
    """The last install's recorded outcome here, or None when none is recorded."""
    try:
        data = json.loads(result_path(cwd_path, scratch).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def record_result(cwd_path: Path, ok: bool, kind: str, text: str,
                  scratch: "Path | None" = None) -> None:
    """Record how an install ended. *kind* is ok, refused, failed or timeout."""
    empty = ok and not (cwd_path / "node_modules").exists()
    write_marker(result_path(cwd_path, scratch), json.dumps({
        "ok": ok, "kind": kind, "empty": empty, "text": text,
        "at": time.time(), "inputs": _inputs(cwd_path), "reported": False,
    }))


def mark_reported(cwd_path: Path, result: dict, scratch: "Path | None" = None) -> None:
    """Record that a failure was reported. The failure time is kept in the JSON."""
    write_marker(result_path(cwd_path, scratch), json.dumps(dict(result, reported=True)))


def clear_result(cwd_path: Path, scratch: "Path | None" = None) -> None:
    try:
        result_path(cwd_path, scratch).unlink()
    except OSError:
        pass


def install_held_back(cwd_path: Path, scratch: "Path | None" = None) -> bool:
    """True when the last install means a new one shouldn't start yet.

    A success that made no node_modules holds back while package.json and
    package-lock.json are unchanged (nothing to install). A refusal or failure
    holds back for FAILED_RETRY_SECONDS from when it happened.
    """
    result = read_install_result(cwd_path, scratch)
    if result is None:
        return False
    if result.get("ok"):
        return bool(result.get("empty")) and result.get("inputs") == _inputs(cwd_path)
    at = result.get("at")
    return isinstance(at, (int, float)) and time.time() - at <= FAILED_RETRY_SECONDS


def sweep_old_results(scratch: "Path | None" = None) -> None:
    _hookutil.cleanup_stale_sentinels(
        INSTALL_RESULT_PREFIX, scratch=scratch, max_age_days=RESULT_KEEP_DAYS
    )
