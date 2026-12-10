#!/usr/bin/env python3
"""Delete tile shards whose paired issue is confirmed CLOSED, checking every shard on its own.

Purpose: the full sweep behind the weekly `prune-closed-tile-shards` routine (dev-env#973,
ADR-118 Amendment 8). The session-start hook `reconcile-pending-tiles.py` prunes closed tiles
too, but its batched read reaches only each repo's newest ~200 issue/PR numbers, so a shard
for an older issue that closed stays on disk forever (70 of 672 on 2026-12-10). This script
asks each shard's own issue endpoint instead, so no window applies.

Rules, all conservative:
- A shard is deleted only when `check_issue_state` answers exactly CLOSED for the issue named
  by its **filename**, in the repo named by its `url`, and the `url`'s issue number and the
  shard's `issue` field both equal the filename's number.
- Anything else keeps the shard and is reported: an OPEN issue, a failed lookup, an invalid or
  disagreeing `url`, a missing or disagreeing `issue`, or a file that can't be read as a shard.
  Age never removes a shard (the user's decision on dev-env#973).
- Read-only unless `--apply` is given, and `--apply` needs an explicit `--journal`, so a manual
  run can't delete in the shared canonical checkout by default. It never runs git: the routine
  commits the deletions from its own throwaway journal worktree.
- Lookups run `WORKERS` at a time. If the first `ABORT_AFTER_FAILURES` lookups all fail (GitHub
  or auth down), the sweep stops, deletes nothing, and exits 3.

Usage:
    py -3 prune-closed-tile-shards.py [--journal PATH [--apply]]

Prints one `PRUNE <path>` line per closed shard (deleted with --apply), one `UNVERIFIED <path>
(<reason>)` line per shard it kept unconfirmed, a `REASONS <reason>=N; ...` line, then
`SUMMARY pruned=N open=N unverified=N total=N applied=yes|no aborted=yes|no`. Exit 0 on a
completed sweep, 2 on a usage error or a journal with no `sessions/`, 3 when aborted.
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _winsubp  # noqa: F401,E402  (UTF-8 subprocess decoding on Windows)
from _gh_issue_state import (  # noqa: E402
    check_issue_state, is_closed, issue_number_from_url, repo_from_issue_url)
from _journal_shards import iter_tile_shards, project_dirs, shard_number  # noqa: E402

WORKERS = 8
# Per-call timeout. Not latency-critical here, unlike the session hook's 5s.
LOOKUP_TIMEOUT = 10
ABORT_AFTER_FAILURES = 25


def identify(path: Path, entry: dict):
    """(issue, repo) for a shard whose filename, `url` and `issue` agree; else the reason why not."""
    number = shard_number(path)
    url = entry.get("url")
    repo = repo_from_issue_url(url)
    url_number = issue_number_from_url(url)
    if number is None or repo is None or url_number is None:
        return "url failed validation"
    if url_number != number:
        return f"url issue {url_number} != filename {number}"
    if entry.get("issue") != number:
        return f"embedded issue {entry.get('issue')} != filename {number}"
    return number, repo


def classify(journal: Path, state_fn, workers: int = WORKERS):
    """Sort every tile shard into (closed, open, unverified, aborted).

    *state_fn(issue, repo)* returns "OPEN", "CLOSED" or None, like `check_issue_state`. A shard
    whose identity can't be trusted is never looked up, so a bad `url` can't steer a lookup.
    """
    closed: list[Path] = []
    still_open: list[Path] = []
    unverified: list[tuple[Path, str]] = []
    todo: list[tuple[Path, int, str]] = []
    for project in project_dirs(journal):
        tiles = project / "tiles"
        parsed = iter_tile_shards(tiles)
        seen = {path for path, _ in parsed}
        if tiles.is_dir():
            for path in sorted(tiles.glob("*.json")):
                if path not in seen:
                    unverified.append((path, "unreadable or not a numeric shard"))
        for path, entry in parsed:
            ident = identify(path, entry)
            if isinstance(ident, str):
                unverified.append((path, ident))
            else:
                todo.append((path, *ident))

    aborted = False
    failures = 0
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        results = pool.map(lambda item: state_fn(item[1], item[2]), todo)
        for done, ((path, _, _), state) in enumerate(zip(todo, results), start=1):
            if is_closed(state):
                closed.append(path)
            elif state is None:
                failures += 1
                unverified.append((path, "lookup failed"))
            else:
                still_open.append(path)
            if done == ABORT_AFTER_FAILURES and failures == done:
                aborted = True
                break
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return closed, still_open, unverified, aborted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--journal", type=Path, default=None,
                        help="engineering-journal checkout or worktree (default: the canonical)")
    parser.add_argument("--apply", action="store_true",
                        help="delete the closed shards (requires --journal)")
    args = parser.parse_args(argv)
    if args.apply and args.journal is None:
        parser.error("--apply requires --journal: never delete in the shared canonical checkout")
    if args.journal is None:
        from _journal_canon import home_journal_repo
        args.journal = home_journal_repo()
    journal = args.journal
    if not (journal / "sessions").is_dir():
        print(f"no sessions/ directory under {journal}", file=sys.stderr)
        return 2

    closed, still_open, unverified, aborted = classify(
        journal, lambda n, repo: check_issue_state(n, repo, timeout=LOOKUP_TIMEOUT))
    if aborted:
        closed = []
    for path in closed:
        if args.apply:
            path.unlink(missing_ok=True)
        print(f"PRUNE {path.relative_to(journal).as_posix()}")
    for path, reason in unverified:
        print(f"UNVERIFIED {path.relative_to(journal).as_posix()} ({reason})")
    reasons = Counter(re.sub(r"\S*\d\S*", "N", reason) for _, reason in unverified)
    print("REASONS " + ("; ".join(f"{r}={n}" for r, n in sorted(reasons.items())) or "none"))
    total = len(closed) + len(still_open) + len(unverified)
    print(f"SUMMARY pruned={len(closed)} open={len(still_open)} unverified={len(unverified)} "
          f"{'classified_before_abort' if aborted else 'total'}={total} applied={'yes' if args.apply and not aborted else 'no'} "
          f"aborted={'yes' if aborted else 'no'}")
    return 3 if aborted else 0


if __name__ == "__main__":
    sys.exit(main())
