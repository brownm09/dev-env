# ADR-188: Every Memory Check First Stops What Archived Sessions Left Running

**Date:** 2027-01-02
**Status:** Accepted
**Closes:** [dev-env#1881](https://github.com/brownm09/dev-env/issues/1881)
**Tags:** memory, processes, sessions, workstreams, test-slot, gates, calibration, claude-md
**Related:** [ADR-144](144-gate-calibration-pass-3-dimension.md), [ADR-185](185-track-kernel-memory-and-advise-restarts.md), [ADR-187](187-throughput-watchdog.md), [ADR-169](169-machine-wide-test-slot-limit.md), [ADR-091](091-journal-stop-check-archive-reminder-blocking.md)

---

## Context

The owner, 2027-01-02: "As a global rule, all memory checks should trigger a sweep to reclaim resources from finished tasks." Until now a check that read high memory only held work back (`/workstreams` holds starts above 90%), while whatever finished sessions had left running kept its memory until someone noticed.

Stopping processes on a machine where about 26 sessions work at once is destructive if it is ever wrong, and the obvious signs of a leftover are not proof here. A live session's detached jobs have dead parents, so being an orphan proves nothing. Archived, idle and working sessions reuse the same worktrees, so a folder proves nothing either.

## Decision

1. **One sweep, called by every memory check.** `claude/scripts/_reclaim_sweep.py` runs before the reading in `/workstreams` Steps 4 and 6, `memory-trend.py sample` and `status`, `throughput-check.py sample` and live `status` and `report`, and the test slot. A test scans `claude/` for memory reads and fails on one that is neither wired nor exempt with a reason. `_docker_lifecycle.py` is exempt: it writes free memory into a repair's log line and decides nothing.
2. **Finished means the owner archived the session.** Claude Code gives the processes a session starts its id (`CLAUDE_CODE_HOST_SESSION_ID`), which a child inherits. A process is a candidate only when that session's app record says `isArchived` and no running session has the id. Archiving already needs the owner's yes, so the sweep acts on a decision the owner made.
3. **A family is stopped whole or kept whole.** It is every process under the topmost one with the same owner. It is kept if any member is not on a short list of development programs (shells, `node`, `python`, `git`, `gh`, a headless test browser and a few more), belongs to another session, has an unreadable command line, is a machine-wide helper or a Switchyard run, has a window, is an interactive shell, works in a git checkout an open session uses, or listens on a port something outside the family is connected to. Emulators, adb, Docker, Java and `claude` are not on the list.
4. **When in doubt, keep.** An unreadable owner, record, session registry or connection table stops nothing. If no process of an open session can be read as its own, the sweep stops nothing and says so.
5. **Process id reuse.** `stop` opens a handle, compares the process's creation time with the one listed, and ends it through that handle; Windows does not reuse an id while a handle to the process is open. The session's record is read again just before.
6. **Ended and idle sessions are only reported.** A session that ended without being archived, and the memory held by open sessions idle for 2 hours or more, show on the `Reclaim:` line. Archiving stays with the owner.
7. **Cheap enough to run every time.** A sweep takes under a second, and one under 120 seconds old is reused, which covers the three memory readings of one status report.
8. **It can't break its caller.** `trigger` never raises; a fault prints `Reclaim: not swept (<why>); the memory reading still counts` and goes to `reclaim-sweep-errors.log`. Each sweep appends one line to `Documents\LOGS\reclaim-sweep.jsonl`: what it stopped and why, and memory before and after. Environment values and command lines are never logged, only a script's file name.

### Calibration (ADR-144)

The property measured: this process was started by a session the owner has archived, and nothing open uses it.

| # | Corpus | Result |
|---|---|---|
| 1 | Known-good, synthetic: open session, owner-started, unreadable owner or record, ended but not archived, emulator, adb, Docker, Gradle, helper, window, connected server, shared folder and more | 26 of 26 kept |
| 2 | Known-bad, synthetic: orphaned server, job with a dead launcher, shell loop, test runner, headless browser and more | 9 of 9 found |
| 3 | Known-good, real (ANGSTROM-B, 2027-01-02): 180 processes of 26 open sessions | 180 of 180 untouched |
| 4 | Known-bad, real: a process the test starts under an archived session's id, beside one of an open and one of an ended session | the one stopped, the two kept |
| 5 | What-if, real: each open session in turn judged as if it had been archived | of 32 process families, 18 would stop and 14 stay (4 in a folder another session uses, 3 connected to, 6 emulator or adb, 1 helper); no stopped family held another session's process |

Each of 23 deliberate breaks to the guards turned a test red. **Not shown:** the sweep finding a real leftover of a really archived session, because none was running on the day.

| # | Constant | Value | Where it came from |
|---|---|---|---|
| 1 | Reuse a sweep | 120 s | One status report reads memory three times within seconds; the sampler tasks run every 10 minutes. |
| 2 | Idle session | 2 hours | Chosen, not measured. It decides only what the line mentions. |
| 3 | Wait for an exit | 3 s | Chosen, not measured. Past it the log says `still exiting`. |

## Alternatives rejected

- **Report only.** It was the safe start, and `{"mode": "report"}` still gives it. But the rule asks for memory back, and a list nobody acts on gives none.
- **Judge by folder or by a dead parent.** Both match live work on this machine (Context).
- **Stop what ended sessions left, archived or not.** An ended session can be resumed, and the owner hasn't said it is done.
- **A scheduled sweep of its own.** The samplers already run every 10 minutes, and the rule ties the sweep to memory checks.
- **Archive idle sessions to free more.** They hold the most (1.6 GB in 6 sessions on the day), but archiving needs the owner's yes and six criteria.
- **`psutil`.** It reads the same process data with a maintained API, but hooks and scripts here run on the standard library alone, on every machine and in CI.

## Consequences

- Archiving a session now also ends its leftover development processes, within about 10 minutes.
- The owner variables are read from a process's environment block at offsets Microsoft doesn't document. If a Windows update moves them, the sweep stops working and says so; it doesn't misfire.
- MSYS shells often expose no environment, so some leftovers have no readable owner and stay.
- Undo: `{"mode": "report"}` or `{"mode": "off"}` in `~/.claude/reclaim-sweep/config.json`, at once and with no deploy. A process it stopped can't be brought back, only started again.
- Windows only. Elsewhere it prints `Reclaim: not run (Windows only)`.

## References

- [Terminating a process](https://learn.microsoft.com/en-us/windows/win32/procthread/terminating-a-process) and [TerminateProcess](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-terminateprocess): a process object lasts until its last handle closes. That its id stays taken until then follows from this; the pages do not say it outright.
- [GetProcessTimes](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesstimes): creation time.
- [PEB structure](https://learn.microsoft.com/en-us/windows/win32/api/winternl/ns-winternl-peb): where the environment hangs, and Microsoft's warning that it may change.
- [GetExtendedTcpTable](https://learn.microsoft.com/en-us/windows/win32/api/iphlpapi/nf-iphlpapi-getextendedtcptable): connections with their process.
- [Claude Code environment variables](https://code.claude.com/docs/en/env-vars). `CLAUDE_CODE_HOST_SESSION_ID` and the app's `isArchived` field are observed behaviour, not documented.
