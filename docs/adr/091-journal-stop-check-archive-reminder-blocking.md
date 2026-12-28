# ADR-091: Deliver the journal-stop-check Archive Reminder to Claude (exit 2 + stderr, not exit-0 stdout)

**Date:** 2026-07-08
**Status:** Accepted
**Amended:** 2026-07-09, 2026-08-15, 2026-08-16, 2026-10-30, 2026-11-05, 2026-12-08, 2026-12-11, 2026-12-13, 2026-12-22, 2026-12-24, 2026-12-26, 2026-12-28 (fifteen amendments — see Amendment sections below)
**Tags:** hooks, stop, journal, archive, session-archiving, exit-code, stderr, claude-facing, adr-021, adr-088, false-positive, manifest, open-prs, session-scoping, sentinel, adr-064, cross-session, in-flight-work, todowrite, background-agent, latency, network, remote-tracking-refs, archive-criteria

---

## Context

After a journal stub is pushed to `engineering-journal`, `stub-push-archive-reminder.py`
(a PostToolUse/Bash hook) writes a `~/.claude/scratch/stub-pushed.flag` sentinel. The
`journal-stop-check.py` **Stop** hook then consumes that sentinel and emits an archive
reminder:

> "Stub committed and pushed to engineering-journal. Archive this session now: call
> `ccd_session_mgmt__archive_session` (use `list_sessions` to look up the current
> session_id if needed). Then stop."

That reminder is **Claude-facing**: it instructs the invocation of an MCP tool only Claude
can call (`mcp__ccd_session_mgmt__archive_session`) and then to stop. Both sibling
docstrings confirm the intent ("remind **Claude** to archive"). The intended behavior is
"Claude auto-calls `archive_session` at session end after a journal-stub push."

But the hook emitted the reminder via `print(...)` + `sys.exit(0)`. Per the
[Claude Code hooks reference](https://code.claude.com/docs/en/hooks), for a **Stop** hook,
exit-0 **stdout** is *"written to the debug log but not shown in the transcript"* and is
**not** added to Claude's context — only `UserPromptSubmit`, `UserPromptExpansion`, and
`SessionStart` get exit-0 stdout added to context. Only **exit 2 + stderr** feeds text back
to Claude on a Stop hook (blocking the stop so Claude continues with the stderr reason).

So the archive reminder never reached Claude. The intended session-archiving silently never
happened. This is the exact failure class [ADR-088](088-state-keyed-tile-enumeration-gate.md)
identified and fixed for the tile gate — *"an exit-0 advisory would add another ignorable
line … Advisory (exit 0) instead of blocking. Would be ignored — the exact mechanism-2
failure. Rejected."* ADR-088 even records the pre-existing state: *"`journal-stop-check.py`
… always exits 0 and emits its reminders on stdout."*

Surfaced during the [dev-env#612](https://github.com/brownm09/dev-env/issues/612) /
[PR #613](https://github.com/brownm09/dev-env/pull/613) Stop-hook parallelism investigation;
tracked as [dev-env#622](https://github.com/brownm09/dev-env/issues/622).

## Decision

Convert **only the archive-reminder branch** of `journal-stop-check.py` to **exit 2 +
stderr**, mirroring `stop-tile-enumeration-gate.py` (ADR-088):

- When the stub-push sentinel is present, write the archive instruction to `stderr` and
  `sys.exit(2)` — the channel that reaches Claude for a Stop hook. Nothing is written to
  stdout on this path (Claude Code ignores a Stop hook's stdout on exit 2).
- The reminder text is extracted into a pure `archive_reminder_message()` and kept
  **ASCII-only** — Claude Code pipes hook output as cp1252 on Windows, so a non-cp1252
  character (an arrow, an em-dash) would raise `UnicodeEncodeError` and the whole reminder
  would vanish (same constraint `stop-tile-enumeration-gate.py` /
  `posttooluse-inert-advisory.py` observe).

### The other three message types stay NON-blocking (exit 0, stdout)

The same hook also emits an orphaned-draft-removed FYI, a **stale-draft advisory**, and an
**unmerged-draft-branch advisory**. These are **user-facing** and point at work for a
*later, dedicated* session:

- Journal composition is a dedicated-session operation that **must never be triggered
  proactively** (`claude/CLAUDE.md` → "Never compose proactively"). Blocking the stop to
  make Claude compose now would violate that rule.
- Merging a stale draft PR is separate work, not this session's job.

So those three remain exit-0 stdout advisories, unchanged. Only the archive reminder — the
one message that asks *Claude* to take an in-session action — blocks.

### Loop safety

The archive block fires **at most once** with no Stop-loop risk, via two guards:

1. **Consume-on-read (primary).** `consume_stub_pushed_sentinel()` deletes the sentinel
   *before* returning the reminder. Once the block fires, the flag is gone, so the next Stop
   finds no reminder and exits 0. (If the `unlink` fails, the function returns `None` and
   never blocks — the flag can't both persist *and* trigger a block.)
2. **`stop_hook_active` (backstop).** The consume is gated on `not stop_hook_active`, the
   documented Claude Code anti-loop flag: while Claude is continuing from a prior block the
   hook does not consume-or-block, so the reminder is delivered on a genuine (non-continuation)
   Stop rather than being consumed without delivery.

### No settings change

`journal-stop-check.py` is already registered in the `Stop` list in `claude/settings.json`,
invoked via `pyw -3`. The tile gate — also a blocking (exit 2 + stderr) Stop hook invoked
via `pyw -3` — proves that path delivers stderr correctly (ADR-007's 2026-06-01 pyw-stdio
decision). No registration or invocation change is needed. Stop hooks run in **parallel**
(ADR-088 → Stop-hook parallelism), so this second blocking hook does not short-circuit
`awake-blocker.py`'s sleep-lock release, and two blocking hooks can each exit 2 on the same
Stop with both stderr reasons merged and fed to Claude.

## Consequences

- After a journal-stub push, the Stop is blocked once and Claude actually receives the
  archive instruction — the intended session-archiving now happens.
- If the `ccd_session_mgmt__archive_session` MCP tool is unavailable in a given session
  (e.g. a headless/cron run without that server), the single block is harmless: Claude
  notes it cannot archive and stops; the flag is already consumed, so no re-block.
- `journal-stop-check.py` becomes the **second** blocking Stop hook (with
  `stop-tile-enumeration-gate.py`). ADR-088's "first and only blocking Stop hook" note is
  corrected accordingly.
- Rollback is a one-file revert of the branch logic; the sentinel-file contract
  (`stub-pushed.flag`, consumed once) is unchanged.

## Alternatives considered

- **Keep it exit-0 stdout (status quo).** Rejected — the reminder never reaches Claude; the
  feature is inert. This is the ADR-088 mechanism-2 failure.
- **JSON `{"decision":"block","reason":...}` / `additionalContext` instead of exit 2 +
  stderr.** A valid Stop-hook mechanism, but exit 2 + stderr is the pattern already proven
  in this codebase under `pyw -3` (the tile gate) and keeps the two blocking Stop hooks
  consistent. Rejected in favor of consistency and a proven path.
- **Block on the stale-draft / unmerged-branch advisories too.** Rejected — those are
  user-facing and point at dedicated-session follow-up work; blocking the stop for them
  would violate the "never compose proactively" rule and add no value.
- **Amend ADR-088 instead of a new ADR.** Rejected — the archive reminder is a distinct
  feature (session archiving, ADR-021 lineage) from the tile gate (post-merge tiles,
  ADR-046 lineage). It shares only the *failure class*. A separate ADR is more discoverable;
  it cites ADR-088 for the shared rationale rather than duplicating it, and ADR-088's stale
  parenthetical is corrected with a cross-reference.

## References

- [ADR-088](088-state-keyed-tile-enumeration-gate.md) — the Stop-hook exit-2 blocking
  pattern this mirrors, and the "exit-0 Stop advisory is invisible/ignored" rationale.
- [ADR-021](021-auto-stub-on-pr-push.md) — the journal-stub / archive-reminder flow this
  fixes the delivery of.
- [ADR-007](007-hook-command-invocation.md) — the `pyw -3` stdio decision that makes exit 2
  + stderr deliverable from a windowless Stop hook.
- [Claude Code hooks reference](https://code.claude.com/docs/en/hooks) — the exit-code /
  stdout-vs-stderr / per-event Stop semantics quoted above.
- [dev-env#612](https://github.com/brownm09/dev-env/issues/612) /
  [PR #613](https://github.com/brownm09/dev-env/pull/613) — the investigation that surfaced
  this.
- [dev-env#622](https://github.com/brownm09/dev-env/issues/622) — the issue this ADR closes.

## Amendment 1 (2026-07-09) — gate the sentinel on a confirmed-resolved PR, not any stub push (dev-env#651)

This ADR fixed the archive reminder's *delivery* (exit 2 + stderr instead of inert exit-0
stdout). It did not touch — and its own Context section describes without questioning — the
reminder's *trigger condition*: `stub-push-archive-reminder.py` arms the sentinel whenever
HEAD's commit touches a `.stub.md` file, with no check on whether an associated PR is still
open. Before this ADR shipped, that gap was latent: the reminder never reached Claude
regardless, so an over-eager trigger caused no observable harm. Fixing delivery made the
pre-existing gap newly harmful the same day it shipped.

**Root cause.** dev-env#121 (the issue proposing this hook, "Auto-archive session after
post-merge stub push to engineering-journal") scoped the feature to the post-merge case in
its title, but its own three implementation steps — detect the push, confirm the
most-recent commit has a `.stub.md` file, exit 2 — never actually specified a
merge-confirmation check. The shipped hook faithfully implements those exact three steps;
the "post-merge" scoping lived only in the issue's title, not its acceptance criteria.

**Symptom.** Per `claude/CLAUDE.md`'s own documented workflow ("Write the journal stub
immediately after `gh pr create`"; "PR opened — follow the Stub file workflow immediately
after `gh pr create`. If no further work is planned … stop after writing the stub."; "PR
updated … update it in place"), a stub is routinely pushed mid-session — right after `gh pr
create`, and again after each subsequent push to that PR's branch — well before `/review`
and `gh pr merge`. Confirmed against this repo's own history for two independent same-day
sessions:

- **PR #635** (`sessions/dev-env/2026-07-08_185057.*`): commit `67565a9` (18:52) added the
  stub, manifest (`"prs_opened":[635],"prs_closed":[]`), and `open-prs/635.json` together,
  right after `gh pr create`. The PR did not merge until commit `c711c43` (19:10).
- **PR #633** (`sessions/dev-env/2026-07-08_183908.*`): commit `5eea9d3` (18:40) created the
  manifest with `"prs_opened":[633],"prs_closed":[]`. Commit `b8a0652` (18:44, "review
  finding fixed") pushed a stub-only update — no manifest file in that commit's own diff —
  while the manifest on disk still read unresolved. The PR merged two minutes later in
  commit `3dcc057` (18:46).

A Stop between either pair of commits would have blocked and instructed archiving a
worktree with an open, unreviewed PR. The second case is why the fix reads each touched
stub's paired manifest from its *current* on-disk content rather than from the triggering
commit's own diff-tree: the manifest is written once, alongside the stub, right after `gh pr
create`, and an ordinary mid-session stub update does not re-touch it even though the PR it
names is still open.

**Fix.** `stub-push-archive-reminder.py`'s `main()` gains a second gate, checked after the
existing stub-touch check and before the sentinel write: `head_commit_has_unresolved_pr`.
For every `.stub.md` path HEAD's commit touched that still exists on disk (a path this
commit *deleted* — e.g. journal-compose consuming an old stub — has no in-progress session
to protect and is skipped), it derives that stub's 1:1-paired manifest path
(docs/REFERENCE.md → "Manifest shard format": "named to pair 1:1 with the session's stub"),
reads that manifest's live content, and checks each entry via a new
`_journal_schema.has_unresolved_open_pr()` — true when `prs_opened` names a PR number not
also present in `prs_closed` (compared as strings, so an int- or str-typed number in either
list still matches; a non-list field value is treated as unresolved rather than silently
misparsed). A still-live stub with no manifest yet, an unreadable manifest, or an
unparseable line all conservatively return true (fail toward **not** arming the reminder) —
the cost of silently skipping one archive reminder is far lower than the cost of this bug:
`ccd_session_mgmt__archive_session` destroys the session's worktree, and a false trigger
fires before the review/merge work that worktree is still needed for. `_journal_shards.py`'s
per-PR shard reader was considered and rejected as the data source: it reads
`open-prs/<N>.json`, a different, repo-wide-per-PR schema, not scoped to which PR *this
session* opened — the manifest's `prs_opened`/`prs_closed` is already correctly scoped
(ADR-056's per-session sharding), and is updated in the same commit as the corresponding
`open-prs/<N>.json` deletion at merge time (confirmed against PR #635's own `c711c43`), so
it is a reliable proxy without a second read.

**Coverage:** `test_journal_schema.py` gains direct tests for `has_unresolved_open_pr()`
(opened-not-closed, resolved, never-opened, int/str type-mismatch match, missing keys,
non-dict entry, partial multi-PR overlap, and a non-list field value treated as
conservative-unresolved rather than silently misparsed). `test_stub_push_archive_reminder.py`
gains tests for the now-pure `most_recent_commit_has_stub(files)` (previously a git call,
intentionally untested; the git call now lives only in the new, still-untested
`head_commit_files()`), `manifest_path_for_stub()`, and `head_commit_has_unresolved_pr()`
against tmp-dir manifest fixtures — including a direct pin of the dev-env PR #633 shape
above (an unresolved PR recorded by an earlier commit, not the triggering commit's own
diff) and the conservative-on-ambiguity branches (missing manifest, unparseable line,
deleted stub path skipped).

**General lesson (continuing this ADR's own separation of delivery from trigger):** a fix
that makes a previously-inert message suddenly reach its recipient also suddenly exercises
every pre-existing condition that arms it — the trigger condition's own correctness had
never been load-bearing until delivery started working, so nothing forced it to be
re-examined when delivery was fixed. The specific shape here — checking "does this commit's
own diff show it" as a stand-in for "what is the current state of the thing this commit is
one snapshot of" — is the same proxy-instead-of-signal failure ADR-050's amendments kept
re-finding in a different guise.

**References:** [dev-env#651](https://github.com/brownm09/dev-env/issues/651) — the issue
this amendment closes. [dev-env#601](https://github.com/brownm09/dev-env/issues/601) — a
distinct, unrelated investigation into an automated commit/push/PR-open mechanism,
cross-referenced only (not the same bug).

## Amendment 2 (2026-08-15) — scope the sentinel to the pushing session's own session_id (dev-env#980)

This ADR's Consequences section previously stated "the sentinel-file contract
(`stub-pushed.flag`, consumed once) is unchanged." That contract is exactly what this
amendment changes: the single, global `~/.claude/scratch/stub-pushed.flag` file is not
scoped to any session, so it lets ANY concurrent session's Stop consume it, not only the
session that actually pushed the stub.

**Symptom.** Reproduced 2026-08-15: a `daily-journal-compose-local` scheduled run did only
read-only git operations against engineering-journal, yet its Stop event fired the
Claude-facing archive instruction — the actual push that armed the sentinel came from a
different, concurrent dev-env session (`draft: 2026-08-15 dev-env reconcile-project-board
session`). Two distinct failure directions follow from the same missing scoping:

- **False positive** — a session that never touched engineering-journal is told to archive
  itself (destroying its own worktree) because an unrelated session's push armed the shared
  flag.
- **Missed reminder** — consume-on-read means whichever session's Stop fires first globally
  eats the flag; the session that actually did the push can lose that race and never see its
  own reminder.

**Root cause.** Neither `stub-push-archive-reminder.py` (PostToolUse) nor
`journal-stop-check.py` (Stop) read the `session_id` field their own stdin JSON payload
already carries (every hook event includes it), even though the codebase already has a
directly-reusable convention for exactly this need: `_hookutil.sentinel_path(prefix,
session_id)` (ADR-064), used by several other per-session one-shot sentinels. This pair of
hooks used a plain, unscoped path instead — a gap that predates ADR-064 in this file, not a
regression it introduced.

**Fix.** Both hooks now read `session_id` from their payload:

- `stub-push-archive-reminder.py` writes to
  `_hookutil.sentinel_path(SENTINEL_PREFIX, session_id)` (`SENTINEL_PREFIX = "stub-pushed-"`,
  so the file becomes `stub-pushed-<session_id>.flag`) instead of the old global
  `stub-pushed.flag`. It also calls `_hookutil.cleanup_stale_sentinels(SENTINEL_PREFIX)`
  first, garbage-collecting any per-session flag older than 30 days — needed now that a
  crashed or otherwise never-Stopped session's flag has no other cleanup path (the old global
  file was a single, perpetually-reused path with no such accumulation risk). It also
  opportunistically `unlink(missing_ok=True)`s the legacy global path once, since
  `cleanup_stale_sentinels`'s prefix glob (`stub-pushed-*.flag`) never matches the old
  non-hyphenated filename — an in-flight legacy flag would otherwise sit in scratch
  unmatched by anything, forever (`/review` finding).
- `journal-stop-check.py`'s `consume_stub_pushed_sentinel` now takes `session_id` and derives
  the same per-session path via `_hookutil.sentinel_path`; a Stop event only ever consumes
  the sentinel matching its own `session_id`. It also now calls
  `_hookutil.cleanup_stale_sentinels(SENTINEL_PREFIX)` on every Stop — the more reliable of
  the two cleanup call sites, since this hook fires far more often than the writer's own
  (rare) success path (`/review` finding).
- **Missing `session_id` — forgo, never fall back to a shared path.** If either hook's
  payload lacks a `session_id` (an anomalous session), the writer skips writing any sentinel
  and the reader's `consume_stub_pushed_sentinel` returns `None` without touching the
  filesystem — deliberately chosen over a synthetic-fallback-id (the pattern some other
  `_hookutil.sentinel_path` callers use for a missing `session_id`), since a fallback here
  would just reintroduce a narrower version of the identical collision this amendment fixes:
  multiple anomalous sessions could still collide on the same fallback id.
- **Unsanitized `session_id` in a path a Stop hook `unlink()`s — a `/review` finding.**
  `session_id` is trusted harness-generated input (a UUID) on every other
  `_hookutil.sentinel_path` caller, all of which only `.exists()`/`.write_text()` their own
  file, but this hook's operation is a *delete*, and this PR converts the path from a fixed
  constant into a payload-derived one. Both hooks now reject a `session_id` containing
  anything outside `^[A-Za-z0-9_-]+$` (`_SAFE_SESSION_ID`) the same way they treat a missing
  one — forgo rather than compute a path from it — closing the (mitigated-but-real, since
  `session_id` is trusted input, not the reason it should stay unguarded) path-traversal
  surface a crafted value could otherwise open via embedded `../` separators.
- **`SENTINEL_PREFIX` duplication has no automated drift guard — a `/review` finding
  (mutation-verified: a divergent literal in one file leaves the whole suite green while
  silently and totally killing the archive-reminder mechanism, with no error anywhere).**
  A cross-module test in `test_journal_stop_check.py` now asserts
  `journal_stop_check.SENTINEL_PREFIX == stub_push_archive_reminder.SENTINEL_PREFIX`.
- The new per-session sentinel family is registered in `sweep-scratch-debris.py`'s
  `KNOWN_PATTERNS` (`("stub-pushed-", ".flag")`) — omitted in the original diff (`/review`
  finding); every other self-cleaning per-session `.flag` family is listed there as the
  manual backlog-clearing utility's registry.
- `docs/REFERENCE.md`'s Hooks-table rows for both scripts, and `docs/TESTING.md` items 16
  and 50, are updated in the same PR to describe the per-session filename, the
  `_SAFE_SESSION_ID` guard, and the new coverage below (`/review` findings — both were
  initially left describing the pre-fix global-sentinel behavior).

**Coverage.** `test_journal_stop_check.py` gains: `parse_session_id()` pure tests (mirroring
the existing `parse_stop_hook_active()` set); `_SAFE_SESSION_ID` accept/reject tests;
`consume_stub_pushed_sentinel` tests for the derive-from-`session_id` path (via the new
injectable `scratch` param, not a monkeypatch of `_hookutil.SCRATCH`), the
empty-`session_id`-returns-`None`-untouched path, and the unsafe-`session_id` path; the
cross-module `SENTINEL_PREFIX` parity test; and the direct dev-env#980 regression coverage —
`test_e2e_cross_session_sentinel_not_consumed` (session A's sentinel, session B's Stop -> no
block, A's flag left intact) and `test_e2e_no_session_id_never_blocks`. All three existing
e2e tests were updated to plant/consume under a consistent `session_id` matching the payload.
The three fixture-injection tests that pass an explicit `sentinel` override no longer also
pass a `session_id` alongside it — that argument was dead in those tests (the `sentinel`
branch short-circuits before `session_id` is read), a `/review` finding.

`test_stub_push_archive_reminder.py` gains two e2e tests for the writer-side guard, built on
a new `_init_journal_fixture()` helper (a minimal, real, git-committed engineering-journal
repo — an empty root commit, then a real commit adding one resolved stub+manifest pair; two
commits because `head_commit_files()`'s `git diff-tree HEAD` returns nothing for a repo's
very first, parentless commit, `/review`-caught during implementation):
`test_session_id_present_writes_sentinel_positive_control` (a valid `session_id` against the
fixture writes a sentinel — proves the fixture genuinely reaches the write step) and
`test_no_session_id_exits_clean_without_writing_sentinel` (the SAME fixture, no `session_id`
in the payload -> no sentinel anywhere in scratch). An earlier version of the negative test
used no git fixture at all and passed even with the guard deleted, since a nonexistent
`JOURNAL_REPO` already produced the identical "exit 0, no sentinel" outcome on its own,
independent of the guard — caught by `/review` via mutation testing (deleting the guard left
the test green) and confirmed fixed the same way (the rebuilt test fails when the guard is
mutated away; the positive control still passes).

**References:** [dev-env#980](https://github.com/brownm09/dev-env/issues/980) — the issue
this amendment closes. [dev-env#651](https://github.com/brownm09/dev-env/issues/651) /
Amendment 1 (above) and [dev-env#666](https://github.com/brownm09/dev-env/issues/666) are
related but distinct bugs on the same file, not touched by this amendment.
[ADR-064](064-shared-hookutil-sentinel-transcript-locate.md) — the `sentinel_path` /
`cleanup_stale_sentinels` convention this amendment adopts.

## Amendment 3 (2026-08-16) — augment the reminder's text with an in-flight-work caveat (dev-env#1002)

This ADR's Decision section converts the archive reminder's *delivery* channel (exit 2 +
stderr) and Amendments 1/2 fixed its *trigger condition* (a confirmed-resolved PR; the
pushing session's own session_id). None of the three touched the reminder's own *content*:
once the sentinel fires, the instruction to archive is unconditional, with no visibility into
whether the session has other approved, unfinished work in flight. The fix below never
changes *whether* or *how often* the reminder fires — only what it says.

**Symptom.** A 2026-08-16 session got the archive instruction mid-way through a large,
user-approved multi-round plan: a background compose agent was still running, and 3 of 4
work tiers were unstarted. The instruction was not followed —
`mcp__ccd_session_mgmt__archive_session`'s own tool description already requires the user's
explicit, non-speculative agreement before it acts, so the tool layer caught what the hook's
advice text did not — but nothing in the reminder itself acknowledged the conflict, and a
less careful session could plausibly have complied and killed its own in-flight background
work.

**Root cause.** `archive_reminder_message()` was authored (this ADR's original Decision)
purely as a delivery-channel fix for a message whose content was never in question at the
time — the only known trigger was a stub push, and a stub push has always meant "this
session's work is done." Neither this ADR nor Amendments 1/2 ever needed the reminder to
reason about *other* concurrent work, because at each of those fixes' write time the
reminder's unconditional "archive now" was still assumed correct whenever it fired at all.
Session-scale multi-round plans with backgrounded child agents (`Agent` tool,
`run_in_background: true`) are exactly the shape that assumption doesn't hold for, and
nothing before this amendment ever checked for it.

**Correction during `/review` before merge.** The PR that closes dev-env#1002 was drafted
against an assumed transcript vocabulary rather than this harness's real one, and `/review`'s
correctness/security pass independently verified every claim against real transcript data
under `~/.claude/projects` (400-600 files sampled) before the PR merged. Two of the four
findings were severe enough to make the shipped detection non-functional or badly degraded
against this harness's real data:

- The initial version scanned for a `TodoWrite` tool_use call. **This harness has no
  `TodoWrite` tool at all** — 0 occurrences across every transcript on the machine, versus
  thousands of `TaskCreate`/`TaskUpdate` calls (the actual task-list tool). That half of the
  caveat was permanently dead code; the PR's own motivating incident ("3 of 4 work tiers
  unstarted") was itself tracked via `TaskCreate`/`TaskUpdate`, so the fix as first drafted
  would not have caught the incident it was written for.
- The initial version required `run_in_background is True` strictly, treating an omitted flag
  as excluded. Per `pre-tool-use-nested-agent-background-guard.py`'s own docstring, the
  `Agent` tool *defaults* to `run_in_background: true`, and an omitted flag on a top-level
  (main-session) spawn — exactly what a Stop hook observes — is "normal, harmless, and the
  documented default pattern." Confirmed live: roughly a third of sampled omitted-flag `Agent`
  calls behaved identically to explicit-`true` calls (a later completion notification) and
  never like explicit-`false` calls.
- Completion resolution scanned only `type=="user"` transcript records. Confirmed live: of
  every distinct backgrounded-agent id with a completion notification somewhere in a
  600-transcript sample, **half never appear in a `type=="user"` record at all** — they exist
  only in `queue-operation` (`content`, a bare string) or `attachment` (`attachment.prompt`, a
  bare string) records. The `type=="user"`-only scan produced a majority-spurious "still open"
  rate.
- Neither counter filtered `isSidechain` records, so a subagent's own `TaskCreate`/`TaskUpdate`/
  `Agent` activity was attributed to the main session's in-flight work. Confirmed live: 40% of
  sampled `Agent` tool_use calls were `isSidechain: true`.
- `format_in_flight_note()` put the "requires explicit agreement, never speculative" invariant
  *inside* the count-derived sentence, so it was emitted only when the (already-broken)
  detection produced a positive count — on every detection miss, the message reverted verbatim
  to the exact unconditional-archive bug this fix exists to prevent.
- `in_flight_work_note()` passed an unvalidated `session_id` into `_hookutil.find_transcript`,
  which interpolates it directly into a glob pattern with no sanitization of its own — a
  pre-existing gap in the shared helper (also reachable, unvalidated, from
  `stop-experiment-verdict-gate.py`), not a regression unique to this PR, but one this PR's new
  caller made reachable through a second, undocumented path.

All five were fixed in the same PR before merge (see **Fix**, below, which describes the
corrected, shipped implementation) rather than filed as follow-ups — the two detection signals
are the entire point of this amendment, so a partial fix would ship a hook that still does not
do what its own tests claimed.

**Fix.** `journal-stop-check.py` gains a best-effort, additive-only caveat layer:

- `pending_task_count(records)` scans non-`isSidechain` assistant records for `TaskCreate` and
  `TaskUpdate` tool_use calls. A `TaskCreate` call's assigned task id is not present in its own
  `input` (only `subject`/`description`/`activeForm` are) — it is announced solely in the
  paired tool_result's text, `"Task #N created successfully: ..."` (confirmed live), so a
  second pass resolves each `TaskCreate` id to its assigned number via that tool_result. Unlike
  `TodoWrite`'s single-artifact "last call replaces the whole list" model, `TaskCreate` ADDS a
  task and `TaskUpdate` mutates exactly one task's status by id, so current state is folded
  across the whole call sequence (a newly created task defaults to `"pending"` until a
  `TaskUpdate` changes it) rather than read off the last call alone. Counts only
  `"pending"`/`"in_progress"` — `"completed"` and `"deleted"` (this harness's full observed
  status vocabulary) do not count.
- `open_background_agent_count(records)` collects the tool_use `id` of every non-`isSidechain`
  `Agent` call whose `input.run_in_background` is NOT explicitly `False` (`True` or omitted
  both count — see Correction, above) and checks each against `_notification_texts()` — which
  scans `type=="user"` text, `queue-operation.content`, and `attachment.attachment.prompt` (see
  Correction, above) — for the literal substring `<tool-use-id>{id}</tool-use-id>`, the
  harness's own task-notification shape for a finished background Agent call (confirmed by
  direct observation: a backgrounded call's own immediate tool_result only confirms the async
  launch, never its completion). An id with no such occurrence anywhere in the transcript
  counts as still open. The check is per-text-item, never a joined/flattened haystack, so two
  unrelated messages can never coincidentally concatenate into a false match at their boundary.
- `format_in_flight_note(pending_tasks, open_agents)` renders both counts (or `""` when both
  are zero) into one ASCII/cp1252-safe, count-derived sentence only — the explicit-agreement
  invariant lives unconditionally in `archive_reminder_message()` instead (see Correction,
  above), so it survives every detection-miss degrade path.
- `parse_transcript_path(raw)` mirrors `parse_session_id(raw)`'s tolerant-parsing shape for
  the Stop payload's `transcript_path` field (previously unparsed by this file).
- `in_flight_work_note(transcript_path_str, session_id, *, projects=None)` is the best-effort
  orchestrator: resolve a transcript path (the payload's `transcript_path` if it names a real
  file, else `_hookutil.find_transcript(session_id, projects=projects)`, else give up), read
  its text once, run a cheap substring pre-filter (neither `"TaskCreate"`, `"TaskUpdate"`, nor
  `"Agent"` present ⇒ both counts are provably 0, matching every sibling Stop hook's
  read-then-pre-filter-then-parse pattern instead of `_hookutil.load_records`'s unconditional
  full parse -- deliberately the tool NAME, not the `run_in_background` flag text: an omitted
  flag is now a valid backgrounded signal, and an omitted flag never appears as literal
  `run_in_background` text at all, so filtering on the flag name would silently reintroduce
  the omitted-flag miss this amendment fixes), parse only if the pre-filter passes, and return
  `format_in_flight_note()`'s caveat — or `""` on ANY failure. `main()` appends a non-empty
  note to the reminder text (`f"{reminder} {note}"`) before the existing stderr write and
  `sys.exit(2)`. `consume_stub_pushed_sentinel()`'s own signature, one-shot consume-on-read
  logic, and the `stop_hook_active` gating are all untouched — this is a purely additive layer
  on top of an already-well-tested mechanism.
- `_hookutil.find_transcript()` itself now validates `session_id` against the same
  `[A-Za-z0-9_-]+` pattern `journal-stop-check.py`'s own `consume_stub_pushed_sentinel()`
  already applied to its sentinel-delete path (dev-env#980), returning `None` without touching
  the filesystem otherwise — fixed at the shared-helper level so every current and future
  caller (`token-tracker.py`, `posttooluse-inert-advisory.py`, `stop-experiment-verdict-
  gate.py`, this file) is protected, not just this one.

**Coverage.** `test_journal_stop_check.py` gains pure tests for `pending_task_count` (built
from real-shaped `TaskCreate`/`TaskUpdate` tool_use + tool_result records, not a hand-built
`TodoWrite` shape: empty records, mixed statuses, create-then-update folding, all-completed,
a `deleted` status excluded, an unresolved `TaskCreate` with no matching tool_result,
`isSidechain` records excluded, malformed records mixed in not raising),
`open_background_agent_count` (no calls, resolved via each of the `user`/`queue-operation`/
`attachment` record shapes, unresolved, a foreground call excluded, an omitted flag counted as
backgrounded, `isSidechain` calls excluded, two calls with one resolved), `format_in_flight_note`
(both zero, tasks only, agents only, both, and the ASCII/cp1252 constraint asserted the same
way `test_archive_message_is_cp1252_encodable` is — and no longer asserting the invariant
clause, which moved to `archive_reminder_message()`), and `parse_transcript_path`
(present/missing/empty/malformed, mirroring `test_parse_session_id_*`). Fixture tests cover
`in_flight_work_note`'s own path-resolution branches (explicit `transcript_path`, a stale
non-file `transcript_path` falling back via the injectable `projects` param, neither resolves,
and a malformed transcript reached via a forced exception in the fail-open path, not only
`_parse_records`'s own line-dropping) against real tmp-dir transcript files. `_run_hook()`
gains an optional `records=` parameter that plants a JSONL transcript under the tmp `home` and
adds its path to the payload only when given, leaving every existing call site byte-for-byte
unaffected. End-to-end cases assert byte-exact stderr (not loose substring containment) for: a
planted pending task producing the base reminder plus the task-count phrase; a planted
unresolved backgrounded `Agent` call producing the agent-count phrase; and — the critical
no-false-positive regression case — a planted backgrounded `Agent` call WITH its matching
completion notification producing stderr byte-identical to the unmodified
`archive_reminder_message()` text, proving a resolved agent is never flagged as still open.
The pre-existing no-transcript e2e case (`test_e2e_flag_blocks_on_stderr_and_consumes`) needed
no changes: `_hookutil.find_transcript` returns `None` on a glob against a nonexistent
`~/.claude/projects` root rather than raising, so `in_flight_work_note` degrades to `""` and
the reminder is unmodified — confirmed directly rather than assumed.

**Alternative considered and rejected: suppress the reminder and re-arm the sentinel for a
later Stop.** The sentinel is already consumed (deleted) by `consume_stub_pushed_sentinel()`
by the time any in-flight check could run, so "suppress" would need a second write path back
into a mechanism whose one-shot consume-on-read simplicity is deliberate and has already had
two amendments (Amendments 1 and 2, above) fixing subtle bugs in exactly this area. Worse: if
the in-flight work never finishes or the session ends abruptly, a re-armed sentinel could sit
stale until `cleanup_stale_sentinels`'s 30-day max-age sweep silently discards it, losing the
reminder forever — worse than today's unconditional fire. Augmenting the message's text, not
gating whether it fires, satisfies the issue's own suggested fix ("skip the archive
recommendation (or explicitly note the conflict)") via its second, lower-risk option.

**References:** [dev-env#1002](https://github.com/brownm09/dev-env/issues/1002) — the issue
this amendment closes. [dev-env#935](https://github.com/brownm09/dev-env/issues/935) —
`pre-tool-use-nested-agent-background-guard.py`, the PreToolUse hook whose docstring documents
the `run_in_background` top-level-omitted-defaults-true behavior this amendment's
`open_background_agent_count()` relies on. [PR #1009](https://github.com/brownm09/dev-env/pull/1009)
— the `/review` comment there has the full verification commands and raw counts behind the
Correction section above.

---

## Amendment 4 (2026-10-30) — the unmerged-draft-branch advisory reads local refs, not the network (dev-env#628)

**Context.** The unmerged-draft-branch advisory ("The other three message types stay
NON-blocking", above) got its branch list from a live
`git ls-remote --heads origin refs/heads/draft/*` against the engineering-journal remote. This
hook fires on every Stop, so every turn of every session paid a network round-trip. That made a
local, non-blocking advisory depend on the remote being reachable. On angstrom-b, where every
hook process start is already scanned by Defender and Acronis
([dev-env#851](https://github.com/brownm09/dev-env/issues/851#issuecomment-6526180164)), it
added 1–10 s per turn.

**Decision.** `unmerged_draft_branches()` reads the local remote-tracking refs
(`git for-each-ref refs/remotes/origin/draft/`). No Stop makes a network call. The
composed-on-`origin/main` filter and today-exclusion are unchanged, and so are the advisory's
channel and fail-open behavior.

**Why local refs are good enough here.** The function already judged "merged" from the local
`origin/main` ref without fetching, so only the branch list was live. That list is fresh locally
on this setup:
- Every session pushes `draft/<date>` from the one shared engineering-journal canonical, and the
  compose routine uses a worktree of it, which shares refs. A push updates the local tracking ref
  right away.
- Every session's stub workflow `git pull` refreshes all `origin/*` refs.

On the live repo, 45 local refs against 29 remote gave the identical 21-date advisory. All 16
stale local-only refs were already-composed dates, which the existing filter drops.

**Accepted residuals.**
1. The journal repo sets no `fetch.prune`. A draft branch deleted remotely *without* a composed
   file on main keeps being reported until `git fetch --prune` runs there. None existed when
   this amendment was written.
2. A draft branch pushed from another machine and never fetched here is missed until the next
   pull. This is a single-machine setup, and `new-day-journal-check.py`'s own live `ls-remote`
   (at most every 30 minutes) still covers it.

**Alternatives considered.**
- *A TTL cache of the `ls-remote` result in scratch.* Rejected. It still calls the network once
  per window on a Stop with nothing to report, and adds a shared cache file, a TTL constant and
  concurrent-write handling.
- *Run `ls-remote` only when local state suggests unmerged work.* Rejected. Several unmerged
  `draft/*` branches coexisting is the normal steady state (21 when this was written), so the
  gate would be open on nearly every turn and save almost nothing.

**References:** [dev-env#628](https://github.com/brownm09/dev-env/issues/628), the issue this
amendment closes. [PR #1161](https://github.com/brownm09/dev-env/pull/1161) has the before/after
timing (in-process median 1.71 s → 0.18 s) and the tests that fail against the old
implementation.

---

## Amendment 5 (2026-11-05) — the hook no longer deletes journal files (dev-env#1221)

The "orphaned-draft-removed FYI" named in *The other three message types stay NON-blocking* no
longer exists, because the deletion behind it is gone.

**The problem.** `remove_orphaned_drafts()` deleted every stale artifact that git reported as
untracked. PR #111 added it for drafts left on disk after their journal was composed
([dev-env#31](https://github.com/brownm09/dev-env/issues/31)). PR #144 then made
`stale_draft_artifacts()` skip any project and date with a composed journal on `origin/main`,
which removed that case from the function's input. What still reached it was the opposite:
uncomposed files. An untracked stub has never been committed, so the delete could not be undone,
and a session between its stub Write and its commit could lose its only copy to another session's
Stop hook.

**The decision.** Remove the deletion for both file kinds. Untracked stale files now appear in the
existing stale-artifact advisory.

**Alternatives considered.**
- *Keep deleting untracked `*_draft.md` files and exempt only stubs.* Rejected. Such a file also
  reaches this code only when its date is uncomposed, so it is content nobody composed.
  `/journal-compose` already says so: its `check-clean` step routes a leftover `_draft.md` to
  recovery and never deletes it.
- *Delete only when a composed journal exists for the date.* Rejected. `stale_draft_artifacts()`
  already filters those out, so the check could never pass. Removing the filter would bring back
  stale-artifact false positives from branch lineage.

**The cost.** A real leftover is now reported on each Stop until someone commits or removes it. The
advisory names only the newest stale artifact, as it did before, so an older untracked stub is not
named until the newer ones are resolved. It stays on disk either way.

**References:** [dev-env#1221](https://github.com/brownm09/dev-env/issues/1221).
`test_e2e_untracked_stale_stub_is_kept_and_reported` and its `*_draft.md` sibling fail against the
old implementation.

---

## Amendment 6 (2026-12-08) — the reminder checks the six archive criteria instead of saying "archive now" (dev-env#1516)

**The problem.** The reminder opened with "Archive this session now", so a pushed stub read as
enough to archive. The user archives a session only when six criteria hold: every PR it opened is
merged; the change is deployed where the project has a deploy pipeline; every follow-up has a GitHub
issue; every follow-up card was started or handed off; its journal entry is complete, including its
day composed to engineering-journal `main`; and every child session it started meets the same
criteria. Those criteria were written down nowhere, and the reminder checked none of them. One of
them cannot hold when the reminder fires: a stub just pushed to `draft/YYYY-MM-DD` has not been
composed yet.

**The decision.** The criteria are now a rule in `claude/CLAUDE.md` (Session Summaries & Tile
Tracking), with how to check each one in `docs/REFERENCE.md` → *Detail: Session archive*.
`archive_reminder_message()` no longer tells Claude to archive. It says a pushed stub alone does
not make the session archivable, lists the six criteria, links the detail section, and tells
Claude to name the unmet criteria and stop, or, when all hold, to ask the user and archive only on
their yes. The explicit-agreement invariant from Amendment 3 stays word for word. The trigger,
channel (exit 2 + stderr), sentinel scoping and in-flight-work caveat are unchanged.

**Alternatives considered.**
- *Have the hook check the criteria itself.* Rejected. Deployment, issues, cards and child sessions
  need `gh` and the app's session tools; this Stop hook is deliberately network-free (Amendment 4)
  and cannot call MCP tools. The checks belong to Claude, guided by the reminder.
- *Retire the reminder.* Rejected. A stub push is still a good moment to ask the question; only the
  answer it implied was wrong.

**The cost.** The reminder is longer, and the common outcome after a stub push is now "not yet
archivable: day not composed", which adds a short reply at the end of most PR sessions.

---

## Amendment 7 (2026-12-11) — criterion 5 means the session updated its journal after the merge (dev-env#1620)

**The problem.** Amendment 6 defined criterion 5 as "journal entry complete", checked through the
manifest shard, the open-PR shards and the day's compose. A manager session used a looser version
(the PR number appeared in a manifest or a composed journal) and archived 26 sessions whose own
stubs had not been updated after their merges.

**The decision.** The user's rule: a session counts as journaled only if the journal was updated in
that session after the merge, and no other criterion counts. Criterion 5 in `claude/CLAUDE.md`,
`docs/REFERENCE.md#detail-session-archive` and `archive_reminder_message()` now say that. A stub
written at PR open, a PR number in a manifest shard, and a composed daily journal naming the PR do
not count, and composing the day is no longer part of the criterion.

**Alternative considered.** Keep the compose check alongside the new rule. Rejected: the user said
not to rely on any other criteria, and a composed journal can contain a stub that predates the merge.

**The cost.** A session that merged and did not update its stub is not archivable until it does.
The 26 sessions already archived are left as they are.

**References:** [dev-env#1516](https://github.com/brownm09/dev-env/issues/1516).
`test_archive_message_names_the_six_archive_criteria` fails against the old text.

---

## Amendment 8 (2026-12-13): a coordinating session asks for a missing stub without asking the user (dev-env#1658)

**The problem.** A manager session found five sessions unjournaled under Amendment 7 and asked the user whether to ask them for their stubs. The answer was yes, and the user made it standing: "Always ask them as a global rule for sessions like this that coordinate other work."

**The decision.** A session coordinating other sessions messages one that hasn't written or updated its own stub since its last PR merged, without asking the user first. It is a rule in `claude/CLAUDE.md`, with the history check in `docs/REFERENCE.md#detail-session-archive` and the step in the `/workstreams` sweep. Archiving still needs the user's explicit agreement (Amendment 3).

**Alternative considered.** Have `archive_reminder_message()` say it too. Rejected: that reminder speaks to the session that just pushed a stub, not to a coordinator.

**The cost.** Each request spends a turn of the session asked, on the subscription. A coordinator that reads only the files on disk can ask a session whose stub was composed away, so the detail section says to check history first.

**Also fixed.** Amendment 7's stub-time command counted a compose's deletion of the stub as a later update, so a stub written only at PR open could pass criterion 5. It now passes `--diff-filter=AM`. It also passes `--reflog`: composing deletes the draft branch, so `--all` alone found none of a composed day's stubs. The reflog is local and expires, so a composed stub can still be missed on another machine or after about 30 days.

---

## Amendment 9 (2026-12-13): composing keeps every stub's commit under a tag (dev-env#1661)

**The problem.** `/journal-compose` squash-merges a day's draft (or, on the conflict path, a `compose/YYYY-MM-DD` branch cut from `main` that holds none of the stub commits), deletes the draft branch and removes the stubs. The commit that wrote a stub was then reachable only from the reflog of the machine that made it, for about 30 days, so criterion 5 could not be checked on another clone or later. A fresh clone found no stub commit at all for a composed day.

**The decision.** Step 10 of `/journal-compose` pushes `refs/tags/composed/<source-branch>/<first 12 of the SHA>` at the pre-compose draft tip, before it pushes or deletes any branch, and stops if that push fails. The criterion 5 and coordinator commands in `docs/REFERENCE.md#detail-session-archive` drop `--reflog` and fetch tags first; `--all` then reaches the stub commits on any clone. The SHA in the tag name lets a re-run of the same branch with new stubs push a second tag instead of being rejected. The global `pre-push` hook no longer prints its merge-base warning for a tag, which is not a PR base. Days composed before this change got the same tag where their compose PR recorded the pre-compose tip and GitHub still served the commit.

**Alternatives considered.** (1) Merge instead of squash: the conflict path's PR head contains no stub commits, so it would still lose them. (2) Read `refs/pull/<N>/head`: the same gap, and pull refs aren't fetched by default. (3) Keep draft branches after compose: `new-day-journal-check.py` and `reconcile-late-stubs.py` read a remaining draft branch as an unfinished day. (4) Record each stub's commit time in the composed journal: more code in compose and a new format, where a tag keeps the real commits.

**The cost.** One extra push per compose and one tag per composed day in the private journal repo, which a fresh clone fetches. A stub committed only to another machine's unpushed branch is still invisible, so a coordinator that finds nothing still asks.

**References:** [dev-env#1661](https://github.com/brownm09/dev-env/issues/1661).

---

## Amendment 10 (2026-12-22): one skill checks the criteria for any set of sessions (dev-env#1714)

**The problem.** The six criteria were checked by hand whenever the user asked "which sessions can be archived?", across 157 open sessions on 2026-12-22, 20 of them pinned. `/workstreams sweep` checked them only for one manager's family.

**The decision.** `/housekeeping sessions` checks pinned sessions (all of them with `--all`) in two stages. `housekeeping.py` settles what needs no judgement: criterion 1 from the PRs of the session's branch and its listed PR, criterion 5 as a candidate (a stub with a line naming the PR added after the merge, found with the same `--all --diff-filter=AM` history read as Amendments 7 and 9; only added lines count, so a stub written at PR open and edited later for something else does not), whether a child session already fails, and whether the session is busy. The script reports a criterion met only when its check ran and passed; anything it could not check (no repo or branch, an unknown state, each child's own transcript criteria) comes back as "needs-transcript", never met. The skill then reads each remaining session's events to settle those and criteria 2 to 4, to find PRs opened from another branch, and to confirm the candidate stub is the session's own. Anything it cannot confirm counts as unmet. `/workstreams sweep` Step 4 now points to this check. The same skill's `folders` mode clears leftover folders out of `~/Git`; it shares only the ask-once-then-act shape. It offers a folder only when deleting it loses nothing (no uncommitted, unpushed, stashed or nested-worktree work, no ignored file a build doesn't recreate), never a junction or symlink, and never one an open session works in.

**Alternatives considered.** (1) A fully scripted verdict: criteria 2 to 4 need the transcript, so a script alone would report sessions ready that are not. (2) Extending `/workstreams`: it is scoped to one manager's family and its workstream file. (3) A manifest `prs_closed` line as evidence for criterion 5: the detail section rules that out, since a manifest line is not the stub.

**The cost.** One or two REST `gh` calls per session with a repo, and an event read per session that passes the script, on the subscription.

**References:** [dev-env#1714](https://github.com/brownm09/dev-env/issues/1714).

---

## Amendment 11 (2026-12-24): a listed PR's repo is named, never guessed (dev-env#1776)

**The problem.** `list_sessions` gives a session's `prNumber` with no repo, and Amendment 10's script looked it up in the folder's repo. A dev-env worktree that opened switchyard PR #316 was then checked against dev-env PR #316, which exists and is merged: criterion 1 passed and criterion 5 failed, both for the wrong PR. Criterion 5 also searched only the folder's journal project, and `--descendants-of` refused the calling manager, which `list_sessions` leaves out.

**The decision.** A listed PR that is not one of the branch's own PRs is looked up only in the repo `--pr-repo <id>=<owner/name>` names. Without the flag, criteria 1 and 5 come back "needs-transcript", with a reason that says to re-run with it, and the skill takes the repo from the transcript's `gh pr create` URL. Criterion 5 reads the journal project of each PR's own repo, and also a composed day file `sessions/<project>/YYYY-MM-DD-*.md`, whose line counts only when it names the PR and records a merge. `--descendants-of` accepts an id that some session's `startedBy` names.

**Alternatives considered.** (1) Fall back to the folder's repo: the wrong-PR match above. (2) Try the user's other repos: the same number exists in several, so it would match silently. (3) Read the transcript from the script: a desktop `local_` id doesn't map simply to a transcript file.

**The cost.** More "needs-transcript" results, including a same-repo PR pushed from another branch, each settled by a transcript read or a re-run, on the subscription. A "needs-transcript" never archives anything, so the cost is time, not a wrong archive.

**References:** [dev-env#1776](https://github.com/brownm09/dev-env/issues/1776), [PR #1795](https://github.com/brownm09/dev-env/pull/1795).

## Amendment 12 (2026-12-26): every archive ask shows the journal evidence (dev-env#1750)

**The problem.** Archive asks listed sessions and their unmet criteria, but not their journal state, so the user ticked sessions without seeing that criterion 5 held. On 2026-12-23 the user answered one with: "Make sure the journals are done and include in your pre-archival report as a rule when asking me to archive sessions."

**The decision.** Every archive ask shows, for each session offered, its own stub's path, that stub's commit time and its last merge time: a Journal column in `/housekeeping` Step 1.5's table, repeated in each option of the Step 1.6 question, and the same in `/workstreams sweep` steps 4 and 5. A session whose journal isn't confirmed is not offered; it is asked for its stub and offered at a later ask. When the user's own words gave the agreement and no ask is made, the report of what was archived carries the same evidence. The nightly sweep routine already records each stub path in its report's Evidence column and is unchanged.

**Alternatives considered.** (1) Offer such a session with a warning: the user's rule is that the journals are done before the ask, and a warning would still let a tick archive an unjournaled session. (2) Have `housekeeping.py` report the stub's commit time: it can't tell whose stub it is, so the transcript check is needed anyway, and dev-env#1746 is changing that script next.

**The cost.** One `git log` per offered session and a wider table, on the subscription.

**References:** [dev-env#1750](https://github.com/brownm09/dev-env/issues/1750), [PR #1801](https://github.com/brownm09/dev-env/pull/1801).

## Amendment 13 (2026-12-26): a folder in use includes one a session made outside its own (dev-env#1746)

**The problem.** Amendment 10's `folders` mode never offers a folder an open session works in, judged by each session's own folder and its transcript folder. On 2026-12-23 it offered `switchyard-wt-295`, which a running session had made minutes earlier with `git worktree add` outside its own folder, as the global CLAUDE.md tells it to for another repo. A new branch at `origin/main` looked pushed, so the folder looked safe.

**The decision.** Two more holds, both of which can only keep a folder. (1) A worktree or extra clone whose HEAD reflog or any non-rebuildable file changed in the last 24 hours is not offered, whoever made it, and its reason names the activity. (2) A folder named as the last part of a path in a `git worktree add` in an open session's transcript (written in the last 7 days) is `in-use`. The matcher ignores the command quoted in prose; it was calibrated on 318 open sessions' transcripts (the issue's design record has the numbers).

**Alternatives considered.** (1) Map each session to its own transcript file: `list_sessions` gives only the session's folder, not a transcript id. (2) The transcript check alone: it misses a worktree made by a script, a closed session or another tool, which the idle window still holds.

**The cost.** A dead worktree is offered one day later, and a `folders` run reads recent transcripts (about 17 seconds for 318 sessions here). No tokens.

**References:** [dev-env#1746](https://github.com/brownm09/dev-env/issues/1746).

## Amendment 14 (2026-12-26): archiving also deletes what the session left that is safe to delete (dev-env#1793)

**The problem.** Archiving left a session's disk assets behind: on 2026-12-26 four archived sessions' worktrees were still on disk, their branches still in the clones, with C: 96% full. `folders` mode (Amendments 10 and 13) finds some leftovers, but only when someone runs it, without tying them to a session, and only for entries of `~/Git`, not worktrees under a clone's `.claude/worktrees/`.

**The decision.** Every archive run (`/housekeeping` Step 1.8, a `/workstreams` sweep or hand-over, the nightly routine) runs `housekeeping.py delete --assets-of` for each session it archived, under the same agreement, and reports each asset with its size. The script ties a worktree to the session by its folder, by the session's branch in its own clone (only when the session worked in a worktree, and never the default branch), or by an absolute path in a `git worktree add` in its own transcript, adds the local branches of both and its `<worktree>_*` scratch files, and deletes only what no open session, transcript entry or HEAD-moving reflog entry after its last activity, hand-over note, workstream or briefs file, or handed-off audit line names, and what holds nothing on no remote that isn't on `origin/main` by diff or in a merged PR, a branch's reset-away reflog commits included. The session's own folder has no 24-hour idle window, since its last activity is known; any other tied worktree keeps the window, since nothing says when the session last used it. It reads two session lists: the open list, which alone decides what is protected, and a list with archived sessions, only to look them up, since that one can be cut short by its limit. Each worktree is checked again just before it is removed.

**The canonical-checkout guard.** Removing a worktree and deleting a branch are git commands on a canonical clone, which `pre-tool-use-canonical-mutate-guard.py` exists to protect (ADR-071). The guard's harm is one session moving another's HEAD. `git worktree remove` without `--force` (refusing modified or untracked files) and `git branch -D` (refusing a branch any worktree has checked out) move no checkout's HEAD, so they are not that harm. They run inside the script, as `folders`' `delete` already ran `git worktree remove`, after the script's own checks. No override token and no new guard exemption: a session that runs either by hand still goes through the guard as before.

**Alternatives considered.** (1) Extend `folders` to `.claude/worktrees/`: without the session tie it needs the idle window, so a finished session's worktree would wait a day, and it can't name a session's other-repo worktrees. (2) An `ALLOW_CANONICAL_MUTATE=1` Bash command per removal: a blanket override for what is a narrow, checked operation, and the guard would no longer flag a hand-typed mistake. (3) A second confirmation before deleting: the owner said the agreement to archive covers it.

**The cost.** One `assets` run reads the transcripts of every open session (about 20 seconds here) and fetches each clone once. A worktree whose reflog holds reset-away commits on no remote stays until the owner deletes it by hand. No tokens.

**References:** [dev-env#1793](https://github.com/brownm09/dev-env/issues/1793).

## Amendment 15 (2026-12-28): commits a session never made don't block it (dev-env#1827)

**The problem.** The `unpushed` blocker (Amendment 10) kept 6 of 13 sessions in the archive check of 2026-12-28 over commits they never made. In 4 cases, the app had reused a worktree that still held an earlier session's work-in-progress commits on a detached HEAD. In 3 cases, a local branch's tip was the head of a merged PR whose head branch had another name (`rebase-1706` and PR #1706), and the script looked PRs up only by branch name.

**The decision.** (1) A tip still unmatched after the branch-name lookup, and the newest detached commits, are looked up by commit (`repos/{owner}/{repo}/commits/{sha}/pulls`, REST, cached per run). (2) When the app hands a used worktree to a new session, its HEAD reflog records `checkout: moving from <old> to <sha>^{commit}`. Unpushed commits with a committer time before the newest such entry, up to the session's last activity, are an earlier user's. They are listed in `unpushed.inherited` and don't block. Archiving keeps them: a branch outlives its worktree, and the folder's asset check (Amendment 14) keeps a worktree whose commits are on no branch. A branch counts only when all of its unpushed commits are inherited. With no reuse entry, no last activity, unreadable commit times or a failed lookup, nothing is inherited and the commits block as before.

**Alternatives considered.** (1) Session start from its transcript's first entry: a reused folder's transcript directory holds the earlier users' transcripts too, and `/clear` starts a new file mid-session, which would make a session's own earlier commits look inherited. (2) `createdAt` from `get_session`: the `list_sessions` file the script reads has no creation time, and the skill would need one more call per session. (3) Authorship: every session commits as the same user.

**The cost.** One `git log` per reused worktree and one REST call per unmatched tip. The blocker now depends on how the app records a hand-over. If that changes, sessions are blocked again, and no work is lost. A session that typed `git checkout <full sha>^{commit}` itself would have its earlier commits treated as inherited, but the asset check still keeps them on disk.

**References:** [dev-env#1827](https://github.com/brownm09/dev-env/issues/1827).
