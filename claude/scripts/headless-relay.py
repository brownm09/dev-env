#!/usr/bin/env python3
"""Run a brief with `claude -p` on another machine and relay its questions to the owner.

Purpose: a headless run has no AskUserQuestion, so a run that needs a decision ends its turn with
the question instead. This prints that question for the coordinating session to ask, then resumes
the same run with the answer (dev-env#1420).

    py -3 headless-relay.py start --host ANGSTROM-B --cwd C:/Users/brown/Git/<repo> \\
        --brief-file BRIEF --state STATE.json [--permission-mode auto] [--model opus]
    py -3 headless-relay.py answer --state STATE.json --answer-file ANSWER

Each call runs one turn and blocks until it ends, so run it in the background and read its output
when it exits. It prints one JSON object. `status` is `question` (ask the owner, then `answer`),
`done`, or `failed` (exit 1). Usage and limits: docs/REFERENCE.md, "Headless question relay".
"""
import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import uuid

import _winsubp  # noqa: F401  (no console window per spawn)

HOST_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(@[A-Za-z0-9][A-Za-z0-9._-]*)?")
PERMISSION_MODES = ("auto", "acceptEdits", "bypassPermissions", "dontAsk", "plan")

# The final output of every turn, validated by the CLI (`--json-schema`). `question` and `options` are
# required so a run can't leave them out: in the first live run one put its question in `message`.
SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["question", "done"]},
        "message": {"type": "string", "description": "What was done or found. Never the question itself."},
        "question": {"type": "string", "description": "The question for the owner. Empty only when status is done."},
        "multi_select": {"type": "boolean"},
        "options": {
            "type": "array",
            "description": "Two to four answers to the question. Empty only when status is done.",
            "items": {
                "type": "object",
                "properties": {"label": {"type": "string"}, "description": {"type": "string"}},
                "required": ["label", "description"],
            },
        },
    },
    "required": ["status", "message", "question", "options"],
}

RULE = """

---
You are running headless, so nobody can answer you while you work, and AskUserQuestion isn't
available. A coordinating session reads your final output and can put a question to the owner.

- When you need a decision that is the owner's to make, don't guess. Stop and end with status
  "question": one question that can be understood on its own, two to four options (each with a label
  and what choosing it means, the recommended one first), and what you have done so far in
  "message". You will be resumed in this same conversation with the answer.
- When the work is finished, or can't go further, end with status "done" and the full outcome in
  "message", including anything that failed or was left undone.
"""

# Runs on the target host as `py -3 -`. It prints STARTED just before `claude -p` starts, so the
# caller can tell a turn that never began from one whose outcome is unknown.
STARTED = "headless-relay: started"
LAUNCHER = r'''
import json, os, shutil, subprocess, sys
P = json.loads(%s)
def emit(**kw):
    sys.stdout.write(json.dumps(kw) + "\n"); sys.stdout.flush(); sys.exit(0)
exe = shutil.which("claude.cmd") or shutil.which("claude")
if not exe:
    emit(refused="claude is not on PATH on this host")
cwd = os.path.expanduser(P["cwd"])
if not os.path.isdir(cwd):
    emit(refused="no such folder on this host: " + cwd)
paid = sorted(k for k in os.environ if k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE")
              or k.startswith("CLAUDE_CODE_USE_"))
if paid:
    emit(refused="these variables can bill the run outside the subscription: " + ", ".join(paid))
a = subprocess.run([exe, "auth", "status"], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True)
try:
    auth = json.loads(a.stdout.decode("utf-8", "replace"))
    plan = auth.get("loggedIn") is True and auth.get("authMethod") == "claude.ai"
except (ValueError, AttributeError):
    plan = False
if not plan:
    emit(refused="claude auth status does not show a claude.ai plan sign-in on this host")
sys.stdout.write(P["started"] + "\n"); sys.stdout.flush()
r = subprocess.run([exe] + P["args"], input=P["prompt"].encode("utf-8"), cwd=cwd, capture_output=True)
emit(exit_code=r.returncode, stdout=r.stdout.decode("utf-8", "replace"),
     stderr=r.stderr.decode("utf-8", "replace")[-2000:])
'''


class RelayError(Exception):
    """The turn failed. `started` is False only when `claude -p` certainly never began."""

    def __init__(self, reason, started=True):
        super().__init__(reason)
        self.started = started


def transport(host):
    """The command that runs a Python program, given on stdin, on `host`."""
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=30",
            host, "py -3 -"]


def parse_result(stdout, session_id):
    """The validated final output of a `claude -p --output-format json` run, or RelayError."""
    try:
        result = json.loads(stdout)
    except ValueError:
        raise RelayError(f"the run's output is not JSON: {stdout[-1000:]!r}") from None
    if not isinstance(result, dict):
        raise RelayError(f"the run's output is not a JSON object: {stdout[-1000:]!r}")
    if result.get("is_error") is not False:
        raise RelayError(f"the run ended with an error ({result.get('subtype')}): {result.get('result')}")
    if result.get("session_id") != session_id:
        raise RelayError(f"the output is for session {result.get('session_id')}, not {session_id}")
    final = result.get("structured_output")
    if not isinstance(final, dict) or final.get("status") not in ("question", "done"):
        raise RelayError(f"the run gave no usable final status; its last message: {result.get('result')}")
    if final["status"] == "done":
        return result, {"status": "done", "message": final.get("message")}
    if not str(final.get("question") or "").strip():
        if not str(final.get("message") or "").strip():
            raise RelayError("the run asked a question but gave no text for it")
        final = {**final, "question": final["message"]}  # the question is in there; never drop it
    return result, final


def run_turn(state, prompt, resume):
    """Run one turn on the host and return (result, final)."""
    args = ["-p", "--output-format", "json", "--json-schema", json.dumps(SCHEMA),
            "--permission-mode", state["permission_mode"],
            "--resume" if resume else "--session-id", state["session_id"]]
    if state["model"]:
        args += ["--model", state["model"]]
    payload = {"args": args, "prompt": prompt, "cwd": state["cwd"], "started": STARTED}
    program = LAUNCHER % repr(json.dumps(payload))
    try:
        r = subprocess.run(transport(state["host"]), input=program.encode("ascii"), capture_output=True)
    except OSError as e:
        raise RelayError(f"could not start ssh: {e}", started=False) from None
    lines = r.stdout.decode("utf-8", "replace").splitlines()
    started = STARTED in lines
    try:
        out = json.loads(lines[-1])
    except (IndexError, ValueError):
        out = None
    if not isinstance(out, dict):
        raise RelayError(f"no result came back from {state['host']} (ssh exit {r.returncode}): "
                         f"{r.stderr.decode('utf-8', 'replace')[-1000:]}", started)
    if "refused" in out:
        raise RelayError(f"refused on {state['host']}: {out['refused']}", started=False)
    if out["exit_code"] != 0:
        raise RelayError(f"claude exited {out['exit_code']}: {(out['stderr'] or out['stdout'])[-1500:]}")
    return parse_result(out["stdout"], state["session_id"])


def save(path, state):
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def report(path, state):
    """Print the outcome and return the exit code."""
    out = {k: state.get(k) for k in ("status", "message", "question", "options", "multi_select",
                                     "error", "permission_denials", "list_price_usd_not_a_charge",
                                     "host", "session_id") if state.get(k) not in (None, "", [])}
    if state["status"] == "question":
        out["next"] = (f"Ask the owner with AskUserQuestion, write their answer to a file, then run: "
                       f"py -3 ~/.claude/scripts/headless-relay.py answer --state \"{path}\" --answer-file FILE")
    elif state["status"] == "failed":
        out["next"] = (f"If the connection dropped, the run may still be working on {state['host']}, so check there "
                       f"first. To continue it, run on that machine, from {state['cwd']}: "
                       f"claude --resume {state['session_id']}")
    print(json.dumps(out, indent=2))
    return 1 if state["status"] == "failed" else 0


def finish_turn(path, state, prompt, resume):
    """Run a turn, record its outcome in the state file, and print it."""
    result, final = run_turn(state, prompt, resume)
    state.update(status=final["status"], message=final.get("message"), question=final.get("question"),
                 options=final.get("options"), multi_select=final.get("multi_select"),
                 permission_denials=result.get("permission_denials"),
                 list_price_usd_not_a_charge=result.get("total_cost_usd"))
    if final["status"] == "question":
        state["turn"] += 1
    save(path, state)
    return report(path, state)


def fail(path, state, reason):
    state.update(status="failed", error=reason)
    save(path, state)
    return report(path, state)


def start(a):
    path = pathlib.Path(a.state).resolve()
    if not HOST_RE.fullmatch(a.host):
        raise SystemExit(f"headless-relay: not a host name: {a.host!r}")
    brief = pathlib.Path(a.brief_file).read_text(encoding="utf-8")
    if not brief.strip():
        raise SystemExit(f"headless-relay: the brief is empty: {a.brief_file}")
    state = {"host": a.host, "cwd": a.cwd, "session_id": str(uuid.uuid4()), "model": a.model,
             "permission_mode": a.permission_mode, "status": "running", "turn": 0}
    try:
        with open(path, "x", encoding="utf-8") as f:
            json.dump(state, f)
    except FileExistsError:
        raise SystemExit(f"headless-relay: {path} already belongs to a run; pick a new state file") from None
    try:
        return finish_turn(path, state, brief + RULE, resume=False)
    except RelayError as e:
        if not e.started:
            path.unlink()
            raise SystemExit(f"headless-relay: the run never started: {e}") from None
        return fail(path, state, str(e))


def answer(a):
    path = pathlib.Path(a.state).resolve()
    reply = pathlib.Path(a.answer_file).read_text(encoding="utf-8").strip()
    if not reply:
        raise SystemExit(f"headless-relay: the answer is empty: {a.answer_file}")
    state = json.loads(path.read_text(encoding="utf-8"))
    if state["status"] != "question":
        raise SystemExit(f"headless-relay: no question is waiting for an answer (status: {state['status']})")
    claim = path.with_name(f"{path.name}.answered-{state['turn']}")
    try:
        claim.touch(exist_ok=False)
    except FileExistsError:
        raise SystemExit(f"headless-relay: question {state['turn']} was already answered") from None
    waiting = dict(state)
    state.update(status="running")
    save(path, state)
    prompt = f"You asked the owner: {state['question']}\n\nThe owner answered: {reply}\n\nCarry on.{RULE}"
    try:
        return finish_turn(path, state, prompt, resume=True)
    except RelayError as e:
        if not e.started:
            save(path, waiting)
            claim.unlink()
            raise SystemExit(f"headless-relay: the answer was not delivered, so it can be sent again: {e}") from None
        return fail(path, state, str(e))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("start", help="run a brief on another machine")
    s.add_argument("--host", required=True, help="a Windows host that ssh reaches without a prompt")
    s.add_argument("--cwd", required=True, help="existing folder on that host to run in (~ is its home)")
    s.add_argument("--brief-file", required=True)
    s.add_argument("--state", required=True, help="new file that records this run")
    s.add_argument("--permission-mode", choices=PERMISSION_MODES, default="auto")
    s.add_argument("--model", help="default: the host's own setting")
    s.set_defaults(run=start)
    r = sub.add_parser("answer", help="resume the run with the owner's answer")
    r.add_argument("--state", required=True)
    r.add_argument("--answer-file", required=True)
    r.set_defaults(run=answer)
    a = p.parse_args(argv)
    return a.run(a)


if __name__ == "__main__":
    sys.exit(main())
