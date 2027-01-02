#!/usr/bin/env python3
"""Tests for signoff-notify.py, the design sign-off reminder (dev-env#1459, ADR-170).

Required when changing `signoff-notify.py`, `_toast.py`, or the signoff-approve scheme in `register-deploy-approval-notifier.ps1`.
Run: `py -3 claude/scripts/tests/test_signoff_notify.py`

The toaster, idle reader, sleep and clock are injected, and `_toast.show`/`remove` are replaced,
so no toast is shown and no time passes. The Approve merge button (dev-env#1863) runs against a
FakeGh that answers signoff-queue.py's reads and records every write, and a fake ntfy fetch.
A live check (`py -3 claude/scripts/signoff-notify.py --test-toast --url <readout URL>`, then
press Approve merge and see "Merge not approved") is a manual step.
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
        # With no readout to approve (prepare finds none), the plain toaster runs and no phone
        # replies are read (dev-env#1863).
        seen = []
        orig = (sn.sys.platform, sn.watch, sn.prepare)
        sn.sys.platform = "win32"
        sn.watch = lambda url, title, **k: seen.append(k) or 1
        sn.prepare = lambda url, gh=None: None
        try:
            self.assertEqual(sn.main(["--url", READOUT, "--delay", "10"]), 0)
        finally:
            sn.sys.platform, sn.watch, sn.prepare = orig
        self.assertEqual(seen, [{"toaster": sn.default_toaster, "once": False, "delay": 10.0, "replies": None}])

    def test_once_never_records_an_approve_button(self):
        # --once is the notice for a merged PR: no merge is left to approve, so no read of GitHub.
        # A record a past watcher left behind is spent, so the notice can't show a stale button.
        calls = []
        self.assertTrue(sn.save_record(READOUT, {"nonce": "left-behind"}))
        orig = (sn.sys.platform, sn.watch, sn.prepare)
        sn.sys.platform = "win32"
        sn.watch = lambda url, title, **k: 1
        sn.prepare = lambda url, gh=None: calls.append(url)
        try:
            self.assertEqual(sn.main(["--url", READOUT, "--once"]), 0)
        finally:
            sn.sys.platform, sn.watch, sn.prepare = orig
        self.assertEqual(calls, [])
        self.assertIsNone(sn.load_record(READOUT))

    def test_replies_are_read_on_their_own_cadence_and_an_approval_ends_the_watch(self):
        reads = []

        def replies():
            reads.append(self.clock.t)
            if len(reads) == 2:  # The second read finds a tap that approves: approve() writes the stop file.
                sn.stop_dir().mkdir(parents=True, exist_ok=True)
                sn.stop_file(URL).write_text("stop", encoding="utf-8")
        cleared = []
        sn.watch(URL, "t", toaster=self.toaster, idle=lambda: 600.0, sleep=self.clock.sleep,
                 clock=self.clock.now, interval=120, max_minutes=10, clearer=cleared.append,
                 replies=replies, reply_poll=30)
        self.assertEqual(reads, [30, 60])
        self.assertEqual(cleared, [URL])

    def test_a_crashing_reply_reader_never_stops_the_reminders(self):
        def replies():
            raise RuntimeError("boom")
        shown = sn.watch(URL, "t", toaster=self.toaster, idle=lambda: 1.0, sleep=self.clock.sleep,
                         clock=self.clock.now, interval=120, max_minutes=10, replies=replies)
        self.assertEqual(shown, 6)
        self.assertIn("reading phone replies crashed", (sn.stop_dir() / "notify.log").read_text(encoding="utf-8"))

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


# --- The Approve merge button (dev-env#1863) ---------------------------------------------------

import json  # noqa: E402

import _signoff_gate  # noqa: E402 -- the module pre-merge-findings-gate.py decides sign-off with

HEAD = "abcdef1" + "0" * 33
NEW_HEAD = "1234567" + "0" * 33
COMMENT_ID = 555
READOUT_URL = f"https://github.com/o/r/pull/7#issuecomment-{COMMENT_ID}"
PR_BODY = "## Design sign-off\n\nRequired: yes — the toast changes\n"
UNTICKED = (f"## Readout\n\n- [ ] **Approve merge** for `{HEAD[:7]}`\n\n"
            f"<!-- design-signoff-readout: sha={HEAD} -->\n")
TICKED = UNTICKED.replace("- [ ]", "- [x]", 1)
NTFY = {"server": "https://ntfy.example", "topic": "push-topic", "reply_topic": "reply-topic"}


class FakeGh:
    """Answers the `gh api` calls signoff-queue.py's load and approve make, and records writes."""

    def __init__(self, head=HEAD, state="open", merged=False, body=UNTICKED, fail=False):
        self.head, self.state, self.merged, self.body, self.fail = head, state, merged, body, fail
        self.calls, self.writes = [], []

    def __call__(self, args, payload=None):
        self.calls.append(args)
        if self.fail:
            raise sn._queue().GhError("network down")
        if "-X" in args:
            self.writes.append((args, payload))
            if args[2] == "PATCH":
                self.body = payload["body"]
            return {}
        path = args[-1]
        if path == "user":
            return {"login": "me"}
        if path == "repos/o/r/pulls/7":
            return {"html_url": URL, "title": "t", "state": self.state,
                    "merged_at": "2027-01-01T00:00:00Z" if self.merged else None,
                    "head": {"sha": self.head}, "labels": [], "body": PR_BODY}
        if path.startswith("repos/o/r/issues/7/comments"):
            return [[{"id": COMMENT_ID, "html_url": READOUT_URL, "body": self.body, "body_html": "",
                      "user": {"login": "me"}}]]
        if path == f"repos/o/r/issues/comments/{COMMENT_ID}":
            return {"body": self.body}
        raise AssertionError(f"unexpected gh call {args}")


class ApproveButton(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ[sn.DIR_OVERRIDE_ENV] = self.tmp.name
        self.toasts, self.cleared = [], []
        self._remove = sn._toast.remove
        sn._toast.remove = lambda tag, group, runner=None: self.cleared.append(tag) or (True, "")

    def tearDown(self):
        sn._toast.remove = self._remove
        os.environ.pop(sn.DIR_OVERRIDE_ENV, None)
        self.tmp.cleanup()

    def toaster(self, xml):
        self.toasts.append(xml)
        return True

    def record(self, gh=None):
        record = sn.prepare(READOUT_URL, gh=gh or FakeGh())
        self.assertIsNotNone(record)
        return record

    def assert_refused(self, rc, gh, words):
        self.assertEqual(rc, 1)
        self.assertEqual(gh.writes, [], "a refusal writes nothing to GitHub")
        self.assertEqual(len(self.toasts), 1)
        self.assertIn("Merge not approved", self.toasts[0])
        self.assertIn(words, self.toasts[0])

    # The notification

    def test_prepare_records_the_head_readout_fingerprint_and_a_nonce(self):
        record = self.record()
        self.assertEqual((record["repo"], record["number"], record["head"], record["readout"]),
                         ("o/r", 7, HEAD, READOUT_URL))
        self.assertEqual(record["digest"], sn._queue().digest(UNTICKED))
        self.assertGreaterEqual(len(record["nonce"]), 16)
        self.assertEqual(sn.load_record(URL), record)
        self.assertNotEqual(self.record()["nonce"], record["nonce"], "each notification gets a fresh nonce")

    def test_no_button_for_a_merged_pr_a_ticked_box_or_an_unreadable_pr(self):
        for gh in (FakeGh(state="closed", merged=True), FakeGh(state="closed"), FakeGh(body=TICKED),
                   FakeGh(head=NEW_HEAD), FakeGh(fail=True)):
            self.assertIsNone(sn.prepare(READOUT_URL, gh=gh))
        self.assertFalse(sn.state_dir().exists() and any(sn.state_dir().iterdir()))

    def test_toast_has_approve_merge_and_review_buttons_with_the_pr_and_nonce(self):
        record = self.record()
        uri = f"signoff-approve:o/r/7/{HEAD}/{record['nonce']}"
        self.assertEqual(sn.approve_uri(record), uri)
        xml = sn.toast_for("o/r#7: t", READOUT_URL, environ={}, approve=uri)
        self.assertIn(f'content="Approve merge" activationType="protocol" arguments="{uri}"', xml)
        self.assertIn(f'content="Review" activationType="protocol" arguments="{READOUT_URL}"', xml)
        self.assertIn('content="Open Claude"', xml)
        self.assertLess(xml.index('content="Approve merge"'), xml.index('content="Review"'))
        self.assertTrue(sn._URI_RE.match(uri))

    def test_the_default_toaster_shows_the_button_only_while_the_nonce_is_on_record(self):
        shown = []
        orig = sn._toast.show
        sn._toast.show = lambda xml, tag="", group="", runner=None: shown.append(xml) or (True, "")
        try:
            record = self.record()
            sn.default_toaster("t", READOUT_URL)
            sn.stop(READOUT_URL)
            sn.default_toaster("t", READOUT_URL)
        finally:
            sn._toast.show = orig
        self.assertIn(sn.approve_uri(record), shown[0])
        self.assertNotIn("signoff-approve:", shown[1])

    # The handler: every refusal writes nothing and says why

    def test_wrong_nonce_is_refused_without_reading_github(self):
        record = self.record()
        gh = FakeGh()
        rc = sn.approve(sn.approve_uri(record, "not-the-nonce"), gh=gh, toaster=self.toaster)
        self.assert_refused(rc, gh, "doesn't match a sign-off notification")
        self.assertEqual(gh.calls, [])

    def test_test_nonce_is_refused(self):
        record = self.record()
        gh = FakeGh()
        self.assert_refused(sn.approve(sn.approve_uri(record, sn.TEST_NONCE), gh=gh, toaster=self.toaster),
                            gh, "match a sign-off notification")

    def test_no_record_and_malformed_links_are_refused(self):
        gh = FakeGh()
        self.assert_refused(sn.approve(f"signoff-approve:o/r/7/{HEAD}/abc", gh=gh, toaster=self.toaster),
                            gh, "match a sign-off notification")
        self.toasts.clear()
        self.assert_refused(sn.approve("signoff-approve:o/r/7/notasha/abc", gh=gh, toaster=self.toaster),
                            gh, "malformed")

    def test_a_uri_naming_another_head_is_refused(self):
        record = self.record()
        gh = FakeGh()
        uri = f"signoff-approve:o/r/7/{NEW_HEAD}/{record['nonce']}"
        self.assert_refused(sn.approve(uri, gh=gh, toaster=self.toaster), gh, "match a sign-off notification")

    def test_a_new_head_commit_is_refused(self):
        record = self.record()
        gh = FakeGh(head=NEW_HEAD)
        self.assert_refused(sn.approve(sn.approve_uri(record), gh=gh, toaster=self.toaster), gh,
                            "A commit was pushed after this notification")

    def test_a_merged_or_closed_pr_is_refused(self):
        for gh, word in ((FakeGh(state="closed", merged=True), "is merged"), (FakeGh(state="closed"), "is closed")):
            self.toasts.clear()
            record = self.record()
            self.assert_refused(sn.approve(sn.approve_uri(record), gh=gh, toaster=self.toaster), gh, word)

    def test_an_already_ticked_box_is_refused(self):
        record = self.record()
        gh = FakeGh(body=TICKED)
        self.assert_refused(sn.approve(sn.approve_uri(record), gh=gh, toaster=self.toaster), gh, "already ticked")

    def test_a_readout_edited_since_the_notification_is_refused(self):
        record = self.record()
        gh = FakeGh(body=UNTICKED + "\nAn edit.\n")
        self.assert_refused(sn.approve(sn.approve_uri(record), gh=gh, toaster=self.toaster), gh, "changed on GitHub")

    def test_github_unreachable_is_refused(self):
        record = self.record()
        gh = FakeGh(fail=True)
        self.assert_refused(sn.approve(sn.approve_uri(record), gh=gh, toaster=self.toaster), gh, "reach GitHub")

    def test_a_button_is_dead_after_the_dialog_is_answered(self):
        record = self.record()
        sn.stop(READOUT_URL)
        gh = FakeGh()
        self.assert_refused(sn.approve(sn.approve_uri(record), gh=gh, toaster=self.toaster), gh,
                            "match a sign-off notification")

    # The good path

    def test_approve_ticks_exactly_the_box_and_the_gate_accepts_it(self):
        record = self.record()
        gh = FakeGh()
        self.assertEqual(sn.approve(sn.approve_uri(record), gh=gh, toaster=self.toaster), 0)
        self.assertEqual(gh.writes, [(["api", "-X", "PATCH", f"repos/o/r/issues/comments/{COMMENT_ID}",
                                       "--input", "-"], {"body": TICKED})])
        self.assertIn("Sign-off approved", self.toasts[-1])
        # The nonce is spent, the watcher is told to stop and the reminder is cleared.
        self.assertIsNone(sn.load_record(URL))
        self.assertTrue(sn.stop_file(URL).exists())
        self.assertEqual(self.cleared, [sn.tag_for(URL)])
        # pre-merge-findings-gate.py decides sign-off with _signoff_gate.decide on the PR it reads.
        pr = {"body": PR_BODY, "headRefOid": HEAD, "labels": [],
              "comments": [{"body": gh.body, "viewerDidAuthor": True}]}
        self.assertEqual(_signoff_gate.decide(pr), (True, _signoff_gate.SIGNED_OFF_REASON))
        # A second press of the same button is refused and writes nothing more.
        self.toasts.clear()
        self.assertEqual(sn.approve(sn.approve_uri(record), gh=gh, toaster=self.toaster), 1)
        self.assertEqual(len(gh.writes), 1)

    def test_the_unticked_readout_does_not_pass_the_gate(self):
        # The gate check above can fail: the same PR before the tick is blocked.
        pr = {"body": PR_BODY, "headRefOid": HEAD, "labels": [],
              "comments": [{"body": UNTICKED, "viewerDidAuthor": True}]}
        self.assertFalse(_signoff_gate.decide(pr)[0])

    def test_a_crash_in_the_handler_is_logged_and_told(self):
        told = []
        rc = sn.guarded_main(["--approve", "x"], entry=lambda argv: 1 / 0, toaster=told.append)
        self.assertEqual(rc, 1)
        self.assertIn("Merge not approved", told[0])
        self.assertIn("crash: Traceback", (sn.stop_dir() / "notify.log").read_text(encoding="utf-8"))

    # The phone

    def test_phone_push_carries_the_same_two_actions(self):
        record = self.record()
        posts = []
        fetch = lambda method, url, body=None: posts.append((method, url, json.loads(body))) or (200, "{}")
        self.assertTrue(sn.push_waiting(NTFY, "o/r#7: t", READOUT_URL, record, fetch=fetch))
        (method, url, payload), = posts
        self.assertEqual((method, url, payload["topic"], payload["click"]), ("POST", NTFY["server"], "push-topic", READOUT_URL))
        approve_action, review_action = payload["actions"]
        self.assertEqual(approve_action, {"action": "http", "label": "Approve merge",
                                          "url": "https://ntfy.example/reply-topic", "method": "POST",
                                          "body": f"signoff-approve o/r/7/{HEAD}/{record['nonce']}",
                                          "clear": True})
        self.assertEqual(review_action, {"action": "view", "label": "Review", "url": READOUT_URL})

    def replies(self, *bodies, status=200):
        lines = [json.dumps({"id": f"m{i:04d}", "event": "message", "message": b}) for i, b in enumerate(bodies, 1)]
        polls = []
        fetch = lambda method, url, body=None: polls.append(url) or (status, "\n".join(lines))
        return fetch, polls

    def test_a_phone_tap_goes_through_the_same_checks(self):
        record = self.record()
        handled = []
        fetch, polls = self.replies(
            "approve merickvaughn/lifting-logbook/123/abcdef",  # a deploy tap on the shared topic
            f"signoff-approve {sn.approve_path(record)}", "junk")
        read = sn.reply_reader(NTFY, handled.append, fetch=fetch, since="1700000000")
        self.assertEqual(read(), 1)
        self.assertEqual(handled, [sn.approve_uri(record)])
        self.assertEqual(polls, ["https://ntfy.example/reply-topic/json?poll=1&since=1700000000"])
        # The cursor moves past every message, so the next read starts after them.
        read()
        self.assertTrue(polls[1].endswith("since=m0003"))

    def test_a_phone_tap_with_a_forged_nonce_is_refused_and_told_on_the_phone(self):
        record = self.record()
        pushed, gh = [], FakeGh()
        uri = sn.approve_uri(record, "forged")
        rc = sn.approve(uri, gh=gh, toaster=self.toaster, pusher=lambda t, b, u: pushed.append((t, b)))
        self.assertEqual((rc, gh.writes), (1, []))
        self.assertEqual(pushed[0][0], "Merge not approved")

    def test_a_phone_tap_approves_and_reports_back(self):
        record = self.record()
        pushed, gh = [], FakeGh()
        rc = sn.approve(sn.approve_uri(record), gh=gh, toaster=self.toaster,
                        pusher=lambda t, b, u: pushed.append((t, b)))
        self.assertEqual((rc, len(gh.writes)), (0, 1))
        self.assertEqual(pushed[0][0], "Sign-off approved")

    def test_the_deploy_notifier_ignores_a_sign_off_tap(self):
        # Both notifiers read one reply topic; neither may act on the other's taps.
        self.assertIsNone(sn._deploy()._REPLY.match(f"signoff-approve o/r/7/{HEAD}/nonce"))
        self.assertIsNone(sn._REPLY_RE.match("approve o/r/123/nonce"))

    def test_a_failed_reply_poll_handles_nothing(self):
        fetch, _ = self.replies(f"signoff-approve o/r/7/{HEAD}/x", status=503)
        handled = []
        self.assertEqual(sn.reply_reader(NTFY, handled.append, fetch=fetch)(), 0)
        self.assertEqual(handled, [])

    def test_too_many_taps_in_one_read_are_capped(self):
        fetch, _ = self.replies(*[f"signoff-approve o/r/7/{HEAD}/n{i}" for i in range(sn.REPLY_LIMIT + 5)])
        handled = []
        self.assertEqual(sn.reply_reader(NTFY, handled.append, fetch=fetch)(), sn.REPLY_LIMIT)

    def test_each_watcher_handles_only_its_own_prs_taps(self):
        # Two watchers read the one reply topic: a tap is answered once, by its own PR's watcher.
        other = f"signoff-approve o/r/8/{HEAD}/n8"
        mine = f"signoff-approve o/r/7/{HEAD}/n7"
        fetch, _ = self.replies(other, mine)
        seven, eight = [], []
        self.assertEqual(sn.reply_reader(NTFY, seven.append, fetch=fetch, only=READOUT_URL)(), 1)
        self.assertEqual(sn.reply_reader(NTFY, eight.append, fetch=fetch, only="https://github.com/o/r/pull/8")(), 1)
        self.assertEqual((seven, eight), ([f"signoff-approve:o/r/7/{HEAD}/n7"], [f"signoff-approve:o/r/8/{HEAD}/n8"]))

    def test_a_read_over_its_time_budget_leaves_the_rest_for_next_time(self):
        fetch, polls = self.replies(*[f"signoff-approve o/r/7/{HEAD}/n{i}" for i in range(3)])
        t = [0.0]

        def slow(uri):  # Each tap takes 40 seconds of GitHub calls.
            handled.append(uri)
            t[0] += 40
        handled = []
        read = sn.reply_reader(NTFY, slow, fetch=fetch, since="1", clock=lambda: t[0], budget=60)
        self.assertEqual(read(), 2)
        # The third tap wasn't passed over: the next poll starts just after the second.
        read()
        self.assertTrue(polls[1].endswith("since=m0002"), polls[1])

    def test_a_stop_while_the_pr_is_read_leaves_no_live_nonce(self):
        class StopMidRead(FakeGh):
            def __call__(self, args, payload=None):
                sn.stop_dir().mkdir(parents=True, exist_ok=True)
                sn.stop_file(URL).write_text("stop", encoding="utf-8")
                return super().__call__(args, payload)
        self.assertIsNone(sn.prepare(READOUT_URL, gh=StopMidRead()))
        self.assertIsNone(sn.load_record(URL))

    def test_the_handler_uses_the_viewer_recorded_with_the_notification(self):
        record = self.record()
        self.assertEqual(record["viewer"], "me")
        gh = FakeGh()
        self.assertEqual(sn.approve(sn.approve_uri(record), gh=gh, toaster=self.toaster), 0)
        self.assertNotIn(["api", "user"], gh.calls)

    def run_main(self, prepare, watch, pushes, reads=()):
        """main() with GitHub, the phone and the watch loop replaced."""
        dn = sn._deploy()
        orig = (sn.sys.platform, sn.prepare, sn.watch, dn.ntfy_config, dn.push, sn.reply_reader)
        sn.sys.platform = "win32"
        sn.prepare = prepare
        sn.watch = watch
        dn.ntfy_config = lambda: NTFY
        dn.push = lambda cfg, title, body, url, actions=(), fetch=None: pushes.append(title) or self.push_ok.pop(0)
        sn.reply_reader = lambda cfg, handle, only=None, **k: (lambda: reads.append(only) or 0)
        try:
            return sn.main(["--url", READOUT_URL, "--title", "o/r#7: t"])
        finally:
            sn.sys.platform, sn.prepare, sn.watch, dn.ntfy_config, dn.push, sn.reply_reader = orig

    def test_a_failed_phone_push_is_retried_on_the_reply_beat(self):
        record = self.record()
        pushes, reads = [], []
        self.push_ok = [False, True, True]

        def watch(url, title, toaster, replies, **k):
            toaster(title, url)  # The first push fails ...
            replies()            # ... and the next beat retries it.
            replies()            # Once one lands, no more.
            sn.stop(url)
            return 1
        self.assertEqual(self.run_main(lambda url, gh=None: record, watch, pushes, reads), 0)
        self.assertEqual(pushes, ["Sign-off waiting: o/r#7: t"] * 2)
        self.assertEqual(reads, [READOUT_URL] * 2, "the reader is bound to this PR")

    def test_a_timed_out_watch_spends_the_nonce_and_tells_the_phone(self):
        record = self.record()
        pushes = []
        self.push_ok = [True, True]

        def watch(url, title, toaster, replies, **k):
            toaster(title, url)
            return 1  # The reminders ran out with no answer.
        self.assertEqual(self.run_main(lambda url, gh=None: record, watch, pushes), 0)
        self.assertIsNone(sn.load_record(URL))
        self.assertEqual(pushes, ["Sign-off waiting: o/r#7: t", "Sign-off still waiting: o/r#7: t"])
        gh = FakeGh()
        self.assert_refused(sn.approve(sn.approve_uri(record), gh=gh, toaster=self.toaster), gh, "timed out")

    def test_the_test_modes_need_only_the_prs_head(self):
        # The usability check runs before /signoff, so no readout exists yet.
        item = sn.read_pr(URL, gh=FakeGh(body="no readout yet"))
        self.assertEqual((item["head"], item["status"]), (HEAD, "no-readout"))
        uri = sn.approve_uri(item, sn.TEST_NONCE)
        self.assertEqual(uri, f"signoff-approve:o/r/7/{HEAD}/{sn.TEST_NONCE}")
        gh = FakeGh()
        self.assert_refused(sn.approve(uri, gh=gh, toaster=self.toaster), gh, "match a sign-off notification")


class RegisterScript(unittest.TestCase):
    def test_the_installer_registers_the_signoff_approve_scheme(self):
        with open(os.path.join(SCRIPTS, "register-deploy-approval-notifier.ps1"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("Name = 'signoff-approve'; Owner = 'signoff-notify'; Script = $SignoffScriptPath", text)
        self.assertIn("'.claude\\scripts\\signoff-notify.py'", text)


if __name__ == "__main__":
    unittest.main(verbosity=1)
