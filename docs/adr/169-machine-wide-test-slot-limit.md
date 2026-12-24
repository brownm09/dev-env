# ADR-169: A Machine-Wide Limit on Concurrent Full Test Suites

**Date:** 2026-12-05
**Status:** Accepted
**Closes:** [dev-env#1452](https://github.com/brownm09/dev-env/issues/1452)
**Tags:** testing, flaky-tests, windows-host, concurrency, run-hook-tests, gate, workflow
**Related:** [ADR-134](134-run-hook-tests-retry-mechanism.md), [ADR-144](144-gate-calibration-pass-3-dimension.md)

---

## Context

The cross-repo flaky-test investigation of 2026-12-05 (engineering-journal
`sessions/meta/reports/2026-12-05-flaky-tests-cross-repo.md`) found that about half of
roughly 70 flaky-test incidents, and 26 of 60 GitHub flaky-test issues, came from one
Windows host running several Claude sessions' full test suites at once. Measured
lifting-logbook tests took 1.7–3.9 s on an idle machine and 7.9–37 s with 0.4–2.7 GB
of RAM free (lifting-logbook#1397, #1517); career-playbook#1225 got 13–20 failures
with 16 parallel jobs and none with 2.

Every repo had answered inside its own suite: worker caps, pool caps, raised timeouts,
retries (dev-env's own is [ADR-134](134-run-hook-tests-retry-mechanism.md)). Nothing
limited how many suites run at once across sessions, so each fix was used up as soon as
more sessions started.

## Decision

1. **A shared helper holds each full suite until one of N machine-wide slots is free.**
   `claude/scripts/_test_slot.py` is the logic; `claude/scripts/test-slot.py` wraps any
   command (`py -3 ~/.claude/scripts/test-slot.py -- npm test`) and returns its exit
   code; `run-hook-tests.py` takes a slot in-process. `test-slot.py` does not import
   `_winsubp` ([ADR-007](007-hook-command-invocation.md)): its `CREATE_NO_WINDOW` gives
   the wrapped command a hidden console, and in a real console the command's output
   vanished even with the caller's handles passed explicitly. It is the one named
   exemption in `test_hook_static_scans.py`'s `_winsubp` scan, matched by exact name.
   On Windows it joins a job object that kills its members when the wrapper's handle
   closes, so the wrapped command dies with the wrapper: measured without it, killing
   the wrapper alone freed the slot while the command ran on. A background process the
   command leaves running ends with the wrapper too, unless it was created with
   `CREATE_BREAKAWAY_FROM_JOB`, which the job allows.
2. **A slot is an OS file lock, so the kernel reclaims a dead holder's slot.** Slot `i`
   is an exclusive lock on the first byte of `~/.claude/test-slots/slot-<i>.lock`
   (`msvcrt.locking` on Windows, `fcntl.flock` elsewhere). The OS drops the lock soon
   after the process exits for any reason, including `taskkill /F` or SIGKILL; on Windows
   the delay "depends upon available system resources"
   ([LockFileEx](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-lockfileex)),
   and waiters poll, so it only delays them. The holder's pid, start time and label
   (working directory's name and program, never arguments, which may carry a secret)
   are written beside it for the status line only. Held slots are counted across every
   slot file, so a run on slot 2 still counts after N falls to 1; when sessions set
   different N, the cap is the largest N in use.
3. **Waiters are served first come, first served.** Each waiter holds a locked ticket
   in `queue/`; a waiter takes a free slot only when fewer live tickets are ahead of it
   than there are free slots, so with two or more free slots one stalled waiter at the
   front cannot hold back the rest. A ticket whose lock can be taken belongs to a dead
   waiter and is deleted.
4. **A waiting run says so.** On stderr, at once and every 60 s: how many runs are ahead
   (running and queued), how long it has waited, the limit and where it came from, and
   what holds the slots. Stderr keeps a wrapped command's stdout (`jest --json`) clean.
5. **N.** `CLAUDE_TEST_SLOTS`, else `max_slots` in `~/.claude/test-slots/config.json`,
   else one slot per 8 logical cores capped at one per 6 GB of free memory, never below
   1, recomputed on each poll. `0` turns the limit off. The constants' sources are in
   the code: load flakes were recorded with up to 4.5 GB free (lifting-logbook#1418),
   so 6 GB leaves 1.5 GB of margin; the per-core figure is a heuristic.
6. **Nested runs don't wait.** A holder sets `CLAUDE_TEST_SLOT_HELD`, and a run started
   under it goes straight through instead of deadlocking on its parent's slot.
7. **Sessions run full suites through it.** A `claude/CLAUDE.md` rule says so; each
   repo's `## Testing` command is wrapped through an adoption issue per repo
   (lifting-logbook, switchyard, career-playbook, cover-letter-runtime). CI commands
   stay unwrapped, since a runner hosts one suite; dev-env's `run-hook-tests.py` takes a
   slot there too, which a lone runner gets at once.
8. **A fault in the slot files fails open.** If the slot directory or a ticket can't be
   used, the run prints one line and goes ahead without a slot. The limit only ever
   delays a run, and its calibration was inconclusive, so it must not fail one
   ([ADR-144](144-gate-calibration-pass-3-dimension.md): an uncalibrated check may
   report, not block).

## Alternatives considered

- **Reclaim a dead holder's slot by checking its recorded pid and start time** (the
  issue's first wording). Rejected: deciding a record is stale and replacing it is a
  check-then-act race between two waiters, which needs a mutex to close, and the
  natural mutex is an OS lock, at which point the lock alone is enough. A pid check
  also has a reuse window that a kernel-held lock doesn't. The pid and start time are
  still recorded, for the status line.
- **Keep tuning each repo's timeouts, retries and worker caps.** Rejected: the report
  shows these are used up as more sessions start; they treat where the overload shows,
  not its cause.
- **A fixed N with no memory term.** Rejected: on this host free memory, not core
  count, is what the incident data ties to failures, and it changes with the number of
  open sessions.
- **A timer that expires a slot after T minutes.** Rejected: a long suite would lose its
  slot while still running, and a crashed one would hold it for up to T.

## Consequences

- Sessions wait instead of failing. A queued run can wait for several full suites, so a
  session should run it in the background. A foreground Bash call that passes its
  timeout is moved to the background and keeps its place; stopping it kills the whole
  tree (both measured 2026-12-05).
- Outside Windows, if the wrapper alone is killed (not its process tree), the slot frees
  while the test command it started may run on. Tree kills, which is what session
  teardown does, free both.
- A hung holder keeps its slot until someone ends it; the status line shows its pid and
  age. With one slot, a waiter that is alive but not polling holds back those behind it.
- On Windows a `.cmd` target (`npm`) runs through cmd.exe, which acts on `& | ^ % < >`
  in its arguments; the wrapper warns, and `bash -c '...'` passes them unchanged.
- The default can serialise everything on a host short of memory: at 1.5 GB free, N is 1.
  That is the intended trade (wait rather than flake); `CLAUDE_TEST_SLOTS` or
  `config.json` overrides it.
- Calibration (Pass 3 Gate calibration) is recorded on dev-env#1452: full-suite failure
  counts with 3 concurrent runs, before and after, against a single-run baseline. On
  2026-12-05 it was inconclusive, confounded by other sessions' load. Load-type failures
  (300 s timeouts) went from 4 alone, to 2 per run with three concurrent, to 0 with the
  limit on, but the baseline ran under the heaviest load, so the registered win bar could
  not attribute the drop. A clean re-measure needs the adoption issues landed, so other
  sessions' suites also go through the slot.

## Amendment 1 (2026-12-23): record each run's host load; wait on load only once calibrated

**Context.** The slot counts only full suites, and always lets one run. On 2026-12-23 suites
on a host saturated by other sessions' work failed many tests on their time budgets
(switchyard#315: 49 failures at CPU 87 to 100% and 0.5 to 4.6 GB free; dev-env#1766 at
340 MB free). The user first chose to have the slot also hold a suite while the host is
saturated ([dev-env#1779](https://github.com/brownm09/dev-env/issues/1779)).

**What the calibration found.** The slot's own status lines record free memory while a run
waits. Across the 2026-12-23 logs in `~/.claude/scratch`, free memory just before a suite
started did not separate passing runs from failing ones:

| # | Run | Free at start | Result |
|---|---|---|---|
| 1 | switchyard, `ws309_full` | 1.0 GB | 0 failed |
| 2 | dev-env, `sleepy_tests` | 0.9 GB | 0 failed |
| 3 | dev-env, `stoic-einstein-c83f7c_suite` | 1.3 GB | 0 failed |
| 4 | switchyard, `ws10-187-suite` | 2.1 GB | 0 failed |
| 5 | switchyard, `ws309_full_round4` | 1.5 GB | 50 failed |
| 6 | dev-env, `lucid-cray_suite` | 4.7 GB | 1 failed |
| 7 | dev-env, `modest-fermat_suite2` | 7.2 GB | 1 failed |

Any threshold that holds rows 5 to 7 also holds rows 1 to 4. The load arrives during a run,
from other sessions, after the slot has let it start. Under
[ADR-144](144-gate-calibration-pass-3-dimension.md) an uncalibrated check may report but not
hold a run.

**Decision.** The user chose to record load now and gate later. While a run holds its slot,
`_test_slot.LoadSampler` reads CPU (`GetSystemTimes` on Windows, `/proc/stat` elsewhere) and
free memory every 15 s. When the run ends the slot prints one stderr line (CPU on average and
over its busiest 15 s, free memory at the lowest and on average), and appends that summary, the
run's label and its exit code (callers pass it to `record_exit`) as one JSON line to
`history.jsonl` in the slot directory. No run is held on load. The wait itself is
[dev-env#1785](https://github.com/brownm09/dev-env/issues/1785), to be calibrated from that
history.

**Alternatives rejected.** An uncalibrated wait with a guessed threshold (holds many runs that
would pass, and misses load that arrives mid-run); declaring a saturated host out of scope in
switchyard alone (no record, and no help for other repos); raising the time budgets (a real
hang then takes much longer to fail).

**Consequences.** Every finished run prints one more stderr line, so "a free slot starts at
once and prints nothing" now holds only until the run ends. `history.jsonl` grows by one line
of about 200 bytes per run and is never trimmed. A nested run under a holder records nothing,
since its parent's record covers it.
