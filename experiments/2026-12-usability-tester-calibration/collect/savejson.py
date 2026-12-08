"""Save a subagent's final message, verbatim, as scores/<run>.<kind>.json after checking it parses.

    py -3 savejson.py <run> <kind> <agent-id> <scores-dir>
"""
import json
import sys
from pathlib import Path

run, kind, agent, out = sys.argv[1], sys.argv[2], sys.argv[3], Path(sys.argv[4])
t = Path("C:/Users/brown/.claude/projects/C--Users-brown-Git-dev-env--claude-worktrees-dreamy-sammet-3003b4/"
         "c1c385bf-ab17-4d32-a9f5-299fed789c44/subagents") / f"agent-{agent}.jsonl"
last = None
for line in t.read_text(encoding="utf-8").splitlines():
    try:
        rec = json.loads(line)
    except ValueError:
        continue
    msg = rec.get("message") or {}
    if rec.get("type") == "assistant" and msg.get("role") == "assistant":
        texts = [c.get("text", "") for c in msg.get("content") or [] if c.get("type") == "text"]
        if any(x.strip() for x in texts):
            last = "\n".join(texts).strip()
if last is None:
    raise SystemExit(f"{run}: no assistant text")
body = last
if body.startswith("```"):
    body = body.split("\n", 1)[1].rsplit("```", 1)[0]
data = json.loads(body)
out.mkdir(parents=True, exist_ok=True)
(out / f"{run}.{kind}.json").write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
print(run, kind, len(data))
