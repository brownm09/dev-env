# ADR-146: Orphaned-Worktree-Directory Scan-and-Remove Pass in `prune-merged-worktrees.py`

**Date:** 2026-09-29 (revised 2026-12-23 before merge, after `/review` of PR #1117)
**Status:** Accepted
**Tags:** worktrees, prune, disk, windows, silent-failure, git-worktree-remove, shared-module, ADR-051, ADR-058, ADR-105, ADR-161

---

## Context

`prune-merged-worktrees.py` removes a merged, clean worktree with `git worktree remove <path>`. On
Windows that call can fail part-way: `Permission denied`, `Filename too long` (a deep
`node_modules` past MAX_PATH), or `Directory not empty` (a locked file left behind).

Git's `remove_worktree()` deletes the working tree first and then deletes the worktree's admin
folder (`.git/worktrees/<id>`) whether or not the first step succeeded. So a failed removal leaves:

- a folder git no longer lists in `git worktree list`, because its admin folder is gone; and
- inside it, either no `.git` file (the delete reached it) or a `.git` file whose `gitdir:` target no
  longer exists (the delete stopped before reaching it).

Every other check in `prune-merged-worktrees.py` and `_worktree_topology.py` starts from `git worktree
list`, so none can see these folders. In lifting-logbook, 28 of them (about 11.2 GB) built up over
three months with no report ([dev-env#1104](https://github.com/brownm09/dev-env/issues/1104)).

---

## Decision

1. **`_worktree_topology.py` gains a pure helper,** `find_orphaned_worktree_dirs(disk_dirs,
   worktrees)`: the folders under `<primary>/.claude/worktrees/` that `git worktree list` doesn't
   name, compared with the module's `_norm()` path normalization. No filesystem access, no subprocess.

2. **`prune-merged-worktrees.py` gains the filesystem half,** `find_and_remove_orphaned_worktrees()`.
   For each candidate, in this order, it leaves the folder alone when:
   1. it is a symlink or junction (deleting through one would reach its target);
   2. it holds a `.keep-worktree` file: the user's mark, honoured whatever else is true;
   3. its `.git` link still works (`.git` is a directory, or a file whose `gitdir:` target exists),
      or `.git` can't be read or its target can't be resolved (an MSYS or WSL spelling on Windows):
      it is someone's worktree or clone;
   4. anything in it, at any depth, changed in the last 10 minutes: `git worktree add` may be
      creating it, or a build may still be writing in it. The walk never enters a link;
   5. a Claude session used it within the ADR-051 liveness window (reason `SKIP_LIVE_SESSION`);
   6. its `.git` file points at a missing admin folder (a **stale link**), which may hold
      uncommitted work git can no longer see. The user's rule (2026-12-23):
      - in lifting-logbook (`STALE_LINK_IDLE_REPOS`), it is deleted once nothing in it has changed
        for 7 days;
      - elsewhere, it is reported, and deleted 7 days after that report. The report date is kept
        in the ADR-161 last-run state (section `orphan_reported`), which the routine commits only
        after delivering the report, so the 7 days count from a report the user received. A run
        without last-run state (`--full`, `--repo-path`) starts no wait and deletes none of these.
        Nothing is written into the folder, so a date can't outlive a repair or show in
        `git status`. A date is stored as a string, as every last-run value is; one that isn't a
        finite positive time less than one wait past now counts as never reported. A new date starts
        only with the reported wait, never with a passing skip (a recent change, a live session),
        which reports nothing; a committed date is kept through a passing skip, and through a run
        whose scan couldn't look at the folders, and dropped once its folder is gone or its link
        works again.
      - Each report names the `.keep-worktree` path to create.

   Otherwise it deletes the `.git` file first (so a delete the deadline interrupts leaves no stale
   link to wait on again), then the folder deepest-first, never entering a link (a link inside is removed,
   its target left alone), clearing the read-only bit and retrying on `PermissionError` (git marks
   pack files read-only). A folder that still can't be fully deleted is one skip with a fixed reason,
   retried next run. `--dry-run` deletes nothing and records no report date. Paths are spelled as
   `git worktree list` spells them, so a folder keeps one key in the last-run state.

3. **`prune_one()` runs the scan once per repo through `scan_orphans()`, which never raises,** so a
   failure there can't lose the repo's counts or its ADR-161 last-run record. It runs:
   - on the early return for a repo with no GitHub remote too, since the scan needs nothing from
     GitHub; those skips are recorded and reported like any others, and the stored skips of the
     repo's registered worktrees, not examined on that path, stand;
   - after the removal loop, re-reading `git worktree list` only when this run's own removal failed.
     A folder that removal just orphaned skips the age check (the failed removal is what touched it)
     and, once deleted, counts once as pruned. A scan skip replaces the earlier "remove failed" skip
     only when it is itself a finding, so a passing reason can't hide the failure.

   When the scan stops on an error, the folders weren't looked at, so their stored skips and
   dates stand rather than reading as cleared; a no-remote repo reads `git worktree list` once,
   for the scan and its registered worktrees alike.

   Skips go through the same ADR-161 new-skip reporting as every other skip. A folder changed in
   the last 10 minutes and a live session's folder are passing skips.

4. **A deadline.** No orphan delete starts, or continues past its current folder, once the run is
   7 minutes old. Only a folder that would otherwise be deleted is deferred; one kept for any other
   reason keeps that reason. The routine runs the script in one Bash call, which the Bash tool caps at 10
   minutes, so 3 minutes remain for the other repos and the report. The rest are deferred with a
   reported skip, so a backlog that never clears is seen once rather than never.

---

## Judgment calls

**Placed in `prune-merged-worktrees.py`, not `reclaim-worktree-disk.py`.** This script already owns
`git worktree remove` and its result; the scan finishes what that call started. `reclaim-worktree-disk.py`
strips regenerable subfolders from worktrees git still lists and never deletes a whole one.

**A working `.git` link always wins.** Absence from `git worktree list` alone is not enough to delete:
a folder another repo registered, a clone, or anything else placed there has a working link and is
left for manual review. An unreadable `.git` counts as working, so a doubt never deletes.

**Stale links wait instead of going at once.** A part-failed `git worktree remove` only runs on a
clean worktree, but a stale link can also come from a worktree whose admin folder was pruned by hand
with work still in it. The 7-day wait, the report and the keep file let the user rescue such a folder.

**No in-process retry at the point of the original failure.** The scan retries on every scheduled
run, a natural backoff that adds no latency and needs no guess at how long a lock lasts.

---

## Consequences

- **Testing.** `test_worktree_topology.py` (item 22) covers `find_orphaned_worktree_dirs()`.
  `test_prune_merged_worktrees.py` (item 26) covers each check above against real temporary folders,
  including a real read-only file and (on Windows) real junctions, the stale-link rules and their
  report dates, the deadline, `scan_orphans()` never raising, and `prune_one()` end to end with and
  without a GitHub remote and after its own part-failed removal.
- **Observability.** A full report prints one line per folder removed, kept or failed; in last-run
  mode kept and failed folders reach the run's report through the ADR-161 new-skip list, each once,
  because their reasons don't change from run to run.
- **Security.** N/A: local filesystem cleanup, no secrets or authentication.
- **Resilience.** Errors are caught per folder and per repo; a missing `.claude/worktrees/` is a
  no-op; the deadline is checked while listing and between folders, so deleting stops within one
  folder past it.
- **Performance.** One `os.scandir()` per repo, plus a walk of each candidate that stops at the
  first recent change and skips `node_modules`' contents. A second `git worktree list` only after a
  failed removal.
- **Data integrity.** Nothing git still registers, and nothing with a working `.git` link, is ever
  deleted. No branch, commit or ref is touched.

---

## Alternatives rejected

- **`git worktree remove --force` as a fallback.** `--force` only skips git's uncommitted-changes
  check, which `is_dirty()` has already passed; it does nothing about a lock, a long path or a partial
  delete.
- **Deleting stale-link folders at once.** Rejected by the user on 2026-12-23: they may hold work
  only the folder still has.
- **A dated marker file written into the folder** (tried first, before merge). It outlived a repair,
  then showed as an untracked change that kept the repaired worktree from ever being pruned, and an
  old date could delete a folder that broke again with no new report.
- **An in-process retry with backoff.** It can't know how long a lock lasts; the nightly scan retries
  for free.
- **The scan in `reclaim-worktree-disk.py`.** Scope mismatch, as above.
- **Turning on Windows long paths machine-wide.** An elevated system setting is out of scope for this
  script, and the cross-run retry already clears the folders once the lock or partial state clears.

---

## References

- [dev-env#1104](https://github.com/brownm09/dev-env/issues/1104): the issue, with the 2026-09-28
  scale evidence and the 2026-12-23 design record amendment
- Git's `builtin/worktree.c`, `remove_worktree()`: https://github.com/git/git/blob/master/builtin/worktree.c
- `claude/scripts/_worktree_topology.py`, `claude/scripts/prune-merged-worktrees.py`
- [ADR-051](051-worktree-liveness-guard.md): the liveness window reused here
- [ADR-105](105-draft-branch-worktree-squat-guard.md): the closest structural precedent
- [ADR-161](161-maintenance-routines-report-what-changed.md): last-run state and new-skip reporting
