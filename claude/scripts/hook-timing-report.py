#!/usr/bin/env python3
"""hook-timing-report.py — summarize per-hook durations from the heartbeat ledger.

Every wired hook calls ``_hookutil.record_heartbeat`` as the first statement of
``main()``. Since dev-env#848 that call also appends one line per fire to
``~/.claude/scratch/hook-heartbeat/<hook>.dur.jsonl``:

    {"t": <unix time>, "run_ms": <hook body wall time>, "startup_ms": <int or null>}

``run_ms`` runs from ``main()``'s first statement to process exit; for a handler run
by ``hook-dispatch.py`` (ADR-151) it runs from the start of executing its file to its
return, so it includes the handler's compile and imports, and ``startup_ms`` is null
(the dispatcher's own row carries the process start). ``startup_ms``
runs from the py launcher's process creation to that first statement, so it
covers launcher start, interpreter start and the hook's module imports. It is
sampled (one fire in ``_hookutil.STARTUP_SAMPLE_EVERY``) because measuring it
needs ctypes, so most lines carry ``null``.

This report prints one row per hook: fires, the median and 90th percentile of
each measure, how many startup samples back the startup columns, and how many
hours back the hook's data reaches. Each file keeps its newest 2,000 lines, so a
hook that fires on every tool call may hold far less than the window asks for;
snapshot a baseline before the change it is meant to measure ships. A fire that
Claude Code kills at its hook timeout writes no line, so the 90th percentile is
a lower bound on the slow tail. Its job is
the before/after evidence for the hot-path gating (dev-env#849) and the hook
dispatcher (dev-env#851): the dispatcher removes a launch per hook, so the
startup columns are what it should shrink.

Read-only. The report goes to stdout; exit 0 even when there is no data (it
says so), non-zero only on a usage error. Stdlib only, no subprocess.

Usage:
    py -3 claude/scripts/hook-timing-report.py [--since-hours N] [--dir PATH]

Options:
    --since-hours N   Only fires in the last N hours (default 168, one week).
    --dir PATH        Ledger directory (default: _hookutil.HEARTBEAT_DIR).

See ADR-106 (heartbeat ledger), Amendment 2.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import _hookutil


def percentile(values: list[int], pct: float) -> int | None:
    """Nearest-rank percentile of *values*, or ``None`` when empty."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(1, math.ceil(len(ordered) * pct / 100)) - 1]


def load_hook(path: Path, since: float) -> dict:
    """Run and startup samples from one ``.dur.jsonl`` file, fires at/after *since*.

    Malformed lines are skipped: the writer is best-effort and a torn line from
    a concurrent compaction is possible."""
    runs: list[int] = []
    startups: list[int] = []
    fire_times: list[float] = []
    oldest: float | None = None
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(rec, dict) or not isinstance(rec.get("t"), (int, float)):
            continue
        if rec["t"] < since:
            continue
        if isinstance(rec.get("run_ms"), int):
            runs.append(rec["run_ms"])
            fire_times.append(rec["t"])
            oldest = rec["t"] if oldest is None else min(oldest, rec["t"])
        if isinstance(rec.get("startup_ms"), int):
            startups.append(rec["startup_ms"])
    return {"runs": runs, "startups": startups, "oldest": oldest, "fire_times": fire_times}


def build_rows(ledger: Path, since: float, now: float) -> list[dict]:
    """One row per hook with any fire in the window, slowest median run first."""
    rows = []
    for path in sorted(ledger.glob(f"*{_hookutil.DURATION_SUFFIX}")):
        data = load_hook(path, since)
        if not data["runs"]:
            continue
        rows.append({
            # max: a sample stamped in the same clock tick can read as just after `now`.
            "span_h": round(max(now - data["oldest"], 0) / 3600, 1),
            "hook": path.name[: -len(_hookutil.DURATION_SUFFIX)],
            "fires": len(data["runs"]),
            "run_p50": percentile(data["runs"], 50),
            "run_p90": percentile(data["runs"], 90),
            "startup_p50": percentile(data["startups"], 50),
            "startup_p90": percentile(data["startups"], 90),
            "startup_n": len(data["startups"]),
        })
    rows.sort(key=lambda r: (-r["run_p50"], r["hook"]))
    return rows


LEGEND = f"""\
Columns (times in milliseconds; rows sorted by Run p50, slowest first):
  Fires            fires recorded in the window
  Run p50, p90     median and 90th percentile of run time: the hook's own work, from its main() to exit
  Startup p50, p90 the same for startup time: from the py launcher starting the process to main(),
                   so launcher, interpreter and imports. Measured on 1 fire in {_hookutil.STARTUP_SAMPLE_EVERY};
                   '-' when no fire in the window was measured
  Startup samples  how many measured fires the startup columns come from
  Data spans (h)   how many hours ago the hook's oldest fire in the window was. A file keeps only
                   its newest 2,000 fires, so a busy hook's data may not reach back the whole window
"""


def no_data(ledger: Path, since_hours: float, now: float) -> str:
    """Why there are no rows: no files at all, no duration files, or only older fires."""
    files = list(ledger.glob(f"*{_hookutil.DURATION_SUFFIX}"))
    if files:
        newest = max((t for f in files for t in load_hook(f, 0)["fire_times"]), default=None)
        hint = ("Try a larger --since-hours." if newest is None else
                f"The newest is {int((now - newest) // 3600)} hours old: --since-hours "
                f"{int((now - newest) // 3600) + 1} shows it.")
        return (f"No hook duration data in the last {since_hours:g} hours: {ledger} has "
                f"{len(files)} *{_hookutil.DURATION_SUFFIX} file(s), but every fire in them is older. "
                f"{hint}\n")
    what = "is empty" if not any(ledger.iterdir()) else f"has no *{_hookutil.DURATION_SUFFIX} files"
    where = ("" if ledger == _hookutil.HEARTBEAT_DIR else
             f" The default ledger is {_hookutil.HEARTBEAT_DIR}.")
    return (f"No hook duration data: {ledger} {what}. Each wired hook writes "
            f"<hook>{_hookutil.DURATION_SUFFIX} there when it fires, so none has fired since "
            f"the ledger was cleared, or --dir names the wrong folder.{where}\n")


def render(rows: list[dict], since_hours: float) -> str:
    def show(value: int | None) -> str:
        return "-" if value is None else str(value)

    lines = [
        f"Hook durations, last {since_hours:g} hours (ms; startup is sampled; slowest Run p50 first)",
        "",
        "| # | Hook | Fires | Run p50 | Run p90 | Startup p50 | Startup p90 | Startup samples | Data spans (h) |",
        "|---|------|-------|---------|---------|-------------|-------------|-----------------|----------------|",
    ]
    for i, r in enumerate(rows, 1):
        lines.append(
            f"| {i} | {r['hook']} | {r['fires']} | {r['run_p50']} | {r['run_p90']} | "
            f"{show(r['startup_p50'])} | {show(r['startup_p90'])} | {r['startup_n']} | {r['span_h']:g} |"
        )
    return "\n".join(lines) + "\n\n" + LEGEND


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Summarize per-hook durations from the heartbeat ledger.",
        epilog="Prints one row per hook with the median and 90th percentile of its run and startup "
               "times, and a legend for each column.")
    parser.add_argument("--since-hours", type=float, default=168.0, metavar="N",
                        help="only count fires from the N hours before now; a positive number "
                             "(default: 168, one week)")
    parser.add_argument("--dir", type=Path, default=_hookutil.HEARTBEAT_DIR, metavar="PATH",
                        help=f"the heartbeat ledger folder, holding one <hook>{_hookutil.DURATION_SUFFIX} "
                             f"file per wired hook (default: {_hookutil.HEARTBEAT_DIR})")
    args = parser.parse_args(argv)
    if args.since_hours <= 0:
        parser.error("--since-hours must be positive")
    if not args.dir.is_dir():
        sys.stdout.write(
            f"No heartbeat ledger at {args.dir}: the folder does not exist. It should hold one "
            f"<hook>{_hookutil.DURATION_SUFFIX} file per wired hook, which the hook writes when it "
            f"first fires. Pass --dir if the ledger is somewhere else.\n")
        return 0
    now = time.time()
    rows = build_rows(args.dir, now - args.since_hours * 3600, now)
    sys.stdout.write(render(rows, args.since_hours) if rows else no_data(args.dir, args.since_hours, now))
    return 0


if __name__ == "__main__":
    sys.exit(main())
