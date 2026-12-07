# ADR-171: Pass 3 Covers User Experience and the Missing Design Principles, and Names Its Tradeoff Points

**Date:** 2026-12-07
**Status:** Accepted
**Closes:** [dev-env#1460](https://github.com/brownm09/dev-env/issues/1460)
**Tags:** pass-3, design, ux, accessibility, architecture, tradeoffs, plan-first, claude-md
**Related:** [ADR-144](144-gate-calibration-pass-3-dimension.md), [ADR-149](149-scope-of-a-change-rules.md), [ADR-159](159-instruction-files-hold-rules-not-stories.md), [ADR-170](170-design-sign-off-before-merge.md)

---

## Context

Pass 3 of the plan-first protocol in the global `claude/CLAUDE.md` asked eight risk dimensions:
testing, observability, security, resilience, performance, data integrity, experimental validity and
gate calibration. Each was judged on its own. The only rule about the people who meet a change was a
sentence after the list saying accessibility is audited when a change touches UI.

On 2026-12-06 the user asked whether UI/UX and the other first principles of design are considered
by default, and how the engineer signing off can understand them and how they interact
([dev-env#1458](https://github.com/brownm09/dev-env/issues/1458)). A gap analysis against
established sources found seven missing pieces: usability (ISO 9241-11 and 9241-110, Nielsen,
Raskin), modularity (Parnas 1972), compatibility and the consumers of an interface (ISO/IEC
25010:2023), whether a decision can be undone (Bezos's 2015 shareholder letter), running cost (AWS
Well-Architected), portability (ISO/IEC 25010:2023 *flexibility*), and the tradeoffs *between*
attributes (the SEI's ATAM). Security had no named design principles (Saltzer and Schroeder).

Most of dev-env's interface is not a screen. It is hook messages, CLI output, prompts and workflow
steps, read by the user and by sessions. So "user experience" has to cover a session reading a
blocking hook's stderr as much as a person using a web page.

[ADR-170](170-design-sign-off-before-merge.md) already has the user sign off on design and UI/UX
PRs, with a readout that leads with the design decisions and their tradeoffs. This ADR supplies the
principles those decisions are judged against, at plan time.

## Decision

1. **A User experience dimension (9).** Its factors: context of use, effectiveness and efficiency,
   intuitiveness defined as familiarity (which convention the change reuses or breaks, after
   Raskin's "Intuitive Equals Familiar"), learnability, feedback and control, errors, clarity, and
   accessibility (WCAG 2.2) when the change touches UI. The standalone Accessibility sentence is
   folded into it.
2. **Five more dimensions (10-14):** modularity, compatibility and contracts, decision
   reversibility, cost, and portability, each a line in `claude/CLAUDE.md`.
3. **Driving attributes and tradeoff points.** The plan names the 2-3 attributes the change is
   mainly about and answers those in depth; every other dimension gets one line or `N/A`. For each
   tradeoff point (ATAM: a property that is a sensitivity point for more than one attribute) it
   states what improves, what degrades, and why that's acceptable. This is ATAM's utility tree
   reduced to a sentence: prioritize, then analyze the high-priority attributes.
4. **The detail lives in `docs/REFERENCE.md` →
   [Detail: Design principles](../REFERENCE.md#detail-design-principles):** the factor table with a
   source per factor, the gap table, Saltzer and Schroeder's eight security principles for dimension
   3, recurring tension examples, and a sources table saying what was read for each. For ISO
   9241-11 and 9241-110 only the catalogue abstracts could be read (the preview needs its terms of
   use accepted), so their definitions were marked unverified and nothing quoted them (since read:
   see Consequences); ISO/IEC
   25010:2023's characteristic names come from a named secondary source, and ISO's abstract
   confirms there are nine.

Nothing checks these answers mechanically. They are judgements written at plan time. Writing them
onto the ticket, and a presence check for that record, are
[dev-env#1461](https://github.com/brownm09/dev-env/issues/1461).

## Alternatives considered

1. **Fourteen equal-weight dimensions, each answered in full.** Rejected: the audit would become a
   form filled in by rote, and the attributes that matter would get no more attention than the ones
   that don't. ATAM's prioritization is the established answer.
2. **One "Design quality" dimension listing all the principles.** Rejected: a single line naming
   seven principles invites one answer for all of them, and the tradeoffs between them would stay
   unnamed.
3. **Put the principles only in `/review`.** Rejected: by review time the design is built. Pass 3
   runs at plan time, when changing the design is cheap.
4. **Separate dimensions for sustainability and safety.** Rejected: sustainability has no material
   footprint here, and destructive actions are already covered by *Back up before you mutate* and the
   Data integrity dimension.
5. **A dimension for simplicity.** Rejected as redundant: *Scope of a change*
   ([ADR-149](149-scope-of-a-change-rules.md)) already holds it. The gap table cites Brooks for it.
6. **Quote ISO 9241-110's interaction principles from memory.** Rejected: the standard could not be
   loaded, and an unverified quotation in an instruction file reads as fact.

## Consequences

- Every plan in every repo now answers fourteen dimensions, most in one line. The driving-attributes
  line keeps the depth where the change is.
- `claude/CLAUDE.md` grew by about 1,300 bytes, to 95,575 of its 95,800 ceiling
  (`test_claude_md_size.py`, [ADR-159](159-instruction-files-hold-rules-not-stories.md)). The next
  rule added there will need a trim first.
- The tradeoff answers feed `/review`'s Design decisions section and `/signoff`'s readout
  ([ADR-170](170-design-sign-off-before-merge.md)), so the user sees the same tradeoffs the plan
  named.
- The ISO 9241-11 and 9241-110 entries were verified on 2026-12-07 in ISO's preview, once the user
  agreed to its terms of use ([dev-env#1471](https://github.com/brownm09/dev-env/issues/1471)).
  Factors 1 and 2 now follow ISO 9241-11's definitions of context of use, effectiveness and
  efficiency, and factors 2 to 6 cite the ISO 9241-110 principle whose name matches. The preview
  gives those principles' names but not the clauses defining them, so the match is by name; the
  sources table says so.

## References

- Issue: [dev-env#1460](https://github.com/brownm09/dev-env/issues/1460), part of
  [dev-env#1458](https://github.com/brownm09/dev-env/issues/1458)
- Every source, with what was read: `docs/REFERENCE.md` →
  [Detail: Design principles](../REFERENCE.md#detail-design-principles), Sources table
- Kazman, Klein and Clements, *ATAM: Method for Architecture Evaluation*, CMU/SEI-2000-TR-004:
  https://www.sei.cmu.edu/library/atam-method-for-architecture-evaluation/
- Raskin, "Intuitive Equals Familiar", Communications of the ACM 37(9), 1994:
  https://asktog.com/papers/raskinintuit.html
- W3C, WCAG 2.2: https://www.w3.org/TR/WCAG22/
