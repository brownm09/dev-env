#!/usr/bin/env python3
"""Runs the sign-off queue mod's own checks: `claude plugin validate` and `claude plugin test` (dev-env#1477).

Required when changing anything under `claude/mods/` (the mod, its tests, its type contract or the
marketplace file), or the JSON that `signoff-queue.py`'s `--json`, `--sessions`, `--approve` and
`--request-changes` modes print, which the mod reads.
Run: `py -3 claude/scripts/tests/test_signoff_queue_mod.py`

The mod's tests (`claude/mods/signoff-queue/tests/`) run against the Claude Code engine, so they
need the `claude` CLI. Where it isn't installed (the CI runner), this prints `SKIP:` and exits 0, the
runner's self-skip signal; the script's side of the contract is still tested there by
`test_signoff_queue.py`. `claude plugin validate` exits 0 even when it reports a TypeScript error, so
its output is read for one.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
MODS = os.path.join(REPO, "claude", "mods")
MOD = os.path.join(MODS, "signoff-queue")
CLAUDE = shutil.which("claude")


def claude(*args):
    # Three calls of at most 90 seconds stay inside run-hook-tests.py's 300 seconds per file, so a
    # hung engine fails here, by name, rather than as the runner's TIMEOUT.
    # The CLI makes a `claude` folder in TEMP and leaves it: give it one this call removes (dev-env#1781).
    with tempfile.TemporaryDirectory() as temp:
        env = dict(os.environ, TEMP=temp, TMP=temp, TMPDIR=temp)
        r = subprocess.run([CLAUDE, "plugin", *args], capture_output=True, timeout=90, env=env)
    out = (r.stdout + r.stderr).decode("utf-8", "replace")
    return r.returncode, out


class Mod(unittest.TestCase):
    def test_validates_with_no_type_error(self):
        for folder in (MOD, MODS):  # the mod, and the marketplace that installs it
            code, out = claude("validate", folder)
            self.assertEqual(code, 0, out)
            self.assertIsNone(re.search(r"error TS\d+", out), out)

    def test_engine_tests_pass(self):
        code, out = claude("test", MOD)
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"\b[1-9]\d* pass\b")
        self.assertRegex(out, r"\b0 fail\b")


if __name__ == "__main__":
    if not CLAUDE:
        print("SKIP: the claude CLI is not installed, so the mod's engine tests can't run here")
        sys.exit(0)
    unittest.main()
