# ADR-187: A Read-Only Throughput Watchdog That Workstream Managers Act On

**Date:** 2027-01-01
**Status:** Accepted
**Closes:** [dev-env#1867](https://github.com/brownm09/dev-env/issues/1867)
**Tags:** workstreams, emulator, docker, merge-queue, ci, scheduled-tasks, gates, calibration
**Related:** [ADR-144](144-gate-calibration-pass-3-dimension.md), [ADR-185](185-track-kernel-memory-and-advise-restarts.md), [ADR-158](158-docker-lifecycle-outside-the-app-process-tree.md), [ADR-179](179-workstream-manager-skill.md), [ADR-079](079-backup-restore-convention.md)

---

## Context

On 2027-01-01 the lifting-logbook-lg workstream lost hours to stalls that no one saw until a child reported one:

- Two Android emulators, up 5 to 6 hours, each used about 4 host cores with no app work in the guest (guest load 10 to 15; `sensors-service.multihal` at about one core). Host CPU sat at 96 to 100%, and children waiting for "emulator load under 3 or 4" stalled for more than an hour. A cold reboot cut each to about one core; host CPU fell to 45%.
- An uncapped full Jest suite took memory to 98.8%.
- Docker's engine stopped answering at 04:49.
- PRs left the merge queue on conflicts.
- The adb server stopped answering (a fifth time; lifting-logbook#3266), and a production Deploy run waited at its gate for 1 h 40 m.

The owner asked for managers to detect and fix such stalls from session and host data. A manager builds its full report only when the owner types, so a check that runs only then still notices late.

## Decision

1. **A read-only check.** `claude/scripts/throughput-check.py` reads, in one pass: host CPU and memory with the top processes and the worktree each runs from (from its command line, which is never logged) and the session (by process ancestry or folder); each emulator's qemu CPU and, over adb, the guest's load and top processes; whether adb answers; whether Docker's engine answers while its backend runs; each workstream repo's merge queue, recent drops from it, and CI and Deploy runs; and, when the manager passes what `list_sessions` returned, working sessions with no recent activity. `status` prints one `Throughput:` line, `report` one numbered finding per stall with evidence, cause and suggested fix, and `latest` the line from the last logged reading with no external calls.
2. **Read-only by construction.** Every command goes through `guarded_run`, which refuses anything not on a short list of whole commands, matched argument by argument: PowerShell with the script's own query, `adb -s emulator-N shell` with its own query, `gh api graphql` with the script's own query and an owner and name, `gh run list` with fixed flags, and `docker version`. A test asserts a full reading runs only listed commands and that `adb reboot`, `adb kill-server`, `taskkill`, `Stop-Process`, `docker stop`, a deployment approval, a GraphQL mutation and extra arguments are refused. The list bounds which commands run, not their side effects: an adb client with no server starts one, so adb is asked only while something already listens on its port (5037). Every call has a timeout and the whole reading a 180-second deadline; a source that times out, is missing or returns something unexpected prints `unread (<why>)`, and after one adb timeout the other emulators aren't asked, since a hung server hangs every call.
3. **A sampler for history.** The owner chose (2027-01-01, in this session) a Windows scheduled task, `ClaudeThroughputCheck`, that runs `sample` every 10 minutes and logs to `Documents\LOGS\throughput-check.jsonl` (14 days), over a toast to the owner or a Claude routine messaging managers. It costs no tokens, gives "sustained" a meaning, and builds the readings a later calibration needs. Only `sample` writes the log, one appended line per reading; `status` reuses a logged reading under 5 minutes old. A host, emulator or Docker finding fires only when a reading 8 to 30 minutes older agrees, so one busy build, test run or engine start is not a stall. An emulator up under 30 minutes is booting, not spinning; a busy qemu whose guest can't be read counts only while adb is hung.
4. **The manager acts.** `/workstreams` Step 4 prints the line under Kernel on every report, runs `latest` on a child's report turn, and lists what the manager does for each kind of stall: cold-reboot a spinning emulator whose lane is free, restart a hung adb server when no child is mid-step, message the session that owns a busy process, tell a dropped PR's session to update and re-queue, put a gated deploy under *Waiting on you*, and follow the global Docker recovery. The script never does any of these.
5. **Advisory.** The line never holds a start; only the Host line's memory reading does.

**Amendment 1 (2027-01-02, [ADR-188](188-memory-checks-sweep-finished-work.md)).** Before a live host reading, `throughput-check.py` now runs the reclaim sweep, which stops processes left by archived sessions. The check's own commands stay read-only: the sweep is a separate module with its own guards and calibration, and `guarded_run` is unchanged.

| # | Threshold | Value | Where it came from (ANGSTROM-B, 2027-01-01) |
|---|---|---|---|
| 1 | Emulator spin | qemu at 2.5 or more host cores and guest 5-minute load 6 or more, in two readings | Known-bad: about 4 cores with guest load 10 to 15 (12:00), 11 to 18 (07:30), 16 to 21 (07:10). Known-good: 0.8 and 1.3 cores, load 1.0 to 2.3, after the reboot (21:22). |
| 2 | Host CPU | 90% or more in two readings | Known-bad: 96 to 100% (12:14). Known-good: 45% after the reboot. |
| 3 | Host memory | 90% or more in two readings | Known-bad: 98.8% (uncapped Jest). Known-good: 65% (07:51). Matches the /workstreams hold line (interim, dev-env#1794). |
| 4 | adb | no answer in 10 s | Known-bad: no answer at all (21:22). A live answer takes under 2 s. |
| 5 | Quiet session | working, no activity for 20 minutes | Known-good: working children active within seconds (21:20). No known-bad reading yet: reasoned, not measured. |
| 6 | Merge-queue head | the same PR at position 1 for 60 minutes, in readings no more than 25 minutes apart | An entry takes 25 to 30 minutes at build concurrency 1 (09:23). |
| 7 | Merge-queue drop | the PR's latest queue event is a removal in the last 24 hours, and it is open and not queued | Known-bad: lifting-logbook#3546 (12:14). |
| 8 | CI run | still going at twice the median of the workflow's last successful runs (5 or more), and at least 30 minutes | Reasoned from the usual-duration wording of the request. |
| 9 | Deploy gate | a run `waiting` for 30 minutes since its last update; marked superseded when a newer run of the workflow exists | Known-bad: run 53189539437, 1 h 40 m (21:22). |

The CPU figures, the check's and the calibration readings alike, come from the `Win32_PerfFormattedData` counters, where a process's figure is percent of one core. On 2027-01-01 at 21:30 they matched `Get-Counter` within sampling noise (qemu 1.29 and 1.20 cores against 0.98 and 1.36; total 100% in both).

## Alternatives rejected

- **Let the check act** (reboot an emulator, restart adb). It can't see which child holds a lane or is mid-step; the manager can, from its workstream file. ADR-144 also forbids an uncalibrated check acting.
- **A toast to the owner, or a Claude routine messaging managers, on each new stall.** Offered to the owner; a toast interrupts the owner for what a manager can fix, and a routine spends subscription tokens every run.
- **Manager refresh only, no sampler.** No history, so "sustained" could mean only what one reading saw.
- **Detect lane waits from transcripts.** Which child waits for a lane lives in the manager's file and the children's words; the emulator and host signals name the cause of those waits instead.

## Consequences

- Stalls show in every manager report with a fix, and the log lets thresholds be recalibrated against more days.
- The sampler makes one PowerShell query, up to one adb call per emulator, one `docker version` while Docker runs, and two `gh` calls per workstream repo every 10 minutes. The GraphQL query costs 1 point, so six repos (today's count) spend about 860 of the 5,000-an-hour GraphQL points a day, and `gh run list` about as many REST calls.
- Queued starts waiting on Remote Control refusals are not covered: the manager already records refused starts (Step 6).
- Undo: `register-throughput-check.ps1 -Unregister` (backs up the task first) and remove the Step 4 line.

## References

- [Win32_PerfFormattedData_PerfProc_Process](https://learn.microsoft.com/en-us/previous-versions/aa394323(v=vs.85)) — per-process CPU and private working set.
- [Android Debug Bridge (adb)](https://developer.android.com/tools/adb) — `adb -s <serial> shell`, `kill-server`, `start-server`.
- [Start the emulator from the command line](https://developer.android.com/studio/run/emulator-commandline) — `-no-snapshot-load` cold boot.
- [GitHub GraphQL: MergeQueue](https://docs.github.com/en/graphql/reference/objects#mergequeue) and [RemovedFromMergeQueueEvent](https://docs.github.com/en/graphql/reference/objects#removedfrommergequeueevent).
- [gh run list](https://cli.github.com/manual/gh_run_list).
