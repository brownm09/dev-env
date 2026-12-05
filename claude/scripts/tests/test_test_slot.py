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
leaves the queue, and waiters are served first come, first served.
"""
from __future__ import annotations

import contextlib
import io
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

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
    line = _readline(proc.stdout, 20)
    assert line.startswith("held "), line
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
        a, b = _holder(env), _holder(env)
        w = _waiter(env)
        try:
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
        a = _holder(env)
        w = _waiter(env)
        try:
            _queued(w)
            a.kill()  # TerminateProcess on Windows (taskkill /F), SIGKILL elsewhere
            out, err = w.communicate(timeout=30)
            assert (w.returncode, out.strip()) == (0, "ran"), (out, err)
        finally:
            _cleanup(a, w)


def test_killed_waiter_leaves_the_queue():
    with tempfile.TemporaryDirectory() as d:
        env = _env(d, 1)
        a = _holder(env)
        dead = _waiter(env)
        w = None
        try:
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
        a = _holder(env)
        names = ("first", "second", "third")
        waiters, lines = [], []
        try:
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
            assert err == "", err
        finally:
            _cleanup(w)


def test_nested_run_under_a_holder_does_not_wait():
    with tempfile.TemporaryDirectory() as d:
        env = _env(d, 1)
        a = _holder(env)
        w = _waiter(dict(env, **{ts.HELD_ENV: "0"}))
        try:
            out, err = w.communicate(timeout=30)
            assert out.strip() == "ran" and err == "", (out, err)
        finally:
            _cleanup(a, w)


def test_limit_zero_does_not_wait():
    with tempfile.TemporaryDirectory() as d:
        a = _holder(_env(d, 1))
        w = _waiter(_env(d, 0))
        try:
            out, err = w.communicate(timeout=30)
            assert out.strip() == "ran" and err == "", (out, err)
        finally:
            _cleanup(a, w)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = failed = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
            passed += 1
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL  {t.__name__}: {e}")
            failed += 1
    print(f"\nTests: {passed} passed, 0 skipped, {failed} failed")
    sys.exit(1 if failed else 0)
