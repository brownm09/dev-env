# ADR-168: A Committed tests-baseline.json Ties Each Known Failure to Its Tracking Issue

**Date:** 2026-12-03
**Status:** Accepted (design and prototype; no repo has adopted it yet)
**Closes:** [dev-env#1445](https://github.com/brownm09/dev-env/issues/1445)
**Tags:** testing, quality, pre-pr, ci, baseline, issues, review, gate
**Related:** [ADR-030](030-baseline-test-failure-policy.md), [ADR-144](144-gate-calibration-pass-3-dimension.md), [ADR-167](167-test-failures-tracked-by-open-issue.md)

---

## Context

[ADR-167](167-test-failures-tracked-by-open-issue.md) requires every failing test reported in a PR to have a fix in the PR or a PR-body line citing the open issue that tracks it. Only a reviewer checks that today, by matching the `Tests: N passed, N skipped, N failed` line against issue numbers in the PR body. The PR body says how many tests failed, not which ones, so a reviewer can't tell whether a cited issue covers the failure in front of them or a different one.

[dev-env#281](https://github.com/brownm09/dev-env/issues/281) sketched a CI-generated `tests-baseline.json` to make this mechanical and deferred it. This ADR records that design, and a prototype that implements it.

## Decision

### 1. The file

A repo that adopts the gate commits `tests-baseline.json` at its root:

```json
{
  "schema": 1,
  "runner": "jest",
  "failures": [
    {"id": "apps/api/src/app.e2e.test.ts::<suite failed to run>", "issue": 412},
    {"id": "tests/test_sync.py::test_retry_after_timeout", "issue": 431}
  ]
}
```

- `id` is `<test file>::<test name>`, with the file relative to the repo root and forward slashes, so two checkouts at different paths produce the same ids. It has no error text in it, unlike ADR-030's fingerprint, because an entry has to keep pointing at the same issue while its error message changes. A Jest suite that fails to load has no test names, so its id ends in `<suite failed to run>`.
- `issue` is the number of the open issue that tracks the failure, in the same repo. Several entries may share one issue. A PR-body citation of another repo's issue with the same number doesn't count.
- `runner` names the parser that produced the ids: `jest` (`jest --json`) or `junit` (JUnit XML, which pytest `--junitxml`, Vitest's `junit` reporter and `gotestsum` all write). Any other runner needs a parser first.

### 2. Who generates it

CI generates the list of failures, and a person supplies the issue numbers. `tests-baseline.py generate` reads the runner's output and the current baseline and prints a new baseline: every failure it already lists keeps its issue number, and a new one gets `"issue": null`. CI can't know which issue tracks a new failure, so the author of the PR that adds it fills that in (filing the issue if none exists). A `null` issue never passes the check.

### 3. The check on every pull request

`tests-baseline.py diff` compares the base branch's baseline, the PR's baseline, and the failures in the PR's own test run:

| # | Outcome | Condition | Result |
|---|---|---|---|
| 1 | New failure | A test fails in the PR's run and is not in the PR's baseline | **Blocks** |
| 2 | Removed entry | An entry in the base baseline is gone from the PR's, and its issue is neither closed nor closed by this PR (`Closes #N`) | **Blocks** |
| 3 | Added entry | An entry in the PR's baseline is not in the base's, and its issue is missing, not open, or not cited in the PR body | **Blocks** |
| 4 | Stale entry | An entry in the PR's baseline passes in the PR's run | Note only: remove it and close its issue |

Outcome 2 keeps a baseline from being emptied to make a run look clean: an entry can leave only together with its issue. Outcome 3 is ADR-167 made mechanical: a newly accepted failure needs an open issue and a PR-body citation. Outcome 4 doesn't block, because a test that started passing is good news, and blocking on it would punish whoever fixed it by accident.

### 4. Relation to ADR-030

ADR-030's `baseline-tests.sh` stays as it is. The two answer different questions:

| # | | ADR-030 `baseline-tests.sh` | This ADR's `tests-baseline.json` |
|---|---|---|---|
| 1 | Question | Did this branch add a failure since it was cut? | Is every known failure owned by an open issue? |
| 2 | Where the baseline lives | Scratch, per branch, on one machine | Committed in the repo, shared |
| 3 | Who runs it | The session, before `gh pr create` | CI, on every pull request |
| 4 | Runners | Jest only | Jest and JUnit XML |
| 5 | Identity | File, test name and first error line | File and test name |
| 6 | Blocks | Only by convention (the hook is advisory) | The CI check fails |

In a repo that adopts this gate, its outcome 1 covers what ADR-030's `new` group catches, so `baseline_test_failure_tracking` can stay off there. ADR-030 remains the tool for repos that haven't adopted this one.

### 5. The prototype and the review check

- The prototype is [`claude/scripts/tests-baseline.py`](../../claude/scripts/tests-baseline.py), with unit tests in [`claude/scripts/tests/test_tests_baseline.py`](../../claude/scripts/tests/test_tests_baseline.py) pinning each outcome in the table above and both parsers. It is not wired into any repo's CI.
- `/review` Step 2e item 7 checks the PR body alone: when the `Tests:` line shows failures and the body cites no issue for them, it records a **non-blocking** finding. It works in every repo, with or without a baseline file.

### 6. Calibration before either one blocks

Both checks are uncalibrated, so under [ADR-144](144-gate-calibration-pass-3-dimension.md) each may only report:

- **The CI gate** blocks in a repo only after `diff` has been run against that repo's recent merged PRs (known-good) and against PRs seeded with each blocking outcome (known-bad), and both hit rates are recorded in that repo's `## Experiments` section.
- **The `/review` finding** becomes blocking only after a corpus of PR bodies with failing tests, cited and uncited, is documented with its hit rates. [dev-env#1448](https://github.com/brownm09/dev-env/issues/1448) tracks that corpus.

**Measured 2026-12-05 ([dev-env#1448](https://github.com/brownm09/dev-env/issues/1448)): it stays non-blocking.** The corpus is 85 merged PR bodies from dev-env, lifting-logbook and career-playbook whose `Tests:` line shows failures. 59 are known-good: failures cited to an open issue, fixed in the PR, or not real failures. 26 are known-bad: failures explained only in prose, or cited to a closed issue. Item 7, applied as written by the review model, gave:

| # | Set | Fired |
|---|---|---|
| 1 | Known-good | 14 / 59 (24%); 14 / 41 (34%) of bodies citing an open issue |
| 2 | Known-bad | 19 / 26 (73%) |

The worst known-good case fires, so there is no margin, and the check can't block. Every error traces to a clause:
- 13 of the 14 false positives come from checking every reference in the body for closed state, not just the failure's citation.
- All 7 misses come from the skip clause accepting any final `0 failed` line, even one from a different suite or a flaky rerun.

Corpus, method and per-body results: [`experiments/2026-12-failure-citation-calibration/`](../../experiments/2026-12-failure-citation-calibration/README.md). Rewording those clauses and re-measuring on PRs merged after this corpus is [dev-env#1450](https://github.com/brownm09/dev-env/issues/1450).

## Alternatives considered

1. **Key entries by ADR-030's fingerprint (file, test name, first error line).** Rejected: an error message changes when someone works on the failure, and each change would drop the entry and fail the PR as a new failure plus a removed entry. A test's identity is its file and name.
2. **Let CI write the file and commit it to `main` itself.** Rejected: CI can't know which issue tracks a new failure, so a bot commit would land entries with no owner, the outcome ADR-167 exists to prevent.
3. **Extend `baseline-tests.sh` instead of a new script.** Rejected: that script snapshots into scratch per branch and is Jest-only by design (ADR-030). A committed, multi-runner, issue-carrying file is a different artifact, and adding it there would change ADR-030's behaviour for repos already using it.
4. **Make the `/review` check blocking now.** Rejected: it would be an uncalibrated gate, which ADR-144 forbids.

## Consequences

- A repo that adopts the gate gets each failure's owner in one file that a reviewer and CI both read, and a failure can't stay unowned without failing CI.
- The price is keeping the file current: a fixed failure means removing its entry and closing its issue in the same PR.
- Until a repo adopts it, ADR-167 is still enforced by reviewers, now with a non-blocking `/review` finding to point them at uncited failures.
