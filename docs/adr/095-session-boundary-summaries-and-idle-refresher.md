# ADR-095 — Session-Boundary Summaries and Idle Refresher

**Date:** 2026-07-09
**Status:** Accepted
**Closes:** part of [dev-env#652](https://github.com/brownm09/dev-env/issues/652) (via [#653](https://github.com/brownm09/dev-env/issues/653))
**Tags:** workflow, session-boundary, summaries, idle-refresher, hooks, UserPromptSubmit, claude-facing, context, token-efficiency, prompt-cache, adr-027, adr-046, adr-094
**Related:** [ADR-027](027-userpromptsubmit-blocking-hook-conventions.md), [ADR-046](046-post-merge-followup-tiles.md), [ADR-094](094-tile-tables-and-issue-per-tile.md)

---

## Context

A session boundary — finishing a task, pausing for input, or the user returning after time away — is where the user most needs orientation, and where the agent is most prone to drop it. Two gaps:

1. A stop often ends with the work done but no crisp recap of what changed, what (if anything) is being asked of the user, and what is left. The user has to reconstruct it from the preceding tool calls and prose.
2. When the user steps away and returns an hour later, they have lost the thread and want a refresher — but the agent resumes mid-stream as if no time had passed.

The user asked for both: a summary at every (substantive) stop, and a refresher when returning after a long idle gap ("at which point I will need a refresher").

## Decision

Two behavioral rules in global `claude/CLAUDE.md` (new **Session Summaries & Tile Tracking** section), scoped globally:

1. **Substantive-stop summary.** At each stop that follows real work or leaves something for the user, close with three parts: **Completed**, **Context / ask** (what's being asked now, if anything — each with its exact path/URL per *User-Actionable References*), and **Remaining** (outstanding to-dos; the genuine out-of-scope follow-ups among them are tiled per *Capture follow-ups as tiles* — deduplicated against tiles/issues already created this session, so a multi-stop session doesn't re-file the same follow-up — while immediate next steps are merely listed). **Skip on trivial exchanges** — a greeting, a one-line acknowledgment, a single clarifying question.
2. **Idle refresher.** On the user's return after an idle gap exceeding a threshold (default 60 min), lead the reply with a brief refresher — what we were working on, current state, pending to-dos/tiles — before addressing the new prompt. This is **hook-driven**: the agent cannot observe elapsed idle time, so a `UserPromptSubmit` hook (`idle-refresher.py`, filed as [#655](https://github.com/brownm09/dev-env/issues/655)) measures the gap from the transcript and injects the cue via `additionalContext`. Threshold is per-project–overridable (`idle_refresher_minutes` in `.claude/hook-config.json`).

## Rationale

- **Why substantive-only.** A summary on a greeting or one-line ack is noise; the carve-out mirrors the session-mode preamble's "skip trivial prompts" judgment ([ADR-027](027-userpromptsubmit-blocking-hook-conventions.md)).
- **Why a hook for the refresher.** Idle time is not observable to the model — only the harness/transcript knows the wall-clock gap. A `UserPromptSubmit` hook is the same injection mechanism `session-mode-prompt.py` uses (`additionalContext`, exit 0). A *truly proactive* push would need a scheduled wake that can fire into an empty room and desync from the user; the return-triggered refresher is reliable and matches the user's framing.
- **Why global.** The user framed it as "whenever a session stops" — a universal working-style preference. [ADR-038](038-durable-preferences-documented-in-repo.md) requires durable, cross-session preferences to live in the repo instructions, not memory.

## Alternatives considered

- **Summary on literally every stop.** Rejected as noisy for trivial exchanges; the user accepted substantive-only.
- **Refresher via a proactive scheduled push.** Heavier, fires with no user present, can desync from actual return; rejected in favor of the return-triggered `UserPromptSubmit` cue.
- **Record the preference in agent memory only.** Invisible to the user and not reliably consulted — contra [ADR-038](038-durable-preferences-documented-in-repo.md).

## Consequences

**Positive:** consistent orientation at every boundary; less user reconstruction; graceful re-entry after a break.

**Negative / residual:**

- The summary is a behavioral convention — its *content* cannot be hook-verified, only its presence heuristically. The sibling tile-table has a targeted enforcement hook ([ADR-094](094-tile-tables-and-issue-per-tile.md)); the free-form summary does not.
- The idle refresher depends on the `idle-refresher.py` hook ([#655](https://github.com/brownm09/dev-env/issues/655)) to fire at all; until that lands, the rule is dormant (no cue → no refresher), not wrong.
- Threshold tuning is per-project; a too-low value nags, a too-high one misses short breaks.

## References

- [dev-env#652](https://github.com/brownm09/dev-env/issues/652) — top-level issue; [#653](https://github.com/brownm09/dev-env/issues/653) — this PR; [#655](https://github.com/brownm09/dev-env/issues/655) — the idle-refresher hook.
- [ADR-027](027-userpromptsubmit-blocking-hook-conventions.md) — UserPromptSubmit conventions and the trivial-prompt carve-out this reuses.
- [ADR-038](038-durable-preferences-documented-in-repo.md) — durable preferences belong in the repo, not memory.
- [ADR-046](046-post-merge-followup-tiles.md) — post-merge tile capture; [ADR-094](094-tile-tables-and-issue-per-tile.md) — the sibling tile-table / issue-per-tile decision.
- `session-mode-prompt.py` — the `additionalContext` injection pattern the idle-refresher reuses.

## Amendment 1 (2026-11-06) — the cue states what the return re-caches

**Context.** Re-caching a session after an idle gap over 60 minutes was 7.9% of weighted spend in the
[dev-env#1213](https://github.com/brownm09/dev-env/issues/1213) baseline, 421 times in 14 days, and the
cue said nothing about it. The hook fires after submit, so it can't prevent that call's re-cache, but
it can inform the next decision ([dev-env#1217](https://github.com/brownm09/dev-env/issues/1217)).

**Decision.** The cue now gives the size of the context on the last main-thread assistant turn, tells
Claude to state it in the refresher, and asks Claude to suggest `/clear` with a short hand-off if the
user's new message starts a different task. If the size can't be read, only the size sentence is dropped.
The same happens when a compaction came before the gap with no turn since: the last turn's figure is the
larger context the compaction replaced, overstated by a median 2.42x in the 25 of 242 such gaps a reviewer
found in local transcripts, so the size counts as unknown. The hook's stream and exit code don't change:
JSON on stdout, exit 0.

**The wording says "most of that".** Over the top-level transcripts modified in the 14 days before
2026-11-06, across 528 gaps over 60 minutes between main-thread assistant turns, the next call's cache
write was a median 0.86 of the prior context, with a 10th percentile of 0.31 and 62.3% at 0.8 or above.
Across 168 gaps of 30 to 55 minutes the median was 0.00, so the 60-minute default sits past the cache's
lifetime and the size is a fair upper estimate, not an exact cost. The script and its output are in the
[replay report](https://github.com/brownm09/engineering-journal/blob/main/sessions/dev-env/reports/2026-11-07-context-nudge-replay.md).
Anthropic documents a default lifetime of 5 minutes and an optional 1 hour
([prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)). A lower
`idle_refresher_minutes` override can fire inside the lifetime, where the statement overstates the cost.
No project sets one today, so this is documented on the key rather than handled in code.

**Alternatives considered.**

- **Reporting the size from the next call's actual cache write.** Rejected: that call hasn't happened when
  the hook fires, so the figure would arrive a turn late, after the refresher it belongs in.
- **A warning before the re-cache.** Not possible from this hook: the prompt is already submitted, and
  blocking a returning user's prompt to warn about cost isn't worth the interruption.

## Amendment 2 (2026-12-10) — a compaction is activity

**Context.** The hook measured the gap from the first assistant record it met reading the transcript
backwards, which assumes file order is time order. `/compact` breaks that: it re-appends earlier
records with their original timestamps and then writes its `compact_boundary` record. A prompt two
minutes after a `/compact` was told the user had been away about 17 hours, because the last assistant
record by position was a re-appended one from the previous evening
([dev-env#1125](https://github.com/brownm09/dev-env/issues/1125)).

**Decision.** Reading backwards, a `compact_boundary` record with a parseable timestamp met before any
assistant record is the anchor. The boundary is when the compaction ran, which is activity in the
session, and it sits at the end of the file, so the bounded read from the end reaches it at once. An
assistant turn after the compaction is newer and still wins; a boundary without a timestamp is skipped.

**Calibration.** Replaying both anchors over the 1,597 human prompts in this machine's last 60 days of
transcripts, against a reference gap measured from the newest assistant or boundary timestamp seen so
far: the cue fired 462 times before and 439 after. The 23 cues that went were all ones the reference
called false, and cues the reference called real but the hook missed stayed at 0. The reference still
disagrees with 17 remaining cues, but in most of them a record earlier in the file carries a timestamp
later than the prompt itself (resumed or copied transcripts), where the reference is no better than the
hook, so they are not counted as known false cues.

**Alternatives considered.**

- **The newest timestamp among the assistant records in the bounded window**, the issue's second
  direction. Rejected: the reader would have to consume the whole window on every prompt instead of
  stopping at the first match, undoing the laziness [dev-env#679](https://github.com/brownm09/dev-env/issues/679)
  added, and in the reported case the real last turn sat behind 1,237 re-appended records, possibly
  past the window, so it could still return a stale time.
