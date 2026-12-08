#!/usr/bin/env python3
"""Write plan.json: the 18 tester runs (3 UIs x 2 variants x k=3), their neutral run IDs, the order
they run in and the order their reports are scored in. Seeded, so re-running it writes the same
plan. Frozen with the pre-registration on dev-env#1481.

    py -3 experiments/2026-12-usability-tester-calibration/plan.py
"""
import json
import random
from pathlib import Path

K = 3
UIS = ("signoff", "timing", "hookmsg")
HERE = Path(__file__).resolve().parent


def main():
    rng = random.Random(14810)
    cells = [(ui, v, rep) for ui in UIS for v in ("good", "bad") for rep in range(1, K + 1)]
    ids = [f"r{n:02d}" for n in range(1, len(cells) + 1)]
    rng.shuffle(ids)
    runs = [{"run": rid, "ui": ui, "variant": v, "rep": rep} for rid, (ui, v, rep) in zip(ids, cells)]
    runs.sort(key=lambda r: r["run"])
    run_order = [r["run"] for r in runs]
    rng.shuffle(run_order)  # signoff runs share one browser, so they run one at a time in this order
    score_order = [r["run"] for r in runs]
    rng.shuffle(score_order)
    (HERE / "plan.json").write_text(json.dumps(
        {"k": K, "runs": runs, "run_order": run_order, "score_order": score_order}, indent=1) + "\n",
        encoding="utf-8")


if __name__ == "__main__":
    main()
