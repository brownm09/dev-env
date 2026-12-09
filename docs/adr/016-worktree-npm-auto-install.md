# ADR-016: Auto-Install npm Packages in Claude-Managed Worktrees

**Date:** 2026-05-09
**Status:** Accepted

---

## Context

Claude Code worktrees are created at `<repo>/.claude/worktrees/<name>/`. Each worktree is an
independent working directory — `node_modules` is never inherited from the main repo checkout.
Because worktrees are created without running any package-install step, the first time Claude
runs tests or imports a package in a fresh worktree, the session encounters pre-existing
failures like:

> pre-existing failures due to missing npm packages [...] in this worktree — unrelated to my changes

This is noise that masks real test failures, wastes time diagnosing the environment before
work begins, and requires a manual `npm install` step that Claude must either remember to run
or be told to run.

Claude Code does not expose a `WorktreeCreate` or `EnterWorktree` hook event. Sessions also
often start *already inside* a worktree (the harness places Claude there directly at session
launch), so a `PostToolUse` hook on the `EnterWorktree` tool call would miss those cases.
`UserPromptSubmit` fires on the first user message regardless of how the session started —
the correct event for a one-time setup action that must complete before Claude begins any work.

## Decision

Add a `UserPromptSubmit` hook (`worktree-npm-install.py`) that:

1. Detects a Claude-managed worktree by checking for `.claude` and `worktrees` as consecutive
   path components in the cwd (`.claude/worktrees` is a stable convention used by the harness
   and established in ADR-015).
2. Confirms `package.json` exists in the cwd (repo is an npm project).
3. Exits silently if `node_modules` already exists — the directory itself is the sentinel.
4. Runs `npm ci` when `package-lock.json` exists (reproducible, faster) or `npm install`
   otherwise.
5. Emits a `systemMessage` confirming success or explaining failure.

The hook is **global** (registered in `claude/settings.json`) so it applies to every npm-based
repo without per-project configuration. It is a no-op in non-npm repos, non-worktree sessions,
and worktrees where packages are already installed.

## Consequences

- The first prompt in any fresh Claude-managed worktree of an npm repo triggers a package
  install automatically. Claude can proceed directly to working without a setup detour.
- On failure (npm errors, timeout), the hook emits a warning systemMessage and exits 0 —
  it never blocks Claude from responding.
- npm install/ci for large monorepos can take 30–120 seconds, adding latency to the first
  prompt in a fresh worktree. This is a one-time cost per worktree and is preferable to
  silent test failures.
- Non-npm repos and already-installed worktrees pay only the cost of three `Path.exists()`
  checks per prompt until `node_modules` appears — negligible.
- The `node_modules` check as sentinel means re-running `npm install` (e.g., after adding a
  package) still requires a manual step or deletion of `node_modules` first. This is
  acceptable: the hook targets *missing* installs, not *stale* ones.

## Amendment (2026-12-09): the install runs in the background

**What went wrong.** The hook was wired with a 30 s timeout but ran a multi-minute install
synchronously, so Claude Code killed it mid-install ([dev-env#1072](https://github.com/brownm09/dev-env/issues/1072)).
It was believed npm kept running orphaned. On ANGSTROM-B on 2026-12-09 it did not: in lifting-logbook
worktree `gracious-shaw-5d9d07`, npm's debug log stopped mid-extract, and 860 of 1,189 package
directories were left without a `package.json`. Scratch held 200 install locks that were never
released. A full install of that repo, run by hand with the flags below, took 495 s while other
worktrees were installing. The first prompt also blocked for the full 30 s.

**Decision.**

1. The install entry is wired with `"async": true`. Claude Code runs an async command hook in the
   background, doesn't enforce its `timeout`, and delivers its `systemMessage` on the next turn
   ([Run hooks in the background](https://code.claude.com/docs/en/hooks#run-hooks-in-the-background)).
   This was checked here before adopting it. An async hook wired with `timeout: 10` ran a child
   process for 76 s, and the child finished. The script's `INSTALL_TIMEOUT_SECONDS` (1200 s, a 2.4x
   margin over the 495 s measurement) is now the real bound. When it expires, the script kills npm's
   whole process tree with `taskkill /T`, not just `cmd.exe`.
2. The hook is also wired on `SessionStart` (matcher `startup`), which fires before the first
   prompt. `UserPromptSubmit` stays as the backstop, and the install lock makes the second run a
   no-op.
3. A second, synchronous hook, `worktree-npm-notice.py`, calls the same script's `install_notice()`. An async hook's output can't reach
   Claude until the next turn, so this entry reads the lock and tells Claude, through
   `additionalContext`, to wait before running anything that needs `node_modules`. A `PreToolUse`
   gate was rejected: on `PreToolUse` the only channel that reaches the model is a block, and an
   uncalibrated command matcher may not block.
4. The install passes `--prefer-offline --no-audit --no-fund`, and its output goes to
   `~/.claude/scratch/nm_install_<digest>.log` rather than a pipe. Stale locks and week-old logs
   are swept before each install.
5. The hook's messages are printed as one JSON object, once, from a `finally` block. Claude Code
   parses a hook's stdout as a single value, so the two objects the hook used to print could not
   both be read.
6. **The install lock is a real lock now** (review of PR #1533). With two triggers moments apart,
   the old check-then-write lock let both runs in. It is created with `O_CREAT | O_EXCL`, so the
   filesystem grants it to one run; a dead or stale lock is removed and the exclusive create
   retried. It lists its holders: the hook process, then the install shell it starts, each with
   its process start time. A lock counts while any holder lives, so it outlives a hook process that
   dies while npm runs, and a PID Windows has reused for another process doesn't keep it alive. An
   empty lock counts only for 10 s (it is being written); older ones were left by the old hook,
   whose installs were all killed. Only the first holder releases it. The lock is taken before the
   free-space gate and held through the install, so a gate or audit never runs over a live install.
7. **Waiting ends when the install does.** The notice gives Claude
   `py -3 worktree-npm-install.py --wait <worktree>` to run in the background. It returns when the
   lock has no live holder (or after 60 s if no install takes the lock), never later than the
   install's own bound plus 120 s, and prints how the install ended. A file-existence wait loop was
   rejected: a stale lock file kept it waiting the full 20 minutes.
8. **Each install records its outcome** (`nm_install_result_<digest>.flag`). A refused or failed
   install is reported once by the notice and not retried for an hour, rather than rerunning in the
   background on every prompt; a package with no dependencies, whose successful install makes no
   `node_modules`, goes quiet instead of announcing an install on every prompt.
9. **Reclamation stays clear of a live install.** Another worktree's install can now run while
   this one's free-space gate reclaims, so `reclaim-worktree-disk.py` skips a worktree whose lock
   is live (or whose state it can't read), and Tier 2's `npm cache clean` is skipped while any
   other worktree's lock is live.
10. **The lock and the recorded outcome live in their own module, `_npm_install_state.py`**
    (second review of PR #1533). Reclamation imports it plainly instead of loading the whole
    installer by path, so a fault elsewhere in the installer can't make every worktree look busy;
    when the lock still can't be read, the skip names the cause. The lock key is the worktree
    path resolved and case-folded, so the hook's payload `cwd` and `git worktree list`'s path for
    the same worktree find the same lock.
11. **Bounds count every stage the lock covers.** `LOCK_HOLD_MAX_SECONDS` is the reclaim ladder
    (300 s + 60 s), npm (1,200 s) and the kill (60 s), 1,620 s. The stale window is 1,800 s, and
    `--wait` gives up only after the hold bound plus 120 s. The async entries' `timeout` reads
    1,800 to match: Claude Code doesn't enforce it, and a 30 there contradicted the real bound.
12. **A pending repair is announced before Claude acts.** The async audit can start a repair
    `npm ci` during the turn, so the notice runs the same read-only scan while this session's audit
    sentinel is unwritten and warns when it would repair. The scan costs about 1.5 s cold and 0.3 s
    warm on a lifting-logbook tree, at most once or twice a session. For this to stay bounded, a
    healthy tree now writes the session sentinel too, which ADR-142 always intended: before, a
    healthy tree was rescanned on every prompt.
13. **The recorded outcome expires on its inputs.** A failure holds back retries for an hour from
    the failure time stored in the record (reporting it doesn't restart the hour). A
    no-dependency success holds only while `package.json` and `package-lock.json` are unchanged.
    Records older than 30 days are swept. `--wait` doesn't repeat a failure that predates a
    rebuilt `node_modules`.
14. **The notices were tested on a fresh agent** (PR #1533's usability evidence) and reworded:
    "starting now" instead of "starts on this event", a refusal says how much space an install
    needs and not to delete anything unasked, only the install command the worktree needs is
    named, and `--wait`'s single line is the result (it exits 0 either way). The `--wait`
    command is single-quoted, so a folder name with `$` or a backtick can't run anything.

`WorktreeCreate` was rejected as the trigger. Configuring it replaces Claude Code's own git
worktree creation, which is far more than starting an install needs.

## References

- [ADR-015](015-suppress-hook-noise-in-claude-worktrees.md) — established the worktree detection
  pattern (`.claude/worktrees` in path) used here
- [ADR-006](006-dev-env-sync-on-every-prompt.md) — rationale for `UserPromptSubmit` as the
  hook event for session-start setup actions
- [npm ci documentation](https://docs.npmjs.com/cli/v10/commands/npm-ci) — why `npm ci` is
  preferred over `npm install` in automated contexts
