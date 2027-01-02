#!/usr/bin/env python3
"""Pins /workstreams' grouped status table (dev-env#1869).

Required when changing Step 1's State list or Step 4's group mapping or rendered example in claude/skills/workstreams/SKILL.md.
Run: py -3 claude/scripts/tests/test_workstreams_status_groups.py

The owner, 2027-01-01: "group work items by status". Step 4 prints one table per state group,
in a fixed order, empty groups left out, rows keeping their permanent numbers. This test reads
Step 1's State list and Step 4's mapping table and fails when a State maps to no group (or to
two), and checks the rendered example shows the groups in order with a group whose numbers skip.
"""
import re
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[2] / "skills" / "workstreams" / "SKILL.md"

GROUP_ORDER = ["waiting on you", "running", "waiting on CI", "queued or held", "blocked"]


def skill_text():
    return SKILL.read_text(encoding="utf-8")


def step(text, n):
    return text.split(f"## Step {n}")[1].split(f"## Step {n + 1}")[0]


def state_values(text):
    flat = " ".join(text.split())
    m = re.search(r"\*\*State\*\* is one of (.+?);", flat)
    assert m, "Step 1's State list not found"
    states = re.findall(r"`([^`]+)`", m.group(1))
    assert states, "Step 1's State list is empty"
    return states


def group_mapping(step4):
    """Rows of the `| # | Group | States |` table: [(group, [states])]."""
    lines = step4.splitlines()
    start = next(i for i, l in enumerate(lines) if l.strip().startswith("| # | Group | States |"))
    rows = []
    for line in lines[start + 2:]:
        line = line.strip()
        if not line.startswith("|"):
            break
        cells = [c.strip() for c in line.strip("|").split("|")]
        rows.append((cells[1], re.findall(r"`([^`]+)`", cells[2].split("(")[0])))
    assert rows, "Step 4's group mapping table is empty"
    return rows


def rendered_example(step4):
    m = re.search(r"Rendered example from the Step 1 file:\s*```markdown\n(.*?)```", step4, re.S)
    assert m, "Step 4's rendered example not found"
    return m.group(1)


class StatusGroups(unittest.TestCase):
    def setUp(self):
        self.text = skill_text()
        self.step4 = step(self.text, 4)

    def test_every_state_maps_to_exactly_one_group(self):
        mapping = group_mapping(self.step4)
        for state in state_values(self.text):
            owners = [g for g, states in mapping if state in states]
            self.assertEqual(len(owners), 1, f"State `{state}` maps to {owners or 'no group'}")

    def test_mapping_names_only_known_states(self):
        known = set(state_values(self.text))
        for group, states in group_mapping(self.step4):
            for state in states:
                self.assertIn(state, known, f"group {group!r} names unknown State `{state}`")

    def test_groups_are_in_the_stated_order(self):
        groups = [g for g, _ in group_mapping(self.step4)]
        self.assertEqual(groups[: len(GROUP_ORDER)], GROUP_ORDER)
        rest = groups[len(GROUP_ORDER):]
        self.assertEqual(len(rest), 1, f"expected one row for done after the groups, got {rest}")
        self.assertTrue(rest[0].startswith("none"), "done must sit outside the table")

    def test_rule_keeps_numbers_and_omits_empty_groups(self):
        flat = " ".join(self.step4.split())
        self.assertIn("A group with no rows is left out.", flat)
        self.assertIn("rows keep file order and their permanent numbers", flat)
        self.assertIn("never renumber them", flat)

    def test_example_shows_groups_in_order_with_skipping_numbers(self):
        example = rendered_example(self.step4)
        labels = re.findall(r"^\*\*Streams: (.+?)\*\*$", example, re.M)
        self.assertGreaterEqual(len(labels), 2, "the example needs at least two groups")
        self.assertEqual(labels, [g for g in GROUP_ORDER if g in labels], "groups out of order")
        sections = re.split(r"^\*\*Streams: .+?\*\*$", example, flags=re.M)[1:]
        numbers = []
        for section in sections:
            rows = re.findall(r"^\| (\d+) \|", section.split("**Waiting on you**")[0], re.M)
            self.assertTrue(rows, "a group in the example has no rows")
            numbers.append([int(n) for n in rows])
        self.assertTrue(
            any(b - a > 1 for nums in numbers for a, b in zip(nums, nums[1:])),
            "no group in the example keeps non-contiguous permanent numbers",
        )


if __name__ == "__main__":
    unittest.main()
