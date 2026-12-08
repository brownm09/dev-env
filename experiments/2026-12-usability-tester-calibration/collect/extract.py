"""Copy a subagent's final message, verbatim, from its transcript to reports/<run>.md.

    py -3 extract.py <run> <transcript.output> <reports-dir>
"""
import json
import sys
from pathlib import Path

run, transcript, out = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
last = None
for line in transcript.read_text(encoding="utf-8").splitlines():
    try:
        rec = json.loads(line)
    except ValueError:
        continue
    msg = rec.get("message") or {}
    if rec.get("type") == "assistant" and msg.get("role") == "assistant":
        texts = [c.get("text", "") for c in msg.get("content") or [] if c.get("type") == "text"]
        if any(t.strip() for t in texts):
            last = "\n".join(texts)
if last is None:
    raise SystemExit(f"{run}: no assistant text in {transcript}")
out.mkdir(parents=True, exist_ok=True)
(out / f"{run}.md").write_text(last.strip() + "\n", encoding="utf-8")
print(run, len(last))
