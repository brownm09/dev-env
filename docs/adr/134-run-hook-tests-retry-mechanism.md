# ADR-134 — Opt-In-by-Default File-Level Retry for run-hook-tests.py

**Date:** 2026-08-16
**Status:** Accepted
**Closes:** [dev-env#994](https://github.com/brownm09/dev-env/issues/994)
**Tags:** testing, ci, run-hook-tests, flaky-tests, retry, workflow, windows-runner, adr-029, adr-026, adr-103, dev-env-994, dev-env-1781, temp-leaks
**Related:** [ADR-103](103-shared-hookout-emitter.md), [ADR-029](029-test-integrity-policy.md), [ADR-026](026-suppression-policy.md), [ADR-030](030-baseline-test-failure-policy.md)

---

## Context

[dev-env#994](https://github.com/brownm09/dev-env/issues/994) reported that four test files —
`test_pre_tool_use_nested_agent_background_guard.py`, `test_skill_file_size.py`,
`test_skill_file_size_advisory.py`, `test_skill_file_size_guard.py` — intermittently fail when
run via the full suite (`py -3 claude/scripts/run-hook-tests.py`) but pass 100% standalone.
`.github/workflows/hook-tests.yml` runs this exact script on every PR, so an intermittent,
non-reproducible failure here reads as a real CI red X unrelated to a PR's actual change, costing
investigation time on every future PR unlucky enough to trigger it.

Investigation (dev-env#994) was exhaustive and found no code-level bug:

- The full suite was run 4 times locally (1 manual + 3 scripted back-to-back). **All 4 passed
  100% clean, 0 failures** — the flakiness could not be reproduced locally at all.
- 3 independent Explore agents read all 4 failing test files, their SUTs, and ~20
  alphabetically-adjacent predecessor test files in the suite's run order. **None found any
  shared-state pollution mechanism** — no fixed-path lock/sentinel/cache files, no unclosed
  tempdirs, no real-repo-tree size/count dependencies, no leaked git state, no env-var leakage
  across subprocess boundaries. This is structurally expected: `run-hook-tests.py` launches every
  test *file* as its own independent OS subprocess (`subprocess.run([sys.executable, path],
  cwd=REPO_ROOT, ...)`), so there is no shared Python process / `sys.modules` state between files
  at all — only the real filesystem and real OS-level resources persist across the run.
- `test_skill_file_size.py` makes **zero** subprocess calls internally (pure in-process function
  calls + `tempfile.TemporaryDirectory()` I/O only), which rules out "internal subprocess
  timeout" as the *sole* explanation for the group — one of the four failing files can't time out
  a subprocess it never spawns. The other three each spawn their hook-under-test via a hardcoded
  `timeout=30` in their own `_run_hook` test helper.
- Working conclusion: Windows-runner transient resource/timing contention (subprocess-spawn
  overhead, antivirus/indexer scanning of freshly-created temp files, cumulative load from 85+
  sequential subprocess-launching test files run before these) — most plausible on GitHub
  Actions `windows-latest`, consistent with it never reproducing locally.

Given the root cause is very likely an environmental effect outside this repo's control (and
possibly not fully fixable by editing script code at all), the proportionate response is a
visible, non-masking retry mechanism in the test runner itself, rather than continuing to chase a
root cause that four separate investigative passes could not pin to a line of code.

## Decision

1. **New pure helper `run_with_retries(run_one, max_retries, on_attempt=None)`** in
   `claude/scripts/run-hook-tests.py`. Calls the zero-arg `run_one()` (real call site:
   `functools.partial(_run_one, path, bash_bin, timeout)`) up to `1 + max_retries` times,
   retrying only while status == `"fail"`. `"pass"` and `"skip"` always return immediately with
   `retries_used == 0` — a self-skip is **mechanically** never retried, a property of the loop's
   own control flow, not a bolted-on special case. Returns the **final** attempt's
   `(status, elapsed, output)` plus `retries_used`, so an eventual pass' output is never diluted
   by an earlier failed attempt's, and a final failure's dumped diagnostic is the one that
   actually explains the reported failure. `on_attempt`, if given, is a notification-only
   callback (no return value, no effect on the retry decision) so the helper itself stays I/O-free
   and unit-testable with a canned mock — no real subprocess spawning needed in its test suite.

2. **New `--max-retries` CLI flag, default 2** (3 total attempts per file). High enough to
   absorb a second independent contention event; low enough that a genuinely broken file still
   reports red within 3 fast attempts (these are assertion failures, not hangs, per the
   investigation's determinism finding — no randomness or shared mutable state exists anywhere
   in this suite). `--max-retries 0` restores today's exact strict behavior byte-for-byte — the
   escape hatch for hand-bisecting a suspected regression.

3. **Full visibility, never silent.** Every re-attempt prints a `RETRY` line; an eventual pass
   or a final fail is suffixed `[retried Nx]`; a new `Retried: flaky-passed=[...]
   hard-failed=[...]` summary line appears whenever any retry occurred at all. The existing
   `Suite:`/`Tests:`/`Failed:` summary lines are unchanged in format (final-status counts only) —
   the PR-body `Tests: N passed, N skipped, N failed (duration)` convention keeps working
   verbatim. On the all-pass, no-retry-needed path (the common case, and always true under
   `--max-retries 0`), the entire output stream is provably byte-identical to before this change.

4. **Applies uniformly to Python and bash test files.** No Python-only carve-out: the
   contention theory (Windows subprocess-spawn overhead) applies identically to any OS
   subprocess spawn, `_run_one`/`_command_for` already dispatch on suffix internally, and an
   asymmetry where a bash gate's transient failure hard-fails the suite while an adjacent Python
   test's identical failure auto-heals would have no evidence basis.

5. **Complementary hardening (not the fix on its own):** the three subprocess-spawning failing
   test files' internal `_run_hook`/`_run_hook_with_home` timeouts are bumped from `timeout=30`
   to `timeout=90` — near-zero cost on the happy path (these subprocesses normally complete in
   under a second), extra headroom under contention, stacked underneath the file-level retry.
   Deliberately does not by itself explain `test_skill_file_size.py` (no subprocess calls), which
   is exactly why the file-level retry, not a timeout bump, is the primary fix.

## Why this does not violate ADR-029 (Test Integrity Policy) or ADR-026 (Suppression Policy)

ADR-029 targets mechanisms that let a PR *look* green while *hiding or weakening* what a test
actually checked: skip markers, deleted tests/blocks, lowered coverage thresholds, bypass flags,
implementation-value hardcoding. A retry does **none** of these — it re-runs the exact same,
unmodified test file, with its own unmodified assertions, and only records a pass if that
specific attempt's code independently reports success on a full, faithful run. It changes *how
many chances a file gets before the suite calls it a final failure*, never *what counts as a pass
for a single attempt*.

ADR-029 Rule 2 requires skipped counts to stay visible; the retry mechanism honors that spirit by
construction rather than by exception — every retry is printed live, every flaky-pass carries a
`[retried Nx]` tag and appears in the `Retried:` line, and every hard-failure-after-retries is
both in `Failed:` and separately called out in `Retried:`. Nothing is folded silently into a
plain `PASS`. The same reasoning distinguishes it from ADR-026 (suppression policy): no assertion
is silenced, ignored, or cast away — the code path that decides pass/fail for a single attempt is
untouched.

## When a maintainer should suspect retry-masking vs. genuine flake

- **Genuine-flake signature:** a file passes on retry in some CI runs and passes clean in
  others, with no code change to the file or its SUT between occurrences — consistent with this
  investigation's confirmed determinism (no randomness, no shared mutable state) across all four
  originally-reported files.
- **Suspect-masking signatures:**
  - A file whose *first* attempt fails on **every** run and only a later attempt ever passes —
    that is a reproducible dependency/ordering bug, not occasional flake, and should be
    investigated as a real defect rather than left to auto-heal.
  - A file's failure message *changes shape* between attempts (a different assertion, a
    different exception) rather than looking like the same timeout/contention signature each
    time.
  - A file's flake rate visibly increasing right after a change to that file or its SUT —
    suggests a newly introduced race, not noisier CI infrastructure.
  - The same filename recurring in `Retried:` across many CI runs over time — a maintainer
    periodically skimming CI history should treat a chronically-flaky file as a bug report to
    file, not as background noise to tune out.
- **Rollback / escape hatch:** `--max-retries 0` restores today's exact strict behavior for
  bisecting a suspected regression by hand.

## Considered alternatives

- **Bisect the exact predecessor test(s) causing pollution.** Attempted first (dev-env#994's
  own suggested next step). Rejected as inconclusive after 3 independent thorough Explore
  passes over every plausible predecessor found nothing — continuing to chase this with no new
  evidence would not be a good use of further investigation time, especially given the
  structural argument (each test file is its own OS subprocess, so no Python-level state can
  leak) already rules out the most common pollution shapes.
- **Increase only the internal `timeout=30` values, no runner-level retry.** Rejected as
  incomplete on its own — cannot explain `test_skill_file_size.py`, which spawns no subprocess
  at all. Kept as a complementary, low-risk hardening (Decision item 5), not the primary fix.
- **Mark the four files as permanently runner-skipped (`SKIP_TESTS`).** Rejected — this *would*
  be a real ADR-029-relevant weakening (removing real coverage from CI, not just re-attempting
  it), unlike a retry. These tests pin real, valuable behavior; skipping them outright trades a
  false-negative-CI problem for a real coverage gap, which is strictly worse.
- **Silently retry with no visible accounting.** Rejected — would violate the spirit of ADR-029
  Rule 2 even though it's not a literal skip marker; a maintainer skimming CI output should be
  able to see that flakiness happened at all, not just get a clean `PASS` that hides it.

## Consequences

- **Positive:** smooths the four originally-reported flaky files (and any future similarly-shaped
  ones) without weakening what "pass" means for a single attempt; visible accounting prevents the
  "silent green" failure mode ADR-029 exists to guard against.
- **Negative:** a genuinely broken file now takes up to 3x longer to report red (bounded, since
  these are assertion failures, not hangs). A chronically-flaky file could, in principle, mask a
  real intermittent bug if nobody ever reads the `Retried:` line over time — this is not
  eliminated by the mechanism itself; the actual backstop is a human (or a future periodic
  routine) treating a recurring `Retried:` entry as a bug report, per the guidance above.
- New unit tests (`claude/scripts/tests/test_run_hook_tests.py`) pin `run_with_retries`'s
  contract exhaustively via a canned zero-arg-callable mock, no real subprocess spawning.
- `docs/TESTING.md` item 64's body gains a paragraph describing the new coverage; no `CLAUDE.md`
  Testing-index edit needed (`test_testing_index_parity.py` only diffs item numbers and bold
  titles, and item 64's title is unchanged).

## References

- [dev-env#994](https://github.com/brownm09/dev-env/issues/994) — the filed issue and its
  investigation.
- [ADR-103](103-shared-hookout-emitter.md) — `run-hook-tests.py`'s original design context.
- [ADR-029](029-test-integrity-policy.md) — the policy this decision is explicitly distinguished
  from.
- [ADR-026](026-suppression-policy.md) — likewise.
- [ADR-030](030-baseline-test-failure-policy.md) — a related but distinct policy (pre-existing
  *deterministic* failures inherited across branches) that this ADR does not modify or overlap
  with; this ADR concerns *non-deterministic* single-run flakiness within one suite invocation.
- `claude/scripts/run-hook-tests.py`, `claude/scripts/tests/test_run_hook_tests.py` — the
  changed runner and its test suite.

## Amendment 1 (2026-12-10): test files run in parallel

[dev-env#843](https://github.com/brownm09/dev-env/issues/843). The suite had grown to about
150 files and 11 to 13 minutes run one at a time, both locally and on `windows-latest`.

1. **Up to N files run at once.** `--jobs N` defaults to the CPU count capped at 4, the cap
   the issue set because one test file can itself start dozens of processes. `--serial`
   (`--jobs 1`) keeps the old one-at-a-time run in discovery order.
2. **Threads, not processes.** Each test file is already its own subprocess, so a worker
   thread only waits on it. A process pool would add start-up cost and pickling for no gain.
3. **Output stays readable.** A file's lines are held until it finishes and printed as one
   block under a lock, so two files never interleave. `RETRY` lines take the same lock.
   Counts and the summary's failed, flaky and skipped lists follow discovery order, not
   finish order, so two runs of the same tree print the same summary.
4. **Retry is unchanged, except after Ctrl-C.** A file's retries run inside its own worker,
   so a retried file still holds one job slot for all its attempts and is reported once. A
   Ctrl-C reaches only the main thread: the queued files are cancelled, but the workers still
   running would retry the files the interrupt killed, each new attempt up to the timeout,
   before the run could end. So the interrupt sets a stop flag, and with it set a failure is
   final.
5. **No serial list yet.** A file that cannot share the machine would go on a documented list
   run alone. On 2026-12-10, three serial and three `--jobs 4` full runs on a 16-core host all
   gave `145 passed, 3 skipped, 0 failed` with no retries; serial took 694 to 805 s, four jobs
   220 to 292 s. Add the list when a file first fails or retries only in parallel.
6. **Interaction with the machine-wide slot ([ADR-169](169-machine-wide-test-slot-limit.md)).**
   A slot now holds up to four test files instead of one, so the per-8-core slot heuristic
   admits about four times the processes it was set against. That is a load the slot limit
   should watch for: if load flakes come back, lower the slot count or `--jobs` before adding
   retries.

**Rejected:** running every file at once (unbounded load on a host other sessions share), and
splitting the suite across several CI jobs (more runner minutes and a matrix to keep in step
with discovery, for a gain a single four-way job already gives).

## Amendment 2 (2026-12-10): summary wording

[dev-env#1617](https://github.com/brownm09/dev-env/issues/1617). Two fresh-agent usability tests
of the output on dev-env#843 misread four lines. Decision 3's "`Suite:`/`Tests:`/`Failed:`
unchanged" no longer holds for `Suite:`:

1. **One count line.** The `Suite:` line, which repeated the `Tests:` counts, is gone. A
   `Summary (counts are test files, each by its final result; the time is the whole run's; a PR
   body quotes the Tests: line):` label sits above `Tests:`, saying its time isn't the slowest
   file's (which it can equal when files run in parallel), whose shape is unchanged byte for byte (ADR-029). So the all-pass
   output is no longer byte-identical to the pre-retry runner; nothing parsed `Suite:`.
2. **One retry wording.** `Retried:` lists `name [retried Nx]`, the same tag as the file's own
   line, instead of `name (xN)`, which one tester read as "failed N times". The list's outer
   brackets went with it.
3. **A retried file's time covers all its attempts**, labelled `all N attempts`. The returned
   output is still the final attempt's (decision 1); only the reported time is summed, so the
   file that used the most time no longer looks fast. `RETRY` lines keep each attempt's own time.
4. **The two skips are named apart:** `on the runner's skip list` (never launched, `SKIP_TESTS`)
   and `not runnable here: SKIP: ...` (the test skipped itself for a missing tool, or no bash),
   whose reason is now the `SKIP:` line even when the test printed something first.

**Rejected:** dropping `Tests:` and keeping `Suite:` (PR bodies and `/review` Step 2e parse
`Tests:`), and keeping both lines with a label on each (still two identical counts to compare).

## Amendment 3 (2026-12-23): a retry after a timeout gets twice the limit

[dev-env#1766](https://github.com/brownm09/dev-env/issues/1766),
[dev-env#1768](https://github.com/brownm09/dev-env/issues/1768). On ANGSTROM-B, with about 340 MB
of 32 GB memory free, a full suite took 5665 s and five files hit the 300 s limit on all three
attempts. Alone on the same host a few hours later they took 13 to 29 s: the starved run was
about ten times slower across the board, and their time is process launches, not sleeps or bugs.
Retrying at the same limit while the same load persists only repeats the timeout.

1. **A retry after a timeout runs with `TIMEOUT_RETRY_FACTOR` (2) times `--timeout`**
   (`attempt_timeout`, used by `run_file`). The first attempt and a retry after any other failure
   keep the base limit, and the factor never compounds. A slow but working file then passes,
   marked `[retried Nx]` as before; a file that really hangs still fails.
2. **Cost:** a hung file now costs up to 300 + 600 + 600 = 1500 s instead of 900 s at the
   defaults. The CI job's 30-minute limit still covers one such file on top of a normal run.
3. **Test-side companions:** files whose code under test fails open when a short production
   timeout (5 to 24 s for one `git` or `gh` call) runs out raise those timeouts for the test
   (`claude/scripts/tests/_patient_timeouts.py`), and `test_reconcile_late_stubs.py` runs at most
   four of its per-test processes at once instead of one per CPU.

**Rejected:** a 600 s limit for every attempt (every attempt of a hung file waits twice as long,
1800 s in all), and no runner change (on a host ten times slower than idle these files still
time out, so unrelated PRs keep citing the issue).

## Amendment 4 (2026-12-24): one file at a time while memory is short; no git auto-maintenance

[dev-env#1720](https://github.com/brownm09/dev-env/issues/1720). Four git-heavy files
(`test_journal_shard_write_advisory.py`, `test_new_day_journal_check.py`,
`test_post_pr_merge_pull.py`, `test_reclaim_worktree_disk.py`) timed out on all three attempts in a
full suite on ANGSTROM-B, and `test_prune_merged_worktrees.py` hit its script's 60 s `git` timeout.
They already build each fixture once and pool their real-git cases (#1611, #1644, #1686), so no
per-case waste is left: their time is process launches (103 to 1011 `git` launches per file). A
measurement on the issue showed CPU and process-spawn load slow them only 5 to 9 times; the
failures came with 0.4 to 3 GB of 32 GB free, when Windows pages and every launch is 30 to 150
times slower. On 2026-12-24 free memory swung between 0.6 and 6.5 GB within half an hour.

1. **`MemoryGate`: a file starts beside others only while free memory is at least
   `LOW_MEMORY_GB`** (the test slot's `GB_PER_SLOT`, 6 GB, set from load flakes recorded with up
   to 4.5 GB free). Below it, files start one at a time, memory is read again every 5 s, and one
   line says so. Memory that can't be read never holds a file. `--jobs 1` has no gate.
2. **`quiet_git_template`: the run sets `GIT_TEMPLATE_DIR` to a template whose config sets
   `maintenance.auto=false` and `gc.auto=0`**, with an `info/exclude` and a `hooks/` folder, so
   every repo a test creates skips `git maintenance run --auto` after commits, fetches and pushes:
   8 to 15 percent of the git launches in these files, all of them no-ops on a throwaway repo. An
   environment variable reaches the git a script under test runs, and git's own
   `--local-env-vars` scrubbing (which `_throwaway_repo` applies) doesn't remove it, unlike
   `GIT_CONFIG_COUNT`. A file run alone keeps git's default behaviour; it only runs slower.
3. **Bounding the rest** is the test slot's job: dev-env#1785 holds a suite while the host is
   saturated, once dev-env#1779's load history can calibrate it.

**Rejected:** cutting each file's own push and fetch work (it is the scenario under test), a
memory floor in the test slot now (tracked as dev-env#1785, which needs calibration first), and a
diagnostic-only timeout line (it explains a timeout but doesn't prevent one).

## Amendment 5 (2026-12-27): each file gets its own TEMP folder; a passing file that leaves anything in it fails

**Issue:** [dev-env#1781](https://github.com/brownm09/dev-env/issues/1781). After dev-env#1749
removed the git repos tests leaked into `%TEMP%`, a full suite still left about ten folders there
on every run, on every machine, and nothing reported them.

1. **`_run_one` sets `TEMP`, `TMP` and `TMPDIR` to a fresh `run-hook-tests-temp-*` folder for
   each attempt** and removes it afterwards (clearing git's read-only files). Python's `tempfile`,
   Git Bash's `/tmp`, `mktemp` and the `claude` CLI all follow these variables, and a test's own
   children inherit them, so a leak lands in that folder rather than the machine's temp folder.
   A folder still held by a process the file left running can't be removed; the file's output
   then names it (`Could not remove ...`), so that leak is reported too.
2. **`check_temp_leaks`: a file that passed or skipped but left anything in that folder fails**,
   with a `LEAKED TEMP ENTRIES` line naming what it left. It goes through the existing retries, so
   a leak that depends on timing shows as `[retried Nx]` rather than passing silently. A failed
   file's leftovers are not counted: a test that stops early may skip its cleanup.

**Calibration** (dev-env#1781, ANGSTROM-B, before the test fixes, outer `TEMP` empty): the check
failed all five files that leak (`test_tile_respawn.py`, 6 entries, checked from `origin/main`'s
copy through `_run_one`; `test_docker_lifecycle.py` 1; `test_journal_shard_write_advisory.py` 1;
`test_signoff_queue.py` 2; `test_signoff_queue_mod.py` 1) and none of the other 160 files. The
property it measures needs no threshold: zero entries is the only clean result.

**Rejected:** a separate test that runs the known leakers (it misses the next file that leaks),
reporting leaks without failing (nothing reported them before, and an advisory line in a passing
run is as easy to miss), and isolating TEMP for the whole run rather than per file (a leak could
not be traced to its file).
