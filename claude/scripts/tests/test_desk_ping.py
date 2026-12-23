#!/usr/bin/env python3
"""Tests for desk-ping.py, the come-back-to-your-desk pinger (dev-env#1752).

Required when changing `desk-ping.py`, or the record format `waiting-session-record.py` writes.
Run: `py -3 claude/scripts/tests/test_desk_ping.py`

The clock, idle reader, toaster, pusher, poster and `claude agents` are injected, so no toast is
shown, no HTTP call is made and no time passes. A live check (`desk-ping.py --test`) is manual.
"""
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, SCRIPTS)

_spec = importlib.util.spec_from_file_location("desk_ping", os.path.join(SCRIPTS, "desk-ping.py"))
dp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dp)

CFG = {"server": "https://ntfy.example", "topic": "desk-test"}
AWAY, AT_DESK = 600.0, 10.0


def at(hour, minute=0):
    """A local timestamp on a fixed day."""
    return time.mktime((2026, 12, 23, hour, minute, 0, 0, 0, -1))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ[dp.DIR_ENV] = os.path.join(self.tmp.name, "state")
        os.environ[dp.CONFIG_ENV] = os.path.join(self.tmp.name, "desk-ping.json")
        self.toasts, self.pushes, self.cleared = [], [], []

    def tearDown(self):
        os.environ.pop(dp.DIR_ENV, None)
        os.environ.pop(dp.CONFIG_ENV, None)
        self.tmp.cleanup()

    def tick(self, now, idle, waits=None, cfg=CFG, prune=True):
        waits = waits if waits is not None else [{"id": "x:w", "reason": "r", "url": "", "session": ""}]
        return dp.tick(now=now, idle=idle, waits=waits, cfg=cfg, prune=prune,
                       toaster=lambda w: self.toasts.append(now) or True,
                       pusher=lambda c, w: self.pushes.append(now) or True,
                       clearer=self.cleared.append)

    def run_minutes(self, start, minutes, idle):
        for m in range(minutes + 1):
            self.tick(start + 60 * m, idle)


class Cadence(Base):
    def test_away_pings_phone_every_5_then_15_minutes(self):
        start = at(9)
        self.run_minutes(start, 90, AWAY)
        offsets = [round((t - start) / 60) for t in self.pushes]
        # 5-minute gaps while under 30 minutes of pinging time, then 15.
        self.assertEqual(offsets[:7], [0, 5, 10, 15, 20, 25, 30])
        self.assertEqual(offsets[7:], [45, 60, 75, 90])
        self.assertEqual(self.toasts, self.pushes)  # a toast with each push, waiting on screen

    def test_at_desk_toasts_every_2_minutes_and_never_the_phone(self):
        start = at(9)
        self.run_minutes(start, 10, AT_DESK)
        self.assertEqual([round((t - start) / 60) for t in self.toasts], [0, 2, 4, 6, 8, 10])
        self.assertEqual(self.pushes, [])

    def test_unknown_idle_counts_as_at_desk(self):
        self.tick(at(9), None)
        self.assertEqual((len(self.toasts), len(self.pushes)), (1, 0))

    def test_back_at_desk_stops_the_phone(self):
        start = at(9)
        self.run_minutes(start, 10, AWAY)
        before = len(self.pushes)
        for m in range(11, 30):
            self.tick(start + 60 * m, AT_DESK)
        self.assertEqual(len(self.pushes), before)


class QuietAndCap(Base):
    def test_nothing_from_22_to_06(self):
        self.run_minutes(at(22), 60, AWAY)
        self.run_minutes(at(3), 60, AWAY)
        self.assertEqual((self.toasts, self.pushes), ([], []))

    def test_quiet_hours_do_not_count_toward_the_cap(self):
        self.run_minutes(at(21, 50), 9, AWAY)          # 21:50-21:59, pinging
        for m in range(0, 8 * 60, 10):                  # 22:00-05:50, quiet
            self.tick(at(22) + 60 * m, AWAY)
        self.pushes.clear()
        self.tick(at(6) + 86400, AWAY)                  # 06:00 the next morning
        self.assertEqual(len(self.pushes), 1)           # resumes, the wait not expired
        state = json.loads((dp.state_dir() / "state.json").read_text(encoding="utf-8"))
        self.assertLess(state["x:w"]["awake"], 20 * 60)  # only the evening's minutes counted

    def test_cap_after_4_hours(self):
        start = at(7)
        self.run_minutes(start, 4 * 60 + 30, AWAY)
        self.assertTrue(self.pushes)
        self.assertLessEqual(max(self.pushes) - start, dp.CAP + 60)
        self.assertGreater(max(self.pushes) - start, dp.CAP - 16 * 60)

    def test_resolved_wait_is_cleared_and_dropped(self):
        self.tick(at(9), AWAY)
        self.tick(at(9, 1), AWAY, waits=[])
        self.assertEqual(self.cleared, ["x:w"])
        state = json.loads((dp.state_dir() / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state, {})

    def test_without_prune_other_waits_keep_their_state(self):
        self.tick(at(9), AWAY)
        self.tick(at(9, 1), AWAY, waits=[{"id": "x:other", "reason": "r", "url": "", "session": ""}],
                  prune=False)
        self.assertEqual(self.cleared, [])


class Phone(Base):
    def test_no_config_no_http(self):
        def boom(*a):
            raise AssertionError("no HTTP call expected")
        dp.tick(now=at(9), idle=AWAY, waits=[{"id": "x:w", "reason": "r", "url": "", "session": ""}],
                cfg=None, toaster=lambda w: True, pusher=boom, clearer=lambda i: None)
        self.assertIsNone(dp.ntfy_config())

    def test_push_failure_is_logged_not_raised(self):
        def raises(*a):
            raise OSError("down")
        self.assertFalse(dp.push(CFG, {"id": "x:w", "reason": "r", "url": ""}, post=raises))
        self.assertIn("ntfy push failed", (dp.state_dir() / "desk-ping.log").read_text(encoding="utf-8"))

    def test_push_payload(self):
        sent = []
        ok = dp.push(CFG, {"id": "x:w", "reason": "UAC prompt", "url": "https://github.com/o/r/pull/1"},
                     post=lambda url, body: sent.append((url, json.loads(body))) or (200, "{}"))
        self.assertTrue(ok)
        url, body = sent[0]
        self.assertEqual(url, CFG["server"])
        self.assertEqual(body["topic"], "desk-test")
        self.assertIn("UAC prompt", body["message"])
        self.assertEqual(body["click"], "https://github.com/o/r/pull/1")

    def test_config_rejects_http_and_bad_topic(self):
        path = dp.config_path()
        path.write_text(json.dumps({"ntfy": {"server": "http://x", "topic": "t"}}), encoding="utf-8")
        self.assertIsNone(dp.ntfy_config())
        path.write_text(json.dumps({"ntfy": {"topic": "a/b"}}), encoding="utf-8")
        self.assertIsNone(dp.ntfy_config())
        path.write_text(json.dumps({"ntfy": {"topic": "desk-ok"}}), encoding="utf-8")
        self.assertEqual(dp.ntfy_config(), {"server": dp.NTFY_SERVER, "topic": "desk-ok"})

    def test_ntfy_setup_writes_a_secret_topic_and_keeps_other_keys(self):
        dp.config_path().write_text(json.dumps({"keep": 1}), encoding="utf-8")
        self.assertEqual(dp.ntfy_setup(), 0)
        data = json.loads(dp.config_path().read_text(encoding="utf-8"))
        self.assertEqual(data["keep"], 1)
        self.assertRegex(data["ntfy"]["topic"], r"^desk-[A-Za-z0-9_]{16,}$")
        self.assertTrue(dp.config_path().with_suffix(".json.bak").exists())


class Waits(Base):
    def test_start_and_stop(self):
        dp.waits_dir().mkdir(parents=True)
        (dp.waits_dir() / "k.json").write_text(json.dumps({"reason": "UAC", "url": ""}), encoding="utf-8")
        self.assertEqual([w["id"] for w in dp.declared_waits()], ["x:k"])
        orig = dp.clear
        dp.clear = lambda i: None
        try:
            dp.stop("k")
        finally:
            dp.clear = orig
        self.assertEqual(dp.declared_waits(), [])

    def test_bad_key_refused(self):
        self.assertEqual(dp.start("../x", "r", ""), 2)

    def test_stop_unknown_key_fails(self):
        self.assertEqual(dp.stop("never"), 1)


class FakeQueue:
    WAITING_DIR = "unused"

    class AgentsError(RuntimeError):
        pass

    def __init__(self, records, agents):
        self.records, self.agents = records, agents

    def read_records(self, folder):
        return self.records, 0

    def run_agents(self):
        if isinstance(self.agents, Exception):
            raise self.agents
        return self.agents


def record(sid, asked):
    return {"sessionId": sid, "id": "local_" + sid, "cwd": "C:/Git/repo", "askedAt": asked,
            "questions": [{"question": "Which one?", "header": "", "multiSelect": False, "options": []}]}


class StaleQuestions(Base):
    def test_only_old_and_still_waiting(self):
        now = at(9)
        q = FakeQueue([record("a", now - 1000), record("b", now - 100), record("c", now - 2000)],
                      [{"sessionId": "a", "status": "waiting", "name": "Fix it"},
                       {"sessionId": "c", "status": "working"}])
        waits = dp.stale_questions(now, queue=q)
        self.assertEqual([w["id"] for w in waits], ["q:local_a"])
        self.assertIn("Fix it", waits[0]["reason"])
        self.assertEqual(waits[0]["session"], "local_a")

    def test_no_old_record_skips_claude_agents(self):
        now = at(9)
        q = FakeQueue([record("a", now - 10)], AssertionError("must not run"))
        self.assertEqual(dp.stale_questions(now, queue=q), [])

    def test_agents_failure_keeps_old_records(self):
        now = at(9)
        q = FakeQueue([record("a", now - 1000)], FakeQueue.AgentsError("no claude"))
        self.assertEqual([w["id"] for w in dp.stale_questions(now, queue=q)], ["q:local_a"])


if __name__ == "__main__":
    unittest.main()
