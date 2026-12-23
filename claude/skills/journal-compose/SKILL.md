---
name: journal-compose
description: Compose the end-of-day engineering journal from today's stub files. Runs inside an isolated engineering-journal worktree — the shared canonical checkout is never branch-switched or committed to. Discovers all YYYY-MM-DD_*.stub.md files, sorts and merges them, produces the canonical 11-section document, updates READMEs, commits, and opens the PR. Invoke as /journal-compose [YYYY-MM-DD] [--force].
argument-hint: "[YYYY-MM-DD] [--force]"
allowed-tools: Read Edit Write Bash Glob Grep Agent
---

You are composing the end-of-day engineering journal from the day's draft file.
Follow every step in order. Do not skip steps.

Supporting files:
- `~/.claude/skills/sources.md` — shared primary source library, organized by topic tag;
  use Grep on this file before spawning any research subagent (see Section 11). Reading this
  path is fine from anywhere. **Never write to it** — it is a directory junction onto the
  canonical dev-env checkout regardless of this skill's own engineering-journal worktree
  isolation (ADR-082 isolates only this skill's *engineering-journal* writes; dev-env is a
  different repo). See Section 11 Pass 2 for the write path.
- `~/.claude/scripts/journal-compose-meta.py` — the mechanical half of Step 6.7 (meta triggers →
  verified derived stubs → gated install of the composed meta journal) and of Step 10's tree-wide
  clean check. It writes the derived stubs and manifest shards into the compose worktree, which
  the shell-write hook keeps out of Bash redirects. See Step 6.7.

## Step 0 — Session isolation check

Before doing anything else, check the conversation history *prior to the message that
triggered this skill invocation*. Tool calls made during this skill's own execution do not
count. Only pre-invocation user turns and assistant responses are evidence of prior task work.

If any user turns or assistant responses exist in the conversation before the
`/journal-compose` invocation (i.e., other tasks were handled first), stop immediately and respond:

> "Journal composition must run in a dedicated session with no prior task work.
> Open a fresh Claude Code session and invoke `/journal-compose` there."

Do not proceed to Step 1.

## Step 0.4 — Routine host check (warning only)

Run `py -3 ~/.claude/scripts/routine-host-check.py`. If it exits non-zero, this machine isn't the
routine host, where the `daily-journal-compose` routine composes each day
([ADR-178](../../../docs/adr/178-two-machine-operation.md)). Print its message as a warning, say a
compose here can race the host's for the same day, and continue: a run by hand is the user's call. Don't write `machine.json`: choosing the host is the user's step.
The routine itself stops on a non-host before it gets here.

## Step 0.5 — Plan-then-optimize (required)

Before reading any file or spawning any agent, write out:
1. The steps you are about to execute (numbered)
2. Which file reads can be skipped entirely (e.g., if manifest data is sufficient, skip the stub read)
3. Which agent spawns will be batched in a single message with `run_in_background: true`

Do not proceed to Step 1 until this plan is written. No tool calls before the revision pass completes.

## Step 0.6 — Resolve compose date and create the isolated compose worktree

Every read, write, and git operation in the steps below happens inside a dedicated, disposable
worktree of the engineering-journal repo — **never** in the shared canonical checkout
`C:/Users/brown/Git/engineering-journal`, which other sessions may be using concurrently at any
moment ([ADR-082](https://github.com/brownm09/dev-env/blob/main/docs/adr/082-journal-compose-worktree-isolation.md)).
Define, and use verbatim throughout every remaining step:

```bash
EJ=C:/Users/brown/Git/engineering-journal
```

**These are not persisted shell variables.** `$EJ`, `$WT` (defined below), and `$SOURCE_BRANCH`
(resolved below) are referenced across Steps 0.6 through 11, each of which you run as a separate
Bash tool call — shell state does not persist between tool calls. Treat these exactly like the
`<project>`/`YYYY-MM-DD`/`<slug>` placeholder tokens used throughout the rest of this skill: carry
the concrete resolved value (the literal worktree path, the literal branch name) in your own
context, and substitute it verbatim into every command you construct in later steps. Do not assume
a bare `$WT`/`$EJ`/`$SOURCE_BRANCH` reference in a fresh Bash call will resolve to anything —
substitute the actual value every time.

**Resolve `FORCE` mechanically — this is the very first tool call of Step 0.6, before anything
else.** It must use the literal `$ARGUMENTS` substitution verbatim (do not paraphrase, retype, or
hand-construct this argument) — the whole point is that a script decides `FORCE` from the
harness-substituted text, not from your own inference about what the invocation "must have meant"
([dev-env#631](https://github.com/brownm09/dev-env/issues/631) — a prior run of this skill reasoned
its way past the today-guard below without ever running or reading it):

```bash
py -3 C:/Users/brown/.claude/scripts/journal-compose-force-resolve.py "$ARGUMENTS"
```

The script prints exactly one line, `FORCE=true` or `FORCE=false` — use that value for the rest of
this step; do not re-derive `FORCE` from `$ARGUMENTS` by hand anywhere below. Only when
`FORCE=true` does it also write a same-day marker file that the
`pre-tool-use-journal-compose-force-guard.py` hook requires before it will allow the
worktree-add / commit / push commands later in this skill to touch a `draft/<today>` or
`compose-<today>` target
([ADR-096](https://github.com/brownm09/dev-env/blob/main/docs/adr/096-journal-compose-mechanical-force-guard.md)).

**Never hand-type `--force` into that command.** The one exception: the user has explicitly told
you, in this conversation, to force-compose today's journal. Inferring that intent from the task's
framing (e.g. "this looks like the nightly automation, so it must want `--force`") is exactly the
failure this mechanism exists to close.

**Resolve the compose date and source branch.** Normally the source branch is exactly
`draft/YYYY-MM-DD`; the one documented exception is the
[draft-branch recovery runbook](https://github.com/brownm09/dev-env/blob/main/docs/REFERENCE.md#engineering-journal-internals),
which recovers onto a `draft/YYYY-MM-DD-recovery` branch when the plain one was accidentally
merged or deleted mid-day. Resolve `SOURCE_BRANCH` (and the date), in order:

1. If `$ARGUMENTS` (minus any `--force`) matches a full branch name `draft/<anything>` (e.g.
   `draft/YYYY-MM-DD-recovery`), use it verbatim as `SOURCE_BRANCH` and extract the leading
   `YYYY-MM-DD` as the date. Otherwise, if it matches a bare `YYYY-MM-DD`, use that date with
   `SOURCE_BRANCH=draft/YYYY-MM-DD`.
2. Otherwise, check the canonical's current branch (read-only, legacy compatibility):
   ```bash
   git -C "$EJ" branch --show-current
   ```
   If it matches `draft/<anything>`, resolve it the same way as step 1.
3. Otherwise, scan the remote for draft branches (`ls-remote` queries the remote directly, so no
   prior `fetch` is needed here — the unconditional `fetch` below, right before worktree creation,
   covers what the rest of this step needs):
   ```bash
   git -C "$EJ" ls-remote --heads origin \
     | grep -oE 'refs/heads/draft/[0-9]{4}-[0-9]{2}-[0-9]{2}(-recovery)?$' \
     | sed 's#refs/heads/##' | sort -r
   ```
   Exactly one match → resolve it the same way as step 1. Multiple matches → list them (most
   recent first) and ask the user which to compose, noting that a long list likely means stale
   drafts need a separate cleanup pass. Zero matches → nothing to compose; stop.

`FORCE` was already resolved mechanically above — do not re-derive it from `$ARGUMENTS` by hand
here; use the printed `FORCE=` value as-is.

**Today-guard** ([ADR-017](https://github.com/brownm09/dev-env/blob/main/docs/adr/017-journal-compose-today-guard.md) —
mechanically backed by [ADR-096](https://github.com/brownm09/dev-env/blob/main/docs/adr/096-journal-compose-mechanical-force-guard.md);
the check below is a fast, cheap first line of defense, not the enforcement mechanism):

```bash
TODAY=$(date +%Y-%m-%d)
```

If the resolved date equals `$TODAY` **and** `FORCE` is false, stop immediately and respond:

> "`/journal-compose` targets completed days only. `draft/YYYY-MM-DD` is **today's** branch —
> stubs may still be written during later sessions today.
> To compose today's journal intentionally (all stubs written, end of day):
> `/journal-compose --force`"

Do **not** proceed to worktree creation or any further step. If the date equals `$TODAY` and
`FORCE` is true, or the date is not today, proceed. Even if this prose check is somehow skipped,
`pre-tool-use-journal-compose-force-guard.py` still hard-blocks (exit 2) the worktree-add / commit /
push commands below for a same-day `draft/`/`compose-` target unless the marker written above is
present and fresh — that hook cannot be reasoned past via the documented `$ARGUMENTS`-to-marker
invocation path. (It does not defend against directly authoring a forged marker file outside that
path — an act with no documented legitimate use, categorically different from reasoning past a
prose check, and one this mechanism does not claim to close; see ADR-094's Limitations section.)
([dev-env#631](https://github.com/brownm09/dev-env/issues/631))

**Create the isolated compose worktree:**

```bash
WT="$EJ/.claude/worktrees/compose-YYYY-MM-DD"

# First, commit a leftover edit whose writing session has gone idle and push it (dev-env#1699),
# before the fetch below, so the worktree is cut from a branch that already holds it.
py -3 C:/Users/brown/.claude/scripts/commit-idle-journal-edits.py --repo "$EJ"
git -C "$EJ" fetch origin
git -C "$EJ" show-ref --verify --quiet "refs/remotes/origin/$SOURCE_BRANCH" || \
  { echo "No origin/$SOURCE_BRANCH — nothing to compose (or stubs were never pushed)"; exit 1; }

# Divergence guard: a local ref ahead of origin means unpushed stubs exist somewhere (a
# stub-writing session's own worktree, or the canonical) — worktrees share refs, so this
# check sees them regardless of which checkout holds the commits.
if git -C "$EJ" show-ref --verify --quiet "refs/heads/$SOURCE_BRANCH"; then
  git -C "$EJ" merge-base --is-ancestor "refs/heads/$SOURCE_BRANCH" \
      "refs/remotes/origin/$SOURCE_BRANCH" || \
    { echo "ABORT: local $SOURCE_BRANCH has commits not on origin — unpushed stubs in some session/worktree. Find and push them, then re-run."; exit 1; }
fi

# Liveness guard (ADR-086): the divergence guard above only catches a session that has
# already committed but not yet pushed. A session that hasn't committed at all — still
# actively writing this date's stub past compose time (dev-env#579 activated this race; see
# ADR-084) — leaves the shared $EJ checkout dirty instead, since sessions across every
# project write here via `git -C`, not a per-session worktree of the journal itself (ADR-051's
# worktree_session_is_live() doesn't transfer: there's no single worktree path to check here).
# This is a defense-in-depth check for a manual/interactive `/journal-compose` invocation —
# the automated nightly path's primary check runs earlier, in journal-compose-with-retry.sh,
# before this skill is even invoked.
#
# Substitute the actual resolved date for "YYYY-MM-DD" below before running this — the script
# validates its argument is a real YYYY-MM-DD date and exits 2 (loud usage error) rather than
# silently passing if the literal placeholder is left unsubstituted. The scoped
# `set -o pipefail` matches journal-compose-with-retry.sh's identical fix (review finding, PR
# #587): a bare `cmd1 | cmd2 || exit 1` only checks cmd2's exit code, so a `git status` failure
# would otherwise feed the script empty stdin and silently pass as "clean".
(set -o pipefail; git -C "$EJ" status --porcelain | py -3 C:/Users/brown/.claude/scripts/check-journal-compose-liveness.py "YYYY-MM-DD") || exit 1

# A pre-existing compose worktree is a concurrency signal, not an error: a lock file inside
# it younger than 10 minutes means another compose is genuinely active; otherwise it's stale
# (a crashed prior run) and safe to recreate — the worktree is fully regenerable from
# origin/$SOURCE_BRANCH. Also honor the .compose-creating sentinel (written immediately below,
# right after worktree add) — the per-project .draft-compose.lock isn't written until Step 1,
# so a SECOND compose landing in the narrow window between "worktree created" and "first lock
# written" would otherwise see no lock at all and wrongly conclude "stale", destroying the
# first invocation's still-initializing worktree.
if [ -d "$WT" ]; then
  FRESH=false
  if [ -f "$WT/.compose-creating" ]; then
    AGE=$(( $(date +%s) - $(date -d "$(cat "$WT/.compose-creating")" +%s 2>/dev/null || echo 0) ))
    [ "$AGE" -lt 600 ] && FRESH=true
  fi
  for LOCK in "$WT"/sessions/*/.draft-compose.lock; do
    [ -f "$LOCK" ] || continue
    AGE=$(( $(date +%s) - $(date -d "$(cat "$LOCK")" +%s 2>/dev/null || echo 0) ))
    [ "$AGE" -lt 600 ] && FRESH=true
  done
  if [ "$FRESH" = true ]; then
    echo "ABORT: another compose for YYYY-MM-DD appears active (fresh lock in $WT)"; exit 1
  fi
  git -C "$EJ" worktree remove --force "$WT" || { rm -rf "$WT"; git -C "$EJ" worktree prune; }
fi

git -C "$EJ" worktree add --detach "$WT" "refs/remotes/origin/$SOURCE_BRANCH"
date -u +%Y-%m-%dT%H:%M:%SZ > "$WT/.compose-creating"
```

Then, as its own Bash call, delete any compose checkpoint an earlier run for this date left (Step
10 writes it; a crashed or abandoned run can leave one behind, and this run must never read it):

```bash
rm -f C:/Users/brown/.claude/scratch/journal-compose-checkpoint-YYYY-MM-DD.json
```

`.compose-creating` is untracked (like `.draft-compose.lock`) and must never be committed — it
exists only so a racing second compose sees "creation in progress" instead of "no lock = stale"
during the window before Step 1 writes the first per-project lock.

The worktree is **detached** — deliberately, since `$SOURCE_BRANCH` may already be checked out
as a named branch by a stub-writing session's own worktree. A detached checkout never contends
for the branch ref.

**Then enter it, when this session runs inside the engineering-journal repo**
([dev-env#1119](https://github.com/brownm09/dev-env/issues/1119)). The app refuses a session's
Write and Edit into any worktree of the session's own repo other than the one the session is in
("belongs to a different worktree"), and applies the same rule to every subagent it spawns. The
nightly routine starts inside an engineering-journal worktree, so `$WT`, a second worktree of the
same repo, is refused unless the session moves into it. Check, as its own Bash call:

```bash
git rev-parse --path-format=absolute --git-common-dir
```

If it prints `C:/Users/brown/Git/engineering-journal/.git` (the session's directory is the
canonical or any worktree of it), call the **`EnterWorktree` tool with `path` set to `$WT`'s
literal path**. That makes `$WT` this session's own worktree, for the coordinator and every
Phase 1 subagent, so Write and Edit reach it directly; Step 11 leaves it with `ExitWorktree`
before removing it. If `EnterWorktree` refuses, do not stop: draft each file in
`C:/Users/brown/.claude/scratch/` with Write and copy it into `$WT` with Bash `cp` (a README edit:
a Python script written to scratch and run with `py -3 <file>`, never an inline `-c`), and record
the refusal as a #1119 occurrence (Step 6.7's counter) with the tool's message. Any other output (a dev-env session, or a folder that is not a repository)
means skip this: the app does not restrict a worktree of a different repo. Every command in this
skill uses absolute paths, so the move changes nothing else.

**Push-failure rule (applies to every push from here through Step 10):** a push to
`$SOURCE_BRANCH` rejected because the remote has moved means new stubs landed mid-compose. Do
not rebase over content you haven't read — fetch, note what's new, and re-run from this step
(which recreates the worktree from the new tip). The one exception is the pre-push hook's
merged-draft-branch block (refuses a push to a `draft/YYYY-MM-DD` whose day already has a merged
PR from `draft/` or `compose/`, except same-day — the `-recovery` suffix exists specifically to
bypass this for a branch that already merged on a prior day). **This specific rejection does not "route to" Step 10.5
automatically — it requires an explicit jump:** the commit already succeeded (only the push was
rejected), so go directly to Step 10.5's `CONFLICT_LINES > 0` recovery block, treating the
rejection exactly like a detected conflict — skip the merge-tree probe and Step 10.5's normal
push entirely, since there is nothing to push to `$SOURCE_BRANCH` at that point.

From here on, every command in this skill runs against `"$WT"`, not `"$EJ"` — except where a
step explicitly says otherwise (a handful of read-only canonical queries, and the final branch
cleanup in Step 11, which can only happen after the worktree is removed).

## Step 0.7 — Validate manifest field completeness

Before reading any stubs or running any subagent, validate that every manifest shard has all
five required fields (`stub`, `topic`, `tokens`, `prs_opened`, `prs_closed`). Missing fields
cause mid-compose failures that are hand-patched; this gate surfaces them up front (dev-env #423).

Locate the manifest shards for the compose date, inside the compose worktree created in Step
0.6 (substitute the resolved date for `YYYY-MM-DD`):

```bash
ls "$WT"/sessions/*/YYYY-MM-DD_*.manifest.jsonl 2>/dev/null
ls "$WT"/sessions/*/YYYY-MM-DD.manifest.jsonl 2>/dev/null
```

Pass every path found to the validator:

```bash
py -3 C:/Users/brown/.claude/scripts/validate-manifest.py \
  "$WT"/sessions/*/YYYY-MM-DD_*.manifest.jsonl \
  "$WT"/sessions/*/YYYY-MM-DD.manifest.jsonl
```

- **Exit 0:** All manifest entries have the required fields — proceed to Step 0.8.
- **Exit 1:** Stop immediately. The script prints every entry with its missing fields and its
  file path + line number. Fix each entry (add the missing fields with correct values), then
  re-run the validator. Do not proceed with composition until every entry passes.

If no manifest files exist for the date, the validator exits 0 (nothing to validate) — proceed.

This is the compose-time (next-day) half of the gate; the same schema is enforced at write time,
in the writing session, by the `journal-shard-write-advisory.py` PostToolUse hook — both share
`claude/scripts/_journal_schema.py`, so a schema change updates one module instead of two gates
drifting apart. Per [ADR-081](https://github.com/brownm09/dev-env/blob/main/docs/adr/081-write-time-journal-shard-validation-hook.md)
(dev-env #556).

## Step 0.8 — Validate JSONL files

Before reading any stubs or manifests, run the JSONL validator against the compose worktree,
using its own copy of the script where available:

```bash
if [ -f "$WT/scripts/validate-jsonl.js" ]; then
  node "$WT/scripts/validate-jsonl.js"
else
  # draft branch predates the script — use the canonical's copy, targeted explicitly at $WT
  # (the script resolves its target from argv[2], or from its own __dirname/../sessions when
  # no argument is given — an explicit argument is required here since it isn't running from $WT)
  [ -f "$EJ/scripts/validate-jsonl.js" ] || \
    { echo "validate-jsonl.js not found — merge the companion engineering-journal PR first"; exit 1; }
  node "$EJ/scripts/validate-jsonl.js" "$WT/sessions"
fi
```

- **Exit 0:** All `.jsonl` files under `sessions/` are valid — proceed to Step 1.
- **Exit non-zero:** Stop immediately. Report the offending file(s) and line(s) printed by the validator. Do not proceed with composition until the errors are resolved — a malformed manifest line can cause sessions to be silently misread or omitted from the composed journal.

---

## Step 1 — Locate stubs and acquire compose lock

The compose date and `$WT` were already resolved in Step 0.6 — this step only discovers stubs
and acquires the lock, both inside the compose worktree.

**Check for manifests (fast path):**

Per [ADR-056](https://github.com/brownm09/dev-env/blob/main/docs/adr/056-per-session-sharding-journal-companion-files.md),
each session writes its own manifest shard `YYYY-MM-DD_HHMMSS.manifest.jsonl` (a single JSON object,
paired 1:1 with its stub). A day composed before ADR-056 may instead have one legacy per-day
`YYYY-MM-DD.manifest.jsonl` (one line per session). Read **both** and union the entries, deduped by the
`stub` field:

```bash
# per-session manifest shards (current format — one object per file)
ls "$WT"/sessions/*/YYYY-MM-DD_*.manifest.jsonl 2>/dev/null
# legacy per-day manifest (pre-ADR-056; one line per session; may be absent)
ls "$WT"/sessions/*/YYYY-MM-DD.manifest.jsonl 2>/dev/null
```

The two globs are disjoint (the shard glob requires the `_HHMMSS` underscore; the legacy name has none).
If any manifests exist, read them to get a session overview before touching stubs:
- Number of sessions per project (shard count + legacy line count, deduped by `stub`)
- Topics (for slug synthesis and day structure)
- Token data per session (supplemental for Step 4 — JSONL log is still authoritative)

If the manifest entry count (shards + any legacy lines, deduped by `stub`) differs from the stub glob
count below, treat stubs as authoritative.

**Check for open-PR context:**

Per [ADR-056](https://github.com/brownm09/dev-env/blob/main/docs/adr/056-per-session-sharding-journal-companion-files.md),
open PRs are tracked as per-PR shards `sessions/<project>/open-prs/<N>.json` (one object per open PR). A
pre-ADR-056 day may instead carry a single legacy `sessions/<project>/open-prs.jsonl`. Read **both**:

```bash
# per-PR shards (current format — one object per file)
ls "$WT"/sessions/*/open-prs/*.json 2>/dev/null
# legacy single file (pre-ADR-056; one line per open PR; may be absent)
ls "$WT"/sessions/*/open-prs.jsonl 2>/dev/null
```

If found, read each shard / line and record the union (deduped by `pr`) as `OPEN_PRS`. This is used in
Step 5 to group sessions that span multiple days under the same PR. For each entry:
- If the PR's `prs_closed` appears in today's manifest, the PR was opened in a previous session
  (possibly a previous day). The `stub` field identifies the opening session for cross-referencing.
- If the PR has no `prs_closed` in today's manifest, it is still open — do not group anything
  for it; the file carries forward unchanged to the next day.

**Find stub files:**

```bash
ls "$WT"/sessions/*/YYYY-MM-DD_*.stub.md 2>/dev/null | sort
```

If no stubs are found, fall back to a legacy draft:
```bash
find "$WT"/sessions -name "YYYY-MM-DD_draft.md"
```
If a legacy draft is found, use it as a monolithic draft (skip the lock step below and proceed
as in the old single-file workflow — read it once in Step 2). A legacy draft is only ever *read*
here, for days that predate the stub workflow: **this skill never creates a `_draft.md`** — Step 2b
used to, and nothing composed it ([#892](https://github.com/brownm09/dev-env/issues/892)).

**Choose the flow by counting the project directories that hold stubs, not counting
`sessions/meta/`.** Meta is composed last, by Step 6.7, from its own real stubs (if any) plus the
derived stubs built from the other projects' trigger reports — so it never selects a flow:

- **Only `sessions/meta/` has stubs:** single-project flow with `<project>` = `meta` (continue
  below). Step 2b is skipped for meta and Step 6.7 does not apply.
- **Exactly one other project has stubs** (with or without meta): single-project flow for that
  project (continue below); Step 6.7 composes meta afterwards. In this flow `<project>` is that
  project and **never `meta`**: Step 2's read and Steps 3–6.5 cover only
  `sessions/<project>/YYYY-MM-DD_*.stub.md` — meta's stubs are Step 6.7's, and reading them here
  would compose them twice. Use the one-directory form of the stub listing above
  (`ls "$WT"/sessions/<project>/YYYY-MM-DD_*.stub.md`) for this project's own stub list.
- **Two or more other projects have stubs** (e.g., both `sessions/lifting-logbook/` and
  `sessions/career-playbook/`): use **Multi-project mode** (see section below) — do NOT compose
  projects sequentially in this session. Skip the lock step below and proceed directly to that
  section instead of Step 2: in multi-project mode locks are entirely subagent-owned (each Phase 1
  subagent acquires its own project's lock; Phase 2 Step 9 releases it per project), so this
  coordinator never holds one and has no single `<project>` to acquire it for. Meta's stubs, if
  any, wait for Step 6.7.

**Acquire the compose lock:**

Check for a lock at `sessions/<project>/.draft-compose.lock`:
```bash
LOCK="$WT/sessions/<project>/.draft-compose.lock"
if [ -f "$LOCK" ]; then
  LOCK_TIME=$(cat "$LOCK")
  LOCK_EPOCH=$(date -d "$LOCK_TIME" +%s 2>/dev/null || echo 0)
  NOW_EPOCH=$(date +%s)
  AGE=$(( NOW_EPOCH - LOCK_EPOCH ))
  if [ "$AGE" -lt 600 ]; then
    echo "LOCK_ACTIVE=true AGE=$AGE"
  else
    echo "LOCK_STALE=true AGE=$AGE"
  fi
fi
```

- **`LOCK_ACTIVE`:** Abort. Tell the user: "Compose is already running (lock age: ${AGE}s). If
  this is stale, delete `sessions/<project>/.draft-compose.lock` and retry."
- **`LOCK_STALE`:** Warn the user ("Stale compose lock (${AGE}s old) — overriding."), then continue.
- **No lock:** Continue.

**Scope — this check is project-scoped, and so is the abort above.** `.draft-compose.lock` gates
one project's compose, not the whole worktree. Check exactly the one path above; never glob
`$WT/sessions/*/.draft-compose.lock` here. Two deliberate consequences:

- **Multi-project mode overrides the `LOCK_ACTIVE` abort entirely**
  <!-- mirrors the Step 1 override block in the Phase 1 subagent prompt template — keep the invariant identical in both copies. -->
  — the abort above applies to the single-project flow only, where the only lock that can exist
  *is* yours. Every lock inside a run's compose worktree belongs to that run (Step 0.6 creates
  the worktree fresh and the lock is untracked), so for a composer subagent a fresh lock under
  *another* project is a peer subagent working (never a reason to stop) and one under its *own*
  project is its re-spawned predecessor's (take it over). The Phase 1 template states the full
  rule inline, because that is the copy a subagent actually reads — a 2026-07-21 subagent
  followed this step's delegation literally, saw a peer's `lifting-logbook` lock, and refused to
  compose dev-env ([dev-env#889](https://github.com/brownm09/dev-env/issues/889)).
- **Step 0.6's cross-project glob is a different check and stays unqualified.** It runs *before*
  `worktree add`, so any lock it finds necessarily belongs to a **different compose invocation** —
  it asks "is this worktree in use?", not "is this project in use?" Do not narrow it to match
  this step.

Create the lock:
```bash
echo "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$WT/sessions/<project>/.draft-compose.lock"
```

Tell the user: "Composing journal from N stub(s): `<stub1>`, `<stub2>`, ..."

**Note for retries after a crash:** A crashed compose no longer needs manual lock deletion or
partial-output checks — Step 0.6 detects a stale lock in a pre-existing compose worktree and
recreates the worktree fresh. Just re-run `/journal-compose YYYY-MM-DD`.

## Multi-project mode

Use this when Step 1 finds stubs in two or more project directories other than `sessions/meta/`.

Running projects sequentially inflates context with each pass — by project 3 you are paying
for projects 1 and 2 sitting idle in the window. Instead, spawn one isolated Haiku subagent
per project in parallel (Steps 2–6), then run the shared git work once in this session (Steps 7–11).

**Meta is the one exception: this coordinator composes it, in Step 6.7, after Phase 1.** It depends
on every other project's trigger report, so it cannot run concurrently with them, and its input is
small. Phase 1 therefore spawns no subagent for `sessions/meta/`.

### Phase 1 — Parallel compose (one Haiku subagent per project)

For each project directory **except `sessions/meta/`**, spawn an Agent with `model: "haiku"`. Send
all spawns in a single message so they run concurrently. Use this prompt template per subagent
(substitute the bracketed values):

---

```
You are composing the engineering journal for one project. Follow these steps exactly.

**Date:** YYYY-MM-DD
**Project path:** sessions/<project>/
**Compose worktree root:** C:/Users/brown/Git/engineering-journal/.claude/worktrees/compose-YYYY-MM-DD
**Stub files (in order):** <stub1>, <stub2>, ...

SCOPE: THE ONLY OUTPUT YOU PRODUCE IS YOUR OWN JOURNAL, AT
<worktree-root>/sessions/<project>/YYYY-MM-DD-<slug>.md. THE ONLY OTHER FILES YOU MAY WRITE ARE YOUR
OWN PROJECT'S .draft-compose.lock (STEP 1) AND THE SCRATCH TOKEN FILE (STEP 4).
  - DO NOT RUN STEPS 7 TO 11 OF SKILL.md. DO NOT EVEN READ THEM. READ SKILL.md ONLY FOR THE STEPS
    THIS PROMPT NAMES (1, 2, 2b, 4, 5).
  - DO NOT EDIT ANY README. DO NOT DELETE ANY STUB, MANIFEST OR SHARD.
  - DO NOT RUN git add, commit, push, merge OR branch. DO NOT OPEN, MERGE OR CLOSE A PULL REQUEST.
  - DO NOT REMOVE, PRUNE OR EXIT ANY WORKTREE. THE COMPOSE WORKTREE IS SHARED: OTHER SUBAGENTS'
    JOURNALS ARE IN IT, AND REMOVING IT DESTROYS THEM.
  - WHEN STEP 6.6 PASSES, STOP AND REPORT. THE COORDINATOR DOES EVERYTHING AFTER THAT.
  (In the 2026-08-15 compose a subagent ran the whole single-project flow, merged the draft branch
  and removed this worktree, losing two other projects' journals: dev-env#993.)

<!-- mirrors Step 0.5 in main flow — keep in sync; intentional differences: item 2 scoped to skip/read (not grep), item 3 broader (all parallel tool calls, not only agent spawns) -->
Step 0.5 — Plan-then-optimize (required). Before any tool call, write out:
  1. The steps you will execute (numbered)
  2. Which reads can be skipped entirely (e.g., if manifest data is sufficient, skip the stub read)
  3. Confirm no sequential tool calls exist that could run in parallel
  Do not proceed until this plan is written.

Step 1 — Acquire compose lock for this project using this project-scoped path, rooted at the
  compose worktree root given above:
  <worktree-root>/sessions/<project>/.draft-compose.lock
  Follow the lock check/create procedure in SKILL.md Step 1 ("Acquire the compose lock"), with
  the multi-project overrides below — they REPLACE that step's abort behavior entirely.
  <!-- mirrors the "Scope" note in the main flow's Step 1 — keep the invariant identical in both copies. -->

  **Every `.draft-compose.lock` inside this compose worktree belongs to THIS run.** Step 0.6
  created the worktree fresh moments ago (aborting outright if any other compose invocation
  still held a pre-existing one), and the lock file is untracked and never committed — so a
  newly created compose worktree starts with zero lock files. Two consequences, both absolute:

    - A lock under ANOTHER project's directory is a peer subagent in this same run, doing its
      job. It is the expected signal that the fan-out is working — never a reason to stop, to
      warn, or to wait. Do NOT glob <worktree-root>/sessions/*/.draft-compose.lock, and do not
      read, report, or act on any lock outside your own project directory.
    - A lock under YOUR OWN project's directory means you are the re-spawn of a failed subagent
      in this same run (the Phase 2 coordinator re-spawns a failed subagent once). Overwrite it,
      continue, and add LOCK_TAKEOVER=<age>s to your final report.

  You never abort on a lock. The only lock you check, create, or mention is the project-scoped
  path given above.

Step 1b — Read this day's manifest for a session overview (topics, token data) before reading
  individual stubs. Per ADR-056 each session has its own shard `YYYY-MM-DD_HHMMSS.manifest.jsonl`
  (one object per file); a pre-ADR-056 day may instead have a legacy per-day
  `YYYY-MM-DD.manifest.jsonl` (one line per session). Read both globs and union by `stub`.

Step 2 — Read stubs following SKILL.md Step 2 extraction format.

Step 2b — Meta trigger check. Do NOT prompt the user, ask questions, or create any file. For
  each session block, check it against the trigger table in SKILL.md Step 2b (same seven rows).
  Group related PRs or edits: report one record per DISTINCT meta-relevant change, not one per
  mention. Print each record as ONE line of your final report, exactly:
    META_TRIGGER={"project":"<project>","type":"<slug>","stub":"<stub filename>","reason":"<one sentence>","evidence":"<phrase>"}
  where <project> is exactly the project named above, <slug> is exactly one of these seven, in the
  order of that table:
    claude-md, platform-constraint, workflow-failure, convention, dev-env-pr,
    journal-structure, canonical-reference
  <stub filename> is the YYYY-MM-DD_HHMMSS.stub.md the change appears in, and <phrase> is a short
  exact phrase of at least three words copied CHARACTER FOR CHARACTER from ONE line of a session
  block of that stub (never the opening brief: the `<!-- opening-brief` block, or a line beginning
  "Opening brief", that runs to the stub's first heading), markdown and
  punctuation included. The line must be valid single-line JSON: escape every
  backslash as \\ and every double quote as \" (or pick a phrase from the same line that has
  neither). The coordinator's helper rejects, by name, any record whose phrase is not in the stub
  it cites: copy, never paraphrase. Proceed immediately to Step 3.

Step 3 — Determine the slug. If unclear, synthesize from the session H2 headings; do not
  ask the user. Report your chosen slug.

Step 4 — Fetch real token data. Sanitize the project name first (slashes → underscores):
  PROJECT_SAFE=$(echo "<project>" | tr '/' '_')
  py -3 ~/.claude/scripts/token-report.py --date YYYY-MM-DD --format json > \
    "C:/Users/brown/.claude/scratch/tmp_tokens_${PROJECT_SAFE}_$$.json"
  then parse as shown in SKILL.md Step 4.

Step 5 — Compose the 11-section document. Follow SKILL.md Step 5 exactly.
  **Fidelity floor.** Your composed dialogue sections must preserve the technical detail in the source stubs. As a rough heuristic, your composed document's line count should be ≥ 80% of the combined stub line count. A journal that compresses to < 50% of source-stub length is a quality failure — re-read the stubs and expand before writing. Reproduce code blocks, file paths, exact PR/issue numbers, and decision rationale verbatim where the stub provides them. Synthesis is allowed only when stubs duplicate each other; raw compression of unique content is not.

Step 6 — Write the output file to:
  <worktree-root>/sessions/<project>/YYYY-MM-DD-<slug>.md
  **Worktree-root path check.** Your output path must begin with the compose worktree root given
  above — NOT `C:/Users/brown/Git/engineering-journal/sessions/` (the shared canonical checkout,
  which this compose must never write to), and NOT any path under your own session's working
  directory. Writing anywhere else breaks the commit flow and can leak output into an unrelated
  repo's worktree.

Step 6.5 — Self-check before claiming done. After writing the file, run `wc -l` on it and compare to the combined source stub line count. If the journal is < 50% of source length, the compose is incomplete — expand it before proceeding. Report the ratio in your final status as `LINE_COUNT=<n> SOURCE_LINES=<m> FIDELITY=<n/m>`, using the number `wc -l` printed, never an estimate: the coordinator measures the file again and reports any difference. If you were sent back to expand, run `wc -l` before and after, and if the count did not grow, say so (`STATUS=no-progress`) rather than reporting the expansion done.

Step 6.6 — Structural assertion. <!-- mirrors the main flow's Step 6.5 structural-assertion block — keep the 11 chk() lines in sync between the two copies. --> A composed journal missing a required section (e.g. no
  "## Next Session Context") is a quality failure just like low fidelity. Verify the file you
  just wrote contains every required heading:
    FILE="<worktree-root>/sessions/<project>/YYYY-MM-DD-<slug>.md"
    MISSING=""
    chk() { grep -qE "$1" "$FILE" || MISSING="${MISSING:+$MISSING,}$2"; }
    chk '^# Session Transcript — '              'header'
    chk '^- \[Opening Brief\]\(#opening-brief\)' 'TOC'
    chk '^## Opening Brief$'                     'Opening Brief'
    chk '^## Key Decisions$'                     'Key Decisions'
    chk '^## Session [0-9]+ — '                  'Session dialogue H2'
    chk '^## Open Items / Next Steps$'           'Open Items / Next Steps'
    chk '^## Token Usage$'                       'Token Usage'
    chk '^## Token Optimization Suggestions$'    'Token Optimization Suggestions'
    chk '^## Next Session Context$'              'Next Session Context'
    chk '^## Reflection$'                        'Reflection'
    chk '^## Further Reading$'                   'Further Reading'
    [ -z "$MISSING" ] && echo "STRUCTURE=ok" || echo "STRUCTURE=missing:$MISSING"
  If STRUCTURE is not ok, fix the missing section(s) in the file you wrote — re-read SKILL.md
  Step 5 for the exact heading text and content — and re-run this check before reporting done.

Do NOT do Steps 7–11 (no README edits, no git add/commit/push, no PR, no worktree removal). STOP HERE.

When done, report exactly this structure:
  OUTPUT_FILE=<absolute path>
  SLUG=<slug>
  META_TRIGGER=<json>     <- one line per Step 2b record, repeating the key; zero lines when no
                             trigger matched. Never merge several records into one line.
  LINE_COUNT=<n>
  SOURCE_LINES=<m>
  FIDELITY=<n/m>
  STRUCTURE=<ok | missing:<list>>
  LOCK_TAKEOVER=<age>s    <- optional; include ONLY if Step 1 took over your own project's
                             lock from a failed predecessor. Omit the line entirely otherwise.
  STATUS=<done | no-progress>   <- no-progress: an expansion round left LINE_COUNT unchanged
```

---

### Phase 2 — Serial coordinator (this session)

After all subagents complete, collect `OUTPUT_FILE`, `SLUG`, every `META_TRIGGER=` line,
`STRUCTURE`, and `LOCK_TAKEOVER` (present only when a subagent took over a failed predecessor's
lock) from each. Keep the `META_TRIGGER=` lines of **every attempt**: a re-spawned subagent's report
does not replace its first one's (in the 2026-09-30 compose, engineering-journal #272, the first
career-playbook report listed three trigger types and the retry reported none). Step 6.7 collects
them all and its helper dedupes.

**Error check first: confirm the worktree and every output survived.** Once every subagent has
reported, before any README edit or git command, run one call naming every `OUTPUT_FILE`:
```bash
py -3 C:/Users/brown/.claude/scripts/check-compose-outputs.py C:/Users/brown/Git/engineering-journal/.claude/worktrees/compose-YYYY-MM-DD <every OUTPUT_FILE>
```
It prints `OK`, or a `MISSING: <path>` line per absent path and exits 1. On a non-zero exit, stop and
report the missing paths: a subagent overran its scope (in the 2026-08-15 compose one ran the solo
flow, merged the draft branch and removed this worktree, [#993](https://github.com/brownm09/dev-env/issues/993)).
Check `git worktree list` and `gh pr list --repo brownm09/engineering-journal --state all` for what it
did. A `MISSING:` result is not a failed project: do not re-spawn a subagent into a worktree that may
be gone. Recover as #993 did: a new branch off `origin/main`, recomposing the lost projects from their
raw stubs wherever they now are (the draft branch, or `main` if it was merged), rather than re-running Phase 2. A re-spawned
subagent (below) can overrun the same way, so after any re-spawn run this check again, with every
`OUTPUT_FILE`, before Step 6.7.

**Then measure every journal, never trust the report.** A subagent's `STRUCTURE`,
`LINE_COUNT` and `FIDELITY` lines are claims, and they have been wrong: a first pass reporting 102%
that measured 61%, `STRUCTURE=ok` on a journal missing four headings, and a re-prompt reporting a
finished expansion that added zero lines
([#971](https://github.com/brownm09/dev-env/issues/971)). For each subagent that returned
`STATUS=done`, run (one call per project, before Step 9 deletes the stubs it measures against):
```bash
py -3 C:/Users/brown/.claude/scripts/journal-compose-meta.py verify C:/Users/brown/Git/engineering-journal/.claude/worktrees/compose-YYYY-MM-DD YYYY-MM-DD <project> <OUTPUT_FILE>
```
It prints `VERIFY=ok|fail`, `STRUCTURE`, `LINE_COUNT`, `SOURCE_LINES`, `FIDELITY` and
`FIDELITY_FLOOR=ok|under-80|under-50`, and exits 2 on a missing heading or a journal under 50% of
its stubs. Those measured values are the ones every later step and the PR body use. Note any
`FIDELITY` that differs from the subagent's own as `FIDELITY_MISREPORTED <project> claimed <x>
measured <y>` for the PR body.

It also prints four lines that only report and never fail a project
([#1574](https://github.com/brownm09/dev-env/issues/1574); calibration in dev-env
`docs/TESTING.md` item 100):
- `TOC_ANCHORS=ok|broken:<anchors>`: a TOC entry whose anchor matches no heading's GitHub slug
  (lowercase, punctuation dropped, each space a hyphen: `## Session 2 — Fix` is `#session-2--fix`).
- `TOKEN_SESSIONS=<n>|unknown`: how many sessions `token-report.py`'s log puts in this project's
  folder on this date. It is context, not a finding: copy it only with a non-`ok` `TOKEN_PROVENANCE`.
- `TOKEN_PROVENANCE=ok|missing:<ids>|unchecked:no-token-log`: those sessions that Token Usage never
  names outside the raw report.
- `TOKEN_PLACEHOLDER=<n>`: lines reporting a stub's `input=0` placeholder as a figure (`0` is ok).
  Replace that session's figures with its JSONL row's, or the no-row line Section 7a describes.

Fix what they name in the journal before Step 7 when it is quick, then run `verify` again. Otherwise
copy each non-`ok` line into the PR body as `VERIFY_REPORT <project> <line>`.

A project fails when its subagent did not return `STATUS=done` or `verify` exited non-zero. Stop
and report which project(s) failed, and why (the missing sections, or the measured fidelity),
before touching any README or running git commands. Do not proceed with a partial set: a missing
output file breaks the commit, and a malformed journal ships a broken document. Re-spawn a failed
subagent once, appending the failure reason with the **measured** `LINE_COUNT` and
`SOURCE_LINES` to its prompt, then run `verify` again. If it fails a second time, do not send it
back again (a re-prompt can return the same file and call it expanded): fix a missing section by
hand; for fidelity, compare the new `LINE_COUNT` with the first one (an unchanged count means the
round did nothing), expand the file by hand from the stubs, and run `verify` again. If it is still
under 50% after that, continue, and put `FIDELITY_SHORTFALL <project> <n/m>` in the PR body so the
day is flagged rather than silently shipped as complete.

Once every project has `STATUS=done` and a passing `verify` (or a recorded
`FIDELITY_SHORTFALL`), run **Step 6.7 (Meta journal pass)**
now, with every `META_TRIGGER=` line collected above. It composes `sessions/meta/` in this session.
**Do not ask the user anything about meta triggers:** the old y/n prompt could not be answered in a
scheduled run and its `_draft.md` was never composed
([#52](https://github.com/brownm09/dev-env/issues/52),
[#892](https://github.com/brownm09/dev-env/issues/892)).

Then for each composed project in sequence — every Phase 1 project, plus `meta` when Step 6.7
installed a meta journal (`META_JOURNAL` is set):
- **Step 7** — Update `sessions/<project>/README.md`
- **Step 8** — Update the top-level `README.md` (one pass covering all projects)
- **Step 9** — Delete stubs, manifests, and release lock for this project
- **Step 9.5** — Reconcile this project's open-PR shards

Finally, run Step 10's `check-clean` (with its remedy rules), then do one combined commit and PR
(**Steps 10–11**) that stages all projects' files. Stage and check first, as ONE Bash call (it
defines `WT` itself, and `$WT` does not persist between calls). When `META_JOURNAL` is set the
second `git add` is required, and the `check-staged` that follows fails without it:
```bash
WT=C:/Users/brown/Git/engineering-journal/.claude/worktrees/compose-YYYY-MM-DD
# Stage all composed files and README updates: one journal + README line per composed project
git -C "$WT" add \
  sessions/project-a/YYYY-MM-DD-<slug-a>.md \
  sessions/project-b/YYYY-MM-DD-<slug-b>.md \
  ... \
  sessions/project-a/README.md \
  sessions/project-b/README.md \
  README.md
# META_JOURNAL set only: meta's journal is a new, untracked file, so `add -u` below cannot see it
git -C "$WT" add sessions/meta/YYYY-MM-DD-<meta-slug>.md sessions/meta/README.md
# Stage deleted stubs/shards and reconciled open-PR shards across all projects
git -C "$WT" add -u sessions/
py -3 C:/Users/brown/.claude/scripts/journal-compose-meta.py check-staged "$WT" YYYY-MM-DD
```
**Do not commit unless that printed `CHECK_STAGED=ok`.** Exit 2 lists each `UNSTAGED` path (Step 10
says how to read it): stage it, or stop. Only then commit and push, in a second Bash call. It
re-runs the check and refuses to go on past a failure, because a commit built from an index the
check rejected is already published by the time anyone reads the output:
```bash
WT=C:/Users/brown/Git/engineering-journal/.claude/worktrees/compose-YYYY-MM-DD
SOURCE_BRANCH=<the branch Step 0.6 resolved: draft/YYYY-MM-DD, or draft/YYYY-MM-DD-recovery>   # does not persist either
py -3 C:/Users/brown/.claude/scripts/journal-compose-meta.py check-staged "$WT" YYYY-MM-DD || { echo "STOP: check-staged failed; nothing is committed"; exit 1; }
git -C "$WT" commit -m \
  "[docs] Add YYYY-MM-DD journals: <slug-a>, <slug-b>, ..."
TIP=$(git -C "$WT" rev-parse HEAD~1)
git -C "$WT" push origin "$TIP:refs/tags/composed/$SOURCE_BRANCH/${TIP:0:12}" || { echo "STOP: stub-history tag push failed; nothing else is pushed"; exit 1; }
git -C "$WT" push origin "HEAD:refs/heads/$SOURCE_BRANCH"
echo "$TIP"
```
The last command prints the **pre-compose draft tip** — keep it for the PR body (Step 11). The
tag push keeps it reachable for good, as Step 10 explains. Then
write the compose checkpoint exactly as Step 10's "Write the compose checkpoint" says, listing every
composed journal, before Step 10.5.

Open one PR covering all projects (Step 11). List each composed journal in the PR body, plus
the combined `RECONCILED_SHARDS` list from every project's Step 9.5, plus any `LOCK_TAKEOVER`
reported in Phase 1 — a takeover means that project's subagent died and was re-spawned mid-run,
which is worth recording alongside the shard list rather than dropping — plus every
`FIDELITY_MISREPORTED`, `FIDELITY_SHORTFALL` and `VERIFY_REPORT` line from the error check, plus Step 6.7's
`Meta journal:` status line with every `META_TRIGGER_REJECTED` line it printed.

After completing Phase 2, skip to the end — do not re-run Steps 2–9 individually.

---

## Step 2 — Read all stubs

Read each stub file in ascending filename order (which equals chronological session order).
Do not re-read stubs after this step.

From the stubs, extract:
- **Date** — the `YYYY-MM-DD` prefix from any stub filename
- **Project path** — the `sessions/<project>/` directory component of the stub paths
- **Opening brief** — from the `<!-- opening-brief -->` block in the **first** stub only (a
  derived stub — see Step 6.7 — never supplies it).
  If absent, use `"First session for this project — no prior Next Session Context."`
- **Session blocks** — one per stub file, in filename order. ADR-056 per-session sharding means
  the file boundary alone delimits a session — real stubs do not carry a `<!-- session: <slug> -->`
  marker, so extraction must not depend on one being present:
  - H2 heading and body content — everything in the file except the `<!-- opening-brief -->` block
    (first stub only), the `<!-- tokens: ... -->` comment, and the `<!-- next-session-context -->`
    paragraph
  - Token comment (may be absent — note if missing)
  - Next-session-context paragraph
  - Session slug — synthesize from the H2 heading when a filename-safe identifier is needed (Step 3)
- **Last next-session-context** — the final `<!-- next-session-context -->` paragraph across
  all stubs (used in Section 9; a derived stub — see Step 6.7 — never supplies it)

## Step 2b — Check for meta-relevant content (project drafts only)

Skip this step if the draft path is `sessions/meta/`.

**This step never prompts and never writes a file.** It used to ask the user whether to open a
meta draft block and, on "yes", wrote `sessions/meta/YYYY-MM-DD_draft.md` — a question nobody can
answer in a scheduled run, whose answer nothing composed
([#52](https://github.com/brownm09/dev-env/issues/52),
[#892](https://github.com/brownm09/dev-env/issues/892);
[ADR-082 Addendum, 2026-10-02](https://github.com/brownm09/dev-env/blob/main/docs/adr/082-journal-compose-worktree-isolation.md)).
It now only records triggers; Step 6.7 composes them into the meta journal in this same run,
whether or not `sessions/meta/` has stubs of its own.

Using the session blocks already extracted in Step 2, scan each block's body text for
content matching the meta journal trigger criteria from `~/.claude/CLAUDE.md`:

| Trigger | Slug | What to look for |
|---|---|---|
| `CLAUDE.md` modified | `claude-md` | References to "CLAUDE.md" alongside a change, addition, or update |
| New platform constraint | `platform-constraint` | Platform-specific discovery (Windows, Git Bash, nvm, PATH, temp file paths) paired with a fix or workaround |
| Workflow failure remediated | `workflow-failure` | A hook, script, or process that failed, was diagnosed, and fixed |
| Cross-project convention established | `convention` | Language like "all repos", "global", "convention", "from now on" |
| `dev-env` PR merged | `dev-env-pr` | Any `brownm09/dev-env#N` PR reference |
| Journal structure changed | `journal-structure` | Changes to journal sections, skill logic, draft format, or token tracking |
| New canonical reference identified | `canonical-reference` | A new external resource, repo, or tool added as a persistent reference |

**Trigger slugs (exactly these seven, in table order):** `claude-md`, `platform-constraint`, `workflow-failure`, `convention`, `dev-env-pr`, `journal-structure`, `canonical-reference`.

For each **distinct** meta-relevant change — group related PRs or edits into one record instead of
writing one per mention — keep one trigger record. In this single-project flow you hold it in your
own context; in multi-project mode each Phase 1 subagent prints it as a `META_TRIGGER=` line
instead (the template's Step 2b). A record is one JSON object:

```json
{"project": "<project>", "type": "<slug>", "stub": "<stub filename>", "reason": "<one sentence: what changed and why it is meta-level>", "evidence": "<a short exact phrase copied character for character from ONE line of that stub>"}
```

`evidence` is the verification handle: a phrase of **at least three words**, copied character for
character from ONE line of a **session block** (never from the opening brief: the
`<!-- opening-brief` block, or a line beginning "Opening brief", that runs to the stub's first
heading). Step 6.7's helper rejects, by name, any record whose phrase is shorter, is
not found verbatim in the stub it cites, or occurs only in the opening brief — so copy it, never
paraphrase it, keep it to one line, markdown and punctuation included. The line you print is JSON:
escape every backslash as `\\` and every double quote as `\"` (or pick a phrase from the same line
that has neither).

If **no triggers match**, continue to Step 3. If one or more match, **do not ask the user anything
and do not create any file**: keep the records for Step 6.7 and continue to Step 3.

## Step 3 — Determine the slug

The slug for the final filename comes from the overall day's theme.

Check the draft for a clear unifying theme across session blocks:
- If one session dominated the day, use its slug
- If multiple sessions share a theme, synthesize a slug (e.g., `token-tracker-and-dev-env`)
- If the theme is unclear, synthesize the slug from the session H2 headings (e.g.,
  `v02-core-api-sprint`); if none stands out, use the slug of the session block with the most
  content

The output filename will be: `sessions/<project>/YYYY-MM-DD-<slug>.md`

**This step never prompts**, attended or unattended (dev-env#1128): state the chosen slug and
filename in the output and continue to Step 4 without waiting, the same rule the multi-project
Phase 1 template follows.

## Step 4 — Fetch real token data

Token data comes from two sources. Collect both; the JSONL log is authoritative.

**Source A — Real JSONL data (authoritative):**

```bash
TMPFILE="C:/Users/brown/.claude/scratch/tmp_tokens_YYYY-MM-DD.json"   # <-- substitute the compose date
py -3 ~/.claude/scripts/token-report.py --date YYYY-MM-DD --format json > "$TMPFILE"
node -e "
  const d = JSON.parse(require('fs').readFileSync('$TMPFILE','utf8'));
  console.log('SESSION_COUNT=' + d.length);
  d.forEach((s, i) => {
    const t = s.tokens || {};
    console.log('S' + i + '_ID=' + (s.session_id||'').slice(0,8));
    console.log('S' + i + '_BRANCH=' + (s.git_branch||''));
    console.log('S' + i + '_CWD=' + (s.cwd||''));
    console.log('S' + i + '_TURNS=' + (s.turn_count||0));
    console.log('S' + i + '_INP=' + (t.input_tokens||0));
    console.log('S' + i + '_OUT=' + (t.output_tokens||0));
    console.log('S' + i + '_CR=' + (t.cache_read_input_tokens||0));
    console.log('S' + i + '_CW=' + (t.cache_creation_input_tokens||0));
    console.log('S' + i + '_COST=' + (s.model_unpriced ? 'unpriced' : (s.estimated_cost_usd||0).toFixed(4)));
    console.log('S' + i + '_SUB=' + (s.subagent_count||0));
  });
"
```

Cleanup is optional. If you do it, make it its own Bash call with the literal path (`$TMPFILE` is
not defined in a new shell, and an `rm` chained onto other work is never auto-approved, ADR-147):
```bash
rm -f "C:/Users/brown/.claude/scratch/tmp_tokens_YYYY-MM-DD.json"
```

Also run the markdown report for use in the Token Usage section:
```bash
py -3 ~/.claude/scripts/token-report.py --date YYYY-MM-DD
```

Note the session count from the JSONL log. **Important:** the current journal-compose
session will not appear in the log yet — the Stop hook fires after this conversation ends.
That session's data will need to be added retroactively if it matters.

**Source B — Draft token comments (supplemental):**

For each stub (one session block per file), extract the
`<!-- tokens: ... -->` comment if present. Format variants:
- `<!-- tokens: input=N output=N cost≈$N -->`
- `<!-- tokens: input=N output=N cache_r=N cache_w=N cost≈$N -->`

These values were pulled from the CLI session summary at the time of writing and
should roughly match the JSONL data. Use them to correlate slugs to JSONL session rows.

**Matching JSONL rows to draft slugs:**

Sort JSONL sessions by `first_turn_ts` ascending. Match to draft session blocks in order
(first JSONL session → Session 1 slug, second → Session 2 slug, etc.).

If the JSONL count ≠ draft session block count, note the discrepancy. Possible causes:
- A scratch/exploratory Claude Code session ran that day with no corresponding draft block
- The journal-compose session itself (current) is absent from the log (expected)
- Multiple draft slugs correspond to one CLI session (unlikely but possible)

When counts don't match, use real JSONL data for Combined Totals and note which sessions
couldn't be matched by slug.

## Step 5 — Compose the 11-section document

Compose the complete document in order. Every section is required.

---

### Section 1 — Header block

```
# Session Transcript — YYYY-MM-DD

**Topic:** <one-line summary of the day's work — synthesize from all session H2s>
**Repo / Branch:** <repo and branches worked on, drawn from draft content>
**Issues closed:** <comma-separated linked issues, or "None">
**PRs merged:** <comma-separated linked PRs, or "None">
```

---

### Section 2 — Table of Contents

Generate anchor links for all H2 and H3 sections that follow.
Format: `- [Section Name](#anchor)` where anchor is lowercase, spaces → hyphens, special chars dropped.
Nest H3 entries under their parent H2 with two-space indent.

Always include these entries (in this order):
- Opening Brief
- Key Decisions
- (one entry per session dialogue section, with sub-entries for H3s)
- Open Items / Next Steps
- Token Usage
- Token Optimization Suggestions
- Next Session Context
- Reflection
- Further Reading

---

### Section 3 — Opening Brief

```
## Opening Brief

> *[paste the opening brief from the draft verbatim, or "First session for this project — no prior Next Session Context." if applicable]*
```

---

### Section 4 — Key Decisions

```
## Key Decisions

### Session N

- **<decision title>** — <rationale, one sentence>. ([§N.M](#anchor-to-dialogue-subsection)[, Issue #N](url)])
```

One `### Session N` heading per session block.
Pull decisions from the draft body — look for choices made, tradeoffs resolved, patterns adopted.
Link each decision to its dialogue subsection using the anchor format `#nN--slug`.
Link to issues/PRs where referenced in the draft.

---

### Section 5 — Dialogue sections

**PR grouping (before writing any H2s):** Scan the manifest(s) for `prs_opened` and
`prs_closed` fields, and check `OPEN_PRS` (from Step 1). For any PR number that either:
- appears in both `prs_opened` and `prs_closed` in today's manifests (same-day lifecycle), or
- appears in `OPEN_PRS` and also in `prs_closed` in today's manifests (cross-day lifecycle),

group all related session blocks under one `## Session N — <PR topic>` H2 instead of
producing a separate H2 per stub. Order: opening session content first, any iteration sessions
next, closing session content last. Annotate the end of the section with "→ merged in session N"
where N is the 1-based ordinal of the closing stub for the day. For cross-day PRs, the opening
stub is identified by the `stub` field in `OPEN_PRS` — note the original session date inline:
"(opened YYYY-MM-DD — see [stub-filename])".

Any stub that has neither `prs_opened` nor `prs_closed` set for a grouped PR but was written
on a day when that PR was open in `OPEN_PRS` should also be merged into that H2.

One `## Session N — <Title>` per session block, drawn from the draft's H2s.
Use H3s for sub-topics within a session.
Reproduce the draft content faithfully — do not summarize or omit technical detail.
Reformat for readability (code fences, bullets) but preserve meaning.

Label sessions: `## Session 1 — <slug title>`, `## Session 2 — <slug title>`, etc.

**Fidelity floor.** The composed dialogue sections must preserve the technical detail in the source stubs. As a rough heuristic, the composed document's line count should be ≥ 80% of the combined stub line count. A journal that compresses to < 50% of source-stub length is a quality failure — re-read the stubs and expand before writing. Reproduce code blocks, file paths, exact PR/issue numbers, and decision rationale verbatim where the stub provides them. Synthesis is allowed only when stubs duplicate each other; raw compression of unique content is not.

---

### Section 6 — Open Items / Next Steps

```
## Open Items / Next Steps

- [ ] <item>
- [ ] <item>
```

Extract from:
1. Any explicit "next steps" listed in draft session blocks
2. The last `<!-- next-session-context -->` block (convert implied next work to checkbox items)
3. Any items flagged as deferred or TODO in the draft

---

### Section 7 — Token Usage

```
## Token Usage
```

**Primary source is the JSONL log fetched in Step 4.** Draft `<!-- tokens: ... -->` comments
are supplemental and used only for slug labeling or when no JSONL data exists.

**7a — Per-session breakdown**

For each JSONL session row (matched to a draft slug where possible):

```
### Session N — <slug> (or <session-id[:8]> if unmatched)

| # | Field | Value |
|---|---|---|
| 1 | Model | claude-sonnet-4-6 |
| 2 | Input tokens | N |
| 3 | Output tokens | N |
| 4 | Cache read tokens | N |
| 5 | Cache write tokens | N |
| 6 | Turns | N (+N subagent turns if applicable) |
| 7 | Estimated cost | $N |
| 8 | JSONL session | `<session-id[:8]>` |
```

Name the JSONL session id in every per-session table: the raw report in 7b lists every project's
sessions, so an id cited only there attributes nothing. The sessions that belong to this project
are the rows whose `S<i>_CWD` is this project's folder under `C:\Users\brown\Git\` or one of its
worktrees; `verify` checks exactly those. Never report a stub's `input=0 output=0`
comment as a session's usage (a scheduled run cannot see its own, so it writes that placeholder);
quote it in backticks if you mention it. A stub with no JSONL row for the date (a session resumed
from an earlier day, or started late in the local evening, which `token-report.py` files under the
UTC date of its first turn) gets a line saying so instead of a table
([#1574](https://github.com/brownm09/dev-env/issues/1574)).

If a JSONL row cannot be matched to a draft slug, label it with the short session ID
and note: *"No corresponding draft session block — may be a scratch session or the
journal-compose session itself."*

If the current journal-compose session is absent from the log (expected, since Stop hook
hasn't fired yet), add a placeholder:

```
### Session N — journal-compose (current session, pending)

*Token data not yet available — Stop hook fires after this conversation ends.*
*Run `py -3 ~/.claude/scripts/token-report.py --date YYYY-MM-DD` after session close*
*to get the actual figures and update this section if needed.*
```

If **no JSONL data exists at all** for this date (e.g., token tracking was not yet active
for this project's sessions), fall back to draft comments and label each table:
*"Source: draft token comment — retroactive estimate, not from JSONL log."*
If a draft comment is also absent, use a retroactive estimate based on session scope:
short session (< 30 min) ≈ 15k input / 3k output; medium (1–2 hours) ≈ 50k / 8k;
long (> 2 hours) ≈ 100k+ / 15k+. Label: *"Retroactive estimate — no JSONL data or draft comment."*

**7b — Raw session table from token-report.py**

Insert the markdown output of `token-report.py --date YYYY-MM-DD` verbatim under a
`#### All sessions (from token-report.py)` sub-heading. This is the authoritative
unmodified record.

**7c — Combined Totals**

Sum across all JSONL rows for the date (excluding the current compose session if absent):

```
### Combined Totals

| # | Session | Input | Output | Cache R | Cache W | Turns | Cost |
|---|---|---|---|---|---|---|---|
| 1 | <slug> | N | N | N | N | N | $N |
| 2 | <slug> | N | N | N | N | N | $N |
| 3 | *(compose — pending)* | — | — | — | — | — | — |
| 4 | **Total** | **N** | **N** | **N** | **N** | **N** | **$N** |
```

Total row excludes any pending/unresolved rows.

---

### Section 8 — Token Optimization Suggestions

```
## Token Optimization Suggestions

### Session N

- <observation about context efficiency, prompt length, or tool call patterns>
- <2–4 observations per session>

### Cross-Session Patterns

- <generalizable findings that apply across sessions>
```

Observations should be specific and actionable. Examples:
- "Draft opened with full file read; a targeted grep would have reduced input by ~20k tokens"
- "Three agent spawns in one turn — could have been batched with one multi-task prompt"
- "Session ran long without a context-reset; splitting at the halfway point would have saved cache misses"

---

### Section 9 — Next Session Context

```
## Next Session Context

<paste the final <!-- next-session-context --> paragraph from the draft verbatim>
```

This section is required in all published journals — project journals and meta entries alike.

---

### Section 10 — Reflection

```
## Reflection

<2–5 bullet points covering: gaps in the work, risks introduced, strategic questions
raised but not resolved, anything surprising or worth revisiting>
```

Write this section last (logically). Pull from the full day's content.

---

### Section 11 — Further Reading

```
## Further Reading
```

1–3 primary sources per session. The goal is sources that explain the *reasoning* behind
key decisions made in that session — not tutorials or summaries. Prefer:
- Named practitioners writing from real enterprise experience
- Official documentation for technology choices
- Peer-reviewed papers or specifications
- Books with free canonical URLs (SRE book, SE@Google, etc.)

**Do this in two passes:**

**Pass 1 — Grep the source library (zero token cost):**

For each session, extract the 2–4 most significant decision keywords from the Key Decisions
section (e.g., "hexagonal architecture", "testcontainers", "monorepo", "ADR", "REST").

Grep `~/.claude/skills/sources.md` for each keyword:
```bash
grep -i "<keyword>" "~/.claude/skills/sources.md" -A 2
```

A match in the tags line of a section means that section contains relevant sources.
Read the matched entries. Select the 1–3 most directly applicable to the decisions made.
Do not cite a source just because the keyword matched — read the one-sentence relevance
note and confirm it fits.

**Pass 2 — Spawn a research subagent only if Pass 1 yields fewer than 1 source for a session:**

Use the Agent tool to spawn a general-purpose subagent with this task:

> Find 1–2 primary sources (no summaries, no blog posts without named authors) that a
> senior engineer at a company like Stripe, Netflix, Google, or Uber would cite when
> making this decision: "<decision description from Key Decisions>".
> Prefer: named-practitioner engineering blog posts, peer-reviewed papers, official specs,
> or free book chapters. Return title, author/org, URL, and one sentence on relevance.
> Do not fabricate URLs — only return sources you can verify exist.

The subagent runs in isolation so its research does not expand this session's context.
Use its output to supplement the source library entry if the source is high-quality. Do
**not** write directly to `~/.claude/skills/sources.md` — that path resolves to the
canonical dev-env checkout regardless of this skill's own engineering-journal worktree
isolation (ADR-082 isolates this skill's *engineering-journal* writes only; dev-env is a
different repo, and writing through this path from here left the dev-env canonical dirty
and blocked every session's sync hook on this machine, twice —
[dev-env#649](https://github.com/brownm09/dev-env/pull/649),
[dev-env#697](https://github.com/brownm09/dev-env/issues/697)). Format the entry exactly
as it already appears elsewhere in that file (`- **<Title>** | <Author/Org> | <URL> |`
plus an indented one-sentence relevance note on the next line), then read
`~/.claude/skills/queue-source-library-entry/SKILL.md` and execute its **Behavior**
section with `SECTION` = the appropriate tag section, `ENTRY_MARKDOWN` = the formatted
entry, and `CALLER` = `journal-compose`. This grows the library over time without extra
effort, and without ever touching the canonical dev-env checkout
([dev-env#708](https://github.com/brownm09/dev-env/issues/708)).

**Output format per session:**

```
### Session N — <slug>

- [<Title>](<URL>) — <one sentence: what this source explains and why it matters for the
  specific decision made in this session>. *(<Author/Org>, <year if known>)*
```

If a session had no externally-referenceable decisions (pure implementation/tooling work
with no architectural choices), write:
```
### Session N — <slug>

*No primary sources — session was implementation work with no architectural decisions.*
```

Do not pad with tangentially related sources to hit a count. One precise citation
is better than three loose ones.

---

## Step 6 — Write the output file

Write the composed document to:
```
C:/Users/brown/Git/engineering-journal/.claude/worktrees/compose-YYYY-MM-DD/sessions/<project>/YYYY-MM-DD-<slug>.md
```

- **Worktree-root path check.** The output path must begin with the compose worktree root
  created in Step 0.6 (`$WT`) — NOT `C:/Users/brown/Git/engineering-journal/sessions/` (the
  shared canonical checkout, which this compose must never write to). Writing anywhere else
  breaks the commit flow.

## Step 6.5 — Self-check before claiming done

After writing the file, run `wc -l` on it and compare to the combined source stub line count. If the journal is < 50% of source length, the compose is incomplete — expand it before proceeding. Report the ratio: `LINE_COUNT=<n> SOURCE_LINES=<m> FIDELITY=<n/m>`.

**Structural assertion** (mirrors the multi-project subagent template's Step 6.6 — keep the 11
`chk()` lines in sync between the two copies). Also verify every required section heading is
present — a composed journal missing a section (e.g. no `## Next Session Context`) is a quality
failure just like low fidelity:

```bash
FILE="$WT/sessions/<project>/YYYY-MM-DD-<slug>.md"
MISSING=""
chk() { grep -qE "$1" "$FILE" || MISSING="${MISSING:+$MISSING,}$2"; }
chk '^# Session Transcript — '              'header'
chk '^- \[Opening Brief\]\(#opening-brief\)' 'TOC'
chk '^## Opening Brief$'                     'Opening Brief'
chk '^## Key Decisions$'                     'Key Decisions'
chk '^## Session [0-9]+ — '                  'Session dialogue H2'
chk '^## Open Items / Next Steps$'           'Open Items / Next Steps'
chk '^## Token Usage$'                       'Token Usage'
chk '^## Token Optimization Suggestions$'    'Token Optimization Suggestions'
chk '^## Next Session Context$'              'Next Session Context'
chk '^## Reflection$'                        'Reflection'
chk '^## Further Reading$'                   'Further Reading'
[ -z "$MISSING" ] && echo "STRUCTURE=ok" || echo "STRUCTURE=missing:$MISSING"
```

If `STRUCTURE` is not `ok`, fix the missing section(s) using Step 5's exact heading text and
content, then re-run this check before proceeding to Step 6.7 (and then Step 7).

Then measure the file the way Phase 2 does, so the ratio you report is counted, not estimated
([#971](https://github.com/brownm09/dev-env/issues/971)); `meta` is measured by Step 6.7's
`install` instead:
```bash
py -3 C:/Users/brown/.claude/scripts/journal-compose-meta.py verify "$WT" YYYY-MM-DD <project> "$WT/sessions/<project>/YYYY-MM-DD-<slug>.md"
```
Exit 2 means a missing heading or a journal under 50%: fix or expand it and run it again. If it is
still under 50% after one expansion that did not raise `LINE_COUNT`, continue and put
`FIDELITY_SHORTFALL <project> <n/m>` in the Step 11 PR body. Handle its four report-only lines
(`TOC_ANCHORS`, `TOKEN_SESSIONS`, `TOKEN_PROVENANCE`, `TOKEN_PLACEHOLDER`) as Phase 2 says: fix and
re-run `verify`, or put each non-`ok` line in the Step 11 PR body as `VERIFY_REPORT <project> <line>`.

## Step 6.7 — Meta journal pass (both modes; never prompts)

Runs **once**, after every non-meta project's journal has been written and has passed its structure
check: in the single-project flow, right after Step 6.5; in multi-project mode, in Phase 2 after the
error check. It exists because Step 2b's old y/n prompt could not be answered in a scheduled run and
its `_draft.md` was never composed
([#52](https://github.com/brownm09/dev-env/issues/52),
[#892](https://github.com/brownm09/dev-env/issues/892);
[ADR-082 Addendum, 2026-10-02](https://github.com/brownm09/dev-env/blob/main/docs/adr/082-journal-compose-worktree-isolation.md)).

**This session composes meta, not a Phase 1 subagent.** Meta depends on every other project's
trigger report, its input is small and bounded, and a composer's self-report is exactly the surface
[#971](https://github.com/brownm09/dev-env/issues/971) and
[#1090](https://github.com/brownm09/dev-env/issues/1090) showed cannot be trusted — so the helper
below gates this step instead of a report.

**Skip the whole step** (`META_STATUS=none`) when there are no trigger records **and** no
`sessions/meta/YYYY-MM-DD_*.stub.md` in the worktree.

The helper is `C:/Users/brown/.claude/scripts/journal-compose-meta.py`; `$WT` is the compose
worktree. It does every write into `$WT` itself: its `install` is the gate the composed meta
journal must pass, and the shell-write hook blocks Bash redirects to stub and manifest paths
([ADR-129 Amendment 2](https://github.com/brownm09/dev-env/blob/main/docs/adr/129-journal-shell-write-guard.md)).
Use the Write tool only for the two scratch files below, never for anything under `$WT`.

1. **Collect the records.** Single-project flow: Step 2b's records. Multi-project mode: every
   `META_TRIGGER=` line from **every attempt** of every Phase 1 subagent (a re-spawned subagent's
   report does not replace its first one's), copied verbatim after the `META_TRIGGER=` prefix —
   each already carries its own `"project"`. If a project's composer failed twice and you wrote its
   journal by hand, run Step 2b over that project's stubs yourself and add those records too.
   Otherwise add nothing and drop nothing: the helper verifies, and dedupes by (project, stub,
   category, evidence line) with the latest attempt winning.
2. **Write the records file** with the Write tool, **one JSON record per line** (JSON Lines), to the
   deterministic path `C:/Users/brown/.claude/scratch/journal-compose-meta-YYYY-MM-DD.jsonl` (not
   `$$` — the next step is a separate shell). A malformed line then costs only itself: the helper
   names it and keeps the rest. Skip steps 2 and 3 when there are no records.
3. **Derive the stubs:**
   ```bash
   py -3 C:/Users/brown/.claude/scripts/journal-compose-meta.py stub "$WT" YYYY-MM-DD C:/Users/brown/.claude/scratch/journal-compose-meta-YYYY-MM-DD.jsonl
   ```
   It verifies each record against the stub it cites (the `evidence` phrase, at least three words,
   must appear there verbatim), then writes one **derived stub** per trigger category
   (`sessions/meta/YYYY-MM-DD_2359NN.stub.md`, first line `<!-- derived-meta: … -->`) and its
   manifest shard into the worktree. **Report every line it prints.** Each
   `META_TRIGGER_REJECTED` line (it carries the record's own reason) is a trigger that was *not*
   captured: carry it to the PR body (Step 11). `META_STATUS=rejected` with exit 2 (records arrived,
   none accepted) is a derived-side failure — see the failure policy below; it is **not** `none`,
   which means no triggers were reported. A write failure exits 1 and leaves the earlier derived
   set untouched or no derived files at all, never a mixture (bar a file that stayed locked, which
   it names: run `abandon` once the lock is gone). Never hand-create or hand-edit a derived stub.
4. **Compose `sessions/meta/`** in this session by following Steps 2–6.5 over every
   `sessions/meta/YYYY-MM-DD_*.stub.md` — real stubs and derived stubs together, in filename order
   (derived stubs sort last) — with these differences for a **derived stub**:
   - It is a session for the dialogue: one `## Session N — <label>` per derived stub, where
     `<label>` is the category label exactly as that stub's H2 gives it (for example
     `## Session 2 — Workflow failure remediated`; a subtitle may follow it). Keep its `###`
     blocks and cite **every `Source:` path of that stub verbatim inside that session's
     section**. The gate in step 5 checks the session and the citations per category, so a
     category you leave out, or cite from another category's section, is refused even when two
     categories share one source stub.
   - It contributes **no** Opening Brief and **no** Next Session Context: take both from the real
     stubs (Step 2). With no real stubs, the Opening Brief is the default line plus links to the
     source projects' journals composed in this run, and Next Session Context is written from the
     Open Items.
   - It has no JSONL token row, so Step 4 skips it when matching rows to stubs. When *every*
     session in the journal is derived, Token Usage is one sentence saying so, then Section 7's 7b
     raw all-sessions table labelled "full day, not meta-specific", and Combined Totals reads
     "*(Not applicable — derived sessions have no token usage of their own.)*".
   - When real meta stubs exist, Step 6.5's fidelity floor still applies to their share: `install`
     prints `REAL_SOURCE_LINES` and `REAL_FIDELITY=n/m`. If `LINE_COUNT` is below 50% of
     `REAL_SOURCE_LINES`, expand the staged file and re-run `install` before moving on (it
     replaces the journal it installed earlier in this run, so the re-run is safe). Derived
     stubs never count toward the floor.
   - The slug follows Step 3 — synthesize one, never ask — and uses lowercase letters, digits and
     hyphens, at most 80 characters. For a derived-only day use
     `meta-triggers-<project>[-<project>]`, and plain `meta-triggers` when that would be longer.

   **Write the result with the Write tool to the staging path**
   `C:/Users/brown/.claude/scratch/journal-compose-meta-staged-YYYY-MM-DD.md` — not into `$WT`.
5. **Install through the gate:**
   ```bash
   py -3 C:/Users/brown/.claude/scripts/journal-compose-meta.py install "$WT" YYYY-MM-DD C:/Users/brown/.claude/scratch/journal-compose-meta-staged-YYYY-MM-DD.md <slug>
   ```
   This replaces Step 6.5's self-check for meta. It refuses (exit 2, nothing copied) unless all
   eleven required headings are present **and**, for every derived stub, the journal has a
   `## Session N — <that stub's label>` section citing each of the stub's `Source:` paths. It
   prints `INSTALL_REFUSED` with `STRUCTURE=missing:<list>`, `SESSIONS_MISSING=<labels>` and/or
   `SOURCES_UNCITED <label> -- <path>` lines. Fix the staged file accordingly and re-run **once**.
   One session per category, and a session belongs to the category whose label its title *begins*
   with (a subtitle may follow it, and may even name another category): a real meta session that
   merely mentions a label, or whose title begins with a different one, does not satisfy it.
   `FIDELITY=n/m` is information, never a gate. It replaces a journal it installed earlier in this
   run (untracked in `$WT`), but never one the draft branch already carries: then it prints
   `META_JOURNAL_EXISTS=<path>` and exits 1 — do not overwrite or remove that file (the failure
   policy says what to do next). If git cannot say which it is (a broken worktree link, git
   missing), it prints `META_INSTALL_UNVERIFIED=<why>` and exits 1 instead — a different cause
   that the same policy treats the same way. On success it prints
   `META_JOURNAL=sessions/meta/YYYY-MM-DD-<slug>.md`, and meta is now a composed project for
   Steps 7–11.
6. **Clean up** the two scratch files, on success **and on any failure**: one standalone `rm -f`
   Bash call naming both literal paths above (the records file and the staged file), never chained
   onto another command — only a scratch-only delete is auto-approved (ADR-147). (Left behind, the
   Write tool refuses to overwrite them on a retry in a session that has not read them.)

Record two values for the later steps. They are independent: after a derived-side failure on a day
with real meta stubs, the first is set and the second is `failed:<reason>`.

- `META_JOURNAL` — the `sessions/meta/YYYY-MM-DD-<slug>.md` path `install` printed, or empty when no
  meta journal was installed. **This alone decides whether meta is a composed project** for Steps
  7–11: its README (Step 7), the Step 8b scan paths, the staging in Step 10 and Phase 2, and the
  Step 10.5 note all key on it, never on `META_STATUS`.
- `META_STATUS` — what the PR body says (Step 11): `composed` (the journal path and `stub`'s
  accepted/rejected counts), `none` (no triggers were reported), or `failed:<reason>`.

**Failure policy — a trigger report can never stop the compose.** Before this step existed, trigger
reports could not block a compose, and they still must not. Two kinds of failure, treated
differently:

- **Derived-side failure:** `stub` exits 1 or 2 (every record rejected, an unreadable records file,
  a write failure); the helper cannot run; `install` is refused twice (exit 2) while derived stubs
  are present; or, with no real meta stubs, `install` prints `META_JOURNAL_EXISTS=` (the draft
  branch already carries a composed meta journal for the date, which must be left alone) or
  `META_INSTALL_UNVERIFIED=` (git could not say, so nothing is replaced). Run
  `py -3 C:/Users/brown/.claude/scripts/journal-compose-meta.py abandon "$WT" YYYY-MM-DD` (derived
  files must not linger), set `META_STATUS=failed:<reason>`, and list every trigger not captured
  (the `META_TRIGGER_REJECTED` lines, or the records themselves) for the PR body, with a pointer to
  [REFERENCE.md → Late meta entry recovery](https://github.com/brownm09/dev-env/blob/main/docs/REFERENCE.md#late-meta-entry-recovery).
  Then, **if real meta stubs exist, compose them on their own**: redo step 4 for the real stubs
  only, and `install` (with no derived stubs it prints `SOURCES_CITED=n/a`; that sets
  `META_JOURNAL` while `META_STATUS` stays `failed:<reason>`). With no real stubs, carry on without
  meta (`META_JOURNAL` stays empty).
- **The real-stub journal cannot be installed** (it is refused twice with no derived stubs present,
  or `install` prints `META_JOURNAL_EXISTS=` while real meta stubs are present — stubs added to an
  already-composed day, the `reconcile-late-stubs.py` case — or `META_INSTALL_UNVERIFIED=`): meta is
  then an ordinary project that failed — stop and report, as Phase 2's error check does for any
  project. (git failing inside `$WT` would stop Step 10 anyway.)

Steps 7, 8, 8a, 8b, 9 and 9.5 then run for meta like any other project whenever `META_JOURNAL` is
set — 8a and 8b included, so the stray-output scan covers meta's journal and folder README. Step 9's existing `rm` globs consume the
derived stubs and manifest shards; they are untracked, so nothing about them reaches a commit.

**The "Nth-plus consecutive tracked compose day" count for
[dev-env#1119](https://github.com/brownm09/dev-env/issues/1119) is read, never derived from prose**
([#1438](https://github.com/brownm09/dev-env/issues/1438)). An occurrence is a Write or Edit into
`$WT` refused with "belongs to a different worktree"; since Step 0.6 enters `$WT`, a refusal means
that step was skipped or failed, so say which. When the day confirms an occurrence,
run `py -3 C:/Users/brown/.claude/scripts/journal-1119-count.py record "$WT/dev-env-1119-count.txt" YYYY-MM-DD`
(first ever run: add `--base <N>`, the count the latest README prose states) and use its
`ORDINAL=` in every README bullet and the meta journal, then `git add` the file with the commit's
other paths. It is idempotent, and it depends only on the file's content. On a Step 10.5
`MANUAL_RECONCILE`, take `origin/main`'s copy of the file, run `record` again, and re-read
`ORDINAL=`; do not re-count prior prose.

## Step 7 — Update the folder README

Operating inside the compose worktree (`$WT`) for the rest of this skill. Check whether
`sessions/<project>/README.md` exists (i.e. `$WT/sessions/<project>/README.md`).

**If it does not exist**, create it with this structure:
```markdown
# <Project Name> — Journal

Session transcripts for the `<project>` project.

## Progress Summary

<2–3 sentence narrative: what the project is, what phase it is currently in,
and what the most recent session accomplished or decided. Write from the perspective
of someone opening this folder for the first time.>

**Where to start next session:** <paste the Next Session Context from the journal
you just wrote, so the folder README always points to the current thread.>

## Entries

| Date | Session | Topics |
|---|---|---|
| YYYY-MM-DD | [<slug title>](<filename>.md) | <comma-separated topic keywords> |
```

**If it already exists**, read it and append a new row at the bottom of the Entries table,
which runs oldest first. In the
Progress Summary, **replace** the latest-day paragraph with one for today's journal and
**replace** the single `**Where to start next session:**` line with today's Next Session
Context. Never append a second paragraph or a second "Where to start" line: the Entries
table is the chronological record, and `sessions/<project>/progress-history.md` (where one
exists) is a frozen archive nothing writes to. Keep the Progress Summary's line linking
`progress-history.md` as it is. This is engineering-journal `CLAUDE.md`'s
*README update rule: replace, never stack*
([engineering-journal#370](https://github.com/brownm09/engineering-journal/issues/370)).

## Step 8 — Update the top-level README

Read `$WT/README.md`.

The top-level README uses a hub-and-spoke layout: **no inline entry tables**. Each project
section uses a labeled-bullet structure (defined in `engineering-journal/CLAUDE.md` →
`## Top-level README Format`). Entry tables live only in the folder READMEs (already updated
in Step 7).

For the project you just composed:
- Find its `### <Project Name>` section in the top-level README
- Update the bullets to reflect any changes from today's journal (Open Items, Next Session
  Context, PRs opened/merged)
- **Replace, never stack:** the section keeps at most one `**Recent (YYYY-MM-DD):**`
  bullet (today's replaces the previous day's), one `**Open:**` and one `**Next:**`, each
  rewritten as a whole. Never prefix today's text to the old bullet, never wrap the old text
  in a `(Previously: ...)` tail, never add a second bullet with the same label. An item that
  is still open from an earlier day is carried forward by name in `**Open:**` (check its
  state on GitHub), not by keeping the old sentence
- **Hyperlink every PR and issue reference** — `[#N](https://github.com/owner/repo/pull/N)`
  for PRs, `[#N](https://github.com/owner/repo/issues/N)` for issues
- Omit any bullet whose value is empty — never write placeholder dashes
- Do not add entry rows — the folder README owns the table

Top-level entry format (labeled bullets, no prose block):
```markdown
### <Project Name>

<One-line lead sentence — what the project is; no dates or status.>

**Status:** Archived / Superseded / Complete   ← only for finished projects; omit for active ones
**Recent (YYYY-MM-DD):** [#N](url) — description, [#M](url) — description   ← the latest composed day; replaces the previous Recent bullet
**Open:** [#N](url) — topic; [#M](url) — topic   ← use `None` if explicitly closed out; omit if not applicable
**Next:** One concrete sentence.   ← omit if no clear next step; no dates
**Repo:** [owner/repo](https://github.com/owner/repo)   ← always include
**Journal:** [sessions/<project>/](sessions/<project>/README.md)   ← always include
```

If the project does not yet appear in the README, add a new `### <Project>` section
under `## Projects` using this format.

## Step 8a — Update top-level "Start here" dashboard block

After Step 8, refresh the marker-delimited block at the top of `engineering-journal/README.md`. This block surfaces a freshness stamp and the top 3–5 cross-project priorities, drawn from (a) priorities flagged in today's manifests, (b) PRs currently open across projects, and (c) open issues labeled `start-here` across project repos — top 5 across all sources, deduped by ref. It is rewritten on every compose; it is not hand-edited between composes. See [ADR-032](https://github.com/brownm09/dev-env/blob/main/docs/adr/032-journal-start-here-dashboard.md) for rationale.

**First, resolve each project to its GitHub repo slug (Source 3's input):**

```bash
# Deterministic path, NOT $$ -- this file is written here and read by the aggregation block
# below, which runs as a separate Bash call in its own shell. Shell variables do not carry
# across Bash calls and `$$` would resolve to a different PID there, so both blocks must spell
# the same literal path. Substitute the compose date, as in the aggregation block below.
MAPFILE="C:/Users/brown/.claude/scratch/tmp_repo_map_YYYY-MM-DD.json"
py -3 C:/Users/brown/.claude/scripts/journal-project-repo-map.py "$WT" --json "$MAPFILE"
```

This reads the **root** `README.md` — the canonical project→slug mapping, which Step 8 has just
regenerated — pairing each `### ` section's `**Repo:**` bullet with its `**Journal:**
[sessions/<project>/` bullet, and falls back to `sessions/<project>/README.md`'s
`Repo:`/`Repository:` line. **Report every `SOURCE3_SKIP` line it prints to the user** — a
skipped project is precisely what used to be invisible (see below).

- **Exit 0:** proceed. `SOURCE3_SKIPPED=N` with N>0 is information, not failure — some projects
  legitimately have no repo (e.g. `engineering-journal` itself).
- **Exit 1 (`SOURCE3_MAPPING_EMPTY`):** projects exist and none resolved. Report it and
  **continue** the compose with Source 3 contributing nothing — same convention as
  `START_HERE_INSERT_FAILED` below; one dashboard sub-source must never abort a compose.
- **Exit 2:** usage error — `$WT` is not an engineering-journal checkout. Check the worktree path.

**Why a script rather than an inline regex.** Source 3 previously resolved slugs with a
`Repo:`-matching regex applied to `sessions/<proj>/README.md`. That regex matched **zero** of the
11 project READMEs, so Source 3 never contributed an entry for any repo from the day it was added
([dev-env#292](https://github.com/brownm09/dev-env/issues/292)) until
[dev-env#1045](https://github.com/brownm09/dev-env/issues/1045). Ten of the eleven carry no repo
line at all — so no per-project pattern, however wide, could resolve them — and the one that does
spells it `**Repository:**`, which `Repo:` is not a substring of. The loop's bare `continue` made
the whole thing silent: a project skipped for a broken mapping looked exactly like a project with
no labeled issues. Hence both halves of the fix — the canonical mapping source, and a named skip
line for every project that misses it.

**Then aggregate the priority list (max 5 entries, deduped by `ref`):**

```bash
# The map file is the resolver block's literal MAPFILE path, spelled out because shell variables
# don't carry across Bash calls. Substitute the compose date in all three places.
node C:/Users/brown/.claude/scripts/journal-start-here-aggregate.js "$WT" YYYY-MM-DD \
  "C:/Users/brown/.claude/scratch/tmp_repo_map_YYYY-MM-DD.json" \
  "C:/Users/brown/.claude/scratch/tmp_start_here_YYYY-MM-DD.json"
```

The script reads three sources in order until it has 5 entries: `priorities` in the compose
date's manifests, then the open-PR records, then open `start-here` issues in each repo the map file
lists. When there are `start-here` issues, it holds a reserve of up to 2 places for them, taken from
the open PRs only, so open PRs can no longer fill every place and starve the label; flagged
priorities are never displaced, and places the open PRs leave empty go to the issues too
([dev-env#1059](https://github.com/brownm09/dev-env/issues/1059)). It prints `PRIORITY_COUNT=N` and writes the list to the last path. Exit 2 is a usage error:
a bad date or a `$WT` with no `sessions/` directory. A Source 3 problem never aborts it; it prints
`SOURCE3_MAP_UNREADABLE`, `SOURCE3_QUERY_FAILED` or `SOURCE3_QUERY_UNPARSEABLE` on stderr and
carries on.

The open-PR records are read before Step 9.5 reconciles them, and Step 9.5 covers only the
composed projects, so the script asks `gh` for each record's PR state itself: a merged or closed PR
is left out and named as `SOURCE2_SKIPPED_RESOLVED <ref> <state>`; a state `gh` cannot give keeps
the entry and prints `SOURCE2_STATE_UNKNOWN`
([dev-env#891](https://github.com/brownm09/dev-env/issues/891)). **Report every
`SOURCE2_STATE_UNKNOWN` line to the user**, as for `SOURCE3_SKIP`: it means `gh` could not answer,
and that entry may be a PR that has already merged.

**Why a committed script.** This step used to be an inline `node -e "..."` block that wrote the
output file, and the shell-content write guard
([ADR-138](https://github.com/brownm09/dev-env/blob/main/docs/adr/138-shell-content-write-guard.md))
blocks an inline interpreter script that writes a file. Every compose that followed the skill
literally was blocked there and had to improvise
([dev-env#1101](https://github.com/brownm09/dev-env/issues/1101)). Don't paste the logic back inline.

**Render the block:**

Read `C:/Users/brown/.claude/scratch/tmp_start_here_YYYY-MM-DD.json` (an array of `{source, project, label, ref, why, url?}` objects, max 5).
For each entry, render one numbered bullet per the rules below the template.

```
<!-- start-here:begin -->
**Last composed:** YYYY-MM-DD

## Start here

Top priorities across all projects (max 5):

1. **[<ref-or-label>](<url>) — <label>** *(<project>)* — <why>
2. ...

<!-- start-here:end -->
```

If `PRIORITY_COUNT=0`, render the body as `*No flagged priorities and no open PRs.*` (omit the numbered list).

For each item:
- If the source is `open-prs` or `issue`, use `url` directly as the link target.
- Else if `ref` (post-normalization) matches `repo#N` or `owner/repo#N`, render the link as `https://github.com/<owner>/<repo>/pull/N`. Use `brownm09` as the owner when the manifest ref omits it. A GitHub `/pull/N` URL 302s to `/issues/N` when N is an issue, so always emitting `/pull/` is safe.
- If neither a `url` nor a parseable `ref` is available, render the label without a link.
- Always italicize the project name in parentheses after the label.
- Append `— <why>` only if `why` is non-empty.

**Insert or replace in `engineering-journal/README.md`:**

1. Read the current README.
2. If `<!-- start-here:begin -->` and `<!-- start-here:end -->` both exist, replace everything between (and including) the markers with the new block.
3. Otherwise, insert the new block immediately above the first `## Projects` heading, with one blank line before `## Projects`.
4. Use the Edit tool with `replace_all: false` — there is only ever one such block in the file.
5. **Anchor-missing abort:** if neither the marker pair nor a `## Projects` heading is present, do not silently skip. Report `START_HERE_INSERT_FAILED: anchor not found` to the user and continue the compose (Step 9 onward) — the rest of the journal still ships, but the dashboard refresh is flagged so the README structural drift gets diagnosed.

The block lives above any `## Projects` H2 and below the file's top-level `# Engineering Journal` title.

Tell the user: "Start here block refreshed with N item(s). Source 3 resolved R project(s),
skipped S: `<project — reason, one per skip>`." Report the skip list even when it is empty
(`skipped 0`) — a visible zero is what makes a later non-zero meaningful. Also surface any
`SOURCE3_QUERY_FAILED` / `SOURCE3_QUERY_UNPARSEABLE` / `SOURCE3_MAP_UNREADABLE` line the
aggregation printed to stderr: a resolved project whose `gh` query then failed, or a map file that
could not be read at all, is a *different* problem from an unresolved project (most often an
exhausted GraphQL budget, or the two blocks above having drifted to different `MAPFILE` paths), and
each is equally invisible if swallowed.

Clean up (literal paths — `$MAPFILE` was set in an earlier, separate shell and is not defined
here):
```bash
rm -f "C:/Users/brown/.claude/scratch/tmp_start_here_"*.json \
      "C:/Users/brown/.claude/scratch/tmp_repo_map_YYYY-MM-DD.json"
```

**Promoting an issue to the dashboard:**

To promote an open issue to the top-level dashboard, apply the `start-here` label in its repo:
```bash
gh issue edit <N> --repo <owner/repo> --add-label start-here
```
The label is auto-created on first use. Remove it when the issue is no longer top-priority.

**The label only works for a repo Source 3 can resolve.** A `start-here` label applied in a repo
whose `sessions/<project>/` directory does not resolve to a slug is inert — the repo is never
queried. Check with the resolver directly before assuming a labeled issue will surface:

```bash
py -3 C:/Users/brown/.claude/scripts/journal-project-repo-map.py C:/Users/brown/Git/engineering-journal
```

If the project appears on a `SOURCE3_SKIP` line, give it a `### ` section in the root `README.md`
with `**Repo:**` and `**Journal:**` bullets (Step 8's format) — that is the canonical fix, and it
is what makes the project visible to every later compose. Note also that the reserve comes out of
the open PRs only: a labeled issue can be correctly resolved and still not appear on a day with 4
or more flagged priorities, or when 2 earlier labeled issues already hold the reserve.

## Step 8b — Scan composed output for stray terminal output

Every file this compose writes now exists — the journal entry (Step 6), the folder README
(Step 7), and the top-level README (Steps 8/8a). Scan them all before Step 9 deletes the
stubs, so a hit can still be reconciled against the sources that produced it:

```bash
py -3 C:/Users/brown/.claude/scripts/validate-composed-output.py \
  "$WT"/sessions/<project>/YYYY-MM-DD-<slug>.md \
  "$WT"/sessions/<project>/README.md \
  "$WT"/README.md
```

In multi-project mode, pass every project's journal entry and folder README in the same
invocation (absent paths are skipped, so an unmatched glob is harmless). When `META_JOURNAL` is
set (Step 6.7 installed a meta journal), add `"$WT"/sessions/meta/YYYY-MM-DD-<meta-slug>.md` and
`"$WT"/sessions/meta/README.md` — in the single-project flow as well — so the meta journal and its
README get the same scan.

- **Exit 0:** No stray terminal output — proceed to Step 9.
- **Exit 1:** Read every region the script prints. It reports `file:line`, which check fired,
  and the full offending line. **Do not delete a flagged block on sight**, and do not
  auto-"clean" it — see the warning below. For each hit:
  - **Stray output** → remove it *and* restore whatever prose it overwrote. The stubs still
    exist (Step 9 has not run), so diff the region against its source stub to recover the
    original wording.
  - **Intentional documentation** (a journal entry quoting a git error, which is legitimate
    and common) → wrap it in a code fence or an inline code span. Both are exempt from the
    check, and both are how it should have been written anyway.

  Re-run until exit 0, then run the README format check at the end of this step.

**Why this is advisory and never auto-corrects.** The 2026-07-11 compose spliced a `git rebase`
usage message mid-paragraph into `sessions/dev-env/README.md`'s Progress Summary and it survived
~8 later compose passes and 11 days (engineering-journal#183). The paste was *self-concealing*:
it ate the middle of a sentence and welded a surviving real fragment — `" pattern that
auto-closes open PRs. ADR count now at 101+."` — onto the tail of a `git branch
--set-upstream-to` line. Deleting the machine-looking block would have silently dropped
content. That same compose also mis-attributed an issue number elsewhere in the file
(engineering-journal#185), so treat a hit as a signal to re-read the *whole* composed file,
not just the flagged lines.

This does **not** overlap Step 6.5's structural assertion (dev-env#467): that one checks
*headings*, and only on journal *entries*, so mid-paragraph body text in a README passes it
cleanly. See [ADR-121](https://github.com/brownm09/dev-env/blob/main/docs/adr/121-composed-output-stray-terminal-scan.md)
(dev-env #894).

**README format check.** Once the stray-output scan exits 0, check the README update rule
(engineering-journal#370) over the root `README.md` and every folder README:

```bash
if [ -f "$WT/scripts/check-readme-format.js" ]; then
  node "$WT"/scripts/check-readme-format.js "$WT"
else
  echo "README format check skipped: $SOURCE_BRANCH predates scripts/check-readme-format.js (engineering-journal#370)"
fi
```

- **Skipped:** the draft branch was cut before the checker landed on `main`, so its READMEs are
  still the old stacked ones. Don't migrate them here; proceed to Step 9. Step 10.5 runs the
  check on the compose branch, cut from `origin/main`, if the draft conflicts, and the next
  compose's check catches anything left on `main` otherwise.
- **Exit 0:** proceed to Step 9.
- **Exit 1:** each line names a README and the rule it breaks (a second `**Recent**`/`**Open:**`/
  `**Next:**` bullet, an undated `**Recent:**` label, a `(Previously:` chain, a line of only `)`,
  more than one "Where to start next session" or dated day paragraph, a dropped link to
  `progress-history.md`, an Entries row dated before the row above it, or no dated Entries rows
  at all, which means the table's format changed and the checker needs updating). A `note:` line about
  a long Progress Summary is a prompt to check it, not a failure. For an Entries row out of
  order, which a clean 3-way merge in Step 10.5 can produce (dev-env#1177), move the row to its
  place by date and delete nothing. Otherwise rewrite that part of the README to one
  current bullet or paragraph per Steps 7 and 8, keeping today's and deleting the older one
  (older text is already in the journal entries; don't move it into `progress-history.md`),
  and re-run until exit 0. A violation in a
  project this compose didn't touch was already on `main`: fix it the same way in this compose.

## Step 9 — Delete stubs, manifests, and lock files

Delete all stubs and this day's manifest for the date and release the compose lock. Delete the
per-session manifest shards (ADR-056) **and** any legacy per-day manifest. **Do not** delete the
open-PR records (`open-prs.jsonl` or the `open-prs/` shard directory) here — that happens
deliberately in Step 9.5, which follows. For `sessions/meta/` these same globs also consume the
derived stubs and manifest shards Step 6.7 created (`YYYY-MM-DD_2359NN`); they are untracked, so
they never reach a commit:
```bash
rm "$WT"/sessions/<project>/YYYY-MM-DD_*.stub.md
# per-session manifest shards (ADR-056)
rm -f "$WT"/sessions/<project>/YYYY-MM-DD_*.manifest.jsonl
# legacy per-day manifest (pre-ADR-056; harmless if absent)
rm -f "$WT"/sessions/<project>/YYYY-MM-DD.manifest.jsonl
rm -f "$WT"/sessions/<project>/.draft-compose.lock
```

**Verify Step 9 actually finished before proceeding — do not trust the step title alone.**
[dev-env#1005](https://github.com/brownm09/dev-env/issues/1005) found `.manifest.jsonl` deletion
leaking past composes silently (across both a normal multi-project compose and multiple
recovery-pass composes) while `.stub.md` deletion never did — because a prior version of this
step's own heading and the Multi-project mode Phase 2 checklist both named only "stub files and
lock," so an agent reconstructing the step from its title rather than re-reading the full `rm`
block above could plausibly reproduce the title's scope and genuinely omit the manifest deletion,
which was never name-checked there. Re-glob for this project immediately after the `rm` block
above and require zero matches before moving on:
```bash
LEFTOVER=$(ls "$WT"/sessions/<project>/YYYY-MM-DD_*.stub.md \
              "$WT"/sessions/<project>/YYYY-MM-DD_*.manifest.jsonl \
              "$WT"/sessions/<project>/YYYY-MM-DD.manifest.jsonl 2>/dev/null)
[ -z "$LEFTOVER" ] && echo "STEP9_CLEAN=ok" || echo "STEP9_CLEAN=leftover:$LEFTOVER"
```
If `STEP9_CLEAN` reports any leftover path, re-run the matching `rm` command(s) above for exactly
those paths, then re-run this check. **Do not proceed to Step 9.5 or Step 10 while any stub or
manifest file remains for this date** — an incomplete Step 9 must never reach the commit.
Multi-project mode: run this check for every project in the Phase 2 per-project loop, not once
for the whole run — a leftover in one project must not be masked by a clean result in another.

For legacy single-file compose, delete the draft file instead:
```bash
rm "$WT"/<draft-file-path>
```

Tell the user: "Draft artifacts deleted."

**Lock file hygiene:** `.draft-compose.lock` is ephemeral and must never be committed. If it
appears in `git status` as an untracked file during compose, that is expected — `git add -u`
(Step 10) will not stage it because it has never been committed. Do not run `git add .` or
`git add sessions/<project>/` (without `-u`) — that would stage the lock file.

## Step 9.5 — Reconcile open-PR shards

This step deliberately replaces a sweep that worktree isolation removes: `reconcile-open-prs.py`
(a `UserPromptSubmit` hook) already unlinks merged-PR shards in the *canonical* working tree, but
never commits — by its own docstring, it leaves them "dirty for the next stub commit" to pick up.
Since compose no longer touches the canonical's working tree at all, that pickup never happens
anymore. This step is the deliberate, verified replacement, continuing the exact precedent
engineering-journal [PR #150](https://github.com/brownm09/engineering-journal/pull/150)'s body
already set ("...all verified merged via gh before deletion").

For every `open-prs/<N>.json` shard for this project in the compose worktree, look up its PR's
state and remove it if resolved:

```bash
RECONCILED=""
for SHARD in "$WT"/sessions/<project>/open-prs/*.json; do
  [ -f "$SHARD" ] || continue
  URL=$(node -e "console.log((JSON.parse(require('fs').readFileSync('$SHARD','utf8')).url)||'')")
  N=$(basename "$SHARD" .json)
  REPO=$(echo "$URL" | sed -E 's#https://github.com/([^/]+/[^/]+)/pull/.*#\1#')
  if [ -z "$REPO" ]; then
    echo "WARNING: shard $SHARD has no parseable url — cannot reconcile, keeping as-is"
    continue
  fi
  STATE=$(gh pr view "$N" --repo "$REPO" --json state --jq .state 2>/dev/null || echo "")
  case "$STATE" in
    MERGED|CLOSED) git -C "$WT" rm --quiet -- "$SHARD" && RECONCILED="$RECONCILED $REPO#$N($STATE)";;
    *) : ;;  # OPEN, or gh call failed → keep (conservative — mirrors reconcile-open-prs.py's own default)
  esac
done
echo "RECONCILED_SHARDS=${RECONCILED:-none}"
```

If a legacy `open-prs.jsonl` exists for this project, apply the same per-entry state check to
each line, rewrite the file with only the still-open entries (or delete it if now empty), and
`git -C "$WT" add` the result.

Carry `RECONCILED_SHARDS` forward — it goes into the Step 11 PR body. On the Step 10.5
conflict-recovery path, these deletions are picked up automatically by that step's
diff-and-replay against `$MERGE_BASE`..`$PREV` — no manual re-application needed. (The one
exception is a path `origin/main` independently *modified* after the draft branch deleted it;
that is reported as `MANUAL_RECONCILE` rather than blind-deleted — see Step 10.5.)

## Step 10 — Commit

**First, prove nothing for the date was left behind.** This is a tree-wide net behind Step 9's
per-project `STEP9_CLEAN`: it also catches a project Step 1 never discovered and any
`YYYY-MM-DD_draft.md` (the file old Step 2b wrote and nothing composed,
[#892](https://github.com/brownm09/dev-env/issues/892)):

```bash
py -3 C:/Users/brown/.claude/scripts/journal-compose-meta.py check-clean "$WT" YYYY-MM-DD
```

Exit 2 names every leftover. **Do not stage or commit while it exits non-zero**, and do not clear
it with a blind `rm`:

- A stub or manifest shard of a project **this run composed** (meta included) is an input the run
  meant to consume: `git -C "$WT" rm --quiet -- <path>`, then re-check.
- A derived stub or a `*.tmp-*` file: run Step 6.7's `abandon`, then re-check.
- Anything else — a project this run did not compose, an orphan manifest, a
  `YYYY-MM-DD_draft.md`: **stop and report.** It is content nobody composed, and deleting it would
  lose it. A `_draft.md` is routed to Step 6.7 or the late-meta runbook, never to the bin.

This proves the date's inputs are consumed; it does not verify any subagent's self-report
([#971](https://github.com/brownm09/dev-env/issues/971),
[#1090](https://github.com/brownm09/dev-env/issues/1090)).

Then stage. This block is every run's:

```bash
git -C "$WT" add sessions/<project>/YYYY-MM-DD-<slug>.md
git -C "$WT" add sessions/<project>/README.md
git -C "$WT" add README.md
# Stage deleted stubs/shards and Step 9.5's reconciled open-PR shards
git -C "$WT" add -u sessions/<project>/
```

**When `META_JOURNAL` is set, also run this block** (that includes a day whose triggers failed but
whose real meta stubs were composed). These are real commands, not options; skip them and
`check-staged` below fails:

```bash
git -C "$WT" add sessions/meta/YYYY-MM-DD-<meta-slug>.md sessions/meta/README.md
git -C "$WT" add -u sessions/meta/
```

**Then prove the commit will contain what the working tree describes.** `check-clean` reads the
working tree, but the commit is built from the index. A stub deleted on disk but never staged, or a
composed journal never `git add`-ed, passes `check-clean` and still ships real meta stubs to `main`
uncomposed — the #892 shape — with no meta journal in the commit:

```bash
py -3 C:/Users/brown/.claude/scripts/journal-compose-meta.py check-staged "$WT" YYYY-MM-DD
```

Exit 2 lists each `UNSTAGED` path (`??` untracked, or a ` D` / ` M` change not in the index). Stage
it with `git add` or `git rm` if it belongs to a project this run composed; otherwise stop and
report. Only compose lock files are exempt.

**Verify what's staged before committing.** Unlike the per-session stub workflow (which
pathspecs its commit to a short, fixed file list), this step's `git add -u sessions/<project>/`
stages a variable number of deletions, so a static pathspec doesn't fit cleanly:

```bash
git -C "$WT" diff --cached --name-only
```

Every line must be `README.md`, `sessions/<project>/README.md`,
`sessions/<project>/YYYY-MM-DD-<slug>.md`, or a path under `sessions/<project>/` that this
compose run itself just consumed — a stub, a manifest shard, a legacy `.manifest.jsonl` /
`open-prs.jsonl` being drained, or an `open-prs/<N>.json` shard **that appears in this run's
`RECONCILED_SHARDS` list from Step 9.5** — or, when `META_JOURNAL` is set, the same shapes
under `sessions/meta/` plus `sessions/meta/YYYY-MM-DD-<meta-slug>.md` (derived stubs and their
manifest shards never appear here: they are untracked). Because the compose worktree is private to this run
(nothing else ever writes to it), anything else in the staged diff signals a mistake in the
compose flow itself — not a concurrent session — but still means **stop**; do not commit until
you understand what produced it.

```bash
py -3 C:/Users/brown/.claude/scripts/journal-compose-meta.py check-staged "$WT" YYYY-MM-DD || { echo "STOP: check-staged failed; nothing is committed"; exit 1; }
git -C "$WT" commit -m "[docs] Add YYYY-MM-DD journal: <slug>"
TIP=$(git -C "$WT" rev-parse HEAD~1)
git -C "$WT" push origin "$TIP:refs/tags/composed/$SOURCE_BRANCH/${TIP:0:12}" || { echo "STOP: stub-history tag push failed; nothing else is pushed"; exit 1; }
git -C "$WT" push origin "HEAD:refs/heads/$SOURCE_BRANCH"
echo "$TIP"
```

The first line re-runs the check inside the commit block, so a commit can never be built from an
index the check rejects, whatever happened to the index since the earlier run.

Note the printed SHA: it is the **pre-compose draft tip**, the last commit that still holds
the day's stubs. Step 11's PR body records it, because on the Step 10.5 conflict path the draft
branch is deleted and no commit in the compose PR contains the stubs — the late-meta runbook reads
them from this SHA.

**The tag keeps every stub's own commits for good** ([ADR-091](https://github.com/brownm09/dev-env/blob/main/docs/adr/091-journal-stop-check-archive-reminder-blocking.md)
Amendment 9). Composing squash-merges and deletes the draft branch and removes the stubs, so
without it the commit that wrote a stub is reachable only from one machine's reflog, for about 30
days, and archive criterion 5 can't read its time. The tag is pushed before anything else and
before any branch is deleted, so a failed push stops the run with nothing published; the SHA in
its name keeps a re-run of the same branch from colliding with an earlier tag. Never delete
`refs/tags/composed/*`.

A rejected push follows the Step 0.6 push-failure rule — except a rejection from the pre-push
hook's merged-draft-branch block, which means the day already has a merged PR from `draft/` or
`compose/`, for a prior day (the #147-morning/#150-evening shape). This commit already succeeded,
so skip Step 10.5's merge-tree probe entirely and jump directly to its `CONFLICT_LINES > 0` recovery block
below, exactly as if a conflict had been detected. (Skipping the probe used to leave
`$MERGE_BASE` — which the probe is the only place to compute — unset on this route;
`journal-compose-replay.sh` now derives it from `$PREV` itself, so the jump is safe.)

### Write the compose checkpoint (before Step 10.5, on every route)

Everything Steps 10.5 and 11 need lives only in this conversation, and a long compose is often
compacted around here: on 2026-07-17 a compaction lost the in-flight Step 10.5 recovery state
([#1348](https://github.com/brownm09/dev-env/issues/1348)). So once the Step 10 commit exists,
whether its push succeeded or was rejected, and in both single- and multi-project mode, put that
state on disk before Step 10.5 starts. First read the two SHAs (one read-only call):

```bash
git -C "<the literal WT path>" rev-parse HEAD HEAD~1
```

The first line is the **compose commit** (Step 10.5's `PREV`), the second the pre-compose draft
tip. Then write `C:/Users/brown/.claude/scratch/journal-compose-checkpoint-YYYY-MM-DD.json` with the
**Write tool** (never `echo` or a heredoc). It lives in scratch, outside both the shared canonical
and `$WT`, so it can never be staged and survives the worktree's removal. Literal values only:

```json
{
  "date": "YYYY-MM-DD",
  "source_branch": "<SOURCE_BRANCH: draft/YYYY-MM-DD or draft/YYYY-MM-DD-recovery>",
  "wt": "C:/Users/brown/Git/engineering-journal/.claude/worktrees/compose-YYYY-MM-DD",
  "compose_commit": "<first SHA above>",
  "pre_compose_draft_tip": "<second SHA above>",
  "push": "pushed | rejected-merged-draft-block",
  "composed_files": ["sessions/<project>/YYYY-MM-DD-<slug>.md", "..."],
  "reconciled_shards": ["<N>", "..."],
  "step9_deleted": ["<every stub/manifest path Step 9 deleted>", "..."],
  "lock_takeovers": ["<project>", "..."],
  "meta_status_line": "<Step 6.7's Meta journal: line, with any META_TRIGGER_REJECTED lines>",
  "pr_head": null,
  "both_changed": null,
  "tile_shard_kept": null,
  "readme_notes": null
}
```

`composed_files` includes the meta journal when `META_JOURNAL` is set. Empty lists are `[]`, never
omitted. Step 10.5 fills `both_changed`, `tile_shard_kept` and `readme_notes` (on the conflict path) as soon
as the replay prints them, and `pr_head` after the push, with the Edit tool. Step 11 deletes the file after cleanup, and Step 0.6 deletes any left by an earlier
run for the same date, so a later compose never picks up a stale one.

**Before proceeding to Step 11**, run Step 10.5 to check whether the draft branch can be
cleanly merged into main. Do not skip this check — a conflicting draft branch requires a
different PR head.

## Step 10.5 — Detect merge conflict; switch to compose branch if needed

**Recovering after a compaction.** If this conversation no longer holds the concrete values this
step and Step 11 use (the worktree path, `SOURCE_BRANCH`, `PREV`, the composed file names, the
Step 9.5 and Step 6.7 carry-forwards), **Read** the checkpoint Step 10 wrote,
`C:/Users/brown/.claude/scratch/journal-compose-checkpoint-YYYY-MM-DD.json`, and take them from
there; do not re-derive them from memory, the canonical's branch or a glob. Trust it only when its
`date` is this compose's date and, until Step 11's cleanup removes the worktree, its `wt` still
exists. A missing `wt` with `pr_head` set means Step 11 was under way: find the PR with
`gh pr list --repo brownm09/engineering-journal --head <pr_head> --state all`, and carry on from
whichever of its merge, ref delete, cleanup and leak check has not happened. Otherwise locate
yourself in the worktree:

- `git -C "<wt>" branch --show-current` prints nothing (detached): the recovery block below has not
  started. If `pr_head` is set, the probe already ran: go to Step 11 with it. If `push` is
  `rejected-merged-draft-block`, skip the probe and run the recovery block, as Step 10 says.
  Otherwise run the probe.
- It prints `compose/YYYY-MM-DD`: the recovery block is under way. Use the checkpoint's
  `compose_commit` as `PREV`. **Never** re-run `PREV=$(git -C "$WT" rev-parse HEAD)` here: HEAD is
  now `origin/main`'s tip, and replaying from it replays nothing. Check `git -C "<wt>" status
  --short` and `git -C "<wt>" log -1 --format=%s`. No compose-branch commit yet: re-run step 2 (the
  replay script only writes paths the draft changed, so a re-run converges), then follow the
  exit-code rule. Commit made but `pr_head` still `null`: run step 3's push, then step 4. `pr_head`
  set: run step 4 (its `|| true` makes a repeat harmless), then Step 11.

No checkpoint, or one that fails the checks above: stop and report rather than guessing. The
draft-branch commit is already pushed (or `compose_commit` is recoverable from
`git -C "<wt>" reflog`), so nothing is lost by stopping.

After pushing the draft branch, check whether it can be cleanly merged into `origin/main`.
A draft branch that accumulated many commits (e.g., 50+ commits from iterative sessions)
may have diverged from main via squash-merges, making it unmergeable.

The snippet below probes for modern `git merge-tree --write-tree` (git >= 2.38: the exit
code carries the result) and falls back to the deprecated 3-argument `merge-tree` on older
git. The fallback grep must handle two different old-format output styles:
- Git versions that output diff-style content prefix conflict markers with `+` (e.g.
  `+<<<<<<< .our`), so the bare `^<<<<<<<` form matches nothing — use `^\+?<<<<<<<`
  (engineering-journal PR #150, 2026-07-03; ADR-080).
- Older git versions output a summary form with lines like `changed in both` instead of
  conflict markers entirely — `^\+?<<<<<<<` matches nothing and silently reports 0 conflicts
  on a genuinely conflicting branch (dev-env#786, 2026-07-15).

```bash
git -C "$WT" fetch origin main
MERGE_BASE=$(git -C "$WT" merge-base HEAD origin/main)
if [ -z "$MERGE_BASE" ]; then
  echo "ERROR: could not compute merge base — inspect manually before opening PR"
  exit 1
fi
# Modern git (>= 2.38): --write-tree reports via exit code (0 = clean, 1 = conflicts).
RC=0
git -C "$WT" merge-tree --write-tree HEAD origin/main >/dev/null 2>&1 || RC=$?
if [ "$RC" -eq 0 ]; then
  CONFLICT_LINES=0
elif [ "$RC" -eq 1 ]; then
  CONFLICT_LINES=1
else
  # Old git (< 2.38) rejects --write-tree; fall back to 3-arg merge-tree.
  # Two output formats exist: diff-style output '+'-prefixes conflict markers
  # ("^\+?<<<<<<<", ADR-080), while older git emits a summary form with
  # "changed in both" lines instead (dev-env#786). Match both.
  CONFLICT_LINES=$(git -C "$WT" \
    merge-tree "$MERGE_BASE" HEAD origin/main \
    | grep -cE "^\+?<<<<<<<|^changed in both" || true)
fi
echo "CONFLICT_LINES=$CONFLICT_LINES"
```

**If `CONFLICT_LINES` is 0** — no conflicts detected; proceed to Step 11 using the
draft branch as the PR head. Set `PR_HEAD=$SOURCE_BRANCH`, and record it as the checkpoint's
`pr_head` with the Edit tool.

**If `CONFLICT_LINES` > 0** — conflicts detected. Recover via a clean compose branch:

```bash
# Capture the compose worktree's current (detached) HEAD before switching it onto a new
# branch — this is the commit Step 10 just pushed. The worktree is detached, so there is no
# guarantee a local branch named $SOURCE_BRANCH exists to check out FROM; the worktree's
# own HEAD is always correct regardless.
PREV=$(git -C "$WT" rev-parse HEAD)

# 1. Move the compose worktree onto a clean branch from origin/main
git -C "$WT" checkout -b compose/YYYY-MM-DD origin/main

# 2. Diff-and-replay everything the draft branch actually changed — added, modified, OR
#    deleted — since it diverged from main, plus the open-PR shard-integrity restore
#    (dev-env#787). The script partitions every path by whether origin/main ALSO changed it,
#    so a path only the draft branch touched replays wholesale while a contested one is
#    3-way-merged or stopped on, never blind-overwritten (dev-env#890). ADR-104 + Amendments.
#    The pathspec is the whole sessions/ tree, never a list of composed projects: step 4
#    deletes the draft branch, so anything outside it is lost — a tile shard is filed under
#    its TARGET project, which may have no stubs today (dev-env#1109). That matches the clean
#    path, where the entire draft branch merges. Only paths the draft changed are replayed.
bash C:/Users/brown/.claude/scripts/journal-compose-replay.sh "$WT" "$PREV" \
     sessions/ README.md
REPLAY_RC=$?
[ "$REPLAY_RC" -eq 0 ] || \
  echo "STOP: reconcile the MANUAL_RECONCILE paths listed above before running step 3"

# 3. Commit and push — run this ONLY when REPLAY_RC is 0 (see the exit-code rule below)
git -C "$WT" commit -m \
  "[docs] Add YYYY-MM-DD journal: <slug> (compose branch — draft had conflicts)"
git -C "$WT" push -u origin compose/YYYY-MM-DD

# 4. Delete the remote source branch so the stale-branch hook does not fire on it
git -C "$WT" push origin --delete "$SOURCE_BRANCH" || true
```

The script prints eight `KEY=value` lines — `REPLAY_SAFE`, `BOTH_CHANGED`, `AUTO_MERGED`,
`TILE_SHARD_KEPT`, `README_RESOLVED`, `MANUAL_RECONCILE`, `SHARD_INTEGRITY_RESTORED`,
`SHARD_RESTORE_SKIPPED` — plus a `README_NOTE:` line per conflicting README. Carry
`BOTH_CHANGED`, `TILE_SHARD_KEPT` and the `README_NOTE` lines of the `README_RESOLVED` paths
forward the way `RECONCILED_SHARDS` already is; all go in the Step 11 PR body. `TILE_SHARD_KEPT`
names each tile shard two sessions wrote for the same issue, where the later spawn was kept
(ADR-118 Amendment 7).

`README_RESOLVED` lists the READMEs whose conflict had the bounded shape every compose now
produces (dev-env#1598, ADR-104 Amendment 5; each is also on `BOTH_CHANGED`): both sides' Entries rows are merged, each row the
draft added placed among `origin/main`'s by date (after the last row dated on or before it); and
where both sides replaced the same one-day block (a folder README's day paragraph with the rest
of its section, "Where to start" included, a top-level project's
`**Recent**`/`**Open:**`/`**Next:**` bullets, or the start-here block), the side with the later
date is kept whole. Its `README_NOTE` names each choice (one per region, separated by ` || `) and
quotes, after `dropped:`, the text it left out. Check it is the right call: the
later-dated side is the more current one only if each compose wrote that block from the state
it saw, so if the earlier day's compose added something the later one lacks (an Open item, a
"Where to start" pointer), read the kept block in `$WT`'s copy of the README and carry the missing text into it by hand
before committing. Any other
conflict in the file, equal dates, an edited or removed Entries row, a different row each side
added for the same day, other text in the day's section that only the losing side changed, or
an `origin/main` table not oldest first, is refused: the README stays on `MANUAL_RECONCILE` with a `README_NOTE` saying why
(`not resolved (exit 3)` is the resolver's own refusal code; the replay itself then exits 2).
A note reading `RESOLVER ERROR` means the resolver itself failed, not a refusal: reconcile that
README by hand and file a dev-env issue against `_journal_readme_merge.py` with the note.

**Exit-code rule — do not commit until this is 0.**

- **`0`** — every path resolved mechanically. Proceed to step 3 above.
- **`2`** — one or more paths in `MANUAL_RECONCILE` are ones `origin/main` *also* changed since
  the merge base, and neither the 3-way merge nor, for a README, the date resolver could resolve
  them (its `README_NOTE` says why). **Stop.** Those paths still hold
  `origin/main`'s content on disk (never a half-merged file, never conflict markers).
  Reconcile each by hand — read `origin/main`'s version, re-apply the day's composed additions
  *on top of it* rather than replacing it, `git -C "$WT" add` the result — and only then run
  step 3. In a README, "on top of it" means the day's Entries row is added to `origin/main`'s
  table, while the Progress Summary's day paragraph and "Where to start" line, and the
  top-level `**Recent (YYYY-MM-DD):**`/`**Open:**`/`**Next:**` bullets and the start-here block,
  are **replaced** with the day's (from the pre-compose draft tip, `$PREV`), per Steps 7 and 8: never both versions side by side. This is the shape the
  2026-07-21 compose hit: `origin/main` had advanced by the 2026-07-20 compose (engineering-journal [PR #181](https://github.com/brownm09/engineering-journal/pull/181)),
  which had edited the same 6 README sections, and a blind replay would have silently reverted
  the previous day's entry rows and Progress Summary updates
  ([PR #182](https://github.com/brownm09/engineering-journal/pull/182) is the hand-reconciled result).
- **`1`** — usage or precondition error (bad worktree, `origin/main` not fetched, `$PREV` not a
  commit). Fix and re-run; nothing has been changed.

**Before step 3's commit, run the README format check** from Step 8b on the compose branch:
`node "$WT"/scripts/check-readme-format.js "$WT"`. The branch is cut from `origin/main`, so the
checker is there even when Step 8b skipped it. On exit 1, fix each README it names the way
Step 8b says, `git -C "$WT" add` it, and re-run until exit 0.

A non-empty `SHARD_RESTORE_SKIPPED` is not an error: those are open-PR shards `origin/main`
deleted since the merge base — a concurrent session verified those PRs merged, so restoring
them would resurrect stale records (ADR-119's shard-resurrection failure).

As soon as the replay prints, record its `BOTH_CHANGED` as the checkpoint's `both_changed`,
`TILE_SHARD_KEPT` as `tile_shard_kept` and the `README_NOTE` lines of the `README_RESOLVED` paths
as `readme_notes` (a list; `[]` when no README was resolved, so a `null` after a compaction means
not yet recorded), using the Edit tool, so Step 11's PR body still has them after a compaction. Then set `PR_HEAD=compose/YYYY-MM-DD` and record it as `pr_head` once step 3's push
succeeds, not before: a set `pr_head` tells a post-compaction recovery the compose branch is
published.

**Caution (pre-existing, not introduced by this change):** step 4 above deletes the remote
`$SOURCE_BRANCH` unconditionally. If a stub-writing session's worktree still holds that branch and
intends to push more stubs to it later the same day, this delete forces that session's next push
to recreate a branch with no composed journal in its history — this assumes no further stubs will
be written for the date (an end-of-day invariant). This is narrow enough to leave as a documented
limitation rather than redesign here; do not delete this branch as part of a same-day, mid-day
recovery unless you've confirmed no other session is actively writing stubs for the same date.

Tell the user: "Draft branch had merge conflicts with main — composed journal pushed to
`compose/YYYY-MM-DD` instead. Remote draft branch deleted. Opening PR from clean branch."

**Multi-project mode:** apply this check once (after the combined `git push` at the end
of Phase 2). If conflicts are detected, run the recovery for all projects' composed files
together on a single `compose/YYYY-MM-DD` branch before opening the combined PR. Example
for two composed projects, `lifting-logbook` and `career-playbook`, plus a composed meta journal:

```bash
PREV=$(git -C "$WT" rev-parse HEAD)
git -C "$WT" checkout -b compose/YYYY-MM-DD origin/main

# Same script, same pathspecs, same exit-code rule as the single-project block above — never
# narrow them to the composed projects (dev-env#1109). The per-project READMEs and the shared
# top-level one are the paths a concurrent compose most likely touched on main, so the
# both-sides partition matters most here.
bash C:/Users/brown/.claude/scripts/journal-compose-replay.sh "$WT" "$PREV" \
     sessions/ README.md
REPLAY_RC=$?
[ "$REPLAY_RC" -eq 0 ] || \
  echo "STOP: reconcile the MANUAL_RECONCILE paths listed above before committing"

# Run the commit ONLY when REPLAY_RC is 0; on 2, reconcile MANUAL_RECONCILE by hand first.
# Then run the README format check, as in the single-project block, until it exits 0.
node "$WT"/scripts/check-readme-format.js "$WT"
git -C "$WT" commit -m \
  "[docs] Add YYYY-MM-DD journals: <slug-a>, <slug-b> (compose branch — draft had conflicts)"
git -C "$WT" push -u origin compose/YYYY-MM-DD
git -C "$WT" push origin --delete "$SOURCE_BRANCH" || true
```

## Step 11 — Open PR

Open the PR immediately using `gh`, using `PR_HEAD` determined in Step 10.5
(`$SOURCE_BRANCH` if clean, `compose/YYYY-MM-DD` if conflicts were detected).

Before composing the PR body, read `~/.claude/templates/pr-body.md` and use it as the
structural guide. This is a journal PR — use the "Journal PR" pattern from that file. Include
the `RECONCILED_SHARDS` list from Step 9.5 in the body (or "none" if empty), continuing the
precedent set by engineering-journal PR #150. Also include Step 6.7's `Meta journal:` status — and,
when it is `FAILED` or any trigger was rejected, every trigger not captured (the
`META_TRIGGER_REJECTED` lines, which carry each record's reason), so a reviewer can recover it with
the late-meta runbook. `META_STATUS=rejected` and `failed:<reason>` both read `FAILED —`; `none`
means only that no triggers were reported. The line also names the installed journal whenever
`META_JOURNAL` is set — including after a `FAILED` pass whose real meta stubs were composed alone —
so the PR body never says `FAILED` next to a meta journal it does not mention. Include the
**pre-compose draft tip** Step 10 printed:
on the Step 10.5 conflict path no commit in this PR contains the day's stubs, and the runbook reads
them from that SHA. In an unattended run the PR body is the only surface any of this reaches.

Write the body with the **Write tool** to
`C:/Users/brown/.claude/scratch/journal-compose-pr-body-YYYY-MM-DD.md`, then pass that path to
`--body-file`. Never inline it in `--body` through a shell heredoc: a heredoc piped into `gh`'s prose
argument is blocked by the shell-content write guard
([ADR-138](https://github.com/brownm09/dev-env/blob/main/docs/adr/138-shell-content-write-guard.md),
[dev-env#1101](https://github.com/brownm09/dev-env/issues/1101)). The body's content:

```markdown
End-of-day journal: <one-line topic summary>.

Open-PR shards reconciled (verified merged/closed via gh before removal): <RECONCILED_SHARDS or "none">.

Paths both branches changed (3-way merged or hand-reconciled, never overwritten): <BOTH_CHANGED or "none">.

Tile shards written twice for one issue (later spawn kept): <TILE_SHARD_KEPT or "none">.

READMEs resolved by date (each choice): <"none", or the README_NOTE lines for README_RESOLVED paths, without the `README_NOTE: ` prefix, one per line inside a ```text fence so quoted HTML comments and bold stay visible; then "Carried by hand: <what, into which README>" or "Carried by hand: nothing">.

Meta journal: <composed: sessions/meta/YYYY-MM-DD-<slug>.md (N triggers accepted, M rejected) | none: no meta triggers (real meta stubs composed: <sessions/meta/YYYY-MM-DD-<slug>.md or "none">) | FAILED — <reason>; triggers not captured: <list>; meta journal from the real stubs alone: <sessions/meta/YYYY-MM-DD-<slug>.md or "none">>.

Pre-compose draft tip (the day's stubs are recoverable from it): <the SHA Step 10 printed>.

🤖 Generated with [Claude Code](https://claude.com/claude-code)
```

```bash
gh pr create \
  --repo brownm09/engineering-journal \
  --base main \
  --head <PR_HEAD> \
  --title "YYYY-MM-DD: <slug>" \
  --body-file "C:/Users/brown/.claude/scratch/journal-compose-pr-body-YYYY-MM-DD.md"
```

**Disregard the `pr-merge-reminder` hook's stub/shard instructions for this PR.** The hook fires
its generic "write the journal stub AND open-PR shard" advice on this `gh pr create` the same as
any other — it has no way to know this create call *is* the journal-compose operation. This PR
opens and merges in the same session, so writing a shard for it would go stale the instant it
merges (the exact defect this change fixes). **Exception:** if the merge below fails and the PR
is left open, the PR now genuinely spans sessions — write `sessions/<project>/open-prs/<N>.json`
inside `$WT` (fields per the ADR-056 schema; `stub` = the composed journal's filename, or
`"journal-compose YYYY-MM-DD"` if no meta journal was composed), `git -C "$WT" add` +
`git -C "$WT" commit -- <shard>` + `git -C "$WT" push origin HEAD:refs/heads/<PR_HEAD>`, tell
the user the compose worktree is intentionally left in place until the PR resolves, and
**stop — do not remove the worktree.**

**Merge — two calls, not `--delete-branch`.** `gh pr merge --delete-branch`'s local-branch-delete
step fails outright if the branch is checked out as a *named* branch anywhere in the repo. The
compose worktree itself is detached and never at risk, but `draft/YYYY-MM-DD` can still be
checked out as a named branch by a stub-writing session's own worktree at the exact moment this
merge runs (per `claude/CLAUDE.md`'s stub workflow). Split the merge instead:

```bash
gh pr merge <PR-URL> --repo brownm09/engineering-journal --squash
gh pr view <PR-URL> --repo brownm09/engineering-journal --json state --jq .state   # expect MERGED
gh api -X DELETE "repos/brownm09/engineering-journal/git/refs/heads/<PR_HEAD>"
```

The squash-merge is server-side only and always succeeds regardless of any local checkout
state; the ref delete is a pure REST call, independent of what any worktree currently holds.
Confirm `MERGED` before deleting the ref — if the merge call itself failed, stop and diagnose
rather than deleting anything.

**Clean up, in this order — the worktree must go first, since a branch checked out in a
worktree cannot be deleted.** If Step 0.6 entered `$WT`, first call the **`ExitWorktree` tool
with `action: "keep"`**: it returns the session to its starting directory and never removes a
worktree entered by path, so the removal below stays the one that does.

```bash
# 1. Remove the compose worktree
git -C "$EJ" worktree remove "$WT" || \
  { echo "warning: worktree dirty — forcing removal"; git -C "$EJ" worktree remove --force "$WT"; }

# 2. THEN local branch cleanup
git -C "$EJ" branch -D "$SOURCE_BRANCH" 2>/dev/null || true    # may be held by a stub-session worktree — leave it if so
git -C "$EJ" branch -D compose/YYYY-MM-DD 2>/dev/null || true  # only exists after a Step 10.5 recovery
```

**Post-merge cleanup-leak check** — surfaces a leak without ever mutating the canonical to fix it.
Two checks, back to back: a leak of the shards this run's Step 9.5 reconciled (and Step 10.5's
diff-and-replay, if the conflict-recovery path ran) — **not** a shard for the compose PR itself,
which by design (see "Disregard the pr-merge-reminder hook's..." above) never exists in the first
place — and a leak of this run's own composed-date stub/manifest files, which Step 9's
completion-verification gate should already have prevented (dev-env#1005):

```bash
git -C "$EJ" fetch origin main
for N in <the exact PR numbers this run's Step 9.5 (and Step 10.5's diff-and-replay, if it ran)
          reconciled, space-separated>; do
  git -C "$EJ" ls-tree -r origin/main --name-only | grep -q "open-prs/$N.json" && \
    echo "WARNING: shard open-prs/$N.json landed back on origin/main despite reconciliation — remove it in a follow-up commit"
done
# Stub/manifest leak check (dev-env#1005). Step 9's own completion-verification gate should
# already have caught an incomplete deletion before this run's commit — this is the
# defense-in-depth backstop for a recovery flow or any other path that reached the same commit
# without following Step 9's prose literally. Scoped to the exact paths this run's Step 9
# deleted (not a tree-wide glob for the date): a tree-wide glob would also catch a different,
# concurrently-written session's legitimately not-yet-composed stub in a project this run's
# Step 1 never discovered, and falsely flag it for removal.
for F in <the exact stub/manifest relative paths this run's Step 9 deleted, across every
          project, space-separated>; do
  git -C "$EJ" ls-tree -r origin/main --name-only | grep -qF -- "$F" && \
    echo "WARNING: $F landed back on origin/main despite Step 9 (dev-env#1005 leak shape) — remove it in a follow-up commit"
done
```

The PR body's carry-forwards, `PR_HEAD` and the leak check's lists come from the compose checkpoint
when a compaction has dropped them (see Step 10.5). Once the leak check has run, delete the
checkpoint as its own Bash call, so no later compose can read it:

```bash
rm -f C:/Users/brown/.claude/scratch/journal-compose-checkpoint-YYYY-MM-DD.json
```

On the merge-failure exception above (PR left open, worktree kept), keep the checkpoint too: it
describes that open PR, and the next compose's Step 0.6 clears it.

Tell the user: "Merged: <PR-URL>. Journal published." (plus the shard-leak warning above, if any).
