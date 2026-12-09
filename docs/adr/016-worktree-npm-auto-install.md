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
   `~/.claude/scratch/nm_install_<digest>.log` rather than a pipe. Stale locks are swept before each
   install. The install lock now holds its owner's PID, so a lock whose owner has died stops
   counting at once. A lock with no PID was written by the old hook, whose installs were all
   killed, so it counts as dead too.
5. The hook's messages are printed as one JSON object. Claude Code parses a hook's stdout as a
   single value, so the two objects the hook used to print could not both be read.

`WorktreeCreate` was rejected as the trigger. Configuring it replaces Claude Code's own git
worktree creation, which is far more than starting an install needs.

## References

- [ADR-015](015-suppress-hook-noise-in-claude-worktrees.md) — established the worktree detection
  pattern (`.claude/worktrees` in path) used here
- [ADR-006](006-dev-env-sync-on-every-prompt.md) — rationale for `UserPromptSubmit` as the
  hook event for session-start setup actions
- [npm ci documentation](https://docs.npmjs.com/cli/v10/commands/npm-ci) — why `npm ci` is
  preferred over `npm install` in automated contexts
