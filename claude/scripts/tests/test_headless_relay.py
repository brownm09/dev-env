#!/usr/bin/env python3
"""Tests for headless-relay.py, the question relay for headless runs (dev-env#1420).

Required when changing claude/scripts/headless-relay.py.
Run: py -3 claude/scripts/tests/test_headless_relay.py

Offline: only the SSH transport is replaced, so the real launcher program runs in a local Python
against a stub `claude` on PATH. The stub records every `claude -p` call and plays back a reply.
"""
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS_DIR = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS_DIR))
_spec = importlib.util.spec_from_file_location("headless_relay", SCRIPTS_DIR / "headless-relay.py")
relay = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(relay)

STUB = '''
import json, os, pathlib, sys
here = pathlib.Path(os.environ["RELAY_STUB_DIR"])
args = sys.argv[1:]
if args[:2] == ["auth", "status"]:
    print((here / "auth.json").read_text(encoding="utf-8"))
    sys.exit(0)
calls = here / "calls.jsonl"
n = len(calls.read_text(encoding="utf-8").splitlines()) if calls.exists() else 0
prompt = sys.stdin.buffer.read().decode("utf-8")
with open(calls, "a", encoding="utf-8") as f:
    f.write(json.dumps({"args": args, "prompt": prompt, "cwd": os.getcwd()}) + "\\n")
reply = json.loads((here / "replies.json").read_text(encoding="utf-8"))[n]
flag = "--resume" if "--resume" in args else "--session-id"
out = reply["stdout"].replace("SESSION", args[args.index(flag) + 1])
sys.stdout.buffer.write(out.encode("utf-8"))
sys.exit(reply.get("exit", 0))
'''

OPTIONS = [{"label": "Red", "description": "the warm one"}, {"label": "Blue", "description": "the cool one"}]
QUESTION = {"status": "question", "message": "Half done.", "question": "Which colour \N{EM DASH} red or blue?",
            "options": OPTIONS}
DONE = {"status": "done", "message": "Painted it.", "question": "", "options": []}


def reply(final, **over):
    return {"stdout": json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "text",
                                  "session_id": "SESSION", "structured_output": final, "total_cost_usd": 0.1,
                                  "permission_denials": [], **over})}


class RelayCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name).resolve()
        (self.dir / "stub.py").write_text(STUB, encoding="utf-8")
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        if os.name == "nt":
            (bin_dir / "claude.cmd").write_text(f'@"{sys.executable}" "{self.dir / "stub.py"}" %*\n', encoding="utf-8")
        else:
            exe = bin_dir / "claude"
            exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{self.dir / "stub.py"}" "$@"\n', encoding="utf-8")
            exe.chmod(0o755)
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_"))}
        clean.update(PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", RELAY_STUB_DIR=str(self.dir))
        for p in (mock.patch.dict(os.environ, clean, clear=True),
                  mock.patch.object(relay, "transport", lambda host: [sys.executable, "-"])):
            p.start()
            self.addCleanup(p.stop)
        self.auth(loggedIn=True, authMethod="claude.ai")
        self.state = self.dir / "state.json"
        (self.dir / "brief.md").write_text("Paint the shed.", encoding="utf-8")
        (self.dir / "answer.txt").write_text("Blue \N{EM DASH} the cool one\n", encoding="utf-8")

    def auth(self, **status):
        (self.dir / "auth.json").write_text(json.dumps(status), encoding="utf-8")

    def replies(self, *items):
        (self.dir / "replies.json").write_text(json.dumps(items), encoding="utf-8")

    def calls(self):
        f = self.dir / "calls.jsonl"
        return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []

    def run_relay(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = relay.main([str(a) for a in argv])
        return code, json.loads(out.getvalue())

    def start(self, *extra):
        return self.run_relay("start", "--host", "HOST", "--cwd", self.dir, "--brief-file", self.dir / "brief.md",
                              "--state", self.state, *extra)

    def answer(self):
        return self.run_relay("answer", "--state", self.state, "--answer-file", self.dir / "answer.txt")

    def refused(self, call, text):
        with self.assertRaises(SystemExit) as e:
            call()
        self.assertIn(text, str(e.exception))


class Questions(RelayCase):
    def test_question_is_relayed_and_answered_once(self):
        self.replies(reply(QUESTION), reply(DONE))
        code, out = self.start()
        self.assertEqual((code, out["status"], out["question"], out["options"]),
                         (0, "question", QUESTION["question"], OPTIONS))
        self.assertIn(str(self.state), out["next"])
        first = self.calls()[0]
        sid = first["args"][first["args"].index("--session-id") + 1]
        self.assertEqual(out["session_id"], sid)
        self.assertTrue(first["prompt"].startswith("Paint the shed."))
        self.assertIn('"question"', first["prompt"])
        self.assertEqual(json.loads(first["args"][first["args"].index("--json-schema") + 1]), relay.SCHEMA)

        code, out = self.answer()
        self.assertEqual((code, out["status"], out["message"]), (0, "done", "Painted it."))
        self.assertNotIn("question", out)
        second = self.calls()[1]
        self.assertEqual(second["args"][second["args"].index("--resume") + 1], sid)
        self.assertNotIn("--session-id", second["args"])
        self.assertIn("Blue \N{EM DASH} the cool one", second["prompt"])
        self.assertIn(QUESTION["question"], second["prompt"])
        self.assertEqual(second["cwd"], first["cwd"])

        self.refused(self.answer, "no question is waiting")
        self.assertEqual(len(self.calls()), 2)

    def test_two_questions_in_a_row(self):
        self.replies(reply(QUESTION), reply({**QUESTION, "question": "And the door?"}), reply(DONE))
        self.start()
        self.assertEqual(self.answer()[1]["question"], "And the door?")
        self.assertEqual(self.answer()[1]["status"], "done")

    def test_a_racing_second_answer_is_refused(self):
        self.replies(reply(QUESTION), reply(DONE))
        self.start()
        asked = self.state.read_text(encoding="utf-8")
        self.answer()
        self.state.write_text(asked, encoding="utf-8")  # what a second process read before the first wrote
        self.refused(self.answer, "already answered")
        self.assertEqual(len(self.calls()), 2)

    def test_a_question_left_in_the_message_is_still_asked(self):
        """The first live run on ANGSTROM-B ended this way (dev-env#1420)."""
        self.assertLessEqual({"question", "options"}, set(relay.SCHEMA["required"]))
        text = "Both folders are empty. Question for the owner: delete them?"
        self.replies(reply({"status": "question", "message": text, "question": ""}), reply(DONE))
        code, out = self.start()
        self.assertEqual((code, out["status"], out["question"]), (0, "question", text))
        self.answer()
        self.assertIn(text, self.calls()[1]["prompt"])

    def test_no_question_finishes_without_a_resume(self):
        self.replies(reply(DONE))
        code, out = self.start()
        self.assertEqual((code, out["status"], out["message"]), (0, "done", "Painted it."))
        self.assertNotIn("next", out)
        self.refused(self.answer, "no question is waiting")
        self.assertEqual(len(self.calls()), 1)


class Failures(RelayCase):
    def test_unusable_output_is_a_failure(self):
        cases = {
            "empty": {"stdout": ""},
            "prose": {"stdout": "All finished!"},
            "not an object": {"stdout": "[]"},
            "no structured output": reply(None),
            "unknown status": reply({"status": "maybe", "message": "x"}),
            "question with no text": reply({"status": "question", "message": " ", "question": ""}),
            "error result": reply(DONE, is_error=True),
            "another session": reply(DONE, session_id="other"),
            "non-zero exit": {**reply(DONE), "exit": 3},
        }
        for name, item in cases.items():
            with self.subTest(name):
                self.replies(item)
                code, out = self.start()
                self.assertEqual((code, out["status"]), (1, "failed"))
                self.assertTrue(out["error"])
                self.assertIn(out["session_id"], out["next"])
                self.refused(self.answer, "no question is waiting")
                self.state.unlink()
                (self.dir / "calls.jsonl").unlink()

    def test_connection_lost_before_the_answer_starts_keeps_the_question(self):
        self.replies(reply(QUESTION), reply(DONE))
        self.start()
        dead = [sys.executable, "-c", "import sys; sys.exit(255)"]
        with mock.patch.object(relay, "transport", lambda host: dead):
            self.refused(self.answer, "can be sent again")
        self.assertEqual(self.answer()[1]["status"], "done")

    def test_connection_lost_after_the_run_starts_is_not_resent(self):
        self.replies(reply(QUESTION))
        self.start()
        cut = [sys.executable, "-c", f"import sys; print({relay.STARTED!r}); sys.exit(255)"]
        with mock.patch.object(relay, "transport", lambda host: cut):
            code, out = self.answer()
        self.assertEqual((code, out["status"]), (1, "failed"))
        self.refused(self.answer, "no question is waiting")

    def test_a_start_that_never_began_leaves_no_state_file(self):
        self.replies(reply(DONE))
        with mock.patch.object(relay, "transport", lambda host: [str(self.dir / "missing-ssh")]):
            self.refused(self.start, "never started")
        self.assertEqual(self.start()[1]["status"], "done")

    def test_a_state_file_is_never_reused(self):
        self.replies(reply(DONE), reply(DONE))
        self.start()
        self.refused(self.start, "already belongs to a run")
        self.assertEqual(len(self.calls()), 1)


class Refusals(RelayCase):
    def test_a_run_that_could_bill_the_api_never_starts(self):
        self.replies(reply(DONE))
        for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "CLAUDE_CODE_USE_BEDROCK"):
            with self.subTest(var), mock.patch.dict(os.environ, {var: "x"}):
                self.refused(self.start, var)
        for status in ({"loggedIn": False}, {"loggedIn": True, "authMethod": "api_key"}, {}):
            with self.subTest(status):
                self.auth(**status)
                self.refused(self.start, "does not show a claude.ai plan")
        self.assertEqual(self.calls(), [])

    def test_a_host_cannot_be_an_ssh_option(self):
        for host in ("-oProxyCommand=calc", "a b", "", "me@-x"):
            with self.subTest(host):
                self.refused(lambda: self.run_relay("start", f"--host={host}", "--cwd", self.dir, "--brief-file",
                                                    self.dir / "brief.md", "--state", self.state), "not a host name")
        self.assertFalse(self.state.exists())

    def test_a_missing_folder_is_refused(self):
        self.refused(lambda: self.run_relay("start", "--host", "me@host.lan", "--cwd", self.dir / "nope",
                                            "--brief-file", self.dir / "brief.md", "--state", self.state),
                     "no such folder")


class Transport(unittest.TestCase):
    def test_ssh_never_prompts_and_reads_the_program_from_stdin(self):
        cmd = relay.transport("ANGSTROM-B")
        self.assertEqual((cmd[0], cmd[-2], cmd[-1]), ("ssh", "ANGSTROM-B", "py -3 -"))
        self.assertIn("BatchMode=yes", cmd)

    def test_the_script_runs_as_a_command(self):
        r = subprocess.run([sys.executable, str(SCRIPTS_DIR / "headless-relay.py"), "--help"], capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
