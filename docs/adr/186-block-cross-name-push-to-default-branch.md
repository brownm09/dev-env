# ADR-186: Create Branches Without an Upstream, and Block a Push That Lands Another Branch on the Default Branch

**Date:** 2027-01-01
**Status:** Accepted
**Closes:** [dev-env#1838](https://github.com/brownm09/dev-env/issues/1838)
**Tags:** git, hooks, pre-push, gates, calibration, claude-md, branches
**Related:** [ADR-005](005-global-core-hooks-path.md), [ADR-036](036-lockfile-drift-prevention.md), [ADR-144](144-gate-calibration-pass-3-dimension.md)

---

## Context

The global `CLAUDE.md` told sessions to create a branch with `git checkout -b <name> origin/main`, or across repos with `git worktree add <path> -b <branch> origin/<default-branch>`, and `new-branch.sh` ran the first form. Git's default `branch.autoSetupMerge=true` makes a branch created from a remote-tracking ref track it, so each of these branches tracked `origin/main` ([git-branch `--track`](https://git-scm.com/docs/git-branch#Documentation/git-branch.txt---trackdirectinherit), [`branch.autoSetupMerge`](https://git-scm.com/docs/git-config#Documentation/git-config.txt-branchautoSetupMerge)).

lifting-logbook's checkout sets `push.default=upstream`. Under it, a push with no destination goes to the branch's upstream ([`push.default`](https://git-scm.com/docs/git-config#Documentation/git-config.txt-pushdefault)), and that includes `git push -u origin <name>` when `<name>` tracks `origin/main`: reproduced in a scratch repo, the push prints `feat/x -> main`. With the owner's admin token, branch protection did not stop it. It put unreviewed commits on lifting-logbook `main` on 2026-12-29 (57021b8, reverted in https://github.com/merickvaughn/lifting-logbook/pull/3319) and again on 2027-01-01 (ab23a378d), each time skipping the PR, CI, review and design sign-off.

## Decision

1. **Create branches without an upstream.** Every branch-creation recipe passes `--no-track`: the two rules in `claude/CLAUDE.md`, the matching `docs/REFERENCE.md` detail, `new-branch.sh`, and the worktree remedy printed by `pre-tool-use-canonical-mutate-guard.py`.
2. **Block the push itself.** The global git `pre-push` hook, which every repo on the machine runs through global `core.hooksPath` ([ADR-005](005-global-core-hooks-path.md)), exits 1 when a pushed remote ref is the remote's default branch and the local ref is not the branch of that name. The default branch is `refs/remotes/<remote>/HEAD`, or `main` and `master` when that is unset. The block prints the cause, how to confirm it, and the one command that pushes the branch to its own name and moves its upstream off the default branch. `ALLOW_PUSH_TO_DEFAULT=1` lets one push through, for when the owner asks for that exact push.

The hook reads the refs git has already resolved from its stdin ([githooks `pre-push`](https://git-scm.com/docs/githooks#_pre_push)), so it is right under any `push.default`, `remote.<name>.push` or upstream setting, and it protects branches created before this change.

## Gate calibration

Per [ADR-144](144-gate-calibration-pass-3-dimension.md):

- **Property:** a push updates the remote's default branch from a local ref of a different name, or from a detached `HEAD`.
- **Real corpus:** every `git push` result line in this machine's Claude Code session transcripts on 2027-01-01: 1,090 distinct `src -> dst` lines from about 4,400 push results. Known-bad: 1 of 1 blocked (`feat/issue-3190-mobile-manage-lifts-link -> main`, the 2026-12-29 incident). Known-good: none of the rest would be blocked; no other push reaches `main` or `master` from another name, and none pushes `main -> main`. The 2027-01-01 incident ran on a machine whose transcripts are not here; it has the same shape.
- **Synthetic corpus:** `claude/hooks/tests/test-pre-push-default-branch.sh`. Known-bad, all blocked: a tracking branch under `push.default=upstream` pushed with `-u` and with a plain `git push`, `HEAD:main` from another branch, a detached `HEAD`, and a non-`main` default taken from `origin/HEAD`. Known-good, all allowed: a same-name feature push, `main -> main`, `HEAD:<feature>`, a tag, a branch delete, the override, and the block message's own fix commands.
- **Constants:** the fallback names `main` and `master` are git's current and former `init.defaultBranch` values.
- **Margin:** the check compares ref names exactly; there is no threshold. The nearest known-good case, a `main -> main` push, differs in the compared field.

## Alternatives rejected

- **Change the instruction only.** That is how the rule stood after the first incident's issue was filed, and it happened again; branches already tracking `origin/main` would stay dangerous.
- **A Claude Code `PreToolUse` hook that parses `git push`.** It would have to re-derive git's destination from the command text and the repo's configuration, where the git hook is handed the result. It would also miss a push from a terminal.
- **Set `push.default=simple` or `branch.autoSetupMerge=false` globally.** A repo's own `push.default=upstream` overrides the global value, it changes machine configuration outside this repo, and it would not reach another machine without a setup change. Changing lifting-logbook's setting is left to its owner.
- **Block every push to the default branch.** It would also block same-name pushes in repos with no branch protection or no PR workflow.

## Consequences

- A session that meets the block is told why and how to push correctly; nothing reaches the remote.
- A push with `--no-verify` skips the hook, as it skips every pre-push check.
