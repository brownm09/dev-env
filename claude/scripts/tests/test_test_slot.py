#!/usr/bin/env python3
"""Tests for _test_slot.py / test-slot.py, the machine-wide test-suite limit
(dev-env#1452, ADR-169).

Required when changing `_test_slot.py`, `test-slot.py`, or how `run-hook-tests.py` takes its slot.
Run: py -3 claude/scripts/tests/test_test_slot.py

Every case uses its own temporary slot directory (``CLAUDE_TEST_SLOT_DIR``) and
strips ``CLAUDE_TEST_SLOT_HELD`` from the children's environment: this file runs
under ``run-hook-tests.py``, which holds a real slot and sets that variable.

The process cases start real holders and waiters, because what they pin is
cross-process behaviour: the (N+1)th run waits and says so, a holder killed with
TerminateProcess (``taskkill /F``) or SIGKILL frees its slot, a killed waiter
leaves the queue, waiters are served first come, first served, a slot held above
a lowered limit still counts, a holder marks its children so nested runs go
through, and an unusable slot directory fails open.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

os.environ["CLAUDE_RECLAIM_SWEEP"] = "off"  # a test must never sweep the real machine
SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import _test_slot as ts  # noqa: E402

CLI = str(SCRIPTS / "test-slot.py")
HOLDER = (
    "import sys; sys.path.insert(0, sys.argv[1]); import _test_slot as t\n"
    "with t.hold_slot('holder') as i:\n"
    "    print('held', i, flush=True)\n"
    "    sys.stdin.readline()\n"
)


def _env(slot_dir, slots):
    env = dict(os.environ)
    env.pop(ts.HELD_ENV, None)
    env[ts.SLOT_DIR_ENV] = str(slot_dir)
    env[ts.SLOTS_ENV] = str(slots)
    return env


def _readline(stream, timeout):
    """One line from ``stream``, or fail after ``timeout`` seconds."""
    box = queue.Queue()
    threading.Thread(target=lambda: box.put(stream.readline()), daemon=True).start()
    try:
        return box.get(timeout=timeout)
    except queue.Empty:
        raise AssertionError(f"no line within {timeout}s") from None


def _holder(env):
    proc = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(SCRIPTS)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env,
    )
    try:
        line = _readline(proc.stdout, 20)
        assert line.startswith("held "), line
    except BaseException:
        _cleanup(proc)
        raise
    return proc


def _locker(path):
    """A process that holds the OS lock on ``path`` (a slot or a queue ticket)
    until released, standing in for a holder on a given slot or a stalled waiter."""
    code = (
        "import sys, pathlib; sys.path.insert(0, sys.argv[1]); import _test_slot as t\n"
        "p = pathlib.Path(sys.argv[2]); p.parent.mkdir(parents=True, exist_ok=True)\n"
        "f = t._try_lock(p)\n"
        "print('locked' if f else 'busy', flush=True)\n"
        "sys.stdin.readline()\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code, str(SCRIPTS), str(path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    try:
        line = _readline(proc.stdout, 20)
        assert line.strip() == "locked", line
    except BaseException:
        _cleanup(proc)
        raise
    return proc


def _release(proc):
    proc.stdin.write("\n")
    proc.stdin.flush()
    proc.wait(timeout=20)


def _waiter(env, code="print('ran')"):
    return subprocess.Popen(
        [sys.executable, CLI, "--", sys.executable, "-c", code],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )


def _without_load_line(err):
    """``err`` less the load line every finished run prints (dev-env#1779), which
    the cases that pin a silent start are not about."""
    return "".join(line for line in err.splitlines(keepends=True) if not line.startswith("[test-slot] host load during this run"))


def _cleanup(*procs):
    for p in procs:
        if p is None:
            continue
        if p.poll() is None:
            p.kill()
        p.wait(timeout=20)


# ---------------------------------------------------------------------------
# Default N and configuration
# ---------------------------------------------------------------------------

def test_default_slots_memory_caps_cores():
    assert ts.default_slots(16, 1.5) == 1
    assert ts.default_slots(16, 13.0) == 2
    assert ts.default_slots(16, 64.0) == 2
    assert ts.default_slots(64, 13.0) == 2


def test_default_slots_never_below_one():
    assert ts.default_slots(4, 64.0) == 1
    assert ts.default_slots(16, 0.1) == 1
    assert ts.default_slots(None, None) == 1


def test_default_slots_without_memory_uses_cores():
    assert ts.default_slots(16, None) == 2


def test_available_memory_reads_proc_meminfo():
    # The non-Windows path; the test-slot-linux CI job runs it (dev-env#1454).
    if os.name == "nt" or not Path("/proc/meminfo").exists():
        raise unittest.SkipTest("no /proc/meminfo on this platform")
    gb = ts.available_memory_gb()
    assert isinstance(gb, float) and gb > 0, gb


def test_resolve_limit_env_wins_over_config():
    with tempfile.TemporaryDirectory() as d:
        cfg = Path(d) / "config.json"
        cfg.write_text('{"max_slots": 5}', encoding="utf-8")
        assert ts.resolve_limit({ts.SLOTS_ENV: "3"}, cfg, 16, 64.0) == (3, f"{ts.SLOTS_ENV}=3")
        assert ts.resolve_limit({}, cfg, 16, 64.0) == (5, str(cfg))


def test_resolve_limit_zero_turns_it_off():
    assert ts.resolve_limit({ts.SLOTS_ENV: "0"}, Path("missing.json"), 16, 64.0)[0] == 0


def test_resolve_limit_bad_values_fall_back_to_default():
    with tempfile.TemporaryDirectory() as d:
        cfg = Path(d) / "config.json"
        cfg.write_text('{"max_slots": "two"}', encoding="utf-8")
        limit, source = ts.resolve_limit({ts.SLOTS_ENV: "x"}, cfg, 16, 64.0)
        assert (limit, source.startswith("default")) == (2, True), (limit, source)
        cfg.write_text("not json", encoding="utf-8")
        assert ts.resolve_limit({}, cfg, 16, 1.0)[0] == 1


def test_resolve_limit_warns_once_per_bad_setting():
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        for _ in range(3):  # the limit is re-read on every poll while waiting
            ts.resolve_limit({ts.SLOTS_ENV: "warn-once"}, Path("missing.json"), 16, 64.0)
    assert err.getvalue().count("ignoring") == 1, err.getvalue()


# ---------------------------------------------------------------------------
# Cross-process behaviour
# ---------------------------------------------------------------------------

def _queued(w):
    """The waiter's first status line. Once it is printed the waiter's ticket
    exists, so the next waiter started is behind it, however slow the host."""
    line = _readline(w.stderr, 30)
    assert "waiting for a test slot" in line, line
    assert w.poll() is None, "run did not wait for a slot"
    return line


def test_n_plus_one_waits_and_reports_then_runs():
    with tempfile.TemporaryDirectory() as d:
        env = _env(d, 2)
        a = b = w = None
        try:
            a, b = _holder(env), _holder(env)
            w = _waiter(env)
            first = _queued(w)
            assert re.search(r"2 run\(s\) ahead of you \(2 running, 0 queued\); waited \d+s; limit 2", first), first
            assert first.count("holder (pid ") == 2, first
            time.sleep(1.5)
            assert w.poll() is None, "third run did not keep waiting"
            _release(a)
            out, err = w.communicate(timeout=30)
            assert w.returncode == 0, err
            assert out.strip() == "ran", out
            assert "got test slot 1 of 2 after" in err, err
            assert "waiting for a test slot" not in err, "more than one status line inside 60 s"
        finally:
            _cleanup(a, b, w)


def test_killed_holder_frees_its_slot():
    with tempfile.TemporaryDirectory() as d:
        env = _env(d, 1)
        a = w = None
        try:
            a = _holder(env)
            w = _waiter(env)
            _queued(w)
            a.kill()  # TerminateProcess on Windows (taskkill /F), SIGKILL elsewhere
            out, err = w.communicate(timeout=30)
            assert (w.returncode, out.strip()) == (0, "ran"), (out, err)
        finally:
            _cleanup(a, w)


def test_killed_waiter_leaves_the_queue():
    with tempfile.TemporaryDirectory() as d:
        env = _env(d, 1)
        a = dead = w = None
        try:
            a = _holder(env)
            dead = _waiter(env)
            _queued(dead)
            w = _waiter(env)
            _queued(w)
            dead.kill()
            dead.wait(timeout=20)
            _release(a)
            out, err = w.communicate(timeout=30)
            assert (w.returncode, out.strip()) == (0, "ran"), (out, err)
        finally:
            _cleanup(a, dead, w)


def test_waiters_are_served_in_arrival_order():
    with tempfile.TemporaryDirectory() as d:
        env = _env(d, 1)
        log = Path(d) / "order.txt"
        a = None
        names = ("first", "second", "third")
        waiters, lines = [], []
        try:
            a = _holder(env)
            for name in names:  # without the queue, all three race: 1 in 6 pass by luck
                waiters.append(_waiter(env, f"open({str(log)!r}, 'a').write('{name}\\n')"))
                lines.append(_queued(waiters[-1]))
            _release(a)
            for w in waiters:
                w.communicate(timeout=30)
            assert "3 run(s) ahead of you (1 running, 2 queued)" in lines[2], lines[2]
            assert log.read_text(encoding="utf-8").split() == list(names)
        finally:
            _cleanup(a, *waiters)


def test_free_slot_runs_at_once_silently_and_passes_exit_code():
    with tempfile.TemporaryDirectory() as d:
        w = _waiter(_env(d, 1), "import sys; sys.exit(7)")
        try:
            _, err = w.communicate(timeout=30)
            assert w.returncode == 7
            assert _without_load_line(err) == "", err
        finally:
            _cleanup(w)


def test_nested_run_under_a_holder_does_not_wait():
    with tempfile.TemporaryDirectory() as d:
        env = _env(d, 1)
        a = w = None
        try:
            a = _holder(env)
            w = _waiter(dict(env, **{ts.HELD_ENV: "0"}))
            out, err = w.communicate(timeout=30)
            assert out.strip() == "ran" and _without_load_line(err) == "", (out, err)
        finally:
            _cleanup(a, w)


def test_holder_marks_its_children_so_a_nested_run_goes_through():
    # The nested run is not given CLAUDE_TEST_SLOT_HELD by the test: only the
    # outer holder can set it. Without that, limit 1 deadlocks the nested run.
    nested = (
        "import subprocess, sys\n"
        f"sys.exit(subprocess.call([sys.executable, {CLI!r}, '--', sys.executable, '-c', 'print(\"ran\")']))"
    )
    with tempfile.TemporaryDirectory() as d:
        w = None
        try:
            w = _waiter(_env(d, 1), nested)
            out, err = w.communicate(timeout=30)
            assert (w.returncode, out.strip(), _without_load_line(err)) == (0, "ran", ""), (out, err)
        finally:
            _cleanup(w)


def test_limit_zero_does_not_wait():
    with tempfile.TemporaryDirectory() as d:
        a = w = None
        try:
            a = _holder(_env(d, 1))
            w = _waiter(_env(d, 0))
            out, err = w.communicate(timeout=30)
            assert out.strip() == "ran" and _without_load_line(err) == "", (out, err)
        finally:
            _cleanup(a, w)


def test_slot_held_above_a_lowered_limit_still_counts():
    # A run on slot 1 started while N was 2; N is now 1, and slot 0 is free.
    with tempfile.TemporaryDirectory() as d:
        lock = w = None
        try:
            lock = _locker(Path(d) / "slot-1.lock")
            w = _waiter(_env(d, 1))
            line = _queued(w)
            assert "(1 running, 0 queued)" in line, line
            _release(lock)
            out, err = w.communicate(timeout=30)
            assert (w.returncode, out.strip()) == (0, "ran"), (out, err)
        finally:
            _cleanup(lock, w)


def test_live_ticket_ahead_takes_the_only_free_slot_first():
    # Deterministic queue check: an older live ticket, no holder, one slot.
    with tempfile.TemporaryDirectory() as d:
        ahead = w = None
        try:
            ahead = _locker(Path(d) / "queue" / f"{1:020d}-1.lock")
            w = _waiter(_env(d, 1))
            line = _queued(w)
            assert "(0 running, 1 queued)" in line, line
            _release(ahead)
            out, err = w.communicate(timeout=30)
            assert (w.returncode, out.strip()) == (0, "ran"), (out, err)
        finally:
            _cleanup(ahead, w)


def test_stalled_waiter_ahead_does_not_block_a_second_free_slot():
    with tempfile.TemporaryDirectory() as d:
        ahead = w = None
        try:
            ahead = _locker(Path(d) / "queue" / f"{1:020d}-1.lock")
            w = _waiter(_env(d, 2))
            out, err = w.communicate(timeout=30)
            assert (w.returncode, out.strip(), _without_load_line(err)) == (0, "ran", ""), (out, err)
        finally:
            _cleanup(ahead, w)


def test_unusable_slot_directory_fails_open():
    with tempfile.TemporaryDirectory() as d:
        blocker = Path(d) / "not-a-directory"
        blocker.write_text("", encoding="utf-8")
        w = None
        try:
            w = _waiter(_env(blocker, 1))
            out, err = w.communicate(timeout=30)
            assert (w.returncode, out.strip()) == (0, "ran"), (out, err)
            assert "running without one" in err, err
        finally:
            _cleanup(w)


def test_status_label_names_the_program_not_its_arguments():
    with tempfile.TemporaryDirectory() as d:
        env = _env(d, 1)
        holder = w = None
        try:
            holder = subprocess.Popen(
                [sys.executable, CLI, "--", sys.executable, "-c",
                 "import sys; print('in', flush=True); sys.stdin.readline()", "--token=SECRET"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env,
            )
            assert _readline(holder.stdout, 20).strip() == "in"
            w = _waiter(env)
            line = _queued(w)
            assert f": {Path(sys.executable).name} (pid " in line, line
            assert "SECRET" not in line, line
        finally:
            _cleanup(holder, w)


def test_ticket_that_loses_its_creation_race_is_retried():
    real, calls = ts._try_lock, []

    def lose_first(path):
        calls.append(path.name)
        return None if len(calls) == 1 else real(path)

    with tempfile.TemporaryDirectory() as d:
        ts._try_lock = lose_first
        try:
            name, f = ts._take_ticket(Path(d))
        finally:
            ts._try_lock = real
        try:
            assert len(calls) == 2 and name == calls[1], calls
            assert (Path(d) / name).exists()
        finally:
            ts._unlock(f)


def test_killing_the_wrapper_alone_ends_its_command():
    if os.name != "nt":
        raise unittest.SkipTest("the job object is Windows only")
    import ctypes
    with tempfile.TemporaryDirectory() as d:
        pid_file = Path(d) / "pid.txt"
        code = (
            "import os, time\n"
            f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
            "time.sleep(60)\n"
        )
        w = None
        try:
            w = _waiter(_env(d, 1), code)
            deadline = time.monotonic() + 20
            while not (pid_file.exists() and pid_file.read_text()):
                assert time.monotonic() < deadline, "command did not start"
                time.sleep(0.1)
            child = int(pid_file.read_text())
            w.kill()  # TerminateProcess on the wrapper only
            w.wait(timeout=20)
            kernel32 = ctypes.WinDLL("kernel32")
            kernel32.OpenProcess.restype = ctypes.c_void_p
            handle = kernel32.OpenProcess(0x100000, False, child)  # SYNCHRONIZE
            if handle:
                try:
                    gone = kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 10000) == 0
                finally:
                    kernel32.CloseHandle(ctypes.c_void_p(handle))
                assert gone, "command outlived its wrapper"
        finally:
            _cleanup(w)


def test_cmd_target_with_cmd_metacharacters_warns():
    if os.name != "nt":
        raise unittest.SkipTest(".cmd files run through cmd.exe on Windows only")
    with tempfile.TemporaryDirectory() as d:
        probe = Path(d) / "probe.cmd"
        probe.write_text("@exit /b 0\r\n", encoding="ascii")
        w = None
        try:
            w = subprocess.Popen(
                [sys.executable, CLI, "--", str(probe), "a|b"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=_env(d, 0),
            )
            _, err = w.communicate(timeout=30)
            assert "runs through cmd.exe" in err, err
        finally:
            _cleanup(w)


# ---------------------------------------------------------------------------
# Host load during a run (dev-env#1779)
# ---------------------------------------------------------------------------

def test_busy_percent_from_two_readings():
    assert ts.busy_percent((100, 1000), (130, 1100)) == 70.0
    assert ts.busy_percent(None, (1, 2)) is None
    assert ts.busy_percent((1, 2), (1, 2)) is None


def test_cpu_times_reads_this_host():
    first = ts.cpu_times()
    assert first is not None and 0 <= first[0] <= first[1], first


def test_sampler_summarizes_cpu_and_memory():
    cpu = iter([(0, 0), (50, 100), (60, 200), (100, 300)])
    memory = iter([4.0, 1.0, 2.5, 9.9])
    sampler = ts.LoadSampler(every=0.05, read_cpu=lambda: next(cpu, (100, 300)), read_memory=lambda: next(memory, 9.9))
    sampler.start()
    time.sleep(0.2)
    summary = sampler.stop()
    # 50% then 90% busy in the two intervals; (300-100)/300 idle overall.
    assert summary["cpu_max"] == 90.0, summary
    assert summary["cpu_mean"] == round(100 * (1 - 100 / 300), 1), summary
    assert summary["free_min_gb"] == 1.0, summary
    assert summary["samples"] >= 3, summary
    line = ts.describe_load(summary)
    assert line.startswith("[test-slot] host load during this run"), line
    assert "1.0 GB at the lowest" in line and "90% over its busiest" in line, line


def test_finished_run_prints_its_load_and_records_it_with_its_exit_code():
    with tempfile.TemporaryDirectory() as d:
        w = _waiter(_env(d, 1), "import sys; sys.exit(7)")
        try:
            _, err = w.communicate(timeout=30)
            assert w.returncode == 7
            assert "[test-slot] host load during this run" in err, err
            entries = [json.loads(line) for line in (Path(d) / ts.HISTORY_FILE).read_text(encoding="utf-8").splitlines()]
            assert len(entries) == 1, entries
            entry = entries[0]
            assert entry["exit"] == 7, entry
            assert "free_min_gb" in entry and "cpu_mean" in entry, entry
        finally:
            _cleanup(w)


def test_nested_run_records_no_load_of_its_own():
    with tempfile.TemporaryDirectory() as d:
        w = _waiter(dict(_env(d, 1), **{ts.HELD_ENV: "0"}))
        try:
            _, err = w.communicate(timeout=30)
            assert err == "", err
            assert not (Path(d) / ts.HISTORY_FILE).exists()
        finally:
            _cleanup(w)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = skipped = failed = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
            passed += 1
        except unittest.SkipTest as e:
            print(f"  SKIP  {t.__name__}: {e}")
            skipped += 1
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL  {t.__name__}: {e}")
            failed += 1
    print(f"\nTests: {passed} passed, {skipped} skipped, {failed} failed")
    sys.exit(1 if failed else 0)
