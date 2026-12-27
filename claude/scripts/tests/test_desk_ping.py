#!/usr/bin/env python3
"""Tests for desk-ping.py, the come-back-to-your-desk pinger (dev-env#1752).

Required when changing `desk-ping.py`, `signoff-queue.py`'s `read_records`, `run_agents`, `AgentsError`
or `WAITING_DIR`, or the record format `waiting-session-record.py` writes.
Run: `py -3 claude/scripts/tests/test_desk_ping.py`

The clock, idle reader, toaster, pusher, poster and `claude agents` are injected, so no toast is
shown, no HTTP call is made and no time passes. A live check (`desk-ping.py --test`) is manual.
"""
import contextlib
import importlib.util
import io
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
        orig = dp._notify.idle_seconds
        dp._notify.idle_seconds = lambda: None  # GetLastInputInfo failed; never the real desk's idle time
        try:
            self.tick(at(9), None)
        finally:
            dp._notify.idle_seconds = orig
        self.assertEqual((len(self.toasts), len(self.pushes)), (1, 0))

    def test_back_at_desk_stops_the_phone(self):
        start = at(9)
        self.run_minutes(start, 10, AWAY)
        before = len(self.pushes)
        for m in range(11, 30):
            self.tick(start + 60 * m, AT_DESK)
        self.assertEqual(len(self.pushes), before)


class EveryChannel(Base):
    """A wait on a message typed in the desktop app pings toast and phone together (dev-env#1808)."""
    WAIT = [{"id": "x:w", "reason": "r", "url": "", "session": "", "all": True}]

    def run_all(self, start, minutes, idle):
        for m in range(minutes + 1):
            self.tick(start + 60 * m, idle, waits=self.WAIT)

    def test_at_desk_still_pings_the_phone_with_each_toast(self):
        start = at(9)
        self.run_all(start, 45, AT_DESK)
        self.assertEqual([round((t - start) / 60) for t in self.pushes], [0, 5, 10, 15, 20, 25, 30, 45])
        self.assertEqual(self.toasts, self.pushes)

    def test_unknown_idle_still_pings_the_phone(self):
        self.tick(at(9), None, waits=self.WAIT)
        self.assertEqual((len(self.toasts), len(self.pushes)), (1, 1))

    def test_quiet_hours_still_hold(self):
        self.run_all(at(22), 60, AT_DESK)
        self.run_all(at(3), 60, AWAY)
        self.assertEqual((self.toasts, self.pushes), ([], []))

    def test_start_flag_is_recorded_and_read_back(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = dp.start("k", "Type a message in the desktop app", "", True, now=at(9), idle=AT_DESK,
                            cfg=CFG, toaster=lambda w: self.toasts.append(1) or True,
                            pusher=lambda c, w: self.pushes.append(1) or True, clearer=self.cleared.append)
        self.assertEqual(code, 0)
        self.assertIn("toast and phone push sent", out.getvalue())
        self.assertEqual([w["all"] for w in dp.declared_waits()], [True])
        self.assertEqual((len(self.toasts), len(self.pushes)), (1, 1))

    def test_a_wait_without_the_flag_stays_desk_aware(self):
        dp.start("k", "UAC prompt", "", now=at(9), idle=AT_DESK, cfg=CFG,
                 toaster=lambda w: True, pusher=lambda c, w: self.pushes.append(1) or True,
                 clearer=self.cleared.append)
        self.assertEqual([w["all"] for w in dp.declared_waits()], [False])
        self.assertEqual(self.pushes, [])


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

    def seed(self, **st):
        dp.state_dir().mkdir(parents=True, exist_ok=True)
        dp._write_json(dp.state_dir() / "state.json", {"x:w": st})

    def test_cap_after_4_hours(self):
        start = at(11)
        self.seed(awake=dp.CAP - 20 * 60, last_tick=start - 60, last_phone=start - 15 * 60)
        self.run_minutes(start, 40, AWAY)  # 20 minutes left before the cap, then 20 past it
        self.assertEqual([round((t - start) / 60) for t in self.pushes], [0, 15])
        self.assertGreater(dp._read_state()["x:w"]["awake"], dp.CAP)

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

    def test_state_is_saved_before_sending(self):
        def killed(w):  # Task Scheduler stops the tick while the toast is showing
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            dp.tick(now=at(9), idle=AWAY, waits=[{"id": "x:w", "reason": "r", "url": "", "session": ""}],
                    cfg=CFG, toaster=killed, pusher=lambda c, w: True, clearer=lambda i: None)
        self.tick(at(9, 1), AWAY)
        self.assertEqual(self.pushes, [])  # the next tick doesn't send it again

    def test_unstopped_declared_wait_is_deleted_a_day_after_its_cap(self):
        dp.waits_dir().mkdir(parents=True)
        (dp.waits_dir() / "w.json").write_text(json.dumps({"reason": "r"}), encoding="utf-8")
        start = at(11)
        self.seed(awake=dp.CAP - 60, last_tick=start - 60)
        self.run_minutes(start, 3, AWAY)  # reaches the cap
        self.tick(start + 3600, AWAY)
        self.assertTrue((dp.waits_dir() / "w.json").exists())
        orig = dp.remove_wait
        dp.remove_wait = lambda key: False  # Windows refused the delete (the file is open elsewhere)
        try:
            self.tick(start + dp.CLEANUP_AFTER + 600, AWAY)
        finally:
            dp.remove_wait = orig
        self.assertIn("capped_at", dp._read_state()["x:w"])  # kept, so it stays capped and silent
        self.tick(start + dp.CLEANUP_AFTER + 1200, AWAY)
        self.assertFalse((dp.waits_dir() / "w.json").exists())
        self.assertIn("x:w", self.cleared)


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

    def test_ntfy_setup_refuses_a_file_it_cannot_parse(self):
        dp.config_path().write_text("{not json", encoding="utf-8")
        self.assertEqual(dp.ntfy_setup(), 1)
        self.assertEqual(dp.config_path().read_text(encoding="utf-8"), "{not json")

    def test_status_masks_the_topic(self):
        dp.config_path().write_text(json.dumps({"ntfy": {"topic": "desk-SECRETSECRETSECRET"}}), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            dp.status()
            dp.ntfy_setup()  # already set up: prints the topic too
        self.assertNotIn("SECRETSECRETSECRET", out.getvalue())
        self.assertIn("desk-...RET", out.getvalue())

    def test_bad_config_is_logged_once(self):
        dp.config_path().write_text(json.dumps({"ntfy": {"topic": "a/b"}}), encoding="utf-8")
        for _ in range(3):
            dp.ntfy_config()
        log = (dp.state_dir() / "desk-ping.log").read_text(encoding="utf-8")
        self.assertEqual(log.count("phone pushes are off"), 1)

    def test_unreadable_config_is_logged(self):
        dp.config_path().write_text("{not json", encoding="utf-8")
        self.assertIsNone(dp.ntfy_config())
        log = (dp.state_dir() / "desk-ping.log").read_text(encoding="utf-8")
        self.assertIn("isn't a readable JSON object", log)


class Waits(Base):
    def start(self, key, now, idle=AWAY):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = dp.start(key, "UAC prompt", "", now=now, idle=idle, cfg=CFG,
                            toaster=lambda w: self.toasts.append(now) or True,
                            pusher=lambda c, w: self.pushes.append(now) or True)
        return code, out.getvalue()

    def test_start_records_and_pings_and_stop_removes_and_clears(self):
        code, out = self.start("k", at(9))
        self.assertEqual(code, 0)
        self.assertIn("started: toast and phone push sent", out)
        self.assertEqual([w["id"] for w in dp.declared_waits()], ["x:k"])
        self.assertEqual((len(self.toasts), len(self.pushes)), (1, 1))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(dp.stop("k", clearer=self.cleared.append), 0)
        self.assertEqual(dp.declared_waits(), [])
        self.assertEqual(self.cleared, ["x:k"])
        self.assertNotIn("x:k", dp._read_state())

    def test_start_on_a_capped_key_pings_again(self):
        self.start("k", at(7))
        state = dp._read_state()
        state["x:k"]["awake"] = dp.CAP + 60  # an earlier step under this key hit the cap
        dp._write_json(dp.state_dir() / "state.json", state)
        self.pushes.clear()
        code, out = self.start("k", at(12))
        self.assertIn("updated (it was already open): toast and phone push sent", out)
        self.assertEqual(len(self.pushes), 1)

    def test_a_held_lock_makes_stop_wait_then_say_so(self):
        self.start("k", at(9))
        orig = dp.LOCK_WAIT
        dp.LOCK_WAIT = 0.3
        try:
            with dp.state_lock():  # another process mid-write (a second handle, as across processes)
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(dp.stop("k", clearer=self.cleared.append), 1)
                self.assertIn("couldn't stop 'k'", out.getvalue())
                self.assertEqual([w["id"] for w in dp.declared_waits()], ["x:k"])  # nothing half-done
        finally:
            dp.LOCK_WAIT = orig
        with contextlib.redirect_stdout(io.StringIO()):  # released: it works
            self.assertEqual(dp.stop("k", clearer=self.cleared.append), 0)

    def test_a_stop_while_agents_runs_is_not_undone(self):
        self.start("k", at(9))

        def slow_questions(now, known=(), queue=None):  # `claude agents` is running...
            with contextlib.redirect_stdout(io.StringIO()):
                dp.stop("k", clearer=self.cleared.append)  # ...when the session stops the wait
            return [], set()
        orig = dp.stale_questions
        dp.stale_questions = slow_questions
        try:
            self.pushes.clear()
            dp.tick(now=at(9, 10), idle=AWAY, cfg=CFG, toaster=lambda w: True,
                    pusher=lambda c, w: self.pushes.append(w["id"]), clearer=self.cleared.append)
        finally:
            dp.stale_questions = orig
        self.assertEqual(self.pushes, [])
        self.assertNotIn("x:k", dp._read_state())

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
        waits, keep = dp.stale_questions(now, queue=q)
        self.assertEqual(keep, set())
        self.assertEqual([w["id"] for w in waits], ["q:local_a"])
        self.assertIn("Fix it", waits[0]["reason"])
        self.assertEqual(waits[0]["session"], "local_a")

    def test_phone_text_leaves_out_the_question(self):
        now = at(9)
        q = FakeQueue([record("a", now - 1000)], [{"sessionId": "a", "status": "waiting", "name": "Fix it"}])
        wait = dp.stale_questions(now, queue=q)[0][0]
        sent = []
        dp.push(CFG, wait, post=lambda url, body: sent.append(json.loads(body)) or (200, "{}"))
        self.assertNotIn("Which one?", sent[0]["message"])
        self.assertNotIn("Fix it", sent[0]["message"])
        self.assertIn("16 minutes", sent[0]["message"])

    def test_no_old_record_skips_claude_agents(self):
        now = at(9)
        q = FakeQueue([record("a", now - 10)], AssertionError("must not run"))
        self.assertEqual(dp.stale_questions(now, queue=q), ([], set()))

    def test_agents_failure_keeps_only_questions_already_confirmed(self):
        now = at(9)
        q = FakeQueue([record("a", now - 1000), record("b", now - 1000)], FakeQueue.AgentsError("no claude"))
        waits, keep = dp.stale_questions(now, known={"q:local_a", "q:local_gone"}, queue=q)
        self.assertEqual([w["id"] for w in waits], ["q:local_a"])
        self.assertNotIn("q:local_gone", keep)  # its record is gone: answered, so its state goes
        dp.stale_questions(now, known=set(), queue=q)  # a second failing tick logs nothing more
        log = (dp.state_dir() / "desk-ping.log").read_text(encoding="utf-8")
        self.assertEqual(log.count("could not check"), 1)

    def test_incomplete_read_keeps_question_state(self):
        qwait = {"id": "q:local_a", "reason": "r", "url": "", "session": "local_a"}
        orig = dp.stale_questions
        try:
            dp.stale_questions = lambda now, known=(), queue=None: ([qwait], set())
            dp.tick(now=at(9), idle=AWAY, cfg=CFG, toaster=lambda w: True, pusher=lambda c, w: True,
                    clearer=self.cleared.append)
            dp.stale_questions = lambda now, known=(), queue=None: ([], {"q:local_a"})  # unsettled
            dp.tick(now=at(9, 1), idle=AWAY, cfg=CFG, toaster=lambda w: True, pusher=lambda c, w: True,
                    clearer=self.cleared.append)
            self.assertIn("q:local_a", dp._read_state())  # not reset, so its cap still counts
            self.assertEqual(self.cleared, [])
            dp.stale_questions = lambda now, known=(), queue=None: ([], set())  # answered
            dp.tick(now=at(9, 2), idle=AWAY, cfg=CFG, toaster=lambda w: True, pusher=lambda c, w: True,
                    clearer=self.cleared.append)
            self.assertEqual(self.cleared, ["q:local_a"])
        finally:
            dp.stale_questions = orig

    def test_real_signoff_queue_has_the_interface_used(self):
        q = dp.signoff_queue()
        self.assertTrue(issubclass(q.AgentsError, Exception))
        self.assertTrue(callable(q.run_agents))
        self.assertIsInstance(q.WAITING_DIR, str)
        empty = os.path.join(self.tmp.name, "no-records")
        self.assertEqual(q.read_records(empty), ([], 0))


if __name__ == "__main__":
    unittest.main()
