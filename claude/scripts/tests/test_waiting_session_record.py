#!/usr/bin/env python3
"""Tests for waiting-session-record.py, which records a session's open AskUserQuestion dialog for
the sign-off queue (dev-env#1655).

Required when changing claude/scripts/waiting-session-record.py, or the record format
signoff-queue.py's `parse_record` reads.
Run: py -3 claude/scripts/tests/test_waiting_session_record.py

Each case runs the real hook as a subprocess on a synthetic payload, with the records folder and
the app's session id set through the environment, and pins what it leaves on disk. The record a
case writes is also read back through signoff-queue.py's own `parse_record`, so the two can't drift.
"""
import importlib.util
import json
import os
from _throwaway_repo import _rmtree  # clears read-only git files (dev-env#1749)
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from _heartbeat_isolation import isolate_heartbeat  # noqa: E402

isolate_heartbeat()

HOOK = os.path.join(SCRIPTS, "waiting-session-record.py")
_spec = importlib.util.spec_from_file_location("signoff_queue", os.path.join(SCRIPTS, "signoff-queue.py"))
sys.path.insert(0, SCRIPTS)
sq = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sq)

SID = "53d1df21-5420-43cf-a897-e67e3d9958bb"
HOST = "local_9bdd6c9c-d229-4541-ae4e-e2f61277291b"
QUESTIONS = [{"question": "Which fix first?\nPick one.", "header": "Order", "multiSelect": False,
              "options": [{"label": "The gate (Recommended)", "description": "Blocks merges today"},
                          {"label": "The page", "description": "Cosmetic"}]}]


def payload(event, tool="AskUserQuestion", **extra):
    data = {"session_id": SID, "hook_event_name": event, "cwd": "C:/work/repo"}
    if event != "UserPromptSubmit":
        data.update(tool_name=tool, tool_input={"questions": QUESTIONS})
    data.update(extra)
    return data


class Hook(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(_rmtree, self.dir, ignore_errors=True)
        self.path = os.path.join(self.dir, f"{SID}.json")

    def run_hook(self, data, host=HOST):
        env = dict(os.environ, WAITING_SESSIONS_DIR_OVERRIDE=self.dir)
        env.pop("CLAUDE_CODE_HOST_SESSION_ID", None)
        if host is not None:
            env["CLAUDE_CODE_HOST_SESSION_ID"] = host
        stdin = data if isinstance(data, str) else json.dumps(data)
        r = subprocess.run([sys.executable, HOOK], input=stdin.encode("utf-8"), capture_output=True,
                           env=env, timeout=60)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""))

    def test_asking_writes_the_question_verbatim_with_the_app_session_id(self):
        self.run_hook(payload("PreToolUse"))
        with open(self.path, encoding="utf-8") as f:
            rec = json.load(f)
        self.assertEqual((rec["sessionId"], rec["hostSessionId"], rec["cwd"]), (SID, HOST, "C:/work/repo"))
        self.assertEqual(rec["questions"], QUESTIONS)
        self.assertLess(abs(time.time() - rec["askedAt"]), 60)
        parsed = sq.parse_record(rec)  # the queue reads what the hook writes
        self.assertEqual(parsed["id"], HOST)
        self.assertEqual(parsed["questions"][0]["question"], "Which fix first?\nPick one.")
        self.assertEqual([o["label"] for o in parsed["questions"][0]["options"]],
                         ["The gate (Recommended)", "The page"])

    def test_answer_removes_the_record(self):
        self.run_hook(payload("PreToolUse"))
        self.run_hook(payload("PostToolUse"))
        self.assertFalse(os.path.exists(self.path))

    def test_a_failed_call_removes_the_record(self):
        self.run_hook(payload("PreToolUse"))
        self.run_hook(payload("PostToolUseFailure"))
        self.assertFalse(os.path.exists(self.path))

    def test_a_write_that_fails_leaves_no_temporary_file(self):
        os.mkdir(self.path)  # the record path is taken, so the final rename fails
        self.run_hook(payload("PreToolUse"))
        self.assertEqual(os.listdir(self.dir), [f"{SID}.json"])

    def test_next_prompt_removes_the_record(self):
        self.run_hook(payload("PreToolUse"))
        self.run_hook(payload("UserPromptSubmit"))
        self.assertFalse(os.path.exists(self.path))

    def test_no_app_session_id_writes_nothing(self):
        self.run_hook(payload("PreToolUse"), host=None)
        self.run_hook(payload("PreToolUse"), host="session_abc")
        self.assertEqual(os.listdir(self.dir), [])

    def test_other_tools_subagents_and_unsafe_ids_write_nothing(self):
        self.run_hook(payload("PreToolUse", tool="Bash"))
        self.run_hook(payload("PreToolUse", agent_id="agent-1"))
        self.run_hook(payload("PreToolUse", session_id="../../evil"))
        self.run_hook({**payload("PreToolUse"), "tool_input": {"questions": []}})
        for bad in (None, "text", ["questions"]):  # a tool_input that is not an object
            self.run_hook({**payload("PreToolUse"), "tool_input": bad})
        self.assertEqual(os.listdir(self.dir), [])

    def test_another_tools_post_call_leaves_the_record(self):
        self.run_hook(payload("PreToolUse"))
        self.run_hook(payload("PostToolUse", tool="Bash"))
        self.assertTrue(os.path.exists(self.path))

    def test_bad_stdin_fails_open(self):
        for stdin in ("", "not json", "[1, 2]"):
            self.run_hook(stdin)
        self.assertEqual(os.listdir(self.dir), [])

    def test_writing_prunes_records_older_than_a_week(self):
        old = os.path.join(self.dir, "old-session.json")
        with open(old, "w", encoding="utf-8") as f:
            f.write("{}")
        week = 8 * 24 * 3600
        os.utime(old, (time.time() - week, time.time() - week))
        self.run_hook(payload("PreToolUse"))
        self.assertEqual(os.listdir(self.dir), [f"{SID}.json"])


if __name__ == "__main__":
    unittest.main()
