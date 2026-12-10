# ADR-175: A Tracked Counter File Is the Source of the dev-env#1119 "Nth-plus" Ordinal

**Date:** 2026-12-09
**Status:** Accepted
**Closes:** [dev-env#1438](https://github.com/brownm09/dev-env/issues/1438)
**Tags:** journal-compose, journal, conflict-recovery, scripts
**Related:** [ADR-082](082-journal-compose-worktree-isolation.md)

---

## Context

`/journal-compose` writes "the Nth-plus consecutive tracked compose day" that
[dev-env#1119](https://github.com/brownm09/dev-env/issues/1119) recurred into README bullets and the
meta journal. The number lived only in earlier days' prose. When a Step 10.5 `MANUAL_RECONCILE` rebuilt
a README section on a fresh `origin/main`, the coordinator re-derived it by hand and skipped one day
(2026-11-26, found only by re-reading every earlier mention).

## Decision

Keep the count in `dev-env-1119-count.txt` in the engineering-journal repo: a `base N` line plus one
`YYYY-MM-DD` line per compose day that confirmed an occurrence. `claude/scripts/journal-1119-count.py`
`record` adds the day (idempotent) and prints `COUNT=` and `ORDINAL=`; the count is `base` plus the
day's position, so it depends only on the file's content. Step 6.7 of `journal-compose` reads it from
the script. After a conflict, the coordinator takes `origin/main`'s file and runs `record` again.

## Alternatives rejected

- **Enforce it in `journal-compose-meta.py`.** A gate would stop a coordinator that skips `record`, but
  it widens a script and the journal-repo contract beyond the issue. Step 6.7 stays prose, so nothing
  mechanical forces the call; this is the accepted gap.
- **A single integer in the file.** Two draft branches both incrementing it conflict, and a re-run
  double counts. A date list makes `record` idempotent and merges as added lines.
- **Keep deriving it from prose.** The failure this ADR exists to remove.

## Consequences

- The file is created by the first `record --base <N>` run in the journal repo (seed from the latest
  prose count), which is a post-merge step.
- `--base` is ignored once the file exists; fixing a wrong base means editing its first line.
- Ordinal words stop at 99; beyond that the script exits 1.
- Reversible: delete the file and the Step 6.7 paragraph; no other consumer parses the file.
