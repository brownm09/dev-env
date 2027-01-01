#!/usr/bin/env python3
"""Claude Code PreToolUse hook — blocks git-mutating Bash commands run directly
in a repo's canonical (non-worktree) checkout.

Problem: two Claude Code sessions both working directly in the same canonical
checkout (no worktree involved) can collide — one session's `git checkout`
silently thrashes HEAD out from under the other, scrambling commit attribution
or (in the near-miss case) risking a stale-branch PR reverting the other
session's already-merged work. A shared checkout also shares and can exhaust
the GitHub API rate limit. See dev-env#453 for the two motivating incidents
(2026-07-01, both in career-playbook) and the rate-limit finding.

This hook is the inverse complement of ADR-024's
`pre-tool-use-worktree-path-check.py`, which covers "session IS in a worktree,
writes escape to the canonical root." This one covers the previously-uncovered
case: "session is NOT in a worktree at all, mutates the canonical root
directly" — a case ADR-024's hook is a complete no-op for, since it only fires
on Write/Edit/NotebookEdit and only when cwd matches the worktree pattern.

Also fires for the PowerShell tool (dev-env#620): registered under both the
Bash and PowerShell PreToolUse matchers in settings.json, since PowerShell is
an equally sanctioned way to run mutating git/gh commands in this environment
— everything below applies identically to a PowerShell-invoked command.

Logic (cheapest checks first — no subprocess spawn unless a mutating segment
is actually found):
  1. Read stdin JSON. Fail open (exit 0) on anything unparseable, a missing or
     empty `cwd`, or a tool_name that is neither `Bash` nor `PowerShell`.
     Exit 0 in a cloud session (`CLAUDE_CODE_REMOTE=true`, dev-env#1545): each
     one runs in its own virtual machine, so no other session shares its clones.
  2. Note whether `cwd` matches a worktree path pattern — either
     `.../.claude/worktrees/<name>` or the sibling-directory
     `.../<repo>-worktrees/<name>` (dev-env#760) — AND is confirmed a *live*,
     registered worktree — not merely a path that looks like one (dev-env#749: an
     orphaned worktree directory, its `.git` link missing or broken, still
     matches the pattern textually, so shape alone is not trusted; see
     `_is_live_worktree()`). A live worktree cwd is out of scope for an
     *ambient* mutation (a mutating verb targeting the worktree itself is fine —
     ADR-024's hook covers that surface), but is NOT an unconditional early
     exit: a command that redirects a mutating verb at a *canonical* checkout
     via `-C`/`--git-dir`/`--work-tree` (dev-env#576) is still evaluated below.
     A live worktree cwd whose command carries no such redirect exits 0
     cheaply, preserving the zero-friction in-worktree path. A cwd that only
     LOOKS worktree-shaped but isn't live falls through to the same
     canonical-root resolution an ordinary non-worktree cwd gets.
  3. Split the command into logical segments via the shared
     `_hookio.split_top_level(cmd, split_pipe=True)` engine (dev-env#511,
     ADR-050 Amendment 7) — a quote/subshell/heredoc-aware stack parser, not
     a plain regex split (`split_pipe=True` since a mutating git invocation
     can appear after a pipe, e.g. `echo msg | git commit -F -`). This means:
       - `&&`/`||`/`;`/`\n`/`|` characters inside a single- or double-quoted
         string (e.g. `git log --grep="foo && git checkout -b evil"`) are
         never mistaken for segment boundaries — the prior plain-regex
         splitter had no quote-tracking and would misclassify a command like
         this harmless `git log` search as a `checkout`.
       - A `$(...)` command substitution — including a heredoc fed to it,
         e.g. the `gh issue create --body "$(cat <<'EOF' ... EOF)"` idiom
         this repo's own CLAUDE.md documents extensively for
         git-commit-message heredocs — is opaque: its entire span, heredoc
         body included, stays inside whichever segment contains it and never
         produces its own spurious segment. This generalizes the former
         dev-env#481 fix (which only recognized the exact
         `$(cat <<MARKER...)` shape via a dedicated regex) to any heredoc
         inside any `$(...)`.
       - A *bare* (non-command-substitution) heredoc body is likewise
         skipped as one opaque span rather than split line-by-line on `\n`
         — closing a previously untested version of the same #481 gap: a
         body line that itself *begins* with a mutating verb (e.g.
         `git status <<EOF` / `git commit --amend` / `EOF`) would otherwise
         become its own segment and be misclassified as a real invocation.
     Two redirect shapes are handled specially, scanned per-segment after
     segmentation:
       - A bare `cd <path>` in a segment persists for the rest of the shell
         invocation (that's what `&&`-chaining a `cd` means), so every segment
         from that point on is out of scope — its real execution directory is
         unknown, not `cwd`. A mutating segment BEFORE the first `cd` is still
         evaluated normally (order-sensitive; dev-env#762 review — fixed a
         regression where ANY `cd` anywhere, including one after a mutating
         segment, cleared the whole command). (A `cd` *into* a canonical root
         is still a v1 gap — see the module-level coverage note below.)
       - `git -C <path>` / `git --git-dir=<path>` / `git --work-tree=<path>`
         redirect a single git invocation at another repo. As of dev-env#576
         these are no longer merely skipped: `_parse_git_prefix()` captures the
         target dir (from the segment's first physical line only — see
         `_first_line()` — so a heredoc body that merely *mentions* `-C` cannot
         inject one), and step 6 resolves it and applies the same canonical-root
         check to the *target* as to cwd. A redirect at a worktree, at the
         carve-out-exempt engineering-journal checkout
         (`_REDIRECT_TARGET_ALLOWLIST`), or at a path git can't resolve is not
         blocked.
  4. Classify each remaining segment, anchored at the segment start (not a
     substring match — the career-playbook #442 heredoc-mention lesson: a
     mutating verb merely *mentioned* inside a heredoc body or prose must not
     trigger). If no segment is mutating, exit 0 — nothing here needs a git
     subprocess at all.
  5. If the `ALLOW_CANONICAL_MUTATE=1` override token appears as a genuine
     leading prefix on the command or on one of its split-out segments (not
     merely mentioned as a substring anywhere, e.g. inside a commit message
     argument or inside a `$(...)`/heredoc span — step 3's opacity applies
     identically here), exit 0 — a deliberate, visible human override.
  6. For an *ambient* (no-redirect) mutating segment, resolve the git toplevel
     for `cwd` via `git -C <cwd> rev-parse --show-toplevel`. For a *redirect*
     mutating segment, resolve each captured target dir the same way. Neither
     resolved root is trusted as canonical purely "by construction" any more
     (dev-env#774): each is confirmed via `_is_confirmed_worktree_root()` —
     `git worktree list --porcelain` membership, not path shape — and blocked
     iff it is NOT a confirmed linked worktree and NOT on the carve-out.
     Fail open if git can't resolve a path at all (not a repo, git missing,
     timeout).
  7. Exit 2 with a blocking JSON `{"reason": ...}` naming the matched command,
     the canonical root, why it's dangerous, and the two remedies (isolate via
     a worktree, or override).

Mutating verbs blocked: checkout (branch switch or `-b`; a bare
`git checkout <path>` with no `--` is conservatively treated as a possible
branch argument and blocked — use `git checkout -- <path>` for file restores),
switch, commit, merge, rebase, reset, cherry-pick, revert, stash pop/apply,
branch -d/-D, and pull *except* when the same segment also contains
`--ff-only` (fast-forwarding a canonical checkout to origin/main is the
common, safe sync operation and must stay zero-friction). Also blocked (added
dev-env#558, ADR-071 Amendment 1): `gh pr merge` carrying `-d`/`--delete-branch`
— that flag makes `gh` check out the base branch and delete the local branch
locally, the exact same silent-HEAD-thrash harm model reached through a `gh`
invocation instead of a `git` verb.

Explicitly NOT blocked (must stay zero-friction): status, log, diff, show,
fetch, branch --show-current, rev-parse, ls-tree, blame, remote -v, plain
`git branch` (no -d/-D), `git stash list`/`show`, `git checkout -- <path>`,
`git pull --ff-only`, a bare `gh pr merge` or `gh pr merge --squash` (no
delete-branch flag — merges only remotely via the GitHub API, touches no
local state), and anything non-git/non-gh. Plain Read/Grep/Glob against a
canonical checkout is untouched entirely since this hook only matches
Bash/PowerShell.

Coverage note: a `git -C`/`--git-dir`/`--work-tree` redirect *into* a canonical
root from elsewhere (e.g. from a worktree's Bash,
`git -C C:/Users/brown/Git/dev-env checkout -b foo`) IS now caught (dev-env#576,
ADR-071 Amendment 2), except when the target resolves to the carve-out-exempt
engineering-journal checkout (see `_REDIRECT_TARGET_ALLOWLIST`). Still deferred
(v1): a bare `cd <path>` *into* a canonical root — a `cd` takes the whole
command out of scope because a later segment's real execution directory is then
unknown, so `cd C:/Users/brown/Git/dev-env && git checkout -b foo` from
elsewhere is not caught. That still requires deliberate, visible authorship
rather than the silent default-cwd collision #453 documents, so leaving it
uncovered remains an acceptable deferral — extend if it recurs in practice
(same incremental-hardening precedent as ADR-024's own orphan-liveness
addendum). This deferral extends symmetrically to PowerShell's `Set-Location`/
`sl` (dev-env#620, ADR-071 Amendment 4): `_CD_RE` recognizes only the literal
`cd` token, so `Set-Location C:/Users/brown/Git/dev-env; git checkout -b foo`
is not recognized as a cd-redirect either — but it reaches the SAME already-
accepted gap, not a new one, since `git checkout -b foo` there would then be
evaluated as an *ambient* mutation against cwd (the worktree it actually ran
from), not the true post-Set-Location target. See dev-env#620's follow-up
issue for the remaining PowerShell-specific parsing gaps this PR does not
close.

A worktree-shaped cwd is now confirmed LIVE before being trusted (dev-env#749,
ADR-071 Amendment 3): a `.claude/worktrees/<name>` or `<repo>-worktrees/<name>`
path whose `.git` link is missing/broken, or whose git-resolved toplevel
doesn't match itself, is no longer exempted — it falls through to the same
canonical-root resolution an ordinary cwd gets, so an orphaned worktree
directory that git resolves up to a real canonical checkout is correctly
blocked rather than silently trusted. See `_is_live_worktree()`. Recognizing
the sibling-directory convention alongside the nested one is dev-env#760;
liveness confirmation itself needed no change to support it, since
`_is_live_worktree()` operates on whatever `worktree_root` string it is given,
regardless of shape.

An already git-RESOLVED root (`_blockable_ambient_root()`/`_blockable_redirect_root()`'s
own `root` parameter, as opposed to the raw client-supplied `cwd` the paragraph above
covers) is likewise no longer exempted on path shape alone (dev-env#774): a genuine,
INDEPENDENTLY-CLONED canonical checkout (a real `git clone`/`git init`, never a
`git worktree add`) that happens to sit at a worktree-shaped path is exposed to the exact
same dev-env#453 collision as any other canonical, so `_is_confirmed_worktree_root()` asks
git directly — via `git worktree list --porcelain` — whether the resolved root is actually
a LINKED (non-canonical) entry of its own repository, rather than trusting a path-shape
regex to say so from the path string alone. The shared `_worktree_canon.is_worktree_path()`
shape check (dev-env#510) is retained only as that function's fail-open backstop for when
git can't answer at all.

Stdin JSON shape (PreToolUse):
  {
    "hook_event_name": "PreToolUse",
    "tool_name": "Bash",  # or "PowerShell"
    "tool_input": {"command": "..."},
    "session_id": "...",
    "cwd": "..."
  }
"""
import _winsubp  # noqa: F401  -- suppress console windows on Windows
import json
import os
import re
import shlex
import subprocess
import sys

from _hookio import is_absolute_path, load_hook_input, read_command, SHELL_TOOLS, split_top_level
from _worktree_topology import find_worktree_by_path, parse_worktree_porcelain
import _gh_rest
import _hookutil
import _journal_canon
import _worktree_canon

# The worktree-path regexes this hook needs are single-sourced in
# `_worktree_canon.py` (dev-env#510) — the same module ADR-024's
# `pre-tool-use-worktree-path-check.py` also consumes, so the worktree-location
# convention (`.claude/worktrees/<name>` nested / `<repo>-worktrees/<name>`
# sibling, dev-env#760; a bare `<repo>-<suffix>` with no `-worktrees` marker,
# e.g. `dev-env-188`, is still not covered — ambiguous from the path string
# alone) lives in one place across all consumers, and the two former local
# copies here can no longer drift from it:
#
#   - `_worktree_root_from_cwd()` (the raw-cwd anchor `_is_live_worktree()`
#     liveness-checks) reads the full worktree ROOT via
#     `_worktree_canon.worktree_root_from_path()` — the nested-tried-first,
#     anchored whole-match its former local `_NESTED_WORKTREE_ROOT_RE` /
#     `_SIBLING_WORKTREE_ROOT_RE` produced. Nested is tried first so a nested
#     worktree created inside a sibling-convention worktree resolves to its own
#     (deeper) root, not the outer sibling stealing a shallower match (dev-env#760).
#   - `_is_confirmed_worktree_root()`'s fail-open backstop asks the boolean
#     `_worktree_canon.is_worktree_path()` (its former unanchored
#     `_WORKTREE_RE.search`) whether an already git-RESOLVED root is
#     worktree-shaped — only when `git worktree list` can't answer at all, so a
#     genuine independent canonical clone at a worktree-shaped path is confirmed
#     via git membership first, shape only as a last resort (dev-env#774; see
#     `_is_confirmed_worktree_root`'s docstring).
#
# Both callers only ever pass an ABSOLUTE path (a client-supplied cwd, or a git
# `--show-toplevel`), for which the shared functions return exactly what the
# former local regexes did — see `_worktree_canon`'s docstrings and
# `test_worktree_canon.py`'s equivalence pins.

# The sole override token. A genuine leading prefix on a command/segment (not
# a substring appearing anywhere, e.g. inside a commit message) bypasses the
# block — see the anchored check in `_has_override()` below.
OVERRIDE_TOKEN = "ALLOW_CANONICAL_MUTATE=1"

# Git-level redirect flags that retarget a git invocation at ANOTHER repo:
#   -C <dir>              run as if git were started in <dir>
#   --git-dir[=| ]<dir>   use <dir> as the git dir (its worktree top is the
#                         parent when <dir> ends in a `.git` segment)
#   --work-tree[=| ]<dir> use <dir> as the working tree
# `_parse_git_prefix()` both skips these as git-level options AND captures the
# dir, so main() can resolve it and apply the canonical-root check to the
# *target*, not just cwd — the dev-env#576 extension of the original cwd-only
# check. Both the `=` and space value forms are handled (`-C` has only the space
# form; git does not accept `-C=<dir>`). A bare `cd <path>` is still handled
# separately in find_mutating_segments() — it persists across the rest of the
# command, not just the segment it appears in.
_GIT_REDIRECT_FLAGS = ("-C", "--git-dir", "--work-tree")

# PERMANENT carve-out (dev-env#576, corrected dev-env#747): a redirect target
# whose resolved canonical toplevel exactly matches one of these (separator-
# and case-normalized) paths is NOT blocked, even though it is a canonical
# (non-worktree) checkout. The engineering-journal canonical checkout is the
# shared tree the documented stub workflow mutates via
# `git -C <journal> checkout/commit/pull` on every PR open/merge (global
# CLAUDE.md Engineering Journal section + ADR-066); blocking that automated
# path would force ALLOW_CANONICAL_MUTATE=1 onto it — untenable.
# This carve-out is permanent by design, not a stopgap: the Stub file
# workflow's whole premise is one shared canonical every concurrent session
# reaches via `-C` instead of a per-session worktree (see claude/CLAUDE.md ->
# Engineering Journal -> Stub file workflow). dev-env#346 is a narrower,
# unrelated case (only the biweekly-retro routine's own report-writing step)
# and does not remove this carve-out — a prior version of this comment cited
# #346 as if it would; see dev-env#747, the correctly-scoped issue for the
# actual worktree-locking bug (a worktree squatting draft/YYYY-MM-DD instead
# of the canonical mutating it — the inverse of what THIS hook guards
# against), and ADR-105's pre-tool-use-journal-draft-worktree-guard.py, the
# new hook that closes that gap.
#
# Matched by exact absolute path, not a bare basename (review finding on
# dev-env#576/PR#584): a basename-only match would exempt ANY canonical
# checkout anywhere on disk that happens to be named "engineering-journal",
# not just this one. The global CLAUDE.md already hardcodes this exact path
# for this single-machine tool ("Repo path: C:/Users/brown/Git/engineering-
# journal"), so hardcoding it here too is consistent with, not a new
# departure from, the rest of this codebase's conventions.
#
# The real path is overridable via CANONICAL_MUTATE_GUARD_JOURNAL_PATH solely
# so the end-to-end test suite can point this at a disposable temp directory
# instead of the developer's actual engineering-journal checkout — a test
# must never create or resolve toplevel-detection against the real one.
# Constant + normalization now single-sourced in _journal_canon.py (dev-env#982,
# ADR-133) — three other hooks duplicated this identical pattern.
_REDIRECT_TARGET_ALLOWLIST = frozenset({
    _journal_canon.normalize_journal_path(
        _journal_canon.resolve_journal_path("CANONICAL_MUTATE_GUARD_JOURNAL_PATH")
    )
})

# `cd <path>` at the start of a segment (after stripping leading env-var
# assignments — see `_strip_leading_env`). Compiled once; reused by both the
# cd-scan loop in classify() and anywhere else that needs to detect a cd.
_CD_RE = re.compile(r"^\s*cd(?:\s|$)")

# A git invocation at the start of a segment (after stripping leading env-var
# assignments) — captures the rest of the command (the subcommand + its
# args) for verb classification in is_mutating_segment().
_GIT_INVOCATION_RE = re.compile(r"^git(?:\.exe)?\s+(.*)$", re.IGNORECASE)

# A `gh` invocation at the start of a segment (after stripping leading env-var
# assignments) — captures the rest of the command for classification in
# is_mutating_gh_segment(). Mirrors _GIT_INVOCATION_RE's shape exactly; `gh`
# is a distinct binary from `git`, so this is a separate regex rather than a
# shared one.
_GH_INVOCATION_RE = re.compile(r"^gh(?:\.exe)?\s+(.*)$", re.IGNORECASE)

# Standalone flag tokens on a `gh pr merge` invocation that make it mutate
# LOCAL state (checks out the base branch, deletes the local branch) rather
# than merging purely via the GitHub API. See is_mutating_gh_segment().
_GH_DELETE_BRANCH_FLAGS = {"-d", "--delete-branch"}

# Single source of truth for the ALWAYS-mutating git verbs (dev-env#514) — a
# verb here mutates working-tree/branch/history state unconditionally, so it is
# blocked in a canonical checkout with no further token inspection. The
# CONDITIONAL verbs are deliberately NOT in this set: `checkout` (a `--` file
# restore is allowed), `stash` (only pop/apply mutate), `branch` (only -d/-D/
# --delete), and `pull` (only without --ff-only) each keep their own guarded
# branch in is_mutating_segment() below, since they mutate only under a specific
# flag/subcommand. The module docstring's "Mutating verbs blocked:" section is
# the authoritative prose narrative; the mirrors in claude/CLAUDE.md,
# docs/adr/071-*.md, and docs/REFERENCE.md are kept self-contained by the
# reference-doc convention (dev-env#683) rather than stripped to pointers —
# update this set + the docstring when the verb list changes, then propagate to
# those three.
_ALWAYS_MUTATING_VERBS = frozenset({
    "switch", "commit", "merge", "rebase", "reset", "cherry-pick", "revert",
})

# Git-level options that can precede the actual subcommand (git's own option
# grammar, not the subcommand's) — e.g. `git -c gc.auto=0 stash pop` or
# `git --no-optional-locks stash apply`. `-c <name>=<value>` takes a
# space-separated value token; the rest are flags with no separate value token.
# The redirect flags `-C`/`--git-dir`/`--work-tree` (see `_GIT_REDIRECT_FLAGS`)
# are handled in `_parse_git_prefix()` alongside these — it both skips them (so
# the real verb still lands at tokens[0]) and captures their target dir for
# main()'s canonical-root check (dev-env#576). They are kept in a separate
# constant because, unlike these, their value is not discarded.
_GIT_LEVEL_FLAG_NO_VALUE = {"--no-optional-locks", "--no-pager", "-p", "--paginate", "--bare"}
_GIT_LEVEL_FLAG_WITH_VALUE = {"-c"}

# Leading env-var assignments (VAR=val VAR2=val2 ...) that may precede the
# actual command in a segment — stripped before verb classification so
# `ALLOW_CANONICAL_MUTATE=1 git checkout -b foo` still classifies on `git`.
_LEADING_ENV = re.compile(r"^\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*")


def _strip_leading_env(segment: str) -> str:
    return _LEADING_ENV.sub("", segment, count=1)


def _expand_home(value: str) -> str:
    """Expand a leading `~`, `$HOME` or `${HOME}` the way bash would before git runs.
    The hook reads the raw command, so `git -C ~/Git/<repo>` (the form the instructions
    use, dev-env#1587) would otherwise reach `git -C` unexpanded, fail to resolve, and
    fail open."""
    for prefix in ("${HOME}", "$HOME"):
        if value == prefix or value.startswith(prefix + "/"):
            value = "~" + value[len(prefix):]
            break
    return os.path.expanduser(value)


def _normalize_redirect_dir(flag: str, value: str) -> str:
    """Normalize a redirect flag's value to a directory suitable for
    `git -C <dir> rev-parse --show-toplevel`.

    `-C`/`--work-tree` already name a working-tree directory. `--git-dir`
    points at the git dir itself; when it ends in a `.git` segment the
    working-tree top is its parent (`/repo/.git` -> `/repo`), and a bare `.git`
    means the git dir sits in cwd so the worktree top is cwd (`.`). Any other
    `--git-dir` shape is passed through unchanged and left to rev-parse.
    """
    value = _expand_home(value)
    if flag == "--git-dir":
        trimmed = value.replace("\\", "/").rstrip("/")
        if trimmed.lower().endswith("/.git"):
            return trimmed[: -len("/.git")] or value
        if trimmed.lower() == ".git":
            return "."
        return value
    return value


def _parse_git_prefix(tokens: list):
    """Consume a leading run of git-level options, returning
    `(redirect_dirs, remaining_tokens)`.

    `remaining_tokens[0]` is the real subcommand verb (or the list is empty).
    `redirect_dirs` holds every `-C`/`--git-dir`/`--work-tree` directory value
    seen (in `=` or space form), each normalized via `_normalize_redirect_dir`.

    Supersedes the older `_skip_git_level_flags`: it walks the same
    `-c <v>` / `--no-optional-locks` / `--no-pager` / `-p` / `--paginate` /
    `--bare` options so the actual subcommand still lands at index 0 for verb
    classification — PLUS the redirect flags, which the old code left for a
    separate `_REDIRECT_RE` segment-skip that never resolved the target
    (dev-env#576).
    """
    redirect_dirs = []
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        # redirect flags, space form: `-C <dir>`, `--git-dir <dir>`, `--work-tree <dir>`
        if tok in _GIT_REDIRECT_FLAGS:
            if i + 1 < n:
                redirect_dirs.append(_normalize_redirect_dir(tok, tokens[i + 1]))
                i += 2
            else:
                i += 1  # dangling flag with no value — nothing to capture
            continue
        # redirect flags, `=` form: `--git-dir=<dir>`, `--work-tree=<dir>`
        # (`-C=<dir>` is not valid git syntax, so only the long flags have it)
        matched_eq = False
        for flag in ("--git-dir", "--work-tree"):
            if tok.startswith(flag + "="):
                redirect_dirs.append(_normalize_redirect_dir(flag, tok.split("=", 1)[1]))
                i += 1
                matched_eq = True
                break
        if matched_eq:
            continue
        if tok in _GIT_LEVEL_FLAG_WITH_VALUE:
            i += 2  # flag + its value token
            continue
        if tok in _GIT_LEVEL_FLAG_NO_VALUE:
            i += 1
            continue
        break
    return redirect_dirs, tokens[i:]


def _tokenize(rest: str) -> list:
    """Split `rest` into shell-style tokens, quote-aware — so a redirect value
    containing whitespace (e.g. `-C "C:/Program Files/repo"`) is captured as
    one token instead of shattering across several (review finding on
    dev-env#576/PR#584: the prior plain `.split()` let a quoted, space-bearing
    `-C`/`--git-dir`/`--work-tree` target silently defeat the new block).

    Falls back to a plain whitespace split on unbalanced quoting rather than
    raising: `rest` is only ever a segment's first PHYSICAL line
    (`_first_line()`), so a real multi-line heredoc/command-substitution span
    (e.g. `git commit -m "$(cat <<'EOF' ...)"`) truncates mid-quote right here
    — `shlex.split` correctly raises `ValueError` on that truncated line, and
    falling back to `.split()` preserves the existing, tested "heredoc commit
    still classifies as mutating" behavior instead of crashing the hook.
    """
    try:
        return shlex.split(rest, posix=True)
    except ValueError:
        return rest.split()


def _git_rest_tokens(segment: str):
    """Tokens after `git` on the segment's first physical line, or None if the
    (env-stripped) segment isn't a git invocation.

    Shared by `is_mutating_segment()` and `_segment_redirect_dirs()` so both see
    identical tokenization — and both restricted to the first physical line via
    `_first_line()`, so a heredoc/`$(...)` body can neither inject a spurious
    mutating verb nor a spurious `-C`/`--git-dir`/`--work-tree` redirect.
    """
    stripped = _strip_leading_env(segment).strip()
    m = _GIT_INVOCATION_RE.match(_first_line(stripped))
    if not m:
        return None
    rest = m.group(1).strip()
    if not rest:
        return None
    return _tokenize(rest)


def _first_line(segment: str) -> str:
    """Return `segment`'s own first physical line.

    A segment's git invocation and its flags only ever appear on this line —
    `split_top_level` (dev-env#511) can return a segment spanning multiple
    physical lines when a heredoc/`$(...)` span is part of it (that's the
    point of its opacity: the span stays inside the segment rather than being
    split out), and everything after that first line is heredoc/command-
    substitution BODY data, never additional invocation syntax.

    Used via `_git_rest_tokens()` by both `is_mutating_segment()` and
    `_segment_redirect_dirs()` below, so neither can be tricked by body text
    that happens to look like a mutating verb/flag or a
    `-C`/`--git-dir`/`--work-tree` redirect: `_GIT_INVOCATION_RE` is
    `$`-anchored with no `re.DOTALL`, so without this it fails to match a
    multi-line segment at all (a real `git commit -m "$(cat <<'EOF' ...)"` —
    this repo's own documented commit-message idiom — was silently classified
    as non-mutating). Capturing the redirect dir from only the first line
    (rather than an unanchored search over the whole segment) is likewise what
    stops a commit whose heredoc body merely *mentions* "git -C /somewhere" as
    prose from being wrongly read as redirected to another repo. Adding
    `re.DOTALL` to `_GIT_INVOCATION_RE` instead would trade the first false
    negative for a different one — heredoc/subshell body words leaking into the
    stash pop/apply and checkout `--` token scans below (e.g. a read-only
    `git stash list` heredoc body that happens to say "please apply this later"
    would wrongly block on "apply").
    """
    return segment.split("\n", 1)[0]


def is_mutating_segment(segment: str) -> bool:
    """True if `segment` (after stripping leading env-var assignments) is a
    git invocation whose verb mutates working-tree/branch/history state.

    Anchored at the start of the (env-stripped) segment — a mention of one of
    these verbs later in the string (e.g. inside a commit message argument)
    does not trigger; only the actual invoked git subcommand does. Only the
    segment's first physical line is examined — see `_first_line()`.
    """
    tokens = _git_rest_tokens(segment)
    if not tokens:
        return False
    # Consume git-level options (incl. -C/--git-dir/--work-tree redirects) so
    # the real verb lands at tokens[0]. This is also what lets a redirected
    # invocation like `git -C <path> checkout` be recognized as mutating at all
    # (dev-env#576) and fixes the prior `git --work-tree=<path> commit`
    # misclassification, where the leading flag was mistaken for the verb.
    _redirect_dirs, tokens = _parse_git_prefix(tokens)
    if not tokens:
        return False
    verb = tokens[0].lower()

    # Always-mutating verbs are single-sourced in _ALWAYS_MUTATING_VERBS
    # (dev-env#514); the conditional verbs (checkout / stash / branch / pull)
    # each keep their own guarded branch below.
    if verb in _ALWAYS_MUTATING_VERBS:
        return True

    if verb == "checkout":
        # `git checkout -- <path>` is a file restore, not a branch switch —
        # explicitly allowed. Anything else (bare path, branch name, `-b`) is
        # conservatively treated as a possible branch argument and blocked.
        if "--" in tokens[1:]:
            return False
        return True

    if verb == "stash":
        # Scan all remaining tokens for the subcommand, not just tokens[1] —
        # a stash-level flag can precede pop/apply, e.g. `git -c gc.auto=0
        # stash pop`, `git --no-optional-locks stash apply`, or
        # `git stash --quiet pop`, pushing the real subcommand off a fixed
        # tokens[1] position. Every other verb branch here already scans
        # tokens[1:] for its flags — make stash consistent rather than
        # trusting a fixed position (a prior version checked only tokens[1]
        # and silently let flag-prefixed stash pop/apply through unblocked).
        return any(t.lower() in ("pop", "apply") for t in tokens[1:])

    if verb == "branch":
        # Plain `git branch` (list) or `git branch <name>` (create, no switch)
        # is read-only/non-collision-prone and stays zero-friction. Only the
        # delete flags mutate in the way #453 is about.
        return any(t in ("-d", "-D", "--delete") for t in tokens[1:])

    if verb == "pull":
        # Fast-forward-only pull is the common, safe canonical-checkout sync
        # operation and must stay zero-friction; any other pull mutates.
        return "--ff-only" not in tokens[1:]

    return False


def is_mutating_gh_segment(segment: str) -> bool:
    """True if `segment` is a `gh pr merge` invocation carrying -d/--delete-branch.

    `gh pr merge --help` documents `-d, --delete-branch: Delete the local and
    remote branch after merge` — run from the branch it's merging, this must
    check out the base branch and delete the local branch locally (a checked-
    out branch can't be deleted), which is the exact same silent
    local-HEAD-thrash harm model `is_mutating_segment()` already blocks for
    `git checkout`/`git branch -d`, just reached through a `gh` invocation
    instead of a literal `git` verb (dev-env#558). A bare `gh pr merge` (no
    delete-branch flag) merges only remotely via the GitHub API and touches no
    local state at all, so it must stay unblocked — mirrors the zero-friction
    treatment `is_mutating_segment()` gives plain `git branch <name>` (create,
    no switch) and `git checkout -- <path>` (no branch/HEAD movement).

    Anchored at the start of the (env-stripped) segment's first physical line
    only (`_strip_leading_env()` + `_first_line()`, exactly like
    `is_mutating_segment()`) — a heredoc/`$()` body merely *mentioning*
    "gh pr merge -d" as prose (e.g. a commit message describing this fix) must
    not trigger, the same career-playbook #442 lesson `is_mutating_segment()`
    already observes. Deliberately does NOT special-case a `--repo owner/repo`
    flag on `gh pr merge -d` — matches this hook's own established
    "block when in doubt" judgment call for a bare `git checkout <path>`.
    """
    stripped = _strip_leading_env(segment).strip()
    m = _GH_INVOCATION_RE.match(_first_line(stripped))
    if not m:
        return False
    rest = m.group(1).strip()
    if not rest:
        return False

    tokens = rest.split()
    if len(tokens) < 2 or tokens[0].lower() != "pr" or tokens[1].lower() != "merge":
        return False

    # Cobra boolean flags also accept an explicit-value form (`--delete-branch=true`),
    # not just the bare `-d`/`--delete-branch` most invocations actually use — a token
    # equality check alone would miss it (review finding on dev-env#558/PR #560). An
    # explicit `=false`/`=0`/`=no` is a genuine opt-out (no local mutation at all) and
    # must NOT be treated as mutating -- only the prefix match, not the flag's value,
    # was the gap.
    for t in tokens[2:]:
        if t in _GH_DELETE_BRANCH_FLAGS:
            return True
        if t.startswith("--delete-branch="):
            value = t.split("=", 1)[1].strip().lower()
            if value not in ("false", "0", "no"):
                return True
    return False


def _segment_redirect_dirs(segment: str) -> list:
    """The `-C`/`--git-dir`/`--work-tree` directory hints on a git segment's
    first physical line (`_first_line()`, via `_git_rest_tokens()`, so a
    heredoc/`$(...)` body mention can't inject a spurious redirect). Returns
    `[]` for a non-git segment or a git segment with no redirect flag.
    """
    tokens = _git_rest_tokens(segment)
    if not tokens:
        return []
    dirs, _rest = _parse_git_prefix(tokens)
    return dirs


def find_mutating_segments(cmd: str, segments: list = None) -> list:
    """Return an ordered list of mutating-segment descriptors, or `[]`.

    Segments come from the shared `_hookio.split_top_level(cmd,
    split_pipe=True)` engine (dev-env#511, ADR-050 Amendment 7) — see that
    function's own docstring for exactly how it splits (quote/subshell/
    heredoc-aware, not a plain regex) and the module docstring's step 3 above
    for the consequences specific to this hook. *segments*, when already
    computed by the caller (`main()` passes the same list it hands
    `_has_override()`, avoiding a redundant re-parse of `cmd` per Bash call),
    is used as-is; otherwise it is computed here.

    Each descriptor is `{"segment": <stripped str>, "redirect_dirs": [<dir>...]}`:
      - `redirect_dirs == []`  -> the segment mutates the *ambient* repo (cwd's);
        `main()` blocks it iff cwd is a canonical (non-worktree) root — the
        original pre-#576 behavior.
      - `redirect_dirs != []`  -> the segment redirects at another repo via
        `-C`/`--git-dir`/`--work-tree`; `main()` resolves each dir and blocks
        iff any resolves to a canonical (non-worktree) root that isn't
        carve-out-exempt (dev-env#576).

    Pure/offline by construction: extracting the dirs is string work; the git
    subprocess that resolves them to canonical roots is deliberately the
    CALLER's (`main()`'s) job, so the pure-function test layer never shells
    out. A bare `cd <path>` in a segment persists across the REST of the
    shell invocation (that's what `&&`-chaining a `cd` means), so every
    segment from that point on has an unknown real execution directory and is
    excluded — order-sensitively: a mutating segment appearing BEFORE the
    first `cd` still executed in the known, original `cwd`, and is still
    evaluated normally. The cd check runs against the env-stripped segment
    (same helper `is_mutating_segment` uses) so `FOO=1 cd /tmp && git
    checkout -b x` is still recognized as a cd-redirect.

    Order-sensitivity fix (dev-env#762 review): earlier scanned ALL segments
    for a `cd` first and returned `[]` for the WHOLE command the instant any
    segment matched, regardless of position — so a mutating segment that came
    BEFORE a later, unrelated `cd` was incorrectly cleared too. Confirmed as a
    real, exploitable regression introduced by this PR's own `{`-as-split-
    trigger addition to `_hookio.split_top_level`: `git checkout main; if ($?)
    { cd C:/repo }` (the PowerShell conditional-chain idiom this PR adds
    support for) now segments `cd C:/repo }` as its own top-level segment,
    which matched the old whole-command escape and silently un-blocked the
    preceding `git checkout main` — the exact dev-env#453 collision this hook
    exists to prevent. (The identical order-insensitivity already existed for
    a plain `git checkout main; cd C:/repo` semicolon chain even before this
    PR; fixing it order-sensitively closes both shapes at once rather than
    special-casing the newly-exposed one.)
    """
    if segments is None:
        segments = split_top_level(cmd, split_pipe=True)
    out = []
    for seg in segments:
        if _CD_RE.match(_strip_leading_env(seg)):
            break  # cd persists across the REST of the command -- only prior segments are known-safe to evaluate
        if is_mutating_segment(seg) or is_mutating_gh_segment(seg):
            out.append({"segment": seg.strip(), "redirect_dirs": _segment_redirect_dirs(seg)})
    return out


def classify(cmd: str, segments: list = None):
    """First mutating segment string in `cmd`, or None if none found.

    Compatibility wrapper over `find_mutating_segments()` for tests and direct
    callers that only need the matched segment text. cwd-agnostic and offline:
    "mutating" here means "contains a mutating git/gh verb", NOT "blockable" —
    whether a match is actually blocked depends on cwd- and redirect-target
    resolution, which is `main()`'s job (`main()` calls `find_mutating_segments`
    directly so it can inspect each segment's redirect dirs).
    """
    matches = find_mutating_segments(cmd, segments)
    return matches[0]["segment"] if matches else None


def _has_override(cmd: str, segments: list = None) -> bool:
    """True if the override token is a genuine leading prefix on some
    segment of `cmd` — not merely a substring appearing anywhere (e.g. inside
    a commit message: `git commit -m "ALLOW_CANONICAL_MUTATE=1 was
    mentioned"` must NOT bypass the block). Uses the same
    `_hookio.split_top_level(cmd, split_pipe=True)` segmenting `classify()`
    uses, so the override is recognized in exactly the positions a real shell
    would treat it as an env-var assignment: at the very start of the
    command, or at the start of any top-level segment — and, symmetrically
    with `classify()`, never inside a quoted string or a `$(...)`/heredoc
    span (e.g. documentation prose showing the override syntax inside a `gh
    issue create --body "$(cat <<'EOF' ... EOF)"` argument must not bypass
    the block for an unrelated real mutating segment elsewhere in the same
    command).

    *segments*, when already computed by the caller, is used as-is (see
    `classify()`'s matching parameter) — avoids re-parsing `cmd` a second
    time in `main()`, which always calls this right after `classify()` on the
    same command. Tests and other direct callers can keep passing just `cmd`.
    """
    if segments is None:
        segments = split_top_level(cmd, split_pipe=True)
    for seg in segments:
        stripped = seg.strip()
        if stripped == OVERRIDE_TOKEN or stripped.startswith(OVERRIDE_TOKEN + " "):
            return True
    return False


def _resolve_git_toplevel(cwd: str):
    """Return git's worktree top-level for `cwd`, or None if git can't resolve
    it (not a repo, git missing, timeout, non-zero exit, or an illegal path) —
    the fail-open path.

    `cwd` here is either the payload's own `cwd` or a resolved redirect
    target dir (dev-env#576) — the latter is command-string-derived, so it is
    far less constrained than a harness-provided cwd. A value containing a
    null byte makes `subprocess.run`'s `Popen` raise `ValueError: embedded
    null character` rather than a `FileNotFoundError`/`OSError`; that case is
    caught here too so an unusual (if unrealistic) redirect value fails open
    like every other unresolvable path instead of crashing the hook (review
    finding on dev-env#576/PR#584 — this contract was safe when the only
    caller was the harness-provided cwd, but is not automatically safe now
    that a second, command-derived caller exists).
    """
    try:
        result = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError, ValueError):
        return None
    if result.returncode != 0:
        return None
    top = result.stdout.strip()
    return top or None


def _memoized_toplevel(path: str, cache: dict):
    """`_resolve_git_toplevel(path)`, memoized in `cache` (path -> resolved
    toplevel-or-None).

    Lets `main()` share a single resolution per distinct path across every
    caller that needs it for the same command — in particular,
    `_is_live_worktree()`'s own `git_toplevel()` call (passed in as
    `lambda path: _memoized_toplevel(path, toplevel_cache)`) and the ambient
    branch's later resolution of the identical `cwd` both land in the same
    `cache` dict, so the narrow case where cwd is worktree-shaped with a
    `.git` link present but git resolves it to a different root (not live)
    spawns `git rev-parse` at most once instead of once per caller — the two
    calls necessarily agreed anyway, since neither cwd nor repo state changes
    between them (dev-env#758). Also used directly for redirect-dir
    resolution via `_blockable_redirect_root()`, unifying what used to be two
    separate memoization schemes (that function's own `toplevel_cache`
    handling and `main()`'s separate `cwd_root`/`cwd_root_resolved` pair) into
    one.
    """
    if path not in cache:
        cache[path] = _resolve_git_toplevel(path)
    return cache[path]


def _normalize_path(path: str) -> str:
    """Worktree-liveness path-identity comparison (`_is_live_worktree()` below) --
    unrelated to, but algorithmically identical to, `_journal_canon.normalize_journal_path()`.
    Delegates rather than re-implementing, so the two independent hand-written copies this
    file used to carry can't drift apart (dev-env#982 review). Kept as a locally-named thin
    wrapper, not inlined away, since this file's own liveness call sites reference it by
    this name and it predates the journal-canon extraction."""
    return _journal_canon.normalize_journal_path(path)


def _worktree_root_from_cwd(cwd: str):
    """Return the worktree ROOT of `cwd` (up through and including the
    `.claude/worktrees/<name>` or `<repo>-worktrees/<name>` segment), or None if `cwd`
    isn't anchored inside one. Cheap, pure string work — no subprocess.

    Delegates to the shared `_worktree_canon.worktree_root_from_path()` (dev-env#510),
    which tries the nested convention before the sibling one for the same reason the
    former local regexes did. Kept as a thin named wrapper so `main()`'s call site and
    this hook's test suite (`test_worktree_root_from_cwd_*`) reference a stable local name.
    """
    return _worktree_canon.worktree_root_from_path(cwd)


def _is_live_worktree(
    worktree_root: str,
    cwd: str,
    *,
    path_isfile=os.path.isfile,
    git_toplevel=_resolve_git_toplevel,
) -> bool:
    """True if `worktree_root` is a live, registered git worktree — not an
    orphaned directory that merely LOOKS like one (dev-env#749).

    An orphaned worktree directory (its `.git` link file missing or broken,
    e.g. left behind after an incomplete `git worktree add`/`remove`) still
    textually matches the worktree-path convention (`_worktree_root_from_cwd`
    returns a non-None root for it).
    When git is asked to resolve such a directory, it walks up the filesystem
    tree looking for a `.git` and lands
    on the CANONICAL repo instead — live-confirmed on dev-env#630: an orphaned
    worktree with no `.git` resolved `git rev-parse --show-toplevel` straight
    to the canonical checkout, giving that session fully unguarded ambient
    mutate access to it.

    Adapted from `pre-tool-use-worktree-path-check.py`'s own
    `_worktree_is_live()`/`_normalize()` (ADR-024's dev-env#328 addendum,
    which fixed the identical bug shape in that sibling hook five weeks
    earlier) — copied rather than imported, per this codebase's convention of
    tolerating duplication through two consumers before extracting a shared
    module (see `_worktree_topology.py`'s own docstring and ADR-093's
    Maintainability section). `git_toplevel` defaults to this file's own
    `_resolve_git_toplevel`, which already has a more defensive except-tuple
    (adds `ValueError` for null-byte paths, dev-env#576/PR#584) than the
    sibling's copy.

    Two signals, cheapest first:
      1. The `.git` link file must exist at worktree_root, as a FILE (a real
         worktree's `.git` is always a `gitdir: ...` pointer file, never a
         directory). An orphaned dir has lost it entirely — caught without
         spawning git. `os.path.isfile`, not `os.path.exists` (review finding,
         dev-env#760): a genuine canonical checkout (a real clone, `.git` a
         directory) that merely happens to sit at a worktree-shaped path would
         otherwise pass this signal and be wrongly treated as a live worktree —
         `exists` can't tell a `.git` file from a `.git` directory, only
         `isfile` can.
      2. git's resolved top-level for `cwd` must equal worktree_root. Mainly
         catches a resolution mismatch (e.g. cwd resolving up to the canonical
         root, or to an unrelated repo). NOTE (review finding, dev-env#749):
         this does NOT reliably catch the subtler orphan mode where the `.git`
         link file is present but its target inside
         `<canonical>/.git/worktrees/<name>` was independently pruned — git
         typically errors in that state rather than walking up, so
         `git_toplevel` returns None and signal 2 falls through to the
         transient-failure branch below (treated as live). That's harmless
         here: the same None also makes main()'s own `_resolve_git_toplevel(cwd)`
         resolve to nothing blockable, so every path still converges on
         fail-open — but it means this pruned-gitdir orphan mode is NOT
         actually detected by this function, despite earlier revisions of this
         docstring claiming it was.

    If git cannot run at all (returns None) but the `.git` link is present,
    treat the worktree as live — a transient git failure must not widen this
    hook's block surface to a directory it otherwise has no reason to
    distrust.

    Unlike the sibling hook (which BLOCKS on a non-live worktree, since any
    write there risks landing on the wrong tree), a non-live result here just
    disables the shape-only exemption in main() — cwd then falls through to
    this hook's own normal canonical-root resolution, guarded by
    `_blockable_ambient_root()` below, consistent with the file's existing
    fail-open philosophy.

    Keep this function in sync with the sibling's `_worktree_is_live()` if its
    liveness logic ever changes — the two are deliberately parallel copies
    (see the duplication-convention note above), just under different names.
    """
    if not path_isfile(os.path.join(worktree_root, ".git")):
        return False
    top = git_toplevel(cwd)
    if top is None:
        return True
    return _normalize_path(top) == _normalize_path(worktree_root)


def _is_allowlisted_root(root: str) -> bool:
    """True if `root` (a resolved canonical toplevel) is on the temporary
    redirect-target carve-out — currently only the engineering-journal
    canonical checkout. See `_REDIRECT_TARGET_ALLOWLIST`.

    Matches the whole path normalized via `_journal_canon.normalize_journal_path()`
    (`os.path.normcase(os.path.normpath(...))` — platform-native separators, lowercased
    on Windows), not just the last path segment — a basename-only match would exempt any
    canonical checkout anywhere on disk that happens to share that directory name (review
    finding on dev-env#576/PR#584). Contract corrected dev-env#982 review: previously
    described as "`/` separators" here, which stopped being true once the shared
    normalization (backslash-preserving on Windows) replaced the old
    `.replace("\\","/")`-based scheme.
    """
    normalized = _journal_canon.normalize_journal_path(root)
    return normalized in _REDIRECT_TARGET_ALLOWLIST


def _resolve_worktree_list(root: str):
    """Return `git -C <root> worktree list --porcelain`, parsed via the shared
    `_worktree_topology.parse_worktree_porcelain`, or None if git can't resolve
    it (not a repo, git missing, timeout, non-zero exit, or an illegal path).

    `root` here is always an ALREADY `git rev-parse`-resolved toplevel (see
    `_resolve_git_toplevel`/`_memoized_toplevel`), so this call succeeding is
    the expected common case — the None branch is a defensive fail-open
    backstop for git becoming unavailable between the two calls, not a path
    exercised on every invocation. Same defensive except-tuple as
    `_resolve_git_toplevel` (dev-env#576/PR#584's `ValueError` addition for a
    null-byte path applies identically here, since `root` can itself be a
    command-string-derived redirect target). The parse call is inside the same
    `try` (dev-env#774 review finding) so a future change to `parse_worktree_porcelain`
    can't accidentally let a parse failure escape this function's fail-open
    contract, even though it is pure string splitting with no known raise path today.
    """
    try:
        result = subprocess.run(
            ["git", "-C", root, "worktree", "list", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode != 0:
            return None
        return parse_worktree_porcelain(result.stdout)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError, ValueError):
        return None


def _memoized_worktree_list(root: str, cache: dict):
    """`_resolve_worktree_list(root)`, memoized in `cache` (root -> parsed-list-or-None).

    A separate cache from `_memoized_toplevel`'s — different subprocess,
    different return shape (a list of dicts, not a string) — but the same
    one-dict-per-Bash-call sharing convention (dev-env#758): a command
    resolving the same root's worktree membership from both
    `_blockable_ambient_root` and `_blockable_redirect_root` (unlikely in
    practice, but not precluded) spawns at most one `git worktree list` per
    distinct root.
    """
    if root not in cache:
        cache[root] = _resolve_worktree_list(root)
    return cache[root]


def _is_confirmed_worktree_root(root: str, cache: dict) -> bool:
    """True if `root` (an already git-resolved toplevel) is confirmed, via
    `git worktree list --porcelain` membership, to be a LINKED (non-canonical)
    worktree of its repository — not merely a path that LOOKS worktree-shaped
    (dev-env#774 gap (a)).

    A genuine, INDEPENDENTLY-CLONED canonical checkout that happens to sit at
    a worktree-shaped path (e.g. `<repo>-worktrees/<name>`, or the nested
    `.claude/worktrees/<name>` shape) is its own repository's sole/first
    (canonical) `git worktree list` entry — never a linked one, since it was
    never created via `git worktree add` — so this correctly classifies it as
    canonical (blockable) regardless of what its path string looks like.

    Two distinct "can't fully confirm" states get two DIFFERENT fallbacks
    (review finding, dev-env#774 — the original implementation collapsed both
    into the same path-shape-regex fallback, which for a worktree-shaped `root`
    silently returns "confirmed a worktree" — the OPPOSITE of the "fail toward
    blockable" this docstring documents):
      - Git can't answer AT ALL (`worktrees` is empty/None) — genuinely no
        signal. Falls back to the path-shape check (the shared
        `_worktree_canon.is_worktree_path()`, dev-env#510) — matches
        this hook's existing fail-open philosophy elsewhere (e.g.
        `_resolve_git_toplevel`'s own None-on-failure contract): a backstop,
        not the primary signal, per dev-env#774's "replace (or backstop)"
        framing.
      - Git answers, but `root` matches NO entry at all (should not happen,
        since `root` was itself resolved from this same repo moments earlier,
        but not asserted) — this is actual, specific evidence `root` is not a
        registered worktree of the repository git just described, stronger
        than "no signal at all." Returns `False` (not confirmed a linked
        worktree, i.e. blockable) directly, matching the conservative
        direction this docstring intends.
    """
    worktrees = _memoized_worktree_list(root, cache)
    if not worktrees:
        return _worktree_canon.is_worktree_path(root)
    entry = find_worktree_by_path(worktrees, root, normalize=_normalize_path)
    if entry is None:
        return False
    return _normalize_path(entry["path"]) != _normalize_path(worktrees[0]["path"])


def _blockable_redirect_root(redirect_dirs: list, cwd: str, toplevel_cache: dict, worktree_list_cache: dict):
    """Resolve each `-C`/`--git-dir`/`--work-tree` dir hint and return the first
    that lands on a canonical (non-worktree) root NOT on the carve-out, or None.

    A dir that resolves to a worktree (target is itself isolated — fine), to a
    carve-out-exempt root (the journal), or that git can't resolve at all
    (fail-open) is skipped. This is the git-subprocess half that
    `find_mutating_segments()` deliberately leaves to the caller.

    A non-absolute `d` is resolved against `cwd` (the command's OWN cwd, from
    the PreToolUse payload) before being handed to `_resolve_git_toplevel` —
    without this, `git -C <relative-dir> ...` would run against the hook
    SCRIPT's own process cwd (whatever directory it happens to be launched
    from), which has no relationship to the Bash command's actual working
    directory, silently missing a relative redirect into a canonical root
    (review finding on dev-env#576/PR#584). `git rev-parse --show-toplevel`
    canonicalizes any `..`/`.` segments in the joined path itself, so no
    extra normalization is needed here.

    `toplevel_cache` memoizes resolved-path -> toplevel across the whole
    command (one dict per Bash call, shared by every call from the same
    `main()` invocation) so a command repeating the same redirect target
    across several `&&`-chained segments spawns at most one `git rev-parse`
    per distinct resolved path rather than one per occurrence (review finding
    on dev-env#576/PR#584 — a crafted worst case spawned 15 subprocesses for
    one command before this memoization). Delegated to the shared
    `_memoized_toplevel()` helper (dev-env#758), the same one `main()` uses
    for cwd's own resolution — one memoization scheme, one cache dict, for
    every path this hook ever resolves in a single command. `worktree_list_cache`
    is the equivalent cache for `_is_confirmed_worktree_root`'s own
    `git worktree list` calls (dev-env#774) — a separate dict, since it caches
    a different subprocess's output shape.
    """
    for d in redirect_dirs:
        resolved = d if is_absolute_path(d) else os.path.join(cwd, d)
        root = _memoized_toplevel(resolved, toplevel_cache)
        # _is_allowlisted_root (pure string comparison) checked BEFORE
        # _is_confirmed_worktree_root (spawns `git worktree list`) — review
        # finding, dev-env#774: the engineering-journal carve-out is the most
        # frequent redirect target in this environment (the Stub file workflow
        # runs `git -C <journal> commit`/`checkout`/`pull` on nearly every PR
        # open/merge), so checking the cheap, pure allowlist first avoids a
        # wasted subprocess spawn on that hot, already-allowed path. Order has
        # no effect on the outcome — both conditions must hold for `root` to be
        # blockable, so swapping which one short-circuits first never changes
        # which roots end up blockable, only how many resolve a subprocess.
        if root and not _is_allowlisted_root(root) and not _is_confirmed_worktree_root(root, worktree_list_cache):
            return root
    return None


def _blockable_ambient_root(cwd_root, worktree_list_cache: dict):
    """Return `cwd_root` if it's non-None and NOT a git-confirmed worktree, else None.

    Defense-in-depth mirror of `_blockable_redirect_root`'s own
    `_is_confirmed_worktree_root` guard (review finding, dev-env#749; upgraded
    from a path-shape-only check to a git-membership one, dev-env#774). The
    ambient branch's original invariant — "cwd already failed the worktree
    pattern, so any resolved toplevel IS canonical by construction" — assumed
    `cwd_is_worktree` could only be False when cwd was never worktree-shaped
    at all. That's no longer strictly guaranteed: cwd CAN be worktree-shaped
    (`_worktree_root_from_cwd(cwd)` is not None) yet still reach the ambient
    branch, if `_is_live_worktree()` returns False for a cwd that is, in
    fact, a genuinely live worktree — e.g. a resolved-toplevel vs.
    extracted-prefix mismatch from a junction, symlink, or short-path
    component. Not reproduced in this codebase's own layout (verified during
    review), but not provably impossible on every filesystem. Guarding the
    resolved root itself, exactly like the redirect branch already does,
    closes that latent gap without weakening the orphan-blocking fix this PR
    exists to make: an orphan's resolved root is the CANONICAL repo, never a
    confirmed worktree, so this guard is a no-op for the actual bug being
    fixed — and, as of dev-env#774, ALSO correctly blocks an independently-
    cloned canonical checkout that merely happens to sit at a worktree-shaped
    path (a case the old shape-only check wrongly exempted).
    """
    if cwd_root and not _is_confirmed_worktree_root(cwd_root, worktree_list_cache):
        return cwd_root
    return None


ISSUE_URL = "https://github.com/brownm09/dev-env/issues/"
# The flags that create a branch, by verb: `checkout -b|-B <name>`, `switch -c|-C|--create <name>`.
_CREATE_FLAGS = {"checkout": ("-b", "-B"), "switch": ("-c", "-C", "--create", "--force-create")}


def _branch_hint(matched: str) -> str:
    """The new branch `matched` creates, or a placeholder when it creates none. Uses the same
    tokenizer as the classifier, so a `git -C <path>` redirect is never read as a branch name.
    Only fills in the remedy's example."""
    _dirs, tokens = _parse_git_prefix(_git_rest_tokens(matched) or [])
    flags = _CREATE_FLAGS.get(tokens[0].lower(), ()) if tokens else ()
    for flag, value in zip(tokens[1:], tokens[2:]):
        if flag in flags and not value.startswith("-"):
            return value
    return "<new-branch>"


def _emit_block(matched: str, root: str, redirected: bool = False) -> None:
    """Write the blocking `{"reason": ...}` JSON to stderr and exit 2.

    stderr, not stdout: Claude Code discards a PreToolUse hook's stdout on exit
    code 2 and surfaces only stderr to the model — matching the working pattern
    in career-playbook's block-artifact-merge.py / block-letter-violations.py.

    The message says first that nothing ran, then why, then what to do
    (dev-env#1505 items 5-7, from #1481's usability testers).
    """
    branch = _branch_hint(matched)
    path = f"{root}/.claude/worktrees/{branch.replace('/', '-')}" if branch != "<new-branch>" \
        else f"{root}/.claude/worktrees/<name>"
    redirect_note = (
        f"The command reached this checkout through -C/--git-dir/--work-tree, so the Root "
        f"below is that target, not the folder the command ran in ({ISSUE_URL}576).\n"
        if redirected else "")
    leave_out = (" Leave out the -b/-c that created the branch: the worktree add already did."
                 if branch != "<new-branch>" else "")
    _dirs, tokens = _parse_git_prefix(_git_rest_tokens(matched) or [])
    # git writes the patch itself (--output) to an absolute path: a shell `>` re-encodes it in
    # Windows PowerShell 5.1, which also leaves `~` unexpanded.
    patch = os.path.expanduser("~/.claude/scratch/<name>.patch").replace("\\", "/")
    carry_over = (
        f"     The edits you meant to commit are uncommitted in this checkout, so the new worktree "
        f"doesn't have them. Before committing there, move only the files you edited, staged or "
        f"not (this guard allows each of these commands):\n"
        f"     git -C {root} diff --binary HEAD --output={patch} -- <your-paths>\n"
        f"     git -C {path} apply {patch}\n"
        f"     git -C {root} checkout HEAD -- <your-paths>\n"
        f"     Run the last command only after the apply succeeds. If the apply fails, your edits "
        f"are still here: retry it with `apply --3way`. Leave new files (untracked, or staged as "
        f"added) out of <your-paths>, and for each one: copy it into the worktree; if you staged "
        f"it, unstage it here with `git -C {root} rm --cached -- <file>` (allowed too); then "
        f"delete it here (a plain copy or delete isn't a git command, so the guard doesn't check "
        f"it). Leave alone any changed file you "
        f"didn't edit (git -C {root} status --short lists them all): another session may be "
        f"working on it.\n"
        if tokens and tokens[0].lower() == "commit" else "")
    reason = (
        f"[canonical-mutate-guard] BLOCKED: this command did not run, and nothing in the "
        f"checkout changed. Running it again unchanged is blocked again. It mutates local git "
        f"state in a canonical (non-worktree) checkout, which other Claude Code sessions may be "
        f"using at the same time: a checkout, commit or reset there moves HEAD out from under "
        f"them, can mix up whose commits are whose, and can let a stale-branch PR revert work "
        f"they already merged. Background: {ISSUE_URL}453.\n"
        f"{redirect_note}"
        f"\n"
        f"  Command : {matched}\n"
        f"  Root    : {root}\n"
        f"\n"
        f"Remedies:\n"
        f"  1. Isolate into a worktree. Either tool works: EnterWorktree makes one of the repo this "
        f"session was started in; for any repo, run (this guard allows it; fetch origin first if "
        f"origin/main may be stale):\n"
        f"     git -C {root} worktree add --no-track {path} -b {branch} origin/main\n"
        f"     Then run the command in that worktree, giving it and each later command "
        f"`git -C {path}`.{leave_out}\n"
        f"{carry_over}"
        f"  2. If you've confirmed no other session is active in this checkout (ask the user if "
        f"you can't tell), override:\n"
        f"     ALLOW_CANONICAL_MUTATE=1 {matched}"
    )
    sys.stderr.write(json.dumps({"reason": reason}) + "\n")
    sys.exit(2)


def main() -> None:
    _hookutil.record_heartbeat("pre-tool-use-canonical-mutate-guard")
    # A cloud session has its virtual machine, and so every clone in it, to itself: there is
    # no second session to collide with, and its attached clones are plain checkouts
    # (dev-env#1545, ADR-174 Amendment 2).
    if _gh_rest.is_cloud():
        sys.exit(0)
    data = load_hook_input(SHELL_TOOLS)
    if data is None:
        sys.exit(0)

    cwd = data.get("cwd", "") or ""
    if not cwd:
        sys.exit(0)  # missing/empty cwd -> can't determine scope -> fail open

    # Cheap, pure shape check only (no subprocess) — dev-env#749: this no
    # longer determines cwd_is_worktree by itself. A path that merely LOOKS
    # like a worktree (including an orphaned worktree directory whose `.git`
    # link is missing or broken) is not trustworthy on shape alone; see
    # _is_live_worktree() for the liveness confirmation, deferred below until
    # there's an actual mutating segment to evaluate it against.
    cwd_worktree_root = _worktree_root_from_cwd(cwd)

    # dev-env#1031/#1033: read_command() never raises on a present-but-non-dict
    # tool_input (dev-env#1028's payload shape). The pre-fix `(data.get(
    # "tool_input") or {}).get("command", "") or ""` chain only substitutes
    # `{}` for a FALSY non-dict tool_input (None, "", 0) -- a TRUTHY non-dict
    # value (e.g. a non-empty string) survives `or {}` unchanged and crashes
    # on the next `.get()`. This file's own `isinstance(data, dict)` guard,
    # earlier in main(), already covers the top-level-payload case; this
    # closes the narrower tool_input-specific gap the same way, migrating
    # onto the already-hardened, already-tested shared helper rather than
    # hand-rolling a second isinstance check here.
    cmd = read_command(data)
    if not cmd:
        sys.exit(0)

    # Parsed once and reused by find_mutating_segments() and _has_override()
    # below — main() is the per-Bash-invocation hot path and both would
    # otherwise re-run the same O(n) parse over the same string.
    segments = split_top_level(cmd, split_pipe=True)

    matches = find_mutating_segments(cmd, segments)
    if not matches:
        sys.exit(0)  # no mutating segment at all

    # Checked before the liveness confirmation below (dev-env#749) so an
    # overridden command never pays for a liveness-check subprocess it
    # doesn't need — pure performance ordering, no behavior change: this
    # check and cwd_is_worktree are independent and both lead to the same
    # exit-0 outcome, so their relative order can't affect any result.
    if _has_override(cmd, segments):
        sys.exit(0)  # explicit, visible human override (anchored prefix, not a substring mention)

    # NOTE (dev-env#576): a worktree cwd is NOT an unconditional early exit. A
    # command issued from a worktree that redirects a mutating git verb at a
    # *canonical* checkout via -C/--git-dir/--work-tree (the incident:
    # `git -C <journal> pull` from a project worktree) must still be
    # evaluated. A worktree cwd with NO such redirect is cleared cheaply
    # below, preserving the pre-#576 zero-friction path for ordinary
    # in-worktree work. As of dev-env#749, "worktree cwd" additionally
    # requires liveness confirmation — the (now possibly subprocess-spawning)
    # check is deferred to this point, once a real mutating segment is known
    # to exist and the override token has already been ruled out, preserving
    # the module docstring's "no subprocess spawn unless a mutating segment is
    # actually found" contract. Further gated on at least one match being
    # AMBIENT (review finding, dev-env#749): cwd_is_worktree is only ever
    # consulted below when a match has no redirect_dirs — when every match is
    # a redirect (e.g. the common `git -C <journal> pull` shape), computing
    # liveness would spawn a `git rev-parse` whose result is never read.
    #
    # Shared across every toplevel resolution this command needs (see
    # _memoized_toplevel()). Both the liveness check just below and the
    # ambient branch's own cwd resolution further down key off this same
    # dict, so a worktree-shaped-but-not-live cwd (`.git` link present, but
    # git resolves it to a different root — _is_live_worktree()'s signal 2)
    # resolves cwd's toplevel via `git rev-parse` at most once instead of
    # once per caller (dev-env#758) — the two calls necessarily agreed
    # anyway, since neither cwd nor repo state changes between them.
    # _is_live_worktree()'s own bool-only return stays untouched — it's a
    # deliberately-kept-in-sync copy of pre-tool-use-worktree-path-check.py's
    # _worktree_is_live() (ADR-071 Amendment 3), so the cache is threaded
    # through its existing `git_toplevel` injection seam instead.
    toplevel_cache = {}
    # Separate cache for `_is_confirmed_worktree_root()`'s `git worktree list`
    # calls (dev-env#774) — a distinct subprocess/return-shape from
    # `toplevel_cache`, threaded through both `_blockable_ambient_root()` and
    # `_blockable_redirect_root()` below so a command resolving the same root
    # from both call sites spawns at most one `git worktree list` per root.
    worktree_list_cache = {}

    cwd_is_worktree = (
        any(not m["redirect_dirs"] for m in matches)
        and cwd_worktree_root is not None
        and _is_live_worktree(
            cwd_worktree_root, cwd,
            git_toplevel=lambda path: _memoized_toplevel(path, toplevel_cache),
        )
    )

    # A worktree cwd with no redirecting mutating segment mutates only the
    # worktree itself — fine.
    if cwd_is_worktree and not any(m["redirect_dirs"] for m in matches):
        sys.exit(0)

    for m in matches:
        if m["redirect_dirs"]:
            # Redirect mutation: blockable iff a target resolves to a canonical
            # (non-worktree, non-carve-out) root — regardless of cwd.
            block_root = _blockable_redirect_root(m["redirect_dirs"], cwd, toplevel_cache, worktree_list_cache)
        elif cwd_is_worktree:
            # Ambient mutation inside a worktree targets the worktree itself — fine.
            continue
        else:
            # Ambient mutation with a non-worktree (or non-live-worktree) cwd:
            # blockable iff cwd resolves to a root that is itself NOT a
            # git-confirmed worktree (_blockable_ambient_root guards this —
            # review finding, dev-env#749; git-membership-based as of
            # dev-env#774 — since cwd_is_worktree being False no longer
            # guarantees cwd was never worktree-shaped at all, only that it
            # wasn't confirmed LIVE).
            # None -> not blockable -> fail open
            block_root = _blockable_ambient_root(_memoized_toplevel(cwd, toplevel_cache), worktree_list_cache)

        if block_root is None:
            continue  # this match isn't blockable — keep scanning later segments
        _emit_block(m["segment"], block_root, bool(m["redirect_dirs"]))  # writes stderr JSON + exit 2

    sys.exit(0)  # no blockable match found


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(0)
