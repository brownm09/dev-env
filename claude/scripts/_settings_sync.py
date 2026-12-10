#!/usr/bin/env python3
"""Shared module: apply dev-env's shared Claude Code settings into the live user
settings file, without ever making the repo file the app's write target.

Why this exists (dev-env#1049, ADR-139)
---------------------------------------
`~/.claude/settings.json` used to be a *symlink* into this repo's working tree
(`claude/settings.json`). That made one file two things at once:

  1. the version-controlled source of the hooks and permissions dev-env ships, and
  2. the live file the Claude Code app itself writes -- `/config` theme changes,
     `tui`, notification flags, and the `autoMode` environment scan.

Because the app keeps rewriting (2), the tracked file at (1) went dirty on its own,
and `dev-env-sync.py`'s fast-forward pull then failed *forever*: git refuses to
overwrite a dirty tracked file. The canonical drifted behind `origin/main`, and
since `~/.claude/{scripts,skills,hooks}` are junctions into that same checkout, the
machine served STALE tooling -- observed live on 2026-08-25, when the `/review`
skill still prescribed a heredoc that ADR-138 had already banned.

"Commit or stash it" (the dev-env#697 / #795 remedy, for session-authored content)
treats the symptom: the app re-dirties the file on the next settings change. Worse,
one such app rewrite silently DROPPED two committed `permissions.allow` entries --
`Bash(node -e *)` and `Bash(rm -f C:/Users/brown/.claude/scratch/*)`, which back the
documented "jq is NOT available" recipe in claude/CLAUDE.md -- so simply committing
the working tree would have removed them for every machine.

Why not `settings.local.json`
-----------------------------
The obvious fix -- move app-written keys into `settings.local.json` -- does not
work, and this was verified against the official docs and the shipped 2.1.237
binary rather than assumed. `settings.local.json` is **project-scoped only**
(`.claude/settings.local.json`); there is no `~/.claude/settings.local.json`. The
binary's own internal doc string enumerates the device-level sources exhaustively:
"user settings, the checkout's settings.local.json, or a --settings file". And the
docs say the app writes user-scope prefs to `~/.claude/settings.json` *by name*.
So there is nowhere at user scope to move `autoMode`/`theme`/`tui` to.

The design: owned / seed / machine-local
----------------------------------------
`~/.claude/settings.json` becomes a **real, machine-local file** the app owns and
writes freely. `claude/settings.shared.json` is the version-controlled source, and
each of its top-level keys is classified:

  * OWNED_KEYS -- the shared value REPLACES the live value on every sync. Deletions
    propagate, and the app can never again silently drop an allow rule. `hooks` and
    `permissions` are the two things dev-env genuinely ships to every machine.
  * SEED_KEYS -- written only when the key is ABSENT from the live file. This is
    ADR-079 rule 3's "written-if-absent anchor": a fresh machine gets the default,
    but a later `/config` change sticks instead of being reverted every prompt.

Every other key in the live file is machine-local and is never read, written, or
removed here: `theme`, `tui`, `agentPushNotifEnabled`, `inputNeededNotifEnabled`,
`skipWorkflowUsageWarning`, `autoMode`. Keeping `autoMode` out of git is also a
privacy win -- its `environment` block describes the user's personal career data.

A top-level key that appears in the shared file but is in neither list is reported
as unclassified rather than silently ignored, so "I added a key to the shared file
and nothing happened" cannot become a silent no-op.

Safety (ADR-079 "Back up before you mutate")
--------------------------------------------
Every mutating write backs up the live file first, read live at backup time; a
backup that cannot be captured aborts the write. A one-time
`settings.json.pre-migration.bak` anchor is written if absent and never overwritten,
so repeated syncs can't erode the original. Writes are atomic (tmp + os.replace)
and verified by read-back. A no-op is reported as a skip, never as a change.

Never wire a hook whose script is missing (dev-env#1146, ADR-148)
-----------------------------------------------------------------
A wired command whose `.py` file is absent makes Python exit 2, which Claude Code reads
as a BLOCK -- one missing script locks every matching tool call out, machine-wide. Two
defenses live here:

  * `ensure_launcher` installs `_hook_launch.py` to ~/.claude/hook-launch.py, a real
    file outside every junction, on every sync and BEFORE any hooks are written. Every
    shipped command runs through it, and it maps "script missing" to exit 0 plus a
    warning -- which is what still protects a machine whose canonical later regresses
    to an older tree (no guard inside that older tree can help then).
  * `hooks_guard` withholds the owned `hooks` key -- keeping the live, working wiring --
    when any path a command names (launcher included) is not a file, or a command names
    no `.py` at all. The forward case (a sync run before the canonical pulled) then
    reports "pull first" instead of wiring scripts that are not there yet.

This module is import-safe and side-effect-free: `dev-env-sync.py` owns the
advisory printing, so the UserPromptSubmit stdout contract (ADR-098) lives in one
place. Pure-ASCII output throughout (the ADR-103 output-contract gate).
"""
from __future__ import annotations

import json
import os
import re
import shlex
import time
from pathlib import Path
from typing import Any, NamedTuple

# Top-level keys of claude/settings.shared.json whose value REPLACES the live
# value wholesale on every sync. These are what dev-env actually ships.
OWNED_KEYS = ("hooks", "permissions")

# Top-level keys written only when ABSENT from the live file (ADR-079 rule 3).
# The app/`/config` may change them afterwards and the change sticks.
SEED_KEYS = ("model", "effortLevel", "autoCompactWindow", "env")

# scripts/ -> claude/
_CLAUDE_DIR = Path(__file__).resolve().parent.parent
SHARED_PATH = _CLAUDE_DIR / "settings.shared.json"

LIVE_PATH = Path.home() / ".claude" / "settings.json"
BACKUP_DIR = Path.home() / ".claude" / "backups"

# The hook launcher's source (inside the junctioned scripts tree) and its installed
# copy (a real file OUTSIDE every junction, so it survives a canonical that regresses
# to an older tree). Every command in the shared `hooks` names LAUNCHER_DEST.
LAUNCHER_SRC = _CLAUDE_DIR / "scripts" / "_hook_launch.py"
LAUNCHER_DEST = Path.home() / ".claude" / "hook-launch.py"

# The tracked source of dev-env's own .claude/hook-config.json (dev-env#669). That file
# is machine-local, since .gitignore ignores all of .claude/, so a machine where nobody
# created it by hand silently left every dev-env issue and PR off project #3.
HOOK_CONFIG_SHARED_PATH = _CLAUDE_DIR / "hook-config.shared.json"


def py_tokens(command: str) -> "list[str]":
    """Every argument of a hook command that ends in `.py`: the launcher and the hook
    script itself. Both must exist, or pyw exits 2 (a block).

    Tokenized with `shlex.split(posix=False)`, which keeps a quoted argument together,
    then the surrounding quotes are stripped. So a quoted path with a space in it (a
    home directory such as `C:/Users/Jane Doe`, which dev-env#1113's prefix relocation
    could produce) is checked as one path rather than turning into "no .py found".
    Unbalanced quotes yield [], which the guard reports as an unparsed command.
    """
    try:
        parts = shlex.split(command, posix=False)
    except ValueError:
        return []
    tokens = []
    for part in parts:
        if len(part) >= 2 and part[0] == part[-1] and part[0] in "\"'":
            part = part[1:-1]
        if part.lower().endswith(".py"):
            tokens.append(part)
    return tokens


# The home the shared file is written against. Owned-key values name it literally; a sync on
# any other home rewrites it to that home (dev-env#1409, ADR-139 Amendment 1).
AUTHOR_HOME = "C:/Users/brown"
_AUTHOR_HOME_RE = re.compile(re.escape(AUTHOR_HOME) + r"(?![\w.-])")
WINDOWS_INTERPRETER = "pyw -3 "
POSIX_INTERPRETER = "python3 "
_WINDOWS_PY_RULE = "Bash(py -3 "
_POSIX_PY_RULE = "Bash(python3 "
# A home holding any of these could widen a permission rule's glob, break its syntax, or be
# expanded or split by the shell that runs a hook command, so the rewrite is refused and the
# author-home values stay as they are (hooks_guard then withholds the hooks, which is safe).
_UNSAFE_HOME_CHARS = set("*?[]{}()\"'$`&;|<>\\\t\r\n")
# `Edit(<home>/Git/**)` stays at `<home>/Git` even in a cloud session whose clones sit under
# /workspace (dev-env#1548): no wider path is known to leave out `<home>/.claude`, where
# settings.json holds these very permissions, and cloud setup also searches `$HOME`. An edit
# it doesn't cover prompts, which fails safe.
# A file-tool permission rule that names the author home. On Linux/macOS Claude Code reads a
# rule path with one leading slash as relative to the settings file's folder, so an absolute
# one takes two: https://code.claude.com/docs/en/permissions#read-and-edit
_PATH_RULE_RE = re.compile(
    r"^(Read|Edit|Write|MultiEdit|NotebookEdit|Glob)\(" + re.escape(AUTHOR_HOME) + r"(?![\w.-])"
)


def _relocate_text(text: str, home: str) -> str:
    return _AUTHOR_HOME_RE.sub(lambda _m: home, text)


def _relocate_command(command: str, home: str, posix: bool) -> str:
    """One hook command for this machine: `pyw -3` becomes `python3` on Linux/macOS, and
    each argument naming the author home is rewritten, then double-quoted if it now holds
    a space (py_tokens reads a quoted argument as one path)."""
    if posix and command.startswith(WINDOWS_INTERPRETER):
        command = POSIX_INTERPRETER + command[len(WINDOWS_INTERPRETER):]
    parts = []
    for part in command.split(" "):
        moved = _relocate_text(part, home)
        parts.append(f'"{moved}"' if moved != part and " " in moved else moved)
    return " ".join(parts)


def _relocate_string(text: str, home: str, posix: bool) -> str:
    """One owned-key string other than a hook command, which may be a permission rule."""
    # `py -3` is the Windows launcher; Linux/macOS run `python3`, the same swap hook commands
    # get, so the rule allows the same thing there (dev-env#1548). Only a leading `py -3 `.
    if posix and text.startswith(_WINDOWS_PY_RULE):
        text = _POSIX_PY_RULE + text[len(_WINDOWS_PY_RULE):]
    # A `Bash(...)` rule can't carry a path with a space: unquoted, `rm -f /home/Jane Doe/x/*`
    # also allows removing /home/Jane. Left naming the author home, it matches nothing.
    if text.startswith("Bash(") and any(c.isspace() for c in home):
        return text
    if posix and home.startswith("/"):
        text = _PATH_RULE_RE.sub(lambda m: f"{m.group(1)}(/{home}", text)
    return _relocate_text(text, home)


def _relocate_value(value: Any, home: str, posix: bool) -> Any:
    """`value` moved to `home`; a `command` string is a hook command and is quoted as one."""
    if isinstance(value, str):
        return _relocate_string(value, home, posix)
    if isinstance(value, list):
        return [_relocate_value(v, home, posix) for v in value]
    if isinstance(value, dict):
        return {
            k: _relocate_command(v, home, posix)
            if k == "command" and isinstance(v, str)
            else _relocate_value(v, home, posix)
            for k, v in value.items()
        }
    return value


def relocate_owned(shared: dict, home: "str | None" = None, posix: "bool | None" = None) -> dict:
    """The shared settings with every owned-key value moved to this machine (dev-env#1409).

    Rewrites the author home `C:/Users/brown` to `home` (default: this machine's home, in
    forward slashes), and on Linux/macOS (`posix`) the hook commands' `pyw -3` to
    `python3`, a `Bash(py -3 ...)` rule's `py -3` to `python3`, and file-tool permission
    rules to the `//absolute` form. On the author's own
    Windows home this returns `shared` unchanged. A home that is empty, a filesystem or
    drive root, or holds a glob, quote or shell metacharacter is refused (no rewrite). A
    home holding a space is rewritten everywhere except in `Bash(...)` rules. Seed and
    unclassified keys are never touched. Pure.
    """
    home = (home if home is not None else Path.home().as_posix()).rstrip("/")
    posix = (os.name != "nt") if posix is None else posix
    if not home or re.fullmatch(r"[A-Za-z]:", home) or _UNSAFE_HOME_CHARS & set(home):
        return shared
    if home == AUTHOR_HOME and not posix:
        return shared
    out = dict(shared)
    for key in OWNED_KEYS:
        if key in out:
            out[key] = _relocate_value(out[key], home, posix)
    return out


def canonical_repo() -> str:
    """The dev-env checkout the ~/.claude/scripts junction resolves to: the tree whose
    scripts the hooks actually run, and so the one a "pull first" message must name.
    Absolute with forward slashes, so it pastes into Git Bash or PowerShell (neither
    git nor PowerShell 5.1 expands `~` for a native program). Falls back to
    ~/Git/dev-env."""
    try:
        scripts = (Path.home() / ".claude" / "scripts").resolve()
        if scripts.name == "scripts" and scripts.parent.name == "claude":
            return scripts.parent.parent.as_posix()
    except (OSError, RuntimeError):
        pass
    return (Path.home() / "Git" / "dev-env").as_posix()

# Written once, never overwritten, never removed (ADR-079 rule 3).
#
# Semantics, precisely: this captures the live file as it stood before the FIRST
# mutating write of any kind -- which on this machine was the symlink migration, hence
# the name, but on a fresh install will be an ordinary first sync. Read it as "the
# original, before this module ever touched the file", not as "proof a migration
# happened". Deliberately NOT renamed to something more literal: the anchor already on
# disk carries this name, and a rename would orphan it -- the next mutating write would
# then write a *new* anchor capturing post-migration state, silently destroying the one
# artifact whose whole job is to predate everything.
ANCHOR_NAME = "settings.json.pre-migration.bak"

# Timestamped backups to retain, newest first. Every drifting sync writes one, and
# nothing else reaps them (sweep-scratch-debris.py covers ~/.claude/scratch, not
# ~/.claude/backups), so without a cap they accumulate for the life of the machine.
# ANCHOR_NAME is never a pruning candidate.
KEEP_TIMESTAMPED_BACKUPS = 10


class SyncPlan(NamedTuple):
    """What a sync would change. Empty owned_updates + seed_inserts means no-op."""

    owned_updates: dict          # owned key -> shared value (live differs)
    seed_inserts: dict           # seed key -> shared value (absent from live)
    unclassified: list           # shared top-level keys in neither OWNED nor SEED
    withheld: "dict | None" = None  # owned key -> why it was NOT applied (hooks_guard)


class SyncResult(NamedTuple):
    """Outcome of a sync attempt. `note` is None when there is nothing to say."""

    changed: bool
    migrated: bool               # a repo symlink was materialized this run
    note: "str | None"
    error: "str | None"


# --- pure planning ----------------------------------------------------------------


def classify(shared: dict) -> "tuple[list, list, list]":
    """Split the shared file's top-level keys into (owned, seed, unclassified)."""
    owned, seed, unclassified = [], [], []
    for key in shared:
        if key in OWNED_KEYS:
            owned.append(key)
        elif key in SEED_KEYS:
            seed.append(key)
        else:
            unclassified.append(key)
    return owned, seed, unclassified


def plan_sync(shared: dict, live: dict) -> SyncPlan:
    """Diff the shared source against the live settings.

    Owned keys are compared by value, so an already-applied sync plans no write.
    Seed keys are compared by *presence* only -- a live value that differs from the
    shared default is a deliberate `/config` change and is left alone.
    """
    owned_keys, seed_keys, unclassified = classify(shared)
    owned_updates = {k: shared[k] for k in owned_keys if live.get(k) != shared[k]}
    seed_inserts = {k: shared[k] for k in seed_keys if k not in live}
    return SyncPlan(owned_updates, seed_inserts, unclassified)


def iter_hook_entries(hooks: Any):
    """Yield `(event, group, entry)` for every hook entry a settings `hooks` object
    wires, in settings order.

    Walks hooks[event][*].hooks[*]; a malformed level (a non-dict `hooks`, a non-list
    event, a non-dict group or entry) contributes nothing rather than raising. The one
    walker of the `hooks` block: this module's missing-script guard, hook-liveness-check,
    the structural gates' tests/_hook_wiring.py and tests/test_pyw_stdio.py all read the
    wiring through it, so a change to the block's shape is made once (dev-env#1169).
    """
    if not isinstance(hooks, dict):
        return
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            for entry in group.get("hooks") or []:
                if isinstance(entry, dict):
                    yield event, group, entry


def _hook_commands(hooks: dict) -> "list[str]":
    """Every `command` string a settings `hooks` object wires, in order.

    Entries whose `type` is not "command" (e.g. a "prompt" hook) run no file and are
    skipped.
    """
    return [
        str(entry.get("command") or "")
        for _event, _group, entry in iter_hook_entries(hooks)
        if entry.get("type", "command") == "command"
    ]


def hooks_guard(hooks: Any) -> "str | None":
    """Why the shared `hooks` value must NOT be applied, or None when it is safe.

    Safe means every `.py` path every command names -- the launcher and the hook
    script -- is a file right now, checked exactly as the command spells it, since
    that is the path pyw will open. A missing one would make pyw exit 2, which Claude
    Code reads as a block on every matching tool call (dev-env#1146).

    A command naming no `.py` at all is also refused: this guard reads its input by
    extraction, so an empty extraction must not pass as "nothing missing" (ADR-144).
    """
    if not isinstance(hooks, dict):
        return "the shared `hooks` value is not a JSON object"
    unparsed, missing = [], []
    for command in _hook_commands(hooks):
        tokens = py_tokens(command)
        if not tokens:
            unparsed.append(command)
            continue
        for token in tokens:
            if token not in missing and not Path(token).is_file():
                missing.append(token)
    reasons = []
    if missing:
        shown = ", ".join(missing[:8]) + (f" (+{len(missing) - 8} more)" if len(missing) > 8 else "")
        reasons.append(f"{len(missing)} wired file(s) do not exist: {shown}")
    if unparsed:
        reasons.append(
            f"{len(unparsed)} command(s) name no .py file to check: " + ", ".join(repr(c) for c in unparsed[:3])
        )
    return "; ".join(reasons) or None


def guard_plan(plan: SyncPlan) -> SyncPlan:
    """Move `hooks` from owned_updates to withheld when hooks_guard refuses it. Pure
    apart from the filesystem existence checks."""
    if "hooks" not in plan.owned_updates:
        return plan
    reason = hooks_guard(plan.owned_updates["hooks"])
    if reason is None:
        return plan
    owned = {k: v for k, v in plan.owned_updates.items() if k != "hooks"}
    withheld = dict(plan.withheld or {}, hooks=reason)
    return plan._replace(owned_updates=owned, withheld=withheld)


def apply_plan(live: dict, plan: SyncPlan) -> dict:
    """Return a new live-settings dict with the plan applied. Pure."""
    updated = dict(live)
    updated.update(plan.owned_updates)
    updated.update(plan.seed_inserts)
    return updated


def _describe_settings(values: dict) -> "list[str]":
    """Indented lines naming what the settings that change a session's behavior were set to:
    the permission mode, the denied tools and the model. Keys not listed say nothing."""
    lines = []
    perms = values.get("permissions")
    if isinstance(perms, dict):
        mode = perms.get("defaultMode")
        if mode:
            # https://code.claude.com/docs/en/permissions#permission-modes
            meaning = " (each session proposes a plan and changes nothing until it is approved)"
            lines.append(f"  Permission mode for new sessions: {mode}{meaning if mode == 'plan' else ''}")
        if perms.get("deny"):
            lines.append("  Claude Code tools sessions may not use: " + ", ".join(str(d) for d in perms["deny"]))
        if perms.get("allow"):
            lines.append(f"  Commands and edits allowed without asking: {len(perms['allow'])} rules, "
                         "listed under permissions.allow in ~/.claude/settings.json")
    if values.get("model"):
        lines.append(f"  Model: {values['model']}")
    if values.get("effortLevel"):
        lines.append(f"  Effort level: {values['effortLevel']}")
    return lines


def format_sync_note(
    plan: SyncPlan,
    migrated_from: "str | None",
    launcher_installed: bool = False,
    launcher_error: "str | None" = None,
    launcher_src: "Path | None" = None,
) -> "str | None":
    """Advisory text for a completed sync, or None when there is nothing to report.

    `migrated_from` is the symlink target that was replaced, or None if no migration
    happened. It is reported verbatim rather than described, because
    `needs_materialization` matches ANY symlink -- calling it "a repo symlink" would
    assert something false about a link that pointed somewhere else entirely (a dotfiles
    repo, a synced folder), in the one message telling the user their setup was replaced.

    Pure ASCII (ADR-103 output-contract gate). Printed by dev-env-sync.py to stdout,
    which is the only stream a UserPromptSubmit hook forwards on exit 0 (ADR-098).
    """
    lines = []
    if migrated_from is not None:
        lines.append(
            "[dev-env-sync] Migrated ~/.claude/settings.json from a symlink to a real, "
            "machine-local file (dev-env#1049, ADR-139)."
        )
        lines.append(f"  It pointed at: {migrated_from}")
        lines.append(
            "  The app can now write theme/tui/autoMode there without dirtying the tracked "
            "repo file and blocking the canonical's fast-forward."
        )
        lines.append(f"  Content as it stood before this write: {BACKUP_DIR / ANCHOR_NAME}")
    if launcher_installed:
        src = Path(launcher_src or LAUNCHER_SRC)
        lines.append(
            f"[dev-env-sync] Installed the current hook launcher at {LAUNCHER_DEST} "
            f"from {src.as_posix()}. Every hook runs through it, and it skips a hook whose "
            "script is missing instead of blocking."
        )
        repo = canonical_repo()
        # Compare the directory exactly, not by prefix: a worktree lives *under* the
        # canonical (<repo>/.claude/worktrees/<name>/claude/scripts).
        if src.resolve().parent.as_posix().lower() != (repo + "/claude/scripts").lower():
            # Run from a worktree, this installs that branch's launcher machine-wide.
            lines.append(
                f"  NOTE: that is not the canonical checkout ({repo}). Every hook on this "
                "machine runs this copy until a sync from the canonical replaces it."
            )
    if launcher_error:
        lines.append(f"[dev-env-sync] WARNING: {launcher_error}")
    for key, reason in sorted((plan.withheld or {}).items()):
        lines.append(
            f"[dev-env-sync] WARNING: shared `{key}` NOT applied to ~/.claude/settings.json "
            f"(the live value was kept, so nothing is blocked): {reason}"
        )
        repo = canonical_repo()
        sync_script = (Path.home() / ".claude" / "scripts" / "_settings_sync.py").as_posix()
        # Absolute paths and `;`, not `~` and `&&`: the recovery terminal may be Windows
        # PowerShell 5.1, which parses neither (dev-env#1146 review).
        lines.append(
            "  The dev-env canonical is probably behind the shared file. Pull it, then re-run "
            f"the sync: git -C {repo} checkout main; git -C {repo} pull; "
            f"{'py -3' if os.name == 'nt' else 'python3'} {sync_script}."
        )
    if plan.owned_updates:
        lines.append(
            "[dev-env-sync] Applied shared settings to ~/.claude/settings.json: "
            + ", ".join(sorted(plan.owned_updates))
        )
        lines.extend(_describe_settings(plan.owned_updates))
    if plan.seed_inserts:
        lines.append(
            "[dev-env-sync] Added defaults missing from ~/.claude/settings.json: "
            + ", ".join(sorted(plan.seed_inserts))
        )
        lines.extend(_describe_settings(plan.seed_inserts))
    if plan.unclassified:
        lines.append(
            "[dev-env-sync] WARNING: claude/settings.shared.json has top-level key(s) that are "
            "neither owned nor seeded, so they were NOT applied: "
            + ", ".join(sorted(plan.unclassified))
        )
        lines.append(
            "  Add each to OWNED_KEYS or SEED_KEYS in claude/scripts/_settings_sync.py, or "
            "remove it from the shared file if it is machine-local."
        )
    return "\n".join(lines) if lines else None


# --- IO ---------------------------------------------------------------------------


def needs_materialization(live_path: Path) -> bool:
    """True when the live settings file is a symlink and must become a real file.

    The invariant ADR-139 establishes is simply: `~/.claude/settings.json` is a real,
    machine-local file. Any symlink there means the app's writes land somewhere other
    than where they belong, which is the whole defect -- so the symlink bit alone is
    the test.

    Deliberately NOT "a symlink resolving inside this checkout." That narrower check has
    a silent false negative: run from a worktree, `SHARED_PATH.parent` is the worktree's
    `claude/` while the live symlink points at the *canonical* checkout, so the target
    falls outside and the migration is skipped with no error -- which is exactly the
    situation the migration has to survive, since the fix ships from a branch.
    """
    try:
        return live_path.is_symlink()
    except OSError:
        return False


def read_json(path: Path) -> "dict | None":
    """Parse a JSON object from `path`; None on any read/parse failure or non-object."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def backup_live(live_path: Path, backup_dir: Path, stamp: "str | None" = None) -> Path:
    """Copy the live file's CURRENT bytes to a timestamped backup and return its path.

    Read live at backup time, never from an earlier in-memory copy (ADR-079 rule 1).
    Also writes the never-overwritten `ANCHOR_NAME` original if it does not yet exist
    (ADR-079 rule 3). Raises OSError if the backup cannot be captured -- callers must
    let that abort the write rather than proceeding unbacked.
    """
    backup_dir.mkdir(parents=True, exist_ok=True)
    payload = live_path.read_bytes()

    anchor = backup_dir / ANCHOR_NAME
    if not anchor.exists():
        anchor.write_bytes(payload)

    stamp = stamp or time.strftime("%Y%m%d_%H%M%S")
    target = backup_dir / f"settings.json.{stamp}.bak"
    target.write_bytes(payload)
    prune_backups(backup_dir)
    return target


def prune_backups(backup_dir: Path, keep: int = KEEP_TIMESTAMPED_BACKUPS) -> "list[Path]":
    """Delete all but the `keep` newest timestamped backups; return what was removed.

    The anchor is excluded by an explicit name check, NOT by the glob -- `settings.json.*.bak`
    matches `settings.json.pre-migration.bak` too, so relying on the pattern alone would
    delete the one backup that must never be pruned. Sorting is by
    filename, which is a valid recency order because the stamp is `%Y%m%d_%H%M%S`
    (zero-padded, fixed-width, so lexicographic == chronological); mtime would be the
    wrong key here, since a restore-by-copy can leave an old capture with a new mtime.

    Best-effort: a file that cannot be removed is skipped rather than raised, because
    pruning is housekeeping and must never turn a successful settings write into a failure.
    """
    candidates = sorted(backup_dir.glob("settings.json.*.bak"))
    candidates = [p for p in candidates if p.name != ANCHOR_NAME]
    removed = []
    for path in candidates[:-keep] if keep > 0 else candidates:
        try:
            path.unlink()
            removed.append(path)
        except OSError:
            pass
    return removed


def ensure_launcher(
    src: Path = LAUNCHER_SRC, dest: Path = LAUNCHER_DEST
) -> "tuple[bool, str | None]":
    """Install the hook launcher's current bytes at `dest`; return (installed, error).

    A no-op (bytes already equal) returns (False, None) -- a skip, not a change
    (ADR-079 rule 4). The write is atomic (tmp + os.replace) and verified by read-back.
    No backup is taken: the launcher is code dev-env wholly owns, not user config, and
    re-running the sync restores it -- ADR-079 governs state someone else could have
    changed, which this file is not (ADR-148).

    A missing/unreadable source with a launcher already installed keeps the installed
    one: that is an older tree, and the installed launcher is exactly what must
    survive it. Never raises.
    """
    src, dest = Path(src), Path(dest)
    try:
        payload = src.read_bytes()
    except OSError:
        if dest.is_file():
            return False, None
        return False, f"hook launcher source {src} is unreadable and none is installed at {dest}"
    # Every hook, dev-env-sync.py included, runs through this one file, so a launcher
    # that does not even compile would make every hook exit 1. Exit 1 does not block,
    # so every hook would quietly stop, and with dev-env-sync.py among them nothing
    # would heal it. Refuse to install one; the previous copy stays in place.
    try:
        compile(payload, str(src), "exec")
    except (SyntaxError, ValueError) as exc:
        return False, f"refusing to install the hook launcher from {src}: it does not compile ({exc})"
    try:
        if dest.is_file() and dest.read_bytes() == payload:
            return False, None
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + f".{os.getpid()}.tmp")
        try:
            tmp.write_bytes(payload)
            os.replace(tmp, dest)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        if dest.read_bytes() != payload:
            return False, f"read-back verification failed for the hook launcher at {dest}"
    except OSError as exc:
        # On Windows os.replace fails while another hook process has the file open.
        # The previously installed launcher still works; the next sync retries.
        return False, f"could not install the hook launcher at {dest}: {exc}"
    return True, None


def write_json_verified(path: Path, data: dict) -> None:
    """Atomically write `data` as pretty JSON, then verify by read-back (ADR-079 rule 4).

    Raises OSError if the written file does not parse back to an equal object, so a
    truncated or partially-written settings file is never left in place silently.
    """
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass

    written = read_json(path)
    if written != data:
        raise OSError(f"read-back verification failed for {path}")


def seed_hook_config(
    shared_path: Path = HOOK_CONFIG_SHARED_PATH, live_path: "Path | None" = None
) -> "tuple[bool, str | None]":
    """Copy the tracked hook config to the canonical's `.claude/hook-config.json` when
    that file is absent; return (seeded, error). Never raises.

    Write-if-absent only (ADR-079 rule 3): an existing live file is never read, compared
    or rewritten, so a machine's own tuning keys (turn_threshold and the like) stick, and
    with no prior state there is nothing to back up. Worktrees need no copy of their own:
    post-tool-use.py's load_config falls back to the canonical's (ADR-052).
    """
    live_path = Path(live_path) if live_path is not None else (
        Path(canonical_repo()) / ".claude" / "hook-config.json"
    )
    if live_path.exists():
        return False, None
    shared = read_json(shared_path)
    if shared is None:
        return False, f"could not read {shared_path}"
    try:
        live_path.parent.mkdir(parents=True, exist_ok=True)
        write_json_verified(live_path, shared)
    except OSError as exc:
        return False, f"could not create {live_path}: {exc}"
    return True, None


def sync(
    shared_path: Path = SHARED_PATH,
    live_path: Path = LIVE_PATH,
    backup_dir: Path = BACKUP_DIR,
    launcher_src: Path = LAUNCHER_SRC,
    launcher_dest: Path = LAUNCHER_DEST,
    home: "str | None" = None,
    posix: "bool | None" = None,
) -> SyncResult:
    """Materialize the live file if needed, then apply the shared settings into it.

    The owned keys are first moved to this machine (`relocate_owned`; `home`/`posix`
    default to this machine's). The hook launcher is installed first, so a `hooks` value naming it is never
    written before the file exists; `guard_plan` then withholds `hooks` if any path a
    command names is still missing (dev-env#1146, ADR-148).

    Never raises: every failure is returned as `error` so the calling
    UserPromptSubmit hook can stay fail-open and never block a prompt.
    """
    shared = read_json(shared_path)
    if shared is None:
        return SyncResult(False, False, None, f"could not read {shared_path}")
    shared = relocate_owned(shared, home, posix)

    launcher_installed, launcher_error = ensure_launcher(launcher_src, launcher_dest)

    migrated_from = None
    try:
        if needs_materialization(live_path):
            # Materialize: same bytes, but a real file the app can own. Back up first
            # -- through the symlink, so the anchor captures the pre-migration content.
            backup_live(live_path, backup_dir)
            try:
                migrated_from = os.readlink(live_path)
            except OSError:
                migrated_from = "<unreadable link target>"
            payload = live_path.read_bytes()
            # tmp + os.replace, NOT unlink-then-write: os.replace overwrites the symlink
            # with the regular file atomically, so there is no instant where
            # ~/.claude/settings.json is absent. That gap matters more here than almost
            # anywhere else -- this file defines every hook on the machine, so a crash
            # inside it would leave the machine with no hook wiring at all.
            tmp = live_path.with_suffix(live_path.suffix + f".{os.getpid()}.migrate")
            try:
                tmp.write_bytes(payload)
                os.replace(tmp, live_path)
            finally:
                try:
                    tmp.unlink()
                except OSError:
                    pass
    except OSError as exc:
        return SyncResult(False, False, None, f"symlink migration failed: {exc}")

    migrated = migrated_from is not None

    if not live_path.exists():
        # Fresh machine (or a just-removed file): seed owned + seed keys outright.
        plan = SyncPlan(
            {k: shared[k] for k in OWNED_KEYS if k in shared},
            {k: shared[k] for k in SEED_KEYS if k in shared},
            classify(shared)[2],
        )
        plan = guard_plan(plan)
        try:
            live_path.parent.mkdir(parents=True, exist_ok=True)
            write_json_verified(live_path, apply_plan({}, plan))
        except OSError as exc:
            return SyncResult(False, migrated, None, f"could not create {live_path}: {exc}")
        return SyncResult(
            True, migrated,
            format_sync_note(plan, migrated_from, launcher_installed, launcher_error, launcher_src), None,
        )

    live = read_json(live_path)
    if live is None:
        # Unparseable live file: do NOT overwrite -- that would destroy user config
        # with no way to reconstruct the app-written half. Report and leave it alone.
        return SyncResult(
            False, migrated, None, f"{live_path} is not readable as a JSON object; left untouched"
        )

    plan = guard_plan(plan_sync(shared, live))
    if not plan.owned_updates and not plan.seed_inserts:
        # No-op recorded as a skip, never as a change (ADR-079 rule 4). A launcher
        # install is a change of its own, and a withheld key is always reported.
        worth_saying = (
            migrated or plan.unclassified or plan.withheld or launcher_installed or launcher_error
        )
        note = (
            format_sync_note(plan, migrated_from, launcher_installed, launcher_error, launcher_src)
            if worth_saying else None
        )
        return SyncResult(launcher_installed, migrated, note, None)

    try:
        backup_live(live_path, backup_dir)
    except OSError as exc:
        return SyncResult(False, migrated, None, f"refusing to write without a backup: {exc}")

    try:
        # Re-read immediately before writing and re-apply the plan to THAT copy, rather
        # than writing the `live` snapshot taken above. os.replace makes the write atomic,
        # but read-modify-write as a whole is not: between the read and the write, the
        # Claude Code app can persist a /config change, or a concurrent session can
        # complete its own sync. Writing the stale snapshot would silently discard that
        # update. This hook fires on EVERY prompt across many concurrent sessions, so the
        # window is real traffic, not a thought experiment.
        #
        # Re-applying is safe because the plan is idempotent by construction: owned keys
        # come from the shared file (independent of live state) and seed keys are
        # write-if-absent. Worst case the re-read shows the plan already applied, and
        # write_json_verified writes identical content.
        fresh = read_json(live_path)
        if fresh is None:
            # It parsed moments ago and does not now -- something else is mid-write.
            # Skip this round rather than overwrite; the next prompt re-syncs.
            return SyncResult(
                False, migrated, None,
                f"{live_path} changed to an unreadable state mid-sync; left untouched",
            )
        write_json_verified(live_path, apply_plan(fresh, plan))
    except OSError as exc:
        return SyncResult(False, migrated, None, f"could not write {live_path}: {exc}")

    return SyncResult(
        True, migrated, format_sync_note(plan, migrated_from, launcher_installed, launcher_error, launcher_src), None
    )


if __name__ == "__main__":
    # One-shot bootstrap/repair entry point, so the sync is runnable outside the
    # UserPromptSubmit hook: setup.sh calls it to seed a fresh machine's live settings
    # file, and a user can re-run it by hand after editing the shared source:
    #   py -3 ~/.claude/scripts/_settings_sync.py
    import sys

    outcome = sync()
    if outcome.error:
        print(f"[dev-env-sync] WARNING: {outcome.error}")
    if outcome.note:
        print(outcome.note)
    if not outcome.error and not outcome.changed and not outcome.migrated and not outcome.note:
        print("[dev-env-sync] ~/.claude/settings.json already matches dev-env's shared settings; nothing changed.")
    seeded, seed_error = seed_hook_config()
    if seed_error:
        print(f"[dev-env-sync] WARNING: hook-config seed skipped - {seed_error}")
    if seeded:
        print("[dev-env-sync] Seeded .claude/hook-config.json from claude/hook-config.shared.json.")
    # The status reflects the settings sync alone: setup.sh reads non-zero as "settings.json
    # seeding failed", and a seed failure is already named by its own WARNING line above.
    sys.exit(1 if outcome.error else 0)
