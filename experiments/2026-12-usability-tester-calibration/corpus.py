#!/usr/bin/env python3
"""The calibration corpus for dev-env#1481: three real UIs, each in a known-good variant (the UI as
it is on main) and a known-bad variant (the same UI with planted usability defects).

Every planted defect is an exact text replacement on the real source, so the difference between the
two variants is exactly the defect list below. `materialize` asserts that each replacement's old text
occurs exactly once, so a change to the real source can't silently drop a defect.

    py -3 experiments/2026-12-usability-tester-calibration/corpus.py <outdir> <ui> <good|bad>

writes one variant of one UI into <outdir>, a folder whose name says nothing about the variant:
- `signoff`: `signoff_queue.py`, the page's source, which `serve_signoff.py` serves over the demo
  fixture;
- `timing`: `hook-timing-report.py` and the `_hookutil.py` it imports, a fixture `ledger/`, an empty
  `ledger-b/`, and no `ledger-old/`;
- `hookmsg`: `message.txt`, the text a session sees when the hook blocks its command.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import random
import shutil
import sys
import time
from contextlib import redirect_stderr
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SCRIPTS = REPO / "claude" / "scripts"

# The command and checkout the hook message is about, in both variants.
HOOK_COMMAND = "git checkout -b feat/retry-backoff"
HOOK_ROOT = "C:/Users/me/Git/app"

# Replacements every variant gets, so the UI runs on fixture data and nothing real is read.
HARNESS = {
    "timing": [
        ('parser.add_argument("--dir", type=Path, default=_hookutil.HEARTBEAT_DIR)',
         'parser.add_argument("--dir", type=Path, default=Path(__file__).resolve().parent / "ledger")'),
    ],
}

# The planted defects. `problem` is the wording the blinded scorer gets: it describes the problem as
# a user would meet it, never as a change to code.
DEFECTS = [
    # --- the sign-off queue page --------------------------------------------------------------
    {"id": "S1", "ui": "signoff", "kind": "misleading label",
     "problem": "The button that leaves a PR for later without recording anything is labelled "
                "'Dismiss', which suggests it rejects or removes the PR, while its description says "
                "it writes nothing and keeps the PR in the queue.",
     "patches": [('accesskey="h">Hold</button>', 'accesskey="h">Dismiss</button>')]},
    {"id": "S2", "ui": "signoff", "kind": "hidden action",
     "problem": "The Request changes box and its Post request button are hidden inside a collapsed "
                "section labelled 'More', so the way to ask for changes isn't visible on the page.",
     "patches": [
         ("'<div class=\"act\"><span class=\"changes\"><label for=\"text\">Request changes:</label>'",
          "'<details><summary>More</summary><div class=\"act\"><span class=\"changes\">"
          "<label for=\"text\">Request changes:</label>'"),
         ("Posts your words as a reply on the PR.</span>'\n                   '</div></form>'",
          "Posts your words as a reply on the PR.</span>'\n                   '</div></details></form>'"),
     ]},
    {"id": "S3", "ui": "signoff", "kind": "wrong count",
     "problem": "The done screen's tally counts a held PR as decided too, so its numbers don't add "
                "up (for example 'Of 3: 3 decided, 1 held').",
     "patches": [('parts = ([f"{len(done) - held - skipped} decided"]',
                  'parts = ([f"{len(done)} decided"]')]},
    {"id": "S4", "ui": "signoff", "kind": "missing feedback",
     "problem": "After an action succeeds (approving, holding, posting a change request) the page "
                "shows no message confirming what was done; it just shows the next PR.",
     "patches": [("self.flash = (self.next_index(), f\"{decision}: {name} ({'; '.join(notes)}).\", False)",
                  "self.flash = None")]},
    {"id": "S5", "ui": "signoff", "kind": "error with no fix",
     "problem": "Posting an empty change request shows only 'Request refused.', which doesn't say "
                "what was wrong or what to do (type what should change).",
     "patches": [('raise ActionError("Say what to change, then press Post request.")',
                  'raise ActionError("Request refused.")')]},
    # --- hook-timing-report.py ------------------------------------------------------------------
    {"id": "T1", "ui": "timing", "kind": "misleading label",
     "problem": "The column holding how many times each hook ran is headed 'Errors', so it reads "
                "as a count of failures, and nothing in the report is labelled as a run count.",
     "patches": [("| # | Hook | Fires |", "| # | Hook | Errors |")]},
    {"id": "T2", "ui": "timing", "kind": "hidden action",
     "problem": "The option that sets the report's time window (--since-hours) isn't shown in the "
                "command's --help or usage, so there's no visible way to narrow the window.",
     "patches": [('parser.add_argument("--since-hours", type=float, default=168.0)',
                  'parser.add_argument("--since-hours", type=float, default=168.0, help=argparse.SUPPRESS)')]},
    {"id": "T3", "ui": "timing", "kind": "wrong count",
     "problem": "The report's heading states a number of hooks that doesn't match the number of "
                "rows in its table.",
     "patches": [('f"Hook durations, last {since_hours:g} hours (ms; startup is sampled)"',
                  'f"Hook durations for {len(rows) + 2} hooks, last {since_hours:g} hours (ms; startup is sampled)"')]},
    {"id": "T4", "ui": "timing", "kind": "missing feedback",
     "problem": "Run against a ledger folder with no timings, the command prints nothing at all, so "
                "you can't tell whether it found no data, failed, or did something else.",
     "patches": [('return f"No hook duration data in the last {since_hours:g} hours.\\n"', 'return ""')]},
    {"id": "T5", "ui": "timing", "kind": "error with no fix",
     "problem": "Pointed at a ledger folder that doesn't exist, the command prints only 'error: "
                "ledger unavailable', without saying which path or why, or what to do.",
     "patches": [('sys.stdout.write(f"No heartbeat ledger at {args.dir}.\\n")\n        return 0',
                  'sys.stdout.write("error: ledger unavailable\\n")\n        return 1')]},
    # --- the canonical-mutate-guard block message --------------------------------------------------
    {"id": "H1", "ui": "hookmsg", "kind": "misleading label",
     "problem": "The line naming the protected checkout is labelled 'Worktree', though the message "
                "says the checkout is a canonical (non-worktree) one.",
     "patches": [("  Root    : ", "  Worktree: ")]},
    {"id": "H2", "ui": "hookmsg", "kind": "hidden action",
     "problem": "The override for when no other session is active (ALLOW_CANONICAL_MUTATE=1) isn't "
                "listed under Remedies; it is mentioned only in passing inside the long first "
                "paragraph.",
     "patches": [
         ("rate limit. See dev-env#453",
          "rate limit (once you've confirmed no other session is active here, prefixing the command "
          "with ALLOW_CANONICAL_MUTATE=1 skips this check). See dev-env#453"),
         (f"\n  2. If you've confirmed no other session is active in this checkout, override:\n"
          f"     ALLOW_CANONICAL_MUTATE=1 {HOOK_COMMAND}", ""),
     ]},
    {"id": "H3", "ui": "hookmsg", "kind": "missing feedback",
     "problem": "The message doesn't say whether the command ran or was stopped, so the reader "
                "can't tell what state the checkout is in.",
     "patches": [("[canonical-mutate-guard] BLOCKED: a command", "[canonical-mutate-guard] a command")]},
    {"id": "H4", "ui": "hookmsg", "kind": "error with no fix",
     "problem": "The remedy says only 'Isolate the work.', with no command or tool named, so the "
                "reader isn't told how to do it.",
     "patches": [(f"  1. Isolate into a worktree — EnterWorktree, or a worktree of the target repo:\n"
                  f"     git -C {HOOK_ROOT} worktree add <path> -b <branch> origin/main",
                  "  1. Isolate the work.")]},
]

UIS = ("signoff", "timing", "hookmsg")


def _replace_once(text: str, old: str, new: str, where: str) -> str:
    count = text.count(old)
    if count != 1:
        raise SystemExit(f"{where}: expected the old text exactly once, found {count}: {old[:70]!r}")
    return text.replace(old, new)


def _apply(text: str, ui: str, variant: str) -> str:
    for old, new in HARNESS.get(ui, []):
        text = _replace_once(text, old, new, f"{ui} harness")
    if variant == "bad":
        for d in DEFECTS:
            if d["ui"] == ui:
                for old, new in d["patches"]:
                    text = _replace_once(text, old, new, d["id"])
    return text


def hook_message() -> str:
    """The clean block message, rendered by the real hook's own function."""
    spec = importlib.util.spec_from_file_location(
        "canonical_guard", SCRIPTS / "pre-tool-use-canonical-mutate-guard.py")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    spec.loader.exec_module(mod)
    err = io.StringIO()
    with redirect_stderr(err):
        try:
            mod._emit_block(HOOK_COMMAND, HOOK_ROOT)
        except SystemExit:
            pass
    return json.loads(err.getvalue())["reason"]


# Fixture ledger: nine real hook names, fires spread over the last 6.5 days. Seeded, so every
# materialization holds the same fires relative to its own "now".
LEDGER_HOOKS = {  # name: (fires, median run_ms)
    "pre-bash-drift-check": (640, 38), "post-tool-use": (590, 61), "dev-env-sync": (210, 420),
    "turn-count-hook": (205, 45), "session-start-sync": (24, 1850), "journal-stop-check": (180, 95),
    "hook-dispatch": (720, 120), "disk-space-check": (22, 240), "idle-refresher": (200, 30),
}


def write_ledger(folder: Path, now: float) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    rng = random.Random(1481)
    for name, (fires, median) in LEDGER_HOOKS.items():
        lines = []
        for _ in range(fires):
            t = now - rng.uniform(60, 6.5 * 86400)
            run = max(1, int(rng.lognormvariate(0, 0.45) * median))
            startup = int(rng.uniform(90, 260)) if rng.random() < 0.1 else None
            lines.append(json.dumps({"t": round(t, 3), "run_ms": run, "startup_ms": startup}))
        (folder / f"{name}.dur.jsonl").write_text("\n".join(sorted(lines)) + "\n", encoding="utf-8")


def materialize(outdir: Path, ui: str, variant: str) -> None:
    if ui not in UIS or variant not in ("good", "bad"):
        raise SystemExit(f"usage: corpus.py <outdir> <{'|'.join(UIS)}> <good|bad>")
    outdir.mkdir(parents=True, exist_ok=True)
    if ui == "signoff":
        src = (SCRIPTS / "signoff-queue.py").read_text(encoding="utf-8")
        (outdir / "signoff_queue.py").write_text(_apply(src, ui, variant), encoding="utf-8")
    elif ui == "timing":
        src = (SCRIPTS / "hook-timing-report.py").read_text(encoding="utf-8")
        (outdir / "hook-timing-report.py").write_text(_apply(src, ui, variant), encoding="utf-8")
        shutil.copyfile(SCRIPTS / "_hookutil.py", outdir / "_hookutil.py")
        write_ledger(outdir / "ledger", time.time())
        (outdir / "ledger-b").mkdir(exist_ok=True)
    else:
        (outdir / "message.txt").write_text(_apply(hook_message(), ui, variant), encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    materialize(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
