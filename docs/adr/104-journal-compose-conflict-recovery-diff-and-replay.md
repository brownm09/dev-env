# ADR-104 — Diff-and-Replay Conflict Recovery in journal-compose Step 10.5

**Date:** 2026-07-12
**Status:** Accepted (amended 2026-07-23, 2026-10-13, 2026-11-12 — see Amendments 1–3)
**Tags:** journal, composition, skill, git, merge-tree, conflict-recovery, compaction, checkpoint, diff-and-replay, three-way-merge, both-sides-changed, data-loss, silent-failure, shared-script, testing, crlf, msys, correction, adr-056, adr-080, adr-082, adr-119, adr-120

---

## Context

When Step 10.5 of `claude/skills/journal-compose/SKILL.md` detects that the day's draft branch
cannot merge cleanly into `origin/main` (`CONFLICT_LINES > 0`), it recovers by moving the compose
worktree onto a fresh `compose/YYYY-MM-DD` branch cut from `origin/main`, then re-applying just
the day's composed output onto it. Before this change, "re-applying the composed output" was a
hand-maintained allowlist:

```bash
git -C "$WT" checkout "$PREV" -- \
  sessions/<project>/YYYY-MM-DD-<slug>.md \
  sessions/<project>/README.md \
  README.md
[ -f "$WT/sessions/<project>/open-prs.jsonl" ] && git -C "$WT" checkout "$PREV" -- sessions/<project>/open-prs.jsonl
[ -d "$WT/sessions/<project>/open-prs" ] && git -C "$WT" checkout "$PREV" -- sessions/<project>/open-prs
# ...then a hand-derived loop re-removing the exact PR-shard numbers Step 9.5 already reconciled
```

`git checkout <commit> -- <path>` only *adds or updates* files present in `<commit>`; it never
deletes a file that exists in the working tree but is absent from `<commit>`. Since the fresh
`compose/YYYY-MM-DD` branch starts from `origin/main` — which still has the *stale*,
not-yet-reconciled `open-prs/<N>.json` shards Step 9.5 already verified-and-removed on the draft
branch — every deletion the day's sessions made had to be re-derived and re-applied by hand as a
second, parallel bookkeeping step ("2b").

**Incident (dev-env#684, closed 2026-07-09):** exactly this gap resurrected open-PR shards
already deleted on the source branch, fixed only as a one-off manual recovery (engineering-journal
PRs [#159](https://github.com/brownm09/engineering-journal/pull/159)/[#160](https://github.com/brownm09/engineering-journal/pull/160)).
The fix patched that one incident, not the mechanism — the allowlist still knew about exactly two
deletable classes (`open-prs.jsonl`, `open-prs/*.json`) and nothing else. Any other file class a
session might legitimately delete on the draft branch — a stub, a manifest shard, a future
`sessions/<project>/reports/*.md` (per global CLAUDE.md's report/analysis journal trigger), or
anything not yet invented — would silently reappear on `compose/YYYY-MM-DD` the same way, because
nothing in the recovery path *asks what the draft branch actually deleted*. dev-env#742 was filed
to close the systemic gap, not just re-run the #684 fix for a new file class.

---

## Decision

Replace the allowlist with a genuine diff-and-replay: compute what the draft branch actually
added, modified, or deleted relative to the point it diverged from `origin/main`, and replay
exactly that onto the fresh compose branch.

```bash
git -C "$WT" diff --no-renames --name-status "$MERGE_BASE" "$PREV" -- \
    "sessions/<project>/" README.md > "$WT/.compose-diff-plan.txt"
while IFS=$'\t' read -r STATUS FILEPATH; do
  case "$STATUS" in
    A|M) git -C "$WT" checkout "$PREV" -- "$FILEPATH" ;;
    D)   [ -e "$WT/$FILEPATH" ] && git -C "$WT" rm --quiet -- "$FILEPATH" ;;
    *)   echo "WARNING: unhandled diff status '$STATUS' for $FILEPATH — inspect manually" ;;
  esac
done < "$WT/.compose-diff-plan.txt"
rm -f "$WT/.compose-diff-plan.txt"
```

- `$MERGE_BASE` is already computed by the Step 10.5 conflict probe (ADR-080) as
  `git merge-base HEAD origin/main` — the exact point the draft branch diverged.
- `$PREV` is the draft branch's tip (captured before the branch switch), i.e. the cumulative net
  effect of every session's commits that day: stub/manifest adds *and* deletes, shard adds *and*
  Step 9.5's reconciliation deletes, and the just-committed composed output.
- `A`/`M` replay as a `checkout <path-from-PREV>` (same effect as the old allowlist's checkouts).
- `D` replays as a `git rm` — the mechanism the old allowlist had no equivalent for outside its
  two hardcoded open-PR-shard cases. This is what closes the #684 class generally: any file the
  draft branch deleted, of any kind, under the composed project's `sessions/<project>/` tree
  (including a future `reports/` subdirectory) or the top-level `README.md`, is deleted again on
  the compose branch — with zero code that has to know the file's specific role.
- `--no-renames` keeps the status column to plain A/M/D. A rename on the draft branch (not a
  pattern this skill currently produces, but not impossible) surfaces as a D of the old path plus
  an A of the new one — both cases the loop already handles correctly, so no R-specific branch is
  needed.
- The scratch file `.compose-diff-plan.txt` is written inside `$WT` and removed immediately after
  the loop — it is planning state internal to this recovery step, not a work-tree file, and
  is never staged or committed.

The multi-project recovery path (Multi-project mode, Step 10.5) gets the identical treatment,
scoped across every composed project's directory in one diff pathspec instead of per-project
hand-maintained lists.

`RECONCILED_SHARDS` (Step 9.5's list of reconciled PR numbers, still needed for the Step 11 PR
body and the post-merge shard-leak check) is unaffected — those checks describe *what was
reconciled*, independent of *how the recovery path re-applies it*.

---

## Consequences

**Positive:**
- Closes dev-env#742: the recovery path no longer needs a hand-maintained list of "known
  deletable file classes." A new file class (e.g. `sessions/<project>/reports/`) is handled
  automatically the moment a session deletes/moves one — no SKILL.md edit required.
- Removes the "2b" step's own correctness burden: no separately re-deriving "the exact PR numbers
  this run's Step 9.5 removed" a second time; the diff already reflects it.
- The `*` case in the replay loop's `case` statement is a visible safety net: an unexpected git
  diff status (e.g. `C` for copy, which `--no-renames` does not suppress) prints a warning instead
  of being silently dropped or silently mis-replayed.

**Trade-offs / limits:**
- An `A`/`M` status always takes `$PREV`'s content wholesale via `git checkout "$PREV" --
  <path>` — it does not attempt to reconcile against whatever `origin/main` independently holds
  at that path (most relevant for the shared top-level `README.md`, which more than one
  project's compose could touch on the same day). This is **not** new behavior — the
  pre-existing allowlist did the identical unconditional `checkout "$PREV" -- ... README.md` —
  but is worth stating explicitly here since "diff-and-replay" could otherwise read as reconciling
  concurrent edits, which it does not: for any path both sides touched, `$PREV` simply wins.
- The diff is pathspec-scoped to the composed project's own `sessions/<project>/` tree (or, in
  multi-project mode, every composed project's tree) plus `README.md` — deliberately, so a stray
  unrelated file elsewhere in the repo touched by some other mechanism is never swept in. This
  means a legitimate deletion *outside* those paths (there is currently no such case in this
  skill's own write surface) would not be replayed; this mirrors the old allowlist's implicit
  scoping and is not a regression.
- `git diff --name-status` output is not `-z`-delimited, so a path containing a literal tab or
  newline would break the `IFS=$'\t' read` loop. This skill's own filenames (session stubs,
  manifests, shards, composed journals, READMEs) never contain either character; accepted as a
  pre-existing, unchanged constraint (the old allowlist's own paths were equally exposed if such a
  filename existed).
- No dedicated test exists for this mechanism — it is bash embedded in a markdown skill file, not
  a `claude/scripts/*.py` hook, so it falls outside the ADR-103-era hook test suite
  (`claude/CLAUDE.md` → `## Testing`). Verification is the same as for the rest of Step 10.5:
  manual dry-run reasoning plus observation on the next real conflict-recovery invocation (as
  ADR-080's own "cannot be exercised on this machine today" note already accepts for its own
  modern-git path).

---

## Alternatives Considered

**Keep the allowlist, just add `sessions/<project>/reports/` as a third hardcoded class.** Matches
the #684 fix's own precedent exactly, but reproduces the identical bug for the *next* file class
that gets invented — which is precisely what dev-env#742 was filed to stop. Rejected.

**`git cherry-pick $PREV` onto the compose branch instead of a file-level diff.** Cherry-pick
replays the *commit*, which would attempt to reapply Step 10's commit specifically — but Step
10.5 recovery exists precisely because that commit's parent context (the draft branch's full
history back to `$MERGE_BASE`) doesn't apply cleanly against `origin/main`'s tree; a cherry-pick
of just the last commit would hit unrelated conflict markers in the same files this mechanism
exists to avoid conflicting on. Rejected — a plain diff between two known-good trees
(`$MERGE_BASE` and `$PREV`) sidesteps three-way-merge conflict resolution entirely, replaying a
net change rather than a patch.

**`git diff ... | git apply` (patch-based replay) instead of per-file `checkout`/`rm`.** Would
also work and is arguably more idiomatic for "replay a diff," but `git apply` can itself fail on
context-line mismatches if the target tree already differs slightly (e.g. a concurrent late
edit to `README.md` on `origin/main`) — the same false-negative risk ADR-080 already flagged as
the expensive failure direction for this step. The `checkout <path-from-PREV>` /
`rm` pair used instead is a *reconstruction*, not a patch application: it fully overwrites each
touched path from the known-good `$PREV` tree, so it cannot fail on a stale hunk context — worst
case it takes the entire file from `$PREV`, matching Step 10's already-established assumption
that the composed content in `$PREV` is authoritative for that path. Rejected in favor of the more
robust reconstruction.

---

## References

- Issue: [dev-env#742](https://github.com/brownm09/dev-env/issues/742) — this fix.
- Prior narrow fix: [dev-env#684](https://github.com/brownm09/dev-env/issues/684) (closed
  2026-07-09) — the one-off manual recovery this ADR generalizes past.
- Related prior incident: [dev-env#672](https://github.com/brownm09/dev-env/issues/672).
- [git-diff documentation](https://git-scm.com/docs/git-diff) — `--name-status` output format.
- [ADR-080](080-version-probed-merge-tree-conflict-detection.md) — computes `$MERGE_BASE`, the
  divergence point this diff is anchored to.
- [ADR-082](082-journal-compose-worktree-isolation.md) — the isolated compose worktree this
  recovery path operates inside.
- [ADR-056](056-per-session-sharding-journal-companion-files.md) — the per-session/per-PR shard
  scheme whose deletions (Step 9.5's reconciliation) this mechanism now replays generically.
- `claude/skills/journal-compose/SKILL.md` → Step 9.5, Step 10.5.

---

## Amendment 1 (2026-07-23) — partition the replay by whether `origin/main` also changed the path (dev-env#890)

### What the original decision got wrong

The **Trade-offs / limits** section above already named this, and named it precisely:

> An `A`/`M` status always takes `$PREV`'s content wholesale via `git checkout "$PREV" --
> <path>` — it does not attempt to reconcile against whatever `origin/main` independently
> holds at that path (most relevant for the shared top-level `README.md` …) … for any path
> both sides touched, `$PREV` simply wins.

It was recorded as an accepted limit on the grounds that the superseded allowlist did the same
thing. That reasoning holds for *parity* but not for *exposure*: the allowlist replayed three
known paths, while diff-and-replay replays **every** changed path — so generalizing the
mechanism also generalized its one unsafe case, from a corner to the default.

**Incident (dev-env#890, 2026-07-21).** The compose remediating #874 hit `CONFLICT_LINES > 0`,
and the conflict was 6 READMEs: `origin/main` had advanced by the 2026-07-20 compose
([engineering-journal PR #181](https://github.com/brownm09/engineering-journal/pull/181)), which
had edited the same README sections. Applied as written, the replay would have discarded that
day's entry rows and Progress Summary updates across all 6 files — and the result would have
been a *clean-looking* commit with no conflict, no warning, and nothing in the PR body to
suggest a published journal had just been reverted. The paths were excluded by hand and
re-applied onto `origin/main`'s versions instead
([PR #182](https://github.com/brownm09/engineering-journal/pull/182)).

The replay is right for paths only the draft branch touched — composed journals, stubs, shards,
the common case. It is wrong exactly for the paths that caused the conflict in the first place.

### Decision

Classify every path before replaying it, with one predicate:

```bash
main_touched() { [ -n "$(git -C "$WT" diff --name-only "$MERGE_BASE" origin/main -- "$1")" ]; }
```

- **Uncontested** (`main_touched` false) — replay wholesale, exactly as before. Unchanged for
  the overwhelming majority of paths.
- **Contested `M`** — 3-way merge against `$MERGE_BASE`. A clean merge is kept and reported as
  `AUTO_MERGED`; a conflict leaves `origin/main`'s content on disk untouched and reports the
  path as `MANUAL_RECONCILE`.
- **Contested `A`** — an add/add has no common ancestor to merge against, so no merge is
  attempted: `MANUAL_RECONCILE`.
- **Contested `D`** — a delete/modify. The draft branch dropped a file `origin/main` edited;
  blind-deleting it is the same silent loss in another shape. `MANUAL_RECONCILE`.
- **`D` where `origin/main` also deleted it** — a clean no-op, not a conflict.

Any non-empty `MANUAL_RECONCILE` exits **2**, and Step 10.5's prose makes the commit conditional
on exit 0. The mechanism fails closed: the failure it guards against is a commit that looks
clean, so "stop before committing" is the only safe default.

The same predicate fixes a second, latent instance of the identical bug. The shard-integrity
restore (dev-env#787) resurrected any open-PR shard present on `$PREV` but absent from the
recovery branch — including one `origin/main` had *deliberately deleted* because a concurrent
session verified that PR merged. Those are now reported as `SHARD_RESTORE_SKIPPED` instead
([ADR-119](119-day-rollover-draft-branch-and-orphaned-shard-deletions.md) is the same
resurrection failure at branch scale).

### The mechanism moves out of SKILL.md into `claude/scripts/journal-compose-replay.sh`

Step 10.5 carries the replay **twice** — a single-project and a multi-project copy that differ
only in their pathspec list and must be kept in sync by hand. Adding ~40 lines of classification
and 3-way-merge plumbing to both would have tripled the drift surface, and this ADR's own
Trade-offs section closes by conceding that no test exists for the mechanism *because* it is
bash embedded in a markdown skill.

Both copies now call one script; the pathspecs remain the only difference. It follows the
extraction precedent this same skill already set with `journal-compose-force-resolve.py` (Step
0.6), and is covered by `## Testing` item 83 —
`claude/scripts/tests/test-journal-compose-replay.sh`, which drives the real script against
fixture repos with no network and no `gh`.

The script derives `MERGE_BASE` from `$PREV` itself rather than inheriting it. That also closes
a latent gap: SKILL.md's push-failure rule routes a pre-push merged-draft-branch rejection
straight to the recovery block and says to *skip the merge-tree probe*, which is the only place
the skill computes `$MERGE_BASE` — so on that route it was unset.

### Two implementation traps the extraction surfaced

Both were caught by the new test on its first run, and neither is visible in review of a
markdown snippet — which is itself part of the argument for extracting the mechanism.

1. **Never merge a blob against a work-tree file.** `git show` emits stored content (LF); the
   checked-out file carries whatever the smudge filter produced, which under the `core.autocrlf`
   this machine runs is CRLF. Mixing the two makes *every* line differ, so a trivially disjoint
   merge conflicts. All three sides are read as blobs — `origin/main`'s included, which is also
   the authoritative content, since the recovery branch was just cut from it and nothing has
   touched the path yet. The test sets `core.autocrlf true` on every fixture, on every platform,
   so this stays pinned rather than being a Windows-only accident.
2. **`MSYS_NO_PATHCONV=1` is all-or-nothing per command.** It is required to protect the
   `<ref>:<path>` argument ([ADR-120](120-review-skill-absence-checks-over-api.md),
   dev-env#602/#877) — but applied to `git -C "$WT" show …` it equally stops `-C`'s own path
   from being translated, and git then cannot find the repo at all (`fatal: cannot change to
   '/tmp/…'`). The guard is scoped inside a subshell that `cd`s instead — `cd` is a bash builtin
   and needs no translation — so the ref argument is protected without changing how git locates
   the repo. stderr is deliberately not suppressed, per the same ADR.

### Consequences

**Positive:**
- The failure this step could produce that was worst *because* it was silent — a clean commit
  reverting a published journal — now cannot happen without an explicit human decision.
- One implementation instead of two hand-synced copies, and the first real test coverage of a
  path that only executes during conflict recovery (i.e. rarely, and under time pressure).
- `BOTH_CHANGED` lands in the Step 11 PR body beside `RECONCILED_SHARDS`, so a both-sides
  reconciliation is visible on the PR even when it merged cleanly.

**Trade-offs / limits:**
- A clean auto-merge is still a machine decision, not a reviewed one. It is reported rather than
  silent, which is the mitigation; the alternative (stop on *every* contested path) would make
  hand-reconciliation of the shared `README.md` mandatory on nearly every recovery run.
- Exit 2 means the recovery is no longer fully mechanical: someone must reconcile before the
  commit. That is the point — but a conflict-recovery compose can now stop midway, where
  previously it always ran to completion (incorrectly).
- The caller-side half of the contract — that Step 10.5 actually honors exit 2 before
  committing — is prose in the skill, not code, and stays unenforced. Same limit this ADR
  already accepted for bash embedded in a markdown skill.
- `git diff --name-status` output is still not `-z`-delimited: a path containing a tab or
  newline would break the parse. Unchanged, pre-existing, and impossible for this skill's own
  filenames.

**Superseded:** the note above about `.compose-diff-plan.txt` living inside `$WT` ("planning
state internal to this recovery step … never staged or committed"). The plan is now read into a
bash array, so no scratch file is written into the compose worktree at all; the per-path temps
the 3-way merge needs hold file *content* rather than a path list, and live in the scratch
directory per the global CLAUDE.md convention. Where that fixed path does not exist — every CI
run, which executes as a different user — the script makes its own `mktemp -d` and the `EXIT`
trap `rmdir`s it, so the fallback cannot leak a directory per invocation on the one path that
always takes it. `JOURNAL_COMPOSE_REPLAY_SCRATCH` overrides the scratch root; it exists solely so
that fallback branch is reachable from the test suite on a machine where the fixed path *does*
exist, and the real invocation never sets it.

### References

- Issue: [dev-env#890](https://github.com/brownm09/dev-env/issues/890) — this amendment.
- Incident artifacts: engineering-journal
  [PR #181](https://github.com/brownm09/engineering-journal/pull/181) (the 2026-07-20 compose
  whose work would have been reverted) and
  [PR #182](https://github.com/brownm09/engineering-journal/pull/182) (the hand-reconciled result).
- [git-merge-file documentation](https://git-scm.com/docs/git-merge-file) — `-p`, and the
  conflict-count exit status.
- [ADR-119](119-day-rollover-draft-branch-and-orphaned-shard-deletions.md) — shard resurrection,
  the same class the `SHARD_RESTORE_SKIPPED` guard closes at file scope.
- [ADR-120](120-review-skill-absence-checks-over-api.md) — the MSYS `<ref>:<path>` mangle, and
  why a suppressed `fatal:` reads as an empty file.
- `claude/scripts/journal-compose-replay.sh`,
  `claude/scripts/tests/test-journal-compose-replay.sh` (`## Testing` item 83),
  `claude/skills/journal-compose/SKILL.md` → Step 10.5, Step 11.

---

## Amendment 2 (2026-10-13) — replay the whole `sessions/` tree, not the composed projects (dev-env#1109)

### What went wrong

Amendment 1 left the pathspecs as "the only difference" between Step 10.5's two calls, and both
named only the projects composed that run, plus `sessions/meta/` and `README.md`. Step 10.5 then
deletes the draft branch, so any change outside those pathspecs is lost with it. Tile shards are
filed under the tile's *target* project ([ADR-118](118-tile-persistence-shards.md)), which can
have no stubs that day. Open-PR shard deletions are exposed the same way, and a dropped deletion
resurrects from `origin/main`.

**Incident.** The 2026-10-12 compose
([engineering-journal PR #286](https://github.com/brownm09/engineering-journal/pull/286)) took
the recovery path and lost `sessions/tech-leadership-reference/tiles/53.json`. That project had
no stubs, so no pathspec covered it. The shard was on no ref afterward, and nothing reported the
loss.

### Decision

Both calls pass `sessions/ README.md`. On the clean path the whole draft branch merges into
`main`, so the recovery path now carries the same content. Widening the scope adds no overwrite
risk, because Amendment 1's partition still applies to every path: a path `origin/main` also
changed is 3-way-merged or stopped on, and a shard `origin/main` deleted stays deleted.

**Alternatives rejected.** (1) Always-on shard globs inside the script would fix shards but not
any other path under a stub-less project. (2) Refusing to delete the draft branch while it
carries unreplayed changes would only detect the loss. With the whole tree replayed, it has
nothing left to catch.

### Consequences

- The two calls are now identical, so the per-project enumeration that caused the loss is gone.
- `## Testing` item 83's Fixture D reads both calls' pathspecs **from SKILL.md** and runs the
  real script with them. It fails if either call is narrowed again. It also asserts that it
  found exactly two calls, so an extraction that matches nothing cannot pass vacuously.
- The dev-env#787 open-PR shard restore is now redundant on the real call path, because
  `sessions/` already covers it. It stays in the script, which still accepts narrower pathspecs.

## Amendment 3 (2026-11-12) — checkpoint Step 10.5's state to disk (dev-env#1348)

### What went wrong

The recovery block's inputs lived only in the composing session's conversation: the worktree
path, `SOURCE_BRANCH`, `PREV`, the composed file names and Step 11's carry-forwards. Long
multi-project composes are often compacted around Phase 2 (biweekly retro 2026-08-08,
dev-env#963), and on 2026-07-17 a compaction lost the in-flight Step 10.5 recovery state. The
recovery's own instruction made this worse: `PREV=$(git -C "$WT" rev-parse HEAD)` is right only
before the compose-branch checkout. Re-run after that checkout, it yields `origin/main`'s tip,
and the replay then replays nothing.

### Decision

Step 10 writes `C:/Users/brown/.claude/scratch/journal-compose-checkpoint-<date>.json` with the
Write tool before Step 10.5 starts, on every route, including the merged-draft-branch rejection
and multi-project Phase 2. It holds the source branch, the worktree, the compose commit (`PREV`),
the pre-compose draft tip, the push outcome, the composed files and Step 11's carry-forwards.
Step 10.5 records `pr_head` (and `both_changed`) once known, on the conflict path only after the
compose branch is pushed. A recovery reads the checkpoint, takes `PREV` from it, and works out
where it is from the worktree's branch, status and last commit. Step 11 deletes the checkpoint
after its leak check, and Step 0.6 deletes a stale one for the date.

**Location.** Scratch is outside both the shared canonical and `$WT`. So the checkpoint can never
be staged into a journal commit, and it survives Step 11's worktree removal.

**Alternative rejected:** a helper script to write, read and clear the checkpoint. The values are
ones the composing agent already holds as literals, and the Write and Edit tools take them with no
shell quoting, so a script would add code without making the record any more reliable.

## Amendment 4 (2026-12-10) — check the README date order after the replay (dev-env#1177)

### What went wrong

A clean 3-way merge (`AUTO_MERGED`) can put dated README content out of order with no conflict
markers. The 2026-10-30 compose (engineering-journal PR #305) landed two folder READMEs' day
paragraphs and Entries rows as 10-28, 10-30, 10-29, and the 2026-11-29 compose (PR #364) did the
same in `sessions/meta/README.md`. Both were caught only by reading the files.

Engineering-journal#370 since bounded each folder README to one day paragraph, which
`scripts/check-readme-format.js` enforces, so paragraphs can no longer stack out of order. The
Entries table still grows a row a day, and the checker skipped table rows. A plain append on both
sides conflicts and goes to `MANUAL_RECONCILE`, but a merge whose two sides insert at different
anchors still lands rows out of order cleanly, and a hand reconciliation can too.

### Decision

`check-readme-format.js` fails a folder README whose Entries rows go down in date from one row to
the next, naming the file, line and both dates, and fails one with no dated rows at all. Step 10.5
already runs that checker on the compose branch before its commit, after both the `AUTO_MERGED`
and the hand-reconciled paths, and Step 8b runs it on every compose. The session reorders the
rows by hand; nothing reorders them automatically. Calibration is in the checker's header.

**Alternative rejected:** the check inside `journal-compose-replay.sh`, over the `AUTO_MERGED`
paths only, as the issue first proposed. It would miss a misorder introduced by a hand
reconciliation or by a compose with no conflict, and it would put a second copy of the README
format in dev-env, apart from the engineering-journal checker that owns it.

## Amendment 5 (2026-12-11) — resolve the bounded README collisions by date (dev-env#1598)

### What went wrong

Engineering-journal#370 made the READMEs' collisions predictable. A folder README's Entries table
grows one row at the bottom, so two composes always append after the same last row, which
`git merge-file` always reports as a conflict. Its day paragraph and "Where to start" line, and
the top-level README's `**Recent (YYYY-MM-DD):**` / `**Open:**` / `**Next:**` bullets and
start-here block, are replaced by every compose, so two composes that touched the same project
conflict there too. Every compose that ran after another had landed stopped for hand
reconciliation: of the 24 days composed from 2026-11-16 to 2026-12-09, 19 were pushed from a
compose branch "(draft had conflicts)". The hand step is slow, and the misordered rows
Amendment 4 now catches came from it.

### Decision

When a conflicting path is `README.md` or `sessions/<project>/README.md`, the replay hands its
three blobs to `claude/scripts/_journal_readme_merge.py`. It cuts the known regions out of each
version (the Entries rows; the dated day paragraph with its "Where to start" line; each project's
consecutive Recent/Open/Next bullets; the start-here block), leaving a placeholder line, and
3-way-merges what is left with `git merge-file`. Then each region resolves on its own: one side
changed it, take that side; both added Entries rows, take `origin/main`'s rows plus each row the
draft added, placed after the last row dated on or before it; both replaced a one-day block, keep
the side with the later date, whole. A folder's day block runs from the dated paragraph to the
end of its section (the next heading or table), taking its "Where to start" line and anything
else a compose wrote there, and a heading-form "Where to Start" section directly after it joins
it; so nothing of one side's block is left to merge line by line beside the other's. Before
writing, the resolver checks that each region's placeholder survived the skeleton merge exactly
once, so a region both sides moved or added is refused rather than written twice. The replay
reports such a path on `README_RESOLVED`, with a `README_NOTE:` line naming each choice and quoting
the text it dropped, for the compose PR body.

It refuses, and the path stays on `MANUAL_RECONCILE` with a `README_NOTE` saying why, when:
anything outside the regions changed on both sides in a way `merge-file` can't merge; the two
dates are equal or one is missing; a side edited or removed an Entries row rather than only
adding; both sides added a different row for the same date or journal file (the same day
composed twice); `origin/main`'s rows are not oldest first; text sits before the dated
paragraph in its section; the losing side changed other text in the day's section (an extra
paragraph, the fixed progress-history pointer) that the winner lacks, which keeping the winner
would silently drop; or a region appears twice (two dated day paragraphs, a repeated
bullet, a bullet that continues onto another line, a "Where to start" line outside the day's
section). A resolver crash is reported differently, as
`RESOLVER ERROR`, so a bug isn't mistaken for a refusal. So a format change in engineering-journal that this module
doesn't know shows up as a refusal, never as a wrong file, and `check-readme-format.js` still
runs on the result before the commit.

This reverses part of Amendment 4's reasoning, which rejected a second copy of the README format
in dev-env. The resolver does encode the format, but only to recognize it: it refuses what it
doesn't recognize, and the checker that owns the format still decides whether the result passes.
Amendment 4's check had to find a fault; this has to avoid making one, and failing closed does.

**Calibration.** On the two real collisions whose composed draft tips were still in the
engineering-journal object store, the 2026-12-08 and 2026-12-09 composes (engineering-journal PRs
#378 and #379), the replay refused all four both-sides READMEs each time, because they still had
the stacked pre-#370 format (newest-first tables, several dated paragraphs, undated `**Recent:**`
bullets). Re-cast into the bounded format of engineering-journal `2e7f993e` (each side's own rows
sorted oldest first, its newest day paragraph and "Where to start" line, each project's newest
dated bullets), the resolver resolved all eight READMEs, and `check-readme-format.js` passed both
results. Every Entries row matched the hand-reconciled result by date and journal link, in order;
four rows differed only in wording the reconciler edited by hand. Each kept block was the later
day's. One difference was not the resolver's: the 2026-12-09 compose never wrote that day's
top-level bullets for three projects, and the person reconciling added them by hand, so the
resolver, given only what the two sides held, kept `origin/main`'s newer 2026-12-08 bullets.
SKILL.md Step 10.5 asks the composing session to check each `README_NOTE` for that kind of gap.
The re-cast inputs were built in a scratch harness and not kept; the method and per-file results
are in the engineering-journal report `sessions/dev-env/reports/2026-12-11-readme-replay-calibration.md`.
It was run again after each round of review fixes (one day region running to the end of its
section, placeholder-once check, more refusals) and gave the same eight results.

**Alternatives rejected.**

- **Union of rows, then a full date sort.** Simpler, but it would silently reorder a table that
  was already out of order on `origin/main`; inserting into `origin/main`'s order and refusing a
  misordered table leaves that to the checker and a person.
- **Keep `origin/main`'s block on equal dates,** as Amendment 7 of ADR-118 does for tile shards.
  A tile shard is a one-shot record; two blocks for the same day are two descriptions of it, and
  choosing one drops the other's content, so equal dates go to a person.
- **Teach `check-readme-format.js` to fix what it finds.** The checker runs on every compose and
  owns the format, but it sees only the result, not the two sides, so it can't tell which day
  block is newer or which rows were added.
