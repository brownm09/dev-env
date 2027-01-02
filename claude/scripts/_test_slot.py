"""_test_slot.py -- machine-wide limit on how many full test suites run at once.

Purpose: hold a test run until one of N machine-wide test slots is free, so concurrent Claude sessions stop overloading one host with full test suites (dev-env#1452, ADR-169).

About half of the flaky-test incidents across these repos came from one Windows
host running several sessions' full suites at once (engineering-journal
`sessions/meta/reports/2026-12-05-flaky-tests-cross-repo.md`). Each repo had capped
its own workers and raised its own timeouts; nothing capped the number of suites.
This module is that cap: ``hold_slot(label)``, a context manager, used in-process
by ``run-hook-tests.py`` and by ``test-slot.py``, the CLI that wraps any command
(``py -3 ~/.claude/scripts/test-slot.py -- npm test``). This module spawns
nothing; the CLI runs the command.

**How a slot is held.** Slot ``i`` is the file ``<dir>/slot-<i>.lock``; a run holds
it by taking an exclusive OS lock on its first byte (``msvcrt.locking`` on Windows,
``fcntl.flock`` elsewhere). The operating system drops that lock when the holding
process exits for any reason, including ``taskkill /F`` or SIGKILL, so a crashed
holder's slot comes back with no timer and no stale-record cleanup. A record of
the holder (pid, start time, label) goes to ``slot-<i>.json`` for the status line
only; liveness is never read from it, so a reused pid cannot hold a slot.

**Waiting is first-come, first-served.** Each run that wants a slot first creates
and locks a ticket in ``<dir>/queue/`` named by its arrival time (wall clock, so a
clock step can reorder two arrivals; it cannot admit too many). A run may take a
free slot only when fewer live tickets are ahead of it than there are free slots, so a long-waiting run is never overtaken, and one stalled waiter
at the front cannot hold back the others while more than one slot is free. A
ticket whose lock can be taken belongs to a dead process and is deleted. Slots
held are counted across every ``slot-*.lock``, not only those below N, so a
falling N still caps the number running. When processes see different N (a
per-session ``CLAUDE_TEST_SLOTS``), the cap is the largest N in use.

**N.** ``CLAUDE_TEST_SLOTS`` (env), else ``max_slots`` in ``<dir>/config.json``,
else ``default_slots()`` from core count and free memory, recomputed on every poll
so a waiting run sees memory change. ``0`` turns the limit off.

**Nesting.** While a run holds a slot it sets ``CLAUDE_TEST_SLOT_HELD`` in its
environment, and any run started under it (a test suite that runs another wrapped
command) goes straight through instead of waiting on the slot its parent holds.

**Host load.** While a run holds its slot, ``LoadSampler`` reads CPU and free
memory every 15 s; when it ends, one stderr line summarizes them and the same
summary, with the exit code its caller passed to ``record_exit``, is appended
to ``<dir>/history.jsonl``. It only reports: free memory at a run's start did
not separate passing suites from failing ones, so a wait on load waits for this
history to calibrate it (dev-env#1779, dev-env#1785, ADR-169 Amendment 1).

Status lines go to stderr, so a wrapped command's stdout (``jest --json``) stays
parseable. Tests: ``claude/scripts/tests/test_test_slot.py``.
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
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
# How often a run's host load is sampled (dev-env#1779). A full suite takes minutes,
# so 15 s gives dozens of samples at a negligible cost.
LOAD_SAMPLE_SECONDS = 15.0
HISTORY_FILE = "history.jsonl"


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


def cpu_times():
    """Cumulative ``(idle, total)`` CPU time across all cores, in any one unit,
    or ``None`` when it cannot be read."""
    if os.name == "nt":
        idle, kernel, user = (ctypes.c_ulonglong() for _ in range(3))
        if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        # Kernel time includes idle time.
        return idle.value, kernel.value + user.value
    try:
        with open("/proc/stat", encoding="ascii") as f:
            fields = [int(v) for v in f.readline().split()[1:]]
        # idle + iowait count as idle.
        return fields[3] + fields[4], sum(fields)
    except (OSError, ValueError, IndexError):
        return None


def busy_percent(before, after):
    """Percent of CPU time busy between two ``cpu_times()`` readings, or ``None``."""
    if before is None or after is None or after[1] <= before[1]:
        return None
    return 100.0 * (1 - (after[0] - before[0]) / (after[1] - before[1]))


class LoadSampler:
    """Samples CPU and free memory on a daemon thread while a run holds its slot,
    so a failure can be read against the load the run met (dev-env#1779). It only
    reports: whether the slot should also wait on load is left until these records
    can calibrate a threshold (ADR-169 Amendment 1)."""

    def __init__(self, every=None, read_cpu=cpu_times, read_memory=available_memory_gb):
        self._every = LOAD_SAMPLE_SECONDS if every is None else every
        self._read_cpu, self._read_memory = read_cpu, read_memory
        self._busy, self._free = [], []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _sample(self, last):
        now = self._read_cpu()
        busy = busy_percent(last, now)
        if busy is not None:
            self._busy.append(busy)
        free = self._read_memory()
        if free is not None:
            self._free.append(free)
        return now

    def _loop(self):
        last = self._sample(None)
        self._first = last
        while not self._stop.wait(self._every):
            last = self._sample(last)
        self._sample(last)

    def start(self):
        self._started = time.time()
        self._thread.start()
        return self

    def stop(self):
        """Stop sampling and return the summary as a dict."""
        self._stop.set()
        self._thread.join(timeout=5)
        overall = busy_percent(getattr(self, "_first", None), self._read_cpu())
        summary = {"seconds": round(time.time() - self._started, 1), "samples": len(self._free)}
        if overall is not None:
            summary["cpu_mean"] = round(overall, 1)
        if self._busy:
            summary["cpu_max"] = round(max(self._busy), 1)
        if self._free:
            summary["free_min_gb"] = round(min(self._free), 2)
            summary["free_mean_gb"] = round(sum(self._free) / len(self._free), 2)
        return summary


def describe_load(summary):
    """The one stderr line a run's load summary prints."""
    parts = []
    if "cpu_mean" in summary:
        cpu = f"CPU {summary['cpu_mean']:.0f}% on average"
        if "cpu_max" in summary:
            cpu += f", {summary['cpu_max']:.0f}% over its busiest {LOAD_SAMPLE_SECONDS:.0f} s"
        parts.append(cpu)
    if "free_min_gb" in summary:
        parts.append(f"free memory {summary['free_min_gb']:.1f} GB at the lowest, {summary['free_mean_gb']:.1f} GB on average")
    return f"[test-slot] host load during this run ({summary['seconds']:.0f}s): {'; '.join(parts) or 'unreadable'}"


_exit_code = None


def record_exit(code):
    """Note the wrapped run's exit code, for the load history ``hold_slot`` writes."""
    global _exit_code
    _exit_code = code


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


def _take_ticket(queue_dir):
    """Create and lock this run's queue ticket. Returns ``(name, open_file)``.

    Another waiter can probe a new ticket in the instant between its creation
    and its lock, see it as dead, and lock it (Windows) or delete it (POSIX), so
    a ticket that fails to lock, or is no longer the file at its path, is retried
    under a new name."""
    for _ in range(5):
        name = f"{time.time_ns():020d}-{os.getpid()}.lock"
        f = _try_lock(queue_dir / name)
        if f is None:
            continue
        try:
            if os.path.samestat(os.fstat(f.fileno()), os.stat(queue_dir / name)):
                return name, f
        except OSError:
            pass
        _unlock(f)
    raise OSError(f"cannot create a test-slot ticket in {queue_dir}")


def _free_slot(slot_dir, limit):
    """Count the held slots and find a free one. Returns ``(held, (file, index))``
    with the free slot locked, or ``(held, None)``.

    Every existing ``slot-*.lock`` is counted, not only those below ``limit``: N
    can change between runs (it follows free memory, or another session sets
    ``CLAUDE_TEST_SLOTS``), and a run still holding slot 1 after N drops to 1
    must count against the new limit."""
    indexes = set(range(limit))
    for path in slot_dir.glob("slot-*.lock"):
        try:
            indexes.add(int(path.stem.split("-", 1)[1]))
        except ValueError:
            pass
    held, free = 0, None
    for index in sorted(indexes):
        f = _try_lock(slot_dir / f"slot-{index}.lock")
        if f is None:
            held += 1
        elif free is None:
            free = (f, index)
        else:
            _unlock(f)
    return held, free


def _acquire(slot_dir, label):
    """Wait for a slot. Returns ``(open_lock_file, index)``, or ``None`` when the
    limit is off."""
    queue_dir = slot_dir / "queue"
    queue_dir.mkdir(parents=True, exist_ok=True)
    mine, ticket = _take_ticket(queue_dir)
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
            # Tickets first, then slots: a run locks its slot before dropping its
            # ticket, so reading in this order can never miss it in both places.
            ahead = _live_tickets_before(queue_dir, mine)
            # With N or more waiting ahead there is nothing to take; skipping the
            # scan also spares the front waiters this run's probe locks.
            held, free = _free_slot(slot_dir, limit) if len(ahead) < limit else (limit, None)
            if free is not None and len(ahead) < limit - held:
                f, index = free
                record = {"pid": os.getpid(), "started": time.time(), "label": label}
                try:
                    (slot_dir / f"slot-{index}.json").write_text(json.dumps(record), encoding="utf-8")
                except OSError:
                    pass  # the record only feeds other runs' status lines
                if waited:
                    print(
                        f"[test-slot] got test slot {index + 1} of {limit} after "
                        f"{time.monotonic() - start:.0f}s",
                        file=sys.stderr, flush=True,
                    )
                return f, index
            if free is not None:
                _unlock(free[0])
            now = time.monotonic()
            if now >= next_status:
                running = _running(slot_dir)
                print(
                    f"[test-slot] waiting for a test slot: {len(running) + len(ahead)} run(s) "
                    f"ahead of you ({len(running)} running, {len(ahead)} queued); "
                    f"waited {now - start:.0f}s; limit {limit} ({source}). "
                    f"Running: {'; '.join(running) or 'none'}",
                    file=sys.stderr, flush=True,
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
def hold_slot(label):
    """Hold a machine-wide test slot for the duration of the ``with`` block.

    Yields the slot index, or ``None`` when a parent run already holds one, the
    limit is off, or the slot files cannot be used. That last case fails open,
    with one stderr line: the limit only ever delays a run, so a fault in its own
    files must not fail the tests it wraps."""
    if os.environ.get(HELD_ENV):
        yield None
        return
    slot_dir = Path(os.environ.get(SLOT_DIR_ENV) or DEFAULT_DIR)
    # Free memory sets the slot count, so this is a memory check and sweeps first (dev-env#1881):
    # once per run, not on each poll. Imported here because most importers never hold a slot.
    import _reclaim_sweep

    line = _reclaim_sweep.trigger("test-slot")  # never raises
    if "not swept" in line or "not stopped" in line or ("gave back" in line and "gave back nothing" not in line):
        print(line, file=sys.stderr, flush=True)
    try:
        acquired = _acquire(slot_dir, label)
    except OSError as exc:
        _warn_once(f"test slot unavailable ({exc}); running without one")
        acquired = None
    sampler = LoadSampler().start()
    try:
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
    finally:
        _report_load(slot_dir, label, sampler.stop())


def _report_load(slot_dir, label, summary):
    """Print the run's load line and append it, with the exit code ``record_exit``
    noted, to the slot directory's history, which a later calibration reads
    (dev-env#1779). Like the slot itself, a fault here only warns."""
    print(describe_load(summary), file=sys.stderr, flush=True)
    entry = {"label": label, "started": round(time.time() - summary["seconds"]), "exit": _exit_code, **summary}
    try:
        slot_dir.mkdir(parents=True, exist_ok=True)
        with open(slot_dir / HISTORY_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except OSError as exc:
        _warn_once(f"couldn't record this run's load ({exc})")
