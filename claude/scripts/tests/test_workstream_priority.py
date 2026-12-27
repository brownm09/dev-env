#!/usr/bin/env python3
"""Tests for workstream-priority.py, the priority helper behind /workstreams (dev-env#1811).

Required when changing claude/scripts/workstream-priority.py or the Priority format in claude/skills/workstreams/SKILL.md.
Run: py -3 claude/scripts/tests/test_workstream_priority.py

Builds workstream files and a registry in a temp folder. Pins: only 0 can be shared (a duplicate
non-zero stream, Queue or manager priority is refused); mobile streams come first after 0; the start
order is 0 first in first out across managers, then manager, priority and arrival (the 0, 0, 1, 3
case); and the managers a skill change is sent to are the registered ones whose session is open.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "workstream_priority", Path(__file__).resolve().parent.parent / "workstream-priority.py")
wp = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(wp)


def wfile(manager: str, streams: list[tuple], queue: list[tuple] = ()) -> str:
    """streams: (row, priority, state); queue: (row, stream row, title, queued, priority)."""
    lines = [f"# Workstreams: x", "", f"Manager: {manager} · Previous manager: none · Folder: ~/Git/x", "",
             "## Streams", "", "| # | Priority | Stream | State | Session | Open PR | Waiting on | Next | Issues |",
             "|---|---|---|---|---|---|---|---|---|"]
    lines += [f"| {r} | {p} | Stream {r} | {st} | s | none | nothing | none | x#{r} |" for r, p, st in streams]
    lines += ["", "## Queue", "", "| # | Priority | Stream row | Title | Brief | After | Queued |",
              "|---|---|---|---|---|---|---|"]
    lines += [f"| {r} | {p} | {sr} | {t} | brief | none | {q} |" for r, sr, t, q, p in queue]
    lines += ["", "## Not started", "", "## Log", ""]
    return "\n".join(lines) + "\n"


class Check(unittest.TestCase):
    def test_sound_file(self):
        text = wfile("local_a", [(1, "0", "running"), (2, "0", "running"), (3, "1 mobile", "running"), (4, "2", "queued")])
        self.assertEqual(wp.check(text), [])

    def test_duplicate_non_zero_stream_refused(self):
        text = wfile("local_a", [(1, "2", "running"), (2, "2", "queued")])
        self.assertEqual(wp.check(text), ["priority 2 is held by stream row 1, stream row 2: only 0 can be shared"])

    def test_done_stream_frees_its_priority(self):
        self.assertEqual(wp.check(wfile("local_a", [(1, "2", "done"), (2, "2", "queued")])), [])

    def test_queue_override_must_be_unique(self):
        text = wfile("local_a", [(1, "2", "running")], [(1, 1, "t", "2026-12-27 10:00", "2")])
        self.assertIn("priority 2 is held by stream row 1, queue row 1: only 0 can be shared", wp.check(text))

    def test_inherited_queue_priority_is_not_a_duplicate(self):
        text = wfile("local_a", [(1, "2", "running")], [(1, 1, "a", "2026-12-27", ""), (2, 1, "b", "2026-12-27", "")])
        self.assertEqual(wp.check(text), [])

    def test_mobile_must_come_first_after_zero(self):
        text = wfile("local_a", [(1, "1", "running"), (2, "2 mobile", "running")])
        self.assertEqual(len(wp.check(text)), 1)
        self.assertIn("mobile", wp.check(text)[0])

    def test_bad_and_missing_values(self):
        text = wfile("local_a", [(1, "high", "running"), (2, "", "running")])
        self.assertEqual(len(wp.check(text)), 2)

    def test_older_file_without_column(self):
        text = wfile("local_a", [(1, "2", "running")]).replace("| # | Priority | Stream |", "| # | Prio | Stream |")
        self.assertIn("no Priority column", wp.check(text)[0])


class Order(unittest.TestCase):
    def test_zero_zero_one_three(self):
        text = wfile("local_a", [(1, "3", "running"), (2, "0", "running"), (3, "1 mobile", "running"), (4, "0", "running")],
                     [(1, 1, "three", "2026-12-27 09:00", ""), (2, 2, "zero later", "2026-12-27 11:00", ""),
                      (3, 3, "one", "2026-12-27 08:00", ""), (4, 4, "zero first", "2026-12-27 10:00", "")])
        order = [i["title"] for i in sorted(wp.queue_items(text, "x", 1), key=wp.start_key)]
        self.assertEqual(order, ["zero first", "zero later", "one", "three"])

    def test_zero_is_fifo_across_managers_then_manager_priority(self):
        hi = wp.queue_items(wfile("local_a", [(1, "0", "running"), (2, "5", "running")],
                                  [(1, 1, "hi zero", "2026-12-27 12:00", ""), (2, 2, "hi five", "2026-12-27 08:00", "")]), "hi", 1)
        lo = wp.queue_items(wfile("local_b", [(1, "0", "running"), (2, "1 mobile", "running")],
                                  [(1, 1, "lo zero", "2026-12-27 11:00", ""), (2, 2, "lo one", "2026-12-27 07:00", "")]), "lo", 2)
        order = [i["title"] for i in sorted(hi + lo, key=wp.start_key)]
        self.assertEqual(order, ["lo zero", "hi zero", "hi five", "lo one"])

    def test_resource_wait_marker(self):
        text = wfile("local_a", [(1, "2", "running")], [(1, 1, "t", "2026-12-27 10:00, memory hold", "")])
        self.assertTrue(wp.queue_items(text, "x", 1)[0]["waits_for_resources"])


class Registry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        for slug, mgr in (("a", "local_aaa"), ("b", "local_bbb"), ("c", "local_ccc")):
            (self.dir / f"{slug}.md").write_text(wfile(mgr, [(1, "1", "running")]), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_main(self, *argv) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = wp.main(["--dir", str(self.dir), *argv])
        return code, out.getvalue()

    def test_duplicate_manager_priority_refused_zero_shared(self):
        self.assertEqual(self.run_main("register", "a", "1")[0], 0)
        code, out = self.run_main("register", "b", "1")
        self.assertEqual(code, 1)
        self.assertIn("held by a", out)
        self.assertEqual(self.run_main("register", "b", "0")[0], 0)
        self.assertEqual(self.run_main("register", "c", "0")[0], 0)
        self.assertEqual(self.run_main("register", "a", "1")[0], 0)  # re-registering keeps its own value

    def test_unknown_slug_refused(self):
        self.assertEqual(self.run_main("register", "nope", "4")[0], 1)

    def test_managers_to_notify_are_open_ones(self):
        for slug, p in (("a", "2"), ("b", "1"), ("c", "3")):
            self.run_main("register", slug, p)
        listing = [{"sessionId": "local_aaa"}, {"sessionId": "bbb", "isArchived": True}]
        lf = self.dir / "list.json"
        lf.write_text(json.dumps(listing), encoding="utf-8")
        code, out = self.run_main("managers", "--list-file", str(lf))
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("skip b:"))
        self.assertTrue(lines[1].startswith("2\ta\tlocal_aaa"))
        self.assertTrue(lines[2].startswith("skip c:"))
        code, out = self.run_main("managers")
        self.assertEqual([ln.split("\t")[1] for ln in out.splitlines()], ["b", "a", "c"])

    def test_order_all_merges_registered_files(self):
        self.run_main("register", "a", "2")
        self.run_main("register", "b", "1")
        (self.dir / "a.md").write_text(wfile("local_aaa", [(1, "1", "running")],
                                             [(1, 1, "a item", "2026-12-27 08:00", "")]), encoding="utf-8")
        (self.dir / "b.md").write_text(wfile("local_bbb", [(1, "1", "running")],
                                             [(1, 1, "b item", "2026-12-27 09:00, 5 working", "")]), encoding="utf-8")
        code, out = self.run_main("order", str(self.dir / "a.md"), "--all")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("b queue row 1 · b item", lines[0])
        self.assertTrue(lines[0].endswith("waits for resources"))
        self.assertIn("a queue row 1 · a item", lines[1])
        code, out = self.run_main("order", str(self.dir / "a.md"))
        self.assertEqual(len(out.splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
