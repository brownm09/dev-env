"""Build ../runs.json: per tester run, its subagent, tokens, tool calls, time and a tool-call audit.

    py -3 build_runs.py <subagents-dir>

Reads ledger-testers.txt (run, agent, tokens, tool uses, ms per tester) and ledger-scoring.txt
(run, detect|check, agent, tokens per scorer and checker call) beside this script, ../plan.json,
and each tester's transcript <subagents-dir>/agent-<id>.jsonl. Each tool call is counted once by
its id, since a transcript can repeat a block.
"""
import json
import sys
from collections import Counter
from pathlib import Path

from _transcript import records

HERE = Path(__file__).resolve().parent
EXP = HERE.parent
if len(sys.argv) != 2:
    raise SystemExit(__doc__)
SUB = Path(sys.argv[1])
plan = {r["run"]: r for r in json.loads((EXP / "plan.json").read_text(encoding="utf-8"))["runs"]}


def models(agent):
    """The model IDs a subagent's responses carry, and how many distinct responses it gave."""
    seen, ids = set(), set()
    for rec in records(SUB / f"agent-{agent}.jsonl"):
        msg = rec.get("message") or {}
        if rec.get("type") == "assistant" and msg.get("model"):
            seen.add(msg["model"])
            ids.add(msg.get("id"))
    return {"models": sorted(seen), "responses": len(ids)}


def audit(agent):
    names, urls, commands, failed = Counter(), [], [], []
    seen_use, seen_result, pending = set(), set(), {}
    for rec in records(SUB / f"agent-{agent}.jsonl"):
        for b in (rec.get("message") or {}).get("content") or []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and b.get("id") not in seen_use:
                seen_use.add(b.get("id"))
                names[b["name"]] += 1
                inp = b.get("input") or {}
                if inp.get("url"):
                    urls.append(inp["url"])
                if inp.get("command"):
                    commands.append(inp["command"])
                pending[b.get("id")] = b["name"]
            elif (b.get("type") == "tool_result" and b.get("is_error")
                  and b.get("tool_use_id") not in seen_result):
                seen_result.add(b.get("tool_use_id"))
                text = b.get("content")
                if isinstance(text, list):
                    text = " ".join(c.get("text", "") for c in text if isinstance(c, dict))
                failed.append({"tool": pending.get(b.get("tool_use_id")), "error": str(text)[:160]})
    return {"tools": dict(names), "urls": urls, "commands": commands, "errored_calls": failed}


def ledger(name, header):
    """The ledger's rows after its header line, which must read exactly `header`."""
    path = HERE / name
    if not path.is_file():
        raise SystemExit(f"missing ledger: {path}")
    rows = [line.split() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not rows or rows[0] != header.split():
        raise SystemExit(f"{path}: first line must be the header `{header}`")
    return rows[1:]


runs = {}
for run, agent, tokens, tools, ms in ledger("ledger-testers.txt", "run agent tokens tool_uses duration_ms"):
    runs[run] = {"ui": plan[run]["ui"], "variant": plan[run]["variant"], "rep": plan[run]["rep"],
                 "tester": {"agent": agent, **models(agent), "tokens": int(tokens), "tool_uses": int(tools),
                            "duration_ms": int(ms), "audit": audit(agent)}}
role = {"detect": "detection_scorer", "check": "problem_checker"}
for run, kind, agent, tokens in ledger("ledger-scoring.txt", "run kind agent tokens"):
    runs[run][role[kind]] = {"agent": agent, **models(agent), "tokens": int(tokens)}
missing = [r for r, v in runs.items() if set(role.values()) - set(v)]
if missing:
    raise SystemExit(f"no scorer or checker entry for {missing}")
(EXP / "runs.json").write_text(json.dumps(dict(sorted(runs.items())), indent=1, ensure_ascii=False) + "\n",
                               encoding="utf-8")
for r, v in sorted(runs.items()):
    a = v["tester"]["audit"]
    hosts = sorted({u.split("/")[2] for u in a["urls"]})
    print(r, v["ui"], v["variant"], sum(a["tools"].values()), v["tester"]["tool_uses"], hosts,
          len(a["errored_calls"]), v["tester"]["models"], v["detection_scorer"]["models"],
          v["problem_checker"]["models"])
print("tester responses:", sum(v["tester"]["responses"] for v in runs.values()))
