# ADR-166: In Cloud Sessions, Hooks Read Pull Requests Through REST and gh-Dependent Utilities Skip

**Date:** 2026-12-03
**Status:** Accepted
**Closes:** [dev-env#1410](https://github.com/brownm09/dev-env/issues/1410)
**Tags:** cloud, hooks, gh, rest, graphql, merge-gate, utilities
**Related:** [ADR-028](028-all-findings-merge-gate.md), [ADR-039](039-merge-gate-findings-enforcement.md), [ADR-083](083-auto-merge-checkpoint-gate.md)

---

## Context

In a Claude Code cloud session (`CLAUDE_CODE_REMOTE=true`), `gh` reaches GitHub through a proxy that rejects GraphQL subcommands such as `gh pr` and `gh issue`; only `gh api` REST calls work ([cloud environments](https://code.claude.com/docs/en/cloud-environments.md)). Part of making dev-env work in cloud sessions ([dev-env#1407](https://github.com/brownm09/dev-env/issues/1407)), this records how the scripts that called `gh pr` / `gh issue` behave there.

## Decision

1. **Hooks that read a pull request call `gh api` REST in cloud,** through the shared module `claude/scripts/_gh_rest.py`. It returns the fields those hooks read from `gh pr view --json` (`number`, `url`, `state` including `MERGED`, `body`, `comments[].body/createdAt`, `commits[].committedDate`). This covers `_hookio.confirm_merge_via_gh`, `post-pr-merge-project.py`, `pr-merge-reminder.py`, and `_fetch_pr_json` in `pre-merge-findings-gate.py`, which `pre-auto-merge-checkpoint-gate.py` reuses. A future hook that reads a PR in cloud goes through the same module.
2. **On-demand utilities and routines that need `gh pr` / `gh issue` skip in cloud** with the one line `_gh_rest.CLOUD_SKIP_NOTE` on stderr: `prune-merged-worktrees.py`, `reclaim-worktree-disk.py`, `reconcile-project-board.py` and `merge-ready.sh` exit 0; `reconcile-late-stubs.py` and `merge-stale-pr.sh`, whose callers rely on the change they make, exit 1 so a skip is never mistaken for success.

## Alternatives considered

1. **Skip every hook in cloud.** Rejected: the two merge gates would then let any merge through in cloud, silently removing the review-findings and checkpoint enforcement of ADR-028, ADR-039 and ADR-083.
2. **`gh api graphql` with the same queries.** Rejected: the proxy rejects GraphQL as such, not just the `gh pr` command form.
3. **Port the utilities to REST too.** Rejected for now: they run from local routines and on-demand commands, and several also need GraphQL-only calls (`gh project`, `gh pr merge`), so REST reads alone would not make them work in cloud.

## Consequences

- The cloud path is covered by `claude/scripts/tests/test_gh_rest_cloud.py`, which routes every `gh` call to a stub that rejects `pr` and `issue`.
- If the proxy later accepts GraphQL, the REST branches can be removed and the skips dropped; revisit this ADR then.
