#!/usr/bin/env python3
"""Run several hook scripts in one process instead of one process each (dev-env#851).

Wired in place of a group of hooks that share an event and matcher:

    pyw -3 C:/Users/brown/.claude/hook-launch.py C:/Users/brown/.claude/scripts/hook-dispatch.py \\
        [--event UserPromptSubmit|Stop] C:/Users/brown/.claude/scripts/a.py C:/Users/brown/.claude/scripts/b.py ...

On this machine every process start costs 0.5-4.3 s under Defender and Acronis, and
the 10 PostToolUse(Bash) hooks spent 4.3 s starting for 0.3 s of work per Bash call
(the dev-env#849 baseline on #851). This runs them all in the one process the launcher
already started.

Each handler keeps what it had as its own process:

- **Its code path.** It is executed as ``__main__`` from its own file, so its
  ``if __name__ == "__main__":`` block runs, including its own crash guard. It reads
  the same stdin payload. Its module globals are its own.
- **Concurrency and its time budget.** Claude Code runs an event's hooks in parallel,
  so each handler runs in its own thread. The dispatcher waits for each one up to the
  timeout it had as a hook command (``BUDGET_SECONDS``), counted from the dispatch
  start, as Claude Code's own timeout counted from its spawn. A handler still running
  when the waiting ends is dropped with a warning, as a killed hook got a timeout
  notice, and the process ends with ``os._exit`` rather than wait for it. A handler that
  ran past its own budget but finished while a sibling was still being waited for is
  kept: its output is complete, and a Stop gate has already recorded that it fired, so
  dropping its block would lose it for good (dev-env#1179).
- **Its streams.** ``sys.stdin``/``stdout``/``stderr`` are routed per thread to the
  handler's own buffers, and stay routed until the process exits, so a late handler
  never writes into the result. A child process inherits the real standard handles, as
  it did when the handler was its own hook.
- **Its heartbeat and duration.** Its own ``record_heartbeat`` call still writes its
  liveness file. Its exit-time duration record does not arm, because ``__main__`` in
  ``sys.modules`` stays this dispatcher; this records each kept handler's run time
  instead (ADR-106 Amendment 2). That run time now spans compiling the handler and its
  imports too, with no separate startup sample.
- **Its fail direction.** A handler blocks exactly as it did as its own hook: the Stop
  gates block by exit 2 or JSON, and a handler's crash is a warning that blocks nothing.
  The dispatcher itself fails open: a missing handler file is skipped with the
  launcher's own throttled warning (ADR-148), and anything unexpected here exits 0 with
  a ``systemMessage`` saying so, which also drops any Stop gate's block in that run
  (ADR-151 Amendment 1 item 3). The exception is the ``FAIL_CLOSED`` gates (ADR-083,
  ADR-096; dev-env#1180): if one crashes past its own guard, misses its budget or is
  missing, or a PreToolUse dispatcher naming one crashes or cannot import its siblings,
  the call is blocked (ADR-151 Amendment 2).

The handlers' results are combined into the one output Claude Code reads:

- only blocks (exit 2 with stderr, or exit-0 JSON ``decision: "block"``): the texts
  joined, on stderr, exit 2;
- only ``systemMessage``s and warnings: one joined ``systemMessage``, exit 0;
- both: a PostToolUse ``{"decision": "block", "reason": ..., "systemMessage": ...}``,
  exit 0, because exit 2 would drop the user's messages. Per the Claude Code hooks
  reference, ``decision: "block"`` prompts Claude with ``reason``, as exit-2 stderr does;
- neither: nothing, exit 0.

That is the PostToolUse contract, used with no ``--event``. A leading
``--event UserPromptSubmit`` or ``--event Stop`` (dev-env#1179), or ``--event PreToolUse``
(dev-env#1180), selects that event's contract. On PreToolUse a deny, from exit 2,
``decision: "block"`` or ``permissionDecision: "deny"``, outranks an ``ask``, which
outranks an ``allow``, as Claude Code resolves separate hooks; a deny that must carry
a ``systemMessage`` is sent as JSON ``permissionDecision: "deny"``.
On UserPromptSubmit, handlers' plain stdout and ``hookSpecificOutput.additionalContext``
are joined into one ``additionalContext``, dropped when a block rejects the prompt. On
Stop, plain stdout stays unseen, as it always was there, and ``hookSpecificOutput`` is
reported, not carried (``_hookout`` gives Stop no model context). A block with an empty
reason still blocks. Each handler sees a one-entry ``sys.argv``, as it did as its own hook.

A handler's exit 1 (an error its own guard missed) and any JSON key this cannot carry
through become warnings instead of vanishing. See ADR-151 and its Amendment 1.
"""

import builtins
import io
import json
import os
import sys
import threading
import time
from pathlib import Path

import _hook_launch  # standard library only, like the launcher it is the source of

# Handlers that fail closed (ADR-083, ADR-096; dev-env#1180): if one crashes past its own
# guard, misses its budget or is missing, the dispatcher blocks instead of warning. Every
# other handler fails open. Names are script stems, like BUDGET_SECONDS; the set is the
# launcher's, so the two cannot drift. It is defined before the imports below so that a
# failure in them can still block for a gate (see the try at the end of this block).
FAIL_CLOSED = frozenset(Path(name).stem for name in _hook_launch.GATE_SCRIPTS)
PRE_TOOL_EVENT = "PreToolUse"


def fail_closed_block(name: str, what: str, culprit: str = "") -> str:
    """The block text for a fail-closed handler whose verdict could not be read (dev-env#1180).
    *culprit* names what is probably broken, when it is not the gate's own file."""
    where = Path(__file__).parent.as_posix()
    repo = _hook_launch.canonical_repo(__file__)
    # `;` separates commands in both Git Bash and Windows PowerShell 5.1, as in the launcher's fix.
    return (
        f"[hook-dispatch] BLOCKED: {name} is a fail-closed gate (ADR-083, ADR-096) and it {what}, "
        "so this call is blocked rather than let through unchecked (ADR-151 Amendment 2). "
        f"Most likely {culprit or name + '.py'} in {where} is missing or broken, usually because the "
        f"dev-env checkout is behind. Fix it in a terminal outside Claude Code, since this blocks "
        f"every Bash and PowerShell call here until then: git -C {repo} checkout main; "
        f"git -C {repo} pull. Then retry. Do not work around the block."
    )


def gates_in(argv: list) -> list:
    """The fail-closed handlers a PreToolUse dispatcher command names, for its own crash guards."""
    if argv[:2] != ["--event", PRE_TOOL_EVENT]:
        return []
    return sorted({Path(a).stem for a in argv[2:]} & FAIL_CLOSED)


def block_for_gates(gates: list, exc: BaseException) -> None:
    """A fail-closed gate never ran because the dispatcher crashed or could not load: block the
    call (ADR-151 Amendment 2). Standard library only, since _hookout may be what failed."""
    try:
        what = f"could not run because the dispatcher crashed ({type(exc).__name__}: {exc})"
        text = fail_closed_block(", ".join(gates), what, "a script hook-dispatch.py imports")
        sys.__stderr__.write(text.encode("ascii", "backslashreplace").decode("ascii") + "\n")
        sys.__stderr__.flush()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(2)


try:
    import _hookout
    import _hookutil
except Exception as _import_error:  # noqa: BLE001 -- a gate named here must not pass unchecked
    if gates_in(sys.argv[1:]):
        block_for_gates(gates_in(sys.argv[1:]), _import_error)
    raise

DISPATCH_NAME = "hook-dispatch"

# The timeout each handler had as its own hook command. Unlisted handlers get the
# default. The wiring lint checks each is at least that handler's floor, and that the
# dispatcher's own settings timeout clears the largest by a margin for process start.
DEFAULT_BUDGET_SECONDS = 30
BUDGET_SECONDS = {
    "usage-snapshot": 90,
    # confirm_merge_via_gh waits up to 15 s on `gh pr view` plus 20 s on a REST retry (dev-env#1437).
    "post-merge-tile-checkpoint": 40,
    "post-pr-merge-project": 40,
    "post-pr-merge-pull": 40,
    "post-pr-merge-reclaim": 40,
    "pr-merge-reminder": 40,
    # UserPromptSubmit and Stop handlers wired with a 10 s timeout (dev-env#1179).
    "session-mode-prompt": 10,
    "idle-refresher": 10,
    "routine-findings": 10,
    "turn-count-hook": 10,
    "token-tracker": 10,
    "stop-tile-enumeration-gate": 10,
    "stop-journal-stub-checkpoint": 10,
    "stop-experiment-verdict-gate": 10,
    "stop-waiting-link-check": 10,
    # PreToolUse Bash and PowerShell handlers (dev-env#1180), re-derived from the timing ledger:
    # `hook-timing-report.py` run 2026-12-22 on ANGSTROM-B (168 h window) gave a run p90 of
    # 12-556 ms for each; in-process a handler's run also carries its imports (startup p90
    # 713-1040 ms). Budget = the larger of the wiring lint's floor and (worst run in the ledger
    # + startup p90) rounded up to 5 s, doubled for a fail-closed handler, whose missed budget
    # blocks. Worst runs: 7.0-7.7 s (one machine-wide stall), canonical-mutate-guard 21.8 s,
    # disk-space-check 22.4 s; so every entry but the compose guard lands on its floor.
    "pre-commit-branch-check": 30,
    "pre-pr-create-check": 30,
    "pre-merge-message-check": 30,
    "pre-merge-branch-check": 30,
    "pre-merge-findings-gate": 30,
    "pre-auto-merge-checkpoint-gate": 30,  # fail-closed: 2 x roundup5(7.6 + 0.8) = 20 s, under its 30 s floor
    "pre-merge-numbering-check": 30,
    "pre-tool-use-canonical-mutate-guard": 30,  # worst 21.8 + 0.8 s = 25 s
    "pre-tool-use-journal-draft-worktree-guard": 30,
    "pre-tool-use-journal-shell-write-guard": 10,  # worst 7.4 + 0.8 s
    "pre-tool-use-shell-content-write-guard": 10,  # worst 7.4 + 0.8 s
    "pre-tool-use-journal-compose-force-guard": 20,  # fail-closed: 2 x roundup5(7.5 + 1.0) = 20 s
    "disk-space-check": 30,  # worst 22.4 + 0.7 s = 25 s
    "pre-bash-drift-check": 30,
    # The ledger's worst is 117 s, but its own wait is bounded at 150 s plus a 15 s last probe.
    # 170, not its old 180: with the dispatcher's 190 s timeout that leaves 20 s, over four
    # times the slowest dispatcher start measured (4.3 s), so the dispatcher answers before
    # Claude Code kills it and a deny other handlers already reached is not lost.
    "pre-tool-use-docker-start": 170,
    "pre-tool-use-scratch-rm-allow": 10,  # worst 7.4 + 1.0 s
}

# The events this combines output for (dev-env#1179, dev-env#1180). PostToolUse is the default.
DEFAULT_EVENT = "PostToolUse"
CONTEXT_EVENTS = ("UserPromptSubmit", "Stop")
EVENTS = CONTEXT_EVENTS + (PRE_TOOL_EVENT,)
# PreToolUse permission decisions, most restrictive first: Claude Code lets a deny outrank an
# ask and either outrank an allow when separate hooks disagree (hooks reference, "PreToolUse
# decision control"), so the combined decision is the most restrictive one given.
_DECISION_ORDER = ("deny", "ask", "allow")
# Claude Code saves any hook string over this to a file and shows a 2,000-character preview,
# measured per hook, so merged handlers share one cap (hooks reference, "JSON output").
OUTPUT_CAP = 10_000

# The JSON keys a handler's exit-0 output may carry; anything else is reported, not lost silently.
_CARRIED_KEYS = {"systemMessage", "decision", "reason"}
# UserPromptSubmit also carries hookSpecificOutput's additionalContext.
_PROMPT_CARRIED_KEYS = _CARRIED_KEYS | {"hookSpecificOutput"}
# PreToolUse also carries hookSpecificOutput's permission decision (dev-env#1180).
_PRE_TOOL_CARRIED_KEYS = _PROMPT_CARRIED_KEYS
_PRE_TOOL_SPECIFIC_KEYS = {"hookEventName", "permissionDecision", "permissionDecisionReason"}


class _Routed:
    """Stands in for sys.stdin/stdout/stderr, sending each thread to its own stream."""

    def __init__(self, default):
        self._default = default
        self._local = threading.local()

    def bind(self, stream) -> None:
        self._local.stream = stream

    def __getattr__(self, name):
        return getattr(getattr(self._local, "stream", self._default), name)

    def __iter__(self):
        return iter(getattr(self._local, "stream", self._default))


class HandlerRun:
    """One handler's outcome; ``kept`` is set once, when the dispatcher stops waiting."""

    def __init__(self, path: Path):
        self.path = path
        self.name = path.stem
        self.budget = budget_for(self.name)
        self.fail_closed = self.name in FAIL_CLOSED
        self.code = 0
        self.stdout = ""
        self.stderr = ""
        self.run_ms = 0
        self.ended = None
        self.kept = False


def budget_for(name: str) -> int:
    return BUDGET_SECONDS.get(name, DEFAULT_BUDGET_SECONDS)


def exit_code(code) -> int:
    """The process exit code Python would give ``sys.exit(code)``; a message string is 1."""
    if code is None:
        return 0
    if isinstance(code, int):
        return code
    return 1


def run_handler(run: HandlerRun, payload: str, routes) -> None:
    """Execute *run*'s script as ``__main__`` on this thread, capturing its streams."""
    stdin_route, stdout_route, stderr_route = routes
    out, err = io.StringIO(), io.StringIO()
    stdin_route.bind(io.StringIO(payload))
    stdout_route.bind(out)
    stderr_route.bind(err)
    start = time.monotonic()
    code = 0
    try:
        source = run.path.read_bytes()
        module = type(sys)("__main__")  # not registered in sys.modules, see the module docstring
        module.__dict__.update(
            __file__=str(run.path), __builtins__=builtins, __spec__=None,
            __loader__=None, __package__=None, __cached__=None,
        )
        exec(compile(source, str(run.path), "exec"), module.__dict__)  # noqa: S102 -- running the hook IS the job
    except SystemExit as exc:
        code = exit_code(exc.code)
    except BaseException as exc:  # noqa: BLE001 -- an escaped error is this handler's exit 1, never the dispatcher's
        code = 1
        err.write(f"{type(exc).__name__}: {exc}\n")
    run.code, run.stdout, run.stderr = code, out.getvalue(), err.getvalue()
    run.run_ms = int((time.monotonic() - start) * 1000)
    run.ended = time.monotonic()


def handler_paths(argv: list, own: Path) -> tuple:
    """The handler files to run, and warnings for the ones skipped.

    Skips this dispatcher and the launcher (a misconfigured command must not recurse)
    and repeats (a handler must not run twice at once). A missing file gets the
    launcher's own warning, throttled the same way. A missing fail-closed handler is kept:
    running it fails to read its file, which blocks (dev-env#1180)."""
    paths, warnings, seen = [], [], set()
    for arg in argv:
        path = Path(arg)
        key = path.name.lower()
        if key in seen or key in (own.name.lower(), "hook-launch.py", "_hook_launch.py"):
            continue
        seen.add(key)
        if path.is_file() or path.stem in FAIL_CLOSED:
            paths.append(path)
        elif _hook_launch.should_announce(path.name):
            warnings.append(_hook_launch.missing_message(str(path)))
    return paths, warnings


def _text(value):
    return value if isinstance(value, str) and value else None


def read_output(run: HandlerRun, event: str = DEFAULT_EVENT) -> tuple:
    """``(block_text, system_message, context, warning)`` from a kept handler's own output.

    ``context`` is text for Claude's context, read on UserPromptSubmit only (plain stdout,
    or ``hookSpecificOutput.additionalContext``). A block with no reason text still
    blocks, as it did as its own hook, with a placeholder naming the handler.

    On PreToolUse a ``permissionDecision`` of ``deny`` is a block, and ``ask`` or ``allow``
    comes back in the ``context`` slot as ``(decision, reason)``. A fail-closed handler's
    crash is a block, not a warning (dev-env#1180)."""
    no_reason = f"[hook-dispatch] {run.name} blocked with no reason."
    if run.code == 2:
        return run.stderr.strip() or no_reason, None, None, None
    if run.code != 0:
        last = run.stderr.strip().splitlines()[-1:] or [f"exit {run.code}"]
        if run.fail_closed:
            return fail_closed_block(run.name, f"failed (exit {run.code}): {last[0]}"), None, None, None
        return None, None, None, (
            f"[hook-dispatch] {run.name} failed (exit {run.code}): {last[0]} "
            "(a crashed handler blocks nothing; its output was dropped)"
        )
    try:
        data = json.loads(run.stdout)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        plain = run.stdout.strip() if event == "UserPromptSubmit" else ""
        return None, None, plain or None, None
    block = (_text(data.get("reason")) or no_reason) if data.get("decision") == "block" else None
    if event == PRE_TOOL_EVENT:
        return _read_pre_tool(run, data, block, no_reason)
    prompt = event == "UserPromptSubmit"
    dropped = sorted(set(data) - (_PROMPT_CARRIED_KEYS if prompt else _CARRIED_KEYS))
    context = None
    if prompt and "hookSpecificOutput" in data:
        specific = data["hookSpecificOutput"]
        specific = specific if isinstance(specific, dict) else {}
        context = _text(specific.get("additionalContext"))
        dropped += [f"hookSpecificOutput.{k}" for k in sorted(set(specific) - {"hookEventName", "additionalContext"})]
    warning = f"[hook-dispatch] {run.name} output keys not carried: {', '.join(dropped)}" if dropped else None
    return block, _text(data.get("systemMessage")), context, warning


def _read_pre_tool(run: HandlerRun, data: dict, block, no_reason: str) -> tuple:
    """PreToolUse: a deny is a block; an ask or allow rides the context slot (dev-env#1180)."""
    specific = data.get("hookSpecificOutput")
    specific = specific if isinstance(specific, dict) else {}
    decision = specific.get("permissionDecision")
    reason = _text(specific.get("permissionDecisionReason")) or ""
    context = None
    if decision == "deny":
        block = block or reason or no_reason
    elif decision in ("ask", "allow"):
        context = (decision, reason)
    dropped = sorted(set(data) - _PRE_TOOL_CARRIED_KEYS)
    dropped += [f"hookSpecificOutput.{k}" for k in sorted(set(specific) - _PRE_TOOL_SPECIFIC_KEYS)]
    if decision is not None and decision not in _DECISION_ORDER:
        dropped.append(f"hookSpecificOutput.permissionDecision={decision!r}")
    warning = f"[hook-dispatch] {run.name} output keys not carried: {', '.join(dropped)}" if dropped else None
    return block, _text(data.get("systemMessage")), context, warning


def combine(runs: list, warnings: list, event: str = DEFAULT_EVENT) -> tuple:
    """Return ``(stdout_text, stderr_text, exit_code)`` for the kept *runs* on *event*."""
    blocks, messages, contexts = [], list(warnings), []
    for run in runs:
        if not run.kept:
            if run.fail_closed:
                blocks.append(fail_closed_block(run.name, f"did not finish within its {run.budget}s budget"))
                continue
            messages.append(
                f"[hook-dispatch] {run.name} did not finish within its {run.budget}s budget; "
                "its output was dropped."
            )
            continue
        block, message, context, warning = read_output(run, event)
        blocks += [block] if block else []
        contexts += [context] if context else []
        messages += [m for m in (message, warning) if m]
    if event in CONTEXT_EVENTS:
        return _combine_context_event(event, blocks, messages, contexts)
    if event == PRE_TOOL_EVENT:
        return _combine_pre_tool(blocks, messages, contexts)
    reason = "\n\n".join(blocks)
    shown = "\n\n".join(messages)
    if blocks and messages:
        body = {"decision": "block", "reason": _hookout.ascii_sanitize(reason), "systemMessage": shown}
        return json.dumps(body, ensure_ascii=True) + "\n", "", 0
    if blocks:
        return "", _hookout.ascii_sanitize(reason) + "\n", 2
    if messages:
        return json.dumps({"systemMessage": shown}, ensure_ascii=True) + "\n", "", 0
    return "", "", 0


def _combine_context_event(event: str, blocks: list, messages: list, contexts: list) -> tuple:
    """UserPromptSubmit and Stop output (dev-env#1179).

    Any block blocks: exit 2 with the joined texts on stderr when nothing else needs
    carrying, else ``decision: "block"`` JSON. On UserPromptSubmit a block rejects the
    prompt, so the other handlers' context is not added, as it wasn't when each was its
    own hook. Everything else rides one JSON object, so plain-text context is escaped
    like the rest instead of crossing the pipe raw.
    """
    reason = "\n\n".join(blocks)
    context = "" if (event == "UserPromptSubmit" and blocks) else "\n\n".join(contexts)
    fields = (("reason", reason), ("additionalContext", context), ("systemMessage", "\n\n".join(messages)))
    over = [name for name, text in fields if len(text) > OUTPUT_CAP]
    if over:
        messages = messages + [
            f"[hook-dispatch] {event} {', '.join(over)} is over Claude Code's {OUTPUT_CAP}-character "
            "cap for one hook, so only its first 2,000 characters and a file path are shown."
        ]
    body = {}
    if blocks:
        body.update(decision="block", reason=reason)
    if messages:
        body["systemMessage"] = "\n\n".join(messages)
    if context:
        body["hookSpecificOutput"] = {"hookEventName": event, "additionalContext": context}
    if blocks and not messages and not context:
        return "", _hookout.ascii_sanitize(reason) + "\n", 2
    if body:
        return json.dumps(body, ensure_ascii=True) + "\n", "", 0
    return "", "", 0


def _combine_pre_tool(blocks: list, messages: list, decisions: list) -> tuple:
    """PreToolUse output (dev-env#1180): the most restrictive decision wins.

    Any block (exit 2, ``decision: "block"`` or ``permissionDecision: "deny"``) denies:
    exit 2 with the joined texts on stderr, exactly as before, unless a ``systemMessage``
    must ride along, when it is a JSON ``deny`` whose reason Claude sees. Otherwise an
    ``ask`` outranks an ``allow``, so an allow passes only when no handler blocks or asks."""
    shown = "\n\n".join(messages)
    if blocks:
        reason = "\n\n".join(blocks)
        if not messages:
            return "", _hookout.ascii_sanitize(reason) + "\n", 2
        decision = ("deny", reason)
    else:
        decision = next(
            ((kind, "\n\n".join(r for k, r in decisions if k == kind and r))
             for kind in _DECISION_ORDER if any(k == kind for k, _ in decisions)),
            None,
        )
    body = {"systemMessage": shown} if messages else {}
    if decision:
        body["hookSpecificOutput"] = {
            "hookEventName": PRE_TOOL_EVENT,
            "permissionDecision": decision[0],
            "permissionDecisionReason": decision[1],
        }
    return (json.dumps(body, ensure_ascii=True) + "\n", "", 0) if body else ("", "", 0)


def parse_argv(argv: list) -> tuple:
    """``(event, handler_args, warnings)`` from the dispatcher's arguments.

    A leading ``--event <name>`` names the event; without it the event is PostToolUse,
    as stage 1 wired it. The wiring lint rejects any other name in the shared settings;
    the warning here covers a hand-edited live ``settings.json``, treated as PostToolUse."""
    if argv[:1] != ["--event"]:
        return DEFAULT_EVENT, argv, []
    name = argv[1] if len(argv) > 1 else ""
    if name in EVENTS:
        return name, argv[2:], []
    return DEFAULT_EVENT, argv[2:], [f"[hook-dispatch] unknown --event {name!r}; combined as {DEFAULT_EVENT}."]


def main() -> None:
    _hookutil.record_heartbeat("hook-dispatch")
    payload = sys.stdin.read()
    event, handler_args, warnings = parse_argv(sys.argv[1:])
    paths, missing = handler_paths(handler_args, Path(__file__))
    warnings += missing
    runs = [HandlerRun(path) for path in paths]
    # Each handler sees argv as it did as its own hook: just a script name. Two read
    # argv for their own command-line modes: routine-findings.py (any argument at all)
    # and awake-blocker.py (--watcher).
    sys.argv = sys.argv[:1]

    real_out, real_err = sys.__stdout__, sys.__stderr__
    routes = (_Routed(sys.stdin), _Routed(sys.stdout), _Routed(sys.stderr))
    sys.stdin, sys.stdout, sys.stderr = routes  # left in place: a late handler must not write into the result
    start = time.monotonic()
    threads = []
    for run in runs:
        thread = threading.Thread(target=run_handler, args=(run, payload, routes), daemon=True)
        thread.start()
        threads.append(thread)
    for run, thread in zip(runs, threads):
        thread.join(max(0.0, start + run.budget - time.monotonic()))
    for run in runs:  # one decision per handler, read once: anything that has ended is kept
        run.kept = run.ended is not None

    for run in runs:
        if run.kept:
            _hookutil.record_duration(run.name, run.run_ms)
    out_text, err_text, code = combine(runs, warnings, event)
    if out_text:
        real_out.write(out_text)
        real_out.flush()
    if err_text:
        real_err.write(err_text)
        real_err.flush()
    if any(thread.is_alive() for thread in threads):
        # A handler outlived its budget: don't wait on its thread. os._exit skips the
        # dispatcher's exit-time duration record, so record it here.
        _hookutil.record_duration(DISPATCH_NAME, int((time.monotonic() - start) * 1000))
        os._exit(code)
    sys.exit(code)


if __name__ == "__main__":
    ARGS = sys.argv[1:]  # main() trims sys.argv before handlers run
    try:
        main()
    except Exception as exc:  # noqa: BLE001 -- fail open, but say so: a Stop gate's block is lost with it
        if gates_in(ARGS):
            block_for_gates(gates_in(ARGS), exc)
        try:
            notice = f"[hook-dispatch] crashed ({type(exc).__name__}: {exc}); no hook in this run blocked or reported."
            sys.__stdout__.write(json.dumps({"systemMessage": notice}, ensure_ascii=True) + "\n")
            sys.__stdout__.flush()
        except Exception:  # noqa: BLE001
            pass
        sys.exit(0)
