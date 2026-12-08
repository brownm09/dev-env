"""Copy a tester's final message, verbatim, from its transcript to <reports-dir>/<run>.md.

    py -3 extract.py <run> <subagents-dir>/agent-<id>.jsonl <reports-dir>
"""
import sys
from pathlib import Path

from _transcript import last_text

run, transcript, out = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
text = last_text(transcript)
out.mkdir(parents=True, exist_ok=True)
(out / f"{run}.md").write_text(text + "\n", encoding="utf-8")
print(run, len(text))
