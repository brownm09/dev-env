#!/usr/bin/env python3
"""Tests for stop-waiting-link-check.py, the block-once wait-link check (dev-env#1650, #1651).

Required when changing claude/scripts/stop-waiting-link-check.py.
Run: py -3 claude/scripts/tests/test_stop_waiting_link_check.py

Pure-helper cases pin what is flagged (a wait in a session, a Terminal tab, Switchyard or a PR
with no link, in text, an AskUserQuestion question, or the wrap_up recap) and what is not (a
linked wait, a Switchyard command, unrelated prose, a quoted title, "no session is waiting", a
future wait, a wait only inside fenced code, an earlier turn's wait, a question dialog, this
session's or the writer's own wait). The scorer entry point is pinned to the hook's decision. Subprocess cases run the
real hook on a synthetic transcript and pin that a flag exits 2 with an ASCII stderr message and
a ledger line, that a re-fired Stop, a "skip wait-link" prompt and a linked wait exit 0
silently, and that bad stdin fails open. These are hand-written examples of the calibrated categories; the calibration itself, on
real messages, is experiments/2026-12-waiting-link-calibration/ (score a pattern change on a newly
labeled corpus, dev-env#1780).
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


def test_question_surface_not_flagged():
    # A question dialog is the writer's own ask: 10 false flags and no hits in calibration.
    q = {"questions": [{"question": "The child session is asking you about units. Proceed?",
                        "options": [{"label": "Yes", "description": "go"}]}]}
    assert _flags([_user("go"), _tool("AskUserQuestion", q)]) == []
    assert mod.wait_without_link("The child session needs your answer.", "question") is None


def test_wait_without_link_matches_missing_link():
    # The scorer's entry point and the hook make the same decision on a text surface.
    for text in ("The child session needs your answer.", "Nothing waits on you.",
                 "[X](#local_0123abcd-0000) needs your answer."):
        hit = mod.missing_link(text)
        assert mod.wait_without_link(text) == (hit[0] if hit else None), text


def test_child_session_terminal_wait_needs_session_link():
    t = "The child session needs you to type the token in the terminal tab [t](#terminal/c1)."
    hit = mod.missing_link(t)
    assert hit and "#local_" in hit[1], hit


def test_no_session_but_pr_sign_off_flagged():
    assert mod.missing_link("No session waits on you, but the PR needs your sign-off.")


def test_quoted_subject_does_not_set_kind():
    t = "The \N{LEFT DOUBLE QUOTATION MARK}Grouping session\N{RIGHT DOUBLE QUOTATION MARK} PR needs your sign-off at https://github.com/o/r/pull/3."
    assert mod.missing_link(t) is None


def test_unlinked_wait_in_recap():
    f = _flags([_user("go"), _tool("mcp__ccd_turn__wrap_up",
                                   {"recap": "Two sessions are awaiting your sign-off."})])
    assert [x["surface"] for x in f] == ["recap"], f


def test_needs_input_state_word():
    f = _flags([_user("status?"), _text("Session body-meas is needs_input.")])
    assert len(f) == 1, f


def test_terminal_tab_wait_without_tab_link():
    t = ("Please type the brownm09-switchyard token at the hidden prompt in the Terminal tab "
         "**Switchyard token resume 4** in this session.")
    f = _flags([_user("s"), _text(t)])
    assert len(f) == 1 and "#terminal/" in f[0]["needs"], f


def test_terminal_tab_wait_with_only_session_link_flagged():
    t = ("[Manager](#local_0123abcd-0000-0000-0000-000000000000): Switchyard still waits for the "
         "token in Terminal tab c1.")
    assert len(_flags([_user("s"), _text(t)])) == 1


def test_session_wait_with_only_pr_url_flagged():
    t = ("The physique session waits for your sign-off on "
         "https://github.com/merickvaughn/lifting-logbook/pull/2495.")
    f = _flags([_user("s"), _text(t)])
    assert len(f) == 1 and "#local_" in f[0]["needs"], f


def test_prs_by_number_only_flagged():
    f = _flags([_user("s"), _text("Eight PRs now wait for your sign-off: #2479, #2487 and #2498.")])
    assert len(f) == 1, f


def test_escalations_need_you_flagged():
    assert len(_flags([_user("s"), _text("Three escalations on run-e1067741 still need you.")])) == 1


def test_manager_wait_flagged():
    t = "The manager hasn't read the hand-over yet: it's waiting on you."
    assert len(_flags([_user("s"), _text(t)])) == 1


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


def test_terminal_tab_link_satisfies():
    t = "Switchyard waits for the token in [Switchyard token resume 4](#terminal/c4)."
    assert _flags([_user("s"), _text(t)]) == []


def test_pr_wait_with_session_link_satisfies():
    t = ("[Macrocycle page](#local_521f1d68-6876-43dd-a833-afc291be0b57) is still waiting for "
         "your sign-offs.")
    assert _flags([_user("s"), _text(t)]) == []


def test_pr_url_satisfies_pr_wait():
    t = "PR https://github.com/brownm09/dev-env/pull/1706 waits for your sign-off."
    assert _flags([_user("s"), _text(t)]) == []


def test_no_session_waiting_not_flagged():
    for t in ("No session is waiting on you.", "Nothing is waiting on you from this run."):
        assert _flags([_user("s"), _text(t)]) == [], t


def test_future_wait_not_flagged():
    for t in ("The merge will wait for your approval once CI is green.",
              "It waits for CI, then needs your sign-off.",
              "Overnight runs now notify you when a sign-off waits on you."):
        assert _flags([_user("s"), _text(t)]) == [], t


def test_next_message_start_not_flagged():
    t = "The app refused the start, so the session waits for your next message here."
    assert _flags([_user("s"), _text(t)]) == []


def test_quoted_title_not_flagged():
    t = 'Step 4\'s "Waiting on you" list now leads with each session.'
    assert _flags([_user("s"), _text(t)]) == []


def test_this_session_sign_off_with_pr_url_not_flagged():
    t = ("Merging https://github.com/merickvaughn/lifting-logbook/pull/2415 waits on your sign-off "
         "in this session.")
    assert _flags([_user("s"), _text(t)]) == []


def test_switchyard_session_with_command_not_flagged():
    assert mod.missing_link("The Switchyard session needs your answer: run `switchyard answer 12 yes`.") is None


def test_this_session_wait_not_flagged():
    assert mod.missing_link("This session needs your approval to merge.") is None


def test_first_person_wait_not_flagged():
    assert mod.missing_link("I need you to approve this merge.") is None
    assert mod.missing_link("I'm waiting on you to choose: merge now or hold?") is None


def test_this_pr_and_spaced_this_session_not_flagged():
    assert mod.missing_link("Does this PR need your review?") is None
    assert mod.missing_link("this  session needs your approval to merge.") is None


def test_clause_after_semicolon_still_read():
    assert mod.missing_link("None of these PRs need your review; the child session needs your answer.")


def test_open_a_terminal_not_flagged():
    assert mod.missing_link("Open a terminal and type the token.") is None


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


def test_e2e_flag_blocks_once_with_ascii_message_and_ledger():
    with tempfile.TemporaryDirectory() as tmp:
        tp = _transcript(tmp, [_user("s"), _text("The child session \N{EM DASH} Grouping \N{EM DASH} needs your answer.")])
        r = _run(json.dumps({"session_id": SID, "transcript_path": str(tp)}), Path(tmp) / "l")
        assert r.returncode == 2 and r.stdout == "", r
        assert r.stderr.startswith("[wait-link]") and "#local_" in r.stderr, r.stderr
        assert r.stderr.isascii() and "- In your message:" in r.stderr, r.stderr
        lines = (Path(tmp) / "l" / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
        row = json.loads(lines[0])
        assert len(lines) == 1 and row["session_id"] == SID and row["surface"] == "text", lines
        assert set(row) == {"ts", "session_id", "surface", "segment"}, row


def test_e2e_refired_stop_writes_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        tp = _transcript(tmp, [_user("s"), _text("The child session needs your answer.")])
        payload = {"session_id": SID, "transcript_path": str(tp), "stop_hook_active": True}
        r = _run(json.dumps(payload), Path(tmp) / "l")
        assert r.returncode == 0 and r.stderr == "" and not (Path(tmp) / "l").exists(), r


def test_e2e_skip_phrase_in_prompt_writes_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        tp = _transcript(tmp, [_user("Skip wait-link this turn"), _text("The child session needs your answer.")])
        r = _run(json.dumps({"session_id": SID, "transcript_path": str(tp)}), Path(tmp) / "l")
        assert r.returncode == 0 and r.stderr == "" and not (Path(tmp) / "l").exists(), r


def _meta(text):
    rec = _user(text)
    rec["isMeta"] = True
    return rec


def test_session_message_starts_a_new_turn():
    # dev-env#1790: a cross-session message is an isMeta user record, and the turn it starts
    # must not reach back to re-scan an earlier turn's recap.
    old = _tool("mcp__ccd_turn__wrap_up", {"recap": "dev-env#1759's sign-off is waiting on you."})
    records = [_user("go"), old, _tool_result(),
               _meta("Another Claude session sent a message: <cross-session-message>done</cross-session-message>"),
               _text("Noted; nothing new waits on you.")]
    assert _flags(records) == []


def test_skill_body_mid_turn_does_not_split_the_turn():
    # A skill's body is an isMeta record right after the Skill tool's result: still the same
    # turn, so the text before it is scanned and the typed prompt is still read.
    records = [_user("go"), _text("The child session needs your answer."),
               _tool("Skill", {"skill": "review"}), _tool_result(),
               _meta("Base directory for this skill: C:/x"), _text("Done.")]
    assert [x["surface"] for x in _flags(records)] == ["text"]
    turn, prompt = mod.split_turn(list(reversed(
        [_user("skip wait-link"), _tool("Skill", {}), _tool_result(), _meta("Base directory")])))
    assert prompt == "skip wait-link", prompt


def test_e2e_session_message_turn_does_not_reflag_old_recap():
    old = _tool("mcp__ccd_turn__wrap_up", {"recap": "dev-env#1759's sign-off is waiting on you."})
    with tempfile.TemporaryDirectory() as tmp:
        tp = _transcript(tmp, [_user("go"), old, _tool_result(),
                               _meta("<task-notification>finished</task-notification>"),
                               _text("The background run finished.")])
        r = _run(json.dumps({"session_id": SID, "transcript_path": str(tp)}), Path(tmp) / "l")
        assert r.returncode == 0 and r.stderr == "", r


def test_e2e_skip_phrase_in_session_message_does_not_skip():
    # Only text the user typed turns the check off, not another session's message.
    with tempfile.TemporaryDirectory() as tmp:
        tp = _transcript(tmp, [_meta("Another Claude session sent a message: skip wait-link"),
                               _text("The child session needs your answer.")])
        r = _run(json.dumps({"session_id": SID, "transcript_path": str(tp)}), Path(tmp) / "l")
        assert r.returncode == 2, r


def test_e2e_pr_only_message_does_not_ask_to_lead_with_session_link():
    with tempfile.TemporaryDirectory() as tmp:
        tp = _transcript(tmp, [_user("s"), _text("PRs 12 and 13 wait on your sign-off.")])
        r = _run(json.dumps({"session_id": SID, "transcript_path": str(tp)}), Path(tmp) / "l")
        assert r.returncode == 2 and "leading with the session link" not in r.stderr, r.stderr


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
