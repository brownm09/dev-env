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
    (here / "auth-cwd.txt").write_text(os.getcwd(), encoding="utf-8")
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
sys.stderr.write("a harmless warning")
sys.exit(reply.get("exit", 0))
'''

OPTIONS = [{"label": "Red", "description": "the warm one"}, {"label": "Blue", "description": "the cool one"}]
QUESTION = {"status": "question", "message": "Half done.", "question": "Which colour \N{EM DASH} red or blue?",
            "options": OPTIONS, "multi_select": True}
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
        self.home = self.dir / "home"  # the billing check reads the host's settings and profiles
        (self.home / ".claude").mkdir(parents=True)
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_", "CLAUDE_CONFIG_DIR"))}
        clean.update(PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", RELAY_STUB_DIR=str(self.dir),
                     USERPROFILE=str(self.home), HOME=str(self.home), APPDATA=str(self.home))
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
        try:
            with contextlib.redirect_stdout(out):
                code = relay.main([str(a) for a in argv])
        finally:
            self.printed = out.getvalue()
        return code, json.loads(self.printed)

    def start(self, *extra):
        return self.run_relay("start", "--host", "HOST", "--cwd", self.dir, "--brief-file", self.dir / "brief.md",
                              "--state", self.state, *extra)

    def answer(self, turn=1):
        return self.run_relay("answer", "--state", self.state, "--turn", turn,
                              "--answer-file", self.dir / "answer.txt")

    def refused(self, call, text):
        with self.assertRaises(SystemExit) as e:
            call()
        self.printed_refusal = str(e.exception)
        self.assertIn(text, self.printed_refusal)

    def dropped_connection(self):
        """The launcher runs to its end on the host, but nothing it printed comes back."""
        code = ("import subprocess, sys; subprocess.run([sys.executable, '-'], input=sys.stdin.buffer.read(), "
                "capture_output=True); sys.exit(255)")
        return mock.patch.object(relay, "transport", lambda host: [sys.executable, "-c", code])

    def failing_save(self):
        return mock.patch.object(relay, "save", side_effect=PermissionError)


class Questions(RelayCase):
    def test_question_is_relayed_and_answered_once(self):
        self.replies(reply(QUESTION, permission_denials=[{"tool_name": "Bash"}]), reply(DONE))
        code, out = self.start()
        self.assertEqual((code, out["status"], out["question"], out["options"]),
                         (0, "question", QUESTION["question"], OPTIONS))
        self.assertIn(f'--state "{self.state}" --turn 1 ', out["next"])
        first = self.calls()[0]
        sid = first["args"][first["args"].index("--session-id") + 1]
        self.assertEqual(out["session_id"], sid)
        self.assertTrue(first["prompt"].startswith("Paint the shed."))
        self.assertIn('"question"', first["prompt"])
        self.assertEqual(json.loads(first["args"][first["args"].index("--json-schema") + 1]), relay.SCHEMA)
        self.assertEqual(first["args"][first["args"].index("--permission-mode") + 1], "auto")
        self.assertEqual((out["multi_select"], out["list_price_usd_not_a_charge"]), (True, 0.1))
        self.assertEqual(out["permission_denials"], [{"tool_name": "Bash"}])

        code, out = self.answer()
        self.assertEqual((code, out["status"], out["message"]), (0, "done", "Painted it."))
        self.assertNotIn("question", out)
        second = self.calls()[1]
        self.assertEqual(second["args"][second["args"].index("--resume") + 1], sid)
        self.assertNotIn("--session-id", second["args"])
        self.assertIn("Blue \N{EM DASH} the cool one", second["prompt"])
        self.assertIn(QUESTION["question"], second["prompt"])
        self.assertTrue(second["prompt"].endswith(relay.RULE))
        self.assertEqual(second["cwd"], first["cwd"])
        # The sign-in depends on the folder's own settings, so it is checked there.
        self.assertEqual((self.dir / "auth-cwd.txt").read_text(encoding="utf-8"), first["cwd"])

        self.refused(self.answer, "the run is done")
        self.assertEqual(len(self.calls()), 2)

    def test_an_old_answer_never_reaches_the_next_question(self):
        self.replies(reply(QUESTION), reply({**QUESTION, "question": "And the door?"}), reply(DONE))
        self.start()
        out = self.answer()[1]
        self.assertEqual((out["question"], out["turn"]), ("And the door?", 2))
        self.refused(self.answer, "turn 1 can't be answered")
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(self.answer(turn=2)[1]["status"], "done")

    def test_a_racing_second_answer_is_refused(self):
        self.replies(reply(QUESTION), reply(DONE))
        self.start()
        asked = self.state.read_text(encoding="utf-8")
        self.answer()
        self.state.write_text(asked, encoding="utf-8")  # what a second process read before the first wrote
        self.refused(self.answer, "another process is answering turn 1")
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

    def test_a_question_under_status_done_is_still_asked(self):
        self.replies(reply({**QUESTION, "status": "done"}))
        out = self.start()[1]
        self.assertEqual((out["status"], out["question"], out["options"]), ("question", QUESTION["question"], OPTIONS))

    def test_no_question_finishes_without_a_resume(self):
        self.replies(reply(DONE))
        code, out = self.start()
        self.assertEqual((code, out["status"], out["message"]), (0, "done", "Painted it."))
        self.assertNotIn("next", out)
        self.refused(self.answer, "the run is done")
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
            "no error flag": reply(DONE, is_error=None),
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
                self.state.unlink()
                (self.dir / "calls.jsonl").unlink()

    def test_an_error_shows_both_output_streams(self):
        self.replies({"stdout": "usage limit reached", "exit": 1})
        error = self.start()[1]["error"]
        self.assertIn("usage limit reached", error)
        self.assertIn("a harmless warning", error)

    def test_an_answer_the_host_refused_can_be_sent_again(self):
        self.replies(reply(QUESTION), reply(DONE))
        self.start()
        self.auth(loggedIn=False)
        self.refused(self.answer, "can be sent again")
        self.auth(loggedIn=True, authMethod="claude.ai")
        self.assertEqual(self.answer()[1]["status"], "done")

    def test_a_dropped_connection_is_never_taken_for_a_run_that_did_not_start(self):
        self.replies(reply(QUESTION), reply(DONE), reply(DONE))
        self.start()
        with self.dropped_connection():
            code, out = self.answer()
        self.assertEqual((code, out["status"], out["turn"]), (1, "failed", 2))
        self.assertNotIn("question", out)
        self.assertNotIn("message", out)
        self.assertIn("may still be working", out["next"])
        self.assertIn(f"findstr {out['session_id']}", out["next"])
        self.refused(self.answer, "turn 1 can't be answered")
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(self.answer(turn=2)[1]["status"], "done")  # the documented way to carry on
        self.assertNotIn("You asked the owner", self.calls()[2]["prompt"])

    def test_a_dropped_first_turn_keeps_its_session(self):
        self.replies(reply(DONE))
        with self.dropped_connection():
            out = self.start()[1]
        self.assertEqual(out["status"], "failed")
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["session_id"], out["session_id"])
        self.assertIn(out["session_id"], self.calls()[0]["args"])

    def test_an_outcome_that_cannot_be_saved_is_still_printed(self):
        self.replies(reply(QUESTION), reply(DONE))
        with self.failing_save(), self.assertRaises(PermissionError):
            self.start()
        self.assertEqual(json.loads(self.printed)["question"], QUESTION["question"])
        self.assertEqual(self.answer()[1]["status"], "done")

    def test_an_outcome_that_cannot_be_printed_is_still_saved(self):
        self.replies(reply(QUESTION))
        with mock.patch("builtins.print", side_effect=BrokenPipeError), self.assertRaises(BrokenPipeError):
            self.start()
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["question"], QUESTION["question"])

    def test_a_turn_that_ends_late_never_overwrites_the_next_one(self):
        self.replies(reply(QUESTION))
        real, later = relay.run_turn, {"turn": 3, "status": "question", "question": "And the door?"}

        def late(state, prompt):
            out = real(state, prompt)
            self.state.write_text(json.dumps(later), encoding="utf-8")
            return out
        with mock.patch.object(relay, "run_turn", late):
            self.start()
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8")), later)

    def test_an_answer_that_could_not_be_recorded_can_be_sent_again(self):
        self.replies(reply(QUESTION), reply(DONE))
        self.start()
        with self.failing_save(), self.assertRaises(PermissionError):
            self.answer()
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.answer()[1]["status"], "done")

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

    def test_an_earlier_run_never_blocks_a_new_one_at_the_same_path(self):
        self.replies(reply(QUESTION), reply(DONE), reply(QUESTION), reply(DONE))
        for _ in range(2):
            self.start()
            self.assertEqual(self.answer()[1]["status"], "done")
            self.state.unlink()


class Refusals(RelayCase):
    def test_a_variable_that_could_bill_the_api_is_refused(self):
        self.replies(reply(DONE))
        for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_FEDERATION_RULE_ID",
                    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CONFIG_DIR"):
            with self.subTest(var), mock.patch.dict(os.environ, {var: "secret-value"}):
                self.refused(self.start, f"{var} in the ")
                self.assertIn("environment", self.printed_refusal)
                self.assertIn("so each must be removed where it is set", self.printed_refusal)
                self.assertNotIn("secret-value", self.printed_refusal)
                self.assertNotIn("--model", self.printed_refusal)
        with mock.patch.dict(os.environ, {"ANTHROPIC_MODEL": "secret-value"}):
            self.refused(self.start, "ANTHROPIC_MODEL can't bill by itself but is refused with the rest: "
                                     "to choose a model, pass --model to headless-relay instead")
            self.assertNotIn("secret-value", self.printed_refusal)
        for folder, name in ((self.home, "settings.json"), (self.dir, "settings.json"),
                             (self.dir, "settings.local.json")):
            with self.subTest(folder=folder.name, name=name):
                f = folder / ".claude" / name
                f.parent.mkdir(exist_ok=True)
                f.write_text(json.dumps({"env": {"ANTHROPIC_API_KEY": "x"}}), encoding="utf-8-sig")
                self.refused(self.start, f"ANTHROPIC_API_KEY in the env block of {f}")
                # A name no real machine sets in its Windows environment variables, so the registry lookup
                # finds it only in this session's environment.
                only_here = "ANTHROPIC_RELAY_TEST_1759"
                f.write_text(json.dumps({"env": {only_here: "x"}}), encoding="utf-8")
                with mock.patch.dict(os.environ, {only_here: "x", "CLAUDE_CODE_USE_RELAY_TEST_1759": "x"}):
                    session = ("the ssh session's environment, not the Windows user or system environment variables"
                               if os.name == "nt" else "the environment")
                    self.refused(self.start, f"CLAUDE_CODE_USE_RELAY_TEST_1759 in {session}")
                    self.refused(self.start, f"{only_here} in {session}")
                    self.assertIn(f" and in the env block of {f}", self.printed_refusal)
                f.write_text("{", encoding="utf-8")
                self.refused(self.start, "to check billing")
                f.unlink()
        self.assertEqual(self.calls(), [])

    def test_a_sign_in_other_than_the_plan_is_refused(self):
        self.replies(reply(DONE))
        for status in ({"loggedIn": False, "authMethod": "claude.ai"}, {"loggedIn": True, "authMethod": "api_key"}, {},
                       {"loggedIn": True, "authMethod": "claude.ai", "apiKeySource": "apiKeyHelper"}):
            with self.subTest(status):
                self.auth(**status)
                self.refused(self.start, "does not show that a claude.ai plan")
        self.auth(loggedIn=True, authMethod="claude.ai")
        profile = pathlib.Path(self.home, "Anthropic", "configs", "work.json")
        profile.parent.mkdir(parents=True)
        profile.write_text("{}", encoding="utf-8")
        self.refused(self.start, "an Anthropic profile")
        self.assertEqual(self.calls(), [])

    def test_a_host_cannot_be_an_ssh_option(self):
        for host in ("-oProxyCommand=calc", "a b", "", "me@-x"):
            with self.subTest(host):
                self.refused(lambda: self.run_relay("start", f"--host={host}", "--cwd", self.dir, "--brief-file",
                                                    self.dir / "brief.md", "--state", self.state), "not a host name")
        self.assertFalse(self.state.exists())

    def test_a_model_cannot_carry_a_command(self):
        self.replies(reply(DONE))
        for model in ("opus&calc", "opus>x", "-x", "a b", "%PATH%"):
            with self.subTest(model):
                self.refused(lambda: self.start(f"--model={model}"), "not a model name")
        self.start("--model", "opus[1m]")
        self.assertEqual(self.calls()[0]["args"][-2:], ["--model", "opus[1m]"])

    def test_an_empty_brief_or_answer_is_refused(self):
        self.replies(reply(QUESTION))
        self.start()
        (self.dir / "answer.txt").write_text(" \n", encoding="utf-8")
        self.refused(self.answer, "the answer is empty")
        self.state.unlink()
        (self.dir / "brief.md").write_text("\n", encoding="utf-8")
        self.refused(self.start, "the brief is empty")
        self.assertEqual(len(self.calls()), 1)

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
