#!/usr/bin/env python3
"""test-slot.py -- run a test command once a machine-wide test slot is free.

Purpose: wrap a full test-suite command so at most N suites run at once across every Claude session on this machine (dev-env#1452, ADR-169).

    py -3 ~/.claude/scripts/test-slot.py -- npm test

The exit code is the command's. While it waits, one status line on stderr every
60 s says how many runs are ahead and for how long it has waited. The slot logic,
configuration and defaults are in ``_test_slot.py``.

This script deliberately does not import ``_winsubp``: the command it wraps must
run in the caller's console. ``_winsubp`` adds ``CREATE_NO_WINDOW``, which gives the
child a hidden console of its own, and in a real console its output vanished even
with the caller's handles passed explicitly (measured 2026-12-05 in a Terminal
tab). It is the one named exemption in ``test_hook_static_scans.py``.
"""
import shutil
import subprocess
import sys
from pathlib import Path

from _test_slot import hold_slot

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
