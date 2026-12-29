#!/usr/bin/env python3
"""Tests for workstream-priority.py, the priority helper behind /workstreams (dev-env#1811).

Required when changing claude/scripts/workstream-priority.py or the Priority format in claude/skills/workstreams/SKILL.md.
Run: py -3 claude/scripts/tests/test_workstream_priority.py

Builds workstream files and a registry in a temp folder. Pins: only 0 can be shared (a duplicate
non-zero stream, Queue or manager priority is refused); mobile work is 0 (`0 mobile` shares 0,
a mobile label on any other value is refused, dev-env#1818); the start
order is 0 first in first out across managers, then manager, priority and arrival (the 0, 0, 1, 3
case), with an unregistered manager last; a stale, corrupt or concurrently written registry; and
the managers a skill change is sent to are the registered ones not archived.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("workstream_priority", _SCRIPTS / "workstream-priority.py")
wp = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(wp)
SKILL = _SCRIPTS.parent / "skills" / "workstreams" / "SKILL.md"


def wfile(manager: str, streams: list[tuple], queue: list[tuple] = (), brief: str = "brief") -> str:
    """streams: (row, priority, state); queue: (row, stream row, title, queued, priority)."""
    lines = ["# Workstreams: x", "", f"Manager: {manager} · Previous manager: none · Folder: ~/Git/x", "",
             "## Streams", "", "| # | Priority | Stream | State | Session | Open PR | Waiting on | Next | Issues |",
             "|---|---|---|---|---|---|---|---|---|"]
    lines += [f"| {r} | {p} | Stream {r} | {st} | s | none | nothing | none | x#{r} |" for r, p, st in streams]
    lines += ["", "## Queue", "", "| # | Priority | Stream row | Title | Brief | After | Queued |",
              "|---|---|---|---|---|---|---|"]
    lines += [f"| {r} | {p} | {sr} | {t} | {brief} | none | {q} |" for r, sr, t, q, p in queue]
    lines += ["", "## Not started", "", "## Log", ""]
    return "\n".join(lines) + "\n"


def items(text: str, slug: str = "x", mp: int = 1) -> list[dict]:
    return wp.queue_items(text, slug, mp)[0]


class Check(unittest.TestCase):
    def test_sound_file(self):
        text = wfile("local_a", [(1, "0", "running"), (2, "0", "running"), (3, "0 mobile", "running"), (4, "2", "queued")])
        self.assertEqual(wp.check(text), [])

    def test_duplicate_non_zero_stream_refused(self):
        text = wfile("local_a", [(1, "2", "running"), (2, "2", "queued")])
        self.assertEqual(wp.check(text), ["priority 2 is held by stream row 1, stream row 2: only 0 can be shared"])

    def test_done_stream_frees_its_priority(self):
        self.assertEqual(wp.check(wfile("local_a", [(1, "2", "done"), (2, "2", "queued")])), [])

    def test_queue_override_must_be_unique(self):
        text = wfile("local_a", [(1, "2", "running"), (2, "3", "running")], [(1, 1, "t", "2026-12-27 10:00", "3")])
        self.assertIn("priority 3 is held by stream row 2, queue row 1: only 0 can be shared", wp.check(text))

    def test_inherited_or_restated_queue_priority_is_not_a_duplicate(self):
        text = wfile("local_a", [(1, "2", "running")], [(1, 1, "a", "2026-12-27", ""), (2, 1, "b", "2026-12-27", "2")])
        self.assertEqual(wp.check(text), [])

    def test_queue_row_of_done_stream_needs_its_own(self):
        text = wfile("local_a", [(1, "2", "done"), (2, "2", "running")], [(1, 1, "t", "2026-12-27", "")])
        self.assertIn("queue row 1: its stream row 1 is done", wp.check(text)[0])

    def test_mobile_shares_zero_with_manager_changes(self):
        # dev-env#1818: two `0 mobile` streams and a `0` manager-change stream share 0.
        text = wfile("local_a", [(1, "0 mobile", "running"), (2, "0", "running"), (3, "0 mobile", "queued"),
                                 (4, "1", "running")], [(1, 1, "t", "2026-12-27 10:00", "0 mobile")])
        self.assertEqual(wp.check(text), [])

    def test_mobile_at_non_zero_refused(self):
        text = wfile("local_a", [(1, "1", "running"), (2, "2 mobile", "running")],
                     [(1, 1, "t", "2026-12-27", "3 mobile")])
        self.assertEqual(wp.check(text), [
            "stream row 2: labelled mobile at 2: mobile work is 0, so write `0 mobile` (dev-env#1818)",
            "queue row 1: labelled mobile at 3: mobile work is 0, so write `0 mobile` (dev-env#1818)"])

    def test_bad_and_missing_values(self):
        text = wfile("local_a", [(1, "high", "running"), (2, "", "running")])
        self.assertEqual(len(wp.check(text)), 2)

    def test_older_file_without_column(self):
        text = wfile("local_a", [(1, "2", "running")]).replace("| # | Priority | Stream |", "| # | Prio | Stream |")
        self.assertIn("no Priority column", wp.check(text)[0])


class Order(unittest.TestCase):
    def test_zero_zero_one_three(self):
        text = wfile("local_a", [(1, "3", "running"), (2, "0", "running"), (3, "1", "running"), (4, "0", "running")],
                     [(1, 1, "three", "2026-12-27 09:00", ""), (2, 2, "zero later", "2026-12-27 11:00", ""),
                      (3, 3, "one", "2026-12-27 08:00", ""), (4, 4, "zero first", "2026-12-27 10:00", "")])
        order = [i["title"] for i in sorted(items(text), key=wp.start_key)]
        self.assertEqual(order, ["zero first", "zero later", "one", "three"])

    def test_zero_is_fifo_across_managers_then_manager_priority(self):
        hi = items(wfile("local_a", [(1, "0", "running"), (2, "5", "running")],
                         [(1, 1, "hi zero", "2026-12-27 12:00", ""), (2, 2, "hi five", "2026-12-27 08:00", "")]), "hi", 1)
        lo = items(wfile("local_b", [(1, "0", "running"), (2, "1", "running")],
                         [(1, 1, "lo zero", "2026-12-27 11:00", ""), (2, 2, "lo one", "2026-12-27 07:00", "")]), "lo", 2)
        order = [i["title"] for i in sorted(hi + lo, key=wp.start_key)]
        self.assertEqual(order, ["lo zero", "hi zero", "hi five", "lo one"])

    def test_resource_wait_markers(self):
        for queued, waits in (("2026-12-27 10:00, memory hold", True), ("2026-12-27, 5 working", True),
                              ("2026-12-27, yields to lg", False), ("2026-12-27, event turn", False)):
            text = wfile("local_a", [(1, "2", "running")], [(1, 1, "t", queued, "")])
            self.assertEqual(items(text)[0]["waits_for_resources"], waits, queued)

    def test_hold_keeping_a_yield_note_waits_and_keeps_its_first_time(self):
        # dev-env#1831: `memory hold` keeps a `yields to` note after it; the row still waits for
        # memory, and arrival is the first Queued time, not the `told` time.
        queued = "2026-12-28 09:00, memory hold, yields to dev-env-high, told 2026-12-28 10:05"
        text = wfile("local_a", [(1, "2", "running")], [(1, 1, "t", queued, "")])
        item = items(text)[0]
        self.assertTrue(item["waits_for_resources"])
        self.assertEqual(item["arrival"], "2026-12-28 09:00")

    def test_skill_names_every_marker(self):
        skill = SKILL.read_text(encoding="utf-8")
        for marker in wp.RESOURCE_WAITS:
            self.assertIn(f"`{marker}`", skill)

    def test_pipe_in_brief_keeps_later_columns(self):
        text = wfile("local_a", [(1, "0", "running")], [(1, 1, "t", "2026-12-27 10:00, memory hold", "")],
                     brief="run `a | b` then | more")
        i = items(text)[0]
        self.assertEqual((i["arrival"], i["waits_for_resources"]), ("2026-12-27 10:00", True))

    def test_unreadable_priority_warns_and_ranks_last(self):
        text = wfile("local_a", [(1, "2", "running")], [(1, 1, "typo", "2026-12-27", "P0"), (2, 1, "ok", "2026-12-28", "")])
        found, warnings = wp.queue_items(text, "x", 1)
        self.assertEqual([i["title"] for i in sorted(found, key=wp.start_key)], ["ok", "typo"])
        self.assertIn("queue row 1", warnings[0])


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

    def write_list(self, sessions: list[dict]) -> str:
        lf = self.dir / "list.json"
        lf.write_text(json.dumps(sessions), encoding="utf-8")
        return str(lf)

    def test_duplicate_manager_priority_refused_zero_shared(self):
        self.assertEqual(self.run_main("register", "a", "1")[0], 0)
        code, out = self.run_main("register", "b", "1")
        self.assertEqual(code, 1)
        self.assertIn("held by a", out)
        self.assertEqual(self.run_main("register", "b", "0")[0], 0)
        self.assertEqual(self.run_main("register", "c", "0")[0], 0)
        self.assertEqual(self.run_main("register", "a", "1")[0], 0)  # re-registering keeps its own value

    def test_reregistering_keeps_arrival(self):
        self.run_main("register", "a", "0")
        reg = json.loads((self.dir / "managers.json").read_text(encoding="utf-8"))
        reg["managers"]["a"]["since"] = "2026-01-01 00:00"
        (self.dir / "managers.json").write_text(json.dumps(reg), encoding="utf-8")
        self.run_main("register", "a", "0")
        reg = json.loads((self.dir / "managers.json").read_text(encoding="utf-8"))
        self.assertEqual(reg["managers"]["a"]["since"], "2026-01-01 00:00")

    def test_entry_whose_file_is_gone_holds_nothing_and_unregister(self):
        self.run_main("register", "a", "3")
        (self.dir / "a.md").unlink()
        self.assertEqual(self.run_main("register", "b", "3")[0], 0)
        self.assertEqual(self.run_main("unregister", "a")[0], 0)
        self.assertEqual(self.run_main("unregister", "a")[0], 1)

    def test_unknown_slug_refused(self):
        self.assertEqual(self.run_main("register", "nope", "4")[0], 1)

    def test_corrupt_registry_is_one_line_not_a_traceback(self):
        (self.dir / "managers.json").write_text('{"managers": {"a": {"prio', encoding="utf-8")
        for argv in (("register", "a", "1"), ("managers",), ("order", str(self.dir / "a.md"), "--all")):
            code, out = self.run_main(*argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("unreadable", out)

    def test_bad_entry_is_skipped(self):
        (self.dir / "managers.json").write_text(json.dumps({"managers": {"a": {"priority": 1}, "b": {}}}), encoding="utf-8")
        code, out = self.run_main("managers")
        self.assertEqual((code, [ln.split("\t")[1] for ln in out.splitlines()]), (0, ["a"]))

    def test_held_lock_refuses_then_stale_lock_is_taken(self):
        lock = self.dir / "managers.json.lock"
        lock.write_text("", encoding="utf-8")
        with self.assertRaises(wp.RegistryError):
            with wp._locked(self.dir, timeout=0.3):
                pass
        import os
        os.utime(lock, (0, 0))
        self.assertIsNone(wp.register(self.dir, "a", 1))
        self.assertFalse(lock.exists())

    def test_managers_to_notify(self):
        for slug, p in (("a", "2"), ("b", "1"), ("c", "3")):
            self.run_main("register", slug, p)
        lf = self.write_list([{"sessionId": "local_aaa"}, {"sessionId": "bbb", "isArchived": True}])
        code, out = self.run_main("managers", "--list-file", lf)
        lines = out.splitlines()
        self.assertEqual(code, 0)
        self.assertTrue(lines[0].startswith("skip b:") and "archived" in lines[0])
        self.assertTrue(lines[1].startswith("2\ta\tlocal_aaa"))
        self.assertTrue(lines[2].startswith("3\tc\tlocal_ccc") and "message it anyway" in lines[2])
        code, out = self.run_main("managers")
        self.assertEqual([ln.split("\t")[1] for ln in out.splitlines()], ["b", "a", "c"])

    def test_order_all_merges_open_managers_and_ranks_unregistered_last(self):
        self.run_main("register", "a", "2")
        self.run_main("register", "b", "1")
        self.run_main("register", "c", "3")
        (self.dir / "a.md").write_text(wfile("local_aaa", [(1, "1", "running")],
                                             [(1, 1, "a item → export", "2026-12-27 08:00", "")]), encoding="utf-8")
        (self.dir / "b.md").write_text(wfile("local_bbb", [(1, "1", "running")],
                                             [(1, 1, "b item", "2026-12-27 09:00, 5 working", "")]), encoding="utf-8")
        (self.dir / "c.md").write_text(wfile("local_ccc", [(1, "1", "running")],
                                             [(1, 1, "c item", "2026-12-27 07:00, memory hold", "")]), encoding="utf-8")
        code, out = self.run_main("order", str(self.dir / "a.md"), "--all")
        lines = out.splitlines()
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 3)
        self.assertIn("b queue row 1 · b item", lines[0])
        self.assertTrue(lines[0].endswith("waits for resources"))
        self.assertIn("a queue row 1 · a item → export", lines[1])
        lf = self.write_list([{"sessionId": "local_aaa"}, {"sessionId": "local_bbb"},
                              {"sessionId": "local_ccc", "isArchived": True}])
        code, out = self.run_main("order", str(self.dir / "a.md"), "--all", "--list-file", lf)
        self.assertNotIn("c item", out)
        self.run_main("unregister", "a")
        code, out = self.run_main("order", str(self.dir / "a.md"), "--all", "--list-file", lf)
        self.assertIn("a (unregistered) queue row 1", out.splitlines()[-1])
        self.assertEqual(len(self.run_main("order", str(self.dir / "a.md"))[1].splitlines()), 1)

    def test_missing_file_exits_2(self):
        self.assertEqual(self.run_main("order", str(self.dir / "zz.md"))[0], 2)
        self.assertEqual(self.run_main("check", str(self.dir / "zz.md"))[0], 2)

    def test_non_cp1252_title_prints(self):
        (self.dir / "a.md").write_text(wfile("local_aaa", [(1, "1", "running")],
                                             [(1, 1, "Chart → export 🚀", "2026-12-27", "")]), encoding="utf-8")
        buf = io.BytesIO()
        stream = io.TextIOWrapper(buf, encoding="cp1252")
        real, sys.stdout = sys.stdout, stream
        try:
            code = wp.main(["--dir", str(self.dir), "order", str(self.dir / "a.md")])
            stream.flush()
        finally:
            sys.stdout = real
        self.assertEqual(code, 0)
        self.assertIn("Chart → export 🚀".encode("utf-8"), buf.getvalue())


if __name__ == "__main__":
    unittest.main()
