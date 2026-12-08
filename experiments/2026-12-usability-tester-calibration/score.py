#!/usr/bin/env python3
"""Compute the pre-registered outcomes for dev-env#1481 from the recorded scores. Written and frozen
before any tester ran.

    py -3 experiments/2026-12-usability-tester-calibration/score.py

Reads plan.json, scores/<run>.detect.json (the detection scorer's JSON) and
scores/<run>.check.json (the problem checker's JSON); prints and writes results.json.

Outcome map (frozen):
- scorer false-match rate on good-variant reports > 0.10  -> inconclusive, confounded by T2
- pooled detection on bad-variant reports >= 0.60         -> supported
- pooled detection <= 0.40                                 -> refuted
- otherwise                                                -> inconclusive, between the bars
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from corpus import DEFECTS  # noqa: E402

SUPPORT, REFUTE, FALSE_MATCH_MAX = 0.60, 0.40, 0.10


def rate(num, den):
    return None if den == 0 else round(num / den, 3)


def main():
    plan = json.loads((HERE / "plan.json").read_text(encoding="utf-8"))
    kind = {d["id"]: d["kind"] for d in DEFECTS}
    ui_of = {d["id"]: d["ui"] for d in DEFECTS}
    cells = []  # (run, ui, variant, defect, detected)
    reports = []  # (run, ui, variant, class)
    for r in plan["runs"]:
        det = json.loads((HERE / "scores" / f"{r['run']}.detect.json").read_text(encoding="utf-8"))
        for d in DEFECTS:
            if d["ui"] == r["ui"]:
                cells.append((r["run"], r["ui"], r["variant"], d["id"], bool(det[d["id"]]["detected"])))
        chk = json.loads((HERE / "scores" / f"{r['run']}.check.json").read_text(encoding="utf-8"))
        reports += [(r["run"], r["ui"], r["variant"], p["class"]) for p in chk]

    bad = [c for c in cells if c[2] == "bad"]
    good = [c for c in cells if c[2] == "good"]
    pooled = rate(sum(c[4] for c in bad), len(bad))
    false_match = rate(sum(c[4] for c in good), len(good))

    if false_match is None or false_match > FALSE_MATCH_MAX:
        verdict = "inconclusive — confounded by T2 (scorer false-match rate above 0.10)"
    elif pooled >= SUPPORT:
        verdict = "supported"
    elif pooled <= REFUTE:
        verdict = "refuted"
    else:
        verdict = "inconclusive — between the bars"

    def group(key):
        out = defaultdict(lambda: [0, 0])
        for c in bad:
            out[key(c)][0] += c[4]
            out[key(c)][1] += 1
        return {k: {"detected": v[0], "of": v[1], "rate": rate(*v)} for k, v in sorted(out.items())}

    def reports_by(variant):
        sub = [p for p in reports if p[2] == variant]
        counts = defaultdict(int)
        for p in sub:
            counts[p[3]] += 1
        ui_problems = counts["confirmed"] + counts["not confirmed"]
        return {"problems": len(sub), **dict(counts),
                "false_report_rate": rate(counts["not confirmed"], ui_problems)}

    per_run = defaultdict(lambda: {"detected": 0, "of": 0})
    for c in cells:
        per_run[c[0]]["ui"], per_run[c[0]]["variant"] = c[1], c[2]
        per_run[c[0]]["detected"] += c[4]
        per_run[c[0]]["of"] += 1
    for p in reports:
        per_run[p[0]][p[3]] = per_run[p[0]].get(p[3], 0) + 1

    results = {
        "verdict": verdict,
        "primary": {"pooled_detection": pooled, "detected": sum(c[4] for c in bad), "of": len(bad)},
        "scorer_false_match_on_good": {"rate": false_match, "matched": sum(c[4] for c in good), "of": len(good)},
        "by_ui": group(lambda c: c[1]),
        "by_kind": group(lambda c: kind[c[3]]),
        "by_defect": group(lambda c: c[3]),
        "secondary_reports": {"good": reports_by("good"), "bad": reports_by("bad")},
        "per_run": dict(sorted(per_run.items())),
        "cells": [{"run": c[0], "ui": c[1], "variant": c[2], "defect": c[3], "detected": c[4]} for c in cells],
    }
    assert all(ui_of[c[3]] == c[1] for c in cells)
    (HERE / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({k: results[k] for k in ("verdict", "primary", "scorer_false_match_on_good", "by_ui",
                                              "by_kind", "secondary_reports")}, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
