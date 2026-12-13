#!/usr/bin/env python3
"""Tests for stop-waiting-link-check.py, the ledger-only wait-link check (dev-env#1650).

Required when changing claude/scripts/stop-waiting-link-check.py.
Run: py -3 claude/scripts/tests/test_stop_waiting_link_check.py

Pure-helper cases pin what is flagged (a wait in a session or Switchyard with no link, in text,
an AskUserQuestion question, or the wrap_up recap) and what is not (a linked wait, a Switchyard
command, unrelated prose, a wait only inside fenced code, an earlier turn's wait). Subprocess
cases run the real hook on a synthetic transcript and pin that it always exits 0 with no output,
writes the ledger only when it flags, and fails open on bad stdin. The fixtures are hand-written
examples, not a calibration corpus: the check stays advisory until one exists.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(HERE))

from _heartbeat_isolation import isolate_heartbeat  # noqa: E402

isolate_heartbeat()

HOOK = SCRIPTS / "stop-waiting-link-check.py"
_spec = importlib.util.spec_from_file_location("waiting_link", HOOK)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

SID = "local_1d7be731-43d2-4690-85c7-34687659a187"


def _user(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def _tool_result():
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}}


def _text(text):
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "text", "text": text}]}}


def _tool(name, inp):
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": name, "input": inp}]}}


def _flags(records):
    return mod.flags(mod.final_turn(list(reversed(records))))


# --- what is flagged ------------------------------------------------------------

def test_unlinked_session_wait_in_text():
    f = _flags([_user("status?"), _text("The grouping session needs your answer before it can go on.")])
    assert [x["surface"] for x in f] == ["text"], f


def test_unlinked_switchyard_wait_in_text():
    f = _flags([_user("status?"), _text("Switchyard is waiting on you for run 9f5e819a.")])
    assert len(f) == 1, f


def test_unlinked_wait_in_question():
    q = {"questions": [{"question": "The child session is asking you about units. Proceed?",
                        "options": [{"label": "Yes", "description": "go"}]}]}
    f = _flags([_user("go"), _tool("AskUserQuestion", q)])
    assert [x["surface"] for x in f] == ["question"], f


def test_unlinked_wait_in_recap():
    f = _flags([_user("go"), _tool("mcp__ccd_turn__wrap_up",
                                   {"recap": "Two sessions are awaiting your sign-off."})])
    assert [x["surface"] for x in f] == ["recap"], f


def test_needs_input_state_word():
    f = _flags([_user("status?"), _text("Session body-meas is needs_input.")])
    assert len(f) == 1, f


def test_turn_after_tool_results_still_scanned():
    f = _flags([_user("status?"), _tool("Bash", {"command": "ls"}), _tool_result(),
                _text("The session needs your decision.")])
    assert len(f) == 1, f


# --- what is not ----------------------------------------------------------------

def test_session_link_satisfies():
    t = "The [Grouping](#local_00000000-0000-0000-0000-000000000003) session needs your answer."
    assert _flags([_user("s"), _text(t)]) == []


def test_pr_url_satisfies():
    t = "Switchyard is waiting on you: merge https://github.com/merickvaughn/lifting-logbook/pull/1847"
    assert _flags([_user("s"), _text(t)]) == []


def test_switchyard_command_satisfies():
    t = "Switchyard's escalation is waiting on you. Run `switchyard answer esc-12 retry`."
    assert _flags([_user("s"), _text(t)]) == []


def test_unrelated_prose_not_flagged():
    t = "The tests need your review of the fixture names. I opened the session file."
    assert _flags([_user("s"), _text(t)]) == []


def test_wait_without_session_subject_not_flagged():
    assert _flags([_user("s"), _text("This needs your approval before I push.")]) == []


def test_wait_inside_fence_not_flagged():
    t = "Example:\n```\nThe session needs your answer.\n```\nDone."
    assert _flags([_user("s"), _text(t)]) == []


def test_earlier_turn_not_flagged():
    recs = [_user("a"), _text("The session needs your answer."), _user("b"), _text("All done.")]
    assert _flags(recs) == []


def test_sidechain_not_flagged():
    rec = _text("The session needs your answer.")
    rec["isSidechain"] = True
    assert _flags([_user("s"), rec]) == []


def test_malformed_records_do_not_raise():
    assert _flags([_user("s"), {"type": "assistant", "message": None}, 42, _text("ok")]) == []


# --- end to end -----------------------------------------------------------------

def _run(stdin_text, ledger_dir):
    env = dict(os.environ, WAITING_LINK_LEDGER_DIR=str(ledger_dir))
    return subprocess.run([sys.executable, str(HOOK)], input=stdin_text, capture_output=True,
                          text=True, encoding="utf-8", env=env, timeout=60)


def _transcript(tmp, records):
    p = Path(tmp) / "t.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return p


def test_e2e_flag_writes_ledger_and_exits_0():
    with tempfile.TemporaryDirectory() as tmp:
        tp = _transcript(tmp, [_user("s"), _text("The child session needs your answer.")])
        r = _run(json.dumps({"session_id": SID, "transcript_path": str(tp)}), Path(tmp) / "l")
        assert r.returncode == 0 and r.stdout == "" and r.stderr == "", r
        lines = (Path(tmp) / "l" / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
        row = json.loads(lines[0])
        assert len(lines) == 1 and row["session_id"] == SID and row["surface"] == "text", lines


def test_e2e_refired_stop_writes_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        tp = _transcript(tmp, [_user("s"), _text("The child session needs your answer.")])
        payload = {"session_id": SID, "transcript_path": str(tp), "stop_hook_active": True}
        r = _run(json.dumps(payload), Path(tmp) / "l")
        assert r.returncode == 0 and not (Path(tmp) / "l").exists(), r


def test_e2e_linked_writes_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        tp = _transcript(tmp, [_user("s"), _text("[X](#local_0123abcd-0000) needs your answer.")])
        r = _run(json.dumps({"session_id": SID, "transcript_path": str(tp)}), Path(tmp) / "l")
        assert r.returncode == 0 and not (Path(tmp) / "l").exists(), r


def test_e2e_bad_stdin_fails_open():
    with tempfile.TemporaryDirectory() as tmp:
        for stdin in ("", "not json", json.dumps({"transcript_path": str(Path(tmp) / "none")})):
            r = _run(stdin, Path(tmp) / "l")
            assert r.returncode == 0 and r.stdout == "", (stdin, r)


def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception as e:  # noqa: BLE001 -- report every failure, keep going
            failed += 1
            print(f"FAIL {name}: {e!r}")
    print(f"Tests: {len(tests) - failed} passed, 0 skipped, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
