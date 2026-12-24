#!/usr/bin/env python3
"""Tests for _patient_timeouts.py, the helper that keeps short production timeouts from failing tests under load.
Required when changing claude/scripts/tests/_patient_timeouts.py.
Run: py -3 claude/scripts/tests/test_patient_timeouts.py

Pins: a timeout below the floor is raised to it, a longer or absent one is left alone, the undo
restores the real `subprocess.run`, and `patient_argv` runs a script as `__main__` with its own
argv, its own directory importable, and the floor applied (dev-env#1766, dev-env#1768).
"""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _patient_timeouts  # noqa: E402
from _patient_timeouts import patient_argv, patient_timeouts  # noqa: E402


class PatientTimeouts(unittest.TestCase):
    def test_raises_short_timeouts_and_leaves_the_rest(self):
        real = subprocess.run
        seen = []
        with mock.patch.object(subprocess, "run", lambda *a, **kw: seen.append(kw.get("timeout"))):
            restore = patient_timeouts(floor=50)
            subprocess.run(["x"], timeout=5)
            subprocess.run(["x"], timeout=90)
            subprocess.run(["x"])
            restore()
            subprocess.run(["x"], timeout=5)
        self.assertEqual(seen, [50, 90, None, 5])
        self.assertIs(subprocess.run, real)

    def test_patient_argv_runs_the_script_as_main_with_the_floor(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "helper_mod.py"), "w", encoding="utf-8") as f:
                f.write("VALUE = 'importable'\n")
            script = os.path.join(d, "probe.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write(
                    "import subprocess, sys, helper_mod\n"
                    "if __name__ == '__main__':\n"
                    "    r = subprocess.run([sys.executable, '-c', 'pass'], timeout=0.001)\n"
                    "    print(helper_mod.VALUE, sys.argv[1:], r.returncode)\n"
                )
            # With a 0.001 s timeout and no floor, launching Python always times out.
            done = subprocess.run(patient_argv(script, "a", 2), capture_output=True, text=True,
                                  timeout=_patient_timeouts.FLOOR_SECONDS)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), "importable ['a', '2'] 0")


if __name__ == "__main__":
    unittest.main()
