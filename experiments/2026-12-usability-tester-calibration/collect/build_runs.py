"""Build runs.json: per tester run, its subagent, tokens, tool calls, time and a tool-call audit,
read from ledger.txt and each subagent transcript.

    py -3 build_runs.py <experiment-dir>
"""
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXP = Path(sys.argv[1])
SUB = Path("C:/Users/brown/.claude/projects/C--Users-brown-Git-dev-env--claude-worktrees-dreamy-sammet-3003b4/"
           "c1c385bf-ab17-4d32-a9f5-299fed789c44/subagents")
plan = {r["run"]: r for r in json.loads((EXP / "plan.json").read_text(encoding="utf-8"))["runs"]}


def audit(agent):
    names, urls, commands, denied = Counter(), [], [], []
    pending = {}
    for line in (SUB / f"agent-{agent}.jsonl").read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        for b in (rec.get("message") or {}).get("content") or []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                names[b["name"]] += 1
                inp = b.get("input") or {}
                if inp.get("url"):
                    urls.append(inp["url"])
                if inp.get("command"):
                    commands.append(inp["command"])
                pending[b.get("id")] = b["name"]
            elif b.get("type") == "tool_result" and b.get("is_error"):
                text = b.get("content")
                if isinstance(text, list):
                    text = " ".join(c.get("text", "") for c in text if isinstance(c, dict))
                denied.append({"tool": pending.get(b.get("tool_use_id")), "error": str(text)[:160]})
    return {"tools": dict(names), "urls": urls, "commands": commands, "errored_calls": denied}


def scorer_rows(path, kind):
    rows = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").split("\n"):
            parts = line.split()
            if len(parts) == 4 and parts[1] == kind:
                rows[parts[0]] = {"agent": parts[2], "tokens": int(parts[3])}
    return rows


runs = {}
for line in (HERE / "ledger-testers.txt").read_text(encoding="utf-8").splitlines()[1:]:
    if not line.strip():
        continue
    run, agent, tokens, tools, ms = line.split()
    runs[run] = {"ui": plan[run]["ui"], "variant": plan[run]["variant"], "rep": plan[run]["rep"],
                 "tester": {"agent": agent, "model": "sonnet", "tokens": int(tokens), "tool_uses": int(tools),
                            "duration_ms": int(ms), "audit": audit(agent)}}
for kind in ("detect", "check"):
    for run, row in scorer_rows(HERE / "ledger-scoring.txt", kind).items():
        runs[run][{"detect": "detection_scorer", "check": "problem_checker"}[kind]] = {**row, "model": "opus"}
(EXP / "runs.json").write_text(json.dumps(dict(sorted(runs.items())), indent=1, ensure_ascii=False) + "\n",
                               encoding="utf-8")
print(len(runs), "runs")
for r, v in sorted(runs.items()):
    a = v["tester"]["audit"]
    hosts = sorted({u.split("/")[2] for u in a["urls"]})
    print(r, v["ui"], v["variant"], a["tools"], hosts, len(a["commands"]), a["errored_calls"][:2])
