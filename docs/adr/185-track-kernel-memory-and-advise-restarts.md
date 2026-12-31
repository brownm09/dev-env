# ADR-185: Track Kernel Memory and Leftover Processes, and Advise Restarts Without Holding Work

**Date:** 2026-12-31
**Status:** Accepted
**Closes:** [dev-env#1845](https://github.com/brownm09/dev-env/issues/1845)
**Tags:** memory, windows, scheduled-tasks, workstreams, gates, calibration
**Related:** [ADR-144](144-gate-calibration-pass-3-dimension.md), [ADR-079](079-backup-restore-convention.md), [ADR-155](155-record-console-flashes-before-fixing-them.md), [dev-env#1794](https://github.com/brownm09/dev-env/issues/1794)

---

## Context

Workstream managers hold new work while memory is above the 90% line (dev-env#1794, dev-env#1823). Memory that only a restart gives back lowers the room for real work over the life of a boot: kernel pool grown by a leaking driver, and processes that never exit. Nothing tracked it. On 2026-12-31 the owner asked, in the dev-env-high manager, to keep track of kernel memory and other chronic losses, to be told when or how often to restart, and which apps or services to turn off.

Kernel pool in normal use is freed while Windows runs; only a leak by a driver or the kernel is effectively permanent until a restart ([Russinovich, *Pushing the Limits of Windows: Paged and Nonpaged Pool*](https://learn.microsoft.com/en-us/archive/blogs/markrussinovich/pushing-the-limits-of-windows-paged-and-nonpaged-pool); [Memory pools](https://learn.microsoft.com/en-us/windows/win32/memory/memory-pools)). Microsoft's leak procedure is to watch the `Pool Nonpaged Bytes` and `Pool Paged Bytes` counters for several hours before calling growth a leak ([Determining whether a leak exists](https://learn.microsoft.com/en-us/windows-hardware/drivers/debugger/determining-whether-a-leak-exists)), then name the owner by pool tag with PoolMon ([Using PoolMon to find a kernel-mode memory leak](https://learn.microsoft.com/en-us/windows-hardware/drivers/debugger/using-poolmon-to-find-a-kernel-mode-memory-leak)).

## Decision

1. **A logger.** `claude/scripts/memory-trend.py sample`, run every 10 minutes and at sign-in by the `ClaudeMemoryTrend` scheduled task (`register-memory-trend.ps1`, non-elevated and hidden, listed in `claude/machine-installs.json`), appends one JSON line to `Documents\LOGS\memory-trend.jsonl`: boot time, used percent, nonpaged and paged pool, commit and commit limit, and the 10 largest processes by private bytes plus any other of 500 MB or more, each with PID and start time. Times are stored in UTC. No command lines. Ten minutes follows Microsoft's 600-second sampling in the leak procedure above. A failed reading goes to `memory-trend-errors.log` beside it, capped at 256 KB.
2. **A report.** `memory-trend.py report` gives pool growth per day of uptime since a baseline, leftover processes, and a restart recommendation. `memory-trend.py status` prints one `Kernel:` line that `/workstreams` Step 4 shows under the Host line.
3. **Advisory only.** Its three thresholds are uncalibrated, so under [ADR-144](144-gate-calibration-pass-3-dimension.md) they report and never hold a start. Only the Host line's memory reading holds starts.

| # | Threshold | Value | Where it came from |
|---|---|---|---|
| 1 | Baseline | first reading at least 60 minutes after boot; if none was taken in the first 2 hours, the first reading after that, reported as a late baseline | Pools rose from 2.2 GB at 7 minutes to 3.8 GB at 16 minutes combined (nonpaged 713 to 1,113 MB) after the 2026-12-31 restart: warm-up, not leak. |
| 2 | Restart advised | combined pool growth of 1/16 of RAM or more since the baseline (2 GB on 32 GB) | A fresh boot sits near 83% of 32 GB; the 90% hold line leaves about 2.2 GB. 2 GB of pool growth uses nearly all of it. Scaled to RAM so a smaller or larger machine gets the same proportion. |
| 3 | Leftover process | 500 MB or more private, alive 12 hours or more, started more than 10 minutes after boot | About half the smallest of the five largest consumers at that baseline (Defender, 0.9 GB); longer than any single session task; the start rule leaves out boot-time services. |

Calibration: once the log holds a boot that ended in a restart the owner judged needed and one that did not, re-derive thresholds 2 and 3 from those boots, and only then consider letting the restart advice hold work.

## Alternatives considered

| # | Alternative | Why it lost |
|---|---|---|
| 1 | A Performance Monitor data collector set (`logman`) writing `.blg` counter logs | Built in, but binary output needing `relog`, and no process start time, which the leftover check needs. |
| 2 | PoolMon on a schedule | Names the driver, but needs the Windows Driver Kit and, probably, elevation. Kept as the step the report leads to once growth shows. |
| 3 | The rule in global `claude/CLAUDE.md` | That file is at its size cap ([ADR-159](159-instruction-files-hold-rules-not-stories.md)), and only managers read the status line. The rule lives in the `/workstreams` skill. |
| 4 | Hold starts on pool growth | Uncalibrated, so ADR-144 forbids it blocking. |

## Consequences

- Each manager report shows chronic memory loss next to the hold line, and `Waiting on you` names a restart when the advice fires.
- About 144 short PowerShell runs a day, about 160 KB of log a day and about 5 MB at the 30-day trim. Each `/workstreams` report also runs `memory-trend.py status` once, about 2 seconds, cut off at 15.
- If Documents is redirected to OneDrive, the log syncs there. It holds process names and memory figures, no command lines.
- Undo: `register-memory-trend.ps1 -Unregister` backs up the task definition first ([ADR-079](079-backup-restore-convention.md)); to keep `setup.sh` from registering it again, add `memory-trend` to `skip_installs` in `~/.claude/machine.json`.
- The owner-facing guidance (other ways to release memory, restart cadence, what to turn off) is in [`docs/kernel-memory.md`](../kernel-memory.md).
