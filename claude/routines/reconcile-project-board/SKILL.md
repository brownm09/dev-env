---
name: reconcile-project-board
description: Add open issues and PRs missing from each configured repo's GitHub project board (across every repo under ~/Git with a .claude/hook-config.json) and surface any still missing a required field. Backstop for issues filed in background and SDK sessions where the add-hook is inert.
schedule: "0 6 * * *"
---

**Load the push tool first ([dev-env#1809](https://github.com/brownm09/dev-env/issues/1809)):** in a scheduled run PushNotification is a deferred tool, so before this run's first push, load it with ToolSearch (query `select:PushNotification`). If it doesn't load, that push has failed: follow the next paragraph with an empty first line.

**When a push can't be delivered ([dev-env#1308](https://github.com/brownm09/dev-env/issues/1308)):** a scheduled run usually has no Remote Control connection, so this applies to every push notification in this run, including one sent just before stopping. Right after each push, use the Write tool to create a new file named `~/.claude/scratch/routine-finding-reconcile-project-board-<HHMMSS>.txt`. Put the tool's result text on its first line, leaving that line empty if the tool failed or wasn't available, and the push text after it. Then run:

```bash
py -3 ~/.claude/scripts/routine-findings.py save --routine reconcile-project-board --file ~/.claude/scratch/routine-finding-reconcile-project-board-<HHMMSS>.txt
```

It saves nothing if the push was handed off. Otherwise the next interactive session shows the finding once. If the command fails for any reason, including a missing script, put its error and the push text in the run's final output. `sync-routine-worktree` does this itself on its abort paths.

Reconcile every configured repo's GitHub project board against its own open issues and PRs. Run fully
autonomously — do not ask the user anything, and **never guess Impact or Why (or any other
required field)**.

> **Autonomous-run guard (do not strip when regenerating the live copy).** This is an unattended
> scheduled run with no human present. Do **not** open with a greeting, a question, or any "how can I
> help" / "what would you like to work on" reply — your **first output must be a tool call** (begin with
> the first step below). The live scheduled-task copy must carry this same imperative at the very top
> *and* bottom of its prompt, because the greeting-instead-of-execute failure it guards against happens
> *before* any canonical read-through step is reached. Rationale and incident history: the
> [`prune-stale-worktrees` reliability caveat](../prune-stale-worktrees/SKILL.md),
> [dev-env#698](https://github.com/brownm09/dev-env/issues/698), and
> [dev-env#703](https://github.com/brownm09/dev-env/issues/703) (which confirmed the frontmatter `model:`
> pin is **inert** — the scheduler ignores it — making this imperative the sole effective, model-agnostic
> mitigation). See the **Restorable live-copy imperative** at the bottom of this file.

**Routine host check: run this before any step below ([dev-env#1110](https://github.com/brownm09/dev-env/issues/1110), [ADR-178](../../../docs/adr/178-two-machine-operation.md)).** This routine changes state other machines share, so it runs only on the routine host:

```bash
py -3 ~/.claude/scripts/routine-host-check.py
```

If it exits non-zero, stop: make its message this run's result (Python's "can't open file" means dev-env isn't synced on this machine; say that) and do nothing else. Never write `machine.json` yourself: choosing the host is the user's step. On exit 0, continue.

**Why:** `post-tool-use.py` auto-adds each newly-created issue to its repo's board, but
it only runs when PostToolUse runs for the create call: a chain that exits non-zero runs none, and
in the rare inert session none run at all
([ADR-053](../../docs/adr/053-posttooluse-hooks-inert-in-background-sessions.md) and its
2026-11-07 amendment). Issues filed that way are silently never boarded — missing Impact, Why, and the Status
workflow. This routine is the nightly backstop that catches them, across every repo that has
adopted board tracking, not just dev-env (dev-env #447, #462; remediation of the gap ADR-053
documents, generalized by [ADR-070](../../docs/adr/070-reconcile-project-board-scan-dir.md)).

**Steps:**
0. Determine the current worktree's git root, then sync it to `origin/main`:
   ```bash
   WORKTREE_ROOT=$(git rev-parse --show-toplevel)
   ```
   Invoke `sync-routine-worktree` with `REPO=$WORKTREE_ROOT`,
   `VERIFY_FILE=claude/scripts/reconcile-project-board.py`, `PREFIX=reconcile-project-board`.
   - If it returns **ABORT**, stop — the push notification has already been sent.
1. Run the reconcile script in scan-dir mode (live — it adds orphans to each configured
   repo's board and sets no field values):
   ```bash
   python "$WORKTREE_ROOT/claude/scripts/reconcile-project-board.py" --scan-dir ~/Git
   ```
   The script discovers every git repo directly under `~/Git` with a
   `.claude/hook-config.json` (`repo`/`project_number`/`project_owner` set) and reconciles
   each one; repos without one are skipped silently — board tracking is opt-in. It lists only
   the issues that are new or changed since its last run, and prints the full list when its
   state file is missing or unreadable (`baseline=true` in the `RESULT:` line). To see every
   issue still flagged, add `--full`, which leaves the state file alone
   ([ADR-161](../../../docs/adr/161-maintenance-routines-report-what-changed.md)).
2. Report the script output per repo: how many orphan items (issues and PRs) were added (vs. attempted — a
   partial failure shows as `Added M/N ... (K failed)`), and the per-issue list it printed
   (the exact `gh project item-edit` commands for each, under its own `Repo: <name>` heading).
   Don't re-list issues it summarized as unchanged.
3. If the script exited non-zero or printed no `RESULT:` line (a scope abort, a crash, a
   timeout), send a push notification with its last lines, do **not** run step 4, and stop.
   The next run then reports the same findings again instead of losing them.
   Otherwise read the final aggregate `RESULT:` line (`repos_scanned=N repos_skipped=K
   repos_failed=F orphans_added=M add_failed=J needs_attention=L dry_run=...
   new_needs_attention=A no_longer_needs_attention=B new_repos_failed=C
   no_longer_repos_failed=D baseline=...`) and send a push notification **only for changed
   findings**: when `new_needs_attention` or `new_repos_failed` is greater than 0. When both
   are 0, send no notification, however large `needs_attention`, `add_failed` or
   `repos_failed` are, because those totals repeat what was already reported.
   - `new_needs_attention` greater than 0 — list the issue numbers (with their repo) the script
     printed, so the user (or a later interactive session) can fill them. An issue that is
     still missing fields for a different reason (for example, its add to the board failed
     and has now succeeded) counts as changed and is listed again. An orphan whose add failed
     shows `[ADD FAILED - re-run]` and self-heals on a later run, since the issue stays
     orphaned. **Do not set the field yourself** — it requires human judgment per the
     no-guessing rule.
   - `new_repos_failed` greater than 0 — a configured repo's `gh` call started failing for a
     reason other than a missing scope (network blip, access change, deleted repo); name the
     repo from the per-repo output above so it can be investigated.
4. Once the notification is sent, or none was needed, commit this run's findings so the next
   run compares against them:
   ```bash
   python "$WORKTREE_ROOT/claude/scripts/_last_run.py" commit ~/.claude/scratch/last-run/reconcile-project-board.json
   ```
   A push that wasn't delivered but was saved by `routine-findings.py save` (above) counts as handled. Skip this step only when the finding reached neither: the next run then reports the same changes again.

**Constraints:**
- The script is **add-only + report-only**: it adds orphans and prints the `gh project
  item-edit` commands for missing fields, but never sets a field value and never mutates
  single-select *options* (so it cannot trip the option-mutation hazard documented in the
  global CLAUDE.md). Safe to run unattended.
- Requires the `project` gh scope. A missing scope is a token-level failure, not a per-repo
  one — the script detects it on the first repo it affects and aborts the **entire** scan
  immediately (every remaining repo would fail identically) rather than repeating the same
  error per repo. If the script prints the `gh auth refresh -s project` hint and exits 1,
  send a push notification with that hint and stop — do not attempt the refresh unattended.
- A single repo's non-scope `gh` failure (network blip, deleted repo, access change) does
  **not** abort the scan — it's isolated to that repo (counted in `repos_failed`) and the
  scan continues with the rest.
- Temp files (if needed) go to `~/.claude/scratch/`.

---

> **Dual-copy registration caveat ([dev-env#344](https://github.com/brownm09/dev-env/issues/344), [dev-env#1442](https://github.com/brownm09/dev-env/issues/1442)).**
> This file is the **canonical, version-controlled** definition
> (`dev-env/claude/routines/reconcile-project-board/`). The scheduler reads a **separate**,
> machine-local live copy at `~/.claude/scheduled-tasks/reconcile-project-board/SKILL.md`; the two do
> **not** auto-sync, and `update_scheduled_task` refuses to run from an unattended scheduled session,
> so a live copy that embeds this routine's steps can never self-heal (it drifted on 2026-11-29 and
> 2026-12-01). The live copy must therefore be a **thin wrapper**: the execute-now block below, then a
> step that reads this file from `origin/main` at run time and follows it (ANGSTROM-B's copy does this
> with a fetch such as `git -C ~/Git/dev-env fetch origin main --quiet` and
> `git show origin/main:claude/routines/reconcile-project-board/SKILL.md`, and stops with a
> notification if the read fails). With a wrapper, an edit to this file takes effect on the next run
> with no `update_scheduled_task` call. A live copy that instead embeds the steps must add a
> **"Step 0.5 — Canonical read-through"** that reads
> `~/Git/dev-env/claude/routines/reconcile-project-board/SKILL.md`, follows it when
> readable and treats the embedded steps as the fallback (the `weekly-memory-audit` pattern,
> ADR-003 amendment, ADR-069). Changes to the execute-now blocks still need the live copy updated by
> hand.

**Restorable live-copy imperative ([dev-env#703](https://github.com/brownm09/dev-env/issues/703) item 3, [dev-env#767](https://github.com/brownm09/dev-env/issues/767)).**
The execute-now / do-not-greet mitigation ([dev-env#698](https://github.com/brownm09/dev-env/issues/698))
is the **only** effective, model-agnostic guard against an autonomous scheduled run greeting instead of
executing — the frontmatter `model:` pin is confirmed **inert** (dev-env#703 item 2). It lives verbatim
only in the machine-local live copy (`~/.claude/scheduled-tasks/reconcile-project-board/SKILL.md`, which
is **not** version-controlled), so the exact deployed strings are captured here — a machine rebuild, or
a live-copy regeneration from this canonical file, restores the hardened guard **deterministically**
rather than reconstructing it from memory. When (re)creating the live copy, paste the **top** block as
its first line (immediately after the YAML frontmatter) and the **bottom** block as its last line; keep
both verbatim, including the ASCII `--` in the top block and the em dash in the bottom block.

_Top — first line of the live prompt:_

```text
EXECUTE NOW -- DO NOT GREET. This is an autonomous scheduled run; no human is present. Do NOT reply with a greeting, a question, or any variant of "how can I help" / "what would you like to work on" -- a concrete task is defined below and your FIRST output MUST be a tool call (begin with the first step below). If you catch yourself about to acknowledge, greet, or ask what to do, stop and begin executing the first step instead.
```

_Bottom — last line of the live prompt:_

```text
REMINDER: Begin immediately. Your first action is a tool call for the first step below — not a text reply. Do not greet or ask what to work on.
```
