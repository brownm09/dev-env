#!/usr/bin/env python3
"""Tests for _toast.py's hold while a Remote Desktop window is in front, and its quiet form (dev-env#1679).

Required when changing `_toast.py`.
Run: `py -3 claude/scripts/tests/test_toast.py`

The foreground check, the notification state and the PowerShell runner are injected, so no toast
is shown and the result doesn't depend on which window is in front on the test machine.
A live check (`py -3 claude/scripts/signoff-notify.py --url <PR URL> --title test --once` with a
Remote Desktop window in front, then without) is a manual step.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import _toast  # noqa: E402

REMINDER = _toast.toast_xml("t", "b", launch="https://x", actions=[("Review", "https://x")], reminder=True)
PLAIN = _toast.toast_xml("t", "b")


class Runner:
    def __init__(self):
        self.calls = []

    def __call__(self, args, env, timeout=30):
        self.calls.append(env)
        return 0, "", ""


def show(xml, foreground=None, state=_toast.QUNS_ACCEPTS_NOTIFICATIONS):
    runner = Runner()
    result = _toast.show(xml, runner=runner, hold=lambda: _toast.held(lambda: foreground),
                         state=lambda: state)
    return result, runner


class Hold(unittest.TestCase):
    def test_remote_desktop_connection_in_front_is_held(self):
        (ok, err), runner = show(REMINDER, r"C:\Windows\System32\mstsc.exe")
        self.assertFalse(ok)
        self.assertIn("held", err)
        self.assertIn("mstsc.exe", err)
        self.assertEqual(runner.calls, [])

    def test_remote_desktop_app_in_front_is_held_whatever_the_case(self):
        (ok, err), runner = show(PLAIN, r"C:\Program Files\Remote Desktop\MSRDC.EXE")
        self.assertFalse(ok)
        self.assertEqual(runner.calls, [])

    def test_other_window_in_front_is_shown(self):
        (ok, _), runner = show(REMINDER, r"C:\Program Files\Google\Chrome\Application\chrome.exe")
        self.assertTrue(ok)
        self.assertEqual(len(runner.calls), 1)

    def test_unreadable_foreground_is_shown(self):
        (ok, _), runner = show(REMINDER, None)
        self.assertTrue(ok)
        self.assertEqual(len(runner.calls), 1)

    def test_name_containing_mstsc_is_not_held(self):
        (ok, _), runner = show(PLAIN, r"C:\tools\not-mstsc.exe")
        self.assertTrue(ok)
        self.assertEqual(len(runner.calls), 1)

    def test_foreground_process_reads_this_machine_or_returns_none(self):
        value = _toast.foreground_process()
        self.assertTrue(value is None or isinstance(value, str))


class Quiet(unittest.TestCase):
    def test_accepting_state_keeps_the_reminder(self):
        _, runner = show(REMINDER, state=_toast.QUNS_ACCEPTS_NOTIFICATIONS)
        self.assertEqual(runner.calls[0]["TOAST_XML"], REMINDER)

    def test_unreadable_state_keeps_the_reminder(self):
        _, runner = show(REMINDER, state=None)
        self.assertEqual(runner.calls[0]["TOAST_XML"], REMINDER)

    def test_busy_or_quiet_time_drops_the_reminder(self):
        for state in (1, 2, 3, 4, 6, 7):  # Every QUNS value but accepts-notifications.
            _, runner = show(REMINDER, state=state)
            xml = runner.calls[0]["TOAST_XML"]
            self.assertNotIn("scenario=", xml, state)
            self.assertNotIn("Dismiss", xml, state)
            self.assertIn("Review", xml, state)

    def test_reminder_without_other_actions_leaves_no_empty_actions(self):
        xml = _toast.toast_xml("t", "b", reminder=True)
        _, runner = show(xml, state=2)
        self.assertNotIn("<actions>", runner.calls[0]["TOAST_XML"])

    def test_plain_toast_is_unchanged_when_busy(self):
        _, runner = show(PLAIN, state=2)
        self.assertEqual(runner.calls[0]["TOAST_XML"], PLAIN)

    def test_notification_state_reads_this_machine_or_returns_none(self):
        value = _toast.notification_state()
        self.assertTrue(value is None or isinstance(value, int))


if __name__ == "__main__":
    unittest.main(verbosity=1)
