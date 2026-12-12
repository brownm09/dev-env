# ADR-071: PreToolUse Hook to Block Git-Mutating Bash Commands in a Canonical (Non-Worktree) Checkout

**Date:** 2026-07-01 (amended 2026-07-04, 2026-07-05, 2026-07-14, 2026-07-14, 2026-07-14, 2026-07-14)
**Status:** Accepted
**Tags:** hooks, worktrees, pre-tool-use, bash, powershell, git, gh-cli, concurrency, canonical-checkout, rate-limit, redirect-target, orphaned-worktree, worktree-membership

---

## Context

Claude Code sessions frequently work directly in a repo's **canonical checkout** — the main working
tree at e.g. `C:/Users/brown/Git/dev-env` — rather than in an isolated worktree, since worktree
isolation is opt-in, not the default (`EnterWorktree`'s own description fires "ONLY when explicitly
instructed"). Nothing in the harness prevents two separate Claude Code sessions from both working
directly in that same canonical checkout concurrently.

When they do, one session's `git checkout` (branch switch, not necessarily `-b`) silently moves HEAD
and the working tree out from under the other session, mid-turn, with no intervening user action.
**[dev-env#453](https://github.com/brownm09/dev-env/issues/453)** documents two occurrences, both
2026-07-01, both in career-playbook:

1. **Attribution scrambled.** Session A committed `747be13` on
   `chore/port-durable-rules-575-576`. Concurrently, Session B (unrelated work) ran
   `git checkout feat/exec-structural-audit` in the same checkout, moving HEAD out from under
   Session A — Session A's commit landed as a child of Session B's branch instead. Session B later
   squash-merged via career-playbook#587, carrying Session A's 4-file docs change in as an
   unattributed rider; the merging PR referenced only Session B's issues, and Session A's issues
   (career-playbook#575, #576) had to be closed manually after the fact with a resolution comment
   tracing the real path.
2. **Near-miss on a destructive action.** In the same incident, Session A's own branch was now based
   on a stale `origin/main` (missing Session B's since-merged work). Had Session A opened a PR from
   that branch without first diffing against the new `origin/main`, merging it would have **reverted
   Session B's legitimate work**. Only a pause to diff against `origin/main` before opening the PR
   caught it — the diff was empty (the change was already upstream).
3. **Second, independent occurrence (career-playbook#590/#593), same day.** Session A committed and
   pushed while Session B, concurrently in the same non-worktree checkout, ran
   `git checkout -b feat/582-record-overclaim-detectors`, again silently displacing Session A's
   working tree. This time non-destructive only because Session A's commit was already pushed —
   Session A finished review and merge entirely via remote reads (`gh pr diff`,
   `git show origin/<branch>:<path>`, `gh api`) rather than touching the displaced local tree. This
   occurrence also surfaced a **second failure dimension**: two sessions sharing one checkout also
   share — and can exhaust — the GitHub GraphQL API's 5,000/hr rate-limit bucket, which hit 0
   mid-session and disabled `gh pr merge`/`gh pr comment`/`gh pr view --json` (all GraphQL-backed)
   for both sessions.

**Neither existing worktree ADR covers this.** [ADR-066](066-worktree-session-safety-rules.md)
addresses a session *already in a worktree* accidentally `cd`-ing to the main repo — a different
shape (one session in a worktree, one in main), not two sessions both directly in main with no
worktree involved at all. [ADR-024](024-worktree-path-guard-hook.md)'s
`pre-tool-use-worktree-path-check.py` fires only on `Write`/`Edit`/`NotebookEdit` and only when `cwd`
matches the worktree pattern — it is a **complete no-op** for this exact scenario, since the
colliding sessions here are never in a worktree at all. career-playbook's own worktree-staleness ADR
(ADR-010) covers a *single* worktree going stale versus `origin/main`, not two concurrent sessions.

career-playbook is not uniquely broken — it is the highest-concurrency repo today (heavy
`spawn_task`/tile use, the batch cover-letter pipeline, several parallel interview pipelines) and so
surfaced the gap first. The same exposure exists for every repo using the Claude-managed worktree
convention, since nothing about the collision depends on career-playbook specifically.

---

## Decision

Add a new `PreToolUse(Bash)` hook, `pre-tool-use-canonical-mutate-guard.py`, that hard-blocks
git-mutating Bash commands whenever `cwd` resolves to a canonical (non-worktree) checkout root. This
is the **inverse complement** of ADR-024's hook: ADR-024 covers "session IS in a worktree, writes
escape to the canonical root"; this covers "session is NOT in a worktree at all, mutates the
canonical root directly" — the case ADR-024's hook does nothing for.

**Logic:**
1. Read stdin JSON. Fail open on anything unparseable, a missing/empty `cwd`, or a non-`Bash`
   `tool_name`.
2. If `cwd` matches the worktree path pattern (`.../.claude/worktrees/<name>`), exit 0 — out of
   scope; ADR-024's hook already covers that surface, and any command from inside a worktree is
   fine.
3. Split the command into logical segments (`&&`, `||`, `;`, `\n`, `|`). A bare `cd <path>` anywhere
   in the command takes the **whole command** out of scope (a `cd` persists across the rest of the
   shell invocation, so a later segment's real execution directory is unknown, not `cwd`); a
   `git -C <path>` / `git --git-dir=<path>` flag takes only **that segment** out of scope (it
   redirects a single invocation, not the shell's directory).
4. Classify each remaining segment, anchored at the segment start (not a substring match — the
   career-playbook #442 heredoc-mention lesson) against the mutating-verb list below.
5. If no segment is mutating, exit 0. If a segment is mutating, check for the
   `ALLOW_CANONICAL_MUTATE=1` override token anywhere in the command — exit 0 if present.
6. Resolve the git toplevel for `cwd` via `git -C <cwd> rev-parse --show-toplevel` (same defensive
   subprocess pattern as ADR-024: `import _winsubp`, try/except, 10s timeout). Fail open if git
   can't resolve one at all — that toplevel, once resolved, *is* the canonical root by construction
   (cwd already failed the worktree-pattern check in step 2).
7. Exit 2 with a blocking `{"reason": ...}` JSON naming the matched command, the canonical root, why
   it's dangerous (cites dev-env#453's two incidents and the rate-limit finding), and the two
   remedies: isolate via `EnterWorktree`/`git worktree add`, or override with
   `ALLOW_CANONICAL_MUTATE=1 <command>` after confirming no other session is active in that checkout.

**Mutating verbs blocked:** `checkout` (branch switch or `-b`; a bare `git checkout <arg>` without
`--` is conservatively treated as a possible branch argument and blocked — use
`git checkout -- <path>` for file restores), `switch`, `commit`, `merge`, `rebase`, `reset`,
`cherry-pick`, `revert`, `stash pop`/`stash apply`, `branch -d`/`-D`/`--delete`, and `pull`
**except** when the same segment also contains `--ff-only` (fast-forwarding a canonical checkout to
`origin/main` is the common, safe sync operation and must stay zero-friction).

**Explicitly NOT blocked (stays zero-friction):** `status`, `log`, `diff`, `show`, `fetch`,
`branch --show-current`, `rev-parse`, `ls-tree`, `blame`, `remote -v`, plain `git branch` (list or
create-without-switch), `git stash list`/`show`, `git checkout -- <path>`, `git pull --ff-only`, and
anything non-git. Plain Read/Grep/Glob against a canonical checkout is untouched entirely, since this
hook only matches `Bash`.

**Wired** as a 5th entry into the *existing* `"matcher": "Bash"` array in `claude/settings.json`
(which already stacks four command hooks) — the established pattern, not a new one.

---

## Judgment calls

### New script, not folded into ADR-024's existing hook

Different matcher (`Bash`, not `Write`/`Edit`/`NotebookEdit`), a near-inverse trigger condition
(fires when `cwd` is *outside* a worktree, not inside), and a different failure mode (a mutating
command, not a mis-targeted file path). Folding the two into one script would conflate two distinct
decision trees for a saving of one file.

### Block (exit 2), not rewrite or warn-only

Consistent with ADR-024 and the two career-playbook precedent hooks (`block-artifact-merge.py`,
`block-letter-violations.py`): silently rewriting the command or merely warning would repeat the same
class of silent-failure risk this hook exists to close. A hard block forces the model to either
isolate into a worktree or make a deliberate, visible override choice — both of which surface in the
session transcript.

### `cd` takes the whole command out of scope; `-C`/`--git-dir` takes only its own segment

These are not the same redirect shape. `cd <path> && git checkout -b foo` really does execute the
checkout in `<path>`, not in `cwd` — the `cd` persists for every later `&&`-chained segment in the
same shell invocation, so once a `cd` appears anywhere, this hook cannot determine any later
segment's real execution directory and must treat the whole command as out of scope. `git -C <path>
checkout -b foo`, by contrast, redirects only that single git invocation — it does not change the
shell's directory, so a *different*, non-redirected mutating segment later in the same command must
still be caught. Collapsing both into one per-segment skip (the initial implementation) mis-classified
the `cd`-chained case; this ADR's decision documents the corrected two-tier scope.

### Both redirect shapes are still an unresolved v1 gap, not a false-safety claim

A command that `cd`s or `-C`s *into* the canonical root **from a worktree's Bash session** is not
caught by either the `cd`-scope or `-C`-scope logic above — those exist to prevent the hook from
mis-flagging a segment against the wrong directory, not to extend coverage to redirected commands.
That gap requires deliberate, visible authorship (typing an explicit `cd`/`-C` to another repo)
rather than the silent default-cwd collision #453 documents, so leaving it uncovered in v1 is an
acceptable scope-limiting judgment — the same class of deferral ADR-024 made for its own Bash
coverage, and extendable later if it recurs in practice.

### Bare `git checkout <path>` without `--` is conservatively blocked

Could be a branch name or a file path — the hook cannot distinguish without a working-tree lookup,
which would add a git spawn to a read-only-feeling command class. Blocking is the conservative
direction (a legitimate file-restore false-positive costs one override, while allowing a branch
switch through would defeat the hook's purpose); `git checkout -- <path>` stays the zero-friction
form.

### `pull` blocked unless `--ff-only` is present

Narrower than blocking all pulls: fast-forwarding a canonical checkout to `origin/main` is the
common, safe sync operation and would otherwise force a needless override on every session start.
Any other pull form (merge pull, pull with a rebase flag, pull from a non-default remote/branch) can
mutate history or the working tree in ways that collide, so it stays blocked.

### Universal scope (every repo), not per-repo opt-in

Matches ADR-024's own stated universal scope — the collision risk is a harness-level property (any
repo using the Claude-managed worktree convention is exposed), not a career-playbook-specific one.
career-playbook surfaced it first only because it is currently the highest-concurrency repo.

### New ADR, not an ADR-066 addendum

ADR-066 bundled three rules because they were "discovered together by one audit, share a single
theme, and each is a short prose rule" (ADR-066's own rejected-alternatives reasoning). None of those
conditions hold here: #453 was discovered independently, a day after ADR-066 shipped, and this
change ships a hook file + test file + settings wiring — the same shape ADR-024 itself flagged as
ADR-warranting, not a short prose rule. Follows ADR-024's template directly since it is the same kind
of decision.

---

## Consequences

- **Git-mutating Bash commands issued directly in a canonical checkout now fail immediately** with a
  clear message and two remedies, instead of silently thrashing HEAD out from under a concurrent
  session.
- **No-op outside canonical roots** — the hook exits 0 instantly for any command from inside a
  worktree, and fails open for any cwd that isn't a git repo at all.
- **Coverage gap remains for `cd`/`-C`/`--git-dir` redirects into the canonical root from elsewhere**
  — deliberately deferred per the judgment calls above; extend if recurrence is observed.
- **Testing.** `claude/scripts/tests/test_canonical_mutate_guard.py` — pure-function coverage of the
  full mutating-verb matrix and the read-only allowlist, the segment-split/anchor and two-tier
  redirect-scope behavior, plus subprocess end-to-end coverage of the block/allow/override/fail-open
  paths against a real throwaway git repo. `claude/scripts/tests/test_worktree_path_check.py`
  (ADR-024's hook) re-run unmodified as a regression check — the two hooks do not interfere, since
  their trigger conditions are mutually exclusive by construction (worktree cwd vs. non-worktree
  cwd). Since dev-env#511 ([ADR-050](050-shared-hookio-sibling-hook-fixes.md) Amendment 7), segment
  splitting comes from the shared `_hookio.split_top_level` engine rather than this hook's own regex
  splitter — same block/allow behavior, now with quote-tracking and general heredoc-opacity instead
  of the narrower `$(cat <<MARKER...)`-only stripping.
- **Observability.** The block reason is written as hook JSON output to **stderr** — Claude Code
  discards a `PreToolUse` hook's stdout on exit code 2 and surfaces only stderr to the model, so
  stdout would have silently hidden the reason. No separate log needed; a blocked attempt is
  visible in the same session transcript that triggered it, on the same stream career-playbook's
  `block-artifact-merge.py`/`block-letter-violations.py` already use for this reason.
- **Security.** The `ALLOW_CANONICAL_MUTATE=1` override is a deliberate, visible bypass — typed
  inline on the command the model is about to run — matching the override pattern of both
  career-playbook precedent hooks (`block-artifact-merge.py`'s `ALLOW_ARTIFACT_MERGE=1`,
  `block-letter-violations.py`'s `ALLOW_LETTER_VIOLATIONS=1`) and ADR-024's own recovery-command
  pattern. It is not a hidden bypass; anyone reading the transcript sees exactly when and why the
  guard was overridden.
- **Resilience.** The hook fails open on every ambiguous or unresolvable input (malformed JSON,
  missing/empty cwd, non-git cwd, git unavailable) — it can never wedge an unrelated Bash call, only
  ever block when it positively identifies a mutating command in a positively-resolved canonical
  root.
- **Performance.** One `git rev-parse --show-toplevel` subprocess per Bash call that both (a) has a
  non-worktree cwd and (b) contains at least one candidate-mutating segment — the common case (most
  Bash calls are non-git, or read-only git) never reaches the subprocess at all, since the segment
  classification runs first and is pure string matching.
- **Data integrity.** N/A — this hook only ever blocks or allows a command; it never rewrites,
  retries, or otherwise mutates the command itself.
- **Recovery runbook** added to [`docs/REFERENCE.md`](../REFERENCE.md) → Git Workflow Runbooks,
  covering the case this hook can't prevent (a manual terminal session, or a redirected command) —
  the reflog-reconstruction and remote-only-recovery sequence both #453 incidents actually used.
- **ADR warranted** because the hook is a new file under `claude/scripts/`, is wired in
  `claude/settings.json`, and establishes a harness-level safety invariant applicable to all repos
  using Claude-managed worktrees — the same warranting shape as ADR-024.

---

## References

- `claude/scripts/pre-tool-use-canonical-mutate-guard.py` — implementation
- `claude/scripts/tests/test_canonical_mutate_guard.py` — self-test
- `claude/settings.json` — hook wiring (5th entry in the `Bash` matcher array)
- `claude/CLAUDE.md` — Git Workflow bullet stating the invariant
- [`docs/REFERENCE.md`](../REFERENCE.md) → Git Workflow Runbooks — recovery runbook for what the hook
  can't catch
- [ADR-024](024-worktree-path-guard-hook.md) — the sibling hook this one complements (inverse
  trigger condition)
- [ADR-066](066-worktree-session-safety-rules.md) — worktree session safety rules; addresses a
  different collision shape (worktree vs. main), not two sessions both in main
- [ADR-050](050-shared-hookio-sibling-hook-fixes.md) Amendment 7 — this hook's segment splitting was
  converged onto the shared `_hookio.split_top_level` engine (dev-env#511), fixing two false
  positives the original regex-based splitter had (a quoted `&&`/`|` containing a fake mutating verb;
  a bare heredoc body line starting with one)
- `brownm09/career-playbook/.claude/hooks/block-artifact-merge.py`,
  `block-letter-violations.py` — segment-split/anchor pattern and override-token style this hook
  follows
- [dev-env#453](https://github.com/brownm09/dev-env/issues/453) — motivating issue, both incidents,
  and the rate-limit finding
- career-playbook issue #442 (referenced via the precedent hooks) — the heredoc-mention
  false-positive lesson behind the segment-anchoring design
- [Claude Code Hooks documentation](https://docs.anthropic.com/en/docs/claude-code/hooks) — hook exit
  codes and JSON output format
- [dev-env#558](https://github.com/brownm09/dev-env/issues/558) — Amendment 1's motivating gap:
  `gh pr merge -d`/`--delete-branch` was invisible to the guard
- [`gh pr merge` manual](https://cli.github.com/manual/gh_pr_merge) — documents `-d`/`--delete-branch`:
  "Delete the local and remote branch after merge"

---

## Amendment 1 (2026-07-04) — `gh pr merge -d`/`--delete-branch` reaches the same harm model through a `gh` invocation (dev-env#558)

### The gap

`is_mutating_segment()` only classifies `git`/`git.exe`-prefixed invocations (see `_GIT_INVOCATION_RE`
and this file's own "Mutating verbs blocked" list above) — the command surface this hook watches for
was scoped to literal `git` verbs from the start. `gh pr merge --help` documents:

```
-d, --delete-branch          Delete the local and remote branch after merge
```

Run from the branch it's merging, `gh pr merge -d`/`--delete-branch` must locally check out the base
branch and delete the local branch to fulfil `--delete-branch` (a checked-out branch can't be deleted)
— **the exact same silent local-HEAD-thrash harm model this hook already blocks for `git
checkout`/`git branch -d`**, just reached through a `gh` invocation instead of a literal `git` verb. A
`gh pr merge -d` issued directly in a canonical (non-worktree) checkout was, before this amendment,
completely invisible to the guard: no block, no override needed, the same silent collision
dev-env#453 documents for `git checkout` — just via a different CLI binary. This repo's own documented
convention (`gh pr merge --squash --delete-branch`, used throughout `claude/CLAUDE.md`'s Git Workflow
section) is the common path that hits this gap.

A **bare** `gh pr merge` (no `-d`/`--delete-branch`) merges only remotely via the GitHub API and
touches no local state at all — same class as `git push`/`gh pr create` in dev-env#558's original
investigation (which explicitly concluded those stay unblocked, since GitHub/git already reject
double-merge/duplicate-PR loudly at the remote layer). That conclusion is unchanged by this amendment;
only the specific `-d`/`--delete-branch` flag combination is newly in scope.

### The fix

Added a new, separate classifier function, `is_mutating_gh_segment(segment)`, alongside the existing
`is_mutating_segment()` — **not folded into it**, preserving that function's specific, documented
contract as a *git*-invocation classifier. The new function:

- Matches a `gh`/`gh.exe` invocation at the start of the (env-stripped) segment's first physical line
  only, via a new `_GH_INVOCATION_RE` mirroring `_GIT_INVOCATION_RE`'s shape exactly, and reusing the
  same `_strip_leading_env()` + `_first_line()` helpers `is_mutating_segment()` already uses — so a
  heredoc/`$()` body merely *mentioning* "gh pr merge -d" as prose (e.g. this very commit's message)
  cannot trigger it, the identical career-playbook #442 anchoring guarantee.
- Returns True only when that invocation's subcommand is `pr merge` **and** its remaining arguments
  contain `-d` or `--delete-branch` as a standalone token (not a substring of a longer flag).
- Deliberately does **not** special-case a `--repo owner/repo` flag on `gh pr merge -d` — matches this
  hook's own established "block when in doubt" judgment call for a bare `git checkout <path>` (see
  Judgment calls above).

Wired into `classify()`'s existing per-segment loop: a segment matching *either*
`is_mutating_segment(seg)` **or** `is_mutating_gh_segment(seg)` is treated as the mutating match — same
severity (block, exit 2), same existing `cd`-scope-out / `-C`/`--git-dir`-redirect-scope /
`ALLOW_CANONICAL_MUTATE=1`-override machinery in `classify()`, `main()`, and `_has_override()`, all of
which already operate generically on the segment list and needed **zero** changes. `_REDIRECT_RE` (git
`-C`/`--git-dir` skip) is git-specific by construction (its pattern requires the literal word `git`) and
never matches a `gh` segment, so no interaction to reason about there either.

The `main()` block-message `reason` text previously opened with "a git-mutating command was issued
directly..." — technically inaccurate for a `gh pr merge -d` match (the invoked binary is `gh`, not
`git`, even though it mutates git state). Reworded to "a command that mutates local git state was
issued directly..." — accurate for both invocation shapes, no other change to the message's structure,
severity, or remedies.

### Why this is an amendment, not a new ADR

Same harm model (silent local-HEAD-thrash between two sessions sharing a canonical checkout), same
severity (hard block, exit 2), same file, same hook, same override/worktree-scope machinery — only a
previously-unrecognized command surface reaching that already-decided harm model through a different
CLI binary. This mirrors [ADR-050](050-shared-hookio-sibling-hook-fixes.md)'s own amendment
convention for extending an already-shipped hook's coverage (e.g. Amendment 6's "completing the sweep"
pattern) rather than re-litigating the original decision.

### Sync-location update

This hook's module docstring warns the mutating-verb list is independently re-spelled in four places
that must stay in sync (see the `NOTE:` comment inside `is_mutating_segment()`). All four were updated
in the same PR as this amendment:

1. The module docstring in `pre-tool-use-canonical-mutate-guard.py` ("Mutating verbs blocked:" section)
   — added a paragraph documenting the `gh pr merge -d`/`--delete-branch` addition and its zero-friction
   bare-`gh pr merge` counterpart.
2. `claude/CLAUDE.md`'s "Never mutate git state directly..." bullet — added the same clause plus this
   issue's cross-reference alongside dev-env#453.
3. This ADR's own "Mutating verbs blocked:" line (in the Decision section, above) — left **unedited**
   for history; this Amendment section is the addition, per this repo's established amended-ADR
   convention (see ADR-058, ADR-050).
4. `docs/REFERENCE.md`'s ADR-071 Hooks-table pointer — extended the trigger-condition cell with the
   `gh pr merge -d`/`--delete-branch` clause.

### Coverage

`claude/scripts/tests/test_canonical_mutate_guard.py` gains 10 new tests, split across the file's
existing two-layer convention:

- **Pure-function layer:** `is_mutating_gh_segment()` classifies `gh pr merge --delete-branch`, `-d`
  (either flag, any position among other flags) as mutating, and a bare `gh pr merge` /
  `gh pr merge --squash` / `gh pr merge --auto` / non-merge `gh pr`/`gh issue` commands as safe;
  `classify()` flags a `gh pr merge --delete-branch` segment among otherwise-safe segments and allows a
  delete-branch-less one; the `ALLOW_CANONICAL_MUTATE=1` override bypasses a `gh pr merge -d` match
  exactly like a git-verb match; a heredoc body merely mentioning "gh pr merge -d" as prose does not
  trigger (mirrors the existing career-playbook #442 heredoc-mention test).
- **End-to-end `main()`-via-subprocess layer:** `gh pr merge --delete-branch` and `gh pr merge -d` from
  a canonical (non-worktree) throwaway git repo both exit 2 with the reason on stderr and the matched
  command named in it; a bare `gh pr merge` / `gh pr merge --squash` from the same canonical root exit
  0; the same `gh pr merge --delete-branch` command from a worktree-pattern cwd exits 0 (out of scope,
  unchanged — ADR-024's hook covers that surface); the override token bypasses the block end-to-end.

All 38 pre-existing tests in that file continue to pass unchanged. The AST-based
`test_no_crude_command_substring_checks.py` repo-wide gate (dev-env#534/#539, ADR-050 Amendment 11) was
also re-run and passes — the new classifier uses tokenized parsing (`rest.split()` + membership checks
against `_GH_DELETE_BRANCH_FLAGS`), not a crude `"<literal>" in command` substring test.

---

## Amendment 2 (2026-07-05) — resolve a `-C`/`--git-dir`/`--work-tree` redirect target and apply the canonical-root check to it, not just cwd (dev-env#576)

### The gap

The original hook is **cwd-centric**: it blocks a mutating verb only when *cwd itself* resolves to a
canonical (non-worktree) checkout. A command that mutates a *different* canonical checkout via a
`git -C <path>` / `--git-dir=<path>` / `--work-tree=<path>` redirect was let through by **two
independent mechanisms**, both confirmed by reading the deciding code:

1. **Worktree short-circuit.** `main()` ran `if _WORKTREE_RE.search(cwd): sys.exit(0)` as its first
   substantive check, so a worktree cwd exited 0 *before the command was ever parsed*.
2. **`_REDIRECT_RE` segment-skip.** Even from a non-worktree cwd, `classify()` matched `git -C <path>`
   / `git --git-dir=<path>` and `continue`d, deliberately skipping the segment without ever resolving
   the target. (`--work-tree=` was not even in `_REDIRECT_RE`, and `git --work-tree=<path> commit`
   separately misclassified as non-mutating — the verb detector saw the leading flag, not `commit`.)

Both the original module docstring and this ADR's "Both redirect shapes are still an unresolved v1
gap" judgment call documented this as a deliberate v1 deferral, framed as *"extend if it recurs in
practice."*

### The incident (the recurrence)

**[dev-env#576](https://github.com/brownm09/dev-env/issues/576)** (2026-07-05): during engineering-journal
bookkeeping from a win11-init-tools **worktree**, `git -C C:/Users/brown/Git/engineering-journal pull`
ran un-blocked while another concurrent session was actively mutating that same shared canonical
journal checkout (its branch flipped `draft/2026-07-03` → `draft/2026-07-02` between two read-only
checks seconds apart, with a large uncommitted stub/manifest set). No damage — git's own "local
changes would be overwritten" safety aborted the pull — but the guard that exists to prevent exactly
this collision never fired. This is the "recurs in practice" trigger the v1 deferral named. (Same
command shape as **[dev-env#573](https://github.com/brownm09/dev-env/issues/573)**, a *distinct*
harness cwd-tracking bug; this fix incidentally blocks the mutating cross-repo command that triggers
#573's cwd revert.)

### The fix — make the guard target-aware

- **`_parse_git_prefix(tokens)`** replaces `_skip_git_level_flags`: it walks the same git-level options
  (`-c <v>`, `--no-optional-locks`, …) **and** the redirect flags `-C`/`--git-dir`/`--work-tree` (both
  `=` and space forms), returning `(redirect_dirs, remaining_tokens)`. Consuming the redirect flags as
  git-level options simultaneously fixes the `--work-tree=` misclassification (the real verb now lands
  at `tokens[0]`) and captures the target dir. `--git-dir=…/.git` is normalized to its parent (the
  worktree top).
- **`find_mutating_segments()`** replaces `classify()`'s single-match return with an ordered list of
  `{"segment", "redirect_dirs"}` descriptors, staying pure/offline: it captures the redirect dirs by
  string work only. Resolving them to canonical roots (a `git rev-parse` subprocess) is deliberately
  the caller's (`main()`'s) job, so the pure-function test layer never shells out. `classify()` remains
  as a thin compatibility wrapper (first mutating segment string) for the pure tests.
- **`main()`** no longer blanket-exits on a worktree cwd. A worktree cwd with **no** redirecting
  mutating segment is cleared cheaply (the common in-worktree case, still subprocess-free); a worktree
  cwd **with** such a redirect falls through. For each mutating segment: an *ambient* (no-redirect)
  segment is blockable iff cwd is canonical (the original behavior); a *redirect* segment is blockable
  iff a target resolves — via `_blockable_redirect_root()` — to a canonical (non-worktree) root that is
  not carve-out-exempt, **regardless of cwd**. The `ALLOW_CANONICAL_MUTATE=1` override and all fail-open
  paths are unchanged.

### The journal carve-out (`_REDIRECT_TARGET_ALLOWLIST`) — and reconciliation with ADR-082

The documented engineering-journal stub workflow (global `CLAUDE.md` Engineering Journal section +
[ADR-066](066-worktree-session-safety-rules.md)) **automatically** runs
`git -C <journal-canonical> checkout/commit/pull` on every PR open/merge. A naive "resolve the target,
block if canonical" would block that automated path, forcing `ALLOW_CANONICAL_MUTATE=1` onto it —
untenable (it trains reflexive override use and would require a large workflow-doc rewrite). So a
narrow, **temporary** carve-out (`_REDIRECT_TARGET_ALLOWLIST = {"engineering-journal"}`, matched by
resolved-toplevel basename) exempts that one checkout. Consequence, stated plainly: the incident's
*exact* command stays allowed by the carve-out — the general gap closes for every *other* repo (the
actual [dev-env#453](https://github.com/brownm09/dev-env/issues/453) collision surface), and the
journal's real fix is worktree isolation, tracked to **[dev-env#346](https://github.com/brownm09/dev-env/issues/346)**;
removing the carve-out is that issue's job.

**This amendment deliberately revisits a decision ADR-082 recorded as rejected.**
[ADR-082](082-journal-compose-worktree-isolation.md) → *Alternatives rejected* → "Extend ADR-071's
guard to parse into `git -C` targets" rejected the extension on two grounds: (a) `git -C` is
"deliberate, visible authorship" distinct from the silent default-cwd collision the guard catches, and
(b) parsing redirect targets "would also block compose's own legitimate, deliberate cross-repo
operations." Both are addressed rather than ignored:

- **(a)** The #576 incident is new evidence that the "deliberate authorship" distinction is
  *incomplete*: the author deliberately typed `git -C <journal> pull`, but the *collision* with a
  concurrent session mutating the same shared checkout was still silent and unintended. Deliberately
  typing the redirect does not make the shared-checkout mutation safe. That is precisely the "extend if
  it recurs in practice" condition the v1 deferral (and, implicitly, ADR-082's rejection) left open.
- **(b)** The carve-out surgically preserves exactly those legitimate journal cross-repo operations, so
  the concern that motivated ADR-082's rejection does not materialize. ADR-082's own worktree-isolation
  of *compose* is orthogonal and unaffected — it moved compose's git work into a worktree, while the
  *stub* workflow that the carve-out protects still runs `git -C <journal-canonical>` and is what #346
  will eventually migrate.

ADR-082's rejected-alternative entry is updated in the same PR to forward-reference this amendment, so
the two ADRs do not read as contradictory.

### Why an amendment, not a new ADR

Same harm model (silent shared-canonical-checkout collision between two sessions), same severity (hard
block, exit 2), same file, same hook, same override/worktree-scope machinery — only the *scope of what
counts as "the canonical root in question"* is widened from cwd to cwd-or-redirect-target. Mirrors
Amendment 1's "extend an already-shipped hook's coverage" convention rather than re-litigating the
original decision.

### Sync-location update

The four re-spelled locations the module docstring's `NOTE:` names were all updated in this PR (the
*mutating-verb list* itself is unchanged; what changed is the *target-awareness* documented alongside
it):

1. The module docstring in `pre-tool-use-canonical-mutate-guard.py` — logic steps 2/3/6 and the
   coverage note now describe redirect-target resolution and the carve-out (the `cd`-into-canonical
   case remains the sole documented v1 gap).
2. `claude/CLAUDE.md`'s "Never mutate git state directly…" bullet — added the
   `-C`/`--git-dir`/`--work-tree`-into-canonical clause and the #576 cross-reference.
3. This ADR's own "Both redirect shapes are still an unresolved v1 gap" Judgment call — left
   **unedited** for history; this Amendment section is the addition, per this repo's amended-ADR
   convention.
4. `docs/REFERENCE.md`'s ADR-071 Hooks-table trigger cell and the Git Workflow Runbook "Prevention"
   note — updated to reflect the redirect coverage and the narrowed v1 gap.

### Review hardening (dev-env#576/PR#584)

`/review` on this PR (Opus-model correctness/security and reliability/performance/maintainability
subagents, each finding independently verified end-to-end before being accepted) found the first
implementation of the fix above was itself incomplete in three ways, plus two narrower scope-precision
gaps — all fixed in the same PR before merge, since each was small, self-contained, and introduced by
this branch:

1. **Quoted redirect paths with whitespace defeated the block.** `_git_rest_tokens` tokenized with a
   naive `rest.split()` — a redirect value containing a space (e.g. `-C "C:/Program Files/repo"`, a
   common shape on the exact platform this hook targets) shattered into multiple bogus tokens, so the
   captured "target dir" was mangled and the invocation was never even recognized as mutating. Fixed by
   a new `_tokenize()` helper: `shlex.split(rest, posix=True)` with a fallback to the prior plain
   `.split()` on `ValueError` — the fallback is not just defensive, it is *required*, since `rest` is
   only ever a segment's first physical line and a real multi-line heredoc/command-substitution segment
   (e.g. `git commit -m "$(cat <<'EOF' ...)"`) truncates mid-quote right there, which `shlex` correctly
   flags as unbalanced.
2. **Relative redirect targets resolved against the wrong process's cwd.** `_resolve_git_toplevel(d)`
   was called with the raw captured value; for a relative `d` (`git -C ../other-repo`, or `--git-dir=.git`
   after normalization), the `git` subprocess it spawns inherits the *hook script's own* cwd (whatever
   directory happens to launch it), not the Bash command's actual `cwd` from the PreToolUse payload — so
   a relative redirect into a canonical root silently missed the block. Fixed by resolving a non-absolute
   redirect value against the payload `cwd` (`os.path.isabs()` guard + `os.path.join()`) before handing
   it to `_resolve_git_toplevel`; `git rev-parse --show-toplevel` canonicalizes any `..`/`.` segments in
   the joined path itself.
3. **A null byte in a redirect value crashed the hook instead of failing open.** `_resolve_git_toplevel`'s
   `except (FileNotFoundError, subprocess.TimeoutExpired, OSError)` tuple didn't include `ValueError`,
   which `subprocess.run`'s `Popen` raises on an embedded null character. This was safe when the only
   caller passed harness-provided `cwd`; it stopped being safe once this PR routed a second,
   command-string-derived value through the same function — command strings are far less constrained
   than a harness-provided cwd. Fixed by adding `ValueError` to the tuple.
4. **The journal carve-out matched on basename alone.** `_is_allowlisted_root` exempted *any* canonical
   checkout anywhere on disk whose last path segment happened to be named `engineering-journal`, not
   just the one intended shared checkout. Hardened to an exact (separator- and case-normalized) path
   match — consistent with, not a new departure from, this codebase's existing convention of hardcoding
   this exact path elsewhere (the global `CLAUDE.md` Engineering Journal section). The real path is
   overridable via a `CANONICAL_MUTATE_GUARD_JOURNAL_PATH` environment variable solely so the test suite
   can point the carve-out at a disposable temp directory instead of ever touching the developer's real
   engineering-journal checkout.
5. **No memoization across redirect resolutions.** A command with several `&&`-chained mutating segments,
   each carrying several redirect flags, could spawn one `git rev-parse` subprocess per redirect-dir
   *occurrence* rather than per distinct directory — a crafted worst case spawned 15 subprocesses for one
   command. Bounded and adversarial-only (every ordinary Bash call still triggers 0 or 1 spawn, unchanged),
   but cheap to close: a dict-based memo shared across `main()`'s per-segment loop now resolves each
   distinct directory at most once per Bash call.

None of these five change the *shape* of the decision this amendment describes above (target-aware
redirect resolution, cwd-or-target must be canonical to block, the journal carve-out, the fail-open
guarantee) — they correct the implementation to actually deliver it.

### Coverage

`claude/scripts/tests/test_canonical_mutate_guard.py` grows from 48 to 64 tests (58 at initial
implementation, +6 from the review-hardening above), split across the existing two-layer convention:

- **Pure-function layer:** `_parse_git_prefix` capture/verb-exposure across `=`/space forms; the
  `--work-tree`/`--git-dir`/`-C` mutating-classification fix; `_segment_redirect_dirs` first-line-only
  anchoring (a heredoc-body `-C` mention injects no target); the `_is_allowlisted_root` journal
  carve-out (exact-path match, plus a same-basename-wrong-path negative case); `_tokenize`'s quoted-path
  capture and its unbalanced-quote fallback; `_resolve_git_toplevel`'s null-byte fail-open; and the
  repurposed `test_dashC_redirect_captured_and_classified` (the pre-#576 test asserted `classify()`
  returned `None` for `git -C <canonical> checkout` — the exact gap — and is inverted here, justified in
  the PR body under the Test Integrity policy).
- **End-to-end `main()`-via-subprocess layer:** `git -C <canonical>` from a worktree cwd blocked (exit
  2, target root named); `git -C <engineering-journal>` from a worktree cwd allowed (carve-out, via the
  test-only env override); a same-basename repo at a different path correctly NOT exempt; `git -C
  <worktree>` allowed (target is not canonical); `git -C <other canonical>` from a canonical cwd blocked
  (the `_REDIRECT_RE`-backstop case); `git --work-tree=<canonical> commit` blocked (the misclassification
  fix); the override bypassing a redirect block; a quoted, space-bearing `-C` target blocked; and a
  relative `-C` target resolved against the command's own cwd, blocked. Test fixtures embedding a path
  in command TEXT use `Path.as_posix()` (forward slashes) — a raw Windows `str(Path)` would embed
  backslashes that `shlex.split(posix=True)` treats as escape characters outside quotes, which is exactly
  the class of bug item 1 above fixes in the hook itself and would otherwise silently corrupt the test
  fixtures the same way. The `test_no_crude_command_substring_checks.py` AST gate passes — the new
  parsing is tokenized (`_parse_git_prefix`/`_tokenize`), not a substring test.

---

## Amendment 3 (2026-07-14) — confirm worktree-cwd liveness before trusting the shape-only exemption (dev-env#749)

### The gap

`main()`'s `cwd_is_worktree = bool(_WORKTREE_RE.search(cwd))` trusted the *shape* of `cwd` alone — a
path matching `.../.claude/worktrees/<name>` — with no confirmation that the directory is an actual,
live, registered git worktree. When true, the ambient-mutation short-circuit
(`if cwd_is_worktree and not any(redirect_dirs): sys.exit(0)`) and the per-match loop's `elif
cwd_is_worktree: continue` both exited without ever asking git to resolve `cwd`.

An **orphaned** worktree directory — its `.git` link file missing or broken, e.g. left behind after an
incomplete `git worktree add`/`remove` — still textually matches the pattern. When git resolves such a
directory (`git rev-parse --show-toplevel`), it walks up the filesystem tree looking for a `.git` and
lands on the CANONICAL repo instead, since a worktree's real location (`<canonical>/.claude/worktrees/
<name>`) is nested inside the canonical's own tree. Live-confirmed on
[dev-env#630](https://github.com/brownm09/dev-env/issues/630) (a comment on that issue, not a reopen —
its own root-cause conclusion still holds): an orphaned worktree directory with no `.git` resolved `git
rev-parse --show-toplevel` straight to the canonical checkout, giving that session fully unguarded
ambient mutate access to it — the exact dev-env#453 collision this hook exists to prevent, entirely
undetected because the shape-only check exited before git was ever consulted.

`_WORKTREE_RE` has a second use site, in `_blockable_redirect_root()` (checking a `-C`/`--git-dir`/
`--work-tree` redirect target). That site is **not** buggy: it always resolves the target via
`_resolve_git_toplevel()` first, and only checks the pattern against the git-RESOLVED result — an
orphaned target is already "unmasked" to its real canonical root by the resolution step itself, before
the pattern check ever runs. No change needed there.

The sibling hook `pre-tool-use-worktree-path-check.py` (ADR-024) hit and fixed the identical bug shape
in its own cwd-facing use site five weeks earlier
([dev-env#328](https://github.com/brownm09/dev-env/issues/328), ADR-024's 2026-06-06 addendum) with a
proven `_worktree_is_live()` two-signal liveness check. This amendment ports that pattern into this
hook's own cwd-facing use site.

### The fix

Three new pieces, adapted from `pre-tool-use-worktree-path-check.py`'s own `_worktree_is_live()`/
`_normalize()` — copied rather than imported, per this codebase's convention of tolerating duplication
through two consumers before extracting a shared module (see `_worktree_topology.py`'s own docstring
and ADR-093's Maintainability section for the precedent of this convention; this is a *different*
duplicated bundle than the git-redirect-parsing helpers ADR-105 discusses reusing — do not conflate the
two):

- **`_WORKTREE_ROOT_RE`** — an anchored capture variant of `_WORKTREE_RE`, used only to extract the
  worktree-root PREFIX of a raw cwd. Kept separate from `_WORKTREE_RE` (whose other use site needs its
  unanchored `.search()` form against an already-resolved root, and is not buggy — see above).
- **`_worktree_root_from_cwd(cwd)`** — cheap, pure string extraction, no subprocess.
- **`_is_live_worktree(worktree_root, cwd, *, path_exists=..., git_toplevel=...)`** — the two-signal
  liveness check: (1) the `.git` link file must exist at `worktree_root` (catches the common orphan
  case, no subprocess); (2) git's resolved toplevel for `cwd` must equal `worktree_root` (catches the
  subtler orphan mode where the `.git` link file itself is still present but its target inside
  `<canonical>/.git/worktrees/<name>` was independently pruned away). A git-resolution failure (`None`)
  is treated as live — a transient git failure must not widen this hook's block surface. The injectable
  `path_exists=`/`git_toplevel=` keywords mirror the sibling's identical seam, for the same reason:
  deterministic pure-function test coverage without real subprocess/filesystem calls. Reuses this
  file's own existing `_resolve_git_toplevel` as the default `git_toplevel=` — it already has a more
  defensive except-tuple (`ValueError` for null-byte paths, dev-env#576/PR#584) than the sibling's copy.

Unlike the sibling hook (which BLOCKS on a non-live worktree, since any write there risks landing on
the wrong tree), a non-live result here does not itself block anything — it just disables the
shape-only exemption in `main()`. `cwd` then falls through to this hook's own normal canonical-root
resolution, exactly as an ordinary non-worktree cwd would: if the orphaned directory's git-resolved
toplevel is a real canonical root, the existing block logic correctly blocks it; if git can't resolve
it at all, the file's existing fail-open guarantee applies unchanged.

`main()` is restructured so the (now possibly subprocess-spawning) liveness check is deferred until
after `matches` is confirmed non-empty, and the override check (`_has_override`) is checked *before*
the liveness confirmation — preserving the module docstring's "no subprocess spawn unless a mutating
segment is actually found" contract now that liveness confirmation can itself spawn one. This reordering
is a pure performance win with no behavior change: `_has_override` and `cwd_is_worktree` are independent
of each other and both lead to the identical exit-0 outcome when true, so their relative check order
cannot affect the result for any input — only whether a wasted subprocess call happens before an
override short-circuits.

### Why this is an amendment, not a new ADR

Same harm model (silent shared-canonical-checkout collision, dev-env#453), same file, same hook, same
override/worktree-scope machinery, same severity (hard block, exit 2) — only a previously-unrecognized
way for `cwd` to *look* like a worktree without *being* a live one. Mirrors Amendment 1 (an
unrecognized command surface reaching the same harm through a different CLI binary) and Amendment 2 (an
unresolved redirect target) in framing: this closes a gap that let the *original* harm through, it does
not introduce a new one. A genuinely live worktree still gets zero-friction treatment (proven by the new
`test_main_allows_ambient_mutating_command_from_live_worktree` end-to-end test); every previously
fail-open cwd shape stays fail-open (proven by re-running all 9 pre-existing worktree-cwd tests
unchanged — see Coverage below).

### Sync-location update

The four re-spelled locations this hook's module docstring names (see the `NOTE:` comment inside
`is_mutating_segment()`) describe the *mutating-verb list*, which is unchanged by this amendment — no
update needed there. This amendment instead touches the docstring's own worktree-detection description
in two places, plus the standard external sync locations:

1. The module docstring in `pre-tool-use-canonical-mutate-guard.py` — logic step 2's prose and the
   "Coverage note" paragraph both now describe the liveness confirmation and cite dev-env#749.
2. `claude/CLAUDE.md`'s "Never mutate git state directly…" bullet — its existing wording already implied
   a *real* worktree; left as-is (precision touch only, not a contract change, so not worth the diff
   noise).
3. This ADR's own Decision/Judgment-calls text and Amendments 1–2 — left **unedited** for history; this
   Amendment 3 section is the addition, per this repo's established amended-ADR convention.
4. `docs/REFERENCE.md` — the Hooks table row for `pre-tool-use-canonical-mutate-guard.py`, and the
   separate "Prevention" paragraph in the Git Workflow Runbook section (which previously framed the
   `cd`-into-canonical case as the hook's "sole remaining documented v1 gap" — reworded, since this
   amendment closes a different-axis gap, not that one, and the `cd`-into-canonical gap remains
   separately true).
5. `docs/adr/INDEX.md` row 071 — `Date` cell appended with this amendment's date; tag `orphaned-worktree`
   added (the same tag ADR-024's own INDEX row already uses for its structurally identical addendum).

### Review hardening (dev-env#749/PR#757)

`/review` on this PR (two Opus-model subagents, correctness/security and reliability/performance/
maintainability, run independently) found the initial implementation above was incomplete in two ways,
both fixed in the same PR before merge:

1. **Wasted liveness-check subprocess on the all-redirect path.** `cwd_is_worktree` was computed
   unconditionally whenever `cwd_worktree_root` was non-None, but its value is only ever consulted in
   the per-match loop's `elif cwd_is_worktree` branch — unreachable for any match carrying
   `redirect_dirs`. A command whose every mutating segment is a redirect (the common
   `git -C <journal-canonical> pull` shape the Stub file workflow runs on nearly every PR open/merge)
   spawned a wasted `git rev-parse` for a `cwd_is_worktree` value the loop never reads. Fixed by gating
   the computation on `any(not m["redirect_dirs"] for m in matches)` — confirmed behavior-preserving:
   when every match is a redirect, `cwd_is_worktree` was never consulted before this fix either, so
   forcing it to `False` (via the short-circuited `any(...)`) changes no outcome, only whether the
   subprocess runs.
2. **The ambient branch's canonical-root invariant was weakened by this amendment.** Before this
   amendment, `cwd_is_worktree == False` could only mean "cwd never looked worktree-shaped at all," so
   the ambient branch's `block_root = cwd_root` was safe under the stated invariant "any resolved
   toplevel IS canonical by construction." This amendment breaks that guarantee in one respect: `cwd`
   can now be worktree-*shaped* yet still reach the ambient branch, if `_is_live_worktree()` returns
   `False` for a cwd that is, in fact, a genuinely live worktree (e.g. a resolved-toplevel vs.
   extracted-prefix mismatch from a junction, symlink, or short-path component — not reproduced in this
   codebase's own layout, but not provably impossible on every filesystem). Left unguarded, that gap
   would let the ambient branch block a legitimate in-worktree mutation against the worktree's own
   resolved root — a false-positive over-block that never existed pre-amendment, and a contradiction of
   this amendment's own "every previously fail-open cwd shape stays fail-open" framing above. Fixed by
   `_blockable_ambient_root()`, a direct mirror of `_blockable_redirect_root()`'s existing
   `not _WORKTREE_RE.search(root)` guard: a resolved `cwd_root` that is itself worktree-shaped is never
   treated as blockable. A no-op for the actual bug this amendment fixes — an orphan's resolved root is
   the canonical repo, never worktree-shaped — so the fix for dev-env#749 itself is unaffected; this
   only closes a latent, not-currently-reachable gap the fix's own restructuring introduced.

A third finding (the `_is_live_worktree` docstring overclaiming that signal 2 catches a pruned-gitdir
orphan mode, when in that state git actually errors and `git_toplevel` returns `None`, which signal 2
treats as live — harmless in practice, since the same `None` also leaves the ambient branch nothing
blockable, so every path still converges on fail-open) was fixed by correcting the docstring rather than
the logic, since the logic's fail-open behavior was already correct.

Two further findings were surfaced and deliberately **not** acted on in this PR: (a) a duplicated
worktree-path regex fragment between `_WORKTREE_RE` and `_WORKTREE_ROOT_RE`, fixed inline via a shared
`_WORKTREE_PATH_FRAGMENT` constant (a same-file, zero-risk factor, unlike the deliberate cross-file
duplication convention discussed above); (b) `_resolve_git_toplevel(cwd)` running twice for the same
cwd in the narrow "worktree-shaped, `.git` present, but not live" sub-case (once inside
`_is_live_worktree`'s signal 2, once again in the ambient branch) — filed as
[dev-env#758](https://github.com/brownm09/dev-env/issues/758) rather than fixed inline, since a clean
fix requires either threading the resolved toplevel out of `_is_live_worktree`'s bool-only return (a
signature change that would diverge it from the sibling hook's identical copy) or seeding
`toplevel_cache` with a cwd entry (a small scope widening of a cache that today only memoizes redirect
targets) — both judged to warrant their own focused review rather than folding into an already-large
review-response commit.

### Coverage

`claude/scripts/tests/test_canonical_mutate_guard.py` grows from 64 to 70 tests (+6: the 5 described
below, plus one review-hardening addition), split across the existing two-layer convention:

- **Pure-function layer:** `test_worktree_root_from_cwd_matches_and_extracts` (bare worktree root, a
  nested-subdirectory cwd, a mixed-separator/uppercase variant, and two non-worktree `None` cases);
  `test_is_live_worktree_decision_table` (mirrors `test_worktree_path_check.py`'s identical table:
  live; `.git` missing; git resolves to canonical; git resolves to an unrelated path; git exec fails →
  treat as live; toplevel differs only by case/separator → still live); `test_is_live_worktree_short_
  circuits_before_git` (a spy on `git_toplevel` proves zero calls when the `.git` link is already
  missing); `test_blockable_ambient_root_guards_against_worktree_shaped_resolution` (review hardening
  #2 above — `None` stays `None`, a canonical root passes through unchanged, a worktree-shaped resolved
  root is never treated as blockable).
- **End-to-end `main()`-via-subprocess layer:** `test_main_allows_ambient_mutating_command_from_live_
  worktree` — a REAL, `git worktree add`-registered worktree (not just a worktree-shaped directory; no
  existing test in this file exercised a genuine live worktree before this amendment) still gets
  zero-friction treatment; `test_main_blocks_orphaned_worktree_shaped_cwd_nested_in_canonical` —
  reproduces the dev-env#630 signature exactly (an orphaned worktree-shaped directory nested inside a
  real canonical repo, no `.git` of its own, real git naturally walks up to the canonical's `.git`, no
  mocking needed) and confirms the mutating command is now blocked with the canonical root named in the
  reason. Both new e2e tests were confirmed to actually exercise the fix (the orphan test fails red
  against the pre-amendment code; the live-worktree test passes both before and after, correctly proving
  a no-regression property rather than a bug-reproduction property, since the legitimate live-worktree
  path was never broken).

All 9 pre-existing worktree-cwd tests were traced and re-verified to pass unchanged, via three distinct
mechanisms rather than by accident: 2 tests use a bare non-git directory, which is now correctly found
"not live" and falls through to the existing fail-open path (same exit code, different internal route);
6 tests carry a `-C`/`--git-dir`/`--work-tree` redirect, whose control flow never depended on
`cwd_is_worktree`'s value in the first place; 1 test relies on the override token, which now
short-circuits before the liveness check even runs. The full suite (`py -3
claude/scripts/run-hook-tests.py`) passes unchanged elsewhere.

---

## Amendment 4 (2026-07-14) — extend coverage to the PowerShell tool (dev-env#620)

### The gap

This hook's own `main()` — like 10 of its 11 PreToolUse sibling hooks — hard-gated on
`data.get("tool_name") != "Bash"`, and `claude/settings.json` wired all 12 PreToolUse safety hooks
(this one included) under a `"matcher": "Bash"` array only, with **no equivalent registration for
the `"PowerShell"` tool anywhere in the file** (dev-env#620, filed after the #617 detached-HEAD
investigation surfaced it as a freestanding structural gap). PowerShell is not a misuse case in this
environment — it is a fully sanctioned, parallel way to run git/gh commands (the PowerShell tool's
own description: *"for terminal operations via PowerShell: git, npm, docker, and PS cmdlets"*; the
global CLAUDE.md environment section lists it as the primary shell). Net effect: `git checkout main`
(or any other mutating command this hook blocks for Bash) run via the PowerShell tool against a
canonical checkout **completely bypassed this guard, silently** — not a corner case, but the
identical dev-env#453 collision this ADR exists to prevent, reached through a different tool
invocation rather than a different CLI binary (Amendment 1's shape) or an unresolved redirect target
(Amendment 2's shape).

Verification (per #620's own recommendation) went one level deeper than "is the matcher wired":
mirroring the settings.json block alone would have been a **silent no-op**, since this hook's `!=
"Bash"` check would still fail-open on a real `tool_name: "PowerShell"` payload. Two further,
narrower gaps surfaced from reading `_hookio.py`'s shared `split_top_level`/`_opaque_spans` engine
(which this hook's `find_mutating_segments()` depends on) against real PowerShell syntax rather than
assuming a bash-oriented parser generalizes for free:

1. **Here-strings.** A PowerShell here-string (`@'...'@` literal, `@"..."@` expandable) is the
   functional equivalent of a bash heredoc but uses a structurally unrelated opener/closer. Without
   recognizing it, the engine's existing POSIX single/double-quote tracking still fired on the bare
   `'`/`"` inside the `@'`/`@"` opener, closing prematurely at the first embedded quote character in
   the body — traced by hand (and pinned as a regression test) to a case where this **dropped a real
   trailing command entirely** as an "unterminated quote" tail, exactly the silent-bypass direction
   that matters here.
2. **The brace-conditional idiom.** PowerShell 5.1 has no `&&`/`||` (confirmed parser errors in this
   environment — the PowerShell tool's own description says so), so its documented "run B only if A
   succeeds" idiom is `A; if ($?) { B }`. `split_top_level` had no concept of an unquoted `{` as a
   statement boundary, and every caller in this hook family (this one included) matches via
   `.match()` anchored at a segment's *start* — so `B` nested inside `{ }` was invisible to
   `is_mutating_segment()`/`is_mutating_gh_segment()` even though nothing else about the command was
   unusual. The identical bash brace-group idiom (`{ cmd; }`) had the same gap.

### The fix

- **`claude/settings.json`** — a new `"matcher": "PowerShell"` array under `PreToolUse`, mirroring
  the `"Bash"` array's 12 scripts (this hook included) and their timeouts exactly.
- **This hook's `main()`** — `data.get("tool_name") not in ("Bash", "PowerShell")`, replacing the
  `!= "Bash"` check. Applied identically (each file inlines the same tuple literal at its own check
  site — no shared cross-file constant, kept per-file since three of the ten sibling files don't
  otherwise import anything that would justify a new shared dependency; an initial version of this PR
  inconsistently gave two of the eleven files a single-use local named constant instead, caught and
  reverted to the uniform inline form during `/review`, see Review hardening below) to the other 10
  tool_name-gated PreToolUse hooks: `pre-commit-branch-check.py`,
  `pre-pr-create-check.py`, `pre-merge-message-check.py`, `pre-merge-branch-check.py`,
  `pre-merge-findings-gate.py`, `pre-auto-merge-checkpoint-gate.py`, `pre-merge-numbering-check.py`,
  `pre-tool-use-journal-draft-worktree-guard.py`, `pre-tool-use-journal-compose-force-guard.py`, and
  `pre-bash-drift-check.py`. `disk-space-check.py` needed no change — it already ignores `tool_name`
  entirely.
- **`_hookio.py`** — a new `_find_herestring_end()` (mirrors `_find_heredoc_end()`) recognizes
  `@'...'@`/`@"..."@` as an opaque span in both `split_top_level`'s and `_opaque_spans`'s `top` and
  `subshell` states; an unquoted `{` is added as an unconditional split trigger in `split_top_level`'s
  `top` state only (never inside a subshell, matching how every other separator is already scoped
  there) — closing the brace-conditional gap for every hook that routes through `scan_top_level`, not
  just this one. Deliberately **not** special-cased for a PowerShell `@{...}` hashtable-literal/splat
  token (over-segmentation is the accepted benign direction here, per this same file's existing
  `mask_quoted_spans` docstring reasoning) — see dev-env#761 for what this change does not attempt.
- **Two hooks with their own local, non-`scan_top_level` regex** (`pre-commit-branch-check.py`'s
  `_GIT_COMMIT_RE`, `pre-pr-create-check.py`'s `_GH_PR_CREATE_RE`) needed a parallel, independent fix:
  `{` added to each one's own anchor alternation, since neither routes through the shared engine.
- **New regression test**: `test_settings_hook_wiring.py`'s
  `test_pretooluse_bash_and_powershell_matchers_are_mirrored` asserts the two matcher arrays wire the
  identical script set — nothing before this amendment would have caught a future hook added to one
  matcher and forgotten on the other.
- **Documented, not fixed, in this amendment**: `_CD_RE`'s literal-`cd`-only anchoring (here and in
  `pre-tool-use-journal-draft-worktree-guard.py`) does not recognize PowerShell's `Set-Location`/`sl`
  — see the updated "Coverage note" above, which now states this explicitly extends (does not newly
  create) the already-accepted bare-`cd`-into-canonical-root v1 gap. `Set-Location`/`sl` recognition,
  the `shlex.split(posix=True)` vs. PowerShell-quoting mismatch in three files' `_tokenize()`, a
  PowerShell-native override-token syntax, and the equally Bash-only **PostToolUse** hook family are
  tracked in [dev-env#761](https://github.com/brownm09/dev-env/issues/761) rather than folded into
  this already-large amendment.

### Why this is an amendment, not a new ADR

Same harm model this ADR exists to prevent (silent shared-canonical-checkout collision, dev-env#453),
same file, same hook, same override/worktree-scope machinery, same severity (hard block, exit 2) —
only a previously-unrecognized *tool* surface (PowerShell, not Bash) reaching that already-decided
harm model, exactly mirroring Amendment 1's framing for a previously-unrecognized *command* surface
(`gh`, not `git`) and Amendment 3's framing for a previously-unrecognized *cwd-shape* surface (an
orphaned worktree). This amendment is filed against ADR-071 specifically because it is this hook's
own dedicated ADR and this hook is one of the twelve directly affected; the identical `tool_name` fix
and settings.json mirror applied to the other ten sibling PreToolUse hooks, and the shared
`_hookio.py` parser extension, are cross-referenced here rather than each carrying their own ADR,
since none of them individually meets the ADR-warrant bar (a settings.json wiring change plus a
one-line conditional widening, repeated) — this hook's is the one file in the affected set that
already has a dedicated ADR whose own stated scope this change directly widens.

### Sync-location update

1. The module docstring in `pre-tool-use-canonical-mutate-guard.py` — logic step 1 and the
   "Explicitly NOT blocked" / "Still deferred (v1)" paragraphs now describe PowerShell coverage and
   the `Set-Location` extension of the existing `cd` gap.
2. `claude/CLAUDE.md`'s "Never mutate git state directly…" bullet — updated in the same PR to
   describe the hook as `PreToolUse(Bash/PowerShell)` rather than `PreToolUse(Bash)`.
3. This ADR's own Decision-section text and Amendments 1–3 — left **unedited** for history; this
   Amendment 4 section is the addition, per this repo's established amended-ADR convention.
4. `docs/REFERENCE.md`'s ADR-071 Hooks-table pointer — updated in the same PR if it made the same
   Bash-exclusive claim.
5. `docs/adr/INDEX.md` row 071 — `Date` cell appended with this amendment's date; `powershell` tag
   added. (The header `Date`/`Tags` lines at the top of this file were also brought in sync with
   INDEX.md's already-current state as of this same edit — they had drifted to show only the
   2026-07-04 amendment and were missing the `redirect-target`/`orphaned-worktree` tags Amendments 2
   and 3 had already added to INDEX.md but never back-ported into this file's own header.)

### Review hardening (dev-env#762 review)

`/review` on this PR (two Opus-model subagents, correctness/security and reliability/performance/
maintainability, run independently against the diff) found the initial implementation above was
incomplete in four ways — the first two are genuine, confirmed **fail-open regressions on this
security-critical guard**, independently surfaced by both subagents and verified by direct execution
(not just read) before being accepted. All four fixed in the same PR before merge:

1. **Here-string false-trigger swallowed a real trailing command.** The initial `_find_herestring_end`
   trigger fired on ANY `@'`/`@"` regardless of what followed, reasoning (in its own docstring) that
   over-triggering only risks "over-masking... never under-masking a real one." That reasoning holds
   for `mask_quoted_spans` (over-masking there only blanks a flag value) but is **inverted** for
   `split_top_level`: over-triggering means *more* text is swallowed into one opaque "here-string"
   span, hiding whatever real command follows it on the same line. Confirmed live:
   `echo a@'b' ; git checkout -b evil` and `echo x@"y" && git reset --hard HEAD` — both ordinary bash,
   nothing PowerShell-specific — produced a single unsplit segment, silently hiding the mutating
   command from every classifier in this hook family. Fixed by `_is_herestring_opener()`: the opener
   is now only recognized when actually followed (mod only spaces/tabs) by a line break, matching real
   PowerShell's own here-string grammar (the opener must be the last thing on its line). Ordinary
   same-line bash text no longer matches at all, falling through to normal quote handling instead.
2. **The `{`-split newly exposed a pre-existing, order-insensitive `cd`-escape bug.**
   `find_mutating_segments()`'s cd-scan checked ALL segments for a `cd` match upfront and returned `[]`
   for the WHOLE command the instant ANY segment matched, regardless of position — so a mutating
   segment *before* a later, unrelated `cd` was incorrectly cleared too. This exact order-insensitivity
   already existed for a plain semicolon chain (`git checkout main; cd C:/repo`) even before this PR,
   but was unreachable from the PowerShell brace-group idiom until this PR's own `{`-split addition
   made a braced `cd` (`if ($?) { cd C:/repo }`) newly decompose into its own cd-shaped segment.
   Confirmed live: `git checkout main; if ($?) { cd C:/repo }` — the exact idiom this PR adds support
   for — flipped from blocked to allowed. Fixed by making the escape order-sensitive (`break` on the
   first `cd`-matching segment instead of an upfront any-match check): a mutating segment before the
   first `cd` is still evaluated against the known, original cwd; only segments from the `cd` onward
   are excluded. This also closes the identical, already-existing semicolon-chain gap — the same fix,
   not a separate one. The sibling hook `pre-tool-use-journal-draft-worktree-guard.py`'s
   `find_checkout_candidates()` had the byte-identical bug shape (via its own `_cd_takes_command_out_of_scope`
   helper, now removed and inlined order-sensitively) and received the same fix.
3. **This amendment's own Coverage section mischaracterized a blocking gate as advisory.** The original
   text justified skipping PowerShell test coverage for `pre-merge-message-check.py` by lumping it in
   with two genuinely-advisory siblings under "all three are pure advisories, never a blocking gate" —
   factually wrong for this hook, whose own docstring states `Exit 2 — block the merge`. It was, in
   fact, the *only* blocking gate in the family left without PowerShell coverage. Fixed by adding a
   `MERGE_QUEUE_FILE_PATH` env-var test seam (mirroring the identical pattern already used by
   `pre-tool-use-journal-draft-worktree-guard.py`/`pre-tool-use-canonical-mutate-guard.py` for their own
   repo-path overrides) and a genuine subprocess-driven end-to-end test proving the block fires
   identically for `tool_name=Bash` and `tool_name=PowerShell` — rather than just correcting the prose
   to admit the gap.
4. **Two of the two `{`-anchor/here-string-masking test fixtures didn't actually discriminate.**
   `test_mask_quoted_spans_herestring_literal_masked`/`_expandable_masked` used a here-string body with
   no embedded quote character, which the PRE-fix (naive) parser also masked correctly by coincidence —
   so neither test exercised the actual fix. Fixed by adding a stray embedded quote to each body
   (mirroring the already-correct load-bearing `split_top_level`/`scan_top_level` here-string tests),
   confirmed by hand to fail against the pre-fix parser on both assertions.

A fifth, lower-severity finding (two of the eleven `tool_name`-gated hooks defined a
`_SANCTIONED_TOOL_NAMES` local constant used exactly once, while the other nine inlined the tuple
directly — an arbitrary inconsistency introduced within this same PR, not a functional bug) was fixed
by removing both local constants so all eleven sites use the identical inline form.

### Coverage

- **`test_hookio.py`** gains 12 new tests for the shared parser extension (11 originally, +1 from
  review hardening item 1 above): the PowerShell conditional-brace idiom and the bash brace-group
  equivalent are now detected via `scan_top_level`; an unquoted `{` inside a quoted string is confirmed
  NOT a split trigger; `{`-splitting still applies with `split_pipe=True` (this hook's own mode); both
  here-string forms (literal/expandable), rewritten to syntactically valid multi-line form during
  review hardening, with an embedded stray quote no longer hide a real trailing command (the
  load-bearing regression pins, traced by hand against the pre-fix parser to confirm each would have
  failed); a here-string with no closer runs to end-of-string like a heredoc; a same-line `@'`/`@"` NOT
  followed by a line break is confirmed NOT a real opener (review hardening item 1's own regression
  proof); `mask_quoted_spans` masks both here-string forms, now with a discriminating embedded-quote
  body (review hardening item 4); and the existing `mask_quoted_spans`/`split_top_level`
  cross-consistency fixture list gains a here-string case. All pre-existing tests in this file pass
  unchanged (91 -> 103).
- **`test_canonical_mutate_guard.py`** gains three new end-to-end/pure tests (one originally, +2 from
  review hardening item 2): a mutating command with `tool_name: "PowerShell"` is blocked (exit 2)
  identically to `tool_name: "Bash"`, while the existing `test_main_noop_on_non_bash_tool` (a genuinely
  unrelated tool, `"Write"`) continues to no-op unchanged; a mutating segment before a later,
  brace-wrapped `cd` (both the pure `classify()` form and an end-to-end subprocess form) is still
  correctly blocked, alongside the plain-semicolon equivalent (70 -> 73).
- **`test_journal_draft_worktree_guard.py`** gains its own PowerShell e2e test plus a
  before-a-later-cd regression test mirroring the sibling hook's fix (25 -> 27).
  **`test_pre_merge_numbering_check.py`** (via a refactored shared `_run_collision_test(tool_name)`
  helper so the expensive real-git-repo collision scenario isn't duplicated verbatim),
  **`test_pre_tool_use_journal_compose_force_guard.py`**, and the two shell-driven suites
  **`test-auto-merge-checkpoint-gate.sh`** / **`test-merge-findings-gate.sh`** each gain an equivalent
  end-to-end `tool_name=PowerShell` case proving their own hook's real blocking path (not just a no-op)
  fires identically for both tool names.
- **`test_pre_commit_branch_check.py`** and **`test_pre_pr_create_check.py`** each gain two pure-function
  tests confirming their own local `{`-anchor regex now detects both the PowerShell conditional-brace
  idiom and the bash brace-group equivalent.
- **`test_settings_hook_wiring.py`** gains `test_pretooluse_bash_and_powershell_matchers_are_mirrored`
  (see The fix, above).
- **`test_pre_merge_message_check.py`** gains a `MERGE_QUEUE_FILE_PATH`-seamed end-to-end layer (review
  hardening item 3): four new subprocess-driven tests proving the genuine exit-2 block fires for both
  `tool_name=Bash` and `tool_name=PowerShell`, allows when the queue is empty, and still no-ops for an
  unrelated tool — this hook is a real blocking gate, not an advisory, so it needed the same proof the
  other blocking gates already have.
- Two PreToolUse hooks (`pre-merge-branch-check.py`, `pre-bash-drift-check.py`) received the identical
  `tool_name` fix but no new test: both have an established, deliberate "pure-helper convention,
  `main()`'s stdin plumbing not covered" scope documented in their own test files' docstrings, predating
  this amendment, and both are genuinely pure advisories (exit 0 always), never a blocking gate — unlike
  `pre-merge-message-check.py` above, which review hardening item 3 corrected.
- Full suite (`py -3 claude/scripts/run-hook-tests.py`): 67 files passed, 2 skipped (both pre-existing,
  documented runner/environment skips unrelated to this change), 0 failed.

---

## Amendment 5 (2026-07-14) — recognize the sibling-directory worktree convention, `<repo>-worktrees/<name>` (dev-env#760)

### The gap

`_WORKTREE_PATH_FRAGMENT` (and therefore both `_WORKTREE_RE` and `_WORKTREE_ROOT_RE`, which share it)
matched only the nested `.claude/worktrees/<name>` shape — the `EnterWorktree` convention. This
environment also uses a second, sibling-directory convention reached via manual `git worktree add`
(never `EnterWorktree`, which cannot target a different repo than the session's primary one): a
directory named `<repo>-worktrees/` next to the canonical checkout, holding named worktrees as its own
subdirectories — e.g. `dev-env-worktrees/adr-096-correction`, confirmed live via `git worktree list`
alongside `dev-env-worktrees/fix-758-double-resolve`.

A genuine, registered worktree at this second shape was invisible to `_worktree_root_from_cwd()` (no
match at all), so `cwd_worktree_root` came back `None` and the liveness confirmation added by Amendment
3 was never even attempted — `cwd` fell straight through to ordinary canonical-root resolution, and
`git -C <cwd> rev-parse --show-toplevel` correctly resolves a live worktree to *itself*, which the hook
then (correctly, given the information it had) treated as a positively-identified canonical root and
blocked. Found while working dev-env#758 in a manually-created worktree at exactly this path shape
(`dev-env-worktrees/fix-758-double-resolve`); worked around at the time via the documented
`ALLOW_CANONICAL_MUTATE=1` override rather than the hook actually recognizing the worktree, since a
genuine worktree should never need that override at all.

Distinct from Amendment 3 (dev-env#749): that fix taught the hook not to *trust* a worktree-shaped path
without confirming liveness. This gap is the inverse — a path that IS live and genuinely registered, but
never reaches the shape check in the first place because it doesn't match the one shape the regex knew
about.

### The fix

`_WORKTREE_PATH_FRAGMENT` becomes an alternation: `.claude/worktrees` (nested) OR
`[^/\\]+-worktrees` (sibling-directory, requiring at least one character before the `-worktrees`
marker so a bare, unprefixed `-worktrees` directory doesn't match). Both `_WORKTREE_RE`'s unanchored
`.search()` use (recognizing an already-resolved root as worktree-shaped, in `_blockable_redirect_root`/
`_blockable_ambient_root`) and `_WORKTREE_ROOT_RE`'s anchored capture (extracting the worktree-root
PREFIX for the liveness check) needed no further changes beyond the shared fragment — both regexes
already treat the fragment as an opaque "is this a worktree segment" unit.

No liveness-check logic changed. `_is_live_worktree()` takes whatever `worktree_root` string it's given
and confirms it two ways (a `.git` link file at that path, and `git`'s resolved toplevel for `cwd`
equaling it) — neither check has any opinion on the path's shape, nested or sibling. The bug was purely
in *recognizing* the second shape well enough to hand it to the (already shape-agnostic) liveness check
at all.

A bare `<repo>-<suffix>` sibling with no `-worktrees` marker (e.g. `dev-env-188`, also visible in the
same `git worktree list` output) remains unmatched, deliberately: unlike `-worktrees/<name>`, that shape
has no unambiguous marker segment — "is `-188` a worktree suffix, or a genuinely different repo?" isn't
answerable from the path string alone. This mirrors `_worktree_canon.py`'s own pre-existing, tested
contract for the identical shape (`test_sibling_worktree_not_matched_by_regex`, which this PR leaves
passing unchanged) — the two files' regexes now agree on exactly what they do and don't cover.

### An asymmetry this fix surfaces, not introduces

An orphaned (no `.git`) directory shaped like the NESTED convention sits inside the canonical repo's own
tree by construction, so git's upward walk resolves it TO the canonical root — Amendment 3's core fix.
An orphaned directory shaped like the SIBLING-DIRECTORY convention is never nested inside any repo's
tree at all, so there is nothing for git to walk up to: `git rev-parse --show-toplevel` fails outright
and the hook's pre-existing fail-open contract applies (same as any other unresolvable path), rather
than resolving to a blockable canonical root. Both outcomes are correct under the hook's "block only a
positively-identified canonical root" philosophy — the sibling-directory shape structurally cannot
reproduce the nested shape's orphan-resolves-to-canonical mechanic. Pinned by
`test_main_failsopen_on_orphaned_sibling_directory_cwd_not_nested_in_any_repo` so it isn't later mistaken
for a regression.

### Why this is an amendment, not a new ADR

Same harm model (dev-env#453), same file, same hook, same override/redirect/liveness machinery — only a
previously-unrecognized *shape* for a worktree cwd, exactly analogous to Amendment 1 (an unrecognized
command surface) and Amendment 2 (an unresolved redirect target): each closes a gap that let the
*original* harm through via a previously-blind spot, none change the harm model itself. A genuinely live
worktree at the new shape now gets the same zero-friction treatment the nested shape already had
(`test_main_allows_ambient_mutating_command_from_live_sibling_directory_worktree`); every previously
fail-open or blocked shape stays exactly as it was (the full 72-test pre-amendment suite re-run
unchanged, now 76 with this amendment's 4 additions).

### Sync-location update

This amendment touches only the worktree-shape *recognition* the module docstring and `_WORKTREE_RE`/
`_WORKTREE_ROOT_RE`/`_WORKTREE_PATH_FRAGMENT` comments describe — the mutating-verb list the module
docstring's `NOTE:` warns about is unrelated and unchanged, so none of that note's four sync locations
need updating.

1. The module docstring in `pre-tool-use-canonical-mutate-guard.py` — logic step 2's prose and the
   "worktree-shaped cwd is now confirmed LIVE" paragraph both now name both conventions.
2. `_worktree_canon.py` and `pre-tool-use-worktree-path-check.py` — companion fixes in the same PR
   (identical gap, near-identical regex, per dev-env#760's own framing); see those files' own updated
   docstrings/comments.
3. `claude/CLAUDE.md`'s "Never mutate git state directly…" bullet — not updated; it already describes
   the harm model and remedies at a level of abstraction that doesn't name the worktree-path regex's
   shape, so nothing there was inaccurate.
4. This ADR's own Decision/Judgment-calls text and Amendments 1–3 — left **unedited** for history; this
   Amendment 5 section is the addition, per this repo's established amended-ADR convention. Numbered 5,
   not 4: PR #762 (dev-env#620, PowerShell `PreToolUse` matcher coverage — an unrelated fix) independently
   added its own "Amendment 4" to this same file, concurrently, from the same `origin/main` base. Whichever
   of the two PRs merges first claims Amendment 4; this one was renumbered ahead of merge to avoid landing
   a duplicate heading.
5. `docs/REFERENCE.md` — the Hooks-table row / worktree cross-reference for this hook, extended to
   mention both conventions.
6. `docs/adr/INDEX.md` row 071 — `Date` cell already lists `2026-07-14` (Amendment 3 landed the same
   day); no new date needed. Tags left as-is — `worktrees` already covers this amendment's subject
   without needing a shape-specific tag (consistent with ADR-024's own dev-env#750 addendum, which
   likewise added no new tag).
7. ADR-024 (`pre-tool-use-worktree-path-check.py`'s own ADR) gains a parallel addendum in the same PR,
   since that hook's `_WORKTREE_RE` had the identical gap.

### Review hardening (dev-env#760/PR#764)

`/review` on this PR (two Opus-model subagents, correctness/security and reliability/performance/
maintainability, run independently against the full diff) found the initial implementation above was
incomplete in three ways, all fixed in the same PR before merge, plus two findings deliberately
deferred as follow-ups:

1. **Non-greedy capture let the sibling alternative steal a shallower match than a genuine nested
   worktree deeper in the same path.** Both subagents independently found this: a `.claude/worktrees/
   <name>` worktree created *inside* a `<repo>-worktrees/<name>` sibling worktree (e.g. `EnterWorktree`
   run from a session whose primary repo is itself a manually-created sibling worktree) resolved to the
   OUTER sibling directory, not the actual, deeper worktree — because a single combined-alternation
   regex with non-greedy `(.+?)` matches at the *first* valid split point it finds, not the correct one.
   In `pre-tool-use-worktree-path-check.py` this mis-resolution fed a `worktree_root` with no `.git` of
   its own into the liveness check, so the hook wrongly blocked every write from the genuinely live
   inner worktree with an "orphaned worktree" message — a real functional regression, not just a
   theoretical one. Fixed by splitting the combined alternation into two separately-ordered regexes in
   all three files (`_NESTED_WORKTREE_RE`/`_NESTED_WORKTREE_ROOT_RE` tried first, `_SIBLING_WORKTREE_RE`/
   `_SIBLING_WORKTREE_ROOT_RE` only as a fallback): since a real path normally contains at most one
   `.claude/worktrees/` segment, matching the nested pattern against the *whole* string first correctly
   finds it regardless of what a `-worktrees` segment earlier in the same path might otherwise steal.
   `_WORKTREE_RE`'s own `.search()` use sites (checking whether an already git-*resolved* root is
   worktree-shaped, in `_blockable_ambient_root`/`_blockable_redirect_root`) needed no equivalent split —
   a boolean "does any worktree shape occur here" check is unaffected by which alternative happens to
   match first.
2. **`os.path.exists` on the `.git` link doesn't distinguish a worktree's `.git` FILE from a canonical
   checkout's `.git` DIRECTORY.** Security finding: a genuine, independent `git clone` (not a
   `git worktree add`) that happens to be placed at a path shaped like `<repo>-worktrees/<name>` would
   pass the `.git`-existence signal (a clone's `.git` is a directory, and `os.path.exists` doesn't care)
   and then legitimately resolve `git rev-parse --show-toplevel` to itself — `_is_live_worktree()` would
   therefore treat it as a live worktree and exempt it from the ambient-mutation block, even though it is
   in fact its own distinct canonical checkout, just as exposed to the dev-env#453 collision as any other.
   This exact gap already existed for the nested convention (a stray clone at
   `<repo>/.claude/worktrees/<name>` would be equally exempted) — this PR's regex widening does not
   introduce a new class of exposure, but it does extend the same latent weakness to a shape
   (`<repo>-worktrees/`) that is the *conventional* location for genuine worktrees in this environment, so
   a stray clone landing there is a more realistic collision than one nested under `.claude/`. Fixed by
   changing the signal from `os.path.exists` to `os.path.isfile` in both `_is_live_worktree()` (this
   file) and its sibling `_worktree_is_live()` (`pre-tool-use-worktree-path-check.py`) — a real worktree's
   `.git` is always a `gitdir: ...` pointer *file*, never a directory, so `isfile` correctly rejects a
   directory while still passing every existing worktree fixture (which all create `.git` as a file, real
   or bogus). The `path_exists=` keyword parameter is renamed to `path_isfile=` in both functions (not
   just its default value) for accuracy; the two test files' stubbed-lambda call sites are updated to
   match, and a new test in each proves the fix against a REAL `.git` directory (not a stubbed lambda).
3. **The three "same" regexes had quietly diverged on how much must precede `-worktrees`.** Both
   subagents independently caught this too: `_worktree_canon.py` and `pre-tool-use-worktree-path-check.py`
   accepted a bare, unprefixed `-worktrees` directory (nothing but a path separator before the hyphen),
   while `pre-tool-use-canonical-mutate-guard.py`'s fragment already required at least one non-separator
   character immediately before it. Low real-world impact (no repo in this environment is named exactly
   `-worktrees`), but the three copies are documented and intended to encode the *same* predicate pending
   their eventual consolidation (dev-env#510) — a silent divergence defeats that intent. Fixed by adding
   the same `[^/\\]` requirement to the other two files' sibling patterns, verified empirically (not just
   by inspection) that all three now agree on both the accept and reject cases.

Two further findings were surfaced and deliberately **not** fixed in this PR, both pre-existing
architectural limitations of the path-shape-regex approach (not introduced by this PR, only newly
reachable via the second convention) that would require the more invasive git-based membership check the
original issue's own "option 2" described, rather than a further regex patch:

- **(a)** `_blockable_ambient_root`/`_blockable_redirect_root` treat an already git-*resolved* root as
  exempt purely because its path string looks worktree-shaped — with no liveness confirmation at all
  (unlike the cwd-facing path, this code path has no `_is_live_worktree()` backstop to begin with,
  by original design, since a resolved root was assumed to need no further confirmation — see this
  amendment's own "The fix" section above and Amendment 3's context). A genuine canonical checkout
  physically located at a worktree-shaped path is therefore unconditionally exempted here, regardless of
  the `isfile` fix in (2) above.
- **(b)** A repo whose own root directory name literally ends in `-worktrees` (e.g. a real repo named
  `some-worktrees`, distinct from the sibling-directory *container* convention) has every subdirectory
  write misclassified as targeting a non-live "worktree," since the regex cannot distinguish "the
  container convention" from "a repo whose name happens to end that way" from path text alone.

Filed as [dev-env#774](https://github.com/brownm09/dev-env/issues/774) — adopt `git worktree list
--porcelain`-based membership confirmation (the shared `_worktree_topology.py` module already parses
this for a different purpose) to close both gaps at their root, generalizing beyond whatever additional
naming conventions might appear in the future. A third, unrelated finding —
`usage-snapshot.py`'s `find_session_jsonl()` uses its own hardcoded `"/.claude/worktrees/"` string marker
and doesn't recognize the sibling convention at all — degrades gracefully (falls through to a full
project-dir scan rather than failing) and is outside this PR's stated "path guards" scope; filed
separately as [dev-env#775](https://github.com/brownm09/dev-env/issues/775).

A fourth, informational-only finding: `_worktree_canon.py`'s `canonical_root_from_worktree()` is also
consumed by `post-tool-use.py`'s `resolve_project_config()`, which the PR description didn't call out.
Verified benign for the standard layout (a sibling-worktree cwd now resolves through the pure-string
branch instead of the previous `canonical_root_via_git()` fallback; a wrong guess self-corrects since
`_read_config` returns `None` and falls through to the git fallback exactly as before) — noted here
rather than filed, since no behavior change is needed.

### Coverage

`claude/scripts/tests/test_canonical_mutate_guard.py` grows from 72 to 78 tests (76 at initial
implementation, +2 from the review-hardening above), split across the existing two-layer convention:

- **Pure-function layer:** `test_worktree_root_from_cwd_matches_and_extracts_sibling_directory_convention`
  (bare sibling-directory worktree root, a nested-subdirectory cwd, and the bare-suffix
  `dev-env-188`-shaped `None` case); `test_blockable_ambient_root_guards_against_sibling_directory_worktree_shaped_resolution`
  (a sibling-directory-shaped resolved root is never treated as blockable, mirroring the existing
  nested-shape guard test); `test_is_live_worktree_rejects_git_directory` (review hardening #2 — a real
  `.git` directory, not a stubbed lambda, at a worktree-shaped path is correctly not-live).
- **End-to-end `main()`-via-subprocess layer:**
  `test_main_allows_ambient_mutating_command_from_live_sibling_directory_worktree` — a REAL,
  `git worktree add`-registered worktree at the sibling-directory shape (reusing
  `_init_repo_with_live_worktree` unchanged, since `git worktree add` itself has no opinion on where the
  worktree directory lives) still gets zero-friction treatment, directly reproducing and closing the
  issue's own reported scenario; `test_main_failsopen_on_orphaned_sibling_directory_cwd_not_nested_in_any_repo`
  — pins the fail-open asymmetry described above;
  `test_main_allows_ambient_mutating_command_from_nested_worktree_inside_sibling_directory_worktree`
  (review hardening #1) — TWO real, `git worktree add`-registered worktrees (an outer sibling-convention
  one, an inner nested-convention one created inside it) prove the regex-ordering fix against real git
  toplevel resolution, not just string extraction, since this bug's mechanism specifically depends on
  git's own toplevel comparison differing between the outer and inner worktree.

`test_worktree_canon.py` gains 2 tests for review hardening #1 and #3 (bare `-worktrees` rejected,
nested-inside-sibling resolves to the inner root) exercising the same fixes at the pure-function level.
`test_worktree_path_check.py` gains 2 tests mirroring `test_canonical_mutate_guard.py`'s
`test_is_live_worktree_rejects_git_directory` and the nested-inside-sibling end-to-end proof, for its own
copy of the identical logic.

All pre-amendment tests across `test_worktree_canon.py`, `test_worktree_path_check.py`, and
`test_canonical_mutate_guard.py` were re-run and pass unchanged. The full suite (`py -3
claude/scripts/run-hook-tests.py`) passes.

---

## Amendment 6 (2026-07-14) — confirm resolved-root worktree membership via `git worktree list`, not path shape (dev-env#774 gap (a))

### The gap

`_blockable_ambient_root()` and `_blockable_redirect_root()` both decide whether an already
git-*resolved* toplevel (`root`) is exempt from blocking purely by re-checking `_WORKTREE_RE.search(root)`
— the SAME path-shape regex the cwd-facing site uses, but applied here to a value that has already been
through `git rev-parse --show-toplevel`. Amendment 3's own module-docstring comment stated this was safe
"as-is," on the assumption that once a root is resolved, only a real worktree or a real canonical could
produce it — an assumption never actually re-verified after Amendment 5 (dev-env#760) taught this hook a
SECOND worktree-path shape (`<repo>-worktrees/<name>`, reached via manual `git worktree add` rather than
`EnterWorktree`).

That assumption is false: a genuine, INDEPENDENTLY-CLONED canonical checkout (a real `git clone`/`git
init`, never a `git worktree add`) that happens to sit at a path shaped like `<repo>-worktrees/<name>` —
or the nested `.claude/worktrees/<name>` shape — resolves its own git toplevel to ITSELF, and
`_WORKTREE_RE.search(root)` then matches the path STRING and wrongly exempts it, even though it is in
fact its own distinct canonical checkout, exposed to the exact dev-env#453 collision this hook exists to
prevent. Confirmed reproducible end-to-end in this PR (`test_main_blocks_mutating_command_from_independent_clone_at_worktree_shaped_path`):
before this fix, a real `git init`-created repo at `<tmp>/some-repo-worktrees/some-name` was silently
exempted from the ambient-mutation block despite `_is_live_worktree()`'s OWN, separate liveness check
(Amendment 3) already correctly determining `cwd_is_worktree = False` for the identical directory (its
`.git` is a real DIRECTORY, not a worktree's gitdir-pointer FILE, so signal 1 already fails it) — the two
checks simply disagreed, and the ambient-root guard's path-shape check was the one still wrong.

Found during `/review` on PR #764 (dev-env#760's own sibling-directory convention fix) — two independent
Opus-model review subagents both surfaced this gap, plus a companion gap (b) in the sibling
`pre-tool-use-worktree-path-check.py` hook (ADR-024's own new addendum documents that half), filed
together as [dev-env#774](https://github.com/brownm09/dev-env/issues/774). Generalizes
[dev-env#749](https://github.com/brownm09/dev-env/issues/749) (Amendment 3, closed) — that fix confirmed
liveness at the RAW-cwd-facing site via a lighter `.git`-isfile + `rev-parse`-equality check; it never
touched the two RESOLVED-root sites this amendment fixes, since Amendment 3's own text explicitly
carved them out as "safe as-is."

### The fix

Replaces (with a fail-open backstop, not a wholesale removal) `_WORKTREE_RE.search(root)` at both call
sites with `_is_confirmed_worktree_root(root, worktree_list_cache)`:

- Runs `git -C <root> worktree list --porcelain` (a new `_resolve_worktree_list()`, defensive except-tuple
  mirroring `_resolve_git_toplevel`'s own) and parses it via the shared `_worktree_topology.parse_worktree_porcelain`
  — the same parser `_worktree_topology.py` already uses for main-branch-squatter detection (dev-env#396,
  ADR-058), now reused for a second, unrelated purpose per that module's own "could be extended or reused"
  framing in the dev-env#774 issue body.
- `root` is confirmed a LINKED (non-canonical) worktree of its own repository iff it is NOT the list's
  first (canonical) entry — reusing the new shared `find_worktree_by_path()` primitive (below) rather than
  hand-rolling the lookup. An independent clone at a worktree-shaped path is its own repository's
  sole/first entry (it was never `git worktree add`-created), so this correctly classifies it as
  canonical regardless of what its path string looks like; a genuine linked worktree's own `git worktree
  list` call (run from anywhere in that same repo, including from itself) always includes the canonical
  as entry zero and itself as a later entry.
- Falls back to `_WORKTREE_RE.search(root)` only when git itself can't answer at all (timeout, non-zero
  exit, an unresolvable/illegal path) — the "or backstop" half of the dev-env#774 issue's own framing, not
  the primary signal anymore. This is expected to be a rare path in practice: `root` was itself JUST
  resolved via a successful `git rev-parse --show-toplevel` moments earlier in the same hook invocation, so
  `git worktree list` against the identical root failing outright would itself be an unusual state (git
  becoming unavailable mid-invocation, a race with the repo being torn down, etc.).
- A new `worktree_list_cache` dict, threaded through `main()` exactly like the pre-existing `toplevel_cache`
  (dev-env#758's memoization convention), so a command touching the same root from both
  `_blockable_ambient_root` and `_blockable_redirect_root` spawns at most one `git worktree list` per
  distinct root.

**New shared primitive, `_worktree_topology.find_worktree_by_path(worktrees, path, *, normalize=_norm)`:**
an exact-path lookup against a parsed worktree list, with an injectable `normalize` callable so a caller
with its own established path-comparison convention (both PreToolUse hooks use `os.path.normcase(os.path.normpath(...))`,
deliberately NOT this module's own symlink-resolving `_norm` default) can supply it rather than accept a
mismatched comparison. Both this hook and ADR-024's sibling hook (its own new addendum) build their
git-membership confirmation on top of this one function.

### Why this is an amendment, not a new ADR

Same harm model (silent shared-canonical-checkout collision, dev-env#453), same file, same hook, same
override/worktree-scope machinery, same severity (hard block, exit 2) — only the SIGNAL the two
resolved-root exemption checks trust is upgraded from a path-shape regex to actual git membership. Mirrors
Amendment 3's own framing (an unrecognized way for a value to *look* safe without *being* safe): that
amendment fixed the raw-cwd-facing site; this one fixes the two resolved-root sites Amendment 3's own text
assumed didn't need the same treatment. A genuinely linked worktree still gets zero-friction treatment
(proven by re-running every pre-existing worktree/redirect-target test unchanged, plus the strengthened
`test_main_allows_redirect_into_worktree_target` — see Coverage below); every previously-blocked canonical
stays blocked.

### Sync-location update

1. The module docstring in `pre-tool-use-canonical-mutate-guard.py` — the paragraph following the
   Amendment 3 "worktree-shaped cwd is now confirmed LIVE" note now describes the resolved-root
   confirmation and cites dev-env#774; the `_WORKTREE_RE`-vs-liveness comment block right after the
   regex's own definition (previously claiming the resolved-root site "is safe as-is and needs no liveness
   confirmation") is corrected to point at `_is_confirmed_worktree_root()` instead.
2. `claude/CLAUDE.md` — no change; its existing "Never mutate git state directly…" bullet already describes
   the harm model and hook behavior at a level this amendment doesn't alter (it changes an internal
   confirmation mechanism, not the user-visible contract).
3. This ADR's own Decision/Judgment-calls text and Amendments 1–5 — left **unedited** for history; this
   Amendment 6 section is the addition, per this repo's established amended-ADR convention.
4. `docs/REFERENCE.md` — the Hooks table row for `pre-tool-use-canonical-mutate-guard.py` gains a clause
   noting the resolved-root git-membership confirmation.
5. `docs/adr/INDEX.md` row 071 — `Date` cell gains a fourth `2026-07-14` entry (also backfilling a prior
   gap: the header was already missing a date for Amendment 5, which this correction folds in); tag
   `worktree-membership` added.
6. [ADR-024](024-worktree-path-guard-hook.md) gains its own new addendum for gap (b) — the sibling
   `pre-tool-use-worktree-path-check.py` hook's version of the identical underlying issue, fixed in the
   same PR; the two documents cross-reference each other the same way Amendment 5 and ADR-024's dev-env#760
   addendum already do.

### Review hardening (dev-env#774/PR#783)

`/review` on this PR (two Opus-model subagents, correctness/security and reliability/performance/
maintainability, run independently) found the initial implementation above correct in its core logic but
imprecise or suboptimal in four ways, all fixed in the same PR before merge:

1. **`_blockable_redirect_root` spawned the new subprocess before the cheap allowlist check.** The
   engineering-journal carve-out (`_is_allowlisted_root`) is the most frequent redirect target in this
   environment — the Stub file workflow runs `git -C <journal> commit`/`checkout`/`pull` on nearly every PR
   open/merge — so checking it after `_is_confirmed_worktree_root` paid an unnecessary `git worktree list`
   on that hot, already-allowed path. Reordered to check the pure allowlist first; zero behavior change
   (both conditions are still required for a block), only fewer wasted subprocess spawns.
2. **The module docstring's Logic step 6 still described the pre-#774 mental model.** It read "once
   resolved it *is* the canonical root by construction," naming only `git rev-parse` — accurate before this
   amendment, stale after it added a second confirmation step. Corrected to describe the
   `_is_confirmed_worktree_root()` git-membership check.
3. **`_is_confirmed_worktree_root`'s `entry is None` fallback contradicted its own docstring.** The
   docstring claimed this state (git answers, but `root` matches no entry at all — "should not happen") was
   treated as "fail toward blockable," but the code fell through to the SAME path-shape-regex fallback the
   git-totally-unavailable case uses — which, for a worktree-SHAPED `root`, returns `True` (confirmed a
   worktree, i.e. exempt) — the OPPOSITE of blockable. Fixed by giving the two distinct "can't fully
   confirm" states two different fallbacks: git-totally-unavailable still falls back to the shape regex (a
   genuine backstop, no other signal exists); `entry is None` now returns `False` directly (git DID answer,
   and `root` matching nothing in that answer is positive, specific evidence it isn't a linked worktree —
   stronger than "no signal at all," so it doesn't need the weaker fallback). Also made the canonical-vs-entry
   comparison value-based (`_normalize_path(entry["path"]) != _normalize_path(worktrees[0]["path"])`) rather
   than relying on `find_worktree_by_path` returning the same object by identity — a latent fragility a
   future refactor of that shared primitive could otherwise silently reintroduce gap (a) through (documented
   as a `find_worktree_by_path` docstring guarantee too, so a caller that DOES want the identity shortcut
   knows it's relying on something the primitive states explicitly, not an accident).
4. **`parse_worktree_porcelain(result.stdout)` sat outside the `try` in the new resolver.** Defensive-only —
   `parse_worktree_porcelain` is pure string splitting with no known raise path today — but moved inside the
   same `try`/`except` so a future change to that parser can't silently escape this function's fail-open
   contract to the hook's outer `except Exception: sys.exit(0)`.

None of these four change the *shape* of the fix this amendment describes above (git-membership confirmation
replacing/backstopping the shape check) — they correct the implementation's precision and robustness, the
same class of hardening Amendment 2's review pass applied to its own initial implementation.

### Coverage

`claude/scripts/tests/test_canonical_mutate_guard.py` grows from 81 to 86 tests:

- **New pure-function tests:** `test_is_confirmed_worktree_root_decision_table` (an independent clone's
  sole/canonical entry is NOT confirmed a worktree regardless of path shape; a genuinely linked entry IS;
  git-unavailable falls back to the shape regex); `test_memoized_worktree_list_dedupes_across_callers`
  (mirrors dev-env#758's `_memoized_toplevel` dedup proof for the new cache); `test_resolve_worktree_list_failsopen_on_timeout_and_oserror`
  (mirrors the existing `_resolve_git_toplevel` fail-open proof for the new subprocess call).
- **Updated pure-function tests:** `test_blockable_ambient_root_guards_against_worktree_shaped_resolution`
  and its sibling-directory-convention variant — both updated to the new `(root, cache)` signature, with
  the cache dict pre-seeded so they stay hermetic (no real `git worktree list` spawned against fixture
  paths, one of which happens to be a real path on the dev machine but must not be depended on as one).
- **New end-to-end tests:** `test_main_blocks_mutating_command_from_independent_clone_at_worktree_shaped_path`
  (ambient side — the exact gap (a) reproduction, a real `git init`-created repo at a worktree-shaped path
  still blocked) and `test_main_blocks_redirect_into_independent_clone_at_worktree_shaped_path` (the
  identical proof through the `-C` redirect path).
- **Strengthened existing test:** `test_main_allows_redirect_into_worktree_target` previously proved its
  own claim ("target is a worktree, allowed") using a fixture that was actually just an independent
  `_init_throwaway_repo` at a worktree-shaped path — i.e., exactly the gap (a) scenario, which happened to
  pass only because of the bug this amendment fixes. Rewritten to use a REAL `git worktree add`-registered
  target (`_init_repo_with_live_worktree`, already established elsewhere in this file) so the test now
  proves what its name and docstring actually claim.
- **Review hardening (test completeness):** `/review` found two more pre-existing tests with the identical
  "fixture doesn't prove the claim" shape —
  `test_main_allows_gh_pr_merge_delete_branch_from_worktree_cwd` and
  `test_main_allows_any_command_from_worktree_cwd`, both using a bare, non-git worktree-shaped directory
  that passes only via the unrelated non-git-cwd fail-open path (`_resolve_git_toplevel` fails entirely, so
  `_blockable_ambient_root(None, ...)` short-circuits before ever reaching `_is_confirmed_worktree_root`).
  The former was strengthened to a REAL registered worktree (it covers `gh pr merge --delete-branch`
  specifically, not otherwise tested against a live worktree anywhere in this file). The latter's docstring
  was narrowed to state plainly it covers only the non-git fail-open boundary, rather than duplicating the
  real-worktree setup `test_main_allows_ambient_mutating_command_from_live_worktree` already covers for the
  identical command — two tests spawning the same real-repo fixture for identical coverage would add
  runtime for no new signal.
- **Value-based comparison test:** the existing `test_is_confirmed_worktree_root_decision_table` and
  `test_blockable_ambient_root_guards_against_*` tests were re-run against the value-based
  `_is_confirmed_worktree_root` rewrite (finding 3 above) and pass unchanged — they were never coupled to
  the identity-based implementation detail the rewrite removed.

`claude/scripts/tests/test_worktree_topology.py` gains `test_find_worktree_by_path` for the new shared
primitive (canonical/linked-entry lookup returns the same object by identity, an empty list and a
non-matching path both return `None`, and a caller-supplied `normalize` is honored instead of the module's
own default) — grows from 25 to 26 tests.

All pre-amendment tests across `test_worktree_topology.py`, `test_worktree_path_check.py`, and
`test_canonical_mutate_guard.py` were re-run and pass unchanged (the two `_blockable_ambient_root` tests
required a signature update, not a behavior change — see above). The full suite (`py -3
claude/scripts/run-hook-tests.py`) passes.

## Amendment 7 (2026-12-10) — the block message leads with the outcome and fills in its remedy (dev-env#1505)

Fresh-agent usability testers ([dev-env#1481](https://github.com/brownm09/dev-env/issues/1481)) read
the block message as written and could not tell whether the command had run. They also had to invent
the remedy's `<branch>` and `<path>`, and could not tell which of the cited issues applied to them.
[dev-env#1505](https://github.com/brownm09/dev-env/issues/1505) restructured the message. The
blocking logic, the exit code (2), the stream (stderr) and the `{"reason": ...}` JSON shape are
unchanged.

- **Outcome first.** The message now opens with "this command did not run, and nothing in the
  checkout changed. Running it again unchanged is blocked again." It then gives the harm model.
- **A filled-in remedy.** `_branch_hint()` names the branch the blocked command creates
  (`checkout -b|-B`, `switch -c|-C|--create|--force-create`), and the remedy's `worktree add` uses it
  with a path under the Root's `.claude/worktrees/`. It then says to give each later command
  `git -C <that path>` and to drop the `-b`. A command that creates no branch (`commit`, `reset`,
  `gh pr merge -d`) gets `<new-branch>` and `<name>`, and no `-b` clause. `_branch_hint()` reads the
  segment through `_git_rest_tokens()` and `_parse_git_prefix()`, the classifier's own tokenizer, and
  not a regex over the command text. A regex was rejected because it reads `git -C <path>`, a
  git-level redirect, as `switch -C <branch>`.
- **Links and the redirect note.** Issue references are full URLs. The note that the Root was reached
  through `-C`/`--git-dir`/`--work-tree` (Amendment 2) appears only when the blocked segment used a
  redirect flag. `_emit_block()` takes that as a third argument.
- **The remedy says the `worktree add` is allowed** (`worktree` is not a mutating verb here), and when
  to use `EnterWorktree` instead. Testers stalled on both points.

A gap the testers found and this amendment leaves open: a blocked `commit` gives no way to carry the
session's uncommitted edits from the canonical checkout into the new worktree. That is
[dev-env#1538](https://github.com/brownm09/dev-env/issues/1538), closed by Amendment 8.

Tests: `test_main_blocks_mutating_command_from_canonical_root` and
`test_main_blocks_redirect_into_other_canonical_from_canonical_cwd` assert the new wording, and
`test_branch_hint_names_only_a_branch_the_command_creates` pins `_branch_hint()` on nine commands
(`docs/TESTING.md` item 33).

## Amendment 8 (2026-12-11) — a blocked commit's remedy says how to carry the session's edits over (dev-env#1538)

A session whose `commit` is blocked has the edits it meant to commit sitting uncommitted in the
canonical checkout. The Amendment 7 remedy, a worktree cut from `origin/main`, doesn't contain them,
and both usability testers for dev-env#1505 stopped there. For a blocked `commit` only (ambient or
through `-C`), `_emit_block()` now adds three commands under remedy 1, each one the guard allows:
`git -C <root> diff --binary HEAD --output=<patch> -- <your-paths>`, `git -C <worktree> apply
<patch>`, and `git -C <root> checkout HEAD -- <your-paths>`, which the classifier treats as a file
restore. Both ends use `HEAD`, not the index, so edits the session already staged are carried and
leave nothing staged behind in the shared index. git writes the patch itself, to an absolute path
under `~/.claude/scratch/` expanded when the message is built: a shell `>` re-encodes the patch in
Windows PowerShell 5.1, which also passes `~` to git unexpanded. The restore runs only after the
apply succeeds, and a failed apply is retried with `--3way` (the worktree shares the checkout's
object store, so the patch's base blobs are there). New files stay out of `<your-paths>`: the
session copies each one over and deletes it here, unstaging it first with `rm --cached` if it was
staged (the guard checks only git commands). Any changed file the session didn't edit is left
alone, with `status --short` to list them. The hook can't tell whose edits are whose, so the
message names both cases rather than guessing. Other blocked verbs leave nothing uncommitted to
carry, so their message is unchanged.

Alternatives rejected:

- **`git stash` in the canonical checkout, then `stash apply` in the worktree.** `stash push` changes
  the checkout's working tree for every session using it, and sweeps in other sessions' edits unless
  each path is named. The stash stack is also shared across worktrees, so another session's `pop` can
  take the entry.
- **Committing in the canonical checkout on a temporary branch, then cherry-picking it.** That is the
  HEAD move the guard exists to block.
- **Telling the session to use the override.** The override is for a checkout no other session is
  using; the remedy has to work when one is.

Test: `test_blocked_commit_says_how_to_carry_edits_over` asserts the new sentences for a blocked
commit (ambient and through `-C`), their absence for a blocked `checkout -b`, and runs each command
the message gives through the real hook from the canonical checkout, expecting exit 0. It then runs
the carry-over for real with a staged edit, an unstaged edit and another session's edit, and checks
that only the last is left changed in the canonical checkout (`docs/TESTING.md` item 33).
