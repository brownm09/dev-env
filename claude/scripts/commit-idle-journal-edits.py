#!/usr/bin/env python3
"""Commit leftover journal edits whose writing session has gone idle (dev-env#1699).

Purpose: run before the compose liveness check, so one idle session's uncommitted stub or
manifest doesn't stop the compose. Commits only a file whose writer
journal-stop-check.py recorded at that session's Stop, when the session has done nothing
since and the canonical is on that file's own draft/<date> branch; then pushes it. Every
other file is left alone. The rules are in _journal_leftover.py.

Usage (<journal> defaults to the engineering-journal canonical):
    py -3 claude/scripts/commit-idle-journal-edits.py [--repo <journal>] [--no-push]

Prints one line per commit or recorded file left alone. Always exits 0: the liveness check
that follows stays the gate.
"""
import _winsubp  # noqa: F401  -- suppress console windows on Windows
import argparse
import sys
from pathlib import Path

import _journal_canon
import _journal_leftover


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=_journal_canon.home_journal_repo())
    parser.add_argument("--writers-dir", type=Path, default=None)
    parser.add_argument("--no-push", action="store_true")
    args = parser.parse_args(argv[1:])
    for line in _journal_leftover.commit_idle_edits(
        args.repo, writers_dir=args.writers_dir, push=not args.no_push
    ):
        print(f"[leftover-journal-edit] {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
