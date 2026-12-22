# ADR-082: Journal-Compose Worktree Isolation, Shard Reconciliation, and Structure Assertion

**Date:** 2026-07-04
**Status:** Accepted
**Tags:** journal, composition, skill, worktrees, concurrency, canonical-checkout, detached-head, open-prs, structure-check, routines

---

## Context

The `/journal-compose` skill (`claude/skills/journal-compose/SKILL.md`) runs every operation —
stub discovery, validators, subagent output, README edits, deletions, commit/push/PR — directly
against the **shared canonical checkout** `C:/Users/brown/Git/engineering-journal`. That checkout
is heavily concurrent: `git worktree list` there routinely shows 40+ registered worktrees, many
from unrelated sessions active at the same time.

**2026-07-03 incident (compose of 2026-07-02 → engineering-journal
[PR #150](https://github.com/brownm09/engineering-journal/pull/150)):** a concurrent session ran
`checkout main && pull` in the canonical checkout mid-compose. All four parallel composer
subagents read a tree that no longer had the draft branch's 44 stubs: two aborted on missing
files, one composed a wrong journal from 2 stray stubs visible on `main`, one raced its reads
ahead of the switch but wrote its output into the now-wrong-branch tree. Recovery was manual:
`git worktree add .claude/worktrees/<name> draft/2026-07-02`, re-point every composer at
worktree paths, rerun Steps 7–11 from there.

This is the exact failure class **[dev-env#467](https://github.com/brownm09/dev-env/issues/467)**
already tracked, filed after a milder 2026-07-01 backfill collision (an in-progress stub blocked a
branch checkout; an unrelated shard deletion appeared/disappeared mid-session). [ADR-071](071-canonical-checkout-mutate-guard-hook.md)'s
`pre-tool-use-canonical-mutate-guard.py` — the hook that blocks git-mutating Bash commands in a
canonical checkout — deliberately exempts `git -C <path>` redirects ("deliberate, visible
authorship", ADR-071 Judgment calls) and is scoped to the *invoking* session's own commands; it
cannot and was never meant to stop a *different* session's plain `git checkout` in the same shared
repo, which is exactly what happened here.

Two adjacent defects surfaced from the same incident cluster, confirmed against real evidence in
engineering-journal PRs #147, #149, and #150:

- **Compose PRs wrote their own open-PR shard.** The generic `pr-merge-reminder.py` hook fires its
  standard "write the journal stub AND open-PR shard" advice on *any* `gh pr create` — including
  the compose PR's own — because it has no way to know that particular create call is itself a
  journal-compose operation. Compose sessions complied: `sessions/meta/open-prs/147.json` and
  `149.json` were each added by their own PR's commit and auto-merged straight onto `main`,
  immediately stale. Both sat there until PR #150's compose swept them up by hand.
- **Nothing asserted the canonical 11-section structure.** A composer subagent (discovered during
  the #467 backfill) emitted its own ad hoc "Overview/Context/Decision/..." structure with no
  `## Next Session Context` section. Step 6.5's self-check only verifies line-count fidelity, not
  heading conformance.

**Concurrent, related work landing the same day (same incident cluster):**
[ADR-080](080-version-probed-merge-tree-conflict-detection.md) fixed Step 10.5's
conflict-detection grep, which had been a silent no-op on the installed git version and missed
the exact PR #150 conflict; the change below preserves that fix while relocating Step 10.5's git
invocations onto the compose worktree. A [REFERENCE.md runbook addition](../REFERENCE.md#git-workflow-runbooks)
(companion to [ADR-058](058-worktree-squatting-main-detection-correction.md)) documented that
`gh pr merge --delete-branch` fails whenever the branch being deleted is checked out — as a named
branch — in *any* worktree, not just the canonical; this directly informs the merge-command
change in Decision §1 below. **This ADR was originally drafted as ADR-080** (before #551 claimed
that number for the conflict-detection fix above, discovered before this PR opened) **and then as
ADR-081** (before a second, independent PR — [dev-env#561](https://github.com/brownm09/dev-env/pull/561),
`docs/adr/081-write-time-journal-shard-validation-hook.md`, unrelated write-time shard-validation
work from the same day's incident cluster — was confirmed to have already claimed 081 while both
PRs were still open); renumbered to 082 proactively upon discovering the second collision, rather
than waiting for `pre-merge-numbering-check.py` to catch it at merge time.

---

## Decision

### 1. Isolated compose worktree

Every compose operation — stub/manifest/open-PR reads, validators, subagent output, README
edits, deletions, and the final commit/push — moves into a dedicated, disposable, **detached**
worktree: `C:/Users/brown/Git/engineering-journal/.claude/worktrees/compose-YYYY-MM-DD`. The
canonical checkout's *working tree* is never branch-switched or written to — the only touches
against the canonical are read-only `fetch`/`show-ref`/`ls-remote`/`ls-tree` queries,
`worktree add`/`worktree remove` registration calls, and a post-merge `branch -D` of the local
`draft`/`compose` ref (shared ref-namespace cleanup, not a working-tree change; git itself
refuses the delete — a no-op, not an error, since the caller no-ops on failure — if that branch
is still checked out as a named branch in some other worktree, e.g. a stub-writing session's).

A new **Step 0.6** ("Resolve compose date and create the isolated worktree") runs before the
existing Step 0.7/0.8 validators (which must validate the worktree's files, so the worktree must
exist first). It:
- Resolves the compose date: explicit argument → canonical's current branch if it already matches
  `draft/YYYY-MM-DD` (legacy compatibility, read-only) → a filtered `ls-remote --heads origin`
  scan for exactly one `draft/YYYY-MM-DD`-shaped branch, otherwise listing candidates and asking.
- Enforces the pre-existing today-guard (`--force` required for same-day compose, unchanged from
  [ADR-017](017-journal-compose-today-guard.md)).
- Fetches, verifies `origin/draft/YYYY-MM-DD` exists, and runs a **divergence guard**: if a local
  `draft/YYYY-MM-DD` ref exists and is not an ancestor of the origin tip, abort rather than
  silently compose an incomplete set (worktrees share refs, so this sees unpushed commits
  regardless of which checkout holds them).
- Treats a pre-existing `compose-YYYY-MM-DD` worktree as a concurrency signal: a lock file inside
  it younger than 10 minutes means another compose is genuinely active (abort); otherwise the
  worktree is stale (a crashed prior run) and is removed and recreated — always safe, since the
  worktree is fully regenerable from `origin/draft/*`.
- Creates the worktree **detached** at `refs/remotes/origin/draft/YYYY-MM-DD` — specifically
  because the draft branch may already be checked out, as a *named* branch, by a stub-writing
  session's own worktree (observed in practice during this incident's investigation). A detached
  checkout never contends for a branch ref, which also matters at merge time (see below).
- Also accepts a full branch name (e.g. `draft/YYYY-MM-DD-recovery`) in place of a bare date, so
  the [draft-branch recovery runbook](../REFERENCE.md#engineering-journal-internals) can target a
  recovery branch explicitly instead of the plain (already merged/deleted) `draft/YYYY-MM-DD`.

All subsequent commits happen in the worktree; the push is
`git -C "$WT" push origin HEAD:refs/heads/$SOURCE_BRANCH` rather than a branch-relative push.
A rejected push means `origin/$SOURCE_BRANCH` advanced mid-compose (new stubs landed) — the
skill aborts and re-runs from Step 0.6 rather than rebasing over content it hasn't read, except
when the rejection is the pre-push hook's merged-draft-branch block (blocks pushing to a
`draft/YYYY-MM-DD` that already has a merged PR, except same-day) — that case routes to the
existing Step 10.5 `compose/YYYY-MM-DD` recovery branch instead, since the hook's pattern only
matches undecorated `draft/YYYY-MM-DD`.

**Merge step avoids `--delete-branch`.** Per the REFERENCE.md runbook noted above, `gh pr merge
--delete-branch`'s local-branch-delete step fails outright if the branch being deleted is checked
out — as a *named* branch — anywhere in the repo. The compose worktree itself is detached and
never at risk, but `$SOURCE_BRANCH` can still be checked out as a named branch in a
*stub-writing* session's worktree (per `claude/CLAUDE.md`'s stub workflow, which does
`checkout -b draft/YYYY-MM-DD`) at the exact moment compose tries to merge. Step 11 therefore
splits the merge into two calls — `gh pr merge <N> --squash` (server-side only, always succeeds)
followed by `gh api -X DELETE repos/brownm09/engineering-journal/git/refs/heads/<branch>` (a pure
REST ref delete, independent of any local checkout state) — rather than depending on
`--delete-branch`'s local-delete step never colliding with a live stub session.

Step 11 removes the compose worktree only after confirming the PR merged, and only then deletes
local branches — a branch checked out in a worktree cannot be deleted first.

### 2. Deliberate open-PR shard reconciliation

**New Step 9.5**, after stub deletion and before commit, replaces a sweep that worktree isolation
removes: `reconcile-open-prs.py` (a `UserPromptSubmit` hook) already unlinks merged-PR shards in
the canonical working tree, but — by its own docstring — never commits, leaving them "dirty for
the next stub commit" to pick up. Compose's old `git add -u sessions/` against the canonical
opportunistically committed those unlinks; an isolated compose never touches the canonical's
working tree, so that pickup stops happening. Step 9.5 replaces it deliberately: for every
`open-prs/<N>.json` shard in the worktree, look up its PR's state via `gh pr view`, and `git rm`
it if `MERGED` or `CLOSED` — continuing the exact verification precedent PR #150's body already
set ("...all verified merged via gh before deletion").

The compose PR itself never gets a shard: Step 11 explicitly disregards `pr-merge-reminder.py`'s
generic post-create advice for this one case, since the PR opens and merges in the same session
(same-session net-zero). If the merge fails and the PR is left open, the shard is written then —
the PR genuinely now spans sessions — and the worktree is left in place until it resolves. A
post-merge check (`git -C "$EJ" fetch origin main && ls-tree | grep open-prs/<N>.json`) surfaces
a leak without ever mutating the canonical to fix it.

### 3. Structural assertion

A grep-anchored check against the canonical 11 section headings (Header, TOC, Opening Brief, Key
Decisions, Dialogue, Open Items / Next Steps, Token Usage, Token Optimization Suggestions, Next
Session Context, Reflection, Further Reading) runs in the existing single-project Step 6.5 and a
new subagent-template Step 6.6, reporting `STRUCTURE=ok|missing:<list>`. The Phase 2 coordinator
now treats `STRUCTURE != ok` the same as `STATUS != done`: a failed subagent, blocking all
README/git work until it's fixed.

### Companion: `daily-journal-compose` routine

Drops its Step 0 `sync-routine-worktree` call against the canonical engineering-journal
checkout — under worktree-isolated compose it's unnecessary, and it was itself a canonical-mutator
of this incident's exact class (it rebases the canonical if on a draft branch, hard-resets it if
`claude/*`). Replaced with a plain read-only fetch. Stub discovery, which globbed the canonical
working tree and therefore found nothing once the canonical permanently rests on `main`, is
switched to a remote `ls-tree` scan. The per-project sequential loop collapses to one
`/journal-compose ${DATE}` call, since the skill's own multi-project mode already fans out per
project.

---

## Judgment calls

### Never creates a shard for the compose PR, rather than "create then delete"

The original issue suggested a post-merge deletion step for the compose PR's own shard. Deleting
something immediately after creating it is strictly worse than never creating it: it leaves a
window (however small) where a stale shard exists on `main`, and it requires the deletion step to
never be forgotten — which is exactly how PR #147's and #149's shards went stale in the first
place (the create side was reliable; nothing reliably did the delete). Not creating the shard at
all removes the failure mode instead of adding a second step that has to succeed to cancel the
first.

### Detached HEAD, not a named branch, for the compose worktree

A named branch would need a name distinct from `draft/YYYY-MM-DD` (already potentially held by a
stub-writing session's worktree) and would need its own cleanup path. Detached HEAD sidesteps
branch-ownership entirely — the worktree exists only to hold a working tree and an index; the
branch ref it will eventually update is `origin/draft/YYYY-MM-DD`, touched only at push time. It
also means the compose worktree itself can never be the thing blocking `gh pr merge`'s branch
deletion — see the two-call merge decision above, adopted because a *different* worktree (a stub
session's) still can be.

### Prune-safety comes from the branch-prefix skip, not the liveness guard

`prune-merged-worktrees.py` skips any worktree whose branch does not start with `claude/` unless
`--include-named` is passed ([ADR-078](078-opt-in-named-branch-worktree-pruning.md)); a detached
worktree has no branch at all, so it is skipped by this guard unconditionally. This is the actual
safety mechanism — **not** the 24-hour transcript-liveness guard
([ADR-051](051-worktree-liveness-guard.md)), which keys off a session's own working directory
having a live transcript. No session's cwd ever points at `compose-YYYY-MM-DD` (the skill drives
it entirely via `git -C` and absolute paths from wherever it was invoked), so the liveness
mechanism cannot see this worktree at all. Documenting the real mechanism here matters because a
future change to the prune tooling's liveness logic could otherwise assume it protects every
recently-created worktree, which it does not.

### Reconciliation stays a verification net, not a canonical mutation

Both the shard-reconciliation step and the post-merge leak check operate read-only against the
canonical (`fetch`, `ls-tree`) or write-only inside the worktree (`git -C "$WT" rm`). If a shard
leak is ever detected on `origin/main` post-merge, the skill surfaces a warning rather than
committing a fix directly to the canonical — consistent with this ADR's whole premise that
compose must never write to the canonical checkout.

### Routine's `DATE`/`--force` mismatch is explicitly out of scope

The routine computes `DATE=$(date -u ...)` and never passes `--force`; since the skill's
today-guard refuses any same-day compose without it, the automated 7am run has likely never
successfully composed anything — a real, pre-existing defect. Fixing it requires a product
decision (compose *yesterday* at 7am instead? always pass `--force`, permanently overriding the
today-guard's purpose for every automated run?) orthogonal to concurrency hardening. Left as a
follow-up per the "truly unrelated errors go in a separate PR" default in `claude/CLAUDE.md`. The
same gap exists independently in `claude/scripts/journal-compose-with-retry.sh`'s Windows Task
Scheduler invocation (a bare `/journal-compose` with no date), so both share the same follow-up.

---

## Consequences

- Compose never branch-switches or writes to the canonical checkout's *working tree* — only
  read-only queries, worktree registration calls, and a shared-ref-namespace branch cleanup
  (which git itself no-ops if the branch is checked out elsewhere) touch it, closing the exact
  gap ADR-071 explicitly couldn't (a different session's plain `git checkout` in the same
  shared repo).
- Fully restart-safe: the compose worktree is disposable and regenerable from
  `origin/draft/YYYY-MM-DD` at any point; a crashed compose is cleaned up by the next invocation's
  Step 0.6, not by manual intervention.
- `reconcile-open-prs.py`'s canonical-checkout unlinks still happen (unchanged, out of scope here)
  but nothing commits them anymore — they sit as uncommitted deletions until the canonical next
  pulls a `main` that already contains Step 9.5's equivalent deletions, at which point `git status`
  goes clean on its own. A hook revisit (skip when the canonical is on `main`, or report-only) is
  a follow-up, not this change. **Resolved — see Addendum (2026-07-05) below; both floated fixes
  turned out to have a regression risk neither this ADR nor the original follow-up anticipated.**
- A prior-date re-compose (the #147-morning/#150-evening shape) can still hit the pre-push
  merged-draft-branch block; it now has an explicit, named recovery path (Step 10.5) rather than
  being a surprise.
- The Step 11 merge no longer risks the noisy `--delete-branch` local-checkout failure mode; the
  two-call pattern always succeeds server-side regardless of what any stub session's worktree
  currently holds.
- **Testing.** No `.py`/`.sh` files change — this is a skill-markdown and documentation change.
  Verification is a full occurrence-grep of the edited skill (every remaining canonical-checkout
  path must be on the read-only allowlist), a manual step-consistency walkthrough, and the next
  real end-of-day compose as the actual integration test, run under supervision.
- **Observability.** N/A in the hook/script sense — see dev-env's `## Observability` section;
  the skill's own step-by-step user-facing messages (worktree creation, reconciled-shard list,
  structure-check result) are its diagnostic surface.
- **Security.** N/A — no new credentials, secrets, or auth surface; `gh pr view`/`gh pr create`/
  `gh api` calls are the same class the skill already made.
- **Resilience.** Improves failure isolation: a merge failure now leaves a self-contained,
  prune-safe worktree behind (holding the open-PR shard) instead of leaving the canonical
  checkout in an ambiguous state.
- **Performance.** One additional `git worktree add`/`remove` pair and a handful of `gh pr view`
  calls (bounded by the number of currently-open shards) per compose — negligible next to the
  subagent compose cost itself.
- **Data integrity.** N/A — no schema or migration surface; shard/manifest JSON formats are
  unchanged (ADR-056).

---

## Alternatives rejected

- **Stash-by-pathspec runbook** (dev-env#467's original suggestion) — reactive rather than
  preventive, and still mutates the shared canonical checkout's index; only reduces collision
  probability, doesn't eliminate the class.
- **Extend ADR-071's guard to parse into `git -C` targets** — at the time of this ADR, rejected:
  ADR-071 deliberately scoped `git -C` redirects out as "deliberate, visible authorship" distinct from
  the silent default-cwd collision it exists to catch, and parsing into redirect targets would also
  block the journal workflow's own legitimate, deliberate cross-repo operations. **Superseded by
  [ADR-071 Amendment 2](071-canonical-checkout-mutate-guard-hook.md) (dev-env#576, 2026-07-05):** the
  guard now *does* resolve `-C`/`--git-dir`/`--work-tree` targets and applies the canonical-root check
  to them, after a real recurrence showed the "deliberate authorship" distinction doesn't prevent the
  collision. The concern raised here — blocking legitimate journal cross-repo ops — is preserved by a
  narrow, temporary carve-out exempting the engineering-journal checkout (`_REDIRECT_TARGET_ALLOWLIST`,
  pending the #346 journal→worktree migration). This ADR's compose-in-a-worktree isolation is
  orthogonal and unaffected.
- **Full clone per compose** — no added safety over a worktree (same shared-object-store
  correctness), strictly worse on disk and time.
- **Lock the canonical checkout** — cannot stop a different session's plain `git checkout`, which
  is the actual failure mode; a lock only helps if every session honors it, and the incident's
  colliding session had no reason to know one existed.

---

## Addendum (2026-07-05): `reconcile-open-prs.py` follow-up resolved

The Consequences section above flagged the canonical-checkout unlinks left permanently
uncommitted by this ADR, and named two candidate fixes: "skip when the canonical is on
`main`, or report-only." [dev-env#578](https://github.com/brownm09/dev-env/issues/578)
found both insufficient and shipped a third.

**Why the two originally-floated fixes don't work:**

- **Skip-when-on-`main`** doesn't address the common case — per the Stub file workflow,
  the canonical checkout sits on `draft/YYYY-MM-DD` for most of the working day, not
  `main`. Conditioning on branch state doesn't change the actual mechanism: nothing
  commits the unlink either way, whichever branch is checked out.
- **Report-only (never unlink)** regresses a dependency this ADR didn't account for:
  `claude/scripts/post-compact.py` reads `open-prs/<N>.json` shards **directly off the
  canonical checkout's disk** — no git, no network — to decide whether to remind Claude
  to `/review` an open PR. [ADR-018](018-reconcile-open-prs-hook.md) (the hook's founding
  ADR) names this as the hook's *original, primary rationale* for mutating the working
  tree at all. Stopping the unlink would silently leave an already-merged PR looking open
  to `post-compact.py`, within the same or a later same-day session.

**What shipped instead:** the unlink stays (still load-bearing for `post-compact.py`). The
hook's docstring was corrected — it no longer claims the deletion is "picked up by the next
stub commit," which stopped being true once ADR-056's per-file-pathspec discipline and this
ADR's worktree isolation, together, removed every path that used to sweep it in. Instead,
the hook now runs a scoped `git status --porcelain -- sessions` after its unlink pass and
surfaces any currently-dirty `sessions/*/open-prs*` paths — this session's own fresh
unlinks, or a prior session's never-committed ones — in its existing `systemMessage`. This
restores [ADR-018](018-reconcile-open-prs-hook.md)'s original "picked up by the next
commit" guarantee, adapted to ADR-056's sharded shape: Claude gets an explicit, ready-to-use
path list for its next stub commit's pathspec, rather than relying on the now-defunct
assumption that *something* would blanket-add it.

A hook-side commit (this ADR's rejected option (b), above) remains the wrong direction —
it would reintroduce exactly the canonical-checkout-mutation risk this ADR eliminates, for
a purely cosmetic (`git status` noise) gain.

See [dev-env#578](https://github.com/brownm09/dev-env/issues/578) and
`claude/scripts/reconcile-open-prs.py`'s module docstring for the full causal chain
(ADR-018 → ADR-056 → this ADR → dev-env#578).

---

## Addendum (2026-07-23): the compose lock is project-scoped — a peer's lock never gates a subagent

Decision §1 above states the lock rule in **worktree** terms: "a lock file inside it younger than
10 minutes means another compose is genuinely active (abort)." That is correct for **Step 0.6**,
which runs *before* `worktree add` and is therefore asking "is another *invocation* using this
worktree?" It is wrong for **Step 1**, whose lock is per project — and it was read as a
worktree-wide rule by a multi-project composer subagent.

**2026-07-21 incident** (a 5-project compose run while remediating
[dev-env#874](https://github.com/brownm09/dev-env/issues/874)): the `dev-env` composer subagent
refused to compose, reporting *"a concurrent compose for 2026-07-21 is currently active
(lifting-logbook lock age: 20s)"*. That lock had been written seconds earlier by a **peer subagent
in the same run** — precisely the expected signal that the fan-out was working. Recovery cost a
full re-dispatch of the subagent carrying a hand-written correction.

Root cause: Phase 1's subagent prompt template delegated the whole procedure in one line —
"Follow the lock check/create procedure in SKILL.md Step 1" — and Step 1 is written for the
single-project flow, where the only lock that can exist *is* yours. Nothing in either place said
that locks outside your own project directory are irrelevant.

**The invariant, now stated in both copies:**

> Every `.draft-compose.lock` inside a run's compose worktree belongs to **that run**.

It follows from two facts that were already true before this fix — neither is newly asserted by
it. The first is established by this ADR: Step 0.6 creates the worktree fresh from
`refs/remotes/origin/<branch>`, aborting if any other invocation still holds a pre-existing one.
The second is established by the skill, not by this ADR — SKILL.md Step 9's "Lock file hygiene"
rule makes `.draft-compose.lock` ephemeral and never committed, verified live rather than taken
on the prose's word (`git -C …/engineering-journal ls-files --error-unmatch
'*.draft-compose.lock'` exits 1; that repo's `.gitignore` holds only `.claude/worktrees/`, so the
lock is untracked-but-not-ignored). Together they mean a newly created compose worktree starts
with zero lock files. A subagent's Step 1 is therefore a single-path check:

- a lock under **another** project = a peer subagent in this run — never a reason to stop, warn,
  or wait; do not glob `sessions/*/.draft-compose.lock`;
- a lock under its **own** project = its re-spawned predecessor in this run (Phase 2 re-spawns a
  failed subagent once) — take it over and report `LOCK_TAKEOVER=<age>s`, never abort.

That second case was a **latent trap on the documented recovery path itself**, found while tracing
the first: a re-spawned subagent would find its dead predecessor's under-600s lock and abort as
`LOCK_ACTIVE`, so the one remedy Phase 2 prescribes for a failed subagent could not run. Both
halves share the one root cause and are fixed by the one invariant.

**Step 0.6's cross-project glob is deliberately not narrowed.** It answers a different question at
a moment when any lock it sees necessarily belongs to a different invocation; narrowing it to
match Step 1 would delete the only genuine concurrent-compose guard. Both edited sites say so
explicitly, so the next reader doesn't "fix" it.

**Where the rule lives.** The full invariant is inline in the Phase 1 template — the copy a
subagent actually has in context, and whose one-line delegation is what failed — with a scoped
note plus a `<!-- keep in sync -->` marker in Step 1 for readers of the single-project flow.
Restating it only behind the delegation would have reproduced the original defect.

---

## Addendum (2026-10-02): meta triggers are composed in the same run — the skill never asks about them

Step 2b ("Check for meta-relevant content") predates both multi-project mode and per-session stubs: it
scans session blocks for meta-journal triggers, then **asks the user** whether to open a meta draft block.
Two issues described it from different sides — [dev-env#52](https://github.com/brownm09/dev-env/issues/52)
(nobody can answer in a scheduled run) and [dev-env#892](https://github.com/brownm09/dev-env/issues/892) (the
"yes" branch is broken even when somebody can) — and they need one design, because answering the prompt
automatically would not have produced an entry.

**The defects, as found.**

- **Nobody to ask.** The nightly `daily-journal-compose-local` run is a scheduled task whose first message says
  no user is present, and the skill has no other signal: no flag, no environment variable, `$ARGUMENTS` is a
  bare date, and neither launcher passes anything else. The coordinators reasoned their way to "unattended" from
  the harness preamble and declined — the compose that merged engineering-journal
  [#272](https://github.com/brownm09/engineering-journal/pull/272) ("Since this is an unattended scheduled run,
  I'm deferring the optional meta-journal entry") and the one that merged
  [#273](https://github.com/brownm09/engineering-journal/pull/273) (four trigger types detected in
  career-playbook's sessions, none written). The newest meta journal before 2026-10-02 was dated 2026-08-31.
  The user then had the 2026-10-01 entry written by hand
  ([#274](https://github.com/brownm09/engineering-journal/pull/274)) and decided: "In the future, please do the
  meta journal entries."
- **The "yes" branch orphans its output.** It created `sessions/meta/YYYY-MM-DD_draft.md`, a legacy monolithic
  draft. Step 1 reads a legacy draft only when *no* stubs are found, so nothing composes it — whether
  `sessions/meta/` was among the composed projects (2026-07-21, #892: meta's stubs were already consumed) or not
  (2026-10-01: only career-playbook and dev-env were composed, so the file would have reached `main`
  uncomposed). That is the debt class [ADR-119](119-day-rollover-draft-branch-and-orphaned-shard-deletions.md)
  exists to eliminate; `journal-stop-check.py` and `new-day-journal-check.py` flag such a file as stale and
  `merge-stale-pr.sh` deletes it.
- **Order and report format.** Phase 1 subagents report `META_TRIGGERS` after Step 1 has fixed the composed
  set, as free text (observed: `CLAUDE.md-modified (dev-env#1120: …)`,
  `cross_project_convention, workflow_failure, platform_constraint`), and a re-spawned subagent's report
  *replaces* the first one's (the 2026-09-30 compose, #272: three trigger types, then `none`).
- **Write path.** The harness refuses the coordinator's Write/Edit into the isolated compose worktree
  ([dev-env#1119](https://github.com/brownm09/dev-env/issues/1119)), and
  [ADR-129](129-journal-shell-write-guard.md)'s guard blocks the common Bash alternatives for stub and manifest
  paths (including a quoted variable glued to a literal tail since [dev-env#1127](https://github.com/brownm09/dev-env/issues/1127)).

**Decision.**

1. **No prompt, in any mode.** Step 2b records triggers and moves on; it creates no file. There is no
   `--unattended` flag: the skill cannot tell the modes apart reliably, a missing flag would silently restore
   the bug, and [dev-env#631](https://github.com/brownm09/dev-env/issues/631) is the standing lesson against
   letting the model infer a mode from the task's framing. The user's decision was unconditional. The cost is
   that an attended run loses its y/n; the PR reviewer can still drop or edit the meta journal.
2. **Derived stubs, composed in the same run.** After every non-meta journal exists, a new **Step 6.7** turns
   verified trigger records into compose-generated *derived stubs* (one per trigger category,
   `sessions/meta/YYYY-MM-DD_2359NN.stub.md` plus a manifest shard) in the compose worktree, then composes
   `sessions/meta/` from real and derived stubs together. Meta is therefore composed last, once, on every day:
   with real meta stubs or without, in the composed set or not, there is exactly one canonical meta journal per
   date and no edit to a finished document. Step 1's mode choice counts *non-meta* project directories, so
   meta's real stubs are composed here whenever another project has stubs (a meta-only day uses the plain
   single-project flow, where there are no triggers to derive).
3. **The coordinator composes meta, not a subagent.** The input is small and bounded; it depends on every other
   project's report, so it is serial regardless; the Haiku composers are the surface that returned fabricated
   `STRUCTURE=ok` and wrong token sections ([dev-env#971](https://github.com/brownm09/dev-env/issues/971),
   [#1090](https://github.com/brownm09/dev-env/issues/1090), and the 2026-10-01 compose); and the 2026-08-25
   meta entry was already "authored directly" in that run's meta pass.
4. **A script does the mechanical parts** — `claude/scripts/journal-compose-meta.py`, five subcommands.
   `stub` verifies each trigger record against the stub it cites and writes the derived stubs and manifest
   shards: the `evidence` phrase must appear verbatim (after NFKC and whitespace normalization, on one line or
   two adjacent lines) and run to at least three words, because a one-word "phrase" verifies a fabricated
   record; evidence that occurs only in the stub's opening brief — the block from the `<!-- opening-brief`
   marker (or, in the three stubs that omit it, a line beginning "Opening brief") to the first heading or a close marker, which carries
   the previous day's context — is rejected, and the search runs outside that block first because session
   bodies repeat it; the project must equal a directory under `sessions/` exactly (the filesystem is
   case-insensitive here) and is never `meta`; records arrive as JSON Lines, so one malformed line costs only
   itself.
   `install` gates the coordinator's composed journal — the eleven required headings **and**, for every
   derived stub, its own `## Session N — <that stub's label>` section citing each of its `Source:` paths (one
   session per category, and a session belongs to the category whose label its title *begins* with: a subtitle
   that merely names another category cannot capture that category's session) — before copying it into the
   compose worktree. It replaces a journal it installed earlier in the run (untracked in the worktree, which is
   created fresh from the draft branch), so the fidelity remedy "expand the staged file and re-run" works, and
   never one the draft branch already carries (tracked: it prints `META_JOURNAL_EXISTS=` and exits 1). Where
   git cannot say (no linked worktree, a broken worktree link), it stays conservative, replaces nothing, and
   says so under its own key, `META_INSTALL_UNVERIFIED=<why>` — a git problem must not be reported as "the draft
   branch already has a journal", which the failure policy answers by stopping.
   `abandon` removes derived files. `check-clean` fails if any stub, manifest, `_draft.md` or temp file for the
   date remains in a `sessions/<project>/` directory. `check-staged` fails on anything unstaged or untracked in
   `git status`, because the commit is built from the index while `check-clean` reads the working tree. Why a
   script: Write/Edit cannot reach the compose worktree (#1119) and a Bash write would have the coordinator
   author stub and manifest content by hand, which is what the verification exists to prevent; a Python
   process launched by Bash generates the derived stubs from records it has verified, carries no inline
   literal, and keeps inline-literal snippets out of the skill
   ([dev-env#1101](https://github.com/brownm09/dev-env/issues/1101)).
5. **Claims are verified, not trusted.** An unverifiable record is rejected by name
   (`META_TRIGGER_REJECTED …`, keeping the record's own reason), never silently included or dropped, and the
   rejection list goes in the PR body. A day on which every record was refused reports `rejected`, not `none`
   (which means no triggers were reported). Phase 2 unions the `META_TRIGGER=` lines across every attempt of a
   subagent; a retry that quotes the same change differently is deduped by (project, stub, category, evidence
   line), the latest attempt winning.
6. **No file nothing composes, by construction.** Derived files are untracked, never pushed, and consumed by
   Step 9's existing deletion globs in the same run, so the draft branch never carries one and a crashed run
   cannot leave a stub the next run would compose as real; `check-clean` is the net. Step 2b no longer writes
   `_draft.md`; the Step 1 legacy read fallback stays for old days.
7. **A trigger report can never stop the compose.** Before this change trigger reports could not block a
   compose, and they still must not. On a derived-side failure (`stub` exits 1 or 2, the helper cannot run,
   `install` is refused twice while derived stubs are present, or — with no real stubs — `install` prints
   `META_JOURNAL_EXISTS=`) the coordinator runs `abandon`, composes meta from the real stubs alone if there are
   any, and carries on. The PR body states `Meta journal: FAILED — …` with the triggers not captured, the
   real-stub journal if one was composed, and the pre-compose draft tip, with a pointer to
   [REFERENCE.md → Late meta entry recovery](../REFERENCE.md#late-meta-entry-recovery). Only when the
   real-stub journal itself cannot be installed does the compose stop, as for any project. Only `install` is
   retried (once); a `stub` failure goes straight to the policy. Whether meta is a composed project for the
   later steps (README, scan, staging) is decided by `META_JOURNAL` — the path `install` printed — never by
   the PR-body status `META_STATUS`: after a `FAILED` pass a real-stub journal can still exist, and keying the
   staging on the status left it untracked.

**Judgment calls.**

- **One derived stub per trigger category, not one stub or one per source session.** A stub is a session (the
  file boundary delimits it), and the hand-written 2026-08-25 and 2026-10-01 entries are organized by category;
  per-category stubs give "Session N" sections of that shape, with names (`2359NN`, NN the category's row in
  Step 2b's table) that are stable across re-runs and sort after real stubs. They carry no opening brief and no
  next-session-context, so they cannot displace a real stub's.
- **Never pushed, so the pre-compose commit holds no copy.** Old Step 2b pushed its draft; pushing a derived
  stub would let a crashed run leave one that the next run composes as real, duplicating the entry. Nothing is
  lost: the source stubs are in the pre-compose commit, and the composed journal cites each `Source:` path.
- **Two calibrated checks; everything else keys on a literal token.** The eleven heading regexes are the
  existing structural assertion; the category labels and `Source:` paths are extracted from the derived
  stubs, and a derived stub with no extractable label or `Source:` fails instead of passing vacuously. The
  numeric constant is `MIN_EVIDENCE_WORDS = 3` (ADR-144): known-good, the six real evidence phrases from
  the 2026-10-01 dry run are 7 to 12 words (worst case 7, a margin of 4); known-bad, `e`, `PR`, `.`, `-` and a
  two-word fragment all verified a fabricated record before the minimum and are all rejected now. The second
  check classifies stubs the plan does not enumerate: the opening-brief block. Measured on all 750 stubs ever
  committed to engineering-journal, it finds the block in 65 of 65 stubs that carry a brief (62 marked, 3
  older) and in 0 of the other 685, including the 2 with `**PR:**` / `**Issue:**` lines above their heading
  that a blanket "anything above the first heading" rule would have rejected; 10 of the 65 briefed stubs echo
  a 7-word run of the brief in a session body, which the outside-first search accepts (the first-occurrence
  version rejected all 10). Earlier drafts keyed on "no H2 above" and "anything above the first heading" and
  each failed on a real shape, which only a replay over real stubs showed. The fidelity
  ratio is reported but never gates: the skill's 80% and 50% figures are rough heuristics never calibrated
  against derived input, so the Step 6.5 floor still applies to the real stubs' share only
  (`REAL_FIDELITY`), as it always did.
- **An exact-match evidence check can reject a real trigger whose quote was mis-copied.** That is loud and
  recoverable (PR body plus runbook); a fuzzy matcher would need a calibrated similarity cutoff and would let a
  fabricated claim through at the margin. Type-specific anchors (a `dev-env-pr` record must quote a `#N`) were
  considered and rejected: five of the seven categories are semantic, so an anchor would false-reject real
  triggers.
- **`check-staged` exists because the commit is built from the index.** `check-clean` passed while the index
  still held real meta stubs and the composed journal was untracked — the #892 shape, shipped with a green
  check and a PR body saying `composed`. Step 10 and Phase 2 now stage meta with real commands, and each commit
  block re-runs `check-staged` first and stops on a failure: the second review found Phase 2 committing and
  pushing right after a failed check (the instruction to stop came after the block). A drift test pins the
  block structure (an anchored brace-group stop), and two committed tests extract the skill's own Phase 2 and
  Step 10 commit blocks and run them in a real bash against a bare origin: a failed check publishes nothing.
  The structural test alone is not enough — a subshell `|| ( …; exit 1 )`, whose `exit` leaves only the
  subshell, passed the first version of it and let the commit through.
- **ADR-129's "sole method" claim is bounded, not broken.** See its Amendment 2: derived stubs are
  compose-internal and never session records.
- **Steps 7 and 8 are unchanged for meta.** Until #1119 is fixed, its script-file recipe applies to meta's
  READMEs exactly as it does to every other project's.

**Alternatives rejected.**

- *Fold the trigger content into an already-composed meta journal* — a structural edit of a finished
  eleven-section document (TOC, Key Decisions, Session N, token tables) after its composer reported done.
- *Carry triggers to the next day's stub, or a `sessions/meta/.pending-triggers.md` hand-off (#52 option 2)* —
  misses "same PR", adds a day of latency, and a dated stub or hand-off file on `main` is itself a file nothing
  composes.
- *An `--unattended` flag (#52 option 3)* — decision 1.
- *Push the derived stub to the draft branch first, as old Step 2b did* — see the judgment call above.
- *An extra Phase 1 Haiku subagent for meta (a second wave)* — decision 3; its writes into the compose
  worktree would also need the #1119 relay.
- *A pre-fan-out scout agent to find triggers before Phase 1* — re-reads every stub.

**Consequences.**

- A compose that detects meta triggers composes `sessions/meta/YYYY-MM-DD-<slug>.md` in the same run and PR,
  with no prompt, and the PR body carries a `Meta journal:` status line — the only surface an unattended run
  leaves.
- Real meta stubs are now composed by the coordinator instead of a Phase 1 subagent (a behavior change on days
  that have them).
- Step 10.5's replay pathspecs must name `sessions/meta/` whenever meta was composed; omitting it would silently
  drop the entry on the conflict-recovery path.
- **Testing.** `claude/scripts/tests/test_journal_compose_meta.py` (Testing item 100, 84 cases) replays a
  fixture day end to end — records, verified derived stubs and schema-valid manifest shards, gated
  install, simulated Step 9, `check-clean` — and carries the #892 regression (the old `_draft.md`
  shape fails the tree-wide check) and real-git fixtures for `check-staged` and for `install`'s
  tracked-versus-untracked rule. Drift gates tie the skill's heading regexes, its trigger slugs and category
  labels (in Step 2b *and* the Phase 1 template's inline copy), the "Meta journal" trigger list in
  `claude/CLAUDE.md`, the real staging commands in Step 10 and Phase 2, the position of `check-staged` ahead
  of every commit, the Step 6.7 / Step 10 wiring and both Step 10.5 pathspec lists to the helper. Calibrated
  once against real corpora (recorded in `docs/TESTING.md`): the heading check passes the four real meta
  journals and flags exactly the four headings missing from the #273 career-playbook journal; 57 of 57
  known-bad mutation cases against the skill, routine and `claude/CLAUDE.md` are caught; and a dry run on the
  real 2026-10-01 day (7 records, 6 accepted, the fabricated one rejected by name) ended with only the
  composed meta journal in the worktree. The skill's own Phase 2 and Step 10 commit blocks are extracted and run
  end to end in a real bash (two committed tests), which is what separates a guard that stops from one that
  only looks like it. The LLM steps themselves are not exercised offline.
- **Observability.** N/A in the hook sense (dev-env's `## Observability`): the helper reports `KEY=value` lines
  on stdout and errors on stderr.
- **Security.** N/A — no credentials or network; the helper validates every path, requires an absolute
  worktree argument that is not a primary checkout (an unsubstituted `$WT` must never mean the current
  directory), and writes only inside the compose worktree's `sessions/` tree.
- **Resilience.** A derived-side meta failure cannot block the project journals; a failed write leaves either
  the earlier derived set untouched (it failed while staging) or no derived files at all (it failed while
  swapping — the swap deletes the earlier set first, so it cannot restore it, and a mixture would be the worst
  state), and no temp file; a file that cannot be removed is reported, never raised as a traceback; a crashed run
  leaves nothing on the draft branch; re-running Step 0.6 regenerates everything.
- **Data integrity.** Derived manifest shards are validated against the five-field schema
  ([ADR-056](056-per-session-sharding-journal-companion-files.md)) before they are written; one meta journal
  per date.

**Amendment (2026-12-10, [dev-env#1128](https://github.com/brownm09/dev-env/issues/1128)): the slug step
never asks either.** The same reasoning reached the single-project flow's Step 3, which still asked the user
for a slug when the theme was unclear and confirmed the filename before writing; one-project days are
ordinary, so an unattended nightly run met the question. Step 3 now synthesizes the slug from the session H2
headings (falling back to the largest session block's slug), states the filename and continues, attended or
unattended, as the multi-project Phase 1 template already did. Asking only when someone is present was
rejected: the skill cannot tell an attended run from an unattended one, and an attended user can rename the
file in the PR. `test_single_project_step_3_never_asks_for_a_slug_or_confirmation` (Testing item 100) fails on
the old Step 3, reflowed or not.

---

## Addendum (2026-11-07): the report routines isolate themselves the same way

The Companion section above removed the `sync-routine-worktree` call from `daily-journal-compose`
only. `biweekly-retro` and `weekly-memory-audit` kept it, with `REPO` set to the shared checkout, and
then ran `git checkout -b` there for their report branch
([dev-env#657](https://github.com/brownm09/dev-env/issues/657),
[dev-env#346](https://github.com/brownm09/dev-env/issues/346)). A rebase or branch switch in that
checkout can pull the branch out from under a concurrent stub-writing session, which is why those two
tasks were held back when the scheduled tasks moved to a PC running many more concurrent sessions.

**Decision.** Neither routine runs `sync-routine-worktree` against engineering-journal or moves that
checkout's branch or index. Step 0 is `git fetch --prune origin`, which changes only remote-tracking
refs. The report is committed from a disposable worktree detached at `origin/main` and pushed with
`HEAD:refs/heads/<prefix>/<date>`. Only `biweekly-retro` reads journals, so it creates its worktree in
Step 1 and reads from there, and the newest prior retro comes from `ls-tree origin/main`.
`weekly-memory-audit` drafts its report first and creates its worktree only to publish it, so a failed
create still leaves a draft.

**Judgment calls.**

- **Drafts go to scratch, then `cp`.** The Write tool refuses other worktrees
  ([dev-env#1119](https://github.com/brownm09/dev-env/issues/1119)), and a heredoc is blocked
  ([ADR-138](138-shell-content-write-guard.md)). A draft outside the worktree also survives removal, so
  the worktree can always be removed, and a failed push loses nothing. This replaces the old recovery
  note, which pointed at a file left dirty in the shared checkout.
- **A same-day re-run continues the pushed branch** rather than forcing it, so a run that pushed but
  failed at `gh pr create` still recovers. Without this a detached commit on `origin/main` would be
  rejected as a non-fast-forward for the rest of that day. Step 0 prunes, so a branch whose PR merged
  and was deleted earlier that day is not continued and pushed back. When the PR already exists, the
  block falls back to `gh pr view` for its URL.
- **The start of each run removes crashed runs' worktrees, by name and registration.** A crashed run's
  worktree carries an old date, holds nothing the draft does not, and is not something the prune
  tooling removes, because a detached worktree is skipped (top-level Judgment calls, the prune-tooling
  point). The sweep matches only `<prefix>-YYYY-MM-DD`, so a session's worktree such as
  `retro-action-fixes` is never touched. It leaves a locked worktree alone, and uses `rm -rf` only on
  a directory git no longer has registered.
- **No concurrency lock**, unlike compose's. Compose locks because several invocations can target one
  date; these routines have one run per schedule. Both routines state the assumption as a constraint:
  one run at a time on one machine. A manual run overlapping the scheduled one would lose its worktree
  to the sweep, and two machines would race on the push.

**Alternatives rejected.**

- *Only move the commit to a worktree, as #346 suggests, and keep the sync.* Step 0 is the larger half
  of the hazard, and #657 exists because of it.
- *Read with `git show origin/main:<path>` and no worktree in `biweekly-retro`.* Its `Explore` subagents
  read many files by path, and a worktree gives them ordinary paths for one extra `worktree add`.
- *Fix [dev-env#618](https://github.com/brownm09/dev-env/issues/618) and keep the sync.* That bug makes
  the skill worse on a detached HEAD, but on a draft branch, the normal case, the rebase is the skill
  working as written.

**Gate calibration.** `claude/scripts/tests/test_routine_journal_isolation.py` keys on two literal
properties: a `REPO` value naming engineering-journal, and, in any `bash`, `sh`, `shell` or unlabelled
fence, a `git` command aimed at the checkout (by `-C`, `--git-dir` or `--work-tree`, after any global
options) whose verb moves a branch, the index or files, or a `cd`/`pushd` into it. The checkout is
recognized by its `C:/`, `/c/`, `~/` or `$HOME/` path or a variable assigned one. `merge` passes only
with `--ff-only`, `branch` and `symbolic-ref` only in their read forms. There is no numeric threshold.
Known-good: all 9 routines at this commit, including `retro-chain-backstop`'s documented
`merge --ff-only` and `daily-journal-compose`'s prose naming the old call, plus eight snippets in the
test. Known-bad: both routines as they stood before this change, and 25 snippets in the test, among
them `clean`, `branch -f`, `update-ref`, a plain `merge`, `--no-pager`, `--git-dir`, `cd` after `;`,
`&&` or `(`, `pushd`, and `sh` and unlabelled fences, which the first version of the check missed
(found in review). Hit rates: 0 of 9 known-good routines flagged, all known-bad flagged, so the worst
known-good observation sits on the far side of a literal match, not near a threshold. The check
asserts its own extraction is non-empty, and the end-to-end cases run the routines' real blocks against
a bare origin, where the sequence removed here does go red.

**Consequences.**

- The live task prompts must not keep their own Step 0 sync. A live copy that reads this canonical file
  at run time does so *after* its embedded Step 0, so re-registering it without this change would still
  rebase the shared checkout before the read-through.
- **Testing.** The test above, which the suite runner discovers on its own.
- **Observability.** N/A — the push notifications are unchanged except for the draft's new path.
- **Security.** N/A — no new credentials or auth surface.
- **Resilience.** A failed push or PR step leaves the draft in scratch and no worktree behind; a crash
  leaves a worktree that the next run removes.
- **Data integrity.** The report branch is built from `origin/main`, so another session's staged or
  dirty stubs cannot reach it.

---

## Addendum (2026-12-10): Phase 2 measures each journal; a subagent's report is a claim

**Context.** Section 3 made the coordinator act on each subagent's `STRUCTURE` line, and Step 6.5's
fidelity floor (dev-env#290) on its `FIDELITY` line. Both are self-reports, and both have been wrong
([dev-env#971](https://github.com/brownm09/dev-env/issues/971)): on 2026-08-08 a re-prompted
career-playbook subagent returned the same 1,034-line file and reported the expansion complete; the
2026-07-23 dev-env journal's first pass claimed 102% of source and measured 61%; the 2026-10-01
career-playbook report said `STRUCTURE=ok` with four headings missing. Each was caught only when
someone re-ran `wc -l` or the `chk()` block by hand, and Phase 2 did not check fidelity at all.

**Decision.** `journal-compose-meta.py verify <WT> <DATE> <project> <journal>` measures the file:
the eleven headings (the same `REQUIRED_HEADINGS` the `chk()` blocks and `install` use) and the
journal's line count against the project's `DATE_*.stub.md` files. Phase 2 runs it on every Phase 1
output before any README or git work and uses only its values. A failing project is re-spawned once
with the measured numbers; after a second failure it is never sent back again, because a re-prompt
can return the same file. The coordinator fixes it by hand, and a journal still under the floor after
that ships with `FIDELITY_SHORTFALL <project> <n/m>` in the PR body instead of stalling an unattended
run. A claimed fidelity that differs from the measured one goes in the PR body as
`FIDELITY_MISREPORTED`. The Phase 1 template asks for `wc -l`'s own number and a
`STATUS=no-progress` when an expansion round adds nothing, but nothing downstream depends on it.

**Calibration (ADR-144).** The 50% floor is #290's, unchanged; what changed is who measures. Over 276
project composes on engineering-journal (`main` plus every pull-request head, 2026-12-10) it fires on
5, each a genuinely compressed journal (8.8%, 12.4%, 12.6%, 30.9% and 47.2%; four predate the floor).
Every other compose measures at least 50%, with a 10th percentile of 80.9%. The 80% heuristic is
reported as `FIDELITY_FLOOR=under-80` and never acted on.

**Alternatives rejected.** (1) Only tightening the subagent's instructions (report a before/after
delta, escalate a zero-delta round), the issue's first two directions: the 2026-07-23 case was a
first pass with no "before", and the fix would still rest on the report being honest. (2) A
scaled or advisory-only floor for dense days (the issue's third direction): the 2026-08-08 day
reached 48.4% by hand, and the shortfall line records such a day without loosening the floor for
the others. (3) A new standalone script: `journal-compose-meta.py` already owns the heading list
and its drift test, and a second copy would be a fourth place to keep in sync.

Not covered here, and tracked in [dev-env#1574](https://github.com/brownm09/dev-env/issues/1574):
the token-provenance and table-of-contents checks the issue's 2026-10-02 comment also proposed.
They are now covered by the 2026-12-11 addendum below.

---

## Addendum (2026-12-11): verify reports token provenance and TOC anchors, and fails on neither

**Context.** [dev-env#1574](https://github.com/brownm09/dev-env/issues/1574). On 2026-10-01 the
dev-env journal reported each scheduled routine's stub placeholder `input=0 output=0 cost≈$0` as its
usage, although the JSONL log had $2.95 to $4.56 per run. The career-playbook journal attributed the
whole day's $630.65 across all projects to itself. Its TOC also pointed at eight anchors no heading
produced. Neither the headings nor the fidelity measure catches these failures.

**Decision.** `verify` prints four more lines. `TOC_ANCHORS` lists TOC entries whose anchor
matches none of the headings' GitHub slugs. `TOKEN_PROVENANCE` lists the sessions in
`token-report.py`'s log that are dated to the compose date and ran in the project's folder (keyed on
`cwd`), when Token Usage names them only in the raw report or not at all. `TOKEN_SESSIONS` gives how many logged
sessions that is, or `unknown` when the log can't be read. `TOKEN_PLACEHOLDER` counts
lines that report the stub placeholder as a figure. Section 7a's per-session table gains a
`JSONL session` row, so a conforming journal names every id. None of these lines changes the exit
code. Phase 2 fixes what they name, or carries each line into the PR body.

**Calibration (ADR-144)**, in full in `docs/TESTING.md` item 100. The TOC check flags 84 of the 647
journals on `main` that have a TOC, and GitHub's own rendering confirms all 84. Provenance separates
the 2026-10-01 first composes (`missing`) from their repairs (`ok`). On the journals since
2026-10-20 it fires on 92 of the 97 that have logged sessions,
because the template asked for no ids until now.

**Why report only.** Provenance has two known-good references and a rule younger than every journal
it measured. TOC anchors are precise, but a broken one costs a reader one click. A failure would cost
an unattended run a re-spawn round on about one journal in eight, while the coordinator can fix one
by hand. Revisit failing on provenance once a month of composes under the new template shows the
known-good rate.

**Alternatives rejected.** (1) Fail on `input=0` anywhere, as the issue proposed: the repaired
dev-env journal quotes the placeholder five times to explain it, so only an unquoted one counts.
(2) Require ids without reading the log, which means any id anywhere in Token Usage: the 2026-10-01
dev-env journal has all three ids in its raw report, so it would pass. (3) Check that the anchor
text matches the TOC text: GitHub resolves an anchor, not the link text, so the rendering is the
ground truth.

---

## Addendum (2026-12-10): the coordinator enters the compose worktree

**Context.** [dev-env#1119](https://github.com/brownm09/dev-env/issues/1119): from 2026-09-28 on, every
nightly compose had its Write and Edit into `$WT` refused ("belongs to a different worktree"), and
worked around it by drafting in a scratch directory and copying with Bash or a script. Decision §1
assumed the coordinator could write into the worktree it creates.

**What the refusal is.** It is Claude Code's own isolation check, not a dev-env hook
(`pre-tool-use-worktree-path-check.py` already allows a sibling worktree). Probed on 2026-12-10 from a
session running in a dev-env worktree: Write into a second dev-env worktree was refused; Write into an
engineering-journal worktree succeeded. So the app refuses only a *different worktree of the session's own
repo*. The documentation describes the check for the main checkout and says it covers every subagent
([worktrees: How Claude Code enforces isolation](https://code.claude.com/docs/en/worktrees.md)). The
nightly routine starts inside an engineering-journal worktree, so `$WT` is always that case. After
`EnterWorktree` with `path` set to the probe worktree
([tools reference: EnterWorktree](https://code.claude.com/docs/en/tools-reference.md)), the session's
Write and a Haiku subagent's Write and Edit into it all succeeded, and `ExitWorktree` with `keep` returned
the session to its own worktree, which stayed writable.

**Decision.** Step 0.6, after creating `$WT`, checks the session's repository
(`git rev-parse --path-format=absolute --git-common-dir`). When it is engineering-journal, the coordinator
calls `EnterWorktree` with `path` set to `$WT`, which makes `$WT` the session's own worktree for itself and
its Phase 1 subagents. Step 11 calls `ExitWorktree` with `keep` before removing `$WT`; a worktree entered by
path is never removed by that tool, so the existing `git worktree remove` stays the one removal. A session
in any other repository skips both: its Write and Edit already reach `$WT`.

**Alternatives rejected.** (1) Make the staging-and-copy workaround the documented path (the issue's
option a): it keeps every write indirect and every README edit a hand-written script, for a restriction the
skill can step out of. (2) Ask the user to launch the nightly task from a folder outside
engineering-journal: it works (the probe shows it), but it depends on a task setting only the user can
change and that nothing checks, and an attended `/journal-compose` from an engineering-journal session would
still hit it. (3) Compose in the session's own worktree instead of creating `$WT`: the lock, the stale-run
recovery and the cleanup are all keyed to `compose-YYYY-MM-DD`, and removing the session's own worktree at
the end is not possible.

**Consequences.** The meta helper still writes the derived stubs and gates the meta journal: its reasons
(verified records, the shell-write hook) never depended on #1119. The `dev-env-1119-count.txt` counter
(ADR-175) now records only a refusal, which means Step 0.6's entry was skipped or failed.
`biweekly-retro`, `weekly-memory-audit` and the late-meta recovery runbook keep their staging folders; their
own disposable worktrees could use the same entry.

---

## Addendum (2026-12-22): Phase 1 subagents are fenced, and Phase 2 checks the worktree survived

**Context.** [dev-env#993](https://github.com/brownm09/dev-env/issues/993): in the 2026-08-15 compose the
dev-env Phase 1 subagent (Haiku, nine stubs) ran the whole single-project flow. It merged the shared
draft branch (engineering-journal #215) and removed `$WT`, losing the two other subagents' journals and
landing their raw stubs on `main`, while reporting `STATUS=done`. The template's only boundary was one
"Do NOT do Steps 7–11" line after about a hundred lines of compose steps, and it pointed the subagent at
the whole `SKILL.md`, Steps 7 to 11 included.

**Decision.** (1) The Phase 1 template opens, before its Step 0.5, with a capitals SCOPE block: its
journal is its only output (besides its own lock and the scratch token file), it does not run or read
Steps 7 to 11, edits no README, deletes nothing, runs no git, touches no pull request, removes no
worktree, and stops and reports when Step 6.6 passes. (2) Phase 2's first error check runs
`check-compose-outputs.py <WT> <every OUTPUT_FILE>` before any README edit or git command, and again
after any re-spawn; a missing path stops the run with recovery pointers.

**Alternatives rejected.** (1) Rely on `journal-compose-meta.py verify`, which also fails on a missing
journal: it runs per project and says only "cannot read", not that `$WT` is gone. (2) Move Steps 7 to 11
into a file the subagent never sees: a large restructuring for what the SCOPE block and the reading
limit already give. (3) A hook blocking git in subagents: a hook cannot tell a Phase 1 subagent from the
coordinator. (4) Excerpt the needed steps into the prompt: hundreds of duplicated lines that drift.

**Consequences.** The fence on the subagent side is still text; the check is the mechanical backstop,
and it limits damage rather than undoing it (a merged draft PR is already published when Phase 2 runs).
If subagents keep overrunning, a tool-level restriction on Phase 1 spawns is the next step.

---

## References

- `claude/skills/journal-compose/SKILL.md` — Step 0.6, 9.5, 6.5/6.6, and the Phase 2 coordinator
  gate
- `claude/routines/daily-journal-compose/SKILL.md` — companion edit
- `claude/routines/biweekly-retro/SKILL.md`, `claude/routines/weekly-memory-audit/SKILL.md` — Addendum
  (2026-11-07)
- [dev-env#657](https://github.com/brownm09/dev-env/issues/657),
  [dev-env#346](https://github.com/brownm09/dev-env/issues/346) — Addendum (2026-11-07)
- [dev-env#467](https://github.com/brownm09/dev-env/issues/467) — motivating issue (both original
  gaps, plus the 2026-07-03 incident comment)
- [dev-env#578](https://github.com/brownm09/dev-env/issues/578) — Addendum (2026-07-05): resolves
  the `reconcile-open-prs.py` follow-up this ADR's Consequences section flagged
- [dev-env#889](https://github.com/brownm09/dev-env/issues/889) — Addendum (2026-07-23): the
  compose lock is project-scoped; a multi-project subagent aborted on a peer's lock
- [ADR-018](018-reconcile-open-prs-hook.md) — `reconcile-open-prs.py`'s founding ADR; the
  Addendum traces the causal chain from here through ADR-056 to this ADR
- engineering-journal [PR #147](https://github.com/brownm09/engineering-journal/pull/147),
  [PR #149](https://github.com/brownm09/engineering-journal/pull/149),
  [PR #150](https://github.com/brownm09/engineering-journal/pull/150) — shard-staleness and
  concurrent-branch-switch evidence
- [ADR-002](002-journal-compose-session-isolation.md) — journal-compose session isolation
- [ADR-013](013-sync-routine-worktree-skill.md) — sync-to-main as a reusable routine skill (the
  call this ADR's companion edit removes from the routine)
- [ADR-017](017-journal-compose-today-guard.md) — the today-guard Step 0.6 preserves unchanged
- [ADR-032](032-journal-start-here-dashboard.md) — start-here dashboard block (path-rewritten,
  behavior unchanged)
- [ADR-051](051-worktree-liveness-guard.md) — worktree liveness guard (confirmed *not* the
  mechanism protecting the compose worktree from pruning)
- [ADR-056](056-per-session-sharding-journal-companion-files.md) — manifest/open-PR shard schemas
  (unchanged by this ADR)
- [ADR-058](058-worktree-squatting-main-detection-correction.md) — worktree-squat detection; its
  companion REFERENCE.md runbook motivates this ADR's two-call merge decision
- [ADR-066](066-worktree-session-safety-rules.md) — worktree session safety rules
- [ADR-071](071-canonical-checkout-mutate-guard-hook.md) — canonical-mutate guard hook; explains
  why it couldn't have prevented this incident
- [ADR-075](075-ephemeral-diff-worktree-pruning.md) — ephemeral-diff worktree pruning signal
- [ADR-078](078-opt-in-named-branch-worktree-pruning.md) — `--include-named` worktree pruning;
  confirms the branch-prefix skip that keeps the detached compose worktree prune-safe
- [ADR-080](080-version-probed-merge-tree-conflict-detection.md) — version-probed `merge-tree`
  conflict detection in Step 10.5, landed the same day; preserved as-is and relocated onto the
  compose worktree by this ADR's Decision §1
- [dev-env#561](https://github.com/brownm09/dev-env/pull/561) / `docs/adr/081-write-time-journal-shard-validation-hook.md` —
  the concurrent PR whose independent claim on ADR number 081 (same incident cluster, unrelated
  shard-validation work) is why this ADR is numbered 082
- [dev-env#52](https://github.com/brownm09/dev-env/issues/52) and
  [dev-env#892](https://github.com/brownm09/dev-env/issues/892) — Addendum (2026-10-02): meta triggers are
  composed in the same run; the skill never asks, and never writes `YYYY-MM-DD_draft.md`
- [dev-env#1119](https://github.com/brownm09/dev-env/issues/1119),
  [#1101](https://github.com/brownm09/dev-env/issues/1101),
  [#971](https://github.com/brownm09/dev-env/issues/971),
  [#1090](https://github.com/brownm09/dev-env/issues/1090) — related open issues the Addendum (2026-10-02)
  designs around and deliberately does not absorb
- [ADR-129](129-journal-shell-write-guard.md) Amendment 2 — the one script-written exception to its
  Write-tool-only rule (derived stubs)
- engineering-journal [#272](https://github.com/brownm09/engineering-journal/pull/272),
  [#273](https://github.com/brownm09/engineering-journal/pull/273),
  [#274](https://github.com/brownm09/engineering-journal/pull/274) — the composes that dropped the triggers, and
  the hand-written 2026-10-01 meta entry that prompted the decision
