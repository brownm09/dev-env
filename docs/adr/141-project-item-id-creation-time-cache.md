# ADR-141 — Cache Project-Board Item IDs at Creation Time, Look Up Live Only on a Miss

**Date:** 2026-08-26 (amended 2026-11-05, 2026-11-06)
**Status:** Accepted
**Tags:** hooks, post-tool-use, github-project, graphql, rest-api, caching, reconcile-project-board, performance

---

## Context

Root `CLAUDE.md` → `## GitHub Project` documents a recipe for resolving a GitHub Projects v2 item
ID from an issue/PR number (e.g., to move Status in a later session). Before this ADR, that recipe
fetched **all** ~719 board items (`gh project item-list 3 --owner brownm09 --format json --limit
1000`) and discarded every one but the match — for a single-item lookup. GraphQL bills by query
cost, and this repo has 9+ filed GraphQL-exhaustion issues ([dev-env#999](https://github.com/brownm09/dev-env/issues/999),
[#899](https://github.com/brownm09/dev-env/issues/899), [#769](https://github.com/brownm09/dev-env/issues/769),
[#773](https://github.com/brownm09/dev-env/issues/773), [#882](https://github.com/brownm09/dev-env/issues/882),
[#886](https://github.com/brownm09/dev-env/issues/886), [#888](https://github.com/brownm09/dev-env/issues/888),
[#897](https://github.com/brownm09/dev-env/issues/897), [#1008](https://github.com/brownm09/dev-env/issues/1008)).

[dev-env#1057](https://github.com/brownm09/dev-env/issues/1057) is deliberately **not** filed as
the proven root cause of any specific exhaustion event — an earlier attempt at that attribution
could not be substantiated (the first budget reading taken was already post-call, with no
before-figure, and this machine's canonical checkout is shared by concurrent sessions drawing on
the same bucket). It rests only on the narrower, independently-verifiable claim: a full-board
fetch is the wrong shape for a one-item lookup, regardless of what else is consuming budget.

Investigation found three real consumers of this exact pattern (full fetch + linear scan for one
item), and one legitimate full-sweep consumer that must be left alone:

- The root `CLAUDE.md` recipe itself (the one dev-env#1057 named).
- `claude/scripts/get-project-item.sh` — a reusable script wrapping the identical pattern; it does
  **not** already solve the problem, despite dev-env#1057's hope that it might.
- `claude/scripts/post-pr-merge-project.py`'s `find_project_item()` — not named in the original
  issue at all. Runs the identical full fetch on **every PR merge** (to move the linked board item
  to Done), making it the highest-value fix of the three: fully automatic, no session judgment
  involved in whether to pay the cost.
- `claude/scripts/reconcile-project-board.py` is a **genuine** full-sweep consumer (open issues vs.
  board issues set difference, missing-required-field scan across every item) with its own
  `is_truncated()` guard already in place. Its core fetch is explicitly **not** narrowed by this
  ADR.

Separately, `post-tool-use.py` already computes a newly-created item's ID via `_gh_project.py`'s
`add_to_project()` and has, until now, only printed it to stderr for the session to manually copy
— never persisted it, even though every later lookup for that same item pays the full-fetch cost
again.

**Population-gap constraint (ADR-053):** `post-tool-use.py` never fires in background/`spawn_task`
sessions — an upstream Claude Code harness limitation, not something this repo's hooks can work
around. This repo uses background sessions heavily (240+ pending tiles at time of writing). Any
design that seeds a cache *only* at `post-tool-use.py`'s creation-time hook would have a large,
permanent population gap for exactly the sessions most likely to need a later lookup — a tile
session that files an issue, does work, and later needs to move its own item's Status.

## Decision

`_gh_project.py`'s `add_to_project()` — already the single shared choke point for `gh project
item-add`, used by both `post-tool-use.py`'s hook-triggered adds and `reconcile-project-board.py`'s
orphan-add step (ADR-073) — best-effort-caches every item ID it successfully creates, keyed by the
issue/PR number parsed from the URL it was already given. One change covers both creation paths
with no signature change at either call site.

1. **Cache format.** A single flat JSON dict at `C:/Users/brown/.claude/scratch/project-item-cache.json`,
   keyed `"<project-owner>/<project-number>|<owner>/<repo>#<number>"` → `"<item-id>"`, with both
   the project-owner and repo halves lower-cased. Not per-issue-sharded like engineering-journal's
   tile shards — this is small and mostly-append, not a high-concurrency multi-writer system.
   **The project board is part of the key, not just the repo** (a design correction from an
   /review pass on this PR — see "What changed after review" below): this repo alone already
   reconciles more than one real board (dev-env's own #3 and lifting-logbook's #2 — root
   `README.md`'s routine table), and `get-project-item.sh`/`reconcile-project-board.py --scan-dir`
   both accept a different project per invocation/repo, so a key built from repo+number alone
   could silently return one board's answer for a lookup meant for another. Lower-casing means the
   four independent writers (a parsed URL, `content.repository`, a hand-typed `hook-config.json`
   value, and shell/env CLI input) agree on a key regardless of which casing convention their
   source used.
2. **Atomic write, single-entry or batched.** Per-process tmp file + `os.replace` swap, copying
   `_hookutil.py`'s `record_heartbeat()` idiom exactly, including cleaning up the tmp file on a
   failed write (not just a successful one). Every cache function is best-effort and never raises
   — a cache miss or a failed cache write must never be indistinguishable from, or turn into, an
   `add_to_project` failure. A `PROJECT_ITEM_CACHE_PATH_OVERRIDE` env var, checked at call time
   (not import time), lets tests redirect every cache function to a throwaway path, mirroring
   `HOOK_HEARTBEAT_DIR_OVERRIDE` — including its override-beats-explicit-parameter precedence.
   `write_item_cache_entries` writes an entire batch (a board sweep's worth of items) in **one**
   read-modify-write, not one call per item — looping the single-entry writer over hundreds of
   items would widen the accepted "a concurrent write can lose one entry" race into "a concurrent
   write can lose entries for the sweep's entire duration."
3. **Opportunistic full backfill, gated behind `--dry-run`.** `reconcile-project-board.py`'s
   `_reconcile_repo()` already fetches every board item for its legitimate set-difference sweep.
   When not a dry run, it also batch-writes every fetched item's `(repo, number) -> id` into the
   same cache — keyed by each item's own `content.repository`, not the single repo being
   reconciled, since a shared board can carry items from other repos too (ADR-070, `--scan-dir`).
   This piggybacks on a fetch the script already pays for (zero additional `gh` calls) and closes
   the ADR-053 population gap: any item created by a background session, or via the documented
   manual fallback, gets backfilled the next time this script runs — regardless of how it was
   created. Gated behind `not dry_run` so `--dry-run`'s documented "reports without adding
   anything" contract has no local-state exception.
4. **Fallback stays the existing full fetch, gated behind a cache miss, filtered by repo.**
   `get-project-item.sh` and `post-pr-merge-project.py`'s `find_project_item()` both check the
   cache first (zero `gh` calls on a hit — `get-project-item.sh` never string-interpolates a
   value into the `node -e` source it runs for this; everything travels through `process.env`) and,
   only on a miss, run the same full `--limit 1000` fetch, filtered to matches whose
   `content.repository` equals the repo being looked up (a board carrying more than one repo can
   otherwise return, and now persist, a same-numbered item from the WRONG repo) — writing the
   result back into the cache so a repeat lookup hits. This is never a regression from current
   behavior: the worst case (a cold cache) costs exactly what every lookup already cost before
   this ADR.
5. **Caller-driven eviction on confirmed failure.** `evict_item_cache_entry` lets a consumer that
   just used a cached ID and had it fail (`post-pr-merge-project.py`'s `move_to_done` returning
   false) remove that entry, so the next lookup is a genuine miss instead of repeating the same
   dead answer forever. The cache module itself cannot detect this on its own — a cache hit is
   specifically the path that skips the live call that would reveal an item was removed from the
   board — so detection is necessarily the consuming caller's job, at the one point that already
   knows the ID didn't work.
6. **The root `CLAUDE.md` recipe now points at `get-project-item.sh`** instead of duplicating the
   inline fetch-and-scan pattern — the script now implements it correctly, so there is exactly one
   place to keep in sync instead of two. The manual-fallback recipe (used when the automatic hook
   didn't fire) also writes its computed item ID into the cache, under the same project-scoped key
   format, before finishing.

**What changed after review.** A `/review` pass on this PR (two independent subagent analyses,
correctness/security and reliability/performance/maintainability) found the first implementation's
cache key omitted the project board entirely, its two fallback scans (bash and Python) had no
same-repo filter before accepting a match, the backfill's per-item writes widened its own
documented race window by roughly two orders of magnitude, there was no invalidation path for a
board item removed after being cached, the bash side built `node -e` source text by direct string
interpolation, and the CI workflow's own lack of a `gh` token meant the new hermetic cache-hit test
could never actually gate anything there — its own network-preflight `skip()` discarded any prior
failure unconditionally. All of the above (points 1–5, plus the `skip()` fix in
`test-get-project-item.sh`) are the result of that pass, not the original design; this ADR
describes the design as it actually shipped, not as first drafted.

**Why cache-primary / fetch-fallback inverts ADR-076's live-primary / cache-fallback shape.**
[ADR-076](076-live-fetch-project-hook-single-select-options.md) decided the opposite precedence for
a *different* kind of cached data — a `single_select` field's *options* — because a live fetch
there is cheap (a handful of field options) and the options genuinely can change (an
`updateProjectV2Field` mutation regenerates all option IDs). Here the situation is inverted on both
axes: the *naive live path itself* is the expensive thing this ADR exists to avoid, and a project
item's ID is immutable for the life of that item on the board — it can never go stale the way
options can, so a cache entry is either correct or absent, never wrong. That asymmetry is why the
cache is the primary path here and the live fetch is the fallback, rather than the other way
around.

**Why not eliminate GraphQL entirely (distinguishing from ADR-018 Amendment 1).**
[ADR-018](018-reconcile-open-prs-hook.md) Amendment 1 rejected a GraphQL-fallback design for a
different per-PR lookup, reasoning "a fallback still spends the quota it was introduced to
protect... on every healthy session" — and could do this because a REST equivalent existed for PR
state. That move is unavailable here: GitHub Projects v2 has **no REST API surface at all**
(confirmed in root `CLAUDE.md`'s own "GraphQL-only, no REST fallback" note, citing
[dev-env#769](https://github.com/brownm09/dev-env/issues/769); wrong, see Amendment 1). The lever available to this design
is avoiding *redundant* GraphQL calls via a cache, not eliminating GraphQL calls the way ADR-018
Amendment 1 did — a fallback that only fires on a genuine miss does not "spend the quota it was
introduced to protect" on a healthy (cache-hit) session, since it never runs at all in that case.

**Why not also implement narrow-`--limit`-first-then-paginate** (the other candidate direction
dev-env#1057 named). Its correctness would depend on an unverified assumption about `gh project
item-list`'s sort order — GitHub Projects v2 items are not documented as sorted by creation time or
content number, so a small-limit-first probe could still force a full paginated walk for an older
item, in the worst case barely better than today. Once the cache handles the common case (looking
up an item this same interactive session, or a recent background session via the reconcile
backfill, just created), the added complexity and correctness risk of also implementing pagination
isn't justified — the fallback keeps today's known-correct full fetch instead.

**Why `reconcile-project-board.py`'s core fetch is not narrowed.** It is a genuine, already-guarded
full-sweep consumer (`is_truncated()`), not a mis-implemented single-item lookup. The three fixed
consumers above are all "look up one item, fetch everything" bugs; this script's whole job is
compute a set difference across every item, which structurally requires fetching every item.

## Consequences

- The common case — look up an item this session, or a recently-active background session, just
  created — costs zero `gh` calls instead of a ~719-item fetch, and does so correctly even when
  more than one project board or more than one repo is in play.
- `reconcile-project-board.py`'s already-necessary sweep now also fully backfills the cache in one
  batched write (including pre-existing items that predate this ADR), closing the ADR-053
  population gap without any additional `gh` calls, and without widening its own documented
  concurrency-race window past a single entry.
- `get-project-item.sh` gains a genuinely new, deterministically-testable no-network cache-hit
  behavior — provable (not just assumed) by pointing `gh`'s own `GH_CONFIG_DIR` at an empty
  directory during a test and confirming the script still succeeds (see
  `claude/scripts/tests/test-get-project-item.sh`'s Test 0) — and the same test file's `skip()` can
  no longer discard a Test 0 failure, so this proof actually gates the file's own CI run (which has
  no `gh` token and would otherwise skip straight past it). *(2026-12-15, dev-env#1685: the live
  lookups and `skip()` moved to `test-get-project-item-live.sh`. `test-get-project-item.sh` now holds
  only hermetic tests and never skips, so Test 0 still gates CI.)*
- A cached ID that stops working (the underlying board item was removed) self-heals on the next
  use instead of being served forever: the consumer that discovers the failure evicts the entry.
- One new shared-module test file, `claude/scripts/tests/test_gh_project.py` (Testing index item
  99 — `_settings_sync` claimed 98 via an unrelated PR that merged mid-session), plus additive test
  coverage in `test_reconcile_project_board.py` (item 29), `test-get-project-item.sh` (item 6), and
  `test_post_pr_merge_project.py` (item 14, including a `_match_item_in_list` extraction so the
  repo-filter fix is unit-tested without mocking `gh`). `test_post_tool_use.py` (item 12) needed no
  change — no existing case asserted anything about `item_id` persistence.
- Root `CLAUDE.md`'s duplicated inline recipe is removed in favor of pointing at
  `get-project-item.sh`, so there is exactly one implementation to keep correct; its manual-fallback
  recipe's own regex is now required to match `_gh_project.py`'s `_ISSUE_URL_RE` exactly (an
  /review-caught divergence — the original inline copy lacked the trailing `/?$` anchor).
- No new required configuration. The cache degrades gracefully to today's exact behavior (a full
  fetch every time) if the cache file is ever lost, corrupted, or unreadable — every cache function
  treats those cases identically to a cold miss, including a value of the wrong JSON type under an
  otherwise-valid key.

**Family:** [ADR-053](053-posttooluse-hooks-inert-in-background-sessions.md) (the population-gap
constraint this design's backfill answers), [ADR-068](068-reconcile-project-board-orphan-issues.md)
/ [ADR-070](070-reconcile-project-board-scan-dir.md) (the sweep the backfill piggybacks on),
[ADR-073](073-shared-worktree-canon-gh-project-modules.md) (the shared `_gh_project.py` module this
extends), [ADR-076](076-live-fetch-project-hook-single-select-options.md) (the inverted
live/cache-precedence precedent), [ADR-018](018-reconcile-open-prs-hook.md) (the distinguished
counter-precedent on eliminating vs. reducing GraphQL calls).

## References

- [dev-env#1057](https://github.com/brownm09/dev-env/issues/1057) — the motivating issue.
- [GitHub CLI manual — `gh project item-list`](https://cli.github.com/manual/gh_project_item-list) /
  [`gh project item-add`](https://cli.github.com/manual/gh_project_item-add) — the commands this
  ADR reduces the call volume of, not the call shape of.
- [GitHub REST API — Projects (classic)](https://docs.github.com/en/rest/projects) vs.
  [GitHub GraphQL API — ProjectV2](https://docs.github.com/en/graphql/reference/objects#projectv2) —
  confirms Projects v2 (used here) has no REST surface, unlike the classic Projects API GitHub
  deprecated; this is why a cache, not a protocol switch, is the available lever. (Wrong as of
  Amendment 1 below.)

## Amendment 1 (2026-11-05, dev-env#1239) — Projects v2 does have a REST API

This ADR says Projects v2 has no REST API, and gives that as the reason a cache, not a protocol
switch, was the available lever. That premise is wrong today. GitHub documents REST endpoints for
[Project items](https://docs.github.com/en/rest/projects/items) (add, list, read, update) and
[Project fields](https://docs.github.com/en/rest/projects/fields). On 2026-11-05 a session whose
`gh project item-edit` had failed with a GraphQL rate-limit error set Status over REST instead. A
later session then added items and set fields the same way, confirmed by reading the items back
and by the `X-RateLimit-Resource: core` response header. Whether the API was missing when dev-env#769 was filed, or that session just didn't find
it, wasn't established.

**The decision stands.** The cache still saves a full-board fetch for the `gh project` commands,
which remain the default, and a cache hit still costs zero calls. What changes is the rejected
alternative: "why not eliminate GraphQL entirely" can no longer be answered with "that move is
unavailable." It is available and hasn't been evaluated. The cached values are node IDs, which the
REST endpoints don't accept, so moving the hooks to REST would also change what the cache stores.

For now, REST is the documented manual fallback when GraphQL rejects a call, in the root `CLAUDE.md`
GitHub Project section.

## Amendment 2 (2026-11-06, dev-env#1246) — a cache miss no longer fetches the whole board

This ADR kept a full `gh project item-list --limit 1000` as the fallback on a miss, on the reasoning
that a fallback which only fires on a miss doesn't spend quota on a healthy session. That underrated
how often misses happen and what each one costs. `item-list` always asks for `fieldValues(first:
100)`, which GitHub prices at 101 points per 100 items, so one fetch of the 900-item board costs about
1,011 points. `test-get-project-item.sh` empties the cache on purpose and forced two such fetches per
attempt, in every suite run, and that exhausted the shared budget on 2026-11-05
([dev-env#1238](https://github.com/brownm09/dev-env/issues/1238)).

**The cache stays, and so does its scoping by board.** Only the fallback and the sweep's query change,
each priced with `rateLimit(dryRun: true)`:

| # | Caller | Before | After |
|---|---|---|---|
| 1 | `get-project-item.sh` and `post-pr-merge-project.py` on a miss | about 1,011 points | 1 point: `issueOrPullRequest { projectItems }` for that one issue or PR, filtered on board number and owner |
| 2 | `reconcile-project-board.py`'s sweep of this board | about 1,011 points | about 10 points: 1 per page |

This ADR's rejected "narrow `--limit` first, then paginate" depended on `item-list`'s unverified sort
order. The single-item query doesn't: it starts from the issue and asks which boards it's on. Nobody
evaluated that shape when this ADR was written.

**Why the sweep still fetches every item, and why this ADR's reasoning for it holds.** Its set
difference needs them all. What it didn't need was every field of every item. It does read field
values, for the missing-required-field report, so it asks for the required fields by name through
`fieldValueByName`, normalized to the item shape its helpers already read. Paging until GitHub says
there are no more also retires the `--limit 1000` cap this board, now past 900 items, was approaching.

`fieldValueByName` is stricter than the old read in two ways: it matches names exactly (live, `impact`
came back null where `Impact` read High), and the query reads only text and single-select values, the
two types this repo's hooks handle. Either would quietly report every open issue as missing the field,
so the same query also asks for each required field's definition, and a name or type it can't read
fails that repo's sweep with an error naming the field.

**Failure behaviour.** The query starts from the issue, so its response can mention boards the caller
doesn't care about. Both lookups therefore look for the wanted item first, and an error about another
board doesn't stop them finding it. Without the item, `get-project-item.sh` exits 1 with `no item found`
for a `NOT_FOUND` response or no matching board, and 2 for any other `gh` failure. gh exits 1 for nearly
every failure, so passing its code through would have made a rate limit look like an absent item.
`post-pr-merge-project.py` still returns `None` when it finds nothing, as it did before.

**Parity check, 2026-11-06.** The new sweep and a real `item-list` of the Dev Env board, taken seconds
apart, agreed on every item's type, number, URL, repository, Impact and Why, apart from two issues
another session was creating at that moment (#1259 and #1260).

This also amends [ADR-068](068-reconcile-project-board-orphan-issues.md), which names
`gh project item-list` as the sweep's board read.
