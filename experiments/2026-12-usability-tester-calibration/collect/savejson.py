"""Save a scorer's or checker's final message as <scores-dir>/<run>.<kind>.json, after checking it parses.

    py -3 savejson.py <run> <detect|check> <subagents-dir>/agent-<id>.jsonl <scores-dir>
"""
import json
import sys
from pathlib import Path

from _transcript import last_text

run, kind, transcript, out = sys.argv[1], sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4])
body = last_text(transcript)
if body.startswith("```"):
    body = body.split("\n", 1)[1].rsplit("```", 1)[0]
data = json.loads(body)
out.mkdir(parents=True, exist_ok=True)
(out / f"{run}.{kind}.json").write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
print(run, kind, len(data))
