# ADR-150: Context Growth as a Journal-Stub Trigger, Measured from the First Turn

**Date:** 2026-10-30
**Status:** Accepted
**Tags:** journal, stubs, update-trigger, hooks, UserPromptSubmit, turn-count-hook, context-size, compaction, crash-recovery, advisory, fail-open, hook-config, claude-facing, token-efficiency, adr-062, adr-100, adr-129

---

## Context

Journal stubs are written at fixed events: a PR opened, a push to an open PR, a merge, a
report, a strategic decision ([ADR-062](062-journal-report-analysis-trigger.md),
[ADR-100](100-stop-journal-stub-checkpoint-hook.md)). A long session that works between those
events leaves its stub out of date. On 2026-10-29/30 a win11-init-tools session spent hours on
freeze diagnosis and machine configuration after its PR merged. It passed 400k tokens before
anyone updated the stub, and the Claude desktop app restarted in the middle of it. The stub was
written only because the user asked
([dev-env#1160](https://github.com/brownm09/dev-env/issues/1160)).

`turn-count-hook.py`, a UserPromptSubmit hook, already reads the transcript on every prompt to
print its `[session-size]` warning. That makes context size the cheapest available measure of
how much unrecorded work a session has accumulated.

**Measurement, 190 main-session transcripts, last 30 days on this machine:**

| # | Quantity | p10 | p25 | p50 | p75 | p90 |
|---|---|---|---|---|---|---|
| 1 | Context on the session's first assistant turn | 130,852 | — | 173,370 | — | 184,799 |
| 2 | Peak context | — | — | 402,674 | 676,080 | 963,291 |
| 3 | Growth from first turn to peak | — | 127,182 | 234,345 | 508,795 | 786,355 |
| 4 | Cumulative growth, the shipped measure (Decision 2; 191 transcripts, re-run during review) | — | 132,945 | 252,743 | 534,504 | 1,372,659 |

62 of the 190 sessions compacted at least once. Row 4 is larger than row 3 at the top because a
compacted session's cumulative growth keeps counting past its peak. The maximum was 2,483,616.

Row 1 is the finding that shapes the design. Before any work happens, the loaded instructions
already put a session at roughly 130k–185k tokens. A threshold on *absolute* context, such as
the issue's example "first crossing of 150k", fires on the first prompt of 189 of the 190
sessions. It would measure the size of `CLAUDE.md`, not the work done.

## Decision

1. **Extend `turn-count-hook.py`; add no new hook.** On this machine, starting a Python
   interpreter dominates hook latency (0.5–4.3 s per start under Defender + Acronis, measured on
   [dev-env#851](https://github.com/brownm09/dev-env/issues/851)). The hook already scans the
   transcript once per prompt. That one pass now returns both the current context, which feeds
   `[session-size]`, and the growth figure below. There is no extra process and no second full
   scan. The stub path is looked up only when a band fires, with a reverse read that stops at the
   newest stub write (it walks the whole file only when the session has written none). When the
   #851 UserPromptSubmit dispatcher lands, this logic moves with the rest of the hook.
2. **Measure cumulative growth since the first turn.** Growth is the sum of every increase in
   context between consecutive main-thread assistant turns. A compaction's drop is never
   subtracted, so work done after a compaction keeps counting toward the next band, and a
   re-climb past an absolute size cannot re-fire a band. Sidechain (subagent) records are
   skipped, because their smaller context would read as a drop followed by a spurious rise. This
   also makes `[session-size]` read the main thread's context rather than a subagent's.
   Zero-usage records are skipped too. Claude Code writes synthetic assistant turns ("No response
   requested.", a usage-limit notice, an API error) with every usage field 0, and counting one
   would add the whole context back as growth. The `/review` of PR #1164 found such records in
   38 of 192 local transcripts, adding 179 spurious bands.
3. **Bands: the first at 150k tokens of growth, then every further 100k.** These are the
   numbers the issue proposed, now applied to growth. Measured with the shipped formula (row 4),
   137 of 191 sessions would have been nudged at least once, 757 nudges in total (4.0 per session
   on average). The most was 24, in the session with 2.48M of cumulative growth. The rate is fixed
   per unit of work, one nudge per 100k tokens of real context growth, so the count tracks how
   much a session did. A first draft of this ADR quoted 462 nudges and a maximum of 8, computed
   from row 3; `/review` caught that row 3 is the "last minus first" measure rejected below. A
   150k step would give 532 nudges with a maximum of 16, at the cost of up to 150k of
   unrecorded work. The incident session would have been nudged by about 320k
   absolute and again by about 420k. Projects can override both values with
   `journal_stub_context_first_tokens` and `journal_stub_context_step_tokens` in
   `.claude/hook-config.json`. A non-positive or non-integer value falls back to that key's
   default.
4. **Each band fires once.** The highest band already nudged is stored in
   `~/.claude/scratch/ctx-stub-<session_id>.txt`. Growth that jumps several bands in one turn
   produces one nudge. A missing or unsafe session id never fires, so sessions without an id
   cannot share one state file and suppress each other's nudges.
5. **The nudge is advisory, fails open, and follows ADR-129.** It goes to stdout with exit 0,
   which UserPromptSubmit injects as context. It names the stub the session last wrote with
   Write/Edit, to be updated in place with the Edit tool. If there is none, it says to create one
   with the Write tool, per the Stub file workflow. It says never to write a stub through a shell
   heredoc, echo or redirect ([ADR-129](129-journal-shell-write-guard.md)), and to commit with an
   explicit pathspec. When the stub is already current, no edit is needed. The text is ASCII.
6. **Rule home.** `claude/CLAUDE.md` → Engineering Journal → Update triggers lists this as a
   trigger next to the event triggers.

## Consequences

- A long non-PR stretch now costs at most about one band of unrecorded work, instead of an
  unbounded amount, when a crash, compaction or app restart cuts it off.
- Sessions that hit a PR or merge trigger soon after a band will sometimes get a redundant
  nudge. The nudge says no edit is needed in that case, and a nudge that costs a glance is
  cheaper than lost work.
- Each nudge that leads to an edit costs a stub Edit, a commit and a push. That is about 25
  nudges per day across all sessions (757 in 30 days), each standing for 100k tokens of work, so
  the cost of a nudge is small next to the context it protects. If it proves noisy, the
  hook-config keys tune it without a code change.
- The stub lookup sees only Write/Edit calls. A stub written by a shell command is not found and
  the nudge says to create one. ADR-129 already blocks shell writes to stubs, so this misses
  nothing written under the current rules.
- If the shared `CLAUDE.md` content grows, the baseline grows with it, and growth-relative bands
  are unaffected. Absolute bands would have drifted.

## Alternatives Considered

- **Absolute context thresholds (the issue's example).** Rejected: row 1 of the measurement shows
  they fire on the first prompt of nearly every session, and they would drift as the loaded
  instructions grow.
- **Growth as last turn minus first turn.** Simpler, but a compaction drops context back to about
  the baseline, so a compacted session would never reach its next band again. The incident shape,
  hours of work in one long session, includes exactly those sessions (62 of 190 compacted).
  Cumulative growth costs two extra lines in the same pass.
- **A sibling UserPromptSubmit hook.** Rejected: one more Python start per prompt on a machine
  where that start is the dominant latency (#851), plus a second full transcript scan.
- **A Stop hook.** Rejected: Stop fires at the end of every turn, including mid-task turns, and a
  Stop hook that wants Claude to see its message has to block (exit 2,
  [ADR-091](091-journal-stop-check-archive-reminder-blocking.md)). UserPromptSubmit already reads
  the transcript and delivers an exit-0 stdout advisory.
- **Suppressing the nudge when a stub was written recently.** Deferred: the nudge text already
  tells Claude to skip a current stub. Adding the check means correlating record positions with
  band crossings, which is more code than a redundant nudge costs.

## References

- [dev-env#1160](https://github.com/brownm09/dev-env/issues/1160) — the issue.
- [dev-env#851](https://github.com/brownm09/dev-env/issues/851) — hook dispatcher, and the
  interpreter-start measurement.
- [Claude Code hooks reference](https://code.claude.com/docs/en/hooks) — the UserPromptSubmit
  `transcript_path` payload field, and exit-0 stdout added as context.
- [ADR-062](062-journal-report-analysis-trigger.md), [ADR-100](100-stop-journal-stub-checkpoint-hook.md),
  [ADR-129](129-journal-shell-write-guard.md).

## Amendment 1 (2026-11-06) — the size warning also keys on growth

**Context.** The Context section above found that an absolute threshold measures the size of the
loaded instructions, not the work done. `[session-size]` still used one: 40k of context, then every
20k. It warned in every session, so it said nothing about a session that had really grown
([dev-env#1217](https://github.com/brownm09/dev-env/issues/1217), part of
[#1213](https://github.com/brownm09/dev-env/issues/1213)).

**Decision.** `[session-size]` now fires on the cumulative growth figure Decision 2 defines: first at
150k tokens of growth, then every further 100k. The warning states both the growth and the current
size. Its text is ASCII now, replacing two em dashes that a cp1252 pipe garbled, and the
`[prompt-count]` message on the same `print` gets the same fix.

**Measurement.** A replay of the warning at each real user prompt, over the 282 transcripts with a
prompt after an assistant turn, out of the 329 top-level `~/.claude/projects/*/*.jsonl` files modified
in the 14 days before the run on 2026-11-06 (3,505 prompts, all projects on this machine). A later run
sees a different set of files, so the counts won't reproduce exactly; a reviewer's replay over 150
sessions gave the same ordering. The script and its output are in the
[replay report](https://github.com/brownm09/engineering-journal/blob/main/sessions/dev-env/reports/2026-11-07-context-nudge-replay.md).

| # | Candidate | Warnings | Sessions warned (of 282) | Most in one session | Share of prompts warned |
|---|---|---|---|---|---|
| 1 | Absolute 40k, then every 20k (before this change) | 1,018 | 282 | 25 | 29.0% |
| 2 | Growth 40k, then every 20k | 1,496 | 277 | 50 | 42.7% |
| 3 | Growth 60k, then every 30k | 1,261 | 273 | 38 | 36.0% |
| 4 | Growth 100k, then every 50k | 954 | 253 | 27 | 27.2% |
| 5 | Growth 150k, then every 100k (chosen) | 608 | 215 | 16 | 17.3% |

Row 2 is why the numbers changed along with the measure. Cumulative growth keeps rising past a
compaction, while an absolute level stops at the session's peak, so keeping 40k and 20k on growth
would have warned about half as often again as before.

**Where the constants come from.** Row 5 reuses the journal bands from Decision 3. It is the only row
here that clearly fires less than today, and with auto-compaction at 400k
([ADR-156](156-compact-early-and-default-subagents-to-sonnet.md)) a session starting near 137k gets a
warning at about 290k and 390k, before its first compaction. This is a judgment read off a frequency
replay. There is no labelled corpus of sessions that should or shouldn't be warned, so the threshold
is uncalibrated in the sense of the Gate calibration dimension
([ADR-144](144-gate-calibration-pass-3-dimension.md)). It may report and may not block, and it only
ever reports: exit 0 on stdout. The constants aren't configurable, because nothing has asked for that.

**Consequences.**

- `[session-size]` and `[journal-stub]` often print on the same prompt, since their defaults match.
  They ask for different things, a `/clear` or `/compact` decision and a stub update, so they stay
  separate messages.
- A warning still fires after a compaction when growth reaches the next threshold, though the current
  size has dropped. The text gives what the session has added and what its last turn carried, so the
  reader can tell. With no turn yet since the compaction, that last figure is the pre-compaction size
  and the advice to `/compact` comes just after one: 6 of 286 growth warnings in a reviewer's replay.
  The wording stays true in that case, so the hook doesn't track compactions for it.
- An in-flight session's `ctx-warn-<session_id>.txt` holds an absolute level from before this change.
  It reads as a growth level, so that session stays quiet until its growth reaches the stored number
  plus 100k. A stored 380k means quiet until 480k, and a stored 40k fires at 140k, below the first
  threshold. The cost is a missed or slightly early advisory in a session already running, so the state
  file keeps its name.

**Alternatives considered.**

- **Growth with the old 40k and 20k.** Rejected: row 2 fires more than today.
- **Growth with 100k and 50k.** Rejected: row 4 barely moves the share of prompts warned, 27.2% against
  29.0%.
- **Last turn minus first turn.** A compaction would silence the warning until the session climbed back
  to its old peak, and it would be a second growth figure for the same pass to compute. Rejected for
  the reasons Decision 2 gives.

## Amendment 2 (2026-12-11) — a compaction's re-appended records are counted once

**Context.** `/compact` can re-append earlier records to the end of the transcript, with their
original uuids and timestamps, just before its `compact_boundary` record; the summary that follows the
boundary has a new uuid. The forward pass in Decision 2 read the re-appended copies as more turns, so
the current size became the size the compaction replaced, and each rise inside the copied block was
added to growth a second time
([dev-env#1566](https://github.com/brownm09/dev-env/issues/1566); the same mechanism broke
`idle-refresher.py` in [dev-env#1125](https://github.com/brownm09/dev-env/issues/1125), see
[ADR-095](095-session-boundary-summaries-and-idle-refresher.md) Amendment 2).

**Decision.** The pass skips a record whose uuid it has already seen. The original turns come first in
the file, so the copies are the ones dropped and the order of the real turns is unchanged. A record
without a uuid is counted as before.

**Measurement.** A replay over the 1,455 top-level `~/.claude/projects/*/*.jsonl` transcripts on this
machine with at least one assistant turn, on 2026-12-11. The 1,074 with no compaction give identical
figures, and none of them repeats a uuid. Of the 381 with a compaction, 9 have re-appended assistant
records and change: growth falls in all 9 (by 183,666 to 831,310 tokens) and the current size in 1, the
transcript #1566 was filed from, whose last records were the copied block (927,886 to 262,631).

**Alternatives considered.**

- **Drop the records between the last uuid-repeat run and the `compact_boundary`.** Rejected: it
  depends on the copies sitting right before the boundary, which a later Claude Code may not keep, and
  a uuid is what identifies the record either way.
- **Skip a record whose timestamp is earlier than the newest seen.** Rejected: resumed and copied
  transcripts already carry out-of-order timestamps (ADR-095 Amendment 2's calibration found such
  records), so it would drop real turns.
