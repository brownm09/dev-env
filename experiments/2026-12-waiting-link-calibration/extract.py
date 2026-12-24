"""Collect candidate wait messages from local transcripts (dev-env#1651).

Reads every main-session transcript under ~/.claude/projects modified on or after --since,
takes each surface the user saw (assistant text, AskUserQuestion question with options, wrap_up
ask and recap) from records dated on or after --since, keeps those a broad wait pattern matches,
de-duplicates by exact text, and writes them to --out as JSONL with a sha256 of the text.

The output holds message text, so it stays outside the repo (default: the scratch directory).
corpus.jsonl, which is committed, holds only the hashes, session ids and labels.

Usage: py -3 extract.py [--since 2026-12-13] [--out <path>]
"""
import argparse
import hashlib
import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent.parent / "claude" / "scripts"
sys.path.insert(0, str(SCRIPTS))
# The 2aaf6dc copy supplies surfaces(): which parts of a record the user saw.
_spec = importlib.util.spec_from_file_location("chk", HERE / "check_at_2aaf6dc.py")
chk = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chk)
FENCE = re.compile(r"```.*?```", re.DOTALL)

# Broader than any version of the check, so the corpus holds the check's misses too.
BROAD = re.compile(
    r"waiting (?:for|on) (?:you|your)|waits? (?:for|on) (?:you|your)|awaiting your|needs? (?:you|your)\b"
    r"|asking you|is yours|your (?:answer|sign-?off|approval|token|decision|go-ahead|reply|input)\b"
    r"|terminal tab|needs_input|needs the user|waiting on the user|blocked on you",
    re.I)


def digest(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-12-13")
    ap.add_argument("--out", default=str(Path.home() / ".claude" / "scratch" / "waiting-link-candidates.jsonl"))
    args = ap.parse_args()
    since_epoch = time.mktime(time.strptime(args.since, "%Y-%m-%d"))
    root = Path.home() / ".claude" / "projects"
    seen = set()
    n = 0
    with open(args.out, "w", encoding="utf-8") as out:
        for dirpath, _dirs, files in os.walk(root):
            if "subagents" in dirpath:
                continue
            for fn in sorted(files):
                p = Path(dirpath) / fn
                if not fn.endswith(".jsonl") or p.stat().st_mtime < since_epoch:
                    continue
                with open(p, encoding="utf-8", errors="replace") as f:
                    for line in f:
                        try:
                            r = json.loads(line)
                        except ValueError:
                            continue
                        if (not isinstance(r, dict) or r.get("type") != "assistant" or r.get("isSidechain")
                                or (r.get("timestamp") or "") < args.since):
                            continue
                        for kind, text in chk.surfaces([r]):
                            h = digest(text)
                            if h in seen or not BROAD.search(FENCE.sub(" ", text)):
                                continue
                            seen.add(h)
                            n += 1
                            out.write(json.dumps({"sha256": h, "session_id": p.stem, "ts": r.get("timestamp"),
                                                  "surface": kind, "text": text}, ensure_ascii=False) + "\n")
    print(f"{n} candidates -> {args.out}")


if __name__ == "__main__":
    main()
