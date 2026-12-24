#!/usr/bin/env python3
"""Run a brief with `claude -p` on another machine and relay its questions to the owner.

Purpose: a headless run has no AskUserQuestion, so a run that needs a decision ends its turn with
the question instead. This prints that question for the coordinating session to ask, then resumes
the same run with the answer (dev-env#1420, ADR-182).

    py -3 headless-relay.py start --host ANGSTROM-B --cwd C:/Users/brown/Git/<repo> \\
        --brief-file BRIEF --state STATE.json [--permission-mode auto] [--model opus]
    py -3 headless-relay.py answer --state STATE.json --turn N --answer-file ANSWER

Each call runs one turn and blocks until it ends, so run it in the background and read its output
when it exits. It prints one JSON object. `status` is `question` (ask the owner, then `answer`),
`done`, or `failed` (exit 1). A call that sent nothing exits 1 with a plain message instead. Usage and limits: docs/REFERENCE.md, "Headless question relay".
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
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\[\]-]*")  # it passes through cmd.exe on the host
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
    "additionalProperties": False,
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

# Runs on the target host as `py -3 -`. It refuses, before `claude -p` starts, whatever outranks the
# claude.ai login (https://code.claude.com/docs/en/authentication#authentication-precedence).
# `claude auth status` names an apiKeyHelper or key variable only in `apiKeySource`, and shows
# neither a variable set in a settings file nor an Anthropic profile, so those are looked for directly.
LAUNCHER = r'''
import json, os, pathlib, shutil, subprocess, sys
P = json.loads(%s)
def emit(**kw):
    sys.stdout.write(json.dumps(kw) + "\n"); sys.stdout.flush(); sys.exit(0)
exe = shutil.which("claude.cmd") or shutil.which("claude")
if not exe:
    emit(refused="claude is not on PATH on this host")
cwd = pathlib.Path(P["cwd"]).expanduser()
if not cwd.is_dir():
    emit(refused="no such folder on this host: %%s" %% cwd)
def where(k):
    """Where a variable of this process's environment comes from, by name only: never its value."""
    out = []
    try:
        import winreg
        for hive, key, label in ((winreg.HKEY_CURRENT_USER, "Environment", "the Windows user environment variables"),
                                 (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
                                  "the Windows system environment variables")):
            try:
                with winreg.OpenKey(hive, key) as h:
                    winreg.QueryValueEx(h, k)
                out.append(label)
            except OSError:
                pass
    except ImportError:
        return ["the environment"]
    return out or ["the ssh session's environment, not the Windows user or system environment variables (so a shell profile or the SSH server sets it)"]
found = {k: [] for k in os.environ}
for f in (pathlib.Path.home() / ".claude/settings.json", cwd / ".claude/settings.json", cwd / ".claude/settings.local.json"):
    if f.is_file():
        try:
            for k in json.loads(f.read_text(encoding="utf-8-sig")).get("env") or {}:
                found.setdefault(k, []).append("the env block of %%s" %% f)
        except (ValueError, AttributeError, TypeError, OSError):
            emit(refused="could not read %%s to check billing" %% f)
paid = sorted(k for k in found if k.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_", "CLAUDE_CONFIG_DIR")))
if paid:
    emit(refused="these variables can bill the run outside the subscription, so each must be removed where it is set: "
         + "; ".join("%%s in %%s" %% (k, " and in ".join((where(k) if k in os.environ else []) + found[k]))
                     for k in paid)
         + (". ANTHROPIC_MODEL can't bill by itself but is refused with the rest: to choose a model, "
            "pass --model to headless-relay instead" if "ANTHROPIC_MODEL" in paid else ""))
profiles = pathlib.Path(os.environ["APPDATA"], "Anthropic", "configs")
if any(profiles.glob("*")):
    emit(refused="an Anthropic profile in %%s can bill the run outside the subscription" %% profiles)
a = subprocess.run([exe, "auth", "status"], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True)
try:
    auth = json.loads(a.stdout.decode("utf-8", "replace"))
    plan = auth.get("loggedIn") is True and auth.get("authMethod") == "claude.ai" and not auth.get("apiKeySource")
except (ValueError, AttributeError):
    plan = False
if not plan:
    emit(refused="claude auth status does not show that a claude.ai plan sign-in would be used on this host")
r = subprocess.run([exe] + P["args"], input=P["prompt"].encode("utf-8"), cwd=cwd, capture_output=True)
emit(exit_code=r.returncode, stdout=r.stdout.decode("utf-8", "replace"),
     stderr=r.stderr.decode("utf-8", "replace")[-1000:])
'''


class RelayError(Exception):
    """The turn failed. `sent` is False only when `claude -p` certainly never started."""

    def __init__(self, reason, sent=True):
        super().__init__(reason)
        self.sent = sent


def transport(host):
    """The command that runs a Python program, given on stdin, on `host`."""
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=30",
            host, "py -3 -"]


def parse_result(stdout, session_id):
    """(result, final) of a `claude -p --output-format json` run, or RelayError."""
    try:
        result = json.loads(stdout)
    except ValueError:
        raise RelayError(f"the run's output is not JSON: {stdout[-2000:]!r}") from None
    if not isinstance(result, dict):
        raise RelayError(f"the run's output is not a JSON object: {stdout[-2000:]!r}")
    if result.get("is_error") is not False:
        raise RelayError(f"the run ended with an error ({result.get('subtype')}): {result.get('result')}")
    if result.get("session_id") != session_id:
        raise RelayError(f"the output is for session {result.get('session_id')}, not {session_id}")
    final = result.get("structured_output")
    if not isinstance(final, dict) or final.get("status") not in ("question", "done"):
        raise RelayError(f"the run gave no usable final status; its last message: {result.get('result')}")
    # A question in the wrong field, or under status "done", is still a question: never drop it.
    question = str(final.get("question") or "").strip()
    if final["status"] == "question" and not question:
        question = str(final.get("message") or "").strip()
        if not question:
            raise RelayError("the run asked a question but gave no text for it")
    if not question:
        return result, {"status": "done", "message": final.get("message")}
    return result, {**final, "status": "question", "question": question}


def run_turn(state, prompt):
    """Run one turn on the host and return (result, final)."""
    args = ["-p", "--output-format", "json", "--json-schema", json.dumps(SCHEMA),
            "--permission-mode", state["permission_mode"],
            "--session-id" if state["turn"] == 1 else "--resume", state["session_id"]]
    if state["model"]:
        args += ["--model", state["model"]]
    program = LAUNCHER % repr(json.dumps({"args": args, "prompt": prompt, "cwd": state["cwd"]}))
    try:
        r = subprocess.run(transport(state["host"]), input=program.encode("ascii"), capture_output=True)
    except OSError as e:
        raise RelayError(f"could not start ssh: {e}", sent=False) from None
    try:
        out = json.loads(r.stdout.decode("utf-8", "replace").splitlines()[-1])
        if "refused" in out:
            raise RelayError(f"refused on {state['host']}: {out['refused']}", sent=False)
        code, stdout, stderr = out["exit_code"], out["stdout"], out["stderr"]
    except (IndexError, KeyError, TypeError, ValueError):
        # A dropped connection looks the same whether or not the run had started.
        raise RelayError(f"no result came back from {state['host']} (ssh exit {r.returncode}): "
                         f"{r.stderr.decode('utf-8', 'replace')[-1000:]}") from None
    if code != 0:
        raise RelayError(f"claude exited {code}. stdout: {stdout[-1500:]} stderr: {stderr}")
    return parse_result(stdout, state["session_id"])


def save(path, state):
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def answer_command(path, state):
    return (f'py -3 ~/.claude/scripts/headless-relay.py answer --state "{path}" '
            f"--turn {state['turn']} --answer-file FILE")


def recovery(path, state):
    """What to do about a turn whose outcome is unknown."""
    return (f"Unless the error says claude exited, turn {state['turn']} may still be working on {state['host']}, so don't "
            f"start it again. Wait a minute, then look for its process: ssh {state['host']} \"powershell -NoProfile "
            f"(Get-CimInstance Win32_Process).CommandLine | findstr {state['session_id']} | findstr /v findstr\" . Once "
            f"that prints nothing, carry on by writing the run a message, with any answer it may have missed, and "
            f"running: {answer_command(path, state)} . If that fails with 'No conversation found', the run never "
            f"started: start it again with a new state file.")


def take_turn(path, state, prompt):
    """Run a turn, print its outcome, then record it. Returns the exit code."""
    try:
        result, final = run_turn(state, prompt)
        outcome = {**final, "permission_denials": result.get("permission_denials"),
                   "list_price_usd_not_a_charge": result.get("total_cost_usd")}
    except RelayError as e:
        if not e.sent:
            raise
        outcome = {"status": "failed", "error": str(e), "next": recovery(path, state)}
    if outcome["status"] == "question":
        outcome["next"] = ("Ask the owner with AskUserQuestion, write their answer to a file, then run: "
                           + answer_command(path, state))
    outcome = {k: v for k, v in outcome.items() if v not in (None, "", [])}
    try:  # each is the only copy of the outcome if the other fails
        print(json.dumps({**outcome, "turn": state["turn"], "host": state["host"], "session_id": state["session_id"]},
                         indent=2), flush=True)
    finally:
        # A turn that was given up on can still end late; it must not overwrite the one that followed.
        if json.loads(path.read_text(encoding="utf-8"))["turn"] == state["turn"]:
            save(path, {**state, **outcome})
    return 1 if outcome["status"] == "failed" else 0


def start(a):
    path = pathlib.Path(a.state).resolve()
    if not HOST_RE.fullmatch(a.host):
        raise SystemExit(f"headless-relay: not a host name: {a.host!r}")
    if a.model and not MODEL_RE.fullmatch(a.model):
        raise SystemExit(f"headless-relay: not a model name: {a.model!r}")
    brief = pathlib.Path(a.brief_file).read_text(encoding="utf-8")
    if not brief.strip():
        raise SystemExit(f"headless-relay: the brief is empty: {a.brief_file}")
    state = {"host": a.host, "cwd": a.cwd, "session_id": str(uuid.uuid4()), "model": a.model,
             "permission_mode": a.permission_mode, "status": "running", "turn": 1}
    try:
        with open(path, "x", encoding="utf-8") as f:
            json.dump(state, f)
    except FileExistsError:
        raise SystemExit(f"headless-relay: {path} already belongs to a run. For a new brief, use a new state file. "
                         f"To pick this run up, read its status there: {path.read_text(encoding='utf-8')}") from None
    try:
        return take_turn(path, state, brief + RULE)
    except RelayError as e:
        path.unlink()
        raise SystemExit(f"headless-relay: the run never started: {e}") from None


def answer(a):
    path = pathlib.Path(a.state).resolve()
    reply = pathlib.Path(a.answer_file).read_text(encoding="utf-8").strip()
    if not reply:
        raise SystemExit(f"headless-relay: the answer is empty: {a.answer_file}")
    before = json.loads(path.read_text(encoding="utf-8"))
    if before["status"] == "done":
        raise SystemExit("headless-relay: the run is done, so nothing is waiting for an answer")
    if a.turn != before["turn"]:
        raise SystemExit(f"headless-relay: turn {a.turn} can't be answered: the run is at turn {before['turn']}, "
                         f"status {before['status']}. Its state: {path}")
    state = {k: before[k] for k in ("host", "cwd", "session_id", "model", "permission_mode")}
    state.update(status="running", turn=a.turn + 1)
    claim = path.with_name(f"{path.name}.{state['session_id']}.turn-{state['turn']}")
    try:
        claim.touch(exist_ok=False)
    except FileExistsError:
        raise SystemExit(f"headless-relay: another process is answering turn {a.turn}. If {path} still shows that turn "
                         f"in a minute, nothing was sent: delete {claim} and try again") from None
    try:
        save(path, state)
    except OSError:
        claim.unlink()  # nothing was sent, so the answer can be tried again
        raise
    asked = f"You asked the owner: {before['question']}\n\nThe owner answered: " if before.get("question") else ""
    try:
        return take_turn(path, state, f"{asked}{reply}\n\nCarry on.{RULE}")
    except RelayError as e:
        save(path, before)
        claim.unlink()
        raise SystemExit(f"headless-relay: the answer was not delivered, so it can be sent again: {e}") from None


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
    r.add_argument("--turn", required=True, type=int, help="the turn being answered, from its output")
    r.add_argument("--answer-file", required=True)
    r.set_defaults(run=answer)
    a = p.parse_args(argv)
    return a.run(a)


if __name__ == "__main__":
    sys.exit(main())
