# ADR-176: /review Stops on a Competing PR Before Analysis, and the User Can Override

**Date:** 2026-12-10
**Status:** Accepted
**Closes:** [dev-env#957](https://github.com/brownm09/dev-env/issues/957)
**Tags:** review, workflow, duplicate-work, gate, gate-calibration, ask-user-question, adr-numbering, claude-behavior
**Related:** [ADR-125](125-check-open-pr-before-implementing-issue.md), [ADR-144](144-gate-calibration-pass-3-dimension.md), [ADR-028](028-all-findings-merge-gate.md)

---

## Context

A full `/review` ran on career-playbook#1169 after another merged PR had already resolved the same
issue. The PR was one merge from silently reverting that decision, and the review and its fix
round were wasted on a design that was being replaced. ADR-125 covers the implementation entry
point (check for an open PR before starting an issue); nothing covered the review entry point.
ADR numbers are also assigned by hand, and a collision only fails validation once both files are
on one ref.

## Decision

`/review` Step 2h (PR_URL mode only) runs after the pre-analysis gates and before Step 3.

1. **Stop before analysis, not annotate afterwards.** On a hit the review stops and asks.
2. **A competitor is a PR that closes the same issue**, meaning its own `closingIssuesReferences`
   includes the issue or its body has a `Closes`, `Fixes` or `Resolves` line naming it. A PR that
   only mentions the number is not one, because this repository routinely mentions issues it did
   not resolve ("filed #N", "follow-up in #N", sibling PRs of one initiative).
3. **Merged and open competitors are handled alike.** Both go through `AskUserQuestion` with
   **Stop (Recommended)** and **Review anyway**. A non-interactive session, or no answer, stops
   and posts one short PR comment saying why and how to override, so the merge gate and the next
   session can read the reason. `--no-comment` prints it instead.
4. **ADR number collisions** are checked at review time against the default branch listing and
   every other open PR's added files; a hit names the colliding file and PR.

## Alternatives rejected

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Run the full review and annotate a competitor afterwards | The review and the fix round are the waste; the findings describe a design being replaced. |
| 2 | End a merged-competitor review silently, ask only for open ones | A text-match false hit cannot be overridden and leaves no trace; the first draft did this. |
| 3 | Treat any PR that mentions the issue as a competitor | Over-matches on "filed #N" lines, wrongly stopping legitimate reviews. |
| 4 | Extend `validate.sh` for ADR collisions only | It fires once both files are on one ref, which is the late failure this avoids. |

## Gate calibration (ADR-144)

The property measured is "another PR resolves this issue". The match rule (closing keywords and
`closingIssuesReferences`) is the one GitHub itself uses to close issues, which is the provenance
of the rule. Because a hit asks and never blocks outright, a wrong hit costs one answered
question; the gate is advisory with an override. No hit-rate corpus was run; a false stop observed
in practice is recorded in this ADR and the match rule tightened.

## Consequences

- Improves: avoided wasted reviews and silent reverts; every stop is visible and overridable.
- Degrades: one extra read per candidate PR and per open PR on ADR additions, and a prompt on a
  true hit.
- A consumer outside dev-env citing the design sign-off step as Step 2h must use Step 2i; ADR-170
  and ADR-173 are updated.
