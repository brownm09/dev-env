#!/usr/bin/env python3
"""Check that a multi-project compose's shared worktree and every Phase 1 output still exist.

Purpose: `/journal-compose` multi-project Phase 2 runs this once, after every Phase 1 subagent
has reported and before any README edit or git command. A subagent that overran its scope can
remove the shared compose worktree, and with it every other subagent's journal, while still
reporting STATUS=done (dev-env#993). This turns that into an immediate, named stop.

Usage: py -3 check-compose-outputs.py <worktree-root> <output-file> [<output-file> ...]

Exit 0 and prints OK when the worktree directory and every output file exist. Exit 1 and prints
one `MISSING: <path>` line per absent path (the worktree itself first, when it is gone) otherwise.
Exit 1 with a usage line when called with fewer than two arguments.
"""
import os
import sys


def missing_paths(worktree, outputs):
    missing = [] if os.path.isdir(worktree) else [worktree]
    missing += [p for p in outputs if not os.path.isfile(p)]
    return missing


def main(argv):
    if len(argv) < 2:
        print("usage: check-compose-outputs.py <worktree-root> <output-file> [<output-file> ...]")
        return 1
    missing = missing_paths(argv[0], argv[1:])
    for path in missing:
        print(f"MISSING: {path}")
    if missing:
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
