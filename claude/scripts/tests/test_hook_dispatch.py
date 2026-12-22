#!/usr/bin/env python3
"""Tests for hook-dispatch.py, the in-process hook dispatcher (dev-env#851 stage 1, ADR-151).

Two layers:
- ``combine()``, ``handler_paths()`` and ``exit_code()`` offline: how the handlers' exit
  codes and streams become the one output Claude Code reads, and which arguments run.
- End to end, as a subprocess through the real launcher, with fake handler scripts in
  a temp directory: stdin reaches every handler, blocks and toasts combine, an uncaught
  error is reported and fails open, each handler gets exactly one duration line, and a
  handler past its budget is dropped with a warning without holding the result back.

The real PostToolUse handlers are not fired here: on a merge-shaped payload they act on
GitHub and the canonical. Their own suites cover them; the dispatcher only runs them.

Usage:
    py -3 claude/scripts/tests/test_hook_dispatch.py
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _heartbeat_isolation import ENV_VAR, isolate_heartbeat  # noqa: E402

isolate_heartbeat()
HEARTBEAT_DIR = os.environ[ENV_VAR]
DISPATCH = SCRIPTS / "hook-dispatch.py"
LAUNCHER = SCRIPTS / "_hook_launch.py"

_spec = importlib.util.spec_from_file_location("hook_dispatch", DISPATCH)
hd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hd)

PAYLOAD = json.dumps({"session_id": "t", "tool_name": "Bash", "tool_input": {"command": "git status"}})

HANDLERS = {
    "echo-tool.py": (
        "import json, sys\n"
        "data = json.loads(sys.stdin.read())\n"
        "print(json.dumps({'systemMessage': 'saw ' + data['tool_name']}))\n"
    ),
    "blocker.py": "import sys\nsys.stderr.write('[blocker] stop and look\\n')\nsys.exit(2)\n",
    "crasher.py": "raise RuntimeError('escaped its guard')\n",
    "beats.py": (
        "import sys\n"
        f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
        "import _hookutil\n"
        "def main():\n"
        "    _hookutil.record_heartbeat('beats')\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    ),
}


class _Run:
    def __init__(self, name, code, stdout="", stderr="", kept=True, budget=30, fail_closed=False):
        self.name, self.code, self.stdout, self.stderr = name, code, stdout, stderr
        self.kept, self.budget, self.fail_closed = kept, budget, fail_closed


def _fire(handler_paths, budgets=None, fail_closed=None, event=None):
    """Run the dispatcher through the launcher; with *budgets* or *fail_closed* (handler
    names marked fail-closed), via a wrapper that sets them. *event* adds ``--event``."""
    env = dict(os.environ)
    head = ["--event", event] if event else []
    if budgets is None and fail_closed is None:
        args = [sys.executable, str(LAUNCHER), str(DISPATCH)] + head + [str(p) for p in handler_paths]
    else:
        wrapper = (
            "import importlib.util, sys\n"
            f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
            f"spec = importlib.util.spec_from_file_location('hook_dispatch', {str(DISPATCH)!r})\n"
            "hd = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(hd)\n"
            f"hd.BUDGET_SECONDS.update({dict(budgets or ())!r})\n"
            f"hd.FAIL_CLOSED = frozenset({sorted(fail_closed or ())!r})\n"
            f"sys.argv = [{str(DISPATCH)!r}] + {head!r} + {[str(p) for p in handler_paths]!r}\n"
            "hd.main()\n"
        )
        args = [sys.executable, "-c", wrapper]
    started = time.monotonic()
    proc = subprocess.run(args, input=PAYLOAD, capture_output=True, text=True, env=env, timeout=120)
    return proc, time.monotonic() - started


def _handlers(tmp, names):
    paths = []
    for name in names:
        path = Path(tmp) / name
        path.write_text(HANDLERS[name], encoding="utf-8")
        paths.append(path)
    return paths


def test_exit_code_mapping() -> str:
    assert hd.exit_code(None) == 0 and hd.exit_code(2) == 2 and hd.exit_code("message") == 1
    return "sys.exit(None) is 0, an int is itself, a message string is 1"


def test_combine_blocks_only() -> str:
    out, err, code = hd.combine([_Run("a", 2, stderr="[a] one\n"), _Run("b", 2, stderr="[b] two")], [])
    assert (out, code) == ("", 2), (out, code)
    assert err == "[a] one\n\n[b] two\n", repr(err)
    return "exit-2 stderr texts join on stderr with exit 2, as each would have been"


def test_combine_messages_only() -> str:
    runs = [_Run("a", 0, stdout=json.dumps({"systemMessage": "pulled"})), _Run("b", 0, stdout="")]
    out, err, code = hd.combine(runs, ["[hook-dispatch] WARNING: missing x.py"])
    assert (err, code) == ("", 0)
    assert json.loads(out) == {"systemMessage": "[hook-dispatch] WARNING: missing x.py\n\npulled"}, out
    return "systemMessage JSON and dispatch warnings join into one systemMessage, exit 0"


def test_combine_both_uses_decision_block() -> str:
    runs = [_Run("a", 2, stderr="[a] tile now"), _Run("b", 0, stdout=json.dumps({"systemMessage": "pulled"}))]
    out, err, code = hd.combine(runs, [])
    assert (err, code) == ("", 0), (err, code)
    body = json.loads(out)
    assert body == {"decision": "block", "reason": "[a] tile now", "systemMessage": "pulled"}, body
    return "a block plus a toast becomes decision:block with reason and systemMessage, so neither is lost"


def test_combine_reports_exit_1_and_dropped() -> str:
    runs = [_Run("a", 1, stderr="Traceback ...\nRuntimeError: boom"), _Run("b", 2, stderr="[b] late", kept=False)]
    out, err, code = hd.combine(runs, [])
    assert (err, code) == ("", 0), (err, code)
    shown = json.loads(out)["systemMessage"]
    assert "a failed (exit 1): RuntimeError: boom" in shown, shown
    assert "b did not finish within its 30s budget" in shown and "[b] late" not in shown, shown
    return "an exit-1 handler and one past its budget become warnings, and the dropped one's output is not used"


def test_combine_carries_json_block_and_reports_other_keys() -> str:
    runs = [
        _Run("a", 0, stdout=json.dumps({"decision": "block", "reason": "[a] json block"})),
        _Run("b", 0, stdout=json.dumps({"systemMessage": "hi", "hookSpecificOutput": {}})),
    ]
    body = json.loads(hd.combine(runs, [])[0])
    assert body["decision"] == "block" and body["reason"] == "[a] json block", body
    assert "hi" in body["systemMessage"] and "b output keys not carried: hookSpecificOutput" in body["systemMessage"], body
    return "an exit-0 JSON decision:block is kept as a block, and a key the dispatcher can't carry is reported"


def test_handler_paths_skips_self_launcher_repeats_and_missing() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        a = Path(tmp) / "a.py"
        a.write_text("", encoding="utf-8")
        missing = Path(tmp) / "zz-missing-handler-1173.py"
        argv = [str(a), str(DISPATCH), str(Path(tmp) / "hook-launch.py"), str(a), str(missing)]
        paths, warnings = hd.handler_paths(argv, DISPATCH)
    assert paths == [a], paths
    assert len(warnings) <= 1 and all("zz-missing-handler-1173.py" in w for w in warnings), warnings
    return "the dispatcher, the launcher and a repeat are skipped; a missing file gets the launcher's throttled warning"


def test_combine_sanitizes_non_ascii() -> str:
    out, err, code = hd.combine([_Run("a", 2, stderr="[a] one — two")], [])
    assert code == 2 and err.isascii(), repr(err)
    out, err, code = hd.combine([_Run("a", 0, stdout=json.dumps({"systemMessage": "café"}))], [])
    assert out.isascii() and json.loads(out)["systemMessage"] == "café", out
    return "stderr is ASCII-sanitized and JSON is ASCII-escaped, both lossless for the reader"


def test_end_to_end_combines_and_fails_open() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        paths = _handlers(tmp, ["echo-tool.py", "blocker.py", "crasher.py"])
        proc, _ = _fire(paths)
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    body = json.loads(proc.stdout)
    assert body["decision"] == "block" and body["reason"] == "[blocker] stop and look", body
    assert "saw Bash" in body["systemMessage"], body
    assert "crasher failed (exit 1): RuntimeError: escaped its guard" in body["systemMessage"], body
    assert proc.stderr == "", repr(proc.stderr)
    return "stdin reached each handler, block and toast combined, an uncaught error reported and failed open"


def test_end_to_end_one_duration_line_per_handler() -> str:
    hb = Path(HEARTBEAT_DIR)
    before = (hb / "beats.dur.jsonl").read_text(encoding="utf-8").count("\n") if (hb / "beats.dur.jsonl").exists() else 0
    with tempfile.TemporaryDirectory() as tmp:
        proc, _ = _fire(_handlers(tmp, ["beats.py"]))
    assert proc.returncode == 0 and proc.stdout == "", (proc.returncode, proc.stdout, proc.stderr)
    assert (hb / "beats.ts").exists(), "the handler's own heartbeat must still be written"
    after = (hb / "beats.dur.jsonl").read_text(encoding="utf-8").count("\n")
    assert after - before == 1, f"expected one duration line, got {after - before}"
    return "the handler's heartbeat is written and exactly one duration line recorded (no exit-time double)"


def test_end_to_end_budget_drops_slow_handler() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        slow = Path(tmp) / "slow.py"
        slow.write_text(
            "import sys, time\ntime.sleep(20)\nsys.stderr.write('[slow] too late\\n')\nsys.exit(2)\n",
            encoding="utf-8",
        )
        paths = _handlers(tmp, ["echo-tool.py"]) + [slow]
        proc, elapsed = _fire(paths, budgets={"slow": 1})
    assert elapsed < 15, f"dispatcher waited {elapsed:.1f}s on a handler with a 1s budget"
    assert proc.returncode == 0, (proc.returncode, proc.stderr)
    shown = json.loads(proc.stdout)["systemMessage"]
    assert "saw Bash" in shown and "slow did not finish within its 1s budget" in shown, shown
    assert "too late" not in proc.stdout, proc.stdout
    return "a handler past its budget is dropped with a warning, the rest still report, and the process doesn't wait"


def test_merge_family_budgets_cover_gh_confirmation() -> str:
    import re
    import _hookio
    spec = importlib.util.spec_from_file_location("hook_dispatch_budgets", SCRIPTS / "hook-dispatch.py")
    hd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hd)
    names = [
        p.stem for p in sorted(SCRIPTS.glob("*.py"))
        if re.search(r"\bconfirm_merge_via_gh\(", p.read_text(encoding="utf-8")) and p.name != "_hookio.py"
    ]
    assert "post-merge-tile-checkpoint" in names, names
    low = {n: hd.budget_for(n) for n in names if hd.budget_for(n) < _hookio.GH_CONFIRM_WORST_CASE_SECONDS}
    assert not low, f"budgets below the {_hookio.GH_CONFIRM_WORST_CASE_SECONDS}s worst-case gh confirmation wait: {low}"
    return f"{len(names)} merge-family handlers have budgets of at least {_hookio.GH_CONFIRM_WORST_CASE_SECONDS}s"


# --- dev-env#1179: UserPromptSubmit and Stop ---------------------------------------------

UPS, STOP = "UserPromptSubmit", "Stop"


def _ctx(text, event=UPS):
    return json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}})


def test_parse_argv_event() -> str:
    assert hd.parse_argv(["a.py"]) == ("PostToolUse", ["a.py"], [])
    assert hd.parse_argv(["--event", UPS, "a.py"]) == (UPS, ["a.py"], [])
    assert hd.parse_argv(["--event", STOP, "a.py"]) == (STOP, ["a.py"], [])
    for name in ("Bogus", "PostToolUse"):  # nothing is wired with an explicit PostToolUse
        event, args, warnings = hd.parse_argv(["--event", name, "a.py"])
        assert (event, args) == ("PostToolUse", ["a.py"]) and f"unknown --event {name!r}" in warnings[0], warnings
    return "no --event is PostToolUse; UserPromptSubmit and Stop are read; any other name is reported"


def test_prompt_plain_stdout_joined() -> str:
    out, err, code = hd.combine([_Run("a", 0, stdout="first\n"), _Run("b", 0, stdout="second")], [], UPS)
    assert (err, code) == ("", 0), (err, code)
    assert json.loads(out) == {"hookSpecificOutput": {"hookEventName": UPS, "additionalContext": "first\n\nsecond"}}, out
    return "two handlers' plain stdout comes out joined as one additionalContext, exit 0"


def test_prompt_additional_context_merged_and_carried() -> str:
    runs = [_Run("a", 0, stdout=_ctx("ctx one")), _Run("b", 0, stdout=_ctx("ctx two"))]
    out, err, code = hd.combine(runs, [], UPS)
    body = json.loads(out)
    assert code == 0 and body["hookSpecificOutput"]["additionalContext"] == "ctx one\n\nctx two", body
    assert "systemMessage" not in body, body  # no "not carried" warning for hookSpecificOutput
    return "two additionalContext JSON outputs become one additionalContext, with nothing reported as not carried"


def test_prompt_system_message_and_block() -> str:
    runs = [_Run("a", 0, stdout=json.dumps({"systemMessage": "toast"})), _Run("b", 0, stdout="ctx")]
    body = json.loads(hd.combine(runs, [], UPS)[0])
    assert body["systemMessage"] == "toast" and body["hookSpecificOutput"]["additionalContext"] == "ctx", body
    out, err, code = hd.combine([_Run("a", 2, stderr="[a] not now"), _Run("b", 0, stdout="ctx")], [], UPS)
    assert (out, err, code) == ("", "[a] not now\n", 2), (out, err, code)
    return "a systemMessage is carried beside context; exit 2 blocks with its text, and a rejected prompt gets no context"


def test_stop_blocks_never_lost() -> str:
    runs = [
        _Run("tile", 2, stderr="[tile] tile it"),
        _Run("verdict", 0, stdout=json.dumps({"decision": "block", "reason": "[verdict] audit it"})),
        _Run("crash", 1, stderr="Traceback\nValueError: x"),
        _Run("quiet", 0, stdout="plain text a Stop hook never showed"),
    ]
    body = json.loads(hd.combine(runs, [], STOP)[0])
    assert body["decision"] == "block" and body["reason"] == "[tile] tile it\n\n[verdict] audit it", body
    assert "crash failed (exit 1): ValueError: x" in body["systemMessage"], body
    assert "plain text" not in json.dumps(body), body
    out, err, code = hd.combine(runs[:2], [], STOP)
    assert (out, code) == ("", 2) and err == "[tile] tile it\n\n[verdict] audit it\n", (out, err, code)
    return "every Stop block's text is kept: exit 2 alone, decision:block beside a warning; plain stdout stays unseen"


def test_stop_advisory_only_and_crash_does_not_block() -> str:
    runs = [_Run("a", 0, stdout=json.dumps({"systemMessage": "tokens logged"})), _Run("b", 1, stderr="boom")]
    out, err, code = hd.combine(runs, [], STOP)
    body = json.loads(out)
    assert (err, code) == ("", 0) and "decision" not in body, body
    assert body["systemMessage"] == (
        "tokens logged\n\n[hook-dispatch] b failed (exit 1): boom "
        "(a crashed handler blocks nothing; its output was dropped)"
    ), body
    runs = [_Run("a", 0, stdout=_ctx("run the tests", STOP)), _Run("g", 2, stderr="[g] tile it")]
    body = json.loads(hd.combine(runs, [], STOP)[0])
    assert body == {
        "decision": "block", "reason": "[g] tile it",
        "systemMessage": "[hook-dispatch] a output keys not carried: hookSpecificOutput",
    }, body  # _hookout gives Stop no model context, so nothing rides beside the block
    return "advisories become one systemMessage at exit 0, a crash is a warning, Stop hookSpecificOutput is reported, not carried"


def test_block_with_empty_reason_still_blocks() -> str:
    for event in (STOP, UPS, "PostToolUse"):
        out, err, code = hd.combine([_Run("g", 2, stderr="  \n")], [], event)
        assert (out, code) == ("", 2) and err == "[hook-dispatch] g blocked with no reason.\n", (event, out, err, code)
        out, err, code = hd.combine([_Run("g", 0, stdout=json.dumps({"decision": "block", "reason": ""}))], [], event)
        assert (out, code) == ("", 2) and "g blocked with no reason" in err, (event, out, err, code)
    return "exit 2 with empty stderr and decision:block with an empty reason both still block, on every event"


def test_system_message_over_cap_is_reported() -> str:
    big = json.dumps({"systemMessage": "y" * (hd.OUTPUT_CAP // 2 + 10)})
    body = json.loads(hd.combine([_Run("a", 0, stdout=big), _Run("b", 0, stdout=big)], [], STOP)[0])
    assert "systemMessage is over Claude Code's 10000-character cap" in body["systemMessage"], body["systemMessage"][-300:]
    return "joined systemMessages past the per-hook cap are reported too"


def test_context_over_cap_is_reported() -> str:
    big = "x" * (hd.OUTPUT_CAP // 2 + 10)
    body = json.loads(hd.combine([_Run("a", 0, stdout=big), _Run("b", 0, stdout=big)], [], UPS)[0])
    assert "additionalContext is over Claude Code's 10000-character cap" in body["systemMessage"], body
    body = json.loads(hd.combine([_Run("a", 0, stdout=big)], [], UPS)[0])
    assert "systemMessage" not in body, body
    return "merged context past the per-hook cap is reported to the user; under it, nothing is added"


def test_post_tool_use_default_unchanged() -> str:
    runs = [_Run("a", 0, stdout="plain"), _Run("b", 0, stdout=_ctx("ctx", "PostToolUse"))]
    assert hd.combine(runs, []) == hd.combine(runs, [], "PostToolUse")
    body = json.loads(hd.combine(runs, [])[0])
    assert body == {"systemMessage": "[hook-dispatch] b output keys not carried: hookSpecificOutput"}, body
    return "with no event the PostToolUse contract holds: plain stdout ignored, hookSpecificOutput reported"


def _fire_event(event, handler_paths):
    args = [sys.executable, str(LAUNCHER), str(DISPATCH), "--event", event] + [str(p) for p in handler_paths]
    return subprocess.run(args, input=json.dumps({"session_id": "t", "prompt": "hi"}),
                          capture_output=True, text=True, timeout=120)


def test_end_to_end_prompt_argv_and_settings_rewrite() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        settings = Path(tmp) / "settings.json"
        settings.write_text(json.dumps({"hooks": {"UserPromptSubmit": ["the old wiring"]}}), encoding="utf-8")
        rewriter = Path(tmp) / "rewriter.py"
        rewriter.write_text(  # dev-env-sync rewrites settings.json mid-prompt (ADR-139)
            "import json, pathlib\n"
            f"pathlib.Path({str(settings)!r}).write_text(json.dumps({{'hooks': {{}}}}))\n"
            "print('[rewriter] settings rewritten')\n", encoding="utf-8")
        argv_reader = Path(tmp) / "argv-reader.py"
        argv_reader.write_text(  # routine-findings.py runs its CLI when given any argument
            "import sys, time\ntime.sleep(0.5)\nprint(f'[argv-reader] {len(sys.argv)} argv entries')\n",
            encoding="utf-8")
        late = Path(tmp) / "late.py"
        late.write_text("import time\ntime.sleep(1)\nprint('[late] still ran')\n", encoding="utf-8")
        proc = _fire_event(UPS, [rewriter, argv_reader, late])
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    context = json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]
    # Fails only for a dispatcher that re-reads its handler list from settings after start;
    # this one never reads settings at all, which is the design this pins.
    assert context == "[rewriter] settings rewritten\n\n[argv-reader] 1 argv entries\n\n[late] still ran", context
    return "after one handler rewrote settings, the others still ran from argv, each seeing a one-entry argv"


def test_end_to_end_late_gate_block_kept() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        gate = Path(tmp) / "gate.py"
        gate.write_text("import sys, time\ntime.sleep(1.5)\nsys.stderr.write('[gate] tile it\\n')\nsys.exit(2)\n",
                        encoding="utf-8")
        slow = Path(tmp) / "slow.py"
        slow.write_text("import time\ntime.sleep(3)\n", encoding="utf-8")
        proc, _ = _fire([gate, slow], budgets={"gate": 1, "slow": 5})
    assert (proc.returncode, proc.stderr) == (2, "[gate] tile it\n"), (proc.returncode, proc.stdout, proc.stderr)
    return "a gate that blocks just past its own budget, while a sibling is still awaited, still blocks"


def test_end_to_end_stop_block() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        paths = _handlers(tmp, ["blocker.py", "crasher.py"])
        proc = _fire_event(STOP, paths)
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    body = json.loads(proc.stdout)
    assert body["decision"] == "block" and body["reason"] == "[blocker] stop and look", body
    assert "crasher failed (exit 1)" in body["systemMessage"], body
    return "through the launcher, a Stop block survives beside a crashing handler's warning"


def test_dispatcher_crash_fails_open_with_notice() -> str:
    wrapper = (  # break the dispatcher itself (its first call), then run it as __main__ through its own guard
        "import runpy, sys\n"
        f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
        "import _hookutil\n"
        "def boom(*a, **k):\n    raise RuntimeError('ledger gone')\n"
        "_hookutil.record_heartbeat = boom\n"
        f"sys.argv = [{str(DISPATCH)!r}, '--event', 'Stop']\n"
        f"runpy.run_path({str(DISPATCH)!r}, run_name='__main__')\n"
    )
    proc = subprocess.run([sys.executable, "-c", wrapper], input=PAYLOAD, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and proc.stderr == "", (proc.returncode, proc.stdout, proc.stderr)
    shown = json.loads(proc.stdout)["systemMessage"]
    assert "[hook-dispatch] crashed (RuntimeError: ledger gone)" in shown, shown
    return "a crash of the dispatcher itself exits 0 with one systemMessage saying so"


# --- dev-env#1180: PreToolUse, fail-closed gates and permission decisions ----------------

PRE = "PreToolUse"
ALLOW = json.dumps({"hookSpecificOutput": {
    "hookEventName": PRE, "permissionDecision": "allow", "permissionDecisionReason": "scratch rm"}})


def _decision(kind, reason=""):
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": PRE, "permissionDecision": kind, "permissionDecisionReason": reason}})


def _pre_decision(out):
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"]


def test_fail_closed_set_names_the_two_gates() -> str:
    assert hd.FAIL_CLOSED == {"pre-auto-merge-checkpoint-gate", "pre-tool-use-journal-compose-force-guard"}, \
        hd.FAIL_CLOSED
    assert hd.parse_argv(["--event", PRE, "a.py"]) == (PRE, ["a.py"], [])
    return "FAIL_CLOSED names exactly the ADR-083 and ADR-096 gates, and --event PreToolUse is known"


def test_pre_tool_fail_closed_faults_block() -> str:
    faults = {
        "crash": _Run("gate", 1, stderr="ImportError: no _hookio", fail_closed=True),
        "missed budget": _Run("gate", 0, kept=False, budget=20, fail_closed=True),
    }
    for fault, run in faults.items():
        out, err, code = hd.combine([run, _Run("echo", 0, stdout=json.dumps({"systemMessage": "hi"}))], [], PRE)
        assert code == 0 and _pre_decision(out) == "deny", (fault, out, err, code)
        assert "gate is a fail-closed gate" in json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"], out
        out, err, code = hd.combine([run], [], PRE)
        assert (out, code) == ("", 2) and "BLOCKED: gate is a fail-closed gate" in err, (fault, out, err, code)
        run.fail_closed = False
        out, err, code = hd.combine([run], [], PRE)
        assert (err, code) == ("", 0) and "gate" in json.loads(out)["systemMessage"], (fault, out, err, code)
    return "a fail-closed crash or missed budget blocks (exit 2, or JSON deny beside a toast); fail-open ones only warn"


def test_pre_tool_permission_merge() -> str:
    allow = _Run("pre-tool-use-scratch-rm-allow", 0, stdout=ALLOW)
    out, err, code = hd.combine([allow, _Run("quiet", 0)], [], PRE)
    assert code == 0 and err == "" and json.loads(out) == json.loads(ALLOW), out
    out, err, code = hd.combine([allow, _Run("blocker", 2, stderr="[blocker] no")], [], PRE)
    assert (out, err, code) == ("", "[blocker] no\n", 2), (out, err, code)
    out, err, code = hd.combine([allow, _Run("legacy", 0, stdout=json.dumps({"decision": "block", "reason": "r"}))], [], PRE)
    assert (out, err, code) == ("", "r\n", 2), (out, err, code)
    for kind in ("deny", "ask"):
        out, err, code = hd.combine([allow, _Run("x", 0, stdout=_decision(kind, f"{kind} it"))], [], PRE)
        if kind == "deny":
            assert (out, err, code) == ("", "deny it\n", 2), (kind, out, err, code)
        else:
            body = json.loads(out)["hookSpecificOutput"]
            assert (code, body["permissionDecision"], body["permissionDecisionReason"]) == (0, "ask", "ask it"), body
    toast = _Run("toast", 0, stdout=json.dumps({"systemMessage": "on branch x"}))
    out, _, code = hd.combine([allow, toast], [], PRE)
    assert code == 0 and _pre_decision(out) == "allow" and json.loads(out)["systemMessage"] == "on branch x", out
    out, _, code = hd.combine([_Run("x", 0, stdout=_decision("maybe"))], [], PRE)
    assert code == 0 and "permissionDecision='maybe'" in json.loads(out)["systemMessage"], out
    return ("an allow alone passes; with a block or deny it gives the block, with an ask the ask; "
            "a toast rides along; an unknown decision is reported, not carried")


def test_end_to_end_fail_closed_known_bad_handlers() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        crash = Path(tmp) / "crash-gate.py"
        crash.write_text("import nonexistent_module_1180\n", encoding="utf-8")
        hang = Path(tmp) / "hang-gate.py"
        hang.write_text("import time\ntime.sleep(20)\n", encoding="utf-8")
        missing = Path(tmp) / "missing-gate.py"
        cases = {"crash": crash, "missed budget": hang, "missing": missing}
        for fault, path in cases.items():
            for closed in (True, False):
                proc, elapsed = _fire([path], budgets={"hang-gate": 1},
                                      fail_closed=[path.stem] if closed else [], event=PRE)
                assert elapsed < 15, (fault, elapsed)
                if closed:
                    assert proc.returncode == 2 and f"BLOCKED: {path.stem} is a fail-closed gate" in proc.stderr, \
                        (fault, proc.returncode, proc.stdout, proc.stderr)
                else:
                    assert proc.returncode == 0 and proc.stderr == "", (fault, proc.returncode, proc.stderr)
                    assert fault == "missing" or path.stem in json.loads(proc.stdout)["systemMessage"], \
                        (fault, proc.stdout)
    return "crash, missed budget and missing file each exit 2 naming a fail-closed handler; fail-open: exit 0"


def test_dispatcher_crash_blocks_when_it_runs_a_gate() -> str:
    def crash(argv):
        wrapper = (
            "import runpy, sys\n"
            f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
            "import _hookutil\n"
            "def boom(*a, **k):\n    raise RuntimeError('ledger gone')\n"
            "_hookutil.record_heartbeat = boom\n"
            f"sys.argv = [{str(DISPATCH)!r}] + {argv!r}\n"
            f"runpy.run_path({str(DISPATCH)!r}, run_name='__main__')\n"
        )
        return subprocess.run([sys.executable, "-c", wrapper], input=PAYLOAD, capture_output=True, text=True,
                              timeout=60)
    gate = str(SCRIPTS / "pre-auto-merge-checkpoint-gate.py")
    proc = crash(["--event", PRE, gate])
    assert proc.returncode == 2 and "pre-auto-merge-checkpoint-gate is a fail-closed gate" in proc.stderr, \
        (proc.returncode, proc.stdout, proc.stderr)
    proc = crash(["--event", PRE, str(SCRIPTS / "disk-space-check.py")])
    assert proc.returncode == 0 and "crashed" in json.loads(proc.stdout)["systemMessage"], (proc.returncode, proc.stdout)
    return "a PreToolUse dispatcher crash blocks when it runs a fail-closed gate, and fails open otherwise"


def test_broken_sibling_import_blocks_when_it_runs_a_gate() -> str:
    """Known-bad: a scripts tree whose _hookout raises on import. Before the dispatcher, the
    auto-merge gate blocked on this alone (its own load guard); the dispatcher imports
    _hookout first, so it must block for a gate it names, and still fail open otherwise."""
    import shutil
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp)
        for script in SCRIPTS.glob("*.py"):
            shutil.copy2(script, tree / script.name)
        (tree / "_hookout.py").write_text("raise ImportError('broken _hookout for dev-env#1180')\n",
                                          encoding="utf-8")
        launch = [sys.executable, str(tree / "_hook_launch.py"), str(tree / "hook-dispatch.py"), "--event", PRE]
        gate = subprocess.run(launch + [str(tree / "pre-auto-merge-checkpoint-gate.py")], input=PAYLOAD,
                              capture_output=True, text=True, timeout=60)
        plain = subprocess.run(launch + [str(tree / "disk-space-check.py")], input=PAYLOAD,
                               capture_output=True, text=True, timeout=60)
    assert gate.returncode == 2 and "BLOCKED: pre-auto-merge-checkpoint-gate is a fail-closed gate" in gate.stderr, \
        (gate.returncode, gate.stdout, gate.stderr)
    assert "broken _hookout" in gate.stderr, gate.stderr
    # The usability test (#1724) found the old text sent the reader to the gate's file; it names
    # the dispatcher's imports and gives the same fix commands as the launcher.
    assert "Most likely a script hook-dispatch.py imports" in gate.stderr, gate.stderr
    assert "checkout main; git -C" in gate.stderr and "Do not work around the block" in gate.stderr, gate.stderr
    assert plain.returncode == 1 and "broken _hookout" in plain.stderr, (plain.returncode, plain.stderr)
    return "a dispatcher whose _hookout import fails blocks when it names a gate; otherwise it exits 1 (fail open)"


def main() -> int:
    tests = [
        ("exit_code mapping", test_exit_code_mapping),
        ("combine: blocks only", test_combine_blocks_only),
        ("combine: messages only", test_combine_messages_only),
        ("combine: block plus toast", test_combine_both_uses_decision_block),
        ("combine: exit 1 and dropped reported", test_combine_reports_exit_1_and_dropped),
        ("combine: JSON block kept, other keys reported", test_combine_carries_json_block_and_reports_other_keys),
        ("handler_paths: self, launcher, repeats, missing", test_handler_paths_skips_self_launcher_repeats_and_missing),
        ("combine: ASCII-safe output", test_combine_sanitizes_non_ascii),
        ("end to end: combine and fail open", test_end_to_end_combines_and_fails_open),
        ("end to end: one duration line per handler", test_end_to_end_one_duration_line_per_handler),
        ("end to end: budget drops a slow handler", test_end_to_end_budget_drops_slow_handler),
        ("merge-family budgets cover gh confirmation", test_merge_family_budgets_cover_gh_confirmation),
        ("parse_argv: --event", test_parse_argv_event),
        ("UserPromptSubmit: plain stdout joined", test_prompt_plain_stdout_joined),
        ("UserPromptSubmit: additionalContext merged and carried", test_prompt_additional_context_merged_and_carried),
        ("UserPromptSubmit: systemMessage and block", test_prompt_system_message_and_block),
        ("Stop: blocks never lost", test_stop_blocks_never_lost),
        ("Stop: advisories, crash, hookSpecificOutput not carried", test_stop_advisory_only_and_crash_does_not_block),
        ("a block with an empty reason still blocks", test_block_with_empty_reason_still_blocks),
        ("systemMessage over the cap is reported", test_system_message_over_cap_is_reported),
        ("context over the cap is reported", test_context_over_cap_is_reported),
        ("PostToolUse default unchanged", test_post_tool_use_default_unchanged),
        ("end to end: prompt argv and settings rewrite", test_end_to_end_prompt_argv_and_settings_rewrite),
        ("end to end: Stop block", test_end_to_end_stop_block),
        ("end to end: a late gate's block is kept", test_end_to_end_late_gate_block_kept),
        ("end to end: a dispatcher crash fails open with a notice", test_dispatcher_crash_fails_open_with_notice),
        ("PreToolUse: FAIL_CLOSED names the two gates", test_fail_closed_set_names_the_two_gates),
        ("PreToolUse: fail-closed faults block, fail-open faults warn", test_pre_tool_fail_closed_faults_block),
        ("PreToolUse: permission decisions merge safely", test_pre_tool_permission_merge),
        ("end to end: known-bad fail-closed handlers block", test_end_to_end_fail_closed_known_bad_handlers),
        ("end to end: a dispatcher crash blocks when it runs a gate", test_dispatcher_crash_blocks_when_it_runs_a_gate),
        ("known-bad: a broken _hookout blocks for a gate", test_broken_sibling_import_blocks_when_it_runs_a_gate),
    ]
    failed = 0
    for name, fn in tests:
        try:
            detail = fn()
            print(f"PASS: {name}")
            print(f"      {detail}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL: {name}")
            for line in str(e).splitlines():
                print(f"      {line}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"ERROR: {name}: {type(e).__name__}: {e}")
    print()
    print(f"Tests: {len(tests) - failed} passed, 0 skipped, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
