#!/usr/bin/env python3
"""Unit + integration tests for pre-tool-use-canonical-mutate-guard.py.

Two layers, both hermetic (no real git repos beyond a throwaway `git init`,
no worktrees needed):

  1. Pure-function tests of `classify()` / `is_mutating_segment()` — the full
     mutating-verb matrix (checkout/-b, switch, commit, merge, rebase, reset,
     cherry-pick, revert, stash pop/apply, branch -d/-D, bare pull) versus the
     explicitly-allowed read-only surface (status, log, diff, show, fetch,
     branch --show-current, rev-parse, ls-tree, blame, remote -v, plain
     branch, stash list/show, checkout -- <path>, pull --ff-only), plus the
     segment-split/anchor and redirect behavior (career-playbook #442
     heredoc-mention lesson; a bare `cd` is out of scope, while
     `-C`/`--git-dir`/`--work-tree` targets are captured and resolved against
     the canonical-root check per dev-env#576;
     dev-env#481 heredoc-command-substitution-body exclusion — a body line
     that itself STARTS with a mutating verb or the override token inside a
     `$(cat <<'MARKER' ... MARKER)` span, applied to both classify() and
     _has_override()).

     Also covers `classify()` / `is_mutating_gh_segment()` (dev-env#558,
     ADR-071 Amendment 1): `gh pr merge -d`/`--delete-branch` (any flag order,
     other flags present) is classified as mutating — it checks out the base
     branch and deletes the local branch locally, the same silent-HEAD-thrash
     harm model reached through a `gh` invocation instead of a `git` verb —
     while a bare `gh pr merge` or `gh pr merge --squash` (no delete-branch
     flag, remote-API-only) stays classified as safe. Same anchoring/heredoc-
     mention/override machinery as the git-verb classifier, reused as-is.

     Since dev-env#511 (ADR-050 Amendment 7), segmenting comes from the
     shared `_hookio.split_top_level(cmd, split_pipe=True)` engine rather
     than a narrow regex splitter — the heredoc/override tests above still
     pass unchanged (the engine subsumes that behavior), and this file adds
     coverage for two false positives the narrow regex splitter had that the
     shared engine's quote-tracking and general heredoc-opacity fix: a
     mutating-looking verb inside a quoted `&&`/`|` (e.g. a `git log
     --grep=` pattern), and a *bare* (non-command-substitution) heredoc body
     line that itself starts with a mutating verb — plus the guard's new
     `split_pipe=True` capability (a mutating command after a pipe, e.g.
     `echo msg | git commit -F -`, is now correctly classified as mutating).

     `/review` on the dev-env#511 PR caught the equal-and-opposite regression
     the convergence introduced: `split_top_level`'s heredoc/subshell opacity
     means a segment can now span multiple physical lines, which
     `is_mutating_segment()`'s `$`-anchored, non-DOTALL `_GIT_INVOCATION_RE`
     (and, since dev-env#576, the redirect-dir capture now in
     `_parse_git_prefix`, historically an unanchored `_REDIRECT_RE.search()`)
     were never designed for — a real `git commit -m "$(cat <<'EOF' ...)"` (this repo's
     own documented commit-message idiom) silently failed to match at all,
     and a real commit whose heredoc body merely *mentioned* "git -C
     /somewhere" as prose was wrongly treated as redirected to another repo
     and skipped. Both are now restricted to each segment's first physical
     line via `_first_line()`; see its docstring for why `re.DOTALL` would
     have been the wrong fix (it re-exposes heredoc body words to the stash
     pop/apply and checkout `--` token scans).
  2. End-to-end main() via subprocess — drives the real hook over stdin against
     a real throwaway git repo (so `git -C <cwd> rev-parse --show-toplevel`
     resolves for real) and asserts exit codes for:
       - a mutating command from a canonical (non-worktree) git repo is
         BLOCKED (exit 2) with the expected reason text;
       - the same command from a worktree-pattern cwd is allowed (exit 0);
       - the override token bypasses the block (exit 0);
       - a non-git cwd fails open (exit 0);
       - malformed JSON / missing cwd / non-Bash tool_name fail open (exit 0);
       - a read-only command (git status) from a canonical root is allowed;
       - `git pull --ff-only` is allowed, bare `git pull` is blocked;
       - a mutating verb mentioned only inside a heredoc body does not trigger;
       - `gh pr merge --delete-branch`/`-d` from a canonical root is BLOCKED
         (exit 2); the same command from a worktree-pattern cwd is allowed
         (exit 0); a bare `gh pr merge` / `gh pr merge --squash` is allowed
         from a canonical root; and the override token bypasses the block
         (dev-env#558, ADR-071 Amendment 1);
       - a mutating command with `tool_name` set to `PowerShell` (rather than
         `Bash`) is BLOCKED identically, proving the dev-env#620 / ADR-071
         Amendment 4 PowerShell extension reaches the real hook process, not
         just a payload-shape assumption (an unrelated tool, e.g. `Write`,
         still correctly no-ops);
       - a genuine, INDEPENDENTLY-CLONED canonical checkout (never `git worktree
         add`) that happens to sit at a worktree-shaped path is still BLOCKED,
         both ambient (cwd itself) and via a `-C` redirect target — the
         `_blockable_ambient_root`/`_blockable_redirect_root` git-membership fix
         (dev-env#774 gap (a)) — while a REAL, `git worktree add`-registered
         worktree at the same-shaped path stays exempt.

Usage:
    py -3 claude/scripts/tests/test_canonical_mutate_guard.py

Exit 0 = all pass.
"""
import atexit
import importlib.util
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from _heartbeat_isolation import isolate_heartbeat
from _patient_timeouts import patient_argv

isolate_heartbeat()  # keep this file's hook fires out of the real heartbeat ledger (dev-env#1163)

# tests/ -> scripts/ -> claude/ -> repo root
SCRIPTS_DIR = Path(__file__).resolve().parents[1]
MODULE_PATH = SCRIPTS_DIR / "pre-tool-use-canonical-mutate-guard.py"

# The module's first line is `import _winsubp`; ensure scripts/ is importable.
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _load_module():
    spec = importlib.util.spec_from_file_location("canonical_mutate_guard", MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cmg = _load_module()

# --------------------------------------------------------------------------
# Layer 1: pure-function tests
# --------------------------------------------------------------------------

_MUTATING_CASES = [
    ("git checkout -b foo", "checkout -b"),
    ("git checkout main", "bare checkout <branch-like arg>"),
    ("git switch main", "switch"),
    ('git commit -m "msg"', "commit"),
    ("git merge feature", "merge"),
    ("git rebase origin/main", "rebase"),
    ("git reset --hard", "reset"),
    ("git cherry-pick abc123", "cherry-pick"),
    ("git revert abc123", "revert"),
    ("git stash pop", "stash pop"),
    ("git stash apply", "stash apply"),
    ("git branch -d foo", "branch -d"),
    ("git branch -D foo", "branch -D"),
    ("git branch --delete foo", "branch --delete"),
    ("git pull", "bare pull"),
    ("git pull origin main", "pull with refspec, no --ff-only"),
]

_READONLY_CASES = [
    ("git status", "status"),
    ("git log", "log"),
    ("git log --oneline -5", "log with flags"),
    ("git diff", "diff"),
    ("git diff origin/main", "diff with ref"),
    ("git show HEAD", "show"),
    ("git fetch", "fetch"),
    ("git fetch origin", "fetch with remote"),
    ("git branch --show-current", "branch --show-current"),
    ("git rev-parse --show-toplevel", "rev-parse"),
    ("git ls-tree -r HEAD", "ls-tree"),
    ("git blame foo.py", "blame"),
    ("git remote -v", "remote -v"),
    ("git branch", "plain branch (list)"),
    ("git branch foo", "branch create (no switch)"),
    ("git stash list", "stash list"),
    ("git stash show", "stash show"),
    ("git checkout -- file.txt", "checkout -- <path> (file restore)"),
    ("git checkout -- some/nested/path.py", "checkout -- <nested path>"),
    ("git pull --ff-only", "pull --ff-only"),
    ("git pull origin main --ff-only", "pull with refspec and --ff-only"),
    ("ls -la", "non-git command"),
    ("npm install", "non-git command"),
    ("echo hello", "non-git command"),
]


def test_mutating_verbs_classified_as_mutating() -> str:
    for cmd, label in _MUTATING_CASES:
        if not cmg.is_mutating_segment(cmd):
            raise AssertionError(f"{label!r} ({cmd!r}) should be classified as mutating")
    return f"{len(_MUTATING_CASES)} mutating-verb cases correctly classified"


def test_readonly_commands_classified_as_safe() -> str:
    for cmd, label in _READONLY_CASES:
        if cmg.is_mutating_segment(cmd):
            raise AssertionError(f"{label!r} ({cmd!r}) should NOT be classified as mutating")
    return f"{len(_READONLY_CASES)} read-only cases correctly classified as safe"


def test_always_mutating_verbs_constant() -> str:
    # dev-env#514: _ALWAYS_MUTATING_VERBS is the single source for the
    # unconditionally-mutating verb set that is_mutating_segment() reads. Pin its
    # exact contents so a verb silently added to / removed from it is a
    # test-visible change (the extraction's whole point). The CONDITIONAL verbs
    # (checkout, stash, branch, pull) are deliberately NOT here — each keeps its
    # own guarded branch, since it mutates only under a specific flag/subcommand.
    if cmg._ALWAYS_MUTATING_VERBS != frozenset({
        "switch", "commit", "merge", "rebase", "reset", "cherry-pick", "revert",
    }):
        raise AssertionError(f"_ALWAYS_MUTATING_VERBS drifted: {sorted(cmg._ALWAYS_MUTATING_VERBS)!r}")
    for conditional in ("checkout", "stash", "branch", "pull"):
        if conditional in cmg._ALWAYS_MUTATING_VERBS:
            raise AssertionError(f"conditional verb {conditional!r} must NOT be in the always-mutating set")
    # Each always-verb is still classified mutating end-to-end via is_mutating_segment.
    for verb in sorted(cmg._ALWAYS_MUTATING_VERBS):
        if not cmg.is_mutating_segment(f"git {verb} something"):
            raise AssertionError(f"always-verb {verb!r} should classify as mutating")
    return "_ALWAYS_MUTATING_VERBS pins the 7 unconditional verbs; 4 conditional verbs excluded; each still classified mutating"


_GH_MUTATING_CASES = [
    ("gh pr merge --delete-branch", "gh pr merge --delete-branch"),
    ("gh pr merge -d", "gh pr merge -d"),
    ("gh pr merge --squash --delete-branch", "gh pr merge --squash --delete-branch (flag order/other flags present)"),
    ("gh pr merge -d --squash", "gh pr merge -d --squash (delete-branch flag first)"),
    ("gh pr merge --delete-branch=true", "gh pr merge --delete-branch=true (explicit-value Cobra form, review finding on PR #560)"),
]

_GH_READONLY_CASES = [
    ("gh pr merge", "bare gh pr merge (remote-only, no local mutation)"),
    ("gh pr merge --squash", "gh pr merge --squash (no delete-branch flag)"),
    ("gh pr merge --auto", "gh pr merge --auto (no delete-branch flag)"),
    ("gh pr merge --delete-branch=false", "gh pr merge --delete-branch=false (explicit opt-out, no local mutation)"),
    ("gh pr create --title foo", "gh pr create (not a merge)"),
    ("gh pr view 42", "gh pr view (not a merge)"),
    ("gh issue create --title foo", "gh issue create (not pr merge)"),
]


def test_gh_pr_merge_delete_branch_classified_as_mutating() -> str:
    """dev-env#558: `gh pr merge -d`/`--delete-branch`, run from the branch
    it's merging, must check out the base branch and delete the local branch
    locally (a checked-out branch can't be deleted) — the exact same silent
    local-HEAD-thrash harm model is_mutating_segment() already blocks for
    `git checkout`/`git branch -d`, reached through a `gh` invocation instead
    of a `git` verb.
    """
    for cmd, label in _GH_MUTATING_CASES:
        if not cmg.is_mutating_gh_segment(cmd):
            raise AssertionError(f"{label!r} ({cmd!r}) should be classified as mutating")
    return f"{len(_GH_MUTATING_CASES)} gh pr merge -d/--delete-branch cases correctly classified as mutating"


def test_gh_pr_merge_without_delete_branch_classified_as_safe() -> str:
    """A bare `gh pr merge` (no delete-branch flag) merges only remotely via
    the GitHub API and touches no local state at all — must stay unblocked,
    matching gh's own remote-only behavior and this hook's zero-friction
    treatment of every other non-mutating command.
    """
    for cmd, label in _GH_READONLY_CASES:
        if cmg.is_mutating_gh_segment(cmd):
            raise AssertionError(f"{label!r} ({cmd!r}) should NOT be classified as mutating")
    return f"{len(_GH_READONLY_CASES)} gh commands without delete-branch correctly classified as safe"


def test_classify_flags_gh_pr_merge_delete_branch() -> str:
    """classify()'s per-segment loop must catch a `gh pr merge -d` segment
    exactly like a `git checkout -b` segment — same severity, same existing
    cd-scope/override machinery, wired via the same loop.
    """
    cmd = "git status && gh pr merge --delete-branch"
    matched = cmg.classify(cmd)
    if matched is None or "gh pr merge" not in matched:
        raise AssertionError(f"expected the gh pr merge segment to be flagged, got {matched!r}")
    return "classify() finds a gh pr merge --delete-branch segment among safe ones"


def test_classify_allows_bare_gh_pr_merge() -> str:
    cmd = "git status && gh pr merge --squash"
    matched = cmg.classify(cmd)
    if matched is not None:
        raise AssertionError(f"expected no match for a delete-branch-less gh pr merge, got {matched!r}")
    return "classify() allows gh pr merge --squash (no delete-branch flag)"


def test_gh_pr_merge_override_bypasses() -> str:
    """The override token must bypass a gh pr merge -d match exactly like it
    bypasses a git-verb match — same generic override machinery, no
    gh-specific carve-out needed.
    """
    cmd = "ALLOW_CANONICAL_MUTATE=1 gh pr merge -d"
    if not cmg._has_override(cmd):
        raise AssertionError(f"expected override to be recognized ahead of a gh pr merge -d: {cmd!r}")
    return "ALLOW_CANONICAL_MUTATE=1 override recognized ahead of gh pr merge -d"


def test_gh_pr_merge_delete_branch_mention_in_heredoc_does_not_trigger() -> str:
    """A heredoc body merely mentioning "gh pr merge -d" as prose (e.g. a
    commit message describing this very fix) must not trigger — mirrors
    test_heredoc_mention_does_not_trigger for the git-verb classifier.
    """
    cmd = (
        'cat <<EOF > notes.txt\n'
        'This hook now also blocks gh pr merge -d and gh pr merge --delete-branch.\n'
        'EOF\n'
        'git status'
    )
    matched = cmg.classify(cmd)
    if matched is not None:
        raise AssertionError(
            f"heredoc body mentioning 'gh pr merge -d' should not trigger, got {matched!r}"
        )
    return "heredoc/prose mention of 'gh pr merge -d' does not trigger"


def test_classify_returns_first_mutating_segment() -> str:
    cmd = "git status && git checkout -b foo && git log"
    matched = cmg.classify(cmd)
    if matched is None or "checkout" not in matched:
        raise AssertionError(f"expected the checkout segment to be flagged, got {matched!r}")
    return "classify() finds the mutating segment among safe ones"


def test_classify_returns_none_when_all_segments_safe() -> str:
    cmd = "git status && git log && git diff"
    matched = cmg.classify(cmd)
    if matched is not None:
        raise AssertionError(f"expected no match, got {matched!r}")
    return "classify() returns None when every segment is read-only"


def test_heredoc_mention_does_not_trigger() -> str:
    """A mutating verb mentioned only inside a heredoc body (not the actual
    invoked command) must not trigger — the career-playbook #442 lesson.
    Splitting on newlines means each heredoc body line is its own segment
    that does not START with `git`, so it cannot match the anchored verb
    classifier.
    """
    cmd = (
        'cat <<EOF > notes.txt\n'
        'Remember: do not run git checkout -b or git reset --hard here.\n'
        'Also avoid git commit without review.\n'
        'EOF\n'
        'git status'
    )
    matched = cmg.classify(cmd)
    if matched is not None:
        raise AssertionError(
            f"heredoc body mentioning mutating verbs should not trigger, got {matched!r}"
        )
    return "heredoc/prose mention of a mutating verb does not trigger (career-playbook #442 lesson)"


def test_heredoc_command_substitution_body_not_classified() -> str:
    """A heredoc body line that itself STARTS with a mutating verb — e.g. a
    markdown code-fence example inside a `gh issue create --body "$(cat
    <<'EOF' ... EOF)"` invocation — must not trigger. Distinct from
    test_heredoc_mention_does_not_trigger (mid-line mention): there, the body
    line does not start with `git`, so the pre-existing anchor-at-segment-
    start check already handled it. Here, the body line genuinely BEGINS with
    `git ...` after the `\\n`-split, making it indistinguishable from a real
    invocation without the dev-env#481 fix (`_strip_heredoc_command_subs()`
    removing the whole `$(cat <<'MARKER' ... MARKER)` span before segment
    splitting even happens).

    Reproduction (dev-env#481, 2026-07-01): the actual invoked command was
    `gh issue create` (a remote API call touching no local git state at all),
    but the pre-fix hook reported a `git commit` line lifted from inside the
    quoted (`<<'EOF'`, no shell expansion) heredoc body string as the blocked
    command.
    """
    cmd = (
        'gh issue create --repo brownm09/dev-env '
        '--title "canonical-mutate-guard heredoc gap" '
        '--body "$(cat <<\'EOF\'\n'
        '## Suggested fix\n'
        'Run this to land the change:\n'
        'git commit -m "fix: heredoc gap" -- sessions/some-project/stub.md\n'
        'EOF\n'
        ')"'
    )
    matched = cmg.classify(cmd)
    if matched is not None:
        raise AssertionError(
            f"heredoc body line starting with a mutating verb inside a "
            f"$(cat <<'MARKER'...) command-substitution argument should not "
            f"trigger, got {matched!r}"
        )
    return (
        "heredoc body line starting with a mutating verb inside "
        "$(cat <<'MARKER'...) does not trigger (dev-env#481)"
    )


def test_real_command_after_heredoc_catsub_still_classified() -> str:
    """The dev-env#481 fix must stay precise: a REAL mutating command chained
    (via `&&`) after a heredoc-fed `$(cat <<'MARKER'...)` command
    substitution closes must still be caught — the fix strips only the span
    between the opening heredoc line and its own closing MARKER line, not
    everything that follows it.
    """
    cmd = (
        'gh issue create --body "$(cat <<\'EOF\'\n'
        'git commit example text\n'
        'EOF\n'
        ')" && git checkout -b evil'
    )
    matched = cmg.classify(cmd)
    if matched is None or "checkout" not in matched:
        raise AssertionError(
            f"a real mutating command chained after a heredoc-fed command "
            f"substitution must still be caught, got {matched!r}"
        )
    return (
        "real mutating command after a $(cat <<'MARKER'...) span still "
        "classified (dev-env#481 fix stays precise)"
    )


def test_override_mention_at_heredoc_body_line_start_does_not_bypass() -> str:
    """The override token appearing at the START of a heredoc body line
    inside a `$(cat <<'MARKER' ... MARKER)` command-substitution argument
    (e.g. documentation prose showing the override syntax) must not bypass
    the block — the same class of gap as classify()'s heredoc-body false
    positive (dev-env#481), but on the override-detection path in
    _has_override() instead.
    """
    cmd = (
        'gh issue create --body "$(cat <<\'EOF\'\n'
        'ALLOW_CANONICAL_MUTATE=1 git checkout -b foo\n'
        'EOF\n'
        ')" && git checkout -b real-branch'
    )
    if cmg._has_override(cmd):
        raise AssertionError(
            f"override token at the start of a heredoc body line should not bypass: {cmd!r}"
        )
    return (
        "override token at heredoc-body-line-start (inside $(cat <<'MARKER'...)) "
        "does not bypass (dev-env#481)"
    )


def test_quoted_ampersand_with_fake_verb_not_misclassified() -> str:
    """dev-env#511: without quote-tracking, the prior regex-based `_SEGMENT_SPLIT`
    splitter would carve `git checkout -b evil"` out of this grep pattern as
    its own segment and misclassify a harmless `git log` search as a
    `checkout`. The shared `_hookio.split_top_level` engine tracks quote
    state, so `&&` inside the double-quoted `--grep` value is never a segment
    boundary — the whole command stays one `git log` segment.
    """
    cmd = 'git log --grep="foo && git checkout -b evil"'
    matched = cmg.classify(cmd)
    if matched is not None:
        raise AssertionError(
            f"&& inside a quoted --grep value should not split out a fake "
            f"mutating segment, got {matched!r}"
        )
    return "quoted && containing a fake mutating verb does not misclassify a git log (dev-env#511)"


def test_bare_heredoc_body_starting_with_verb_not_misclassified() -> str:
    """dev-env#511: the pre-existing `_HEREDOC_CATSUB_RE` only stripped the
    `$(cat <<MARKER...)` command-substitution idiom (dev-env#481) — a *bare*
    heredoc (no command substitution wrapper) was never touched by it, so a
    body line that itself starts with a mutating verb would become its own
    segment after the old splitter's `\\n`-split and be misclassified as a
    real invocation. The shared engine treats any heredoc body (bare or
    inside a subshell) as one opaque span.
    """
    cmd = "git status <<EOF\ngit commit --amend\nEOF"
    matched = cmg.classify(cmd)
    if matched is not None:
        raise AssertionError(
            f"a bare heredoc body line starting with a mutating verb should "
            f"not be classified as a real invocation, got {matched!r}"
        )
    return "bare heredoc body line starting with a mutating verb does not misclassify (dev-env#511)"


def test_pipe_splits_and_classifies_mutating_segment() -> str:
    """The guard passes `split_pipe=True` to the shared engine (unlike
    `scan_top_level`'s other two callers) because a mutating git invocation
    can read its input from a pipe, e.g. `git commit -F -` reading a piped
    commit message. This is unchanged behavior from the pre-#511 regex
    splitter (which also split on `|`) — pinned here against the new engine.
    """
    cmd = "echo commit message | git commit -F -"
    matched = cmg.classify(cmd)
    if matched is None or "commit" not in matched:
        raise AssertionError(f"a mutating command after a pipe should be classified, got {matched!r}")
    return "a mutating command after a pipe is still classified (split_pipe=True)"


def test_pipe_inside_quotes_does_not_falsely_split() -> str:
    """Quote-tracking applies to `|` exactly as it does to `&&` — a `|`
    character inside a quoted string must not be mistaken for a pipe even
    though the guard enables `split_pipe=True`.
    """
    cmd = 'git log --grep="foo | git checkout -b evil"'
    matched = cmg.classify(cmd)
    if matched is not None:
        raise AssertionError(
            f"| inside a quoted --grep value should not split out a fake "
            f"mutating segment, got {matched!r}"
        )
    return "quoted | containing a fake mutating verb does not misclassify a git log"


def test_commit_with_heredoc_command_sub_message_still_classified() -> str:
    """/review finding (dev-env#511): `split_top_level`'s heredoc/subshell
    opacity means a segment can now span multiple physical lines, but
    `_GIT_INVOCATION_RE` is `$`-anchored with no `re.DOTALL` — without
    `is_mutating_segment()` restricting its match to the segment's first
    physical line (`_first_line()`), this real commit (this repo's own
    documented commit-message idiom) silently failed to match at all and was
    classified as non-mutating. The existing suite only covered the inverse
    (a heredoc body line that merely *looks* like a command must not
    trigger) — this covers a REAL command whose own argument happens to
    contain a heredoc/command substitution.
    """
    cmd = (
        "git commit -m \"$(cat <<'EOF'\n"
        "subject line\n"
        "EOF\n"
        ")\""
    )
    matched = cmg.classify(cmd)
    if matched is None:
        raise AssertionError(
            f"a real git commit whose -m argument is a heredoc command "
            f"substitution must still be classified as mutating, got {matched!r}"
        )
    return "git commit -m \"$(cat <<'EOF'...)\" (this repo's own commit idiom) still classified as mutating (dev-env#511 follow-up)"


def test_bare_heredoc_commit_message_still_classified() -> str:
    """Same class of bug as above, for the bare (non-command-substitution)
    heredoc-as-stdin idiom `git commit -F - <<EOF ... EOF`.
    """
    cmd = "git commit -F - <<EOF\nsome commit message\nEOF"
    matched = cmg.classify(cmd)
    if matched is None:
        raise AssertionError(
            f"a real git commit reading a piped/heredoc message must still "
            f"be classified as mutating, got {matched!r}"
        )
    return "git commit -F - <<EOF...EOF still classified as mutating (dev-env#511 follow-up)"


def test_redirect_mention_in_heredoc_body_does_not_skip_real_mutating_command() -> str:
    """/review finding (dev-env#511): `_REDIRECT_RE.search()` is unanchored,
    and its `(?:^|\\s)` alternation treats an embedded newline the same as a
    space — so a commit whose heredoc BODY merely mentions "git -C
    /somewhere" as prose text was wrongly treated as redirected to another
    repo and skipped, letting a real mutating commit through unblocked.
    `_first_line()` restricts the `_REDIRECT_RE` check in `classify()` to
    the segment's own first physical line, where the actual git invocation
    lives.
    """
    cmd = (
        "git commit -m \"$(cat <<'EOF'\n"
        "See also: git -C /tmp status for context\n"
        "EOF\n"
        ")\""
    )
    matched = cmg.classify(cmd)
    if matched is None:
        raise AssertionError(
            f"a real commit must not be skipped just because its heredoc "
            f"body mentions 'git -C' as prose, got {matched!r}"
        )
    return "heredoc body merely mentioning 'git -C' does not skip a real mutating commit (dev-env#511 follow-up)"


def test_dotall_alternative_would_have_been_wrong() -> str:
    """Documents why the fix is 'restrict to first line', not 'add
    re.DOTALL to _GIT_INVOCATION_RE': DOTALL would make `rest.split()`
    tokenize the ENTIRE segment including heredoc body words, so a
    read-only `git stash list` whose heredoc body happens to contain the
    word "apply" would wrongly match the stash verb's pop/apply token scan.
    This must stay allowed.
    """
    cmd = "git stash list <<EOF\nplease apply this later\nEOF"
    matched = cmg.classify(cmd)
    if matched is not None:
        raise AssertionError(
            f"a read-only git stash list must not be blocked just because "
            f"its heredoc body contains the word 'apply', got {matched!r}"
        )
    return "read-only git stash list with 'apply' in its heredoc body stays allowed (dev-env#511 follow-up)"


def test_env_prefixed_mutating_command_still_classified() -> str:
    cmd = "ALLOW_CANONICAL_MUTATE=1 git checkout -b foo"
    if not cmg.is_mutating_segment(cmd):
        raise AssertionError("leading env-var assignment should not hide the git verb")
    return "leading env-var assignment does not prevent verb classification"


def test_cd_redirect_takes_whole_command_out_of_scope() -> str:
    """A bare `cd <path>` persists across the rest of the shell invocation —
    `cd X && git checkout -b foo` really does run the checkout in X, not in
    `cwd`. Every segment from the `cd` ONWARD is out of scope — in both these
    cases the `cd` is the very first segment, so the whole command is out of
    scope (see test_mutating_segment_before_a_later_cd_still_detected below
    for the order-sensitive case where a mutating segment PRECEDES the cd).
    """
    cases = [
        "cd C:/Users/brown/Git/dev-env && git checkout -b foo",
        "cd C:/Users/brown/Git/dev-env && git status && git checkout -b foo",
    ]
    for cmd in cases:
        matched = cmg.classify(cmd)
        if matched is not None:
            raise AssertionError(f"cd anywhere should take the whole command out of scope, got {matched!r} for {cmd!r}")
    return f"{len(cases)} cd-redirect commands correctly out of scope in full (not just the cd segment)"


def test_mutating_segment_before_a_later_cd_still_detected() -> str:
    """dev-env#762 review: a mutating segment BEFORE a later, unrelated `cd`
    still executed in the known, original cwd -- it must still be detected,
    even though every segment from the `cd` onward is (correctly) out of
    scope. `find_mutating_segments` previously scanned ALL segments for a
    `cd` upfront and returned `[]` for the WHOLE command the instant ANY
    segment matched, regardless of position -- silently un-blocking a real
    mutating command that happened to precede a later, unrelated cd.

    The PowerShell-idiom case (`if ($?) { cd X }`, PR9/dev-env#620's own
    `{`-as-split-trigger addition to _hookio.split_top_level) is what actually
    exposed this in practice: `cd C:/repo` nested inside the brace group
    becomes its own top-level segment post-split, newly reaching the
    already-existing (but previously unreachable from this exact shape)
    order-insensitive escape. The plain bash semicolon-chained equivalent
    (`git checkout main; cd C:/repo`, no braces at all) is included too,
    since it hit the identical order-insensitivity even before this PR --
    fixed by the same change, not a separate one.
    """
    cases = [
        "git checkout main; if ($?) { cd C:/repo }",
        "git checkout main; cd C:/repo",
        "gh pr merge --delete-branch; cd ..",
    ]
    for cmd in cases:
        matched = cmg.classify(cmd)
        if matched is None:
            raise AssertionError(f"a mutating segment before a later cd must still be detected, got None for {cmd!r}")
    return f"{len(cases)} mutating segments preceding a later cd are still correctly detected"


def test_dashC_redirect_captured_and_classified() -> str:
    """dev-env#576: `git -C <path>` / `git --git-dir=<path>` /
    `git --work-tree=<path>` are no longer skipped. The invocation is now
    recognized as mutating (classify() returns the segment) AND its target dir
    is captured by _segment_redirect_dirs() so main() can resolve it and apply
    the canonical-root check to the *target*. `--git-dir=<path>/.git` is
    normalized to its parent (the worktree top). The pre-#576 behavior asserted
    the opposite (classify() returned None for these) — that was the gap.
    """
    redirect_cases = [
        ("git -C C:/Users/brown/Git/dev-env checkout -b foo", "C:/Users/brown/Git/dev-env"),
        ("git --git-dir=C:/Users/brown/Git/dev-env/.git checkout -b foo", "C:/Users/brown/Git/dev-env"),
        ("git --work-tree=C:/Users/brown/Git/dev-env commit -m x", "C:/Users/brown/Git/dev-env"),
    ]
    for cmd, expected_dir in redirect_cases:
        matched = cmg.classify(cmd)
        if matched is None:
            raise AssertionError(f"a -C/--git-dir/--work-tree mutating invocation must classify, got None for {cmd!r}")
        dirs = cmg._segment_redirect_dirs(cmd)
        if expected_dir not in dirs:
            raise AssertionError(f"expected redirect dir {expected_dir!r} captured for {cmd!r}, got {dirs!r}")

    # A DIFFERENT, non-redirected mutating segment after a read-only -C segment
    # is still caught (find_mutating_segments returns the first mutating one).
    mixed = "git -C C:/Users/brown/Git/dev-env status && git checkout -b foo"
    matched = cmg.classify(mixed)
    if matched is None or "checkout" not in matched:
        raise AssertionError(
            f"a non-redirected mutating segment after a read-only -C segment must still be caught, got {matched!r}"
        )
    return "git -C/--git-dir/--work-tree redirect target captured + classified (dev-env#576)"


def test_flag_prefixed_stash_pop_apply_classified_as_mutating() -> str:
    """`git -c gc.auto=0 stash pop`, `git --no-optional-locks stash apply`,
    and `git stash --quiet pop` all put a flag between the verb and the real
    subcommand, pushing it off a fixed tokens[1] position — a prior version
    checked only tokens[1] and let these slip through unblocked. The stash
    branch now scans tokens[1:] like every other verb branch.
    """
    cases = [
        "git -c gc.auto=0 stash pop",
        "git --no-optional-locks stash apply",
        "git stash --quiet pop",
        "git stash -u apply",
    ]
    for cmd in cases:
        if not cmg.is_mutating_segment(cmd):
            raise AssertionError(f"flag-prefixed stash pop/apply should be classified as mutating: {cmd!r}")
    return f"{len(cases)} flag-prefixed stash pop/apply cases correctly classified as mutating"


def test_env_prefixed_cd_recognized_as_redirect() -> str:
    """`FOO=1 cd /tmp && git checkout -b x` must be recognized as a cd-redirect
    (whole command out of scope) — an unstripped cd match would miss the env
    prefix and let the checkout get falsely blocked even though it targets
    `/tmp`, not the canonical root.
    """
    cases = [
        "FOO=1 cd /tmp && git checkout -b x",
        "FOO=1 BAR=2 cd C:/Users/brown/Git/dev-env && git checkout -b x",
    ]
    for cmd in cases:
        matched = cmg.classify(cmd)
        if matched is not None:
            raise AssertionError(f"env-prefixed cd should take the whole command out of scope, got {matched!r} for {cmd!r}")
    return f"{len(cases)} env-prefixed cd commands correctly recognized as a redirect (out of scope)"


def test_override_anchored_prefix_bypasses() -> str:
    """A genuine leading prefix on the command or a segment bypasses the
    block — the existing, intended override usage.
    """
    cases = [
        "ALLOW_CANONICAL_MUTATE=1 git checkout -b foo",
        "git status && ALLOW_CANONICAL_MUTATE=1 git checkout -b foo",
    ]
    for cmd in cases:
        if not cmg._has_override(cmd):
            raise AssertionError(f"expected override to be recognized as a leading prefix: {cmd!r}")
    return f"{len(cases)} genuine leading-prefix override cases correctly bypass"


def test_override_mention_only_does_not_bypass() -> str:
    """The override token merely MENTIONED inside a commit message (a
    substring, not a leading prefix on any segment) must NOT bypass the
    block — this was the #2 bug: a bare `tok in cmd` substring test let
    `git commit -m "ALLOW_CANONICAL_MUTATE=1 was mentioned"` silently
    disable the guard.
    """
    cases = [
        'git commit -m "ALLOW_CANONICAL_MUTATE=1 was mentioned"',
        'git commit -m "please dont ALLOW_CANONICAL_MUTATE=1 here"',
        "echo ALLOW_CANONICAL_MUTATE=1 && git checkout -b foo",
    ]
    for cmd in cases:
        if cmg._has_override(cmd):
            raise AssertionError(f"mention-only occurrence should NOT bypass the block: {cmd!r}")
    return f"{len(cases)} mention-only (non-prefix) occurrences correctly do NOT bypass"


def test_resolve_git_toplevel_failsopen_on_timeout_and_oserror() -> str:
    """`_resolve_git_toplevel` is the actual fail-open guarantee for the whole
    hook — every caller treats `None` as "can't determine a canonical root,
    exit 0." Inject a stub `subprocess.run` that raises
    `subprocess.TimeoutExpired` (a hung git process) and one that raises
    `OSError` (e.g. git binary missing / exec failure) and assert both paths
    return None rather than propagating the exception.
    """
    import subprocess as _subprocess_module

    original_run = cmg.subprocess.run

    def _raise_timeout(*args, **kwargs):
        raise _subprocess_module.TimeoutExpired(cmd="git", timeout=10)

    def _raise_oserror(*args, **kwargs):
        raise OSError("git binary not found")

    try:
        cmg.subprocess.run = _raise_timeout
        result = cmg._resolve_git_toplevel("C:/some/cwd")
        if result is not None:
            raise AssertionError(f"expected None on TimeoutExpired, got {result!r}")

        cmg.subprocess.run = _raise_oserror
        result = cmg._resolve_git_toplevel("C:/some/cwd")
        if result is not None:
            raise AssertionError(f"expected None on OSError, got {result!r}")
    finally:
        cmg.subprocess.run = original_run

    return "_resolve_git_toplevel returns None on both TimeoutExpired and OSError (fail-open guarantee)"


def test_parse_git_prefix_captures_redirect_dirs() -> str:
    """dev-env#576: `_parse_git_prefix` walks git-level options — the existing
    `-c <v>` / `--no-optional-locks` set PLUS the new redirect flags — leaving
    the real verb at remaining[0] and capturing every -C/--git-dir/--work-tree
    target dir (both `=` and space forms; `--git-dir=.../.git` -> its parent).
    """
    cases = [
        (["-C", "/repo", "checkout", "-b", "x"], ["/repo"], ["checkout", "-b", "x"]),
        (["--git-dir=/repo/.git", "status"], ["/repo"], ["status"]),
        (["--git-dir", "/repo/.git", "status"], ["/repo"], ["status"]),
        (["--work-tree=/wt", "commit"], ["/wt"], ["commit"]),
        (["--work-tree", "/wt", "commit"], ["/wt"], ["commit"]),
        (["-C", "/a", "--work-tree=/b", "checkout"], ["/a", "/b"], ["checkout"]),
        (["-c", "gc.auto=0", "stash", "pop"], [], ["stash", "pop"]),
        (["--no-optional-locks", "stash", "apply"], [], ["stash", "apply"]),
        (["commit", "-m", "x"], [], ["commit", "-m", "x"]),
    ]
    for tokens, want_dirs, want_rest in cases:
        dirs, rest = cmg._parse_git_prefix(list(tokens))
        if dirs != want_dirs or rest != want_rest:
            raise AssertionError(
                f"_parse_git_prefix({tokens!r}) = ({dirs!r}, {rest!r}), want ({want_dirs!r}, {want_rest!r})"
            )
    return f"{len(cases)} _parse_git_prefix cases capture redirect dirs + expose the real verb"


def test_work_tree_and_git_dir_redirect_classified_as_mutating() -> str:
    """dev-env#576: before this fix `git --work-tree=<path> commit` misclassified
    as NON-mutating (the leading flag was mistaken for the verb, silently falling
    through to the default `False`). The redirect flags are now consumed as
    git-level options so the real verb (`commit`/`checkout`) is classified.
    """
    cases = [
        "git --work-tree=C:/Users/brown/Git/dev-env commit -m x",
        "git --work-tree C:/Users/brown/Git/dev-env checkout -b foo",
        "git -C C:/Users/brown/Git/dev-env checkout -b foo",
        "git --git-dir=C:/Users/brown/Git/dev-env/.git reset --hard",
    ]
    for cmd in cases:
        if not cmg.is_mutating_segment(cmd):
            raise AssertionError(f"redirect-flagged mutating invocation should classify as mutating: {cmd!r}")
    # A redirect-flagged READ-ONLY verb stays non-mutating.
    if cmg.is_mutating_segment("git -C C:/Users/brown/Git/dev-env status"):
        raise AssertionError("git -C <path> status must stay non-mutating")
    return f"{len(cases)} redirect-flagged mutating invocations classified (dev-env#576 --work-tree fix)"


def test_segment_redirect_dirs_first_line_only() -> str:
    """`_segment_redirect_dirs` reads only the segment's first physical line
    (via `_git_rest_tokens`/`_first_line`), so a heredoc body that merely
    *mentions* `git -C /tmp` as prose cannot inject a spurious redirect target
    into a real (ambient) commit — the same anchoring guarantee is_mutating_segment
    relies on.
    """
    if cmg._segment_redirect_dirs("git -C /repo checkout -b x") != ["/repo"]:
        raise AssertionError("expected ['/repo'] captured from a first-line -C redirect")
    heredoc_commit = 'git commit -m "$(cat <<\'EOF\'\nsee git -C /tmp status for context\nEOF\n)"'
    dirs = cmg._segment_redirect_dirs(heredoc_commit)
    if dirs:
        raise AssertionError(f"a heredoc-body -C mention must not be captured as a redirect, got {dirs!r}")
    return "_segment_redirect_dirs captures first-line redirects only, ignores heredoc-body mentions"


def test_segment_redirect_dirs_expands_home() -> str:
    """dev-env#1587: the instructions write `git -C ~/Git/<repo>`, and the hook sees the raw
    text. An unexpanded `~` or `$HOME` would never resolve, so the guard would fail open."""
    want = os.path.expanduser("~") + "/Git/dev-env"
    for cmd in ("git -C ~/Git/dev-env checkout -b x",
                'git -C "$HOME/Git/dev-env" checkout -b x',
                "git -C ${HOME}/Git/dev-env checkout -b x"):
        got = cmg._segment_redirect_dirs(cmd)
        if got != [want]:
            raise AssertionError(f"{cmd!r}: expected [{want!r}], got {got!r}")
    if cmg._segment_redirect_dirs("git -C $HOMEDIR/x checkout -b x") != ["$HOMEDIR/x"]:
        raise AssertionError("only a whole $HOME token is expanded, not a longer name")
    return "_segment_redirect_dirs expands ~, $HOME and ${HOME} in a -C target"


def test_is_allowlisted_root_journal_carveout() -> str:
    """dev-env#576 carve-out: a redirect target whose resolved toplevel EXACTLY
    matches the configured journal path (default: the real
    C:/Users/brown/Git/engineering-journal, separator- and case-normalized) is
    exempt, while every other repo — INCLUDING one that merely shares the same
    basename at a different path — is not (dev-env#576/PR#584 review finding:
    the original implementation matched on basename alone, which would have
    wrongly exempted the last case below).
    """
    exempt = [
        "C:/Users/brown/Git/engineering-journal",
        "C:\\Users\\brown\\Git\\engineering-journal",
        "C:/Users/brown/Git/engineering-journal/",
    ]
    for root in exempt:
        if not cmg._is_allowlisted_root(root):
            raise AssertionError(f"expected {root!r} to be carve-out-exempt")
    not_exempt = (
        "C:/Users/brown/Git/career-playbook",
        "C:/Users/brown/Git/dev-env",
        "C:/x/engineering-journal-notes",
        "C:/other/place/engineering-journal",  # same basename, wrong path -- must NOT match
    )
    for root in not_exempt:
        if cmg._is_allowlisted_root(root):
            raise AssertionError(f"{root!r} must NOT be carve-out-exempt")
    return "engineering-journal redirect target is carve-out-exempt by exact path; same-basename-elsewhere is not"


def test_tokenize_quoted_redirect_path_with_space() -> str:
    """dev-env#576/PR#584 review finding: a plain whitespace `.split()` shatters
    a quoted redirect value containing a space into multiple bogus tokens,
    silently defeating the block for any Windows path under a
    space-containing directory (e.g. "C:/Program Files/..."). `_tokenize` must
    capture it as one token via a quote-aware split.
    """
    cmd = 'git -C "C:/Program Files/some-canonical" checkout -b foo'
    dirs = cmg._segment_redirect_dirs(cmd)
    if dirs != ["C:/Program Files/some-canonical"]:
        raise AssertionError(f"expected the quoted space-bearing path captured whole, got {dirs!r}")
    if not cmg.is_mutating_segment(cmd):
        raise AssertionError("quoted -C target with a mutating verb must still classify as mutating")
    return "_tokenize captures a quoted, space-bearing redirect path as one token (dev-env#576/PR#584)"


def test_tokenize_falls_back_on_unbalanced_quote() -> str:
    """`_tokenize` must fall back to a plain whitespace split (not raise) when
    shlex hits unbalanced quoting -- the exact shape `_first_line()` produces
    when it truncates a real multi-line heredoc/command-substitution segment
    mid-quote. The real segment is `git commit -m "$(cat <<'EOF'\\n...\\nEOF\\n)"`
    (see test_commit_with_heredoc_command_sub_message_still_classified);
    `_first_line()` keeps only `git commit -m "$(cat <<'EOF'` -- one opening
    double-quote with no closing partner on this truncated line (the `'EOF'`
    single-quote pair IS balanced on its own). This is what keeps the existing
    heredoc-still-classifies-as-mutating tests passing rather than crashing
    the hook on a ValueError.
    """
    truncated = "commit -m \"$(cat <<'EOF'"
    tokens = cmg._tokenize(truncated)
    if tokens != truncated.split():
        raise AssertionError(f"expected fallback to plain .split() on unbalanced quote, got {tokens!r}")
    return "_tokenize falls back to plain split() on unbalanced quoting instead of raising"


def test_resolve_git_toplevel_failsopen_on_null_byte() -> str:
    """dev-env#576/PR#584 review finding: a redirect dir containing a null byte
    makes `subprocess.run`'s `Popen` raise `ValueError: embedded null
    character`, which was NOT in `_resolve_git_toplevel`'s except tuple and
    crashed the hook outright (verified end-to-end before this fix: exit 1
    with a traceback, instead of exit 0 fail-open). This is a newly-relevant
    case because dev-env#576 routes a command-string-derived value (a
    redirect target) into this function, not just the harness-provided cwd.
    """
    result = cmg._resolve_git_toplevel("C:/some/path\x00with/null")
    if result is not None:
        raise AssertionError(f"expected None (fail open) on a null-byte path, got {result!r}")
    return "_resolve_git_toplevel returns None (fail open) on a null-byte path rather than raising"


def test_memoized_toplevel_dedupes_across_callers() -> str:
    """dev-env#758: `_memoized_toplevel(path, cache)` must call
    `_resolve_git_toplevel` at most once per distinct path, no matter how many
    separate call sites ask for it with the same `cache` dict — this is the
    mechanism `main()` relies on to avoid resolving an identical `cwd` twice
    (once inside `_is_live_worktree()`'s liveness check, once again in the
    ambient branch) in the narrow case where cwd is worktree-shaped with a
    `.git` link present but git resolves it to a different root (not live).

    Also confirms a `None` result (git couldn't resolve the path) is itself
    memoized rather than retried — the pre-existing `_blockable_redirect_root`
    memoization already relied on this (a resolution failure is stable within
    one command), and `_memoized_toplevel` must preserve it now that both
    call sites share the one helper.
    """
    original_resolve = cmg._resolve_git_toplevel
    calls = {"n": 0}

    def _counting_resolve(path):
        calls["n"] += 1
        return None if path == "C:/unresolvable" else f"RESOLVED:{path}"

    try:
        cmg._resolve_git_toplevel = _counting_resolve

        cache = {}
        first = cmg._memoized_toplevel("C:/some/cwd", cache)
        second = cmg._memoized_toplevel("C:/some/cwd", cache)
        if first != "RESOLVED:C:/some/cwd" or second != first:
            raise AssertionError(f"expected consistent resolved value, got {first!r} then {second!r}")
        if calls["n"] != 1:
            raise AssertionError(f"expected exactly 1 resolver call for a repeated path, got {calls['n']}")

        none_result_first = cmg._memoized_toplevel("C:/unresolvable", cache)
        none_result_second = cmg._memoized_toplevel("C:/unresolvable", cache)
        if none_result_first is not None or none_result_second is not None:
            raise AssertionError("expected None to be memoized, not just non-None results")
        if calls["n"] != 2:
            raise AssertionError(f"expected exactly 1 additional resolver call for the None-path, got {calls['n'] - 1}")

        third = cmg._memoized_toplevel("C:/another/cwd", cache)
        if third != "RESOLVED:C:/another/cwd" or calls["n"] != 3:
            raise AssertionError(f"expected a distinct path to still resolve fresh, got {third!r}, calls={calls['n']}")
    finally:
        cmg._resolve_git_toplevel = original_resolve

    return "_memoized_toplevel resolves each distinct path at most once, including a memoized None (dev-env#758)"


# dev-env#749: fixtures for the _worktree_root_from_cwd / _is_live_worktree tests below.
_WORKTREE_ROOT_FIXTURE = "C:/Users/brown/Git/dev-env/.claude/worktrees/some-worktree-name"
_CANONICAL_FIXTURE = "C:/Users/brown/Git/dev-env"


def test_worktree_root_from_cwd_matches_and_extracts() -> str:
    """dev-env#749: `_worktree_root_from_cwd` extracts the worktree-root PREFIX
    of a cwd anchored inside `.claude/worktrees/<name>`, including when cwd is
    a subdirectory nested deeper inside the worktree — and returns None for a
    cwd that isn't inside one at all (a canonical root, or an unrelated path).
    """
    cases = [
        (_WORKTREE_ROOT_FIXTURE, _WORKTREE_ROOT_FIXTURE, "bare worktree root"),
        (f"{_WORKTREE_ROOT_FIXTURE}/some/nested/path", _WORKTREE_ROOT_FIXTURE, "nested subdirectory cwd"),
        (
            "C:\\Users\\brown\\Git\\dev-env\\.CLAUDE\\WORKTREES\\Some-Worktree-Name",
            "C:\\Users\\brown\\Git\\dev-env\\.CLAUDE\\WORKTREES\\Some-Worktree-Name",
            "mixed-separator, uppercase variant",
        ),
    ]
    for cwd, expected_root, label in cases:
        got = cmg._worktree_root_from_cwd(cwd)
        if got != expected_root:
            raise AssertionError(f"{label}: expected {expected_root!r}, got {got!r} for cwd {cwd!r}")

    non_worktree = (_CANONICAL_FIXTURE, "C:/Users/brown/Git/unrelated-repo")
    for cwd in non_worktree:
        got = cmg._worktree_root_from_cwd(cwd)
        if got is not None:
            raise AssertionError(f"expected None for non-worktree cwd {cwd!r}, got {got!r}")
    return f"{len(cases)} worktree-shaped extractions + {len(non_worktree)} non-worktree None cases correct"


_SIBLING_WORKTREE_ROOT_FIXTURE = "C:/Users/brown/Git/dev-env-worktrees/some-worktree-name"


def test_worktree_root_from_cwd_matches_and_extracts_sibling_directory_convention() -> str:
    """dev-env#760: `_worktree_root_from_cwd` also extracts the worktree-root PREFIX for
    the sibling-directory convention (`<repo>-worktrees/<name>`, e.g.
    `dev-env-worktrees/adr-096-correction` from real `git worktree list` output), mirroring
    `test_worktree_root_from_cwd_matches_and_extracts`'s coverage of the nested convention.
    A bare-suffix sibling with no `-worktrees` marker (e.g. `dev-env-188`) stays unmatched,
    same as `_worktree_canon.py`'s identical contract.
    """
    cases = [
        (_SIBLING_WORKTREE_ROOT_FIXTURE, _SIBLING_WORKTREE_ROOT_FIXTURE, "bare sibling-directory worktree root"),
        (f"{_SIBLING_WORKTREE_ROOT_FIXTURE}/some/nested/path", _SIBLING_WORKTREE_ROOT_FIXTURE, "nested subdirectory cwd"),
    ]
    for cwd, expected_root, label in cases:
        got = cmg._worktree_root_from_cwd(cwd)
        if got != expected_root:
            raise AssertionError(f"{label}: expected {expected_root!r}, got {got!r} for cwd {cwd!r}")

    bare_suffix = "C:/Users/brown/Git/dev-env-188"
    got = cmg._worktree_root_from_cwd(bare_suffix)
    if got is not None:
        raise AssertionError(f"expected None for bare-suffix sibling cwd {bare_suffix!r}, got {got!r}")
    return f"{len(cases)} sibling-directory-convention extractions + 1 bare-suffix-sibling None case correct"


def test_is_live_worktree_decision_table() -> str:
    """Mirrors `test_worktree_path_check.py`'s `test_worktree_is_live_decision_table`
    (ADR-024's dev-env#328 addendum) for this file's copy of the same liveness
    logic (dev-env#749).
    """
    wt = _WORKTREE_ROOT_FIXTURE
    canon = _CANONICAL_FIXTURE
    cases = [
        # (label, git_link_is_file, git_toplevel_return, expected_live)
        ("live: .git present as a file, toplevel == worktree_root", True, wt, True),
        ("orphan: .git link missing", False, wt, False),
        ("orphan: git resolves up to canonical root", True, canon, False),
        ("orphan: git returns unrelated path", True, "C:/somewhere/else", False),
        (".git present but git exec failed (None) -> don't false-block", True, None, True),
        ("live: toplevel differs only by case/sep", True, wt.replace("/", "\\").upper(), True),
        (
            "not live: .git present but as a DIRECTORY, not a file (dev-env#760 review finding — "
            "a genuine canonical clone at a worktree-shaped path must not be treated as live)",
            False,
            wt,
            False,
        ),
    ]
    for label, link_is_file, top, expected in cases:
        live = cmg._is_live_worktree(
            wt,
            wt,
            path_isfile=lambda _p, _is_file=link_is_file: _is_file,
            git_toplevel=lambda _c, _top=top: _top,
        )
        if live != expected:
            raise AssertionError(f"{label}: _is_live_worktree = {live}, expected {expected}")
    return f"{len(cases)} liveness combinations classified correctly"


def test_is_live_worktree_short_circuits_before_git() -> str:
    """When the .git link is missing, git_toplevel must not even be consulted
    — mirrors test_worktree_path_check.py's identical short-circuit test.
    """
    called = {"n": 0}

    def _spy(_cwd):
        called["n"] += 1
        return _WORKTREE_ROOT_FIXTURE

    live = cmg._is_live_worktree(
        _WORKTREE_ROOT_FIXTURE, _WORKTREE_ROOT_FIXTURE, path_isfile=lambda _p: False, git_toplevel=_spy
    )
    if live is not False:
        raise AssertionError("missing .git link should yield not-live")
    if called["n"] != 0:
        raise AssertionError("git_toplevel was called despite missing .git link (no short-circuit)")
    return "missing .git link blocks without spawning git"


def test_is_live_worktree_rejects_git_directory() -> str:
    """dev-env#760 review finding: a genuine canonical checkout (a real `git clone`, whose
    `.git` is a DIRECTORY) that happens to sit at a worktree-shaped path must not be treated
    as a live worktree. Exercises the REAL default (`os.path.isfile`, not a stubbed lambda)
    against a real filesystem directory named `.git`, proving the fix — `os.path.exists`
    would have wrongly returned True here.
    """
    with tempfile.TemporaryDirectory() as tmp:
        worktree_shaped_root = Path(tmp) / ".claude" / "worktrees" / "actually-a-clone"
        (worktree_shaped_root / ".git").mkdir(parents=True)  # .git as a DIRECTORY, not a file
        live = cmg._is_live_worktree(str(worktree_shaped_root), str(worktree_shaped_root))
        if live is not False:
            raise AssertionError("a worktree-shaped path whose .git is a directory must not be live")
    return "a real .git directory (not file) at a worktree-shaped path is correctly not-live (dev-env#760)"


def test_blockable_ambient_root_guards_against_worktree_shaped_resolution() -> str:
    """Review finding, dev-env#749: mirrors `_blockable_redirect_root`'s
    identical worktree-confirmation guard. The ambient branch's original
    invariant ("cwd already failed the worktree pattern, so any resolved
    toplevel IS canonical") no longer strictly holds once cwd_is_worktree can
    be False for a cwd that IS worktree-shaped but wasn't confirmed live —
    `_blockable_ambient_root` closes that latent gap.

    As of dev-env#774, the guard is git-membership-based (`_is_confirmed_worktree_root`)
    rather than a bare `_WORKTREE_RE.search(root)` shape check -- the cache dict is
    pre-seeded here so this stays a hermetic, subprocess-free unit test rather than
    spawning a real `git worktree list` against these fixture paths (one of which,
    `_CANONICAL_FIXTURE`, happens to be a real path on the dev machine but must not be
    depended on as one by this test).
    """
    cache = {}
    if cmg._blockable_ambient_root(None, cache) is not None:
        raise AssertionError("None input should stay None")

    cache[_CANONICAL_FIXTURE] = [{"path": _CANONICAL_FIXTURE, "branch": "main"}]
    if cmg._blockable_ambient_root(_CANONICAL_FIXTURE, cache) != _CANONICAL_FIXTURE:
        raise AssertionError("a canonical (non-worktree) root should pass through unchanged")

    cache[_WORKTREE_ROOT_FIXTURE] = [
        {"path": _CANONICAL_FIXTURE, "branch": "main"},
        {"path": _WORKTREE_ROOT_FIXTURE, "branch": "claude/x"},
    ]
    if cmg._blockable_ambient_root(_WORKTREE_ROOT_FIXTURE, cache) is not None:
        raise AssertionError("a git-confirmed LINKED worktree root must not be treated as blockable")
    return "_blockable_ambient_root guards against a git-confirmed worktree root (dev-env#749 review finding; git-membership-based, dev-env#774)"


def test_blockable_ambient_root_guards_against_sibling_directory_worktree_shaped_resolution() -> str:
    """dev-env#760: mirrors test_blockable_ambient_root_guards_against_worktree_shaped_resolution
    for the sibling-directory convention -- a resolved root shaped like `<repo>-worktrees/<name>`
    must not be treated as blockable either, when git confirms it as a LINKED worktree entry.
    """
    cache = {
        _SIBLING_WORKTREE_ROOT_FIXTURE: [
            {"path": _CANONICAL_FIXTURE, "branch": "main"},
            {"path": _SIBLING_WORKTREE_ROOT_FIXTURE, "branch": "claude/x"},
        ]
    }
    if cmg._blockable_ambient_root(_SIBLING_WORKTREE_ROOT_FIXTURE, cache) is not None:
        raise AssertionError("a git-confirmed sibling-directory-convention worktree root must not be treated as blockable")
    return "_blockable_ambient_root guards against a git-confirmed sibling-directory-convention worktree root (dev-env#760; git-membership-based, dev-env#774)"


def test_is_confirmed_worktree_root_decision_table() -> str:
    """dev-env#774: `_is_confirmed_worktree_root` decides via `git worktree list`
    membership (pre-seeded cache -- no real subprocess), not path shape:

      - `root` as the list's FIRST (canonical) entry -> not confirmed a worktree
        (blockable), regardless of whether its path string looks worktree-shaped
        (the gap (a) fix: an independently-cloned canonical at a worktree-shaped
        path is its own sole/first entry, never a linked one).
      - `root` as a LATER (linked) entry -> confirmed a worktree (not blockable).
      - git unable to answer at all (empty/None cache value) -> falls back to the
        path-shape regex (the "backstop" half of dev-env#774's "replace (or
        backstop)" framing).
    """
    cache = {}

    # An independent clone at a worktree-shaped path: its own git worktree list
    # reports only itself, as the canonical (first) entry.
    cache[_WORKTREE_ROOT_FIXTURE] = [{"path": _WORKTREE_ROOT_FIXTURE, "branch": ""}]
    if cmg._is_confirmed_worktree_root(_WORKTREE_ROOT_FIXTURE, cache):
        raise AssertionError(
            "an independent clone at a worktree-shaped path (sole/canonical entry) "
            "must NOT be confirmed a worktree (dev-env#774 gap (a))"
        )

    # A genuinely linked worktree: canonical is a DIFFERENT path, this root is a later entry.
    cache[_CANONICAL_FIXTURE + "/linked"] = [
        {"path": _CANONICAL_FIXTURE, "branch": "main"},
        {"path": _CANONICAL_FIXTURE + "/linked", "branch": "claude/x"},
    ]
    if not cmg._is_confirmed_worktree_root(_CANONICAL_FIXTURE + "/linked", cache):
        raise AssertionError("a git-confirmed LINKED worktree entry must be confirmed a worktree")

    # git couldn't resolve anything at all for this root (empty list) -> falls back to shape.
    cache["C:/some/unresolvable/path"] = []
    if cmg._is_confirmed_worktree_root("C:/some/unresolvable/path", cache):
        raise AssertionError("a non-worktree-shaped path with no git answer must fall back to the (non-matching) shape check")
    cache[_WORKTREE_ROOT_FIXTURE + "-fallback"] = None
    if not cmg._is_confirmed_worktree_root(_WORKTREE_ROOT_FIXTURE + "-fallback", cache):
        raise AssertionError(
            "a worktree-SHAPED path with no git answer at all must fall back to the "
            "path-shape regex (the backstop half of dev-env#774)"
        )
    return "_is_confirmed_worktree_root: canonical (first) entry not confirmed, linked entry confirmed, git-unavailable falls back to shape (dev-env#774)"


def test_memoized_worktree_list_dedupes_across_callers() -> str:
    """Mirrors `test_memoized_toplevel_dedupes_across_callers` (dev-env#758) for the new
    `_memoized_worktree_list` cache (dev-env#774): at most one `_resolve_worktree_list` call
    per distinct root, including a memoized `None` (git couldn't resolve that root at all).
    """
    original_resolve = cmg._resolve_worktree_list
    calls = {"n": 0}

    def _counting_resolve(root):
        calls["n"] += 1
        return None if root == "C:/unresolvable" else [{"path": root, "branch": "main"}]

    try:
        cmg._resolve_worktree_list = _counting_resolve

        cache = {}
        first = cmg._memoized_worktree_list("C:/some/root", cache)
        second = cmg._memoized_worktree_list("C:/some/root", cache)
        if first != second or first != [{"path": "C:/some/root", "branch": "main"}]:
            raise AssertionError(f"expected consistent resolved value, got {first!r} then {second!r}")
        if calls["n"] != 1:
            raise AssertionError(f"expected exactly 1 resolver call for a repeated root, got {calls['n']}")

        none_first = cmg._memoized_worktree_list("C:/unresolvable", cache)
        none_second = cmg._memoized_worktree_list("C:/unresolvable", cache)
        if none_first is not None or none_second is not None:
            raise AssertionError("expected None to be memoized, not just non-None results")
        if calls["n"] != 2:
            raise AssertionError(f"expected exactly 1 additional resolver call for the None-root, got {calls['n'] - 1}")
    finally:
        cmg._resolve_worktree_list = original_resolve

    return "_memoized_worktree_list resolves each distinct root at most once, including a memoized None (dev-env#774, mirrors dev-env#758)"


def test_resolve_worktree_list_failsopen_on_timeout_and_oserror() -> str:
    """Mirrors `test_resolve_git_toplevel_failsopen_on_timeout_and_oserror` for the new
    `_resolve_worktree_list` (dev-env#774) -- the fail-open guarantee `_is_confirmed_worktree_root`'s
    backstop path relies on.
    """
    import subprocess as _subprocess_module

    original_run = cmg.subprocess.run

    def _raise_timeout(*args, **kwargs):
        raise _subprocess_module.TimeoutExpired(cmd="git", timeout=10)

    def _raise_oserror(*args, **kwargs):
        raise OSError("git binary not found")

    try:
        cmg.subprocess.run = _raise_timeout
        result = cmg._resolve_worktree_list("C:/some/root")
        if result is not None:
            raise AssertionError(f"expected None on TimeoutExpired, got {result!r}")

        cmg.subprocess.run = _raise_oserror
        result = cmg._resolve_worktree_list("C:/some/root")
        if result is not None:
            raise AssertionError(f"expected None on OSError, got {result!r}")
    finally:
        cmg.subprocess.run = original_run

    return "_resolve_worktree_list returns None on both TimeoutExpired and OSError (fail-open guarantee, dev-env#774)"


def main_unit() -> list:
    return [
        ("mutating verbs classified as mutating", test_mutating_verbs_classified_as_mutating),
        ("read-only commands classified as safe", test_readonly_commands_classified_as_safe),
        ("_ALWAYS_MUTATING_VERBS constant pinned (dev-env#514)", test_always_mutating_verbs_constant),
        ("gh pr merge -d/--delete-branch classified as mutating (dev-env#558)", test_gh_pr_merge_delete_branch_classified_as_mutating),
        ("gh pr merge without delete-branch classified as safe (dev-env#558)", test_gh_pr_merge_without_delete_branch_classified_as_safe),
        ("classify() flags gh pr merge --delete-branch (dev-env#558)", test_classify_flags_gh_pr_merge_delete_branch),
        ("classify() allows bare gh pr merge (dev-env#558)", test_classify_allows_bare_gh_pr_merge),
        ("gh pr merge -d override bypasses (dev-env#558)", test_gh_pr_merge_override_bypasses),
        ("gh pr merge -d mention in heredoc does not trigger (dev-env#558)", test_gh_pr_merge_delete_branch_mention_in_heredoc_does_not_trigger),
        ("classify() finds first mutating segment", test_classify_returns_first_mutating_segment),
        ("classify() returns None when all safe", test_classify_returns_none_when_all_segments_safe),
        ("heredoc mention does not trigger", test_heredoc_mention_does_not_trigger),
        ("heredoc command-substitution body not classified", test_heredoc_command_substitution_body_not_classified),
        ("real command after heredoc catsub still classified", test_real_command_after_heredoc_catsub_still_classified),
        ("override mention at heredoc body line start does not bypass", test_override_mention_at_heredoc_body_line_start_does_not_bypass),
        ("quoted && with fake verb not misclassified (dev-env#511)", test_quoted_ampersand_with_fake_verb_not_misclassified),
        ("bare heredoc body starting with verb not misclassified (dev-env#511)", test_bare_heredoc_body_starting_with_verb_not_misclassified),
        ("pipe splits and classifies mutating segment", test_pipe_splits_and_classifies_mutating_segment),
        ("pipe inside quotes does not falsely split", test_pipe_inside_quotes_does_not_falsely_split),
        ("commit with heredoc command-sub message still classified (dev-env#511 follow-up)", test_commit_with_heredoc_command_sub_message_still_classified),
        ("bare heredoc commit message still classified (dev-env#511 follow-up)", test_bare_heredoc_commit_message_still_classified),
        ("redirect mention in heredoc body does not skip real mutating command (dev-env#511 follow-up)", test_redirect_mention_in_heredoc_body_does_not_skip_real_mutating_command),
        ("DOTALL alternative would have been wrong (dev-env#511 follow-up)", test_dotall_alternative_would_have_been_wrong),
        ("env-prefixed mutating command still classified", test_env_prefixed_mutating_command_still_classified),
        ("cd redirect takes whole command out of scope", test_cd_redirect_takes_whole_command_out_of_scope),
        ("mutating segment before a later cd still detected (dev-env#762 review)", test_mutating_segment_before_a_later_cd_still_detected),
        ("-C/--git-dir/--work-tree redirect captured + classified (dev-env#576)", test_dashC_redirect_captured_and_classified),
        ("flag-prefixed stash pop/apply classified as mutating", test_flag_prefixed_stash_pop_apply_classified_as_mutating),
        ("env-prefixed cd recognized as redirect", test_env_prefixed_cd_recognized_as_redirect),
        ("override anchored prefix bypasses", test_override_anchored_prefix_bypasses),
        ("override mention-only does not bypass", test_override_mention_only_does_not_bypass),
        ("_resolve_git_toplevel fails open on timeout/OSError", test_resolve_git_toplevel_failsopen_on_timeout_and_oserror),
        ("_parse_git_prefix captures redirect dirs (dev-env#576)", test_parse_git_prefix_captures_redirect_dirs),
        ("--work-tree/--git-dir/-C redirect classified as mutating (dev-env#576)", test_work_tree_and_git_dir_redirect_classified_as_mutating),
        ("_segment_redirect_dirs first-line only (dev-env#576)", test_segment_redirect_dirs_first_line_only),
        ("_segment_redirect_dirs expands ~ and $HOME (dev-env#1587)", test_segment_redirect_dirs_expands_home),
        ("_is_allowlisted_root journal carve-out (dev-env#576)", test_is_allowlisted_root_journal_carveout),
        ("_tokenize captures quoted space-bearing redirect path (dev-env#576/PR#584)", test_tokenize_quoted_redirect_path_with_space),
        ("_tokenize falls back on unbalanced quote (dev-env#576/PR#584)", test_tokenize_falls_back_on_unbalanced_quote),
        ("_resolve_git_toplevel fails open on null byte (dev-env#576/PR#584)", test_resolve_git_toplevel_failsopen_on_null_byte),
        ("_memoized_toplevel dedupes across callers, incl. a memoized None (dev-env#758)", test_memoized_toplevel_dedupes_across_callers),
        ("_worktree_root_from_cwd matches and extracts (dev-env#749)", test_worktree_root_from_cwd_matches_and_extracts),
        ("_worktree_root_from_cwd matches and extracts, sibling-directory convention (dev-env#760)", test_worktree_root_from_cwd_matches_and_extracts_sibling_directory_convention),
        ("_is_live_worktree decision table (dev-env#749)", test_is_live_worktree_decision_table),
        ("_is_live_worktree short-circuits before git (dev-env#749)", test_is_live_worktree_short_circuits_before_git),
        ("_is_live_worktree rejects a real .git directory (dev-env#760 review finding)", test_is_live_worktree_rejects_git_directory),
        ("_blockable_ambient_root guards against worktree-shaped resolution (dev-env#749 review finding)", test_blockable_ambient_root_guards_against_worktree_shaped_resolution),
        ("_blockable_ambient_root guards against sibling-directory worktree-shaped resolution (dev-env#760)", test_blockable_ambient_root_guards_against_sibling_directory_worktree_shaped_resolution),
        ("_is_confirmed_worktree_root decision table (dev-env#774)", test_is_confirmed_worktree_root_decision_table),
        ("_memoized_worktree_list dedupes across callers, incl. a memoized None (dev-env#774)", test_memoized_worktree_list_dedupes_across_callers),
        ("_resolve_worktree_list fails open on timeout/OSError (dev-env#774)", test_resolve_worktree_list_failsopen_on_timeout_and_oserror),
    ]


# --------------------------------------------------------------------------
# Layer 2: end-to-end subprocess tests
# --------------------------------------------------------------------------

# A hang guard, not a speed bar. One hook run takes about 0.3 s idle and 6 s on average on a
# machine at 100% CPU, with single runs past 30 s there (dev-env#1616).
_HOOK_TIMEOUT = 120
# The end-to-end cases run this many at a time (see main()).
_WORKERS = 4


def _run_hook(payload: dict, env_overrides: dict = None) -> subprocess.CompletedProcess:
    """Run the real hook over stdin. `env_overrides`, when given, merges onto
    a copy of the current environment (rather than replacing it wholesale) so
    a test can redirect e.g. CANONICAL_MUTATE_GUARD_JOURNAL_PATH at a
    disposable temp dir without losing PATH/other inherited variables the
    subprocess needs (to find `git`, etc.).
    """
    # A suite run inside a cloud session must still see the guard block (dev-env#1545).
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_REMOTE"}
    env.update(env_overrides or {})
    # The hook gives each git call 10 s and fails open when it runs out, so on a starved machine a
    # case that expects a block saw an allow (dev-env#1766). The real hook still runs, with patient
    # git timeouts; the fail-open-on-timeout path has its own unit cases.
    return subprocess.run(
        patient_argv(MODULE_PATH),
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=_HOOK_TIMEOUT,
        env=env,
    )


_TEMPLATES: "dict[str, Path]" = {}
_TEMPLATES_LOCK = threading.Lock()


def _rmtree(path: Path) -> None:
    def clear_readonly(func, p, _exc):  # git writes its object files read-only
        os.chmod(p, stat.S_IWRITE)
        func(p)
    hook = "onexc" if sys.version_info >= (3, 12) else "onerror"
    shutil.rmtree(path, **{hook: clear_readonly})


def _template(kind: str) -> Path:
    """One built fixture repo per kind per process, removed at exit (dev-env#1616).

    Building a repo is three git launches ("plain") or five ("committed"); under load each
    costs about 2 s, and the end-to-end tests build about 40. Neither kind records its own
    path anywhere in .git, so a plain copy is a complete repo in its new place.
    """
    with _TEMPLATES_LOCK:
        if kind not in _TEMPLATES:
            root = Path(tempfile.mkdtemp(prefix=f"cmg-template-{kind}-")).resolve()
            atexit.register(_rmtree, root)
            _build_throwaway_repo(root)
            if kind == "committed":
                subprocess.run(
                    ["git", "-C", str(root), "commit", "--allow-empty", "-q", "-m", "init"],
                    check=True, capture_output=True,
                )
                subprocess.run(["git", "-C", str(root), "branch", "-M", "main"], check=True, capture_output=True)
            config = (root / ".git" / "config").read_text(encoding="utf-8")
            if root.name in config:
                raise AssertionError(f"template .git/config names its own folder, so a copy can't stand alone:\n{config}")
            _TEMPLATES[kind] = root
        return _TEMPLATES[kind]


def _init_throwaway_repo(root: Path) -> None:
    """A minimal real git repo at `root` so `git -C <root> rev-parse --show-toplevel`
    resolves for real — the hook's canonical-root resolution step needs an actual
    repo, not a bare temp dir. Copied from a once-built template (dev-env#1616).
    """
    shutil.copytree(_template("plain"), root, dirs_exist_ok=True)


def _build_throwaway_repo(root: Path) -> None:
    """Initialize the template repo `_init_throwaway_repo` copies.

    `-c init.templateDir= -c core.hooksPath=` neutralizes any global template
    directory / hooks path the developer's machine has configured, so this
    throwaway repo's `git init` can't pick up unrelated local hooks/templates
    and behave differently across machines.
    """
    subprocess.run(
        [
            "git", "-c", "init.templateDir=", "-c", "core.hooksPath=",
            "init", "-q", str(root),
        ],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(root), "config", "user.email", "test@example.com"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(root), "config", "user.name", "Test"],
        check=True, capture_output=True,
    )


def test_main_blocks_mutating_command_from_canonical_root() -> str:
    """The block reason must land on stderr, not stdout — Claude Code
    discards stdout on a PreToolUse hook exit code 2 and surfaces only
    stderr to the model. Asserting against proc.stdout here would pass even
    if the reason were silently invisible to the model.
    """
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "canonical-repo"
        repo.mkdir()
        _init_throwaway_repo(repo)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git checkout -b some-branch"},
            "cwd": str(repo),
        }
        proc = _run_hook(payload)
        if proc.returncode != 2:
            raise AssertionError(
                f"expected exit 2 (block), got {proc.returncode}. "
                f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
            )
        if proc.stdout.strip():
            raise AssertionError(f"expected empty stdout (reason must go to stderr), got {proc.stdout!r}")
        try:
            reason = json.loads(proc.stderr).get("reason", "")
        except json.JSONDecodeError:
            raise AssertionError(f"stderr was not JSON: {proc.stderr!r}")
        if "canonical-mutate-guard" not in reason or "ALLOW_CANONICAL_MUTATE=1" not in reason:
            raise AssertionError(f"block reason missing expected markers: {reason!r}")
        # dev-env#1505 items 5-7: the outcome first, a filled-in remedy, full links, and no
        # redirect history for a command that used no redirect flag.
        root = reason.split("Root    : ", 1)[1].split("\n", 1)[0]
        for want in ("BLOCKED: this command did not run, and nothing in the checkout changed. "
                     "Running it again unchanged is blocked again.",
                     f"worktree add {root}/.claude/worktrees/some-branch -b some-branch origin/main",
                     f"Then run the command in that worktree, giving it and each later command `git -C "
                     f"{root}/.claude/worktrees/some-branch`. Leave out the -b/-c that created the branch",
                     "Background: https://github.com/brownm09/dev-env/issues/453"):
            if want not in reason:
                raise AssertionError(f"block reason missing {want!r}: {reason!r}")
        for unwanted in ("<branch>", "<path>", "dev-env#", "--git-dir", "was issued"):
            if unwanted in reason:
                raise AssertionError(f"block reason still has {unwanted!r}: {reason!r}")
    return ("mutating command from a canonical (non-worktree) git repo blocked (exit 2), reason on "
            "stderr, saying the command did not run and naming the branch in its remedy")


def test_blocked_commit_says_how_to_carry_edits_over() -> str:
    """dev-env#1538: a blocked commit's remedy says how to move the session's own uncommitted
    edits into the new worktree, and to leave other edits alone; a blocked `checkout -b` has no
    edits to carry, so it doesn't. Each carry-over command the message gives must itself pass the
    guard from the canonical checkout, or the remedy would just be blocked again."""
    carry = "The edits you meant to commit are uncommitted in this checkout"
    leave = "Leave alone any changed file you didn't edit"
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "canonical-repo"
        other = Path(tmp) / "other-repo"
        for r in (repo, other):
            r.mkdir()
            _init_throwaway_repo(r)

        def reason_for(command: str, cwd: Path) -> str:
            proc = _run_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                              "tool_input": {"command": command}, "cwd": str(cwd)})
            if proc.returncode != 2:
                raise AssertionError(f"{command!r}: expected exit 2, got {proc.returncode}. "
                                     f"stderr={proc.stderr!r}")
            return json.loads(proc.stderr)["reason"]

        commits = (reason_for("git commit -m 'tidy'", repo),
                   reason_for(f"git -C {repo.as_posix()} commit -m 'tidy'", other))
        for reason in commits:
            for want in (carry, leave, "Run the last command only after the apply succeeds"):
                if want not in reason:
                    raise AssertionError(f"commit block missing {want!r}: {reason!r}")
        branch = reason_for("git checkout -b some-branch", repo)
        for unwanted in (carry, leave, ".patch"):
            if unwanted in branch:
                raise AssertionError(f"checkout -b block has {unwanted!r}: {branch!r}")

        lines = [ln.strip() for ln in commits[0].splitlines()]
        start = next(i for i, ln in enumerate(lines) if ln.startswith(carry))
        cmds = [ln for ln in lines[start + 1:start + 4] if ln.startswith("git ")]
        root = commits[0].split("Root    : ", 1)[1].split("\n", 1)[0]
        hints = [f"git -C {root} status --short", f"git -C {root} rm --cached -- <file>"]
        missing = [h for h in hints if h not in commits[0]]
        if len(cmds) != 3 or missing:
            raise AssertionError(f"expected 3 carry-over commands and hints {missing!r}: {lines!r}")
        patch = (Path(tmp) / "tidy.patch").as_posix()

        def fill(cmd: str) -> str:
            cmd = re.sub(r"[^\s=]*<name>\.patch", patch, cmd)
            return (cmd.replace("<your-paths>", "a.txt b.txt").replace("<file>", "new.txt")
                    .replace("<name>", "tidy"))

        for cmd in cmds + hints:
            proc = _run_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                              "tool_input": {"command": fill(cmd)}, "cwd": str(repo)})
            if proc.returncode != 0:
                raise AssertionError(f"carry-over command {fill(cmd)!r} is blocked by the guard: "
                                     f"exit {proc.returncode}, stderr={proc.stderr!r}")

        # Run the carry-over for real: a.txt staged and b.txt unstaged must both land in the
        # worktree, and both must be restored to HEAD in the index and on disk here, while
        # c.txt (another session's edit) stays as it was (dev-env#1538 review finding 1).
        def git(*args: str) -> str:
            return subprocess.run(["git", "-C", str(repo), *args], check=True,
                                  capture_output=True, text=True).stdout
        for name in ("a.txt", "b.txt", "c.txt"):
            (repo / name).write_text("base\n")
        git("add", ".")
        git("commit", "-q", "-m", "base")
        wt = f"{root}/.claude/worktrees/tidy"
        git("worktree", "add", "-q", wt, "-b", "tidy")
        for name in ("a.txt", "b.txt", "c.txt"):
            (repo / name).write_text(f"edited {name}\n")
        git("add", "a.txt")
        for cmd in cmds:
            subprocess.run(shlex.split(fill(cmd)), check=True, capture_output=True)
        for name in ("a.txt", "b.txt"):
            if (Path(wt) / name).read_text() != f"edited {name}\n":
                raise AssertionError(f"{name} did not reach the worktree")
        # --untracked-files=no: the worktree sits under .claude/, untracked in this bare repo.
        status = git("status", "--short", "--untracked-files=no")
        if status.split() != ["M", "c.txt"]:
            raise AssertionError(f"canonical status after restore: {status!r}")
    return ("a blocked commit (ambient and through -C) names a carry-over the guard allows and "
            "says to leave others' edits alone, and running it moves staged and unstaged edits "
            "and leaves another session's alone; a blocked checkout -b says none of it")


def test_main_allows_commit_in_cloud_session() -> str:
    """dev-env#1545: a cloud session (CLAUDE_CODE_REMOTE=true) has its machine to itself, so a
    commit in an attached clone (a plain checkout) is allowed. Any other value still blocks."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "attached-clone"
        repo.mkdir()
        _init_throwaway_repo(repo)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git commit -m 'cloud work'"},
            "cwd": str(repo),
        }
        for value, want in (("true", 0), ("TRUE", 0), ("false", 2), ("", 2)):
            proc = _run_hook(payload, {"CLAUDE_CODE_REMOTE": value})
            if proc.returncode != want:
                raise AssertionError(f"CLAUDE_CODE_REMOTE={value!r}: expected exit {want}, got "
                                     f"{proc.returncode}. stderr={proc.stderr!r}")
    return "a commit in a plain checkout runs in a cloud session and is blocked everywhere else"


def test_branch_hint_names_only_a_branch_the_command_creates() -> str:
    """dev-env#1505 item 6: the remedy's `worktree add` names the branch the blocked command
    creates, read with the classifier's own tokenizer so a `-C <path>` redirect is not taken
    for `switch -C <branch>`."""
    cases = {
        "git checkout -b fix/x": "fix/x",
        "git checkout -B fix/x origin/main": "fix/x",
        "git switch -c feat/y": "feat/y",
        "git switch --create feat/y": "feat/y",
        "git -C C:/repo checkout -b z": "z",
        "git -C C:/repo commit -m 'msg'": "<new-branch>",
        "git -C C:/repo switch main": "<new-branch>",
        "git reset --hard": "<new-branch>",
        "gh pr merge -d": "<new-branch>",
    }
    for cmd, want in cases.items():
        got = cmg._branch_hint(cmd)
        if got != want:
            raise AssertionError(f"_branch_hint({cmd!r}) = {got!r}, want {want!r}")
    return f"{len(cases)} commands: the created branch, or a placeholder, never a -C path"


def test_main_allows_readonly_command_from_canonical_root() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "canonical-repo"
        repo.mkdir()
        _init_throwaway_repo(repo)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git status"},
            "cwd": str(repo),
        }
        proc = _run_hook(payload)
        if proc.returncode != 0:
            raise AssertionError(
                f"expected exit 0 (allow), got {proc.returncode}. stderr={proc.stderr!r}"
            )
    return "git status from a canonical root is allowed (exit 0)"


def test_main_allows_quoted_fake_verb_git_log_from_canonical_root() -> str:
    """End-to-end proof the dev-env#511 fix reaches the real hook process,
    not just the pure classify() function: before the shared-engine
    convergence, this git log would have been wrongly BLOCKED (exit 2) by
    the old regex splitter's quote-mis-split.
    """
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "canonical-repo"
        repo.mkdir()
        _init_throwaway_repo(repo)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": 'git log --grep="foo && git checkout -b evil"'},
            "cwd": str(repo),
        }
        proc = _run_hook(payload)
        if proc.returncode != 0:
            raise AssertionError(
                f"expected exit 0 (allow), got {proc.returncode}. stderr={proc.stderr!r}"
            )
    return "git log with a quoted && + fake verb is allowed end-to-end (dev-env#511)"


def test_main_blocks_commit_with_heredoc_message_from_canonical_root() -> str:
    """End-to-end proof of the /review-caught regression fix: before
    `_first_line()` was added, a real `git commit -m "$(cat <<'EOF' ...)"`
    (this repo's own documented commit-message idiom) would have been
    wrongly ALLOWED (exit 0) — `_GIT_INVOCATION_RE`'s `$`-anchored,
    non-DOTALL match failed outright on the multi-line segment
    `split_top_level` now produces for it.
    """
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "canonical-repo"
        repo.mkdir()
        _init_throwaway_repo(repo)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {
                "command": "git commit -m \"$(cat <<'EOF'\nsubject line\nEOF\n)\""
            },
            "cwd": str(repo),
        }
        proc = _run_hook(payload)
        if proc.returncode != 2:
            raise AssertionError(
                f"expected exit 2 (block), got {proc.returncode}. "
                f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
            )
    return "git commit -m \"$(cat <<'EOF'...)\" is blocked end-to-end (dev-env#511 follow-up)"


def test_main_blocks_gh_pr_merge_delete_branch_from_canonical_root() -> str:
    """dev-env#558 end-to-end: `gh pr merge -d`/`--delete-branch` from a
    canonical (non-worktree) checkout is blocked exactly like a `git
    checkout -b` — same severity, same reason format, same override/worktree
    machinery, reached through is_mutating_gh_segment() instead of
    is_mutating_segment().
    """
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "canonical-repo"
        repo.mkdir()
        _init_throwaway_repo(repo)
        for cmd in ("gh pr merge --delete-branch", "gh pr merge -d"):
            payload = {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": cmd},
                "cwd": str(repo),
            }
            proc = _run_hook(payload)
            if proc.returncode != 2:
                raise AssertionError(
                    f"expected exit 2 (block) for {cmd!r}, got {proc.returncode}. "
                    f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
                )
            if proc.stdout.strip():
                raise AssertionError(f"expected empty stdout for {cmd!r}, got {proc.stdout!r}")
            try:
                reason = json.loads(proc.stderr).get("reason", "")
            except json.JSONDecodeError:
                raise AssertionError(f"stderr was not JSON for {cmd!r}: {proc.stderr!r}")
            if "canonical-mutate-guard" not in reason or cmd not in reason:
                raise AssertionError(f"block reason missing expected markers for {cmd!r}: {reason!r}")
    return "gh pr merge --delete-branch and gh pr merge -d both blocked (exit 2) from a canonical root (dev-env#558)"


def test_main_allows_bare_gh_pr_merge_from_canonical_root() -> str:
    """A bare `gh pr merge` (no delete-branch flag) merges only via the
    GitHub API and touches no local state — must stay allowed even from a
    canonical (non-worktree) root.
    """
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "canonical-repo"
        repo.mkdir()
        _init_throwaway_repo(repo)
        for cmd in ("gh pr merge", "gh pr merge --squash"):
            payload = {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": cmd},
                "cwd": str(repo),
            }
            proc = _run_hook(payload)
            if proc.returncode != 0:
                raise AssertionError(
                    f"expected exit 0 (allow) for {cmd!r}, got {proc.returncode}. stderr={proc.stderr!r}"
                )
    return "bare gh pr merge and gh pr merge --squash allowed (exit 0) from a canonical root (dev-env#558)"


def test_main_allows_gh_pr_merge_delete_branch_from_worktree_cwd() -> str:
    """cwd matching the worktree pattern is out of scope for every mutating
    command this hook recognizes, gh-based or git-based alike — ADR-024's
    hook covers the worktree surface.

    Uses a REAL, `git worktree add`-registered worktree (dev-env#774 review
    finding): a bare (non-git) worktree-shaped directory would pass this test
    only via the UNRELATED non-git-cwd fail-open path (`_resolve_git_toplevel`
    fails entirely, `_blockable_ambient_root(None, ...)` short-circuits) —
    giving zero real coverage of the worktree-cwd exemption this test's name
    and docstring claim to verify.
    """
    with tempfile.TemporaryDirectory() as tmp:
        canonical = Path(tmp) / "canonical-repo"
        wt = canonical / ".claude" / "worktrees" / "some-worktree-name"
        _init_repo_with_live_worktree(canonical, wt)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "gh pr merge --delete-branch"},
            "cwd": str(wt),
        }
        proc = _run_hook(payload)
        if proc.returncode != 0:
            raise AssertionError(
                f"expected exit 0 (out of scope) from a REAL live worktree cwd, got {proc.returncode}. "
                f"stdout={proc.stdout!r}"
            )
    return "gh pr merge --delete-branch from a REAL registered worktree cwd allowed (out of scope, exit 0, dev-env#558; strengthened fixture, dev-env#774)"


def test_main_gh_pr_merge_delete_branch_override_bypasses() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "canonical-repo"
        repo.mkdir()
        _init_throwaway_repo(repo)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "ALLOW_CANONICAL_MUTATE=1 gh pr merge -d"},
            "cwd": str(repo),
        }
        proc = _run_hook(payload)
        if proc.returncode != 0:
            raise AssertionError(
                f"expected exit 0 (override applied), got {proc.returncode}. stderr={proc.stderr!r}"
            )
    return "ALLOW_CANONICAL_MUTATE=1 override bypasses a gh pr merge -d block (exit 0, dev-env#558)"


def test_main_allows_pull_ff_only_blocks_bare_pull() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "canonical-repo"
        repo.mkdir()
        _init_throwaway_repo(repo)

        allowed = _run_hook({
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git pull --ff-only"},
            "cwd": str(repo),
        })
        if allowed.returncode != 0:
            raise AssertionError(f"git pull --ff-only should be allowed, got {allowed.returncode}")

        blocked = _run_hook({
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git pull"},
            "cwd": str(repo),
        })
        if blocked.returncode != 2:
            raise AssertionError(f"bare git pull should be blocked, got {blocked.returncode}")
    return "git pull --ff-only allowed, bare git pull blocked"


def test_main_allows_any_command_from_worktree_cwd() -> str:
    """An *ambient* (no -C/--git-dir/--work-tree redirect) mutating command from
    a worktree-pattern cwd is allowed — it targets the worktree itself, which is
    fine, and ADR-024's hook covers that surface. Since dev-env#576 this is no
    longer "entirely out of scope": a worktree command that redirects a mutating
    verb at a *canonical* checkout IS evaluated (see
    test_main_blocks_redirect_into_canonical_from_worktree_cwd below).

    This fixture (a bare, non-git worktree-shaped directory) covers only the
    NON-GIT-cwd fail-open boundary (dev-env#774 review finding — `_resolve_git_toplevel`
    fails entirely here, so `_blockable_ambient_root(None, ...)` short-circuits before
    ever consulting `_is_confirmed_worktree_root`), not the git-membership-confirmed
    worktree-cwd exemption itself. Real coverage of THAT path — a genuine, `git
    worktree add`-registered worktree — lives in
    `test_main_allows_ambient_mutating_command_from_live_worktree` below; not duplicated
    here to avoid two tests spawning the same real-repo setup for identical coverage.
    """
    with tempfile.TemporaryDirectory() as tmp:
        wt = Path(tmp) / ".claude" / "worktrees" / "some-worktree-name"
        wt.mkdir(parents=True)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git checkout -b foo"},
            "cwd": str(wt),
        }
        proc = _run_hook(payload)
        if proc.returncode != 0:
            raise AssertionError(
                f"expected exit 0 (out of scope) from worktree cwd, got {proc.returncode}. "
                f"stdout={proc.stdout!r}"
            )
    return "ambient (no-redirect) mutating command from a worktree-pattern cwd allowed (exit 0)"


def test_main_override_token_bypasses_block() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "canonical-repo"
        repo.mkdir()
        _init_throwaway_repo(repo)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "ALLOW_CANONICAL_MUTATE=1 git checkout -b foo"},
            "cwd": str(repo),
        }
        proc = _run_hook(payload)
        if proc.returncode != 0:
            raise AssertionError(
                f"expected exit 0 (override applied), got {proc.returncode}. stderr={proc.stderr!r}"
            )
    return "ALLOW_CANONICAL_MUTATE=1 override bypasses the block (exit 0)"


def test_main_failsopen_on_nongit_cwd() -> str:
    """A cwd that is not a git repo at all (git rev-parse fails) fails open —
    the hook cannot determine a canonical root to warn about, so it must not
    block an unrelated non-git directory.
    """
    with tempfile.TemporaryDirectory() as tmp:
        non_repo = Path(tmp) / "not-a-repo"
        non_repo.mkdir()
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git checkout -b foo"},
            "cwd": str(non_repo),
        }
        proc = _run_hook(payload)
        if proc.returncode != 0:
            raise AssertionError(
                f"expected exit 0 (fail open, not a repo), got {proc.returncode}. "
                f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
            )
    return "non-git cwd fails open (exit 0) — cannot resolve a canonical root"


def test_main_failsopen_on_malformed_json() -> str:
    proc = subprocess.run(
        [sys.executable, str(MODULE_PATH)],
        input="{not valid json",
        capture_output=True,
        text=True,
        timeout=_HOOK_TIMEOUT,
    )
    if proc.returncode != 0:
        raise AssertionError(f"expected exit 0 (fail open) on malformed JSON, got {proc.returncode}")
    return "malformed JSON fails open (exit 0)"


def test_main_failsopen_on_nondict_json() -> str:
    """Valid JSON that is not an object (`[]`, `"x"`, `123`, `null`) must fail
    open, not raise an uncaught AttributeError from `data.get(...)` — the
    hook's own documented contract is "fail open on anything unparseable,"
    and a non-dict payload is exactly that even though json.loads() succeeds.
    """
    for payload_str in ("[]", '"x"', "123", "null"):
        proc = subprocess.run(
            [sys.executable, str(MODULE_PATH)],
            input=payload_str,
            capture_output=True,
            text=True,
            timeout=_HOOK_TIMEOUT,
        )
        if proc.returncode != 0:
            raise AssertionError(
                f"expected exit 0 (fail open) on non-dict JSON {payload_str!r}, "
                f"got {proc.returncode}. stderr={proc.stderr!r}"
            )
    return "non-dict JSON payloads ([], \"x\", 123, null) all fail open (exit 0)"


def test_main_failsopen_on_missing_cwd() -> str:
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "git checkout -b foo"},
        # no "cwd" key at all
    }
    proc = _run_hook(payload)
    if proc.returncode != 0:
        raise AssertionError(f"expected exit 0 (fail open) on missing cwd, got {proc.returncode}")
    return "missing cwd fails open (exit 0)"


def test_main_failsopen_on_empty_cwd() -> str:
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "git checkout -b foo"},
        "cwd": "",
    }
    proc = _run_hook(payload)
    if proc.returncode != 0:
        raise AssertionError(f"expected exit 0 (fail open) on empty cwd, got {proc.returncode}")
    return "empty cwd fails open (exit 0)"


def test_main_noop_on_non_bash_tool() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "canonical-repo"
        repo.mkdir()
        _init_throwaway_repo(repo)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Write",
            "tool_input": {"file_path": str(repo / "foo.txt")},
            "cwd": str(repo),
        }
        proc = _run_hook(payload)
        if proc.returncode != 0:
            raise AssertionError(f"expected exit 0 (non-Bash no-op), got {proc.returncode}")
    return "non-Bash tool_name is a no-op (exit 0)"


def test_main_blocks_mutating_command_via_powershell_tool_name() -> str:
    """dev-env#620 (ADR-071 Amendment 4): PowerShell is a sanctioned way to run
    the same mutating commands Bash can, and settings.json now wires this hook
    under a PowerShell PreToolUse matcher too -- so a tool_name of "PowerShell"
    must be evaluated exactly like "Bash", not silently no-op like the
    pre-fix behavior (which is still correct for genuinely unrelated tools,
    e.g. "Write", per test_main_noop_on_non_bash_tool above)."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "canonical-repo"
        repo.mkdir()
        _init_throwaway_repo(repo)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "PowerShell",
            "tool_input": {"command": "git checkout -b some-branch"},
            "cwd": str(repo),
        }
        proc = _run_hook(payload)
        if proc.returncode != 2:
            raise AssertionError(
                f"expected exit 2 (block) for tool_name=PowerShell, got {proc.returncode}. "
                f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
            )
    return "a mutating command from a canonical root is BLOCKED identically for tool_name=PowerShell (dev-env#620)"


def test_main_blocks_mutating_segment_before_a_later_brace_wrapped_cd() -> str:
    """dev-env#762 review, end-to-end proof: the PowerShell conditional-chain
    idiom `A; if ($?) { cd X }` must not let a mutating `A` slip past the
    guard just because a later, unrelated `cd` (now its own segment, thanks
    to this PR's own `{`-split addition) trips the order-insensitive cd-escape.
    See test_mutating_segment_before_a_later_cd_still_detected for the pure
    classify()-level version of this same regression proof."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "canonical-repo"
        repo.mkdir()
        _init_throwaway_repo(repo)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "PowerShell",
            "tool_input": {"command": "git checkout -b some-branch; if ($?) { cd C:/elsewhere }"},
            "cwd": str(repo),
        }
        proc = _run_hook(payload)
        if proc.returncode != 2:
            raise AssertionError(
                f"expected exit 2 (block), got {proc.returncode}. "
                f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
            )
    return "a mutating command before a later brace-wrapped cd is still BLOCKED end-to-end (dev-env#762 review)"


def test_main_empty_stdin_noop() -> str:
    proc = subprocess.run(
        [sys.executable, str(MODULE_PATH)],
        input="",
        capture_output=True,
        text=True,
        timeout=_HOOK_TIMEOUT,
    )
    if proc.returncode != 0:
        raise AssertionError(f"expected exit 0 on empty stdin, got {proc.returncode}")
    return "empty stdin is a no-op (exit 0)"


def test_main_blocks_redirect_into_canonical_from_worktree_cwd() -> str:
    """dev-env#576 core case: a mutating verb redirected at a *canonical*
    checkout via `git -C <canonical>` — issued from a WORKTREE cwd (the exact
    incident shape: `git -C <other-repo> checkout` from a project worktree) — is
    now BLOCKED (exit 2), where the pre-#576 worktree short-circuit allowed it.
    The reason names the resolved TARGET root, not cwd.

    Uses `.as_posix()` for the path embedded in the COMMAND TEXT (not the `cwd`
    JSON field, which isn't tokenized) — matching this codebase's own universal
    forward-slash convention for -C targets. A raw Windows `str(Path)` here
    would embed backslashes that `_tokenize()`'s `shlex.split(posix=True)`
    treats as escape characters outside quotes, corrupting the path (review
    finding on dev-env#576/PR#584 while writing this very test file).
    """
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "canonical-target"
        target.mkdir()
        _init_throwaway_repo(target)
        wt = Path(tmp) / ".claude" / "worktrees" / "some-worktree-name"
        wt.mkdir(parents=True)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": f"git -C {target.as_posix()} checkout -b some-branch"},
            "cwd": str(wt),
        }
        proc = _run_hook(payload)
        if proc.returncode != 2:
            raise AssertionError(
                f"expected exit 2 (block redirect into canonical), got {proc.returncode}. "
                f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
            )
        if proc.stdout.strip():
            raise AssertionError(f"expected empty stdout (reason must go to stderr), got {proc.stdout!r}")
        reason = json.loads(proc.stderr).get("reason", "")
        if "canonical-target" not in reason:
            raise AssertionError(f"block reason must name the resolved target root, got {reason!r}")
    return "git -C <canonical> mutating verb from a worktree cwd blocked, target named (dev-env#576)"


def test_main_allows_redirect_into_journal_carveout_from_worktree_cwd() -> str:
    """dev-env#576 carve-out: a `git -C <journal>` redirect from a worktree cwd
    stays ALLOWED (exit 0) — the documented stub workflow mutates the shared
    journal canonical checkout this way on every PR open/merge, and blocking it
    would force ALLOW_CANONICAL_MUTATE=1 onto an automated path.

    Matched by exact resolved-toplevel path (dev-env#576/PR#584 review finding
    hardened this from a basename-only match), which is overridden here via
    CANONICAL_MUTATE_GUARD_JOURNAL_PATH to point at a disposable temp repo
    rather than the developer's real engineering-journal checkout — this test
    must never touch that real checkout.
    """
    with tempfile.TemporaryDirectory() as tmp:
        journal = Path(tmp) / "engineering-journal"
        journal.mkdir()
        _init_throwaway_repo(journal)
        wt = Path(tmp) / ".claude" / "worktrees" / "some-worktree-name"
        wt.mkdir(parents=True)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": f"git -C {journal.as_posix()} pull"},
            "cwd": str(wt),
        }
        proc = _run_hook(payload, env_overrides={"CANONICAL_MUTATE_GUARD_JOURNAL_PATH": str(journal)})
        if proc.returncode != 0:
            raise AssertionError(
                f"expected exit 0 (journal carve-out), got {proc.returncode}. stderr={proc.stderr!r}"
            )
    return "git -C <journal carve-out path> from a worktree cwd allowed (dev-env#576)"


def test_main_blocks_redirect_into_samename_repo_outside_carveout_path() -> str:
    """dev-env#576/PR#584 review finding, closed: a canonical checkout that
    merely happens to be NAMED `engineering-journal` at some OTHER path is NOT
    exempt — only the one path CANONICAL_MUTATE_GUARD_JOURNAL_PATH names is.
    Pre-fix, the carve-out matched on basename alone and would have wrongly
    exempted this too; this pins the hardened exact-path match end-to-end.
    """
    with tempfile.TemporaryDirectory() as tmp:
        lookalike = Path(tmp) / "engineering-journal"  # same basename, NOT the configured carve-out path
        lookalike.mkdir()
        _init_throwaway_repo(lookalike)
        wt = Path(tmp) / ".claude" / "worktrees" / "some-worktree-name"
        wt.mkdir(parents=True)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": f"git -C {lookalike.as_posix()} checkout -b x"},
            "cwd": str(wt),
        }
        # Deliberately configure the carve-out path to somewhere else entirely
        # so `lookalike` (same basename, different path) is provably not it.
        other_path = Path(tmp) / "actual-carveout-target"
        proc = _run_hook(payload, env_overrides={"CANONICAL_MUTATE_GUARD_JOURNAL_PATH": str(other_path)})
        if proc.returncode != 2:
            raise AssertionError(
                f"expected exit 2 (same-basename repo at a different path must NOT be exempt), "
                f"got {proc.returncode}. stderr={proc.stderr!r}"
            )
    return "same-basename-but-wrong-path repo is correctly NOT carve-out-exempt (dev-env#576/PR#584)"


def test_main_allows_redirect_into_worktree_target() -> str:
    """A `git -C <target>` whose target resolves to a WORKTREE (not a canonical
    root) is allowed — the target is itself isolated, so no shared-checkout
    collision. Proves the block keys off the target's canonical-ness, not merely
    the presence of a redirect flag.

    Uses a REAL, `git worktree add`-registered worktree as the target (dev-env#774)
    — not merely a worktree-SHAPED directory that was independently `git init`'d.
    The latter is exactly the gap (a) scenario this issue closes: an independent
    clone at a worktree-shaped path is now correctly recognized as its OWN
    canonical (via `git worktree list` membership), not exempted on path shape
    alone, so a bare `_init_throwaway_repo` fixture here would now (correctly)
    be BLOCKED rather than allowed — this test's fixture is strengthened to
    prove what its name actually claims.
    """
    with tempfile.TemporaryDirectory() as tmp:
        cwd_repo = Path(tmp) / "canonical-cwd"
        cwd_repo.mkdir()
        _init_throwaway_repo(cwd_repo)
        target_canonical = Path(tmp) / "target-canonical-repo"
        wt_target = target_canonical / ".claude" / "worktrees" / "wt-target"
        _init_repo_with_live_worktree(target_canonical, wt_target)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": f"git -C {wt_target.as_posix()} checkout -b x"},
            "cwd": str(cwd_repo),
        }
        proc = _run_hook(payload)
        if proc.returncode != 0:
            raise AssertionError(
                f"expected exit 0 (target is a REAL registered worktree), got {proc.returncode}. stderr={proc.stderr!r}"
            )
    return "git -C <a REAL registered worktree> mutating verb allowed (target is not canonical, dev-env#576; strengthened fixture, dev-env#774)"


def test_main_blocks_redirect_into_other_canonical_from_canonical_cwd() -> str:
    """The `_REDIRECT_RE` backstop case: a session in canonical repo A that runs
    `git -C <canonical repo B> checkout` — the pre-#576 segment-skip let this
    through even from a non-worktree cwd. Now BLOCKED (exit 2).
    """
    with tempfile.TemporaryDirectory() as tmp:
        repo_a = Path(tmp) / "canonical-a"
        repo_a.mkdir()
        _init_throwaway_repo(repo_a)
        repo_b = Path(tmp) / "canonical-b"
        repo_b.mkdir()
        _init_throwaway_repo(repo_b)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": f"git -C {repo_b.as_posix()} checkout -b x"},
            "cwd": str(repo_a),
        }
        proc = _run_hook(payload)
        if proc.returncode != 2:
            raise AssertionError(
                f"expected exit 2 (redirect into other canonical), got {proc.returncode}. stderr={proc.stderr!r}"
            )
        reason = json.loads(proc.stderr).get("reason", "")
        # dev-env#1505 item 7: the redirect note appears only when a redirect flag was used.
        if ("reached this checkout through -C/--git-dir/--work-tree" not in reason
                or "https://github.com/brownm09/dev-env/issues/576" not in reason):
            raise AssertionError(f"redirect block reason lacks its redirect note: {reason!r}")
        # `checkout -b x` names its branch; a commit through -C names none, so no -b clause then.
        if "Leave out the -b/-c" not in reason:
            raise AssertionError(f"a branch-creating command's remedy should say to drop its -b: {reason!r}")
    with tempfile.TemporaryDirectory() as tmp:
        repo_a, repo_b = Path(tmp) / "a", Path(tmp) / "b"
        for r in (repo_a, repo_b):
            r.mkdir()
            _init_throwaway_repo(r)
        proc = _run_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(repo_a),
                          "tool_input": {"command": f'git -C {repo_b.as_posix()} commit -m "x"'}})
        reason = json.loads(proc.stderr).get("reason", "")
        if "-b <new-branch> origin/main" not in reason or "Leave out the -b/-c" in reason:
            raise AssertionError(f"a commit's remedy should name no branch and no -b clause: {reason!r}")
    return "git -C <other canonical> from a canonical cwd blocked (dev-env#576), with the redirect note"


def test_main_blocks_work_tree_redirect_into_canonical() -> str:
    """The previously-misclassified form: `git --work-tree=<canonical> commit`.
    Before dev-env#576 the leading flag was mistaken for the verb (classified
    non-mutating, never blocked). Now the flag is consumed, `commit` is the verb,
    the target resolves to a canonical root, and it is BLOCKED (exit 2).
    """
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "canonical-wt-target"
        target.mkdir()
        _init_throwaway_repo(target)
        wt = Path(tmp) / ".claude" / "worktrees" / "some-worktree-name"
        wt.mkdir(parents=True)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": f"git --work-tree={target.as_posix()} commit -m x"},
            "cwd": str(wt),
        }
        proc = _run_hook(payload)
        if proc.returncode != 2:
            raise AssertionError(
                f"expected exit 2 (--work-tree into canonical), got {proc.returncode}. stderr={proc.stderr!r}"
            )
    return "git --work-tree=<canonical> commit blocked (dev-env#576 --work-tree fix)"


def test_main_override_bypasses_redirect_block() -> str:
    """The `ALLOW_CANONICAL_MUTATE=1` override bypasses a redirect-into-canonical
    block exactly like an ambient block — a deliberate, visible human override.
    """
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "canonical-target"
        target.mkdir()
        _init_throwaway_repo(target)
        wt = Path(tmp) / ".claude" / "worktrees" / "some-worktree-name"
        wt.mkdir(parents=True)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": f"ALLOW_CANONICAL_MUTATE=1 git -C {target.as_posix()} checkout -b x"},
            "cwd": str(wt),
        }
        proc = _run_hook(payload)
        if proc.returncode != 0:
            raise AssertionError(
                f"expected exit 0 (override applied), got {proc.returncode}. stderr={proc.stderr!r}"
            )
    return "ALLOW_CANONICAL_MUTATE=1 bypasses a -C-into-canonical block (dev-env#576)"


def test_main_blocks_quoted_space_bearing_redirect_target() -> str:
    """dev-env#576/PR#584 review finding, closed end-to-end: a `-C` target
    quoted because it contains a space (a common shape for a Windows path
    under a space-containing directory, e.g. "C:/Program Files/...") must
    still be recognized and blocked, not silently let through by a naive
    whitespace-based tokenizer.
    """
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "canonical target with space"
        target.mkdir()
        _init_throwaway_repo(target)
        wt = Path(tmp) / ".claude" / "worktrees" / "some-worktree-name"
        wt.mkdir(parents=True)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": f'git -C "{target.as_posix()}" checkout -b some-branch'},
            "cwd": str(wt),
        }
        proc = _run_hook(payload)
        if proc.returncode != 2:
            raise AssertionError(
                f"expected exit 2 (quoted space-bearing -C target blocked), got {proc.returncode}. "
                f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
            )
    return "quoted, space-bearing -C target blocked end-to-end (dev-env#576/PR#584)"


def test_main_blocks_relative_redirect_resolved_against_command_cwd() -> str:
    """dev-env#576/PR#584 review finding, closed end-to-end: a RELATIVE `-C`
    target must resolve against the command's OWN cwd (the payload's `cwd`),
    not the hook script's unrelated process cwd.

    `wt` sits 3 levels below `tmp` (tmp/.claude/worktrees/wt-rel);
    `canonical_sibling` sits directly under `tmp` — so "../../.." from `wt`
    reaches `tmp`, and appending the sibling's own name reaches the real
    canonical repo. Pre-fix, this resolved against the HOOK SCRIPT's own
    process cwd instead (verified: exit 0, allowed) — an unrelated directory
    that does not contain any such path, so the redirect silently missed the
    real collision this PR exists to prevent.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        canonical_sibling = tmp / "canonical-rel-target"
        canonical_sibling.mkdir()
        _init_throwaway_repo(canonical_sibling)
        wt = tmp / ".claude" / "worktrees" / "wt-rel"
        wt.mkdir(parents=True)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git -C ../../../canonical-rel-target checkout -b some-branch"},
            "cwd": str(wt),
        }
        proc = _run_hook(payload)
        if proc.returncode != 2:
            raise AssertionError(
                f"expected exit 2 (relative -C target resolved against command cwd, blocked), "
                f"got {proc.returncode}. stderr={proc.stderr!r}"
            )
    return "relative -C target resolved against the command's own cwd, blocked (dev-env#576/PR#584)"


def _init_repo_with_live_worktree(canonical: Path, worktree_path: Path) -> None:
    """Real canonical repo + a REAL, actually-registered `git worktree add` at
    worktree_path -- for the one test needing genuine worktree liveness, not
    just a worktree-shaped directory (dev-env#749). `git worktree add` needs
    an existing commit, which `_init_throwaway_repo` deliberately doesn't
    create (kept that way since 20+ existing tests in this file rely on its
    no-commit behavior). Mirrors the commit-then-worktree-add sequence already
    proven in `test_journal_canonical_guard.py`'s own `_init_throwaway_repo`.

    The worktree is created on a NEW branch (`-b`), not `main` itself: git
    only allows one worktree to hold a given branch at a time, and `main` is
    already checked out in the canonical after `branch -M main` above --
    confirmed by reproducing `fatal: 'main' is already checked out at ...`
    when this used `worktree add <path> main` directly. Git DOES auto-create
    the nested `.claude/worktrees/` intermediate directories on its own (also
    confirmed while debugging this); that was never the actual gap.
    """
    shutil.copytree(_template("committed"), canonical, dirs_exist_ok=True)
    subprocess.run(
        ["git", "-C", str(canonical), "worktree", "add", "-q", "-b", "worktree-live-branch", str(worktree_path)],
        check=True, capture_output=True,
    )


def test_main_allows_ambient_mutating_command_from_live_worktree() -> str:
    """dev-env#749's explicit ask: "a real worktree still passes." Every other
    worktree-cwd test in this file uses a bare worktree-SHAPED directory that
    was never a real git repo at all -- none of them actually prove the hook
    still gives zero-friction treatment to a genuinely live, registered
    worktree once liveness is confirmed rather than assumed from shape.
    """
    with tempfile.TemporaryDirectory() as tmp:
        canonical = Path(tmp) / "canonical-repo"
        canonical.mkdir()
        worktree_path = canonical / ".claude" / "worktrees" / "real-live-worktree"
        _init_repo_with_live_worktree(canonical, worktree_path)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git checkout -b some-branch"},
            "cwd": str(worktree_path),
        }
        proc = _run_hook(payload)
        if proc.returncode != 0:
            raise AssertionError(
                f"expected exit 0 (live worktree stays zero-friction), got {proc.returncode}. "
                f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
            )
    return "ambient mutating command from a REAL, registered live worktree allowed (exit 0, dev-env#749)"


def test_main_blocks_orphaned_worktree_shaped_cwd_nested_in_canonical() -> str:
    """dev-env#749 core case, reproducing the dev-env#630 live-confirmed
    signature exactly: an orphaned worktree-shaped directory NESTED inside a
    real canonical repo's own tree, with no `.git` of its own. Real git
    naturally walks up and resolves `git rev-parse --show-toplevel` to the
    canonical repo -- no mocking needed. Before this fix, `_WORKTREE_RE`
    matched the path's shape alone and exited 0 without ever asking git;
    after, liveness is confirmed false, cwd falls through to normal
    canonical-root resolution, and the mutating command is correctly blocked
    against the canonical root git actually resolves to.
    """
    with tempfile.TemporaryDirectory() as tmp:
        canonical = Path(tmp) / "canonical-repo"
        canonical.mkdir()
        _init_throwaway_repo(canonical)
        orphan = canonical / ".claude" / "worktrees" / "orphan-name"
        orphan.mkdir(parents=True)  # no .git of its own -- the orphan signature
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git checkout -b some-branch"},
            "cwd": str(orphan),
        }
        proc = _run_hook(payload)
        if proc.returncode != 2:
            raise AssertionError(
                f"expected exit 2 (orphaned worktree-shaped dir resolves to canonical, blocked), "
                f"got {proc.returncode}. stdout={proc.stdout!r} stderr={proc.stderr!r}"
            )
        if proc.stdout.strip():
            raise AssertionError(f"expected empty stdout (reason must go to stderr), got {proc.stdout!r}")
        reason = json.loads(proc.stderr).get("reason", "")
        if "canonical-repo" not in reason:
            raise AssertionError(f"block reason must name the resolved canonical root, got {reason!r}")
    return "orphaned worktree-shaped cwd nested in a real canonical is blocked, canonical root named (dev-env#749)"


def test_main_allows_ambient_mutating_command_from_live_sibling_directory_worktree() -> str:
    """dev-env#760's exact reported scenario: same acceptance as
    test_main_allows_ambient_mutating_command_from_live_worktree above, but the real,
    `git worktree add`-registered worktree lives at the SIBLING-DIRECTORY convention
    (`<repo>-worktrees/<name>`, a directory next to the canonical repo, not nested inside
    it) instead of `.claude/worktrees/<name>`. `git worktree add` has no opinion on where
    the worktree directory lives, so `_init_repo_with_live_worktree` works unchanged for
    either shape -- only the hook's own path-shape regex needed to learn the second
    convention. Before this fix, a command from here was misclassified as an ambient
    mutation against a canonical (non-worktree) root and blocked -- exactly the incident
    the issue reports (found while working dev-env#758 in a manually-created worktree at
    `dev-env-worktrees/fix-758-double-resolve`).
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        canonical = tmp / "canonical-repo"
        canonical.mkdir()
        worktree_path = tmp / "canonical-repo-worktrees" / "real-live-worktree"
        _init_repo_with_live_worktree(canonical, worktree_path)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git checkout -b some-branch"},
            "cwd": str(worktree_path),
        }
        proc = _run_hook(payload)
        if proc.returncode != 0:
            raise AssertionError(
                f"expected exit 0 (live sibling-directory worktree stays zero-friction), got {proc.returncode}. "
                f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
            )
    return "ambient mutating command from a REAL, registered live sibling-directory-convention worktree allowed (exit 0, dev-env#760)"


def test_main_failsopen_on_orphaned_sibling_directory_cwd_not_nested_in_any_repo() -> str:
    """dev-env#760 asymmetry, pinned so it isn't later mistaken for a regression:
    test_main_blocks_orphaned_worktree_shaped_cwd_nested_in_canonical (above) reproduces an
    orphan NESTED inside a real canonical repo's own tree, so git's upward walk resolves it
    TO the canonical root and the hook correctly blocks. An orphaned SIBLING-DIRECTORY-shaped
    directory (no `.git`) is, by construction, never nested inside any repo's tree -- there is
    nothing for git to walk up to -- so `git rev-parse --show-toplevel` fails outright and the
    hook's existing fail-open contract applies, same as any other unresolvable path. Both
    outcomes are correct under the hook's "block only a positively-identified canonical root"
    philosophy; this is not a gap introduced by this fix, just a shape where the nested
    convention's orphan-resolves-to-canonical mechanic structurally cannot occur.
    """
    with tempfile.TemporaryDirectory() as tmp:
        orphan = Path(tmp) / "canonical-repo-worktrees" / "orphan-name"
        orphan.mkdir(parents=True)  # no .git -- and not nested inside any repo either
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git checkout -b some-branch"},
            "cwd": str(orphan),
        }
        proc = _run_hook(payload)
        if proc.returncode != 0:
            raise AssertionError(
                f"expected exit 0 (fails open -- not nested inside any git repo to resolve up to), "
                f"got {proc.returncode}. stdout={proc.stdout!r} stderr={proc.stderr!r}"
            )
    return "orphaned sibling-directory-shaped cwd not nested in any repo fails open (exit 0, dev-env#760)"


def test_main_allows_ambient_mutating_command_from_nested_worktree_inside_sibling_directory_worktree() -> str:
    """dev-env#760 review finding: a `.claude/worktrees/<name>` (nested-convention) worktree
    created INSIDE a `<repo>-worktrees/<name>` (sibling-convention) worktree must resolve to
    ITS OWN root. A single combined-alternation regex with non-greedy `(.+?)` would let the
    sibling alternative match at the shallower (outer) position, mis-identifying
    `cwd_worktree_root` as the outer worktree -- which has a DIFFERENT git-resolved toplevel
    than cwd (since the inner directory is its own, separately-registered worktree) -- so the
    liveness check's signal 2 would fail and the ambient mutating command would be incorrectly
    blocked against a wrongly-resolved canonical root. `_worktree_root_from_cwd` tries the
    nested pattern against the whole string first, which correctly finds the (unique)
    `.claude/worktrees/` segment regardless of the sibling directory enclosing it.

    Uses TWO real, `git worktree add`-registered worktrees (outer sibling-convention, inner
    nested-convention nested inside it) rather than bogus `.git` files, since this scenario's
    whole point is that git's OWN toplevel resolution for the inner cwd differs from the
    outer worktree's path -- a bogus `.git` (git resolution failure, treated as live per the
    fail-open contract) would not exercise the actual signal-2 comparison this bug lives in.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        canonical = tmp / "canonical-repo"
        outer_worktree_path = tmp / "canonical-repo-worktrees" / "outer-worktree"
        _init_repo_with_live_worktree(canonical, outer_worktree_path)
        inner_worktree_path = outer_worktree_path / ".claude" / "worktrees" / "inner-worktree"
        subprocess.run(
            ["git", "-C", str(canonical), "worktree", "add", "-q", "-b", "inner-live-branch", str(inner_worktree_path)],
            check=True, capture_output=True,
        )
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git checkout -b some-branch"},
            "cwd": str(inner_worktree_path),
        }
        proc = _run_hook(payload)
        if proc.returncode != 0:
            raise AssertionError(
                f"expected exit 0 (nested worktree inside a sibling-directory worktree stays "
                f"zero-friction, root correctly resolved to the inner worktree), got "
                f"{proc.returncode}. stdout={proc.stdout!r} stderr={proc.stderr!r}"
            )
    return "ambient mutating command from a real nested worktree created inside a sibling-directory worktree allowed, root correctly resolved to the inner worktree (exit 0, dev-env#760)"


def test_main_blocks_mutating_command_from_independent_clone_at_worktree_shaped_path() -> str:
    """dev-env#774 gap (a), ambient side: a genuine, INDEPENDENT canonical checkout
    (a real `git init`/`git clone`, never a `git worktree add`) that happens to sit
    at a path shaped like `<repo>-worktrees/<name>` must still be BLOCKED like any
    other canonical checkout — it is its own distinct repository, exposed to the
    exact same dev-env#453 collision as any other, regardless of its path string.

    Before this fix, this scenario was silently exempted twice over: the cwd-facing
    `_is_live_worktree()` check already (correctly, per dev-env#760) rejects it as
    NOT live, since its `.git` is a real DIRECTORY, not a worktree's gitdir-pointer
    FILE — but `_blockable_ambient_root()`'s OWN, separate `_WORKTREE_RE.search(root)`
    shape check then wrongly re-exempted the very same resolved root anyway, purely
    because its path string matches the sibling-directory pattern.
    """
    with tempfile.TemporaryDirectory() as tmp:
        lookalike = Path(tmp) / "some-repo-worktrees" / "some-name"
        lookalike.mkdir(parents=True)
        _init_throwaway_repo(lookalike)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git checkout -b some-branch"},
            "cwd": str(lookalike),
        }
        proc = _run_hook(payload)
        if proc.returncode != 2:
            raise AssertionError(
                f"expected exit 2 (independent clone at a worktree-shaped path is "
                f"still its own canonical, blocked), got {proc.returncode}. "
                f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
            )
        reason = json.loads(proc.stderr).get("reason", "")
        if "some-repo-worktrees" not in reason:
            raise AssertionError(f"block reason must name the resolved (lookalike) canonical root, got {reason!r}")
    return "independent canonical clone at a worktree-shaped path is still blocked, ambient side (exit 2, dev-env#774 gap (a))"


def test_main_blocks_redirect_into_independent_clone_at_worktree_shaped_path() -> str:
    """dev-env#774 gap (a), redirect side: mirrors the ambient-side proof above
    through `_blockable_redirect_root()`'s own, previously-identical
    `_WORKTREE_RE.search(root)` shape check — a `git -C <path>` redirect targeting
    a genuine independent clone at a worktree-shaped path must still be BLOCKED.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        cwd_repo = tmp / "canonical-cwd"
        cwd_repo.mkdir()
        _init_throwaway_repo(cwd_repo)
        lookalike = tmp / "some-repo-worktrees" / "some-name"
        lookalike.mkdir(parents=True)
        _init_throwaway_repo(lookalike)
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": f"git -C {lookalike.as_posix()} checkout -b x"},
            "cwd": str(cwd_repo),
        }
        proc = _run_hook(payload)
        if proc.returncode != 2:
            raise AssertionError(
                f"expected exit 2 (redirect into an independent clone at a "
                f"worktree-shaped path must still be blocked), got {proc.returncode}. "
                f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
            )
    return "git -C <independent clone at worktree-shaped path> still blocked, redirect side (exit 2, dev-env#774 gap (a))"


def test_main_wiring_shares_one_toplevel_resolution_for_cwd() -> str:
    """dev-env#758 review follow-up: `test_memoized_toplevel_dedupes_across_callers` above proves
    `_memoized_toplevel()` itself memoizes correctly, but nothing else in this suite proves `main()`
    actually wires the SAME `toplevel_cache` instance into both `_is_live_worktree()`'s liveness check
    and the ambient branch's own cwd resolution -- a future edit that silently reintroduced a second,
    unshared `toplevel_cache = {}` would regress the dedup this PR adds, and no other test here would
    catch it (the e2e suite has no fixture for "cwd worktree-shaped, `.git` present, resolves elsewhere"
    -- that scenario is hard to construct with real git plumbing, per this PR's own body).

    Constructs that exact narrow sub-case directly: a worktree-shaped cwd with a `.git` entry present
    (signal 1 passes) whose resolved toplevel (mocked) differs from the worktree root (signal 2 fails,
    not live) -- forcing BOTH the liveness check and the ambient branch to need cwd's toplevel for the
    same single-segment command. Runs `main()` IN-PROCESS (unlike every other e2e test in this file,
    which uses the subprocess-based `_run_hook()` helper) specifically so `_resolve_git_toplevel` can be
    monkeypatched with a call-counter -- subprocess isolation would make counting impossible.
    """
    import io

    with tempfile.TemporaryDirectory() as tmp:
        worktree_root = Path(tmp) / "some-parent" / ".claude" / "worktrees" / "some-name"
        worktree_root.mkdir(parents=True)
        (worktree_root / ".git").write_text("gitdir: nowhere\n", encoding="utf-8")

        calls = {"n": 0}
        canonical_looking_root = str(Path(tmp) / "canonical-elsewhere")

        def _counting_resolve(_path):
            calls["n"] += 1
            return canonical_looking_root

        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git checkout -b some-branch"},
            "cwd": str(worktree_root),
        }

        original_resolve = cmg._resolve_git_toplevel
        original_stdin = cmg.sys.stdin
        original_stderr = cmg.sys.stderr
        exit_code = None
        try:
            cmg._resolve_git_toplevel = _counting_resolve
            cmg.sys.stdin = io.StringIO(json.dumps(payload))
            cmg.sys.stderr = io.StringIO()
            try:
                cmg.main()
            except SystemExit as e:
                exit_code = e.code
        finally:
            cmg._resolve_git_toplevel = original_resolve
            cmg.sys.stdin = original_stdin
            cmg.sys.stderr = original_stderr

    if exit_code != 2:
        raise AssertionError(
            f"expected exit 2 (cwd resolves to a non-worktree-shaped root, blocked), got {exit_code!r}"
        )
    if calls["n"] != 1:
        raise AssertionError(
            f"expected main() to resolve cwd's toplevel exactly once across the liveness check AND "
            f"the ambient branch, got {calls['n']} calls"
        )
    return "main() shares one toplevel resolution for cwd between _is_live_worktree() and the ambient branch (dev-env#758)"


def main_e2e() -> list:
    return [
        ("main() blocks mutating command from canonical root", test_main_blocks_mutating_command_from_canonical_root),
        ("a blocked commit says how to carry edits over (dev-env#1538)", test_blocked_commit_says_how_to_carry_edits_over),
        ("main() allows a commit in a cloud session's plain clone (dev-env#1545)", test_main_allows_commit_in_cloud_session),
        ("_branch_hint names only a branch the command creates (dev-env#1505)", test_branch_hint_names_only_a_branch_the_command_creates),
        ("main() allows read-only command from canonical root", test_main_allows_readonly_command_from_canonical_root),
        ("main() allows quoted fake-verb git log (dev-env#511)", test_main_allows_quoted_fake_verb_git_log_from_canonical_root),
        ("main() blocks commit with heredoc message (dev-env#511 follow-up)", test_main_blocks_commit_with_heredoc_message_from_canonical_root),
        ("main() blocks gh pr merge --delete-branch/-d from canonical root (dev-env#558)", test_main_blocks_gh_pr_merge_delete_branch_from_canonical_root),
        ("main() allows bare gh pr merge from canonical root (dev-env#558)", test_main_allows_bare_gh_pr_merge_from_canonical_root),
        ("main() allows gh pr merge --delete-branch from worktree cwd (dev-env#558)", test_main_allows_gh_pr_merge_delete_branch_from_worktree_cwd),
        ("main() override token bypasses gh pr merge -d block (dev-env#558)", test_main_gh_pr_merge_delete_branch_override_bypasses),
        ("main() allows pull --ff-only, blocks bare pull", test_main_allows_pull_ff_only_blocks_bare_pull),
        ("main() allows any command from worktree cwd", test_main_allows_any_command_from_worktree_cwd),
        ("main() override token bypasses block", test_main_override_token_bypasses_block),
        ("main() blocks -C into canonical from worktree cwd (dev-env#576)", test_main_blocks_redirect_into_canonical_from_worktree_cwd),
        ("main() allows -C into journal carve-out from worktree cwd (dev-env#576)", test_main_allows_redirect_into_journal_carveout_from_worktree_cwd),
        ("main() blocks -C into same-basename repo outside carve-out path (dev-env#576/PR#584)", test_main_blocks_redirect_into_samename_repo_outside_carveout_path),
        ("main() allows -C into worktree target (dev-env#576)", test_main_allows_redirect_into_worktree_target),
        ("main() blocks -C into other canonical from canonical cwd (dev-env#576)", test_main_blocks_redirect_into_other_canonical_from_canonical_cwd),
        ("main() blocks --work-tree into canonical (dev-env#576)", test_main_blocks_work_tree_redirect_into_canonical),
        ("main() override bypasses redirect block (dev-env#576)", test_main_override_bypasses_redirect_block),
        ("main() blocks quoted space-bearing redirect target (dev-env#576/PR#584)", test_main_blocks_quoted_space_bearing_redirect_target),
        ("main() blocks relative redirect resolved against command cwd (dev-env#576/PR#584)", test_main_blocks_relative_redirect_resolved_against_command_cwd),
        ("main() allows ambient mutating command from a real live worktree (dev-env#749)", test_main_allows_ambient_mutating_command_from_live_worktree),
        ("main() blocks orphaned worktree-shaped cwd nested in canonical (dev-env#749)", test_main_blocks_orphaned_worktree_shaped_cwd_nested_in_canonical),
        ("main() allows ambient mutating command from a real live sibling-directory worktree (dev-env#760)", test_main_allows_ambient_mutating_command_from_live_sibling_directory_worktree),
        ("main() fails open on orphaned sibling-directory cwd not nested in any repo (dev-env#760)", test_main_failsopen_on_orphaned_sibling_directory_cwd_not_nested_in_any_repo),
        ("main() allows ambient mutating command from nested worktree inside a sibling-directory worktree (dev-env#760 review finding)", test_main_allows_ambient_mutating_command_from_nested_worktree_inside_sibling_directory_worktree),
        ("main() blocks mutating command from an independent clone at a worktree-shaped path, ambient side (dev-env#774 gap (a))", test_main_blocks_mutating_command_from_independent_clone_at_worktree_shaped_path),
        ("main() blocks redirect into an independent clone at a worktree-shaped path, redirect side (dev-env#774 gap (a))", test_main_blocks_redirect_into_independent_clone_at_worktree_shaped_path),
        ("main() shares one toplevel resolution for cwd, in-process (dev-env#758)", test_main_wiring_shares_one_toplevel_resolution_for_cwd),
        ("main() fails open on non-git cwd", test_main_failsopen_on_nongit_cwd),
        ("main() fails open on malformed JSON", test_main_failsopen_on_malformed_json),
        ("main() fails open on non-dict JSON", test_main_failsopen_on_nondict_json),
        ("main() fails open on missing cwd", test_main_failsopen_on_missing_cwd),
        ("main() fails open on empty cwd", test_main_failsopen_on_empty_cwd),
        ("main() no-ops on non-Bash tool", test_main_noop_on_non_bash_tool),
        ("main() blocks mutating command via tool_name=PowerShell (dev-env#620)", test_main_blocks_mutating_command_via_powershell_tool_name),
        ("main() blocks mutating segment before a later brace-wrapped cd (dev-env#762 review)", test_main_blocks_mutating_segment_before_a_later_brace_wrapped_cd),
        ("main() no-ops on empty stdin", test_main_empty_stdin_noop),
    ]


def _run_case(case) -> "tuple[bool, list]":
    name, fn = case
    try:
        detail = fn()
        return True, [f"PASS: {name}", f"      {detail}"]
    except AssertionError as e:
        return False, [f"FAIL: {name}"] + [f"      {line}" for line in str(e).splitlines()]
    except Exception as e:  # noqa: BLE001
        return False, [f"ERROR: {name}: {type(e).__name__}: {e}"]


# Cases that swap module-wide state (cmg.subprocess.run is the real subprocess.run, and
# cmg.sys.stderr the real sys.stderr), so they must not overlap a running case.
_SERIAL_E2E = {test_main_wiring_shares_one_toplevel_resolution_for_cwd}


def main() -> int:
    """Unit cases run one at a time. The end-to-end cases each launch the hook and git
    in their own temp dir, and on a loaded machine each launch waits seconds, so they
    run on a thread pool and report in list order (dev-env#1616, as dev-env#1269 did)."""
    unit = main_unit()
    e2e = [c for c in main_e2e() if c[1] not in _SERIAL_E2E]
    serial = [c for c in main_e2e() if c[1] in _SERIAL_E2E]
    tests = unit + e2e + serial
    results = [_run_case(c) for c in unit]
    _template("plain"), _template("committed")  # built once, before the pool shares them
    with ThreadPoolExecutor(_WORKERS) as pool:
        results += list(pool.map(_run_case, e2e))
    results += [_run_case(c) for c in serial]
    failed = 0
    for ok, lines in results:
        failed += not ok
        print("\n".join(lines))
    print()
    print(f"Tests: {len(tests) - failed} passed, 0 skipped, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
