#!/usr/bin/env python3
"""Pins /workstreams' status-first rule (dev-env#1853).

Required when changing Step 4's *Status first* rule in claude/skills/workstreams/SKILL.md.
Run: py -3 claude/scripts/tests/test_workstreams_status_first.py

The owner, 2026-12-31: every manager reply to a typed message opens with the Step 4 status
report, then answers the message. Pins the rule, its scope (typed messages only, event turns
exempt), its order (report, then answer, then dialogs) and the pointer from the skill's opening.
"""
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[2] / "skills" / "workstreams" / "SKILL.md"


def skill_text():
    return " ".join(SKILL.read_text(encoding="utf-8").split())


class StatusFirst(unittest.TestCase):
    def setUp(self):
        self.text = skill_text()

    def test_rule_is_stated_in_step_4(self):
        step4 = self.text.split("## Step 4")[1].split("## Step 5")[0]
        self.assertIn(
            "Status first: every reply to a message the owner typed opens with this report, "
            "then answers the message",
            step4,
        )

    def test_scope_is_typed_messages_only(self):
        self.assertIn("is not a typed message and keeps its short reply", self.text)
        self.assertIn("neither is the owner's answer to a dialog", self.text)
        self.assertIn("while the file's `Manager:` line names this session", self.text)

    def test_dialogs_follow_the_answer(self):
        self.assertIn("then the answer to the message", self.text)
        self.assertIn("so no dialog cuts the answer off", self.text)
        self.assertIn("archive check (the Archive check line below) runs after the answer", self.text)
        self.assertIn("whole report, its lines above the table and items 1 to 4", self.text)
        self.assertIn("never repeats a question they just put off", self.text)
        self.assertIn("and the answer to a typed message, *Status first*", self.text)

    def test_opening_points_to_the_rule(self):
        opening = self.text.split("## Step 1")[0]
        self.assertIn("(Step 4, *Status first*)", opening)


if __name__ == "__main__":
    unittest.main()
