# ADR-167: Every Test Failure in a PR Has a Fix or an Open Tracking Issue

**Date:** 2026-12-03
**Status:** Accepted
**Closes:** [dev-env#281](https://github.com/brownm09/dev-env/issues/281)
**Tags:** testing, quality, pre-pr, test-before-pr, issues, claude-md
**Related:** [ADR-026](026-suppression-policy.md), [ADR-029](029-test-integrity-policy.md), [ADR-030](030-baseline-test-failure-policy.md)

---

## Context

The global "Test before PR" rule in `claude/CLAUDE.md` said tests must pass "or the failure be explained". An explanation written in a PR body goes nowhere: nobody owns it, and the next session re-reads the same failures and justifies them again from scratch.

The motivating case is lifting-logbook [PR #355](https://github.com/merickvaughn/lifting-logbook/pull/355) (session 2026-05-27). Its test run reported four API suite-load failures and labelled them "pre-existing" without filing an issue. The cause was a missing Prisma `postinstall` step in worktrees, which was trivial to fix, but the rule never made anyone ask what it was.

ADR-030's baseline policy covers part of this, but only in repos that opt in to `baseline_test_failure_tracking` (Jest only), and its Rule 3 (Rule 2 of the policy's `claude/CLAUDE.md` summary) still let failures in untouched files be "noted in the PR body".

## Decision

Every failing test reported in a PR has exactly one of:

1. **A fix in the same PR.** This is the default.
2. **A PR-body line citing the open GitHub issue that tracks it**, by number (`#N` or `owner/repo#N`). If no issue exists, file one; the issue holds the investigation. A prose explanation such as "pre-existing" or "flaky" without an issue number does not qualify.

The rule is phrased like ADR-026 and ADR-029: a concrete requirement that a reviewer can check by matching each failure in the `Tests: N passed, N skipped, N failed` line against an issue number in the PR body. It applies whether or not a repo has opted in to ADR-030, and ADR-030's untouched-file group (Rule 3 there, Rule 2 in `claude/CLAUDE.md`) now requires the same issue citation for failures in untouched files (they still don't block).

## Alternatives considered

1. **Keep "explained" and rely on judgment.** Rejected: that is the wording that let PR #355 ship four unexamined failures; an explanation has no owner and no state.
2. **Amend ADR-030 instead of a new ADR.** Rejected: ADR-030 is the opt-in, Jest-only baseline mechanism. This rule applies to every repo and every test runner, and can be reversed independently of the baseline tooling.
3. **Block every PR while any test fails.** Rejected for the reason ADR-030 gives: it punishes whoever branches next for someone else's failure. An open issue gives the failure an owner without stopping unrelated work.
4. **Build the CI `tests-baseline.json` gate now.** Deferred: the issue lists it as optional. The rule works without it, and the tooling is a separate, larger change, tracked in [dev-env#1445](https://github.com/brownm09/dev-env/issues/1445).

## Consequences

- A failure cited by an open issue stays visible in the backlog, so "pre-existing" becomes a checkable claim rather than an assertion repeated each session.
- Filing an issue costs a minute per new untracked failure; a failure already tracked costs only the citation.
- Nothing enforces this mechanically yet. Only a human reviewer checks the PR body: `/review` Step 2e checks that a `Tests:` summary line exists, not that each failure cites an issue. [dev-env#1445](https://github.com/brownm09/dev-env/issues/1445) tracks a `/review` check and a CI baseline diff (new failure blocks, a removed entry needs its issue closed, an added entry needs an open-issue link) that would make it mechanical.
  - *Update 2026-12-03:* [ADR-168](168-tests-baseline-json-gate.md) ([dev-env#1445](https://github.com/brownm09/dev-env/issues/1445)) designs that CI baseline with a prototype adopted by no repo yet, and adds `/review` Step 2e item 7, a non-blocking finding for failures with no cited open issue until it is calibrated ([dev-env#1448](https://github.com/brownm09/dev-env/issues/1448)).
- `baseline-tests diff` and the `docs/REFERENCE.md` detail for ADR-030 now print and state the issue-citation requirement for failures in untouched files, and ADR-030 carries an amendment pointing here.
