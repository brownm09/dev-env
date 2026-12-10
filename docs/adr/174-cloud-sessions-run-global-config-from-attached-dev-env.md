# ADR-174: Cloud Sessions Run the Global Config from Attached dev-env

**Date:** 2026-12-07
**Status:** Accepted
**Closes:** [dev-env#1409](https://github.com/brownm09/dev-env/issues/1409)
**Tags:** cloud, setup, settings, hooks, journal, bootstrap
**Related:** [ADR-133](133-shared-journal-canon-module.md), [ADR-139](139-machine-local-settings-with-shared-source-sync.md), [ADR-148](148-missing-hook-script-fails-open-via-launcher.md), [ADR-166](166-cloud-sessions-read-prs-through-rest.md)

---

## Context

A Claude Code cloud session runs on Linux (`CLAUDE_CODE_REMOTE=true`) and loads only the
repo's own `.claude/`, never a user-scope `~/.claude/` (part of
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
2. **One journal-path resolver.** Every script takes the journal path from
   `_journal_canon.resolve_journal_path`. One shared variable, `DEV_ENV_JOURNAL_PATH`, overrides
   the default everywhere. A per-hook variable, when the caller has one, still wins, so every
   existing test override keeps working. The four guards keep their literal default; the other
   scripts keep their home-relative one (`home_journal_path()`).
3. **`claude/cloud/setup.sh` is the setup script** pasted into the environment's setup-script
   field. It finds the attached dev-env and journal clones (under `$HOME`, `/home/user`,
   `/workspace`, `/workspaces` and `/code`, or `DEV_ENV_CLONE_ROOTS`), runs `setup.sh`, and
   persists `DEV_ENV_JOURNAL_PATH` in the `env` block of `~/.claude/settings.json`, which Claude
   Code passes to the session and every hook. A directory counts as the journal only when its
   `origin` is `brownm09/engineering-journal`, because the hooks commit and push there. No
   dev-env clone is a loud failure; no journal clone is a warning, and the journal hooks then
   have no journal to work on.

## Consequences

- A cloud session with dev-env attached runs the same hooks, skills and `CLAUDE.md` as a
  Windows machine. The interpreter is `python3`; the hooks already run under any Python 3.
- `env` stays a seed key: the setup script adds one variable to the block the sync seeded,
  and later syncs never touch it.
- `test_cloud_setup.py` runs the script end to end against a temporary home, on Linux and macOS
  only. CI runs it, with `test_settings_sync.py`, in a Linux job beside the Windows suite.
- dev-env#1113's other bullets (script literals and the shell lint) are not part of this.
