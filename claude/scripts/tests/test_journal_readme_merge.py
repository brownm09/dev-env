#!/usr/bin/env python3
"""Tests for _journal_readme_merge.py, the journal-compose replay's README resolver (dev-env#1598).

Required when changing `_journal_readme_merge.py`, or the README branch of `journal-compose-replay.sh` (also run test-journal-compose-replay.sh).
Run: py -3 claude/scripts/tests/test_journal_readme_merge.py

The fixtures follow the bounded README shapes engineering-journal#370 introduced. The known-bad
side is every case that must refuse: an edited row, a misordered main table, equal dates, a
both-sides change outside the known regions, a second dated paragraph, the same day composed
twice (a different row for one date or journal file), text before the day block in its section,
a region added twice, and a continued root bullet.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import _journal_readme_merge as m  # noqa: E402


def folder(rows, day="The 2026-12-01 day did A.", wts="**Where to start next session:** A next.",
           desc="Proj is a project."):
    # As in the real READMEs, the description sits above the Progress Summary heading.
    parts = ["# Proj — Journal", "", desc, "", "## Progress Summary", ""]
    if day is not None:
        parts += [day, ""]
    if wts is not None:
        parts += [wts, ""]
    parts += ["Earlier paragraphs: [progress-history.md](progress-history.md).", "",
              "## Entries", "", "| Date | Session | Topics |", "|---|---|---|"]
    parts += [f"| {d} | [{s}]({s}.md) | t |" for d, s in rows]
    return "\n".join(parts) + "\n"


def root(projects, last="2026-12-01", intro="Personal journal."):
    lines = ["# Engineering Journal", "", intro, "", m.START_BEGIN,
             f"**Last composed:** {last}", "", "1. top item", "", m.START_END, "",
             "## Projects", "", "- [a](#a)", "- [b](#b)", ""]
    for name, (day, open_, next_) in projects.items():
        lines += ["---", "", f"### {name}", "", f"{name} description.", "",
                  f"**Recent ({day}):** did {day}.", f"**Open:** {open_}", f"**Next:** {next_}",
                  f"**Repo:** [{name}](x)", ""]
    return "\n".join(lines) + "\n"


BASE_ROWS = [("2026-11-30", "a"), ("2026-12-01", "b")]


class Entries(unittest.TestCase):
    def test_both_sides_append_becomes_sorted_union(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS + [("2026-12-02", "draft")],
                       day="The 2026-12-02 day did D.", wts="**Where to start next session:** D.")
        main = folder(BASE_ROWS + [("2026-12-03", "main")],
                      day="The 2026-12-03 day did M.", wts="**Where to start next session:** M.")
        text, notes = m.merge("folder", base, draft, main)
        rows = [line for line in text.split("\n") if m.ENTRY_ROW.match(line)]
        self.assertEqual([r.split("[")[1].split("]")[0] for r in rows], ["a", "b", "draft", "main"])
        # The later day block (main's 12-03) wins, paragraph and "Where to start" together.
        self.assertIn("The 2026-12-03 day did M.", text)
        self.assertIn("**Where to start next session:** M.", text)
        self.assertNotIn("did D.", text)
        self.assertNotIn("start next session:** D.", text)
        self.assertTrue(any("kept origin/main 2026-12-03" in n for n in notes))

    def test_later_draft_day_kept_and_row_appended_last(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS + [("2026-12-05", "draft")], day="The 2026-12-05 day did D.",
                       wts="**Where to start next session:** D.")
        main = folder(BASE_ROWS + [("2026-12-04", "main")], day="The 2026-12-04 day did M.",
                      wts="**Where to start next session:** M.")
        text, _ = m.merge("folder", base, draft, main)
        rows = [line for line in text.split("\n") if m.ENTRY_ROW.match(line)]
        self.assertEqual(rows[-2:], [folder([("2026-12-04", "main")]).split("\n")[-2],
                                     folder([("2026-12-05", "draft")]).split("\n")[-2]])
        self.assertIn("The 2026-12-05 day did D.", text)
        self.assertIn("**Where to start next session:** D.", text)

    def test_identical_row_added_by_both_sides_appears_once(self):
        base = folder(BASE_ROWS)
        same = ("2026-12-02", "shared")
        draft = folder(BASE_ROWS + [same, ("2026-12-04", "draft")], day="The 2026-12-04 day did D.")
        main = folder(BASE_ROWS + [same, ("2026-12-03", "main")], day="The 2026-12-03 day did M.")
        text, _ = m.merge("folder", base, draft, main)
        names = [r.split("[")[1].split("]")[0] for r in text.split("\n") if m.ENTRY_ROW.match(r)]
        self.assertEqual(names, ["a", "b", "shared", "main", "draft"])

    def test_draft_row_on_a_date_main_already_had_goes_after_it(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS + [("2026-12-01", "late")], day="The 2026-12-04 day did D.")
        main = folder(BASE_ROWS + [("2026-12-03", "main")], day="The 2026-12-03 day did M.")
        text, _ = m.merge("folder", base, draft, main)
        names = [r.split("[")[1].split("]")[0] for r in text.split("\n") if m.ENTRY_ROW.match(r)]
        self.assertEqual(names, ["a", "b", "late", "main"])

    def test_both_sides_adding_a_different_row_for_one_day_refuses(self):
        # Composing the same day twice: keeping both rows would list the day twice.
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS + [("2026-12-10", "full-day")])
        main = folder(BASE_ROWS + [("2026-12-10", "early-compose")])
        with self.assertRaises(m.Refuse) as cm:
            m.merge("folder", base, draft, main)
        self.assertIn("different Entries row for 2026-12-10", str(cm.exception))

    def test_both_sides_adding_rows_for_one_journal_file_refuses(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS + [("2026-12-10", "day")])
        main = folder(BASE_ROWS + [("2026-12-11", "day")])
        with self.assertRaises(m.Refuse):
            m.merge("folder", base, draft, main)

    def test_edited_row_refuses(self):
        base = folder(BASE_ROWS)
        draft = folder([("2026-11-30", "a-edited"), ("2026-12-01", "b"), ("2026-12-02", "d")])
        main = folder(BASE_ROWS + [("2026-12-03", "main")])
        with self.assertRaises(m.Refuse):
            m.merge("folder", base, draft, main)

    def test_misordered_main_table_refuses(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS + [("2026-12-02", "d")])
        main = folder(BASE_ROWS + [("2026-11-15", "late")])
        with self.assertRaises(m.Refuse):
            m.merge("folder", base, draft, main)


class DayBlock(unittest.TestCase):
    def test_equal_dates_refuse(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS, day="The 2026-12-02 day did D.")
        main = folder(BASE_ROWS, day="The 2026-12-02 day did M.")
        with self.assertRaises(m.Refuse) as cm:
            m.merge("folder", base, draft, main)
        self.assertIn("same date", str(cm.exception))

    def test_only_one_side_changed_takes_it(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS + [("2026-12-02", "d")], day="The 2026-12-02 day did D.")
        main = folder(BASE_ROWS + [("2026-12-03", "m")])
        text, _ = m.merge("folder", base, draft, main)
        self.assertIn("The 2026-12-02 day did D.", text)

    def test_two_dated_paragraphs_refuse(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS, day="The 2026-12-02 day did D.\n\nThe 2026-12-01 day did A.")
        main = folder(BASE_ROWS, day="The 2026-12-03 day did M.")
        with self.assertRaises(m.Refuse):
            m.merge("folder", base, draft, main)

    def test_other_both_sides_change_refuses(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS + [("2026-12-02", "d")], desc="Proj is a draft project.")
        main = folder(BASE_ROWS + [("2026-12-03", "m")], desc="Proj is a main project.")
        with self.assertRaises(m.Refuse) as cm:
            m.merge("folder", base, draft, main)
        self.assertIn("outside the known regions", str(cm.exception))

    def test_disjoint_change_outside_regions_merges(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS + [("2026-12-02", "d")], desc="Proj is a draft project.")
        main = folder(BASE_ROWS + [("2026-12-03", "m")])
        text, _ = m.merge("folder", base, draft, main)
        self.assertIn("Proj is a draft project.", text)


class ReviewShapes(unittest.TestCase):
    """The shapes PR #1627's review found resolving wrongly instead of refusing."""

    TAB = "## Entries\n\n| Date | S |\n|---|---|\n| 2026-12-01 | a |\n"

    def test_region_added_by_both_sides_at_different_lines_refuses(self):
        head = "# P\n\nDesc.\n\n## Progress Summary\n\n"
        mid = "Earlier: [h](progress-history.md).\n\n"
        base = head + mid + self.TAB
        draft = head + "The 2026-12-09 day D.\n\n" + mid + self.TAB
        main = head + mid + "The 2026-12-05 day M.\n\n" + self.TAB
        with self.assertRaises(m.Refuse):
            m.merge("folder", base, draft, main)
        # Base has the day region nowhere; both sides add it after different unchanged lines,
        # so merge-file keeps both placeholders.
        head2 = "# P\n\n## One\n\n## Spacer\n\nFixed.\n\n## Two\n\n"
        base = head2 + self.TAB
        draft = head2.replace("## One\n\n", "## One\n\nThe 2026-12-09 day D.\n\n") + self.TAB
        main = head2.replace("## Two\n\n", "## Two\n\nThe 2026-12-05 day M.\n\n") + self.TAB
        with self.assertRaises(m.Refuse) as cm:
            m.merge("folder", base, draft, main)
        self.assertIn("written 2 times", str(cm.exception))

    def test_root_section_bullets_added_twice_refuses(self):
        def r(sec):
            return "# J\n\n## Projects\n\n### a\n\n**Recent (2026-12-01):** r\n\n### b\n\n" + sec + "\n"
        base = r("b desc.\n\n**Repo:** x")
        draft = r("**Recent (2026-12-09):** rd\n**Open:** od\n\nb desc.\n\n**Repo:** x")
        main = r("b desc.\n\n**Recent (2026-12-05):** rm\n**Open:** om\n\n**Repo:** x")
        with self.assertRaises(m.Refuse):
            m.merge("root", base, draft, main)

    def test_winner_keeps_its_where_to_start_when_loser_dropped_it(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS + [("2026-12-09", "d")], day="The 2026-12-09 day did D.",
                       wts="**Where to start next session:** WD.")
        main = folder(BASE_ROWS + [("2026-12-05", "m")], day="The 2026-12-05 day did M.", wts=None)
        text, _ = m.merge("folder", base, draft, main)
        self.assertIn("The 2026-12-09 day did D.", text)
        self.assertIn("**Where to start next session:** WD.", text)
        self.assertNotIn("did M.", text)

    def test_heading_form_where_to_start_moves_with_its_day(self):
        def f(day, ptr):
            return (f"# P\n\n## Progress Summary\n\nThe {day} day did {day}.\n\n"
                    f"## Where to Start Next Session\n\nSee {ptr}.\n\n" + self.TAB)
        base, draft, main = f("2026-12-01", "W1"), f("2026-12-03", "WD"), f("2026-12-05", "WM")
        text, _ = m.merge("folder", base, draft, main)
        self.assertIn("did 2026-12-05", text)
        self.assertIn("See WM.", text)
        self.assertNotIn("See WD.", text)
        # Only the older side changed the pointer: the newer side's whole block still wins.
        main_old_ptr = f("2026-12-05", "W1")
        text, _ = m.merge("folder", base, draft, main_old_ptr)
        self.assertIn("See W1.", text)
        self.assertNotIn("See WD.", text)

    def test_bullet_continuation_line_refuses(self):
        def r(day, sub):
            return (f"# J\n\n## Projects\n\n### a\n\n**Recent ({day}):** r{day}\n**Open:** o\n"
                    f"**Next:** n{day}\n  - sub {sub}\n**Repo:** x\n")
        with self.assertRaises(m.Refuse) as cm:
            m.merge("root", r("2026-12-01", "S"), r("2026-12-09", "SD"), r("2026-12-05", "SM"))
        self.assertIn("continue onto another line", str(cm.exception))

    def test_note_names_the_dropped_block(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS, day="The 2026-12-02 day did D.", wts="**Where to start next session:** D.")
        main = folder(BASE_ROWS, day="The 2026-12-03 day did M.", wts="**Where to start next session:** M.")
        _, notes = m.merge("folder", base, draft, main)
        self.assertIn("dropped: The 2026-12-02 day did D. / **Where to start next session:** D.", notes[0])

    def test_merge_file_error_is_not_a_conflict(self):
        failed = m.subprocess.CompletedProcess([], 255, b"", b"boom")
        with mock.patch.object(m.subprocess, "run", return_value=failed):
            with self.assertRaises(RuntimeError):
                m._merge_skeleton(["a"], ["b"], ["c"])

    # Second review: text in the day's section but outside the old region merged line by line.

    # A losing side's other text in the day's section can't merge beside the winner's block
    # (second review) and mustn't vanish behind it (third review): it refuses.

    def test_losing_side_extra_paragraph_refuses(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS, day="The 2026-12-09 day did D.\n\nDraft second paragraph.")
        main = folder(BASE_ROWS, day="The 2026-12-10 day did M.")
        with self.assertRaises(m.Refuse) as cm:
            m.merge("folder", base, draft, main)
        self.assertIn("the draft changed text in the day's section", str(cm.exception))

    def test_winning_side_extra_paragraph_is_kept(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS, day="The 2026-12-09 day did D.")
        main = folder(BASE_ROWS, day="The 2026-12-10 day did M.\n\nMain second paragraph.")
        text, _ = m.merge("folder", base, draft, main)
        self.assertIn("Main second paragraph.", text)
        self.assertNotIn("did D.", text)

    def test_losing_side_paragraph_after_where_to_start_refuses(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS, day="The 2026-12-09 day did D.",
                       wts="**Where to start next session:** D.\n\nDraft trailing note.")
        main = folder(BASE_ROWS, day="The 2026-12-10 day did M.")
        with self.assertRaises(m.Refuse):
            m.merge("folder", base, draft, main)

    def test_losers_where_to_start_list_refuses_rather_than_mixing(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS, day="The 2026-12-10 day did D.", wts="**Where to start next session:** D.")
        main = folder(BASE_ROWS, day="The 2026-12-09 day did M.",
                      wts="**Where to start next session:**\n\n- main item")
        with self.assertRaises(m.Refuse):
            m.merge("folder", base, draft, main)

    def test_losing_side_pointer_fix_refuses(self):
        # The fixed progress-history pointer sits in the day's section; a fix on the losing
        # side would be replaced by the winner's stale copy.
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS, day="The 2026-12-10 day did D.")
        main = folder(BASE_ROWS, day="The 2026-12-09 day did M.").replace(
            "Earlier paragraphs:", "Earlier Progress Summary paragraphs:")
        with self.assertRaises(m.Refuse):
            m.merge("folder", base, draft, main)

    def test_losing_side_change_after_a_heading_form_body_refuses(self):
        def f(day, ptr, note):
            return (f"# P\n\nDesc.\n\n## Progress Summary\n\nThe {day} day did {day}.\n\n"
                    f"## Where to Start Next Session\n\nSee {ptr}.\n\n{note}\n\n" + self.TAB)
        base = f("2026-12-01", "b", "Earlier: [h](progress-history.md).")
        draft = f("2026-12-04", "d", "Earlier: [h](progress-history.md).")
        main = f("2026-12-03", "m", "Earlier: [h](progress-history.md), fixed.")
        with self.assertRaises(m.Refuse):
            m.merge("folder", base, draft, main)
        # The same pointer on both sides resolves, keeping the later day's body.
        text, _ = m.merge("folder", base, draft, f("2026-12-03", "m", "Earlier: [h](progress-history.md)."))
        self.assertIn("See d.", text)
        self.assertNotIn("See m.", text)

    def test_losing_side_pointer_fix_glued_to_where_to_start_refuses(self):
        base = folder(BASE_ROWS, wts="**Where to start next session:** b.\n[h](progress-history.md)")
        draft = folder(BASE_ROWS, day="The 2026-12-10 day did D.",
                       wts="**Where to start next session:** d.\n[h](progress-history.md)")
        main = folder(BASE_ROWS, day="The 2026-12-09 day did M.",
                      wts="**Where to start next session:** m.\n[h](progress-history.md) fixed")
        with self.assertRaises(m.Refuse):
            m.merge("folder", base, draft, main)

    def test_wrapped_hash_line_does_not_end_the_section(self):
        # `#1177 ...` at the start of a wrapped line is not a heading.
        base = folder(BASE_ROWS, wts="**Where to start next session:** pick up, then\n#1177 stays open.")
        draft = folder(BASE_ROWS, day="The 2026-12-10 day did D.",
                       wts="**Where to start next session:** pick up d, then\n#1177 stays open.")
        main = folder(BASE_ROWS, day="The 2026-12-09 day did M.",
                      wts="**Where to start next session:** pick up m, then\n#1177 closed; start #1200.")
        text, _ = m.merge("folder", base, draft, main)
        self.assertIn("pick up d, then\n#1177 stays open.", text)
        self.assertNotIn("#1200", text)

    def test_level_four_where_to_start_heading_moves_with_its_day(self):
        def f(day, ptr):
            return (f"# P\n\nDesc.\n\n## Progress Summary\n\nThe {day} day did {day}.\n\n"
                    f"#### Where to start\n\nSee {ptr}.\n\n" + self.TAB)
        text, _ = m.merge("folder", f("2026-12-01", "b"), f("2026-12-04", "b"), f("2026-12-03", "m"))
        self.assertIn("did 2026-12-04", text)
        self.assertIn("See b.", text)
        self.assertNotIn("See m.", text)

    def test_text_before_the_day_paragraph_in_its_section_refuses(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS, day="Intro.\n\nThe 2026-12-09 day did D.")
        main = folder(BASE_ROWS, day="The 2026-12-10 day did M.")
        with self.assertRaises(m.Refuse) as cm:
            m.merge("folder", base, draft, main)
        self.assertIn("text before the dated day paragraph", str(cm.exception))
        # With no dated paragraph, the message names the block that is there.
        lone = folder(BASE_ROWS, day="Intro.", wts="**Where to start next session:** D.")
        with self.assertRaises(m.Refuse) as cm:
            m.merge("folder", base, lone, main)
        self.assertIn("text before the 'Where to start' line", str(cm.exception))

    def test_long_dropped_text_is_cut_short(self):
        base = folder(BASE_ROWS)
        draft = folder(BASE_ROWS, day="The 2026-12-09 day did " + "x" * 500 + ".")
        main = folder(BASE_ROWS, day="The 2026-12-10 day did M.")
        _, notes = m.merge("folder", base, draft, main)
        self.assertIn("... (cut; the full block is in the pre-compose draft tip the PR body names)",
                      notes[0])
        self.assertLess(len(notes[0]), m.DROPPED_MAX + 150)


class Root(unittest.TestCase):
    def test_later_project_block_and_start_here_win(self):
        base = root({"a": ("2026-12-01", "a1", "a1"), "b": ("2026-12-01", "b1", "b1")})
        draft = root({"a": ("2026-12-02", "a2", "a2"), "b": ("2026-12-01", "b1", "b1")},
                     last="2026-12-02")
        main = root({"a": ("2026-12-03", "a3", "a3"), "b": ("2026-12-03", "b3", "b3")},
                    last="2026-12-03")
        text, notes = m.merge("root", base, draft, main)
        self.assertEqual(text, main)
        self.assertEqual(len(notes), 2)  # start-here and project a, both kept from main

    def test_draft_only_project_change_is_kept(self):
        base = root({"a": ("2026-12-01", "a1", "a1"), "b": ("2026-12-01", "b1", "b1")})
        draft = root({"a": ("2026-12-02", "a2", "a2"), "b": ("2026-12-01", "b1", "b1")},
                     last="2026-12-04")
        main = root({"a": ("2026-12-01", "a1", "a1"), "b": ("2026-12-03", "b3", "b3")},
                    last="2026-12-03")
        text, _ = m.merge("root", base, draft, main)
        self.assertIn("**Recent (2026-12-02):** did 2026-12-02.", text)
        self.assertIn("**Recent (2026-12-03):** did 2026-12-03.", text)
        self.assertIn("**Last composed:** 2026-12-04", text)

    def test_equal_project_dates_refuse(self):
        base = root({"a": ("2026-12-01", "a1", "a1")})
        draft = root({"a": ("2026-12-02", "draft", "x")}, last="2026-12-02")
        main = root({"a": ("2026-12-02", "main", "y")}, last="2026-12-03")
        with self.assertRaises(m.Refuse):
            m.merge("root", base, draft, main)


class Cli(unittest.TestCase):
    def test_refusal_exits_3_and_leaves_out_untouched(self):
        # Through the real entry point, in its own process: main() reconfigures stdout.
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name, text in (("b", folder(BASE_ROWS)),
                               ("d", folder(BASE_ROWS, day="The 2026-12-02 day did D.")),
                               ("m", folder(BASE_ROWS, day="The 2026-12-02 day did M."))):
                p = os.path.join(tmp, name)
                with open(p, "w", encoding="utf-8") as f:
                    f.write(text)
                paths.append(p)
            out = os.path.join(tmp, "out")
            proc = subprocess.run([sys.executable, m.__file__, "folder", *paths, out],
                                  capture_output=True)
            self.assertEqual(proc.returncode, 3)
            self.assertIn(b"REFUSED: 'day' changed on both sides with the same date", proc.stdout)
            self.assertFalse(os.path.exists(out))


if __name__ == "__main__":
    unittest.main()
