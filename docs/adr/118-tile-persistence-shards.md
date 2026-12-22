# ADR-118: Persist Tile Payloads as Journal Shards and Re-Surface Them After a Restart

Date: 2026-07-22
Status: Accepted
Tags: tiles, spawn-task, persistence, shards, journal, hooks, UserPromptSubmit, crash-recovery, mcp, foreground-ui, claude-facing, adr-046, adr-053, adr-056, adr-057, adr-094, adr-098, deletion-advisory, git-status, adr-119, adr-131, retro-chain

## Context

A `spawn_task` tile is the one-click control for starting a follow-up session. It is also
ephemeral by construction. ADR-094 records the three harness facts that bound it: chip IDs
are not persisted across app restarts, there is no URL that links to a spawned session, and
no non-destructive API reports whether a chip was clicked (`dismiss_task` reveals it only by
consuming it).

The consequence: if Claude crashes or the app restarts before the user clicks a chip, the
chip is gone. Before this ADR there was **zero on-disk tile state anywhere** in dev-env — a
repo-wide search for the tile payload fields (`prompt`, `tldr`, `cwd`) returned nothing. The
only durable artifact was the paired GitHub issue that ADR-094 already requires. That issue
preserves the *follow-up*, so nothing is truly lost, but it does not preserve the *chip*:
recovery means finding the issue and manually restarting, which is exactly the friction the
tile existed to remove.

The user asked whether tile content could be stored on disk "as is done with journal
information," so that a single process could respawn tiles after a crash.

**The first half of that is straightforward; the second half is not possible.** Two harness
constraints, established by investigation across the hook and routine surface:

1. **`spawn_task` is an MCP tool callable only by Claude inside a session.** Nothing in this
   repo calls it. Every existing tile mechanism — `post-merge-tile-checkpoint.py`,
   `stop-tile-enumeration-gate.py` — only *detects* a call in the transcript or *emits text
   reminding Claude* to make one. There is no scripting path to the tool.
2. **The chip only renders in a foreground UI.** ADR-053 documents that a background/SDK-
   launched session can call `spawn_task` while the chip silently never appears, and
   identifies that launch class as the common factor. Scheduled routines run in exactly that
   class, so the obvious "nightly process re-spawns pending tiles" design would produce no
   chips even if it could reach the tool.

So a headless daemon is ruled out on two independent grounds. What *is* available is the
pattern the journal already uses for open PRs: persist per-item state to disk, then
re-surface it to Claude at a session boundary via a hook's exit-0 stdout, and let Claude act
on it. `reconcile-open-prs.py` (UserPromptSubmit) and `post-compact.py` (PostCompact) are
that pattern in production today for `sessions/<project>/open-prs/<N>.json`.

## Decision

Persist tile payloads as **per-tile journal shards** and re-surface un-activated ones at the
next session start, where Claude — the only actor that can — re-spawns them.

**Shard.** `sessions/<project>/tiles/<issue-number>.json`, one JSON object, keyed by the
paired GitHub issue number. Issue-per-tile (ADR-094) guarantees the issue exists, and it
doubles as the reconciliation key. `<project>` is the tile's **target** project (from its
`cwd`), not the spawning session's, so tiles land in their respective projects. Seven
required fields (`TILE_REQUIRED_FIELDS` in `_journal_schema.py`): `issue`, `url`, `title`,
`tldr`, `prompt`, `cwd`, `spawned`. The middle four are the `spawn_task` arguments —
together they are what makes an *exact* re-spawn possible.

`stub` is **optional**, unlike its open-PR counterpart. An open-PR shard is always written by
a session that also writes a stub; a tile is not, because the tiling rule fires the moment a
follow-up is identified while the stub triggers are PR-open / PR-merge / report-generation. A
session that tiles something in passing legitimately writes no stub, and requiring the field
would force it to invent one. When present it is **project-qualified**
(`sessions/<project>/…stub.md`, the manifest convention) rather than the open-PR shard's bare
filename — the shard is filed under its *target* project, so the spawning session's stub may
live under a different one and a bare filename would not resolve. Mechanically enforced at
write time: `malformed_tile_fields()` flags a present-but-unqualified `stub`
([ADR-081](081-write-time-journal-shard-validation-hook.md) Amendment 3, dev-env#907).

**The payload must be serialized, never interpolated.** `prompt` is free prose — the entire
`spawn_task` prompt — which makes the `echo '{...}' > file` idiom the other shards use unsafe
here in three ways, two of them silent: a `"` or a Windows `\` path yields invalid JSON that
the reader skips without a word (losing the payload exactly when a restart needs it), and an
apostrophe closes the shell's single-quoted string so following metacharacters execute. Tile
prompts routinely quote text Claude did not author — issue bodies, `gh` output, error text.
The documented recipe therefore pipes the prose through a quoted heredoc into a JSON
serializer, and `mkdir -p` precedes it (`tiles/` does not exist until a project's first tile,
and the reader deletes it again whenever the last shard is pruned).

**`task_id` is deliberately not stored.** A chip ID is dead after restart, so persisting one
saves a value that is worthless precisely when the shard is needed. This is ADR-094's
rejected "task_id record only" alternative, and it stays rejected. Mechanically enforced at
write time: `malformed_tile_fields()` flags a present `task_id`
([ADR-081](081-write-time-journal-shard-validation-hook.md) Amendment 3, dev-env#907).

**Writer.** Claude writes the shard immediately after each `spawn_task` call, per a rule in
`claude/CLAUDE.md` — exactly parallel to "opening PR #N writes `open-prs/<N>.json`". This
matches the established division of labour: no script writes journal shards; hooks only
read, surface, and delete them. A hook-based auto-write is not available anyway, since
`settings.json` PostToolUse matchers cover `Bash|PowerShell|Write|Edit` and not MCP tools,
and PostToolUse is inert in background sessions (ADR-053).

**Reader.** `reconcile-pending-tiles.py`, a `UserPromptSubmit` hook modeled on
`reconcile-open-prs.py`: once per session via a sentinel, walk `sessions/*/tiles/*.json`,
reconcile each against `gh issue view`, `unlink` shards whose issue is `CLOSED`, keep the
rest, and emit a compact index on **stdout at exit 0** (the channel that is model-visible on
that event — getting this backwards is the ADR-098 failure mode). It surfaces the *index*,
not the payloads; Claude reads a shard for the full prompt only when actually re-spawning,
keeping turn-1 context small.

**The reader must validate `url` before it reaches `argv`.** `url` is git-committed,
cross-machine, and (until dev-env#870) unvalidated at write time, yet the reader parses it to
derive `--repo` for `gh`. The precedent it would otherwise copy — `reconcile-open-prs.py` —
splits the URL path with no host or character check. That is tolerable for open PRs but not
here, because the tile reconciler's remove branch **unlinks the shard**: a mis-resolved lookup
returning `CLOSED` destroys the payload. `gh --repo` also accepts a `HOST/OWNER/REPO` form, so
a crafted path can aim it at another host with the user's credentials. The reader must require
`netloc == "github.com"`, match owner/repo against `^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$`, take
the issue number from the filename rather than the URL, and **skip-and-keep** — never unlink —
when any check fails.

**Shared reader, not a copy.** `_journal_shards.py` generalises to `iter_numeric_shards`,
with `iter_pr_shards` and `iter_tile_shards` as named delegations, and `shard_pr_number`
retained as an alias of a generic `shard_number`. ADR-057 extracted that module precisely
because two copies of "glob, keep numeric stems, sort numerically, parse tolerantly" had
already drifted (lexical vs. numeric sort). Adding a second shard kind by copying the reader
would have recreated that bug on schedule.

## Consequences

- A crash or restart no longer costs the chip. The next session surfaces the pending tile
  and Claude can re-spawn it with the original prompt and cwd.
- Tile prompts become git-committed content in the engineering-journal repo. That is no
  different in kind from stubs, which already carry full session content, but the standing
  rule applies: no secrets in tile prompts.
- One `gh issue view` per pending tile on the first prompt of a session. Bounded by a
  per-run call cap; worth watching if tiles accumulate.
- **"Un-activated" is an approximation, and this is the honest limitation.** Because no
  non-destructive API reports whether a chip was clicked, the hook infers "still pending"
  from "issue still open." A tile whose work already started but whose issue is open will be
  re-surfaced. The mitigation is a `list_sessions` title/branch check before re-spawning —
  the same best-effort "started" heuristic ADR-094 already documents for the tile-table
  Status column. It reduces the false positive; it does not eliminate it. The worst case is
  a duplicate chip the user dismisses, which is strictly better than the lost tile this ADR
  exists to prevent.
- The store is opt-out-able by construction: shards are inert data, and unwiring the hook
  from `settings.json` disables the feature without migration.

## Alternatives considered

- **A headless process that re-spawns tiles.** The literal request. Rejected as impossible,
  not merely undesirable: `spawn_task` is reachable only from inside a session, and the chip
  requires a foreground UI (ADR-053). Recording this here so the idea is not re-proposed.
- **Reuse the GitHub issues alone — no payload store.** Query open "tiled" issues at session
  start and rebuild from the issue body. Lighter, and works via `gh` in more session types.
  Rejected because re-spawn would reconstruct an approximation of the prompt rather than
  restoring the original, and the issue body is written for a human reader, not as a spawn
  payload. The issue remains the durable *anchor*; the shard is the durable *payload*.
- **Do nothing — document the recovery path.** Defensible, since issue-per-tile already
  prevents information loss and only convenience is at stake. Rejected because the
  convenience *is* the feature: ADR-046 and ADR-113 both rest on the claim that the chip is
  strictly lower-friction than a manual restart, and a chip that evaporates on restart
  undercuts that in exactly the situation (a crash) where restarting is most costly.
- **Key the shard by `task_id` or a generated UUID.** Rejected: `task_id` is dead after
  restart, and a UUID would need a side table to reach the issue. The issue number is
  already unique, already required, already meaningful, and already queryable.
- **Store shards under `~/.claude/scratch/`.** Rejected: scratch holds per-session sentinels
  that are swept at 30 days and is not version-controlled. Tile shards need to survive a
  restart and be visible across sessions, which is what the journal repo already provides.

## Follow-ups

**Phasing.** This ADR records the whole decision; it ships in three PRs under dev-env#867.
The shard format, `_journal_shards` generalisation, and the `claude/CLAUDE.md` write rule land
first (dev-env#868). Until the reader merges, shards are written but never pruned or
surfaced — dormant, not wrong.

- `reconcile-pending-tiles.py` — the `UserPromptSubmit` reader described above, plus the
  matching `post-compact.py` read (dev-env#869).
- Enforcement (dev-env#870): tile-shard validation in `journal-shard-write-advisory.py`, and
  a fifth `stop-tile-enumeration-gate.py` trigger for a `spawn_task` call with no
  corresponding shard write.
- If the harness ever exposes a non-destructive "was this chip activated" query, replace the
  issue-state approximation with it and delete the duplicate-chip caveat above.

## Amendment 1 (2026-07-22, dev-env#869) — batched lookup; two further URL checks

Two things changed when the reader was actually built. Both are recorded here because they
contradict text above rather than merely elaborate it.

**The per-tile `gh issue view` is replaced by one `gh issue list --state all --json
number,state` per repo.** The Consequences section above says "One `gh issue view` per
pending tile on the first prompt of a session. Bounded by a per-run call cap." That is the
wrong shape, and specifically wrong at the moment it matters most: shards accumulate
un-pruned across the entire window between PR1 and this reader, so the *first* prompt after
the reader lands faces every tile ever written — exactly when a per-shard lookup is most
expensive. A per-run cap does not fix that; it just truncates. Batching per repo makes cost
scale with repo count instead, which is bounded by how many projects exist rather than by
how long the feature lay dormant. A wall-clock budget replaces the call cap, so a slow `gh`
degrades to "some repos unresolved, all kept, and said so" instead of the hook being killed
mid-flight and losing the whole index.

The transport is worth flagging: `gh issue list` is a GraphQL call, and this repo has
repeated, documented GraphQL exhaustion (dev-env#769, again during PR #872, and again during
this reader's own implementation session — measured at `graphql 0/5000` while REST `core`
sat at `4999/5000`). The hook fails safe there (every tile unresolved, every shard kept, the
message says so), so this is degradation rather than defect; moving the lookup to the REST
`core` bucket is dev-env#882. **→ Done; this paragraph is superseded by Amendment 3** (the
batching argument above it stands unchanged — only the transport moved).

**Two checks are added to the `url` validation the Decision section specifies.** The three
listed above (`netloc == "github.com"`, the owner/repo character class, issue number from the
filename) are necessary but not sufficient — both gaps were found by the validator's own
tests during implementation, not by review:

- a `netloc` check alone passes `ssh://github.com/o/r`, so the scheme must be `https`;
- `.` and `..` are spelled entirely from characters `^[A-Za-z0-9._-]+$` admits, so the regex
  alone accepts `https://github.com/../..` and hands `../..` to `gh --repo`.

Both fail closed (skip-and-keep), like every other check on that path. The host comparison is
also case-insensitive, since host names are case-insensitive
([RFC 3986 §3.2.2](https://www.rfc-editor.org/rfc/rfc3986#section-3.2.2)) — normalization
rather than a relaxation of the `== "github.com"` requirement.

The current-state record for all of this is
[`docs/REFERENCE.md` → Tile shards](../REFERENCE.md#tile-shards-sessionsprojecttilesissue-numberjson).

## Amendment 2 (2026-07-22, dev-env#870) — the shard trigger is session-global, not per-tile

The Follow-ups section above specifies "a fifth `stop-tile-enumeration-gate.py` trigger for a
`spawn_task` call with **no corresponding shard write**." The implementation cannot honour
"corresponding" and does not try; it fires only when a tile was spawned and **no** tile-shard
write is evidenced anywhere in the session. Two independent reasons, both discovered while
building it:

1. **A spawn cannot be matched to a shard.** `spawn_task`'s tool input carries `title`,
   `tldr`, `prompt`, and `cwd` — no issue number. The shard filename *is* the issue number.
   There is nothing in the transcript to join them on, so per-spawn correspondence is not
   merely expensive to compute but undetermined.
2. **Counting instead (N spawns ⇒ N shard paths) breaks on the documented recipe.** The write
   recipe pipes the prompt through a JSON serializer, and a session with several tiles
   naturally writes *one* script that emits all of them. That is not hypothetical: the session
   that shipped `reconcile-pending-tiles.py` wrote three shards from a single `py -3 <script>`
   call whose command text contained no `tiles/` path at all — the paths appeared only in the
   script's stdout. A counting gate would have blocked that session for work it did correctly.

The same observation forced the detector to scan **tool output**, not just tool inputs. Evidence
is accepted from a `Write`/`Edit` `file_path`, a Bash/PowerShell `command`, or Bash output.

Over-matching is the deliberate failure direction throughout — a stray `tiles/12.json` mention
that is not a real write merely means the trigger does not fire, whereas a missed real write is a
false block on a compliant session. This mirrors the session-global bar every other trigger in
that hook already uses (ADR-088's accepted limitation), and it still catches the failure the
enforcement phase exists to prevent: the *total* skip, where a chip is spawned and its payload is
never persisted at all.

The write-time half needed no such compromise: `journal-shard-write-advisory.py` validates a tile
shard's actual on-disk bytes, so it checks the full field set and flags a filename/`issue`
disagreement directly — including the consequence, since `reconcile-pending-tiles.py` treats such
a shard as corrupt and will never prune it.

## Amendment 3 (2026-07-22, dev-env#882) — the lookup moves to REST; two hazards it introduces

Amendment 1 flagged its own transport as a known weakness and named this as the follow-up:
`gh issue list` is a GraphQL call, and this repo has repeated, *measured* GraphQL exhaustion —
dev-env#769/#773 (project-board operations), again during PR #872, and again during the reader's
own implementation session at `graphql 0/5000` while REST `core` sat at `4999/5000`. An exhausted
bucket failed every lookup, so no shard was ever pruned and the pending-tile index filled with
already-finished tiles. The hook handled that safely — unresolved means *kept*, never unlinked,
and the message said so — so it was a degradation rather than a defect, but a total one, and it
landed on precisely the work the hook exists to support.

**`fetch_repo_issue_states` now reads `GET /repos/{owner}/{repo}/issues` over REST**, superseding
Amendment 1's transport paragraph (its batching argument stands unchanged — this is the same one
lookup per repo, on a different bucket). `core` is 5000/hr and near-untouched here, and it is
*not* what Projects v2 contends for: those operations are GraphQL-only with no REST surface at all
(dev-env#769), so taking this hook off the shared bucket helps both. (Correction, 2026-11-05:
Projects v2 does have a REST API, so "no REST surface" is wrong; the `gh project` commands still
spend GraphQL, and this decision stands. See
[ADR-141 Amendment 1](141-project-item-id-creation-time-cache.md), dev-env#1239.)

**REST-only, with no GraphQL fallback.** A fallback would add a second untested failure path and
double worst-case latency inside a hook that stalls the session's first prompt, to defend against
a `core` outage that has never been observed — and a `core` failure almost always means auth or
network is down, which GraphQL would not survive either. The conservative contract is unchanged
either way: any failure on any path still keeps the shard.

**Two REST-specific hazards, both silent, both deliberately relocated into pure code.** The
transport function is an untested subprocess boundary by this repo's fixture-only convention, so
leaving either rule inside it would have made both untestable — exactly the kind of bug a naive
test passes straight through. Both now live in a pure `issue_states_from_rows`:

- **REST models a pull request as an issue.** `GET /issues` returns both, distinguished only by a
  `pull_request` key; `gh issue list` filtered them server-side, which is why the original reader
  needed no such check. Issues and PRs share **one** number sequence per repo, so the hazard is
  not a collision between two live objects (that cannot happen): it is a shard whose number
  happens to name a PR, which without the filter resolves to that PR's state and is unlinked on a
  closed one. Key *presence* classifies, never its value — so if the payload projection ever
  changes shape, the failure direction is everything-unresolved-and-kept, not a mis-prune.
- **REST returns `state` lowercase** (`open`/`closed`) where GraphQL returned uppercase, and
  `should_remove_tile` compares `"CLOSED"` without case-folding. The predicate stays strict and
  the boundary normalises, rather than the reverse: a case-folding predicate would delete the one
  cheap regression pin that catches normalisation being dropped. Getting this wrong leaves the
  hook **inert** rather than fixed — fail-safe in direction, but a complete loss of pruning that
  nothing else reports. The test therefore runs raw REST rows all the way to the `unlink`, since
  a per-function assertion still passes when the normalisation is gone.

A third, smaller pure helper (`should_stop_paging`) bounds the walk: REST caps `per_page` at 100
where the GraphQL call took a single `--limit 200`, so pagination is now explicit. It stops on a
short page, on every requested number being resolved, or on a row below the lowest requested
number — the normal case is one page, a pending tile's issue being recent by construction. This is
why `lookup_states` now passes each repo's requested numbers to `fetch`. Per-page timeout and the
lookup budget are balanced so `MAX_ISSUE_PAGES * GH_CALL_TIMEOUT == LOOKUP_BUDGET_SECONDS`, which
makes one hanging repo exhaust the budget exactly and needs no bookkeeping inside the page loop —
strictly better than the previous 15s pairing, where a 15s hang left elapsed 15 < 20 and a second
repo's 15s call still started.

**One security note, in the improving direction.** ADR-118's `url` validation exists because
`gh --repo` accepts a `HOST/OWNER/REPO` form, making an unvalidated shard `url` a
credential-redirect primitive. Interpolating the validated repo into a REST *path* retires that
surface — `repos/<owner>/<repo>/issues` cannot name a host. Every check in `repo_from_issue_url`
stays regardless: it is still how the repo is derived, and defence in depth is free here.

---

## Amendment 4 (2026-07-23, dev-env#904) — the write recipe must prescribe `cwd`'s slash direction

**Closes:** [dev-env#904](https://github.com/brownm09/dev-env/issues/904)

Three tile shards written on 2026-07-23 (`sessions/dev-env/tiles/{898,899,900}.json`) carried
`"cwd": "C:Users<U+0008>rownGitdev-env"` — a value naming no directory. The full incident, the
validation layer added in response, and the two deliberate non-flags are in
[ADR-081](081-write-time-journal-shard-validation-hook.md) Amendment 2. What belongs *here* is
what it revealed about this ADR's own write recipe.

**The recipe guarded the wrong field.** The Decision section's rule is *"build the JSON with a
serializer, never `echo`"*, and it is justified entirely by `prompt`: free prose, so interpolating
it produces invalid JSON or escapes into the shell. That reasoning is correct and stays. But it
made `prompt` look like *the* hazardous field, when `cwd` is the other free-form one — and the
only one that is a Windows path. Switching from `echo` to a serializer satisfies the rule as
written while still corrupting `cwd`, because the hazard `cwd` faces is not shell *word* splitting
but the **string-literal layer of whatever language the serializer is written in**:

```
node -e "…JSON.stringify({cwd: "C:\Users\brown\Git\dev-env"})…"
                                    ^^      ^^      ^^
                          JS literal eats \U and \G, turns \b into U+0008
->  C:Users<U+0008>rownGitdev-env
```

The documented `py -3 -c` form never produced this — Python's literal parser *raises* on `\U`
rather than silently dropping it — so following the recipe exactly was already sufficient. Nothing
said so, and the global CLAUDE.md's `node -e` JSON idiom (the standing workaround for `jq` being
unavailable) actively points the other way. Two independent sessions reached for `node -e` and
produced the identical value on the same day.

**Amended rule.** `cwd` is written with **forward slashes** — `C:/Users/brown/Git/dev-env`, the
form the schema example in `docs/REFERENCE.md` already used. This is not a style preference: a
forward-slash path is valid on Windows, valid in JSON, and contains no character that any of the
escaping layers between a command line and `JSON.stringify` will consume, so it removes the
failure mode instead of validating for it. `docs/REFERENCE.md` -> Tile shards now states this
where the recipe lives, and generalises the never-`echo` warning from "`prompt` is prose" to
"no field crosses a shell-quoting boundary" — which is what the heredoc-fed `py -3 -c` form was
always for.

**Why the shard's payload is the thing at stake.** This ADR's premise is that the paired issue is
the *anchor* and the shard is the *payload* — the issue survives a crash, but only the shard makes
the re-spawn **exact**. `cwd` is one of the four `spawn_task` arguments that "exact" is made of,
and it is the one that decides *which repo the work happens in*. A corrupt `cwd` therefore does
not degrade the payload, it voids it: the re-spawn either fails outright or silently lands
somewhere else. Nothing downstream would ever have reported this — `reconcile-pending-tiles.py`
reads `url` and the filename, never `cwd`, and no compose-time gate reads tile shards at all —
which is why the validation half of the fix had to live in the write-time hook.

---

## Amendment 5 (2026-08-07, dev-env#958, dev-env#950) — orphaned shard deletions are surfaced and committed, mirroring ADR-119

**Closes:** [dev-env#958](https://github.com/brownm09/dev-env/issues/958),
[dev-env#950](https://github.com/brownm09/dev-env/issues/950)

**The gap.** The Decision section above says the reader "`unlink`s shards whose issue is
`CLOSED`" — a raw filesystem delete, never a git operation. Nothing before this amendment ever
committed that deletion. Verified live on 2026-08-07: three career-playbook tile shards
(`#1164`, `#1165`, `#1185`) sat as unstaged ` D` deletions in the shared engineering-journal
canonical, all paired issues independently confirmed `CLOSED`, one of them still uncommitted
roughly fifteen hours after its issue closed. The identical problem was already solved for a
*different* shard type — open-PR shards — by [ADR-119](119-day-rollover-draft-branch-and-orphaned-shard-deletions.md)
§3, whose reasoning transfers unchanged: every later session re-triages the same dirty paths, the
deletion is one `git restore` away from resurrecting a finished tile, and the committed branch
keeps listing the tile as pending until a compose reconciles it — which is exactly what inflated
the session-start "pending tiles" count this reader emits (84 pending, with a footnote that 14
could not be resolved, on the day this gap was found).

The gap was not just missing code; it was a genuinely ambiguous rule. dev-env#950, open since
2026-08-06, records two concurrent sessions reading `claude/CLAUDE.md`'s open-PR-shard commit
exemption on the *same day* and reaching *opposite* conclusions about whether it covered tile
shards — one left a set of tile-shard deletions alone as "not mine", the other independently
verified closure via `gh issue view` and committed them, both defensible readings of text that
only ever discussed open-PR shards. This amendment removes the ambiguity by extending the rule
explicitly, in `claude/CLAUDE.md`, rather than leaving each session to re-derive it.

**The decision.** `reconcile-pending-tiles.py` gains the identical four-bucket classification
model ADR-119 §3 already defined for open-PR shards: a `git status --porcelain -- sessions` scan
splits dirty tile paths into `deleted` (exact ` D`/`D ` porcelain codes only, never a
`"D" in status` substring test — that also matches `AD`/`RD`/`DD`/`DU`/`UD`, which are a
concurrent session's staged shard or a merge conflict, not post-closure bookkeeping) and `other`
(hands-off, a concurrent session's in-flight shard); each deletion's committed identity is
recovered via `git show HEAD:<path>` (the file is gone from the working tree) and its issue
re-confirmed live; the whole pass is suppressed while the canonical is mid-merge, where a partial
`git commit` cannot run and `git add` would silently resolve a conflict; and the hook never
commits — it is an advisory `UserPromptSubmit` hook that must fail open, it runs in a checkout
whose git index every concurrent session shares, and it would be committing onto whatever branch
the canonical happens to hold. None of that rationale is re-derived here; see ADR-119 §3 for the
full argument.

Two points are genuinely tile-specific, not a mechanical restatement of ADR-119:

1. **Bucket rename: `merged` -> `closed`.** An issue does not merge; it closes. This mirrors
   `should_remove_tile`'s own departure from `should_remove` (drop `MERGED`, since issues never
   have it).
2. **State re-confirmation is one `gh api repos/<repo>/issues/<n>` call per deletion candidate —
   deliberately never folded into the batched `fetch_repo_issue_states` the primary loop above
   uses.** That batch is a *recency-windowed* view: at most `MAX_ISSUE_PAGES` pages of
   `ISSUE_PAGE_SIZE` issues, sorted newest-created-first, stopping early once every wanted number
   resolves or the walk crosses the lowest wanted number. That design is sound for the primary
   loop because a *pending* tile's issue is recent by construction (Amendment 3's own reasoning).
   An *orphaned deletion* has no such guarantee: by definition it already survived at least one
   session without its commit landing, and while it sits uncommitted the repo keeps creating new
   issues — every one created pushes an already-resolved issue one position deeper into that
   window. Measured live at authoring time: career-playbook's issue numbers advanced from `#1164`
   to `#1185` in about fifteen hours, the same window one of the live orphaned deletions had
   already been sitting uncommitted. A deletion candidate resolvable via the batch at the moment
   of its original unlink can therefore silently fall outside it by the time this pass
   re-confirms it — resolving to `unverified` forever for exactly the oldest, most-needing-cleanup
   orphans, the identical trap `check_pr_state`'s docstring already names as the reason
   `reconcile-open-prs.py`'s own primary loop is per-item rather than batched. A dedicated
   single-item lookup has no such decay; its cost is bounded by `MAX_TILE_DELETION_PROBES` (10)
   regardless, and the live count on the day this was found was 3.

A third, smaller departure from `classify_deletions`: a shard's embedded `issue` field that is
simply **absent** is not treated as a mismatch, only one that is *present and disagreeing* with
the filename is. This matches `make_tile`'s own existing tolerance for on-disk shards (trust the
filename when nothing contradicts it) — the open-PR model's stricter no-`isinstance`-guard check
would otherwise treat every shard written before this amendment as unverified for no reason.

**Accepted budget tightness, not silently absorbed — corrected during `/review` (2026-08-08).**
The primary loop's own worst case is **not** `LOOKUP_BUDGET_SECONDS(20) + GH_CALL_TIMEOUT(10)`, and
an earlier draft of this amendment (and of the test that pinned it) asserted that equality against
`HOOK_TIMEOUT_SECONDS(30)` incorrectly. `lookup_states` only gates the **start** of each repo's
fetch against the budget (gate-the-start, not preempt-in-flight) — it does not re-check elapsed
time once a fetch is already running — so a repo whose fetch starts a moment before the budget
expires can still run its own full `MAX_ISSUE_PAGES * GH_CALL_TIMEOUT` (20s) to completion on top
of whatever earlier repos already consumed. The realistic worst case is therefore
`LOOKUP_BUDGET_SECONDS + MAX_ISSUE_PAGES * GH_CALL_TIMEOUT` (40s), which already **exceeds**
`HOOK_TIMEOUT_SECONDS` (30s) on its own, before this amendment's code ever runs — a pre-existing
condition this amendment did not introduce, only mis-stated in its first draft.
`/review`'s two independent subagents both caught the contradiction against this same test file's
pre-existing `test_page_budget_cannot_outrun_the_lookup_budget` (whose own worst-case definition is
`MAX_ISSUE_PAGES * GH_CALL_TIMEOUT`, not `+ GH_CALL_TIMEOUT` alone), which was verified directly
before the fix landed.

Given that, there is no fixed, positive slack the deletion-advisory pass can ever safely assume
exists to "borrow" from — the non-additive design in the first draft was solving for a slack that
was never actually there. The corrected design instead reacts to **actual elapsed time**:
`deletion_advisory_time_remains(elapsed_since_lookup)` gates the *entire* deletion-advisory pass
(not just probing) on whether at least `DELETION_ADVISORY_MIN_REMAINING_SECONDS` (10s — two
`GIT_CALL_TIMEOUT` calls' worth: the `git status` scan, plus `git branch --show-current` if there
is a closed bucket to recommend committing) plausibly remains against `HOOK_TIMEOUT_SECONDS`, given
how long the primary lookup already took. Below that floor, the whole pass — including the cheap
`git status` scan — is skipped rather than starting git plumbing with nowhere left to finish; only
the already-built primary pending-tile message is emitted. Once inside the pass, per-item probing
still carries its own local `TILE_PROBE_DEADLINE_SECONDS` (5.0s) deadline, now independent of
`LOOKUP_BUDGET_SECONDS` (a primary-loop-only constant that bears no fixed relationship to how much
of `HOOK_TIMEOUT_SECONDS` is actually left by the time probing starts). A non-blocking follow-up
still tracks widening `LOOKUP_BUDGET_SECONDS`/`GH_CALL_TIMEOUT` for real headroom in the primary
loop itself, which remains a larger, separately-reviewable change to already-shipped, tested
constants and out of scope here.

**Additional hardening from the same `/review` pass.** Three more findings from the two
subagents were folded into this amendment rather than filed separately, since each was a small,
mechanical, well-understood fix to code this amendment itself introduced:

- **Pre-seeding this session's own unlinks.** `partition_known_closed` splits a run's dirty
  deletions into ones `reconcile_tiles` already confirmed `CLOSED` moments earlier in the very
  same process (the common case: an issue closes, the primary loop unlinks its shard, and the
  same run's `git status` scan then finds it dirty) and genuine cross-session orphans that still
  need a live probe — the former are pre-seeded into the `closed` bucket directly, so probe budget
  goes only to shards this session does not already know the answer for.
- **Exception-safety around the probing call and the final message assembly.** The original draft
  wrapped the probing call in a bare `except Exception: pass`, which on failure left `deletions`
  entirely empty — silently dropping every detected deletion from the report rather than
  surfacing them as `unverified`. It also left `current_branch`/`format_deletion_message` unguarded
  after the probing block, risking the already-built primary pending-tile `message` if either
  raised (since `emit_advisory` can only be called once). Both are now caught explicitly: a
  probing failure routes the not-yet-classified paths to `unverified`, and the branch-lookup /
  formatting step has its own `try`/`except` defaulting to an empty deletion-advisory section.
- **Regex tightening and prose-injection guards.** `SAFE_TILE_PATH_RE` (and its
  `reconcile-open-prs.py` sibling, `SAFE_SHARD_PATH_RE`) used `\d+` and a bare `$` anchor; `\d`
  also matches non-ASCII digit characters that Python's `int()` — and so `shard_number` — accepts,
  and `$` tolerates one trailing newline. Both now use `[0-9]+` and `\Z`. Separately, the ready-
  to-run advisory command interpolated the live `git branch --show-current` output and the fixed
  `JOURNAL_REPO` path directly into prose; a new `_safe_branch_label` helper (mirrored in both
  files) replaces an unsafe branch name with a fixed placeholder before interpolation, and the
  `git -C` target path is now single-quoted.

**The CLAUDE.md rule.** A new bullet in `claude/CLAUDE.md`'s Engineering Journal → Stub file
workflow section, immediately after the open-PR shard exemption, states plainly that the
exemption **does** extend to tile shards and why — resolving dev-env#950's ambiguity by making the
scope explicit rather than leaving it to be re-derived per session.

**References:** dev-env#958, dev-env#950, [ADR-119](119-day-rollover-draft-branch-and-orphaned-shard-deletions.md)
§3 (the classification model reused unchanged), [ADR-056](056-per-session-sharding-journal-companion-files.md)
(the disjoint-per-file guarantee this reuses, one artifact type over).

---

## Amendment 6 (2026-08-09, dev-env#967) — optional `chain` field for retro-chain tiles

**Related:** [ADR-131](131-retro-chain-idempotent-refill.md), [dev-env#967](https://github.com/brownm09/dev-env/issues/967)

[ADR-131](131-retro-chain-idempotent-refill.md) builds a self-healing mechanism on top of this ADR's
shard model: a tile spawned as one link in a `retro-action` backlog-burn-down chain needs to be
recognizable as such, both by a human reading the shard and by `retro-chain-status.py`'s own
classification (which locates a repo's newest chain shard to decide whether its chain is still
alive). This amendment formalizes the field those tiles carry.

**The field.** An optional `chain` object, present only on a tile shard spawned by
`retro-chain-refill` or by a session following a CHAIN block another such tile carried forward:

```json
{"queue_issue": "https://github.com/brownm09/dev-env/issues/963", "seeded_by": "biweekly-retro 2026-08-08"}
```

`queue_issue` is the URL of the `retro-action`-labeled queue issue this link's item came from —
letting a human, or `retro-chain-status.py` itself, trace a chain link back to its source without
re-deriving it from `prompt` text. `seeded_by` is a free-text label naming which caller and which run
produced the link (`biweekly-retro <date>` or `retro-chain-backstop <date>`, per ADR-131's Decision
section) — the provenance trail ADR-131's own idempotency argument depends on being auditable after
the fact.

**Deliberately not added to `TILE_REQUIRED_FIELDS`.** The overwhelming majority of tile shards,
including every shard written before this amendment and most written after it, are not part of any
chain — an ordinary follow-up tile has no queue issue to reference and no chain to belong to. Adding
`chain` to the required set would make every non-chain shard newly invalid against
`missing_tile_fields`, for a field that is meaningless outside the one mechanism that populates it.
This mirrors this ADR's own precedent for `stub` (optional, for the parallel reason that not every
tile-spawning session writes one) rather than the precedent for the seven fields that make an exact
re-spawn possible, which really are universal.

**No new validation added in this amendment.** `_journal_schema.py` already has a precedent for
validating a present-but-malformed optional field's *shape*, not just its presence
(`malformed_tile_fields`'s `cwd` check, Amendment 4 above) — a natural extension would check that a
present `chain` is a dict with a string `queue_issue`. Left for a follow-up rather than bundled here,
matching this ADR's own established pattern of validation arriving reactively, after a real incident,
rather than preemptively for a field with none yet.

*Update 2026-08-26:* `cwd` is no longer the only field with a mechanical check. [ADR-081](081-write-time-journal-shard-validation-hook.md)
Amendment 3 (dev-env#907) extended `malformed_tile_fields` to also flag a present `task_id` and a
present-but-unqualified `stub` — see this ADR's own `stub`/`task_id` paragraphs above, each now
cross-referencing that amendment. `chain` is the one remaining optional field with no mechanical
check at all.

**References:** [ADR-131](131-retro-chain-idempotent-refill.md) — the mechanism this field supports;
[dev-env#967](https://github.com/brownm09/dev-env/issues/967) — tracking issue.

## Amendment 7 (2026-12-10, dev-env#1093) — two shards for one issue: the later spawn wins at compose

**Context.** This ADR keys a shard by issue number and assumes one tile per issue, but nothing
enforces that. On 2026-09-03 and 2026-09-04 two sessions each tiled career-playbook#1471, each
adding `tiles/1471.json` on its own draft branch. The 2026-09-04 compose (engineering-journal
PR #247) hit an add/add in `journal-compose-replay.sh`, which correctly refused to guess and
exited 2, so an unattended compose stopped for a judgement a person then made by hand: keep the
newer shard.

**Decision.** `journal-compose-replay.sh` resolves that one shape itself. When a path matching
`sessions/<project>/tiles/<N>.json` is changed on both sides and the 3-way merge fails, the side
with the later `spawned` date is kept (origin/main's on a tie or a missing date, since it is
already on disk), and the choice is printed on a `TILE_SHARD_KEPT=` line with a NOTE asking the
composer to name it in the PR body. Every other both-sides conflict still exits 2.

**Why the later spawn.** A shard is a complete one-shot record of how to restart a tile, not prose
to splice, so there is nothing to merge. The later one was written with more of the issue's
history in view, which is what happened in the incident. The paired issue is the same either way,
so the only loss is the older prompt's wording, and that stays in git history on the composed
draft branch.

**Alternatives rejected.** Keeping both, as `<N>.json` and a suffixed copy: readers key on the
filename being the issue number (the reconcile and re-surface hooks), so a second file would be an
invalid shard. Merging the JSON field by field: two prompts can't be merged meaningfully. Leaving
it manual: an unattended compose can't make the call, which is the failure.

**Not done here.** Stopping the duplicate when the second tile is written is
[dev-env#1554](https://github.com/brownm09/dev-env/issues/1554): the writing session can't see the
other draft branch's shard without reading remote branches.

## Amendment 8 (2026-12-10, dev-env#973) — no age expiry; a weekly sweep removes closed shards

A live check of all 673 shards on 2026-12-10, each against its own issue endpoint, found **no**
unresolvable shard (the class dev-env#973 was filed for; the 2026-08-27 URL repairs and write-time
validation cleared it), **68** shards whose issue was closed but which stayed on disk, and 605 open
(451 older than 60 days). The closed ones linger because `reconcile-pending-tiles.py`'s batched read
reaches only each repo's newest ~200 issue/PR numbers.

The user decided two things:

1. **No age expiry.** A shard whose issue is open is never removed for age. A confirmed-closed issue
   stays the only removal signal: the shard holds the only copy of the tile's prompt, and old open
   work is retired by closing its issue.
2. **A weekly sweep.** `claude/scripts/prune-closed-tile-shards.py` checks every shard's issue on its
   own and deletes only a confirmed CLOSED; a failed lookup, a bad `url` or a filename/`issue`
   mismatch keeps the shard and is reported. The `prune-closed-tile-shards` routine runs it every
   Sunday at 22:00 in a throwaway worktree of the journal's `origin/main` and lands the deletions
   through a merged PR, never touching the shared checkout (ADR-082 addendum).

The routine merges its own PR, unlike `biweekly-retro`, whose report the user reviews. Its PR holds
nothing but deletions of shards whose issue GitHub just answered CLOSED, which is the removal the
session hook already makes unreviewed; `journal-compose` self-merges its journal PRs on the same
reasoning. Leaving the PR for the user was rejected: it would turn a weekly chore into a weekly
review with no decision in it.

**Rejected:** archiving or deleting open-issue shards after 90 days (loses or hides live work);
running the sweep only by hand (the store drifts back); spreading the sweep across session starts
(the hook already takes about 24 of its 30 seconds on a 673-shard store).

## Amendment 9 (2026-12-11, dev-env#1554) — warn when a second shard is written for one issue

**Context.** Amendment 7 makes compose survive two shards for one issue, but by then the user may
already hold two cards for it and the older prompt is dropped. The writing session can't see the
other shard: it sits on another day's draft branch, which the shared journal checkout usually
hasn't fetched.

**Decision.** `journal-shard-write-advisory.py`, already wired on Write for tile shards, checks at
write time. When a Write's result says it *created* `sessions/<project>/tiles/<N>.json`, and only
when that path is in the journal checkout (`_journal_canon`'s root or one of its
`.claude/worktrees/`), the hook:

1. starts `git fetch --prune` of `main` and `draft/*` from origin into remote-tracking refs, with
   no credential prompt, no `FETCH_HEAD` write and no automatic gc, and waits for it at most
   8 seconds. A fetch still running then is left to finish, never killed: killing git while it
   updates refs can leave a `*.lock` file that breaks every later fetch in the shared journal
   checkout;
2. lists the 30 newest `origin/draft/*` refs not merged into `origin/main` (a merged draft's
   shards are whatever main now holds), by full ref name;
3. reads the shard's path on `origin/main` and those refs in one `git cat-file --batch` call.

All of it runs inside a 20-second budget. The hook's timeout rises from 10 to 30 seconds, the
wiring test's floor for a hook that spawns subprocesses; the same floor raises its budget inside
`hook-dispatch.py` for Bash and PowerShell calls to the 30-second default, although the check does
not run there. If any branch carries the shard, the advisory names the branches, the existing
`spawned` date and title, and says to keep one card. It is an advisory (exit 2 on stderr,
PostToolUse); nothing is blocked. A Write with `type: "update"` (the Write tool overwrites only a
file the session has read) or a result without `type` gives no advisory. Every git failure or
timeout gives no advisory, and so does a machine so loaded that the budget runs out: a duplicate
missed then is still resolved at compose by Amendment 7.

**Alternatives rejected.** Checking at `start_session`: no hook sees that call's issue number
reliably, and the shard write is the first checkable moment. Reading branches through the GitHub
API: it spends the shared rate limit for data git already has. Blocking the write: a deliberate
replacement tile is legitimate, and Amendment 7 already keeps the journal consistent. Skipping the
fetch: the checkout rarely holds other days' drafts, so the check would miss the case it is for.

**Limits.** A duplicate on a draft branch older than the 30 newest unmerged ones is not seen
(drafts compose daily). A session that deletes its own pushed shard and writes it again is warned
about its own copy. A fetch left running past its wait updates refs for the next check, not this
one.

## Amendment 10 (2026-12-22, dev-env#1112) — re-proposing on either machine: a helper and a start claim

**Context.** With a second machine as a full peer (dev-env#1107), a shard written on one machine is
read on the other. Its `cwd` is an absolute path from the writer (all ~420 shards used
`C:/Users/brown/Git/<repo>`, three pointed into a worktree), ~128 prompts embed `C:/Users/brown/...`
paths, re-proposing was done by hand, and the "already running?" check was `list_sessions`, which
sees only this machine.

**Decision.** `claude/scripts/tile-respawn.py <project> <issue>` prints one JSON object for a shard:
a `start_session` payload, the checks and a verdict. It never writes the shard and never runs the
claim.

1. **`cwd` is resolved for this machine at read time.** A `.claude/worktrees/<name>` path becomes
   its repo root (a new session takes its own worktree, so even a worktree that still exists is the
   wrong place); a path that exists is kept; the author's home is moved to this machine's; failing
   those, the clone under `~/Git` whose `origin` is the shard's repo; failing that, `null` and the
   `gh repo clone` command. The prompt's `C:/Users/brown` paths, in either slash direction, are moved
   too.
2. **The claim is a `tile-started` label on the paired issue, and the card's prompt makes it.** The
   prompt opens with the repo path and a step that reads the issue's labels, stops if
   `tile-started` is there, and otherwise creates the label (`gh label create --force`, idempotent)
   and adds it over REST (`gh api -X POST .../labels`, not GraphQL `gh issue edit`). The claim
   therefore happens when the work starts, on whichever machine starts it, not when a card is
   proposed.
3. **Checks before proposing.** The issue's state and labels (one REST call) and the repo's open
   PRs (one REST call). A PR counts as working the issue when its title names `#<issue>`, its branch
   carries the number as a segment, or its body has a non-negated closing keyword for it
   (`_closing_negation.closing_mentions`); a plain mention such as "filed #N" does not. Verdict, in
   order: `closed`, `claimed`, `pr-open` (exit 1); `unverified` when the state can't be read, then
   `ready` (exit 0). A missing or invalid shard exits 2.
4. **`reconcile-pending-tiles.py` marks a `[claimed]` row** from labels carried by the same REST
   responses it already reads (`_ISSUE_PROJECTION` and `_ISSUE_ITEM_PROJECTION` gain `labels`;
   `issue_labels_from_rows` parses them under the same PR-row rule), so the mark costs no call. Its
   hint, and `post-compact.py`'s, now name the helper.

**Remote Control probe (2026-12-22, ANGSTROM-B).** `ListAgents` lists `Remote Control` rows for
sessions on other machines (one titled for a LETHEON task was among them) with title and online
state only, no folder, branch or machine. So the "already running?" check is `list_sessions` plus
`ListAgents`. **Gap:** a session on the other machine with Remote Control off doesn't appear, and a
card started without the helper's prompt makes no claim; the label is the cross-machine signal of
record, and it holds only for cards built by the helper.

**Alternatives rejected.** Rewriting every shard's `cwd` to a machine-neutral form: touches ~420
committed shards and every writer, and old shards still need read-time resolution. A claim file in
the journal: a commit and push per claim that races compose, where a label is one atomic call
visible from both machines. Claiming at proposal time: marks cards that expire unclicked.

**Releasing a claim.** The prompt tells the started session to remove the label if it stops without
opening a PR, and the helper prints the remove command (`for_the_started_session.release`). A session
that crashes can't release it, so a `claimed` verdict with no live session on either machine and no
open PR is a stale claim: the user removes the label with that command, and the tile is re-proposable.

**Limits.** Two sessions starting within seconds can both see no label (check then set). A stale
claim is released by hand, not by age. Only the first page (100) of open PRs is read, and a full
page, or a failed read, makes the verdict `unverified` rather than `ready`. A branch counts as naming
the issue only when the number follows its prefix (`feat/N-slug`). On Linux the moved prompt paths take the form
`/home/<user>/...` but keep any backslashes after the home.

