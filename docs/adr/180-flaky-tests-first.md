# ADR-180: Flaky Tests Are Fixed Ahead of Feature Work, with a Daily Check That Shares the Card-Queue Claim

**Date:** 2026-12-14
**Status:** Accepted
**Closes:** [dev-env#1678](https://github.com/brownm09/dev-env/issues/1678)
**Tags:** testing, flaky-tests, routines, scheduled-tasks, queue, coordination, claude-md
**Related:** [ADR-030](030-baseline-test-failure-policy.md), [ADR-167](167-test-failures-tracked-by-open-issue.md), [ADR-178](178-two-machine-operation.md), [ADR-179](179-workstream-manager-skill.md), [dev-env#1672](https://github.com/brownm09/dev-env/issues/1672)

---

## Context

ADR-167 requires every failing test in a PR to have a fix or an open tracking issue. That made flaky tests visible, but it didn't get them fixed. On 2026-12-14, lifting-logbook had 15 open flaky-test issues, some dating from July. Every session that hit one cited its issue and moved on. One of them, a LiftCombobox timeout ([lifting-logbook#2171](https://github.com/merickvaughn/lifting-logbook/issues/2171)), dropped at least three PRs from the merge queue before a session was told to fix it. Fixes happened only when the owner asked for them. The owner asked for a standing rule and a daily check.

Three runners already take work from a coordinator's card queue file: the coordinator session itself, the `overnight-card-queue` scheduled task ([dev-env#1672](https://github.com/brownm09/dev-env/issues/1672)) and now this check. The overnight task marks a row as taken with a Started cell reading `overnight in progress, <time>`, and only ever picks a row whose cell is exactly `no`.

## Decision

1. **Rule** (`claude/CLAUDE.md` → Pre-existing test failure policy, *Flaky tests come first*):
   - A flaky test is fixed ahead of feature work.
   - A session that hits a flake finds or files its issue, labelled `flaky-test`, and reports it upward.
   - A coordinator puts its descendants' flaky-test issues and cards at the front of its queue, and starts them before any feature card.
2. **Claim protocol.** Every runner of a card queue uses the same Started cell:
   - a row is free only when the cell is exactly `no`;
   - a runner claims a row by writing `<runner> in progress, <YYYY-MM-DD HH:MM>` and then re-reading the file to confirm the claim;
   - the outcome goes into the same cell.

   No new state is added, and the existing overnight task already complies.
3. **Daily routine `flaky-test-check`** (07:30, routine host):
   - lists each repo's open flaky-test issues and the previous day's failed `merge_group` runs;
   - appends each unclaimed flaky issue to the repo's queue as a `Flaky:` row;
   - works at most one flaky row to a reviewed PR.

   It never merges. A repo with no coordinator queue gets a queue file of its own under `~/.claude/routine-findings/flaky-test-check/`.
4. **Matching.** The routine treats an issue as a candidate when it carries the `flaky-test` label, or when its title has both a test word and a flake signal. It confirms each title-only candidate by reading the issue. The title rule was calibrated on 2026-12-14 against 769 open issues in four repos. It found 14 of the 15 flaky issues the lifting-logbook coordinator had collected by hand. The one it missed, #2351, is a tooling request, not a flake. Of its 22 matches, 19 were real flakes and 3 were not. Failed merge-queue runs are **report-only**, because nothing yet decides calibratedly from a log whether a failure is a flake.

## Alternatives considered

1. **A PR gate that blocks while flaky-test issues are open.** Rejected. It would block unrelated work, and no known-good and known-bad corpus exists to calibrate a rejection threshold.
2. **Match on the `flaky-test` label alone.** Rejected for now. No repo carried the label on 2026-12-14, so it would have found none of the 15 known flaky issues. The label is the forward path; the title rule covers older issues.
3. **A separate flaky-test queue with its own claim format.** Rejected. The overnight task and a coordinator could then both start the same issue: the double start this decision exists to prevent.
4. **Have the routine start a session for each fix.** Not possible. The desktop app refuses `start_session` on a turn that no user started, and a scheduled run is such a turn (dev-env#1672). The run does one fix itself instead, as the overnight task does.
5. **File issues automatically from failed merge-queue runs.** Deferred. Classifying a run as flaky is uncalibrated, and an uncalibrated check may report but not act (ADR-144).

## Consequences

- Flaky-test issues get worked on every day, at a cost of one routine run and at most one fix, on the subscription. Coordinators carry the rest.
- `overnight-card-queue` still picks the lowest-numbered free row, so it doesn't yet put flaky rows first. Adopting that belongs to dev-env#1672; this ADR asked for it there.
- Registering the live scheduled task is a post-merge step. The live copy reads this routine from `origin/main` at run time (dev-env#344).
- A crashed run leaves its claim cell `in progress`. The next run reports any claim older than 24 hours as stale and never reclaims it.

## Amendment 1 (2026-12-31): a row is in progress only while its issue is still open

**Closes:** [dev-env#1842](https://github.com/brownm09/dev-env/issues/1842)

The routine skips its fix when two or more rows are in progress. It decided that from the words `in progress` in the Started cell, but the runners sharing the lifting-logbook queue append their outcome after the claim text and leave the claim in place. On 2026-12-31, 17 rows matched and all 17 were finished, so the routine could never fix anything and reported finished work as stale.

**Decision.** For the busy check, the check for the routine's own claim and the stale report, a row is in progress when its Started cell contains `in progress` and the issue its Card is about is still open. A Card about several issues counts while any of them is open, and a row whose issue can't be identified or read still counts. The limit of two rows and the claim protocol are unchanged.

**Calibration (2026-12-31, live queues).** Of the 17 finished rows, the new rule counts 0. Of the 16 rows that record a claim time, all 16 had an open issue at that time, so each would have counted when it was claimed.

**Rejected:**

1. **Read the end of the cell for `merged` or `done`.** Notes are free text: one finished row ends "no new fix started".
2. **Rewrite the finished cells.** The protocol forbids changing another runner's cell, and new ones appear daily.
3. **Ignore claims older than 24 hours.** Work finished within a day would still block, and a long fix would stop counting.

**Consequence.** A fix that merges without closing its issue keeps counting until the issue closes. It is reported as stale after 24 hours.
