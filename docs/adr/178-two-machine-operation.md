# ADR-178: Two-Machine Operation: One Routine Host, Git and GitHub as the Only Shared State

**Date:** 2026-12-10
**Status:** Accepted
**Closes:** [dev-env#1110](https://github.com/brownm09/dev-env/issues/1110) (part of [dev-env#1107](https://github.com/brownm09/dev-env/issues/1107))
**Tags:** routines, scheduled-tasks, machines, concurrency, journal, gate
**Related:** [ADR-003](003-config-in-version-control.md), [ADR-013](013-sync-routine-worktree-skill.md), [ADR-082](082-journal-compose-worktree-isolation.md), [ADR-139](139-machine-local-settings-with-shared-source-sync.md), [ADR-144](144-gate-calibration-pass-3-dimension.md)

---

## Context

Sessions run on two Windows machines, LETHEON and ANGSTROM-B, on the same day ([dev-env#1107](https://github.com/brownm09/dev-env/issues/1107)). Claude Code syncs nothing under `~/.claude/` between machines: settings, instructions, auto-memory and transcripts are each machine's own ([settings](https://code.claude.com/docs/en/settings), [memory](https://code.claude.com/docs/en/memory)). What crosses is git and GitHub: branches, pull requests, issues, journal stubs and shards.

Several routines change that shared state: they compose the journal, file issues, edit project boards, refill tile chains, delete tile shards and open career-playbook PRs. Every lock they take is a local file: compose's `.draft-compose.lock` and `.compose-creating` live in a local worktree, and the `--force` marker is in local scratch. Registered on both machines, each would run twice. Only git's non-fast-forward rejection and one-PR-per-branch would serialize them, and issue deduplication would race. Desktop scheduled tasks also catch up a missed run when the machine wakes ([desktop scheduled tasks](https://code.claude.com/docs/en/desktop-scheduled-tasks)), so a machine coming back from sleep would redo the day's work.

## Decision

1. **One routine host.** A machine is the routine host only when its machine-local `~/.claude/machine.json` holds `{"routine_host": true}`. An absent file, a malformed one, or any other value means it is not. The file is never committed; each machine writes its own.
2. **Host-only routines check first.** `claude/scripts/routine-host-check.py` exits 0 on the host and 1 elsewhere, with the reason and how to make the machine the host. These routines run it before any other step and stop on exit 1: `daily-journal-compose`, `biweekly-retro`, `weekly-memory-audit`, `retro-chain-backstop`, `reconcile-project-board`, `nightly-cover-letters` and `prune-closed-tile-shards`.
3. **Per-machine routines run everywhere.** `prune-stale-worktrees`, `reclaim-worktree-disk`, `pc-health-daily-check` and `pc-health-weekly-analysis` look after the machine they run on. `nightly-research` writes the local-only `research-notes` repo, which exists on one machine. None of them calls the check. The check also stays out of `sync-routine-worktree`, which two of the per-machine routines use.
4. **A compose by hand warns.** `/journal-compose` on a non-host prints the check's message as a warning and continues, since a run by hand is the user's decision.
5. **Moving the host** means setting `routine_host` to false (or deleting the file) on the old host first, then writing true on the new one. Each machine's scheduled tasks are registered or updated there with the scheduled-tasks tool (ADR-003 amendment). A live task whose prompt embeds its steps, rather than reading the canonical `SKILL.md` at run time, runs no check until it is updated, so a change to the host step is applied to the live host tasks on **every** machine that registers them, or those tasks are disabled there.

**Per-machine limits this accepts.** Auto-memory, `merge-queue.md`, the baseline test snapshots and the project-item cache stay per machine. A session on one machine doesn't see another machine's memory; the instructions in git are the source of truth for durable rules (ADR-038).

## Alternatives rejected

| # | Alternative | Why it lost |
|---|---|---|
| 1 | A lease held by whichever machine is awake | It needs a shared lock with expiry that both machines can see. The only shared store is git, where a lease is a commit race of its own, and a sleeping holder blocks until expiry. |
| 2 | Cloud routines | A cloud session loads no user-scope `~/.claude`, so it gets the global config only through the attached dev-env (ADR-174). Several routines also read local clones and machine state. |
| 3 | Sync `~/.claude` through OneDrive | It syncs live lock and state files between machines that write them at once, and a file sync has no notion of a lock. |
| 4 | Remote Control only, with no second-machine sessions | The decision in dev-env#1107 is full local sessions on both machines. |
| 5 | Host by hostname in a tracked file | A rename or a new machine needs a dev-env PR, and a tracked file is the same on both machines, so a stale clone could believe it is the host. A machine-local file is read only where it was written. |

## Consequences

- A skipped run is loud: the routine's result is the check's message. A double run would have been silent. This fail-safe means a machine without the file never runs the host-only routines, including a new machine set up by the runbook.
- Turning the file on is the user's step on each machine. The check is a gate, calibrated in `test_routine_host_check.py` against the one known-good input (`true`) and the known-bad ones: false, absent, malformed, the string `"true"`, `1`, a missing key and a non-object.
- A routine added later that changes shared state must call the check; the test's list of host-only and per-machine routines makes that a deliberate choice.
