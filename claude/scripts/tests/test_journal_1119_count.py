#!/usr/bin/env python3
"""Tests for journal-1119-count.py (dev-env#1438).

Required when journal-1119-count.py changes, or Step 6.7's count wiring in journal-compose SKILL.md.
Run: py -3 claude/scripts/tests/test_journal_1119_count.py
"""
import importlib.util
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
_PATH = ROOT / "claude" / "scripts" / "journal-1119-count.py"
_SPEC = importlib.util.spec_from_file_location("journal_1119_count", _PATH)
mod = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(mod)


class CountTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)

    def run_main(self, *args):
        import contextlib
        import io
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mod.main(["x", *args])
        return code, out.getvalue()

    def test_ordinal_words(self):
        self.assertEqual(mod.ordinal_word(1), "first")
        self.assertEqual(mod.ordinal_word(20), "twentieth")
        self.assertEqual(mod.ordinal_word(28), "twenty-eighth")
        self.assertEqual(mod.ordinal_word(30), "thirtieth")

    def test_record_is_idempotent_and_counts_from_base(self):
        f = str(self.dir / "c.txt")
        code, out = self.run_main("record", f, "2026-11-26", "--base", "24")
        self.assertEqual((code, out), (0, "COUNT=25\nORDINAL=twenty-fifth-plus\n"))
        code, out = self.run_main("record", f, "2026-11-26")
        self.assertIn("COUNT=25", out)
        _, out = self.run_main("record", f, "2026-11-27")
        self.assertIn("COUNT=26", out)

    def test_survives_step_10_5_reconcile_on_fresh_base(self):
        """The draft was cut before 11-28 landed; main's file wins, re-record gives 29, not 28."""
        draft = self.dir / "draft.txt"
        main_file = self.dir / "main.txt"
        self.run_main("record", str(draft), "2026-11-27", "--base", "26")
        self.run_main("record", str(draft), "2026-11-29")
        self.assertIn("COUNT=28", self.run_main("show", str(draft), "2026-11-29")[1])
        # main moved on: it carries 11-28 too. Rebuild on it: take main's file, record again.
        main_file.write_text("base 26\n2026-11-27\n2026-11-28\n", encoding="utf-8")
        code, out = self.run_main("record", str(main_file), "2026-11-29")
        self.assertEqual(code, 0)
        self.assertIn("COUNT=29", out)
        self.assertIn("twenty-ninth-plus", out)

    def test_date_is_stored_in_canonical_form(self):
        """Python 3.11+ parses 20261127; the file must still hold YYYY-MM-DD so sorting stays valid."""
        f = self.dir / "c.txt"
        self.run_main("record", str(f), "2026-11-28", "--base", "1")
        self.run_main("record", str(f), "20261127")
        self.assertEqual(f.read_text(encoding="utf-8"), "base 1\n2026-11-27\n2026-11-28\n")

    def test_errors(self):
        f = str(self.dir / "none.txt")
        self.assertEqual(self.run_main("record", f, "2026-11-27")[0], 1)
        self.assertEqual(self.run_main("show", f, "2026-11-27")[0], 1)
        (self.dir / "bad.txt").write_text("base 3\nnot-a-date\n", encoding="utf-8")
        self.assertEqual(self.run_main("show", str(self.dir / "bad.txt"), "2026-11-27")[0], 1)
        self.run_main("record", f, "2026-11-27", "--base", "3")
        self.assertEqual(self.run_main("show", f, "2026-11-28")[0], 1)


if __name__ == "__main__":
    unittest.main()
