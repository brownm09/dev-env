# ADR-177: hook-tests Also Runs on Main, Reports a Red Main as One Issue, and Gates PRs as a Required Check

**Date:** 2026-12-10
**Status:** Accepted
**Closes:** [dev-env#1509](https://github.com/brownm09/dev-env/issues/1509)
**Tags:** ci, github-actions, testing, gate, merge, branch-protection
**Related:** [ADR-036](036-lockfile-drift-prevention.md), [ADR-103](103-shared-hookout-emitter.md), [ADR-144](144-gate-calibration-pass-3-dimension.md)

---

## Context

`.github/workflows/hook-tests.yml` ran only on `pull_request`. A PR's run tests the merge of its
branch with the `main` it last saw. On 2026-12-07, #1499 reworded two lines of `/signoff` and #1497
added a test pinning those lines; each passed alone, and after both merged `main` failed
`test_signoff_queue.py` (#1502). Nothing reported it until the next unrelated PR went red, and #1507
then merged with that red check, because `main` required no check.

Measured on 2026-12-10: the suite takes a median 6.85 minutes; 2.5 PRs merge per day; 22 of 80
merges (27.5%) happened after `main` had moved since the PR's last run; 687 runs show no commit that
both passed and failed.

## Decision

1. `hook-tests.yml` also runs on `push` to `main`. Push runs group by commit and are never
   cancelled, so every merge keeps its own result.
2. A `main-red-notify` job runs after each push run's two test jobs (`suite` and `cloud`) and calls
   `claude/scripts/main-red-notify.py`; `main` counts as red unless both jobs passed. A red run
   opens one issue (or comments on the open one) naming the merge commit, its PR and whether its
   parent's test jobs passed. Push runs finish in any order, and the job's concurrency group can
   drop a pending notify job, so every run settles the issue to the state of the tip of `main`:
   open while the tip's tests failed, closed once they passed. Its own result only names the merge
   to blame, or decides while the tip's tests are still running (the tip's notify job is then still
   to come, because a notify job queues only once its tests finish). Commit
   results come from the test jobs alone, so a failed notifier never makes a commit look red. The
   job runs one at a time (its own concurrency group) and closes any duplicate issue a race left.
   The issue mentions the repo owner, so a red `main` reaches a person about one CI run after the
   merge. The job holds `issues: write` and `actions: read` only, and runs merged code only.
3. The PR check `Hook & script test suite (windows)` is a required status check on `main` with
   `strict: false`: a red PR cannot merge without `--admin`, but a green PR need not be up to date.
   Once `main` is red, every PR's merge-ref run is red too, so merging stops until a fix lands.
   Applied on 2026-12-10 with `gh api -X PUT repos/brownm09/dev-env/branches/main/protection --input
   <file>`, the file repeating every existing protection setting and adding
   `"required_status_checks": {"strict": false, "contexts": ["Hook & script test suite (windows)"]}`
   (the `PATCH .../required_status_checks` endpoint answers 404 while no check is required yet); a
   read-back showed that the only setting changed. The context is the job's display name, so the workflow comments that name as one
   to rename only together with this setting.

## Alternatives rejected

- **Push run alone, as the issue's option 1 described it.** A red run on a commit page nobody
  watches; #1502 was found by an unrelated PR anyway.
- **Strict (up-to-date) required check.** 27.5% of merges would need an update and a full re-run,
  cascading when sessions merge in parallel, to catch about one failure a month.
- **A local pre-merge hook refusing a PR whose green run predates `origin/main`.** The same re-run
  cost, and a re-run of a `pull_request` workflow reuses the original merge ref, so it needs a push
  to the branch. It also misses merges from Switchyard and the web UI. Running only the affected
  tests locally would have missed #1502, whose failing test #1499 did not touch.
- **GitHub merge queue.** Merge queues are available for repositories owned by organizations, and
  dev-env is owned by a personal account
  ([GitHub documentation: managing a merge queue](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue)).

## Consequences

- A bad combination still lands on `main` and stays red for about 7 minutes before it is reported.
  The required check keeps other PRs from merging on top of it.
- One more Windows run per merge, about 17 minutes a day at the measured rate; dev-env is public, so
  standard-runner minutes are free
  ([GitHub documentation: billing for GitHub Actions](https://docs.github.com/en/billing/managing-billing-for-your-products/managing-billing-for-github-actions/about-billing-for-github-actions)).
- The lockfile gate's reason for scoping to `pull_request` ([ADR-036](036-lockfile-drift-prevention.md))
  was an upstream publish reddening `main` with no change of ours. This suite installs no floating
  dependency, so it does not apply here.

## Gate calibration

The required check measures "the suite passes on the PR's merge ref". Known-good stability: no
commit flipped between pass and fail in 687 runs. Known-bad: #1507 at `e9fae3e`, red, merged. It has
no threshold constant. The `Cloud bootstrap tests (linux)` job landed in #1475 just before this
decision, with too few runs to show the same stability, so it reports to the notify job but is not
yet a required check; making it one is a follow-up once it has a run history. The notify job is a reporter, not a gate; its one extraction (the PR number
from the commit title) falls back to "PR unknown".

## Rollback

Revert the workflow change. Remove the required check with
`gh api -X DELETE repos/brownm09/dev-env/branches/main/protection/required_status_checks`.
