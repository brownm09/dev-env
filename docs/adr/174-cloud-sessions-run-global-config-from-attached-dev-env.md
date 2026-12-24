# ADR-174: Cloud Sessions Run the Global Config from Attached dev-env

**Date:** 2026-12-07
**Status:** Accepted
**Closes:** [dev-env#1409](https://github.com/brownm09/dev-env/issues/1409)
**Tags:** cloud, setup, settings, hooks, journal, bootstrap
**Related:** [ADR-133](133-shared-journal-canon-module.md), [ADR-139](139-machine-local-settings-with-shared-source-sync.md), [ADR-148](148-missing-hook-script-fails-open-via-launcher.md), [ADR-166](166-cloud-sessions-read-prs-through-rest.md)

---

## Context

A Claude Code cloud session runs on Linux (`CLAUDE_CODE_REMOTE=true`) and loads the
repo's own `.claude/`; the user's local `~/.claude/` isn't carried over (part of
[dev-env#1407](https://github.com/brownm09/dev-env/issues/1407)). A cloud environment can attach
more repos and run a setup script before the session starts, so dev-env could install itself
there, but three things stopped it:

1. `_settings_sync.py` copied the owned keys verbatim, and every hook command reads
   `pyw -3 C:/Users/brown/...`. On Linux `hooks_guard` found none of those files and withheld
   every hook: safe, but no hook ran.
2. About ten scripts built the journal path as `~/Git/engineering-journal` themselves, without
   `_journal_canon`. A cloud session's journal clone is somewhere else.
3. There was no setup script, and no written steps.

## Decision

1. **The sync moves owned keys to the machine it runs on** (ADR-139 Amendment 1).
   `relocate_owned` rewrites the author home `C:/Users/brown` to this machine's home at every
   occurrence in `hooks` and `permissions`, quoting a hook argument that then holds a space, and
   on Linux and macOS rewrites the hook commands' `pyw -3` to `python3`. File-tool rules there
   take the `//` form [Claude Code reads as an absolute path](https://code.claude.com/docs/en/permissions#read-and-edit),
   and a `Bash` rule is left unchanged for a home with a space, which would split its command.
   On the author's Windows home it changes nothing. A home that is empty, a root, or holds a
   glob, bracket, quote or shell metacharacter is refused, because substituting it into a
   permission rule could widen the rule. `claude/settings.shared.json` is unchanged.
2. **One journal-path resolver.** Every script that built `~/Git/engineering-journal` takes
   the journal path from `_journal_canon.resolve_journal_path`. One shared variable, `DEV_ENV_JOURNAL_PATH`, overrides
   the default everywhere. A per-hook variable, when the caller has one, still wins, so every
   existing test override keeps working. The four guards keep their literal default; the other
   scripts keep their home-relative one (`home_journal_path()`).
3. **`claude/cloud/setup.sh` is the setup script** pasted into the environment's setup-script
   field. It finds the attached dev-env and journal clones (under `$HOME`, `/home/user`,
   `/workspace`, `/workspaces` and `/code`, or `DEV_ENV_CLONE_ROOTS`), runs `setup.sh`, and
   persists `DEV_ENV_JOURNAL_PATH` in the `env` block of `~/.claude/settings.json`, which Claude
   Code passes to the session and every hook. A directory counts as dev-env or the journal only
   when its `origin` is `brownm09/dev-env` or `brownm09/engineering-journal`, because the script
   runs the first one's `setup.sh` and the hooks commit and push in the second. No dev-env clone,
   or a sync that leaves `settings.json` without the hooks, is a loud failure; no journal clone
   is a warning, and the journal hooks then have no journal to work on.

## Alternatives rejected

| # | Alternative | Why it lost |
|---|---|---|
| 1 | A second shared settings file per platform | Two sources to keep in step |
| 2 | Placeholders in `settings.shared.json` | Changes the file every machine reads |
| 3 | Changing every journal default to the new variable | Changes behavior on the author's machine |
| 4 | The user types the paths into environment settings | Error-prone, and they differ per environment |

## Consequences

- A cloud session with dev-env attached is meant to run the same hooks, skills and `CLAUDE.md`
  as a Windows machine. This has not been checked in a real cloud environment. The interpreter is
  `python3`, on the assumption that the hooks need no particular Python 3 version.
- The hooks are the files checked out in the attached clone, not a pinned copy. A branch checked
  out there changes the hooks that run; the script only warns when the clone is off `main` at
  setup. The canonical-mutate guard is also expected to block commits in a plain cloud clone.
  Both are tracked by [dev-env#1545](https://github.com/brownm09/dev-env/issues/1545).
- `env` stays a seed key: the setup script adds one variable to the block the sync seeded,
  and later syncs never touch it.
- `test_cloud_setup.py` runs the script end to end against a temporary home, on Linux and macOS
  only. CI runs it, with `test_settings_sync.py`, in a Linux job beside the Windows suite.
- Other author-home literals (in `post-pr-merge-pull.py`, some hook messages, the shell lint and
  prose) are left to [dev-env#1543](https://github.com/brownm09/dev-env/issues/1543).

## Amendment 1 (2026-12-10): the cloud script owns the closing line, and a missing journal still exits 0

From [dev-env#1546](https://github.com/brownm09/dev-env/issues/1546), after a usability test of the
output:

- `claude/cloud/setup.sh` runs `setup.sh` with `DEV_ENV_CLOUD_SETUP=1`, and `setup.sh` then omits
  its own "Done. Reload your shell..." line, so the run ends in one closing line that fits a cloud
  session. Detecting the cloud from `CLAUDE_CODE_REMOTE` was rejected: the setup script runs
  before any session, so that variable may not be set there.
- With no journal clone the run ends "Done, but the journal is NOT set up" and still exits 0.
  A non-zero exit was rejected because a failing setup script may stop the cloud environment from
  starting, which would lose working hooks over a missing optional piece. Whether it does is
  unverified ([dev-env#1580](https://github.com/brownm09/dev-env/issues/1580)); if the platform
  shows only the exit code, revisit this.

## Amendment 2 (2026-12-10): the hooks run from a copy, and a cloud session may commit in a plain clone

[dev-env#1545](https://github.com/brownm09/dev-env/issues/1545) settles the two open points in
the Consequences above.

1. **The hooks run from a copy of the clone taken at setup.** `claude/cloud/setup.sh` copies the
   attached dev-env clone, without its `.git` or `.claude/worktrees`, to `~/.dev-env-pinned` and runs that copy's
   `setup.sh`, so `~/.claude` links into the copy. A session that checks out another branch in
   the clone, including an unreviewed one, or edits a hook there, no longer changes the hooks it
   runs under; running the setup script again takes the clone's current files. The copy is built
   beside the old one and swapped in, so a failed copy leaves the previous one. Rejected: a
   detached git worktree of the clone, which keeps a `.git` link that a worktree prune or a branch
   switch in that worktree could act on, and which leaves out uncommitted files; and a second
   clone fetched by the setup script, which needs network access and credentials at setup time.
2. **The canonical-mutate guard steps aside in a cloud session.** It exits 0 when
   `CLAUDE_CODE_REMOTE` is `true`, which Claude Code sets in a cloud session
   ([environment variables](https://code.claude.com/docs/en/env-vars)). Each cloud session gets
   its own virtual machine ([cloud environments](https://code.claude.com/docs/en/cloud-environments)),
   so no second session shares its clones, and the guard exists to keep two sessions from moving
   one checkout's `HEAD` under each other. Rejected: requiring `EnterWorktree` in every cloud
   session, a cost with nothing to protect, and untested there.

What a real cloud session prints for `git commit` and `git push`, with and without a worktree, is
still unchecked: [dev-env#1580](https://github.com/brownm09/dev-env/issues/1580).

## Amendment 3 (2026-12-23): instruction prose names home paths as `~` and `$HOME`

From [dev-env#1587](https://github.com/brownm09/dev-env/issues/1587), split from #1543, which the
Consequences above left the prose literals to. Cloud sessions now load the skills, routines and
`claude/CLAUDE.md`, and these named `C:/Users/brown/...` in about 250 lines, which a session with
another home follows literally.

- **Decision.** Every instruction line names a home path as `~` when it is unquoted, in prose, or a
  Write-tool path. Inside double quotes or after `@` (`gh -F body=@`) it is `$HOME`. A one-line
  **Paths** convention in `claude/CLAUDE.md` says so and names `$DEV_ENV_JOURNAL_PATH` as the
  journal path when it is set. The places neither form works are in `docs/REFERENCE.md` →
  *Detail: Platform and environment*: script text, `MSYS_NO_PATHCONV=1`, comparisons with tool
  output, and data files.
- **Consequence for the hooks.** A hook reads the command before bash expands it, so
  `git -C ~/Git/<repo>` reached the canonical-mutate and journal-draft guards unexpanded, did not
  resolve, and failed open. Both guards now expand a leading `~`, `$HOME` or `${HOME}` in a
  redirect target.
- **Rejected:** a per-machine absolute path in each line. It needs a rewrite on every machine and
  breaks cloud sessions. Also rejected: making each code block read `$DEV_ENV_JOURNAL_PATH` now.
  That is a larger change to every journal block, tracked by
  [dev-env#1677](https://github.com/brownm09/dev-env/issues/1677). `README.md` and the rest of
  `docs/REFERENCE.md` follow in [dev-env#1773](https://github.com/brownm09/dev-env/issues/1773).
