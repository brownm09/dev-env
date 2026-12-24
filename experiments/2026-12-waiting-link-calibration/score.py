"""Score a version of the wait-link check on the labeled corpus (dev-env#1651).

Joins corpus.jsonl (labels, by text hash) with the texts extract.py wrote, runs the check's
wait_without_link() on each, and prints flags on good + not-a-wait (false positives) and on
in-scope bad (hits), for the design half (id % 4 in {0, 1}), the held-out half ({2, 3}) or both.
Messages whose text is missing locally are counted and reported, not scored.

Usage: py -3 score.py [--hook <path>] [--half design|heldout|all] [--texts <candidates.jsonl>]
                      [--corpus <labeled.jsonl>]
Default hook: claude/scripts/stop-waiting-link-check.py; default corpus: this directory's
corpus.jsonl. A pattern change is scored on a freshly labeled corpus of newer messages
(--corpus), since this one's held-out half is spent (dev-env#1780). Exit 1 when the bar
(ADR-184: at most 5% of good + not-a-wait flagged, at least 50% of in-scope bad caught) is
missed, else 0.
"""
import argparse
import importlib.util
import inspect
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent.parent / "claude" / "scripts"
HALVES = {"design": (0, 1), "heldout": (2, 3), "all": (0, 1, 2, 3)}
MAX_FALSE_POSITIVE_RATE = 0.05
MIN_HIT_RATE = 0.50


def load_check(path: Path):
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("chk", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hook", default=str(SCRIPTS / "stop-waiting-link-check.py"))
    ap.add_argument("--half", default="heldout", choices=sorted(HALVES))
    ap.add_argument("--texts", default=str(Path.home() / ".claude" / "scratch" / "waiting-link-candidates.jsonl"))
    ap.add_argument("--corpus", default=str(HERE / "corpus.jsonl"))
    args = ap.parse_args()
    chk = load_check(Path(args.hook))
    # The 2aaf6dc copy takes only the text; later versions also take the surface.
    takes_surface = len(inspect.signature(chk.wait_without_link).parameters) > 1
    texts = {}
    with open(args.texts, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            texts[r["sha256"]] = r["text"]
    counts, missing = {}, 0
    with open(args.corpus, encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            if row["id"] % 4 not in HALVES[args.half]:
                continue
            text = texts.get(row["sha256"])
            if text is None:
                missing += 1
                continue
            key = row["label"] if row["label"] != "bad" else ("bad" if row["kind"] != "other" else "bad-other")
            c = counts.setdefault(key, [0, 0])
            args_ = (text, row["surface"]) if takes_surface else (text,)
            c[0] += chk.wait_without_link(*args_) is not None
            c[1] += 1
    for key, (fired, n) in sorted(counts.items()):
        print(f"{key}: flagged {fired}/{n}")
    g, w, b = (counts.get(k, [0, 0]) for k in ("good", "not-a-wait", "bad"))
    fp, fn_ = g[0] + w[0], g[1] + w[1]
    print(f"false positives {fp}/{fn_} ({fp / max(1, fn_):.1%}); hits {b[0]}/{b[1]} ({b[0] / max(1, b[1]):.1%}); "
          f"missing texts {missing}")
    passed = fp / max(1, fn_) <= MAX_FALSE_POSITIVE_RATE and b[0] / max(1, b[1]) >= MIN_HIT_RATE
    print("bar met" if passed else "bar missed")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
