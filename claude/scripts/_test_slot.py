"""_test_slot.py -- machine-wide limit on how many full test suites run at once.

Purpose: hold a test run until one of N machine-wide test slots is free, so concurrent Claude sessions stop overloading one host with full test suites (dev-env#1452, ADR-169).

About half of the flaky-test incidents across these repos came from one Windows
host running several sessions' full suites at once (engineering-journal
`sessions/meta/reports/2026-12-05-flaky-tests-cross-repo.md`). Each repo had capped
its own workers and raised its own timeouts; nothing capped the number of suites.
This module is that cap. Two entry points:

- ``hold_slot(label)``: a context manager, used in-process by ``run-hook-tests.py``.
- ``main(argv)``: the CLI behind ``test-slot.py``, which wraps any command:
  ``py -3 ~/.claude/scripts/test-slot.py -- npm test``.

**How a slot is held.** Slot ``i`` is the file ``<dir>/slot-<i>.lock``; a run holds
it by taking an exclusive OS lock on its first byte (``msvcrt.locking`` on Windows,
``fcntl.flock`` elsewhere). The operating system drops that lock when the holding
process exits for any reason, including ``taskkill /F`` or SIGKILL, so a crashed
holder's slot comes back with no timer and no stale-record cleanup. A record of
the holder (pid, start time, label) goes to ``slot-<i>.json`` for the status line
only; liveness is never read from it, so a reused pid cannot hold a slot.

**Waiting is first-come, first-served.** Each run that wants a slot first creates
and locks a ticket in ``<dir>/queue/`` named by its arrival time. Only the oldest
live ticket may take a free slot, so a long-waiting run is never overtaken. A
ticket whose lock can be taken belongs to a dead process and is deleted.

**N.** ``CLAUDE_TEST_SLOTS`` (env), else ``max_slots`` in ``<dir>/config.json``,
else ``default_slots()`` from core count and free memory, recomputed on every poll
so a waiting run sees memory change. ``0`` turns the limit off.

**Nesting.** While a run holds a slot it sets ``CLAUDE_TEST_SLOT_HELD`` in its
environment, and any run started under it (a test suite that runs another wrapped
command) goes straight through instead of waiting on the slot its parent holds.

Status lines go to stderr, so a wrapped command's stdout (``jest --json``) stays
parseable. Tests: ``claude/scripts/tests/test_test_slot.py``.
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl

SLOTS_ENV = "CLAUDE_TEST_SLOTS"
SLOT_DIR_ENV = "CLAUDE_TEST_SLOT_DIR"
HELD_ENV = "CLAUDE_TEST_SLOT_HELD"
DEFAULT_DIR = Path.home() / ".claude" / "test-slots"

# Where the default N comes from (dev-env#1452; calibration recorded on the issue):
# - GB_PER_SLOT: lifting-logbook load flakes were recorded with as much as 4.5 GB
#   of RAM free (LL#1418; LL#1397 at 2.7 GB, LL#1517 at 0.4 GB). One slot per
#   6 GB free keeps 1.5 GB of margin over the worst recorded case.
# - CORES_PER_SLOT: a heuristic, not a measurement. A full suite fans out to about
#   one worker per core (Jest's default), and on this 16-core host career-playbook
#   saw 13-20 failures with 16 parallel jobs and none with 2 (CP#1225). One slot
#   per 8 cores allows 2 suites on that host when memory allows.
GB_PER_SLOT = 6
CORES_PER_SLOT = 8

POLL_SECONDS = 1.0
STATUS_EVERY_SECONDS = 60.0


def default_slots(cores, avail_gb):
    """Default N: one slot per ``CORES_PER_SLOT`` cores, capped at one per
    ``GB_PER_SLOT`` of free memory, never below 1 (one suite always runs)."""
    by_cores = max(1, (cores or 1) // CORES_PER_SLOT)
    if avail_gb is None:
        return by_cores
    return max(1, min(by_cores, int(avail_gb // GB_PER_SLOT)))


def available_memory_gb():
    """Free physical memory in GB, or ``None`` when it cannot be read."""
    if os.name == "nt":
        class _MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = _MemoryStatus()
        status.dwLength = ctypes.sizeof(_MemoryStatus)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return status.ullAvailPhys / 2**30
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 2**20
    except (OSError, ValueError, IndexError):
        pass
    return None


_warned = set()


def _warn_once(message):
    """Print ``message`` to stderr the first time only: the limit is re-read on
    every one-second poll, and a bad setting should not repeat each time."""
    if message not in _warned:
        _warned.add(message)
        print(f"[test-slot] {message}", file=sys.stderr, flush=True)


def resolve_limit(env, config_path, cores, avail_gb):
    """Return ``(limit, source)``. ``limit == 0`` means no limit.

    An unreadable or invalid setting is reported on stderr and skipped, so a typo
    falls back to the default rather than blocking or unthrottling every run."""
    raw = env.get(SLOTS_ENV, "").strip()
    if raw:
        try:
            value = int(raw)
            if value >= 0:
                return value, f"{SLOTS_ENV}={value}"
        except ValueError:
            pass
        _warn_once(f"ignoring {SLOTS_ENV}={raw!r}: not a whole number >= 0")
    try:
        value = json.loads(config_path.read_text(encoding="utf-8")).get("max_slots")
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value, str(config_path)
        _warn_once(f"ignoring {config_path}: max_slots is not a whole number >= 0")
    except FileNotFoundError:
        pass
    except (OSError, ValueError, AttributeError) as exc:
        _warn_once(f"ignoring {config_path}: {exc}")
    mem = "free memory unknown" if avail_gb is None else f"{avail_gb:.1f} GB free"
    return default_slots(cores, avail_gb), f"default for {cores} cores, {mem}"


def _try_lock(path):
    """Open ``path`` and lock its first byte without blocking.

    Returns the open file, or ``None`` when another process holds the lock or
    the file is mid-delete."""
    try:
        f = open(path, "a+b")
    except OSError:
        return None
    try:
        if os.name == "nt":
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def _unlock(f):
    try:
        if os.name == "nt":
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        f.close()


def _live_tickets_before(queue_dir, mine):
    """Names of live tickets that arrived before ``mine``; dead ones are deleted."""
    live = []
    for name in sorted(os.listdir(queue_dir)):
        if name >= mine or not name.endswith(".lock"):
            continue
        path = queue_dir / name
        probe = _try_lock(path)
        if probe is None:
            live.append(name)
            continue
        _unlock(probe)
        try:
            path.unlink()
        except OSError:
            pass
    return live


def _running(slot_dir):
    """Labels of the runs that hold a slot right now."""
    labels = []
    for path in sorted(slot_dir.glob("slot-*.lock")):
        probe = _try_lock(path)
        if probe is not None:
            _unlock(probe)
            continue
        try:
            info = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
            minutes = int((time.time() - info["started"]) // 60)
            labels.append(f"{info['label']} (pid {info['pid']}, {minutes}m)")
        except (OSError, ValueError, KeyError, TypeError):
            labels.append("unknown run")
    return labels


def _acquire(slot_dir, label, out):
    """Wait for a slot. Returns ``(open_lock_file, index)``, or ``None`` when the
    limit is off."""
    queue_dir = slot_dir / "queue"
    queue_dir.mkdir(parents=True, exist_ok=True)
    mine = f"{time.time_ns():020d}-{os.getpid()}.lock"
    ticket = _try_lock(queue_dir / mine)
    if ticket is None:
        raise OSError(f"cannot create test-slot ticket {queue_dir / mine}")
    start = time.monotonic()
    next_status = start
    waited = False
    try:
        while True:
            limit, source = resolve_limit(
                os.environ, slot_dir / "config.json", os.cpu_count(), available_memory_gb()
            )
            if limit == 0:
                return None
            ahead = _live_tickets_before(queue_dir, mine)
            if not ahead:
                for index in range(limit):
                    held = _try_lock(slot_dir / f"slot-{index}.lock")
                    if held is None:
                        continue
                    record = {"pid": os.getpid(), "started": time.time(), "label": label}
                    (slot_dir / f"slot-{index}.json").write_text(json.dumps(record), encoding="utf-8")
                    if waited:
                        print(
                            f"[test-slot] got test slot {index + 1} of {limit} after "
                            f"{time.monotonic() - start:.0f}s",
                            file=out, flush=True,
                        )
                    return held, index
            now = time.monotonic()
            if now >= next_status:
                running = _running(slot_dir)
                print(
                    f"[test-slot] waiting for a test slot: {len(running) + len(ahead)} run(s) "
                    f"ahead of you ({len(running)} running, {len(ahead)} queued); "
                    f"waited {now - start:.0f}s; limit {limit} ({source}). "
                    f"Running: {'; '.join(running) or 'none'}",
                    file=out, flush=True,
                )
                next_status = now + STATUS_EVERY_SECONDS
                waited = True
            time.sleep(POLL_SECONDS)
    finally:
        _unlock(ticket)
        try:
            (queue_dir / mine).unlink()
        except OSError:
            pass


@contextmanager
def hold_slot(label, out=None):
    """Hold a machine-wide test slot for the duration of the ``with`` block.

    Yields the slot index, or ``None`` when a parent run already holds one or the
    limit is off."""
    out = out or sys.stderr
    if os.environ.get(HELD_ENV):
        yield None
        return
    slot_dir = Path(os.environ.get(SLOT_DIR_ENV) or DEFAULT_DIR)
    acquired = _acquire(slot_dir, label, out)
    if acquired is None:
        yield None
        return
    held, index = acquired
    os.environ[HELD_ENV] = str(index)
    try:
        yield index
    finally:
        os.environ.pop(HELD_ENV, None)
        _unlock(held)


USAGE = """usage: test-slot.py [--] COMMAND [ARGS...]

Run COMMAND once a machine-wide test slot is free, and return its exit code.
N is CLAUDE_TEST_SLOTS, else max_slots in ~/.claude/test-slots/config.json, else
a default from core count and free memory; 0 turns the limit off."""


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--"]:
        argv = argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        print(USAGE, file=sys.stderr)
        return 0 if argv else 2
    label = f"{Path.cwd().name}: {' '.join(argv)}"[:100]
    # CreateProcess does not search PATHEXT, so `npm` must resolve to npm.cmd here.
    argv[0] = shutil.which(argv[0]) or argv[0]
    try:
        with hold_slot(label):
            try:
                return subprocess.call(argv)
            except FileNotFoundError:
                print(f"[test-slot] command not found: {argv[0]}", file=sys.stderr)
                return 127
    except KeyboardInterrupt:  # Ctrl-C while queued or while the command runs
        return 130


if __name__ == "__main__":
    sys.exit(main())
