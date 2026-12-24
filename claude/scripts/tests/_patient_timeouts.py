#!/usr/bin/env python3
"""Give the code under test patient subprocess timeouts, so a loaded machine can't change its answer.

Purpose: several hooks give `git` or `gh` a short timeout (5 to 24 s) and fail open when it runs
out. On a machine short of memory a single `git` launch can take longer than that, so a test that
expects the hook to block, or a lookup to find a PR, failed under load and passed alone
(dev-env#1766, dev-env#1768). A test that is not about timeouts raises those timeouts to a floor
with this helper; it changes no other argument and no answer the code gives.

In process: `restore = patient_timeouts()`, then `restore()` in tearDown.
For a script run as a child process: `subprocess.run(patient_argv(script, *args), ...)` runs
*script* as `__main__` with the same floor applied, so the real script still runs end to end.

A test that asserts timeout behavior fakes the `TimeoutExpired` itself, which this floor leaves
alone: it only raises the `timeout=` a real `subprocess.run` call is given.
"""
import os
import runpy
import subprocess
import sys

# A hang guard, not a speed bar: long enough for one git or gh launch on a thrashing machine.
FLOOR_SECONDS = 180


def patient_timeouts(floor: float = FLOOR_SECONDS):
    """Raise every `subprocess.run(timeout=...)` below *floor* to *floor*; returns the undo."""
    real_run = subprocess.run

    def run(*args, **kwargs):
        timeout = kwargs.get("timeout")
        if timeout is not None and timeout < floor:
            kwargs["timeout"] = floor
        return real_run(*args, **kwargs)

    subprocess.run = run

    def restore():
        subprocess.run = real_run

    return restore


def patient_argv(script, *args):
    """Argv that runs *script* (with *args*) as `__main__` under `patient_timeouts()`."""
    return [sys.executable, os.path.abspath(__file__), str(script), *map(str, args)]


def _main():
    script = sys.argv[1]
    patient_timeouts()
    # As if launched directly: its own directory first on sys.path, and its own argv.
    sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
    sys.argv = [script, *sys.argv[2:]]
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    _main()
