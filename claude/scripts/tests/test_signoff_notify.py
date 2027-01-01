#!/usr/bin/env python3
"""Tests for signoff-notify.py, the design sign-off reminder (dev-env#1459, ADR-170).

Required when changing `signoff-notify.py`, or `_toast.py`.
Run: `py -3 claude/scripts/tests/test_signoff_notify.py`

The toaster, idle reader, sleep and clock are injected, and `_toast.show`/`remove` are replaced,
so no toast is shown and no time passes.
A live check (`py -3 claude/scripts/signoff-notify.py --url <PR URL> --once`) is a manual step.
"""
import importlib.util
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, SCRIPTS)

_spec = importlib.util.spec_from_file_location("signoff_notify", os.path.join(SCRIPTS, "signoff-notify.py"))
sn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sn)

URL = "https://github.com/o/r/pull/7"
READOUT = "https://github.com/O/R/pull/7#issuecomment-123"


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


class Watch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ[sn.DIR_OVERRIDE_ENV] = self.tmp.name
        self.clock = Clock()
        self.toasts = []

    def tearDown(self):
        os.environ.pop(sn.DIR_OVERRIDE_ENV, None)
        self.tmp.cleanup()

    def toaster(self, title, url):
        self.toasts.append(self.clock.t)
        return True

    def run_watch(self, idle, **kw):
        return sn.watch(URL, "t", toaster=self.toaster, idle=idle, sleep=self.clock.sleep,
                        clock=self.clock.now, interval=120, max_minutes=10, **kw)

    def test_once_shows_one(self):
        self.assertEqual(self.run_watch(lambda: 0, once=True), 1)

    def test_repeats_every_interval_while_active(self):
        # 10 minutes, active throughout: the first toast at 0, then one at each of 2, 4, 6, 8, 10.
        self.assertEqual(self.run_watch(lambda: 1.0), 6)
        gaps = [b - a for a, b in zip(self.toasts, self.toasts[1:])]
        self.assertTrue(all(g >= 120 for g in gaps), gaps)

    def test_no_repeat_while_away(self):
        self.assertEqual(self.run_watch(lambda: 600.0), 1)

    def test_no_repeat_when_idle_unknown(self):
        self.assertEqual(self.run_watch(lambda: None), 1)

    def test_stop_file_ends_the_loop(self):
        # The user answers right after the second reminder: no third one.
        def toaster(title, url):
            self.toasts.append(self.clock.t)
            if len(self.toasts) == 2:
                sn.stop_dir().mkdir(parents=True, exist_ok=True)
                sn.stop_file(URL).write_text("stop", encoding="utf-8")
            return True
        cleared = []
        shown = sn.watch(URL, "t", toaster=toaster, idle=lambda: 1.0, sleep=self.clock.sleep,
                         clock=self.clock.now, interval=120, max_minutes=10, clearer=cleared.append)
        self.assertEqual(shown, 2)
        self.assertLess(self.clock.t, 130)
        # A reminder shown while --stop was clearing the last one is cleared on the way out.
        self.assertEqual(cleared, [URL])

    def test_stop_cli_writes_the_file_and_clears_the_toast(self):
        removed = []
        orig = sn._toast.remove
        sn._toast.remove = lambda tag, group, runner=None: removed.append((tag, group)) or (True, "")
        try:
            self.assertEqual(sn.main(["--stop", URL]), 0)
        finally:
            sn._toast.remove = orig
        self.assertTrue(sn.stop_file(URL).exists())
        if sys.platform == "win32":
            self.assertEqual(removed, [(sn.tag_for(URL), sn.GROUP)])

    def test_delay_holds_the_first_toast(self):
        # dev-env#1854: the manager starts the watcher just before its dialog; the first toast
        # must come after the delay, not at once.
        shown = self.run_watch(lambda: 600.0, delay=10)
        self.assertEqual(shown, 1)
        self.assertGreaterEqual(self.toasts[0], 10)

    def test_stop_inside_the_delay_shows_nothing(self):
        # The owner answered the manager's dialog before the delay ran out.
        def sleep(s):
            self.clock.sleep(s)
            sn.stop_dir().mkdir(parents=True, exist_ok=True)
            sn.stop_file(URL).write_text("stop", encoding="utf-8")
        shown = sn.watch(URL, "t", toaster=self.toaster, idle=lambda: 1.0, sleep=sleep,
                         clock=self.clock.now, interval=120, max_minutes=10, delay=10)
        self.assertEqual((shown, self.toasts), (0, []))

    def test_coordinated_run_shows_no_toast(self):
        # dev-env#1854: a session with a coordinator leaves the notification to it. Force the
        # Windows path so this fails on any OS if the coordinator flag stops short-circuiting.
        calls, logged = [], []
        orig = (sn.sys.platform, sn.watch, sn._toast.show, sn.log)
        sn.sys.platform = "win32"
        sn.watch = lambda *a, **k: calls.append("watch") or 1
        sn._toast.show = lambda *a, **k: calls.append("show") or (True, "")
        sn.log = logged.append
        try:
            rc = sn.main(["--url", READOUT, "--title", "o/r#7: t", "--coordinator", "local_abc"])
        finally:
            sn.sys.platform, sn.watch, sn._toast.show, sn.log = orig
        self.assertEqual((rc, calls), (0, []))
        self.assertIn("coordinated by local_abc", logged[0])

    def test_uncoordinated_run_still_notifies(self):
        # Today's behaviour for a session with no coordinator, and the delay reaches watch().
        seen = []
        orig = (sn.sys.platform, sn.watch)
        sn.sys.platform = "win32"
        sn.watch = lambda url, title, **k: seen.append(k) or 1
        try:
            self.assertEqual(sn.main(["--url", READOUT, "--delay", "10"]), 0)
        finally:
            sn.sys.platform, sn.watch = orig
        self.assertEqual(seen, [{"once": False, "delay": 10.0}])

    def test_stop_with_the_pr_url_stops_a_readout_watcher(self):
        # The skill starts with the readout URL; stopping with the PR URL must still match.
        self.assertEqual(sn.stop_file(READOUT), sn.stop_file(URL))
        self.assertEqual(sn.tag_for(READOUT), sn.tag_for(URL))
        self.assertNotEqual(sn.tag_for(URL), sn.tag_for("https://github.com/o/r/pull/8"))


class Toast(unittest.TestCase):
    def test_click_opens_claude_and_github_is_a_button(self):
        xml = sn.toast_for("o/r#7: t", URL, environ={})
        self.assertIn('launch="claude:"', xml)
        self.assertIn(f'content="Read on GitHub" activationType="protocol" arguments="{URL}"', xml)
        self.assertIn('content="Open Claude"', xml)
        self.assertIn('scenario="reminder"', xml)

    def test_click_and_open_claude_go_to_the_asking_session(self):
        # dev-env#1492: the desktop app opens one session from claude://code/continue?session=<id>.
        sid = "local_905d52ee-f000-40cb-afe6-9a0b66654625"
        target = f"claude://code/continue?session={sid}"
        xml = sn.toast_for("o/r#7: t", URL, environ={sn.SESSION_ENV: sid})
        self.assertIn(f'launch="{target}"', xml)
        self.assertIn(f'content="Open Claude" activationType="protocol" arguments="{target}"', xml)
        self.assertNotIn('"claude:"', xml)

    def test_an_id_the_app_would_refuse_falls_back_to_the_app(self):
        # A CLI session's UUID, a cloud id, or anything outside the app's own pattern.
        for sid in ("86aa3361-809f-440e-b349-14312c90a2e7", "session_abc", "local_", "local_a&b",
                    "local_" + "a" * 65, ""):
            self.assertEqual(sn.session_uri({sn.SESSION_ENV: sid}), sn.CLAUDE_URI, sid)
        self.assertEqual(sn.session_uri({}), sn.CLAUDE_URI)

    def test_repeats_share_one_tag_so_they_replace_each_other(self):
        shown = []
        orig = sn._toast.show
        sn._toast.show = lambda xml, tag="", group="", runner=None: shown.append((tag, group)) or (True, "")
        try:
            sn.default_toaster("t", READOUT)
            sn.default_toaster("t", READOUT)
        finally:
            sn._toast.show = orig
        self.assertEqual(shown, [(sn.tag_for(URL), sn.GROUP)] * 2)
        self.assertLessEqual(len(sn.tag_for(URL)), 64)

    def test_held_toast_is_logged_as_held_not_failed(self):
        logged = []
        orig_show, orig_log = sn._toast.show, sn.log
        sn.log = logged.append
        try:
            sn._toast.show = lambda xml, tag="", group="", runner=None: (False, "held: Remote Desktop window in front (mstsc.exe)")
            self.assertFalse(sn.default_toaster("t", URL))
            sn._toast.show = lambda xml, tag="", group="", runner=None: (False, "boom")
            sn.default_toaster("t", URL)
        finally:
            sn._toast.show, sn.log = orig_show, orig_log
        self.assertIn("held: Remote Desktop", logged[0])
        self.assertNotIn("failed", logged[0])
        self.assertIn("toast failed", logged[1])


if __name__ == "__main__":
    unittest.main(verbosity=1)
