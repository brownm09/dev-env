#!/usr/bin/env python3
"""Delete tile shards whose paired issue is confirmed CLOSED, checking every shard on its own.

Purpose: the full sweep behind the weekly `prune-closed-tile-shards` routine (dev-env#973,
ADR-118 Amendment 8). The session-start hook `reconcile-pending-tiles.py` prunes closed tiles
too, but its batched read reaches only each repo's newest ~200 issue/PR numbers, so a shard
for an older issue that closed stays on disk forever (68 of 673 on 2026-12-10). This script
asks each shard's own issue endpoint instead, so no window applies.

Rules, all conservative:
- A shard is deleted only when `check_issue_state` answers exactly CLOSED for the issue named
  by its **filename**, in the repo named by its validated `url`.
- Anything else keeps the shard: an OPEN issue, a failed lookup, an invalid `url`, or an
  embedded `issue` that disagrees with the filename. Age never removes a shard (the user's
  decision on dev-env#973: closing the issue is the only removal signal).
- Read-only unless `--apply` is given. It never runs git: the routine commits the deletions
  from its own throwaway journal worktree.

Usage:
    py -3 prune-closed-tile-shards.py [--journal PATH] [--apply]

Prints one `PRUNE <path>` line per closed shard (deleted with --apply), one `UNVERIFIED <path>
(<reason>)` line per shard it could not confirm, then a `SUMMARY pruned=N open=N unverified=N
total=N applied=yes|no` line. Exit 0 on a completed sweep, 2 when the journal has no
`sessions/` directory.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _winsubp  # noqa: F401,E402  (UTF-8 subprocess decoding on Windows)
from _gh_issue_state import check_issue_state, is_closed, repo_from_issue_url  # noqa: E402
from _journal_canon import home_journal_repo  # noqa: E402
from _journal_shards import iter_tile_shards, project_dirs, shard_number  # noqa: E402


def classify(journal: Path, state_fn) -> tuple[list[Path], list[Path], list[tuple[Path, str]]]:
    """Sort every tile shard into (closed, open, unverified). Looks up each issue via *state_fn*.

    *state_fn(issue, repo)* returns "OPEN", "CLOSED" or None, like `check_issue_state`. A shard
    whose identity can't be trusted is never looked up, so a bad `url` can't steer a lookup.
    """
    closed: list[Path] = []
    still_open: list[Path] = []
    unverified: list[tuple[Path, str]] = []
    for project in project_dirs(journal):
        for path, entry in iter_tile_shards(project / "tiles"):
            number = shard_number(path)
            repo = repo_from_issue_url(entry.get("url"))
            embedded = entry.get("issue")
            if number is None or repo is None:
                unverified.append((path, "url failed validation"))
                continue
            if embedded is not None and embedded != number:
                unverified.append((path, f"embedded issue {embedded} != filename {number}"))
                continue
            state = state_fn(number, repo)
            if is_closed(state):
                closed.append(path)
            elif state is None:
                unverified.append((path, "lookup failed"))
            else:
                still_open.append(path)
    return closed, still_open, unverified


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--journal", type=Path, default=None,
                        help="engineering-journal checkout or worktree (default: the canonical)")
    parser.add_argument("--apply", action="store_true", help="delete the closed shards")
    args = parser.parse_args(argv)
    journal = args.journal or home_journal_repo()
    if not (journal / "sessions").is_dir():
        print(f"no sessions/ directory under {journal}", file=sys.stderr)
        return 2

    closed, still_open, unverified = classify(journal, check_issue_state)
    for path in closed:
        if args.apply:
            path.unlink(missing_ok=True)
        print(f"PRUNE {path.relative_to(journal).as_posix()}")
    for path, reason in unverified:
        print(f"UNVERIFIED {path.relative_to(journal).as_posix()} ({reason})")
    total = len(closed) + len(still_open) + len(unverified)
    print(f"SUMMARY pruned={len(closed)} open={len(still_open)} unverified={len(unverified)} "
          f"total={total} applied={'yes' if args.apply else 'no'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
