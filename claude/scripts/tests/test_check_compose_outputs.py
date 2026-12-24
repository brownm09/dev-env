#!/usr/bin/env python3
"""Tests for check-compose-outputs.py (dev-env#993).

Required when changing claude/scripts/check-compose-outputs.py, or the Phase 2 error check in
claude/skills/journal-compose/SKILL.md that calls it.
Run: py -3 claude/scripts/tests/test_check_compose_outputs.py

Runs the script as a subprocess against a temporary compose worktree: every output present,
one output missing, and the worktree removed, as in the 2026-08-15 compose.
"""
import os
import shutil
from _throwaway_repo import _rmtree  # clears read-only git files (dev-env#1749)
import subprocess
import sys
import tempfile

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "check-compose-outputs.py")
FAIL = 0


def check(cond, msg):
    global FAIL
    print(("  ok: " if cond else "  FAIL: ") + msg)
    FAIL += 0 if cond else 1


def run(*args):
    proc = subprocess.run(
        [sys.executable, SCRIPT, *args], capture_output=True, encoding="utf-8", errors="replace"
    )
    return proc.returncode, proc.stdout


def main():
    tmp = tempfile.mkdtemp(prefix="check_compose_outputs_")
    try:
        wt = os.path.join(tmp, "compose-2026-08-15")
        outputs = []
        for project in ("cover-letter-runtime", "dev-env"):
            d = os.path.join(wt, "sessions", project)
            os.makedirs(d)
            path = os.path.join(d, "2026-08-15-slug.md")
            with open(path, "w", encoding="utf-8") as f:
                f.write("# journal\n")
            outputs.append(path)

        code, out = run(wt, *outputs)
        check(code == 0 and out.strip() == "OK", f"all present: exit 0 and OK (got {code}, {out!r})")

        os.remove(outputs[0])
        code, out = run(wt, *outputs)
        check(code == 1, f"one output missing: exit 1 (got {code})")
        check(f"MISSING: {outputs[0]}" in out, "one output missing: names it")
        check(outputs[1] not in out, "one output missing: does not name the present one")

        shutil.rmtree(wt)
        code, out = run(wt, *outputs)
        check(code == 1, f"worktree removed: exit 1 (got {code})")
        lines = out.splitlines()
        check(bool(lines) and lines[0] == f"MISSING: {wt}", "worktree removed: names the worktree first")

        code, out = run(wt)
        check(code == 1 and out.startswith("usage:"), "no output files given: usage, exit 1")
    finally:
        _rmtree(tmp, ignore_errors=True)
    print("PASS" if FAIL == 0 else f"{FAIL} FAILED")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
