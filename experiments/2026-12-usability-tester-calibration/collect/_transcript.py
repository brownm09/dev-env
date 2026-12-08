"""Read a subagent transcript (`<subagents-dir>/agent-<id>.jsonl`): its records and its final message."""
import json
from pathlib import Path


def records(path):
    """Each JSON record, one per line. Exits on a line that doesn't parse (a transcript still being
    written, or a damaged one) rather than skip it and return an earlier message as the final one."""
    # Split on "\n" only: str.splitlines() also breaks on U+2028, U+2029 and U+0085 inside a record.
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").split("\n"), 1):
        if not line.strip():
            continue
        try:
            yield json.loads(line)
        except ValueError:
            raise SystemExit(f"{path}: line {n} is not JSON; is the transcript complete?")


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
