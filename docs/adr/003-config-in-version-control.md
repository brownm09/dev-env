# ADR 003 — Config Artifacts in Version Control via Symlinks

**Date:** 2026-04-13  
**Status:** Accepted  
**Amended:** 2026-07-01, 2026-07-06, 2026-07-08, 2026-07-10, 2026-07-14, 2026-08-09, 2026-09-28, 2026-11-22 (see Amendment sections below)

---

## Context

Claude Code's global configuration lives in `~/.claude/` by default. Files edited there are machine-local: invisible to git, unauditable, and prone to drift across reinstalls or machines. Early in this setup, CLAUDE.md and settings.json were edited directly at `~/.claude/`, and changes were occasionally lost or inconsistently applied across sessions.

The challenge: Claude Code reads config from fixed paths (`~/.claude/CLAUDE.md`, `~/.claude/settings.json`) and there is no built-in mechanism to point it elsewhere.

---

## Decision

All version-controlled Claude Code artifacts are maintained in the `dev-env` repo under `claude/` and **symlinked** into `~/.claude/`:

| `~/.claude/` path | Source in `dev-env` |
|---|---|
| `CLAUDE.md` | `claude/CLAUDE.md` |
| `settings.json` | `claude/settings.json` |
| `scripts/` | `claude/scripts/` (directory junction) |
| `skills/` | `claude/skills/` (directory junction) |
| `hooks/` | `claude/hooks/` (directory junction) |
| `routines/` | `claude/routines/` (directory junction) |
| `templates/` | `claude/templates/` (directory junction) |

`~/.claude/scheduled-tasks/` is deliberately **not** in this table — see Amendment below.

Machine-local paths (`scratch/`, `projects/`, `plans/`, `sessions/`, `backups/`, `ide/`, `shell-snapshots/`) are excluded from version control and listed in `.gitignore`.

`setup.sh` creates the symlinks/junctions on a fresh machine.

---

## Consequences

- Every change to global Claude Code config must go through a `dev-env` PR — changes are auditable, reviewable, and rollback-able.
- Editing `~/.claude/CLAUDE.md` directly is incorrect; the source of truth is `dev-env/claude/CLAUDE.md`. Both files carry a comment header warning against direct edits.
- On Windows, directory junctions (`New-Item -ItemType Junction`) are used instead of symlinks for directories, because NTFS symlinks require elevated privileges.
- Machine-local setup (first-time junction creation) is documented in `setup.sh` and must be re-run after a fresh clone.

---

## Amendment (2026-07-01)

The original table above listed `scheduled-tasks/` → `claude/routines/` (directory junction). That was backwards on two counts, discovered while investigating why a live scheduled task (`daily-journal-compose-local`, see [dev-env#464](https://github.com/brownm09/dev-env/issues/464)) had silently drifted from its canonical `claude/routines/` definition:

1. **Wrong path.** The real junction is `~/.claude/routines/` → `claude/routines/` — confirmed via `Get-Item -Force` (`LinkType=Junction`, `Target=C:\Users\brown\Git\dev-env\claude\routines`). `~/.claude/scheduled-tasks/` is a **separate, real, non-linked directory** that the `scheduled-tasks` MCP tool owns and writes to directly — it was never symlinked or junctioned, and `setup.sh` never attempted to create one there.
2. **Wrong mechanism implied.** Even the corrected mapping doesn't make a routine "live" by itself. The `scheduled-tasks` MCP tool always reads and writes `~/.claude/scheduled-tasks/<taskId>/SKILL.md`, regardless of what exists under `~/.claude/routines/`. Authoring (or editing) `claude/routines/<name>/SKILL.md` and merging it to `main` is necessary but not sufficient — a **separate, explicit** `create_scheduled_task` / `update_scheduled_task` call is required to materialize or refresh the live copy. Nothing enforces the two stay in sync afterward.

This was first correctly diagnosed in [dev-env#344](https://github.com/brownm09/dev-env/issues/344) (filed 2026-06-09) but the correction was never carried into the docs, so the wrong claim persisted for three weeks and directly enabled the `daily-journal-compose-local` drift: the live task was registered early on and never updated when the canonical routine was later fully specced out, including a Step-0 sync safety step ([ADR-013](013-sync-routine-worktree-skill.md)) the live copy consequently lacked.

**Why not make `scheduled-tasks/` itself a junction (closing the gap structurally instead of documenting it)?** `~/.claude/scheduled-tasks/` mixes reusable routines with one-off/manual task instances (smoke tests, single-issue implementation runs, one-time reminders) that have no business being version-controlled. A whole-directory junction is all-or-nothing — it would force every one-off task into `claude/routines/` (repo noise) or require relocating them outside the junctioned directory entirely (the `scheduled-tasks` tool gives no such configuration knob; the storage path is fixed). Keeping registration a deliberate, separate step is the correct shape given that mix; the fix here is to document it accurately and adopt a self-healing convention instead:

**Convention going forward:** a live task's prompt should read its own canonical `claude/routines/<name>/SKILL.md` at run time and follow it when present, falling back to an embedded copy only when it isn't reachable. `weekly-memory-audit` already does this (see its "dual-copy registration caveat" note and [ADR-069](069-weekly-memory-audit-routine.md)); `daily-journal-compose-local` was updated to match in the same session that produced this amendment.

---

## Amendment (2026-07-06)

The self-referencing convention adopted 2026-07-01 was applied to `daily-journal-compose-local`
in the same session that wrote it, but was **not** retroactively swept across the other routines
already registered at the time. Investigating dev-env#597 (Git Bash fork failures + an 88-worktree
pileup) found the exact same gap, twice more, in routines that predate the convention:

1. **`prune-stale-worktrees`** — the live copy was a hardcoded, pre-ADR-078 snapshot missing
   `--include-named`. It ran successfully every day but silently skipped 78 of 88 registered
   worktrees, since it never picked up the canonical routine's later fix.
2. **`reclaim-worktree-disk`** — authored with its own intended `0 */6 * * *` schedule in
   frontmatter, but never actually registered as a live task at all — it had never run
   automatically.

Both are now fixed to follow the established convention (canonical file read at run time via a
Step 0.5, embedded fallback only when unreachable) — see their SKILL.md files' own "dual-copy
registration caveat" notes.

**This is now the second independent occurrence of the same gap** (`daily-journal-compose-local`
being the first). The convention itself is sound, but relies on each routine's author remembering
to apply it and remains silent about routines that predate it. A full audit of the remaining
registered routines (`nightly-cover-letters`, `biweekly-retro`, `nightly-research`,
`reconcile-project-board`) for the same gap was out of scope for dev-env#597 and has **not** been
done as part of this amendment — flagged as follow-up work, not resolved here.

**Addendum (2026-08-09, dev-env#967):** `biweekly-retro`'s **canonical** file now carries the
self-referencing pattern (a canonical-file read at run time, embedded fallback when unreachable),
added as an opportunistic side effect of wiring its new Step 6.5 chain-refill call (see
[ADR-131](131-retro-chain-idempotent-refill.md)) — note its step number may not literally be "0.5"
there, since that routine already has an unrelated Step 0.5 (the biweekly parity gate); consult
the routine's own SKILL.md for its actual numbering. **The live scheduled-task copy does not pick
this up automatically** — per this file's own core rule above, editing the canonical never updates
`~/.claude/scheduled-tasks/biweekly-retro/SKILL.md`; that requires a separate
`update_scheduled_task` call, deliberately not performed by dev-env#967's own PR (a session-only
mutating action requiring explicit sign-off — see that PR's "Not included in this PR" section), so
Step 6.5 does not execute live until that follow-up runs. `nightly-cover-letters`,
`nightly-research`, and `reconcile-project-board` remain pending — this closes one of the four
routines this amendment flagged, not the whole audit.

---

## Amendment (2026-07-08)

Investigating why `/propose`'s Step 3 and Step 11 reads of `~/.claude/templates/proposal.md` and
`pr-body.md` were failing on a machine (a `lifting-logbook` session, 2026-07-06) found that
`templates/` was never in the Decision table above, never in `setup.sh`'s link loop (`setup_windows()`
and `setup_unix()` both enumerate `scripts skills hooks` plus a separately-linked `routines` —
`templates` is in neither), and never in `claude/CLAUDE.md`'s copy of this table either — despite
`claude/templates/` (`proposal.md`, `pr-body.md`, `contributing.md`, `project-claude.md`,
`propose-config.json`) being fully committed since 2026-04-13 (#10), the same day this ADR was
written.

`setup.sh`'s cross-platform bootstrap was added 11 days later (2026-04-24) and simply never
enumerated `templates` — a day-one gap, not a regression, that both amendments above carried
forward unnoticed because neither touched this table's completeness against the actual `claude/`
directory listing.

**This is the second occurrence of this ADR's junction-table-itself-is-wrong gap class** — the
2026-07-01 amendment's scheduled-tasks topology correction is the first. (The 2026-07-06
amendment is a related but distinct gap: the routine self-reference *convention* not being
swept across pre-existing routines, not the junction table being incomplete or wrong.) Fixed by:

- Adding `templates` to `setup.sh`'s link loop in both `setup_windows()` and `setup_unix()`.
- Adding the `templates/` row to the Decision table above and to `claude/CLAUDE.md`'s copy.
- Creating the junction directly on the affected machine rather than waiting for a future
  `setup.sh` re-run.

Checked the remaining top-level `claude/` entries for the same gap: `usage-config.json` is read
via an absolute repo path in `claude/scripts/usage-snapshot.py`, not through `~/.claude/`. The
claim originally made here — that `setup-prompt.md` has "no programmatic reference at all" — was
itself wrong; see the addendum below. `templates/` (plus the `setup-prompt.md` checklist gap
found afterward) were the only actual gaps.

**Addendum (dev-env#614):** `claude/setup-prompt.md`'s Step 3 verification checklist
independently enumerates the same linked set (one `ls -la` per path) and carried the identical
`templates/` omission — a fourth occurrence of this gap class, missed by this amendment's own
"checked the remaining entries" pass because that pass looked for a *programmatic* dependency and
missed a *manual* checklist enumerating the same list. Fixed in the same PR that closes the
underlying testability gap this class of incident kept exposing: `setup.sh`'s two enumerations
(`setup_windows()` / `setup_unix()`) are now one shared `CLAUDE_FILE_LINKS` / `CLAUDE_DIR_LINKS`
array pair, and `claude/scripts/tests/test-setup-link-loop.sh` (CLAUDE.md Testing item 49) pins
that enumeration plus the extracted `link_claude_windows()` / `link_claude_unix()` functions'
output — so the next occurrence of this gap class is caught mechanically rather than needing a
fifth manual amendment.

---

## Amendment (2026-07-10) — scheduled tasks run under the app's global model, not `settings.json`

Investigating why the `prune-stale-worktrees` daily run on 2026-07-10 04:03 *greeted instead of
executing* ([dev-env#698](https://github.com/brownm09/dev-env/issues/698), fixed in
[#700](https://github.com/brownm09/dev-env/pull/700)) surfaced a scheduler-**runtime** behavior
distinct from — and compounding — the dual-copy convention gaps documented in the amendments above.

**Finding.** The `scheduled-tasks` scheduler runs each task under the **app's global model
default**, and **ignores the model declared in any project `settings.json`**. That global default
can change out from under a registered task with no config edit of the user's, so a task's effective
model can **silently drift**: here, six correct daily runs on `claude-opus-4-8` (07-04 → 07-09)
followed by a 07-10 run that came up on `claude-sonnet-5` and replied *"I'm ready to help. What
would you like to work on?"* (0 tool calls). The lower-capability model is not deterministically
broken (Sonnet 5 ran a *different* scheduled task correctly the same day) — it is an **intermittent
instruction-following lapse** on the XML-wrapped autonomous prompt, and a greet-instead-of-execute
run produces **no error and no notification**.

**Cross-cutting, not prune-specific.** This affects **every** scheduled task identically
(`reconcile-project-board`, `biweekly-retro`, `weekly-memory-audit`, `daily-journal-compose`, …), so
it is recorded centrally here and summarized in
[`docs/REFERENCE.md` → Routines](../REFERENCE.md#routines) — a maintainer debugging a *different*
task's model switch would not think to look in one routine's caveat. (The tactical #700 fix also
left a per-routine copy in `claude/routines/prune-stale-worktrees/SKILL.md`.)

**Mitigation pattern (for any routine).**

1. **Frontmatter `model:` pin** (e.g. `model: claude-opus-4-8`) in both the canonical and live
   copies — but **confirmed inert** (see the Verification note below): the scheduler does not honor
   frontmatter `model:`, consistent with the `create_scheduled_task` / `update_scheduled_task` MCP
   tools exposing no model parameter and `list_scheduled_tasks` no model field. The pin is kept but
   annotated inert (harmless when ignored; would activate only if the scheduler ever gains
   frontmatter-model support), and the imperative below is the sole *effective* mitigation.
2. **Execute-now / do-not-greet imperative** at the very **top and bottom** of the *live* prompt —
   the model-agnostic backstop, now **confirmed effective** (see the Verification note below). It
   must live in the live copy, not only the canonical one, because
   the greeting happens *before* any Step-0 canonical read-through is reached. Because the live copy
   is machine-local and not version-controlled, its exact strings are captured verbatim in the
   canonical routine's caveat for deterministic restore
   ([dev-env#703](https://github.com/brownm09/dev-env/issues/703) item 3).

**Verification (dev-env#703 item 2, 2026-07-14).** Confirmed against the four unattended
`prune-stale-worktrees` runs after the #700 fix: **all four (07-11 → 07-14) came up on
`claude-sonnet-5`, none on the pinned `claude-opus-4-8`** — the frontmatter pin is **inert**; the
scheduler ignores it. All four nonetheless **executed the routine in full** (17–18 tool calls each,
opening with an execution-intent line, not the 07-10 greeting), so the **do-not-greet imperative is
the sole effective, model-agnostic mitigation** and is empirically working. The pin is retained but
annotated inert in both copies (harmless; would activate only if the scheduler ever honors
frontmatter `model:`). Verified by replaying each run's transcript (model + first-output + tool-call
count); method and evidence on [dev-env#703](https://github.com/brownm09/dev-env/issues/703).

**Generalization ([dev-env#767](https://github.com/brownm09/dev-env/issues/767), 2026-07-14).** With the
imperative confirmed as the *sole effective* mitigation, it was deployed to **every** registered
scheduled routine — not just `prune-stale-worktrees`. Each live copy (`daily-journal-compose-local`,
`reconcile-project-board`, `weekly-memory-audit`, `biweekly-retro`, `reclaim-worktree-disk`,
`nightly-research`) now carries the execute-now / do-not-greet imperative at the very **top and bottom**
of its prompt, and each canonical routine (`claude/routines/<name>/SKILL.md`, plus `nightly-cover-letters`
whose live task is not yet registered) carries an **Autonomous-run guard** blockquote and a **Restorable
live-copy imperative** section holding the deployed strings verbatim for deterministic restore (the
machine-local live copies are not version-controlled). The frontmatter `model:` pin was **not** added to
the other routines — it is inert, so only `prune-stale-worktrees` retains its (annotated) pin. This is
the application of the mitigation pattern above, not a new decision; the imperative strings were
genericized to "the first step below" so they are correct regardless of each routine's step numbering.

---

## Amendment (2026-09-28) — setup.sh backs up instead of deleting, and no longer self-elevates

Preparing dev-env for a second machine ([dev-env#1107](https://github.com/brownm09/dev-env/issues/1107),
implemented in [dev-env#1114](https://github.com/brownm09/dev-env/issues/1114)) exposed three problems in
the bootstrap this ADR's link topology depends on.

1. **`win_link` deleted what it replaced.** An existing `~/.claude/{CLAUDE.md,scripts,skills,hooks,templates}`,
   `routines` or `~/bin` was removed with `rm -f` / `rmdir` / `rm -rf` before linking. On a machine that
   already had Claude Code set up, that silently deleted the user's own skills or `CLAUDE.md`. Every link
   now goes through `prepare_link_target`, and nothing is lost:
   - Anything real is moved to `~/.claude/backups/setup-<timestamp>/` first — never onto an earlier
     backup, verified by read-back, with the run aborting if the capture fails.
   - A link already pointing at dev-env is setup's own, so it's removed (never its target) and recreated,
     as setup always did. A link pointing anywhere else — a dotfiles repo, a synced folder — is
     configuration: where it pointed is recorded as `<name>.link` before it goes.
   - The `settings.json` the seed changes and the previous global `core.hooksPath` — "unset" included —
     are recorded in the same directory.

   `bash setup.sh --restore <dir>` puts all of it back. It refuses a directory setup didn't write, copies
   through a staging directory so an interrupted restore never leaves a partial item, keeps nested links
   as links, and never overwrites something else it finds in the way. It leaves the backup as the anchor,
   so a repeated restore converges. This applies the global "Back up before you mutate" rule
   ([ADR-079](079-backup-restore-convention.md)) to setup; it is not a new decision.
2. **It relaunched itself through UAC** — the pattern [ADR-041](041-no-terminal-spawn-in-windows-scripts.md)
   forbids outside its closed allowlist — while `claude/setup-prompt.md` had Claude run setup from an agent
   session, exactly where the dialog has no desktop to render against. It now stops, with the fix, before
   changing anything:
   - **It tries creating a symlink** rather than inferring the privilege. Developer Mode, the "Create
     symbolic links" right and elevation all grant it, and the registry probe it replaced both missed the
     right and failed silently (point 3).
   - **It refuses when Git Bash's `HOME` isn't the Windows profile.** Claude Code and dev-env's Python
     scripts find `~/.claude` through the profile, so links made under a different `HOME` would never be
     read.
   - **It refuses a path containing one of cmd.exe's special characters** (`& ^ % ! , ; =`), which the
     MSYS runtime passes unquoted — in review, `rmdir` on such a path acted on a different directory.
3. **Git Bash's argument path conversion broke its Windows commands** (the
   [dev-env#602](https://github.com/brownm09/dev-env/issues/602) class):
   - **The Developer Mode probe never worked.** Conversion rewrote `reg.exe`'s `/v` switch into a path,
     `reg.exe` rejected the query, and `2>/dev/null` hid the error. Separately, `grep -P` refuses to run
     outside a UTF-8 locale. So every non-admin run took the UAC path. This surfaced only when setup was
     run end-to-end in a sandboxed `HOME`/`USERPROFILE`; the probe is gone now (point 2).
   - **No link could be created on a current Git for Windows.** On 2.55, conversion also takes the lone
     `/c` in `cmd.exe /c "mklink ..."`, so cmd.exe starts an interactive shell, prints its banner, and
     runs nothing. Every `mklink` and `rmdir` silently did nothing. This surfaced in CI once the link-loop
     test (Testing item 49) asserted its fixtures existed — before that, its stale-link case had passed
     vacuously.
   - **2.55 also re-quotes a pre-quoted command string.** It escapes the string's embedded quotes as
     `\"`, which cmd.exe rejects as bad filename syntax.

   All `cmd.exe` calls now run with conversion off (`win_cmd`; `MSYS_NO_PATHCONV=1` plus
   `MSYS2_ARG_CONV_EXCL='*'`). `win_cmd` passes each argument separately, so the runtime quotes a path
   with a space itself; it doesn't quote cmd's own metacharacters, hence the path guard in point 2. The
   global `core.hooksPath` is stored in `C:/` form explicitly, rather than relying on conversion, so an
   exported `MSYS_NO_PATHCONV` can't leave git a `/c/...` value it resolves under its own install
   directory.

Setup now ends by running `claude/scripts/dev-env-doctor.py`, a read-only check of the whole install:
links, hook-command scripts, tools and auth, per-clone `core.hooksPath` overrides, and the journal clone
(Testing item 110). Setup exits non-zero while the doctor reports a FAIL, and the doctor never waits on a
credential prompt. On a profile other than the one the tracked hook commands name, the settings sync withholds
those hooks, because the launcher and scripts they name are missing there and a missing launcher blocks every
prompt ([ADR-148](148-missing-hook-script-fails-open-via-launcher.md) §3;
[dev-env#1113](https://github.com/brownm09/dev-env/issues/1113) makes the paths per-machine). An earlier
revision of this PR had setup skip the whole seed on such a profile; ADR-148's guard, which merged first, is
finer-grained (permissions and the other keys still apply), so setup relies on it instead. One list of
link arrays drives the Windows and POSIX link loops, `--restore`'s allow-list and the doctor's checks. The
link tables in the project `CLAUDE.md` and `README.md` now say what setup actually creates: directory
symlinks for `scripts`, `skills`, `hooks` and `templates`, and a junction for `routines`.

Points 1 and 2 were revised on 2026-09-29, after the PR's review found that restore couldn't return to the
captured state in several cases and that the privilege gate relied on inference.

---

## Amendment (2026-11-22) — machine-local scheduled tasks are listed, installed and checked

[dev-env#1397](https://github.com/brownm09/dev-env/issues/1397), part of
[#1396](https://github.com/brownm09/dev-env/issues/1396).

**Context.** The links reach every machine through git, but the scheduled tasks the
`claude/scripts/register-*.ps1` scripts create don't. Each was a step someone had to remember per machine,
and nothing reported a missed one. On LETHEON on 2026-11-22, three of the four had never been run. So
auto-resume ([ADR-152](152-auto-resume-interrupted-desktop-sessions.md)) was off, and the Docker start
hook ([ADR-158](158-docker-lifecycle-outside-the-app-process-tree.md)) was calling a task that didn't
exist. The doctor passed.

**Decision.**

1. `claude/machine-installs.json` lists each installer: its register script, the tasks it creates, the
   script each task runs, any config file it needs, and whether it writes `HKCU`. `test_machine_installs.py`
   fails when a `register-*.ps1` has no entry, so a new installer can't be added without one.
2. `_machine_installs.py` decides, for one machine, whether each install is `ok`, a `problem`, `skipped` or
   `unknown`. A problem is a task that is missing, disabled, or running a copy other than the junctioned
   `~/.claude/scripts/<script>` (a worktree's copy, for instance), or a config file that is missing or
   unreadable. A config file with `"enabled": false` is `skipped`: that is how a register script's
   `-Unregister` turns an install off, and setup re-running the script would undo the choice. All tasks are
   read in one PowerShell run through the Task Scheduler COM API, with one timeout below the hook's. Only
   "not found" (0x80070002) counts as missing, so a task that can't be read is `unknown`.
3. Three callers share it:
   - The doctor, a WARN per problem, with the register command.
   - `setup.sh`, which runs the register script of each install with a problem, so a second run changes
     nothing.
   - `hook-liveness-check.py`, which names the problems in the first prompt of each day from a person.
     A scheduled routine's session doesn't count, since on the routine host one often runs first.
4. An install that writes `HKCU` (the deploy-approval notifier's URL scheme) is never run by setup: a
   Claude desktop session's `HKCU` writes stay private to the app. Its command is printed for a terminal
   opened outside the app.
5. A deliberate difference between machines goes in `"skip_installs"` in `~/.claude/machine.json`, which
   turns that install's line into INFO and keeps it out of the nudge.
6. On a machine with no `~/.claude/auto-resume.json`, setup's run of `register-auto-resume.ps1` creates
   it with that script's default, `include: ["all"]`. Auto-resume is then on for every interrupted session
   there, where before it was off until someone ran the script. To keep a machine without it, run
   `register-auto-resume.ps1 -Unregister` there, or list `auto-resume` in `skip_installs`.

**Rejected.**

- **The doctor alone.** It runs at setup and when someone thinks to run it. The LETHEON gap went unnoticed
  for weeks for exactly that reason.
- **Setup running every register script on every run.** Several of them restart a running task, and the
  window-flash monitor stops and restarts its recorder, so an unconditional re-run would disturb a healthy
  machine for nothing.
- **Per-machine roles in the manifest.** No installer applies to only some machines today, and
  `skip_installs` covers a one-off difference.
- **`schtasks /Query /TN <name> /XML`, one run per task.** Measured on LETHEON on 2026-11-22: it writes the
  XML in the console's OEM code page, so an em dash in a task's path came back as "-". Its exit code is the
  same for a missing task and an unreadable one, and its message is localized. `Get-ScheduledTask` took
  18.6 s and a full `schtasks` listing over 30 s, against 5 s for the COM query.

---

## Amendment (2026-12-22) — a task with an out-of-date time limit is a problem

[dev-env#1696](https://github.com/brownm09/dev-env/issues/1696).

**Context.** A change to a register script's settings reaches a machine only when the script runs again
there. [PR #1693](https://github.com/brownm09/dev-env/pull/1693) raised `ClaudeDockerStart`'s time limit
from 10 to 30 minutes, and the 2026-11-22 check would still call a task registered earlier `ok`, so Task
Scheduler could end a start waiting on a repair with no log line.

**Decision.** This refines decision 2 above. Each task in `claude/machine-installs.json` names
`time_limit_minutes`, the `-ExecutionTimeLimit` its register script sets (0 for none). The COM query also
reads `Settings.ExecutionTimeLimit`, and a task whose limit differs is a `problem`, fixed by the register
script. A limit the query can't parse makes the install `unknown`, as decision 2 does for an unreadable
task. A task with no `time_limit_minutes` isn't compared. `test_machine_installs.py` fails when a register
script's limits and the manifest's disagree, so the copy in the manifest can't drift silently.

**Rejected.**

- **A settings version in each task's description, bumped by its register script.** Someone has to remember
  the bump, the same manual step this fixes, and the doctor could say only that something changed.
- **Comparing the whole task XML with a stored copy.** It holds per-machine values (user, paths,
  registration date), which would need a normaliser much larger than this change.

---

## References

- Engineering journal: `sessions/meta/2026-04-13-post-tool-use-hook-and-settings-into-dev-env.md`
- `dev-env/setup.sh` — bootstrap script for symlinks/junctions
- `claude/CLAUDE.md` § Dev-Env — symlink table and ownership rules
- [dev-env#344](https://github.com/brownm09/dev-env/issues/344) — original diagnosis of the reversed topology
- [dev-env#464](https://github.com/brownm09/dev-env/issues/464) — the drift incident that surfaced the undocumented consequence
- [dev-env#597](https://github.com/brownm09/dev-env/issues/597) — second occurrence, in `prune-stale-worktrees` and `reclaim-worktree-disk`
- [dev-env#606](https://github.com/brownm09/dev-env/issues/606) — second occurrence of the junction-table gap class, `templates/` never linked
- [dev-env#614](https://github.com/brownm09/dev-env/issues/614) — smoke test added for the link-loop enumeration; also caught the `setup-prompt.md` checklist's identical `templates/` omission
- [dev-env#698](https://github.com/brownm09/dev-env/issues/698) — `prune-stale-worktrees` greet-instead-of-execute run that surfaced the scheduler-model-selection finding (2026-07-10 amendment)
- [dev-env#700](https://github.com/brownm09/dev-env/pull/700) — tactical greet-guard fix (execute-now imperative + `model:` pin)
- [dev-env#703](https://github.com/brownm09/dev-env/issues/703) — central documentation of the model-selection finding, `model:`-pin efficacy verification, and live-imperative restorability
