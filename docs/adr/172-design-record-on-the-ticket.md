# ADR-172: Each Issue a PR Closes Carries a Design Record

**Date:** 2026-12-07
**Status:** Accepted
**Closes:** [dev-env#1461](https://github.com/brownm09/dev-env/issues/1461)
**Tags:** design, design-record, pass-3, tradeoffs, review, acceptance-criteria, gate, claude-md
**Related:** [ADR-144](144-gate-calibration-pass-3-dimension.md), [ADR-153](153-acceptance-criteria-filing-and-verification.md), [ADR-159](159-instruction-files-hold-rules-not-stories.md), [ADR-170](170-design-sign-off-before-merge.md), [ADR-171](171-pass-3-user-experience-and-tradeoff-points.md)

---

## Context

The plan-first protocol makes every substantive plan answer Pass 3, and since
[ADR-171](171-pass-3-user-experience-and-tradeoff-points.md) it names its driving attributes and
tradeoff points. That reasoning stays in the plan file under `~/.claude/plans/`, which is
machine-local and never committed. The issue a PR closes records the problem and the acceptance
criteria but not the design. Only an ADR, when one is warranted, or scraps in a PR body survive, so
months later nobody can audit why a design was chosen, and the user signing off under
[ADR-170](170-design-sign-off-before-merge.md) sees the tradeoffs only as `/review` reconstructs
them.

The user asked on 2026-12-06 whether the factors behind each design decision are written on the
ticket, with acceptance criteria requiring them
([dev-env#1458](https://github.com/brownm09/dev-env/issues/1458)). Two issues already carried a
hand-written `## Design record` ([dev-env#1459](https://github.com/brownm09/dev-env/issues/1459),
[dev-env#1462](https://github.com/brownm09/dev-env/issues/1462)), in two different shapes.

## Decision

1. **The record lives in the issue description,** as a `## Design record` section, written after
   plan approval and amended (with an `Amended YYYY-MM-DD:` line) when the design changes. Work
   with no design decision writes `Exempt: <reason>` as the section's first line. Rule: global
   `claude/CLAUDE.md` → Git Workflow; story: `docs/REFERENCE.md` →
   [Detail: Design record](../REFERENCE.md#detail-design-record).
2. **One skeleton, in `claude/templates/design-record.md`:** driving attributes, tradeoff points,
   alternatives rejected, the Pass 3 audit, and an Artifacts line linking the ADR, mockups, research
   and experiment pre-registration, or `none`. Its labels accept both shapes already in use (bold
   labels or `###` headings; "Forms compared" for alternatives).
3. **Acceptance criteria require it.** `claude/templates/acceptance-evidence.md` §4 gains an example
   row: the issue has a complete record, checked by the presence script.
4. **Three layers check it.** *Presence:* `claude/scripts/design-record-check.py` reads the section
   and its five labels and prints `complete`, `incomplete`, `empty`, `exempt` or `none`.
   *Consistency:* `/review` Step 2g item 7 runs that script on each linked issue and reads the
   record against the diff, reporting a missing record and design drift as non-blocking findings;
   Step 8's Design decisions section is built from the record. *Judgement:* the user's sign-off
   (ADR-170).
5. **The presence check is advisory.** It reports and never blocks, until a corpus of records
   written under this rule exists to calibrate a blocking version against (ADR-144).

## Alternatives considered

1. **Commit the plan files.** Rejected: a plan holds scratch reasoning and one machine's paths, and
   sits apart from the issue where the problem and criteria already are.
2. **The PR body.** Rejected: a PR can be closed and replaced, the design exists before any code,
   and the issue outlives any one PR. The PR body still links the issue.
3. **An ADR for every change.** Rejected: too heavy for most changes. The ADR-warrant rule is
   unchanged, and the record's Artifacts line links an ADR when there is one.
4. **A blocking hook at `gh pr create` or `gh pr merge`.** Rejected: uncalibrated (ADR-144), and
   each wired hook costs a process start on every shell call
   ([dev-env#851](https://github.com/brownm09/dev-env/issues/851)). `/review` already reads every
   linked issue and its findings must be disposed of before merge (ADR-028), so a finding there is
   enough.
5. **`/review` judges presence by reading.** Rejected: a parser gives a repeatable, testable result
   where no judgement is needed; the model's judgement is kept for drift.
6. **Require all five parts with no exemption.** Rejected: a typo fix or a tracking issue has no
   design to record, and forcing one would teach sessions to fill the form by rote.

## Consequences

- Every implementation issue gains a section copied from its plan: a few minutes per issue.
- The check sees structure only. A label with nothing useful under it, or a skeleton pasted with its
  placeholders unfilled, reads `complete`; `/review` and the sign-off judge the content.
- Calibration on 2026-12-07: of the last 100 closed dev-env issues, 98 read `none` (none was written
  under the rule) and the two pre-rule records read `incomplete` for labels they really lack
  (#1459: Pass 3 and Artifacts; #1462: Artifacts). Fixtures for both kinds are in
  `claude/scripts/tests/test_design_record_check.py`, including a parity test that the template's
  skeleton reads `complete`.
- To fit the rule under `claude/CLAUDE.md`'s size ceiling, the closing paragraph of *Back up before
  you mutate* moved to `docs/REFERENCE.md` →
  [Detail: Backup and restore](../REFERENCE.md#detail-backup-and-restore) (ADR-159). The file is at
  95,754 of its 95,800 bytes, so the next rule added needs another trim first.
- Switchyard's parser of the acceptance-evidence table is unaffected: §4 is filing guidance, not
  the table format.

## References

- Issue: [dev-env#1461](https://github.com/brownm09/dev-env/issues/1461), part of
  [dev-env#1458](https://github.com/brownm09/dev-env/issues/1458); its own design record is on the
  issue.
- Kazman, Klein and Clements, *ATAM: Method for Architecture Evaluation*, CMU/SEI-2000-TR-004
  (the utility tree and tradeoff points the record's labels follow, via ADR-171):
  https://www.sei.cmu.edu/library/atam-method-for-architecture-evaluation/
- Nygard, M., "Documenting Architecture Decisions" (2011), the ADR form this repo uses:
  https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions (not loaded this
  session).
