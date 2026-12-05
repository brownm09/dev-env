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
2. **A slot is an OS file lock, so the kernel reclaims a dead holder's slot.** Slot `i`
   is an exclusive lock on the first byte of `~/.claude/test-slots/slot-<i>.lock`
   (`msvcrt.locking` on Windows, `fcntl.flock` elsewhere). The OS drops the lock when
   the process exits for any reason, including `taskkill /F` or SIGKILL. The holder's pid,
   start time and label are written beside it for the status line only.
3. **Waiters are served first come, first served.** Each waiter holds a locked ticket
   in `queue/`; only the oldest live ticket may take a free slot. A ticket whose lock
   can be taken belongs to a dead waiter and is deleted.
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
   (lifting-logbook, switchyard, career-playbook, cover-letter-runtime). CI runs stay
   unwrapped: a runner hosts one suite.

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
  session should run it in the background; a Bash tool call that times out while waiting
  frees its ticket and loses nothing.
- If the wrapper alone is killed (not its process tree), the slot frees while the test
  command it started may run on. Tree kills, which is what session teardown does, free
  both.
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
