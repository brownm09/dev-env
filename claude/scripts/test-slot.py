#!/usr/bin/env python3
"""test-slot.py -- run a test command once a machine-wide test slot is free.

Purpose: wrap a full test-suite command so at most N suites run at once across every Claude session on this machine (dev-env#1452, ADR-169).

    py -3 ~/.claude/scripts/test-slot.py -- npm test

The exit code is the command's. While it waits, one status line on stderr every
60 s says how many runs are ahead and for how long it has waited. The logic,
configuration and defaults are in ``_test_slot.py``.
"""
import sys

from _test_slot import main

if __name__ == "__main__":
    sys.exit(main())
