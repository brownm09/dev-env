"""Read a subagent transcript (`<subagents-dir>/agent-<id>.jsonl`): its records and its final message."""
import json
from pathlib import Path


def records(path):
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            yield json.loads(line)
        except ValueError:
            continue


def last_text(path):
    """The last assistant message that carries text, verbatim; exits if there is none."""
    last = None
    for rec in records(path):
        msg = rec.get("message") or {}
        if rec.get("type") == "assistant" and msg.get("role") == "assistant":
            texts = [c.get("text", "") for c in msg.get("content") or []
                     if isinstance(c, dict) and c.get("type") == "text"]
            if any(t.strip() for t in texts):
                last = "\n".join(texts).strip()
    if last is None:
        raise SystemExit(f"no assistant text in {path}")
    return last
