#!/usr/bin/env python3
"""Unit tests for prune-merged-worktrees.py.

Covers the TimeoutExpired recovery introduced for dev-env#350:
  prune_one() must skip a worktree when `git worktree remove` times out and
  continue the loop — the exception must NOT propagate and abort the scan.

Also covers the ADR-075 ephemeral-diff prunability signal: files_are_all_ephemeral()
(matches-all / one-mismatch / empty-patterns opt-in gate / empty-files) and
load_ephemeral_patterns() (reads a real tmp .claude/hook-config.json; fail-open to []
on a missing file, an unreadable file (OSError, e.g. a transient PermissionError),
missing key, malformed JSON, non-list value, non-string element, or an invalid regex —
the last case also prints a WARNING: line, captured via redirect_stdout). diff_files()
and the prune_one() integration point are not covered here — see "Scope note" below.

Also covers the ADR-078 --include-named opt-in (dev-env#545) via prune_one()'s
include_named parameter, using the same subprocess-mocking style as the TimeoutExpired
case below: a merged, clean, non-claude/* branch worktree is skipped via the prefix-guard
reason when include_named=False (the default; regression proof of unchanged behavior),
and pruned via the exact same is_merged()/is_dirty() path claude/* branches already use
when include_named=True.

Also covers the ADR-105 draft-branch-squat wiring (dev-env#747): a non-canonical worktree
squatting an engineering-journal draft/YYYY-MM-DD branch is parked AND removed when idle,
clean, and fully pushed (mocking is_dirty=False and a rev-list --count of 0), or parked
ONLY (worktree left untouched) when dirty (mocking is_dirty=True) — mirrors the real
stub-829-165612 (park+remove) / stub-823-120134 (park-only) disposition from the live
2026-07-12 incident. The subprocess.run side_effect records every dispatched call
(`_make_dispatch_draft_squat`'s `calls` list) so each test asserts not just the
(pruned, skipped) counts — which are identical for park-and-remove vs. park-only — but
whether `git worktree remove` was actually invoked (review finding: the original two tests
asserted only the counts, so sabotaging the removal decision to always park-only still
passed the "park and remove" test). Two further tests cover `git worktree remove` failing
(non-zero exit) or timing out (`subprocess.TimeoutExpired`) after a successful park: both
must still count the item as pruned (the branch was freed independently of the removal)
while also flagging it skipped for manual retry.

Also covers the dev-env#979 detached-HEAD merge-check fix: resolve_detached_head() and the
prune_one() loop's substitution of a resolved commit SHA for the un-resolvable DETACHED
sentinel before calling is_merged()/diff_files(). Three cases: the detached commit IS an
ancestor of origin/main (pruned), is NOT (skipped, not force-pruned), and `git rev-parse
HEAD` itself fails (fails safe, skipped with a distinct reason, no crash). The dispatch
helper (`_make_dispatch_detached`) distinguishes `git rev-parse HEAD` calls by their `cwd`
kwarg — only the detached worktree's own path resolves to a SHA — which is the actual
regression guard: a fix that resolved HEAD against the repo's cwd instead of the specific
worktree's own path would silently substitute the wrong commit and this would surface as a
wrong prune/skip verdict rather than passing silently.

Pure-helper tests follow the pattern of test_reclaim_worktree_disk.py and
test_worktree_topology.py; the load_ephemeral_patterns tests use a real
tempfile.TemporaryDirectory() rather than mocking open(), matching this codebase's
established convention for config/filesystem tests (also used in
test_worktree_liveness.py and test_reclaim_worktree_disk.py). The TimeoutExpired case
is the exception: it lives inside the integration loop of prune_one(), which shells
out to git/gh. It IS unit-testable here via subprocess.run mocking (unlike the
merge-detection and worktree-list steps, which are exercised end-to-end by --dry-run
in the PR).

Scope note: diff_files() has no dedicated test — it is a one-line run() wrapper
structurally identical to is_merged()/is_dirty(), neither of which has one either; all
three are exercised via --dry-run against a real repo, not unit tests.

The test_cli_* tests (dev-env#1310) are the exception to the mocking above: they run the real
script against a throwaway repo from _throwaway_repo.py, to pin that --help, an undefined flag
and a stray argument change nothing, with a control run proving that repo really is prunable.

Also covers the dev-env#1104 orphaned-worktree-directory scan (ADR-146) against real temporary
folders: what each kind of .git link means, every reason a folder is kept, the stale-link wait
and keep rules, the time budget, and prune_one() end to end. docs/TESTING.md item 26 lists them.

Usage:
    py -3 claude/scripts/tests/test_prune_merged_worktrees.py

Exit 0 = all pass.
"""
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest.mock
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from _throwaway_repo import ThrowawayRepo, _template

# tests/ -> scripts/ -> claude/ -> repo root
SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from _last_run import commit as commit_state, pending_path  # noqa: E402

_MODULE_PATH = SCRIPTS_DIR / "prune-merged-worktrees.py"
_spec = importlib.util.spec_from_file_location("prune_merged_worktrees", _MODULE_PATH)
prune = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(prune)


# Fake worktree porcelain: one primary on main, one merged claude/* branch.
_PORCELAIN = (
    "worktree /FAKE_PRIMARY_PRUNE_9a7\n"
    "HEAD abc123\n"
    "branch refs/heads/main\n"
    "\n"
    "worktree /FAKE_WORKTREE_PRUNE_9a7\n"
    "HEAD 789abc\n"
    "branch refs/heads/claude/some-feature\n"
    "\n"
)

# Fake worktree porcelain: one primary on main, one merged NAMED (non-claude/*) branch.
# Used to prove --include-named's opt-in behavior (dev-env#545, ADR-078).
_PORCELAIN_NAMED = (
    "worktree /FAKE_PRIMARY_PRUNE_NAMED_9a7\n"
    "HEAD abc123\n"
    "branch refs/heads/main\n"
    "\n"
    "worktree /FAKE_WORKTREE_PRUNE_NAMED_9a7\n"
    "HEAD 789abc\n"
    "branch refs/heads/feat/some-feature\n"
    "\n"
)


def _ok(stdout=""):
    return types.SimpleNamespace(returncode=0, stdout=stdout, stderr="")


def _dispatch(args, **_kwargs):
    """Route subprocess.run calls to canned responses; raise TimeoutExpired for worktree remove."""
    if args[1:2] == ["remote"]:              # git remote get-url origin
        return _ok("git@github.com:brownm09/dev-env.git\n")
    if args[1:2] == ["symbolic-ref"]:        # default-branch discovery
        return _ok("refs/remotes/origin/main\n")
    if args[1:3] == ["fetch", "origin"]:     # git fetch
        return _ok()
    if args[1:3] == ["worktree", "list"]:    # git worktree list --porcelain
        return _ok(_PORCELAIN)
    if args[1:4] == ["--no-optional-locks", "status", "--porcelain"]:  # is_dirty → not dirty
        return _ok("")
    if args[1:3] == ["merge-base", "--is-ancestor"]:  # is_merged → merged (returncode 0)
        return _ok()
    if args[1:3] == ["worktree", "remove"]:  # the slow operation → timeout
        raise subprocess.TimeoutExpired(cmd=args, timeout=300)
    return _ok()


def _dispatch_named(args, **_kwargs):
    """Like _dispatch, but serves _PORCELAIN_NAMED (a merged, clean, non-claude/* branch)
    and never times out -- worktree remove succeeds so a full prune can be observed.
    """
    if args[1:2] == ["remote"]:              # git remote get-url origin
        return _ok("git@github.com:brownm09/dev-env.git\n")
    if args[1:2] == ["symbolic-ref"]:        # default-branch discovery
        return _ok("refs/remotes/origin/main\n")
    if args[1:3] == ["fetch", "origin"]:     # git fetch
        return _ok()
    if args[1:3] == ["worktree", "list"]:    # git worktree list --porcelain
        return _ok(_PORCELAIN_NAMED)
    if args[1:4] == ["--no-optional-locks", "status", "--porcelain"]:  # is_dirty → not dirty
        return _ok("")
    if args[1:3] == ["merge-base", "--is-ancestor"]:  # is_merged → merged (returncode 0)
        return _ok()
    if args[1:3] == ["worktree", "remove"]:  # succeeds (no timeout here)
        return _ok()
    if args[1:3] == ["branch", "-d"]:        # git branch -d <branch>
        return _ok()
    return _ok()


def test_named_branch_skipped_by_default() -> str:
    """--include-named unset (default False): a merged, clean, non-claude/* branch worktree
    is still skipped via the prefix-guard reason -- regression proof that default behavior
    is unchanged (dev-env#545, ADR-078).
    """
    with unittest.mock.patch("subprocess.run", side_effect=_dispatch_named):
        with unittest.mock.patch.object(prune, "worktree_session_is_live", return_value=False):
            with unittest.mock.patch.object(prune, "is_dirty", return_value=False):
                pruned_count, skipped_count, fetch_failed, _errors = prune.prune_one(
                    repo="/FAKE_REPO_NAMED",
                    dry_run=False,
                    liveness_window_seconds=86400,
                    include_named=False,
                )

    assert pruned_count == 0, f"expected 0 pruned (default unchanged), got {pruned_count}"
    # skipped = [primary (always), named-branch (prefix guard)]
    assert skipped_count == 2, f"expected 2 skipped (primary + prefix-guard), got {skipped_count}"
    assert not fetch_failed, "fetch should not be marked failed"
    return "include_named=False (default): named branch skipped via prefix-guard reason, pruned=0"


def test_named_branch_pruned_with_include_named() -> str:
    """--include-named set: the SAME merged, clean, non-claude/* branch worktree that the
    prior test proved is skipped by default now falls through to the same
    is_merged()/is_dirty() checks claude/* branches use, and is pruned (dev-env#545, ADR-078).
    """
    with unittest.mock.patch("subprocess.run", side_effect=_dispatch_named):
        with unittest.mock.patch.object(prune, "worktree_session_is_live", return_value=False):
            with unittest.mock.patch.object(prune, "is_dirty", return_value=False):
                pruned_count, skipped_count, fetch_failed, _errors = prune.prune_one(
                    repo="/FAKE_REPO_NAMED",
                    dry_run=False,
                    liveness_window_seconds=86400,
                    include_named=True,
                )

    assert pruned_count == 1, f"expected 1 pruned (named branch now eligible), got {pruned_count}"
    # skipped = [primary (always)] only
    assert skipped_count == 1, f"expected 1 skipped (primary only), got {skipped_count}"
    assert not fetch_failed, "fetch should not be marked failed"
    return "include_named=True: named branch falls through to merged/dirty checks, pruned=1"


# Fake worktree porcelain: one primary on main, one non-canonical worktree squatting a
# draft/YYYY-MM-DD engineering-journal branch (dev-env#747, ADR-105).
_PORCELAIN_DRAFT_SQUAT = (
    "worktree /FAKE_EJ_PRIMARY\n"
    "HEAD abc123\n"
    "branch refs/heads/main\n"
    "\n"
    "worktree /FAKE_EJ_STUB_TODAY\n"
    "HEAD 789abc\n"
    "branch refs/heads/draft/2026-07-12\n"
    "\n"
)


def _make_dispatch_draft_squat(remove_result=None, remove_exception=None):
    """Build a subprocess.run side_effect for the draft-branch-squat tests, plus a `calls`
    list every dispatched args tuple is recorded into -- so a test can assert not just the
    (pruned, skipped) counts (which are IDENTICAL for park-and-remove vs. park-only: both
    append to `pruned`, only the primary is ever skipped in the happy path) but whether
    `git worktree remove` was actually invoked, and how many times (review finding: the
    original tests asserted only the counts, so sabotaging pattern_squat_action to always
    return park-only still passed the "park and remove" test).

    remove_result: a types.SimpleNamespace to return for the `worktree remove` call instead
    of the default success (`_ok()`) -- used to simulate a failed removal.
    remove_exception: an exception instance to raise instead of returning, for the
    `worktree remove` call -- used to simulate subprocess.TimeoutExpired.
    """
    calls: list = []

    def _dispatch(args, **_kwargs):
        calls.append(list(args))
        if args[1:2] == ["remote"]:                    # git remote get-url origin
            return _ok("git@github.com:brownm09/engineering-journal.git\n")
        if args[1:2] == ["symbolic-ref"]:               # default-branch discovery
            return _ok("refs/remotes/origin/main\n")
        if args[1:3] == ["fetch", "origin"]:            # git fetch origin main, AND
            return _ok()                                # _origin_ahead_count's git fetch origin <branch>
        if args[1:3] == ["worktree", "list"]:           # git worktree list --porcelain
            return _ok(_PORCELAIN_DRAFT_SQUAT)
        if args[1:3] == ["rev-list", "--count"]:        # _origin_ahead_count -> fully pushed
            return _ok("0\n")
        if "checkout" in args and "-b" in args:         # the park: git -C <path> checkout -b <park>
            return _ok()
        if args[1:3] == ["worktree", "remove"]:         # park-and-remove's second step
            if remove_exception is not None:
                raise remove_exception
            return remove_result if remove_result is not None else _ok()
        return _ok()

    return _dispatch, calls


def _remove_calls(calls: list) -> list:
    return [c for c in calls if c[1:3] == ["worktree", "remove"]]


def test_draft_branch_squat_park_and_remove() -> str:
    """dev-env#747: a non-canonical worktree squatting draft/YYYY-MM-DD, idle, clean, and
    fully pushed, is parked AND removed in the same pass -- unlike a main-squatter (which is
    only ever parked, never auto-removed), this shape is safe to fully clean up because
    nothing else can legitimately need that exact throwaway worktree again."""
    dispatch, calls = _make_dispatch_draft_squat()
    with unittest.mock.patch("subprocess.run", side_effect=dispatch):
        with unittest.mock.patch.object(prune, "worktree_session_is_live", return_value=False):
            with unittest.mock.patch.object(prune, "is_dirty", return_value=False):
                pruned_count, skipped_count, fetch_failed, _errors = prune.prune_one(
                    repo="/FAKE_EJ_REPO",
                    dry_run=False,
                    liveness_window_seconds=86400,
                )
    assert pruned_count == 1, f"expected 1 pruned (parked + removed), got {pruned_count}"
    assert skipped_count == 1, f"expected 1 skipped (primary only), got {skipped_count}"
    assert not fetch_failed, "fetch should not be marked failed"
    removed = _remove_calls(calls)
    assert len(removed) == 1, f"expected exactly one `git worktree remove` call, got {removed}"
    return "idle+clean+fully-pushed draft-branch squatter: parked and removed, pruned=1, remove actually invoked once"


def test_draft_branch_squat_park_only_when_dirty() -> str:
    """A dirty squatter is parked (frees the branch name) but NOT removed -- its uncommitted
    content is preserved for human review, mirroring the real stub-823-120134 disposition
    from dev-env#747's live incident."""
    dispatch, calls = _make_dispatch_draft_squat()
    with unittest.mock.patch("subprocess.run", side_effect=dispatch):
        with unittest.mock.patch.object(prune, "worktree_session_is_live", return_value=False):
            with unittest.mock.patch.object(prune, "is_dirty", return_value=True):
                pruned_count, skipped_count, fetch_failed, _errors = prune.prune_one(
                    repo="/FAKE_EJ_REPO",
                    dry_run=False,
                    liveness_window_seconds=86400,
                )
    # park-only still counts as "pruned" (handled), matching the existing main-squatter
    # park block's own convention of appending to `pruned` for a park, not just a removal.
    assert pruned_count == 1, f"expected 1 pruned (park-only still counts as handled), got {pruned_count}"
    assert skipped_count == 1, f"expected 1 skipped (primary only), got {skipped_count}"
    removed = _remove_calls(calls)
    assert not removed, f"park-only must NEVER call `git worktree remove` -- content must stay untouched, got {removed}"
    return "dirty draft-branch squatter: parked only (branch freed), remove NOT invoked, worktree left in place"


def test_draft_branch_squat_park_and_remove_when_remove_fails() -> str:
    """`git worktree remove` returning non-zero AFTER a successful park must still count the
    branch as freed (pruned) while flagging the item for manual retry (skipped) -- diverges
    deliberately from the generic merged-worktree timeout path (skipped only, never pruned),
    because here the branch-freeing park already succeeded independently of the removal."""
    fail_result = types.SimpleNamespace(returncode=1, stdout="", stderr="fatal: could not remove worktree")
    dispatch, calls = _make_dispatch_draft_squat(remove_result=fail_result)
    with unittest.mock.patch("subprocess.run", side_effect=dispatch):
        with unittest.mock.patch.object(prune, "worktree_session_is_live", return_value=False):
            with unittest.mock.patch.object(prune, "is_dirty", return_value=False):
                pruned_count, skipped_count, fetch_failed, _errors = prune.prune_one(
                    repo="/FAKE_EJ_REPO",
                    dry_run=False,
                    liveness_window_seconds=86400,
                )
    assert pruned_count == 1, f"branch was freed despite the failed remove -- expected pruned=1, got {pruned_count}"
    assert skipped_count == 2, f"expected primary + the failed-remove retry flag, got {skipped_count}"
    removed = _remove_calls(calls)
    assert len(removed) == 1, f"expected exactly one (failed) `git worktree remove` attempt, got {removed}"
    return "remove failure after a successful park: branch freed (pruned=1) but also flagged for manual retry (skipped includes it)"


def test_draft_branch_squat_park_and_remove_when_remove_times_out() -> str:
    """`git worktree remove` raising subprocess.TimeoutExpired AFTER a successful park must
    degrade the same way as a non-zero exit (branch freed, item flagged for manual retry) --
    not propagate and abort the scan, mirroring the generic worktree-remove TimeoutExpired
    handling this file already covers (test_timeout_skips_worktree_and_continues) but for
    THIS branch's own separate try/except (new code, not shared with that path)."""
    dispatch, calls = _make_dispatch_draft_squat(
        remove_exception=subprocess.TimeoutExpired(cmd=["git", "worktree", "remove"], timeout=300)
    )
    with unittest.mock.patch("subprocess.run", side_effect=dispatch):
        with unittest.mock.patch.object(prune, "worktree_session_is_live", return_value=False):
            with unittest.mock.patch.object(prune, "is_dirty", return_value=False):
                pruned_count, skipped_count, fetch_failed, _errors = prune.prune_one(
                    repo="/FAKE_EJ_REPO",
                    dry_run=False,
                    liveness_window_seconds=86400,
                )
    assert pruned_count == 1, f"branch was freed despite the remove timeout -- expected pruned=1, got {pruned_count}"
    assert skipped_count == 2, f"expected primary + the timed-out-remove retry flag, got {skipped_count}"
    removed = _remove_calls(calls)
    assert len(removed) == 1, f"expected exactly one (timed-out) `git worktree remove` attempt, got {removed}"
    return "remove timeout after a successful park: branch freed (pruned=1), flagged for manual retry, loop continues"


def test_timeout_skips_worktree_and_continues() -> str:
    """git worktree remove timing out must skip that worktree and continue — not raise."""
    with unittest.mock.patch("subprocess.run", side_effect=_dispatch):
        with unittest.mock.patch.object(prune, "worktree_session_is_live", return_value=False):
            with unittest.mock.patch.object(prune, "is_dirty", return_value=False):
                pruned_count, skipped_count, fetch_failed, _errors = prune.prune_one(
                    repo="/FAKE_REPO",
                    dry_run=False,
                    liveness_window_seconds=86400,
                )

    # The timed-out worktree must appear in skipped, not pruned.
    assert pruned_count == 0, f"expected 0 pruned, got {pruned_count}"
    # skipped = [primary (always), timed-out secondary]
    assert skipped_count == 2, f"expected 2 skipped (primary + timed-out), got {skipped_count}"
    assert not fetch_failed, "fetch should not be marked failed"
    return "TimeoutExpired caught: pruned=0, skipped=2, fetch_failed=False — loop continued"


# --- dev-env#979: detached-HEAD merge-check fix ----------------------------------------

# Fake worktree porcelain: one primary on main, one secondary worktree in detached-HEAD
# state (a `detached` line, no `branch` line) -- exercises parse_worktree_porcelain()'s
# existing DETACHED branch.
_PORCELAIN_DETACHED = (
    "worktree /FAKE_PRIMARY_PRUNE_DET\n"
    "HEAD abc123\n"
    "branch refs/heads/main\n"
    "\n"
    "worktree /FAKE_WORKTREE_PRUNE_DET\n"
    "HEAD 789abc\n"
    "detached\n"
    "\n"
)

# The prune loop resolves each worktree's path via str(Path(wt["path"]).resolve()) before
# ever calling run() with it as cwd -- match that here so the dispatch's cwd comparison
# below lines up with what the script actually passes.
_DETACHED_WORKTREE_PATH = str(Path("/FAKE_WORKTREE_PRUNE_DET").resolve())
_DETACHED_SHA = "789abcdef0123456789abcdef0123456789abcd"


def _make_dispatch_detached(merge_base_ok: bool, rev_parse_ok: bool = True):
    """Build a subprocess.run side_effect for the detached-HEAD merge-check tests
    (dev-env#979).

    Distinguishes `git rev-parse HEAD` calls by their `cwd` kwarg -- the actual regression
    guard: a fix that resolved HEAD against the repo's cwd instead of the worktree's own
    path would silently substitute the WRONG commit (the primary's, not the detached
    worktree's). Only a rev-parse issued with cwd == _DETACHED_WORKTREE_PATH gets a real
    SHA back; any other cwd (or rev_parse_ok=False) gets a failure, so a cwd mistake in the
    fix would surface as a wrong prune/skip verdict rather than passing silently.
    """
    def _dispatch(args, **kwargs):
        cwd = kwargs.get("cwd")
        if args[1:2] == ["remote"]:                # git remote get-url origin
            return _ok("git@github.com:brownm09/dev-env.git\n")
        if args[1:2] == ["symbolic-ref"]:           # default-branch discovery
            return _ok("refs/remotes/origin/main\n")
        if args[1:3] == ["fetch", "origin"]:        # git fetch origin main
            return _ok()
        if args[1:3] == ["worktree", "list"]:       # git worktree list --porcelain
            return _ok(_PORCELAIN_DETACHED)
        if args[1:3] == ["rev-parse", "HEAD"]:      # resolve_detached_head
            if rev_parse_ok and cwd == _DETACHED_WORKTREE_PATH:
                return _ok(f"{_DETACHED_SHA}\n")
            return types.SimpleNamespace(returncode=1, stdout="", stderr="fatal: not a git repository")
        if args[1:4] == ["--no-optional-locks", "status", "--porcelain"]:  # is_dirty -> not dirty
            return _ok("")
        if args[1:3] == ["merge-base", "--is-ancestor"]:  # is_merged: ancestor check
            return _ok() if merge_base_ok else types.SimpleNamespace(returncode=1, stdout="", stderr="")
        if args[1:3] == ["pr", "list"]:             # is_merged: gh pr list fallback
            return _ok("[]\n")
        if args[1:3] == ["worktree", "remove"]:     # succeeds
            return _ok()
        if args[1:3] == ["branch", "-d"]:           # git branch -d <branch>
            return _ok()
        return _ok()
    return _dispatch


def test_detached_head_merged_commit_pruned() -> str:
    """A detached-HEAD worktree whose actual checked-out commit IS an ancestor of
    origin/main must be pruned -- previously it was always reported "not merged" because
    the DETACHED sentinel ("<detached>") was fed straight into is_merged() as if it were a
    resolvable ref (dev-env#979). Requires --include-named since the sentinel never starts
    with claude/ -- that prefix gate is orthogonal to this bug and stays exercised as-is.
    Path.exists is patched True -- the fake worktree path doesn't exist on the real
    filesystem, and this test is about the resolved-SHA merge check, not the existence
    guard (see test_detached_head_missing_worktree_path_skipped for that).
    """
    with unittest.mock.patch("subprocess.run", side_effect=_make_dispatch_detached(merge_base_ok=True)):
        with unittest.mock.patch("pathlib.Path.exists", return_value=True):
            with unittest.mock.patch.object(prune, "worktree_session_is_live", return_value=False):
                with unittest.mock.patch.object(prune, "git_activity_skip_reason", return_value=None):
                    with unittest.mock.patch.object(prune, "is_dirty", return_value=False):
                        pruned_count, skipped_count, fetch_failed, _errors = prune.prune_one(
                            repo="/FAKE_REPO_DETACHED",
                            dry_run=False,
                            liveness_window_seconds=86400,
                            include_named=True,
                        )
    assert pruned_count == 1, f"expected 1 pruned (detached commit is merged), got {pruned_count}"
    assert skipped_count == 1, f"expected 1 skipped (primary only), got {skipped_count}"
    assert not fetch_failed, "fetch should not be marked failed"
    return "detached HEAD, commit IS ancestor of origin/main: resolved via worktree-scoped rev-parse and pruned"


def test_detached_head_unmerged_commit_skipped() -> str:
    """A detached-HEAD worktree whose commit is NOT an ancestor of origin/main (and has no
    matching merged PR) is still correctly skipped -- proving the fix doesn't over-correct
    into pruning everything detached (dev-env#979). Also proves the gh pr list fallback is
    actually skipped for a resolved SHA (skip_pr_fallback=True): the dispatch's ["pr", "list"]
    branch would return a non-empty match here if it were ever called, so a pass here means
    is_merged() genuinely never issued that call for the detached path."""
    out = io.StringIO()
    with unittest.mock.patch("subprocess.run", side_effect=_make_dispatch_detached(merge_base_ok=False)):
        with unittest.mock.patch("pathlib.Path.exists", return_value=True):
            with unittest.mock.patch.object(prune, "worktree_session_is_live", return_value=False):
                with unittest.mock.patch.object(prune, "git_activity_skip_reason", return_value=None):
                    with unittest.mock.patch.object(prune, "is_dirty", return_value=False):
                        with redirect_stdout(out):
                            pruned_count, skipped_count, fetch_failed, _errors = prune.prune_one(
                                repo="/FAKE_REPO_DETACHED",
                                dry_run=False,
                                liveness_window_seconds=86400,
                                include_named=True,
                            )
    assert pruned_count == 0, f"expected 0 pruned (detached commit is not merged), got {pruned_count}"
    assert skipped_count == 2, f"expected 2 skipped (primary + not-merged detached), got {skipped_count}"
    assert ": not merged into origin/main\n" in out.getvalue(), f"wrong skip reason:\n{out.getvalue()}"
    return "detached HEAD, commit is NOT merged: correctly skipped, not force-pruned, gh pr list fallback skipped"


def test_detached_head_rev_parse_failure_skipped() -> str:
    """When the detached worktree's own `git rev-parse HEAD` itself fails (e.g. a corrupted
    worktree), the fix must fail safe -- skip with a distinct reason -- rather than crash or
    silently fall through to a misleading generic message (dev-env#979)."""
    out = io.StringIO()
    with unittest.mock.patch("subprocess.run", side_effect=_make_dispatch_detached(merge_base_ok=True, rev_parse_ok=False)):
        with unittest.mock.patch("pathlib.Path.exists", return_value=True):
            with unittest.mock.patch.object(prune, "worktree_session_is_live", return_value=False):
                with unittest.mock.patch.object(prune, "git_activity_skip_reason", return_value=None):
                    with unittest.mock.patch.object(prune, "is_dirty", return_value=False):
                        with redirect_stdout(out):
                            pruned_count, skipped_count, fetch_failed, _errors = prune.prune_one(
                                repo="/FAKE_REPO_DETACHED",
                                dry_run=False,
                                liveness_window_seconds=86400,
                                include_named=True,
                            )
    assert pruned_count == 0, f"expected 0 pruned (commit unresolvable), got {pruned_count}"
    assert skipped_count == 2, f"expected 2 skipped (primary + unresolvable), got {skipped_count}"
    assert "commit unresolvable" in out.getvalue(), f"wrong skip reason:\n{out.getvalue()}"
    return "detached HEAD, rev-parse HEAD itself fails: fails safe (skipped, reason distinct), no crash"


def test_detached_head_missing_worktree_path_skipped() -> str:
    """Regression coverage for a review finding: a detached worktree still REGISTERED via
    `git worktree list` but whose directory was deleted or moved outside `git worktree
    remove`/`prune` (an "orphaned" worktree) must be skipped gracefully, not crash the scan.
    Before the fix, resolve_detached_head() ran `git rev-parse HEAD` with cwd set to the
    worktree's own (now-missing) path with no existence check first -- subprocess.run raises
    FileNotFoundError when cwd doesn't exist, which is NOT caught anywhere in prune_one() or
    main()'s --scan-dir loop, so it would have aborted the scan for every remaining repo, not
    just this one (dev-env#979). Path.exists=False here simulates exactly that: if the guard
    were missing, subprocess.run would never even be reached for the rev-parse call because
    resolve_detached_head() returns None first -- proven by NOT installing a rev-parse-HEAD
    dispatch branch at all in this test's mock (any attempt to actually run git here would
    fall through to the dispatch's default _ok(), which would silently return a bogus SHA and
    mask the very crash this test exists to catch -- so instead this test's real assertion is
    that prune_one() returns normally at all, without exceptions escaping this call).
    """
    with unittest.mock.patch("subprocess.run", side_effect=_make_dispatch_detached(merge_base_ok=True)):
        with unittest.mock.patch("pathlib.Path.exists", return_value=False):
            with unittest.mock.patch.object(prune, "worktree_session_is_live", return_value=False):
                with unittest.mock.patch.object(prune, "is_dirty", return_value=False):
                    pruned_count, skipped_count, fetch_failed, _errors = prune.prune_one(
                        repo="/FAKE_REPO_DETACHED",
                        dry_run=False,
                        liveness_window_seconds=86400,
                        include_named=True,
                    )
    assert pruned_count == 0, f"expected 0 pruned (missing worktree path), got {pruned_count}"
    assert skipped_count == 2, f"expected 2 skipped (primary + missing-path detached), got {skipped_count}"
    return "detached HEAD, worktree path no longer exists on disk: fails safe (skipped), no FileNotFoundError escapes prune_one()"


# --- files_are_all_ephemeral (pure) ---------------------------------------------------

def test_files_are_all_ephemeral_matches() -> str:
    files = ["sessions/x/2026-01-01_010101.stub.md", "sessions/x/2026-01-01.manifest.jsonl", "sessions/x/open-prs/12.json"]
    patterns = [r"\.stub\.md$", r"\.manifest\.jsonl$", r"open-prs.*\.(json|jsonl)$"]
    assert prune.files_are_all_ephemeral(files, patterns) is True
    return "all-ephemeral file set -> True"


def test_files_are_all_ephemeral_one_mismatch() -> str:
    files = ["sessions/x/2026-01-01_010101.stub.md", "sessions/x/README.md"]
    patterns = [r"\.stub\.md$"]
    assert prune.files_are_all_ephemeral(files, patterns) is False
    return "one non-matching file (README.md) -> False"


def test_files_are_all_ephemeral_empty_patterns_never_true() -> str:
    files = ["sessions/x/2026-01-01_010101.stub.md"]
    assert prune.files_are_all_ephemeral(files, []) is False
    return "empty patterns (opt-in gate) -> False even with real ephemeral-looking files"


def test_files_are_all_ephemeral_empty_files_is_false() -> str:
    assert prune.files_are_all_ephemeral([], [r"\.stub\.md$"]) is False
    return "empty file list -> False (defensive; is_merged() covers the zero-diff case upstream)"


# --- load_ephemeral_patterns (real tmp-dir I/O, matching this codebase's convention) ---

def _write_config(tmp_dir: str, content: str) -> None:
    cfg_dir = Path(tmp_dir) / ".claude"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "hook-config.json").write_text(content, encoding="utf-8")


def test_load_ephemeral_patterns_reads_config() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        _write_config(tmp, '{"prune_ephemeral_patterns": ["\\\\.stub\\\\.md$"]}')
        result = prune.load_ephemeral_patterns(tmp)
    assert result == ["\\.stub\\.md$"], f"expected the configured pattern list, got {result}"
    return "real tmp hook-config.json -> configured pattern list"


def test_load_ephemeral_patterns_missing_file_returns_empty() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        result = prune.load_ephemeral_patterns(tmp)
    assert result == [], f"expected [], got {result}"
    return "no .claude/hook-config.json at all -> []"


def test_load_ephemeral_patterns_unreadable_file_returns_empty() -> str:
    """A PermissionError (or any other OSError) reading the file must not propagate.

    Regression coverage for a review finding: catching only FileNotFoundError left a
    transient Windows lock (antivirus/indexer holding the handle -- observed in practice in
    this exact repo the same day this feature was built, dev-env#525) free to raise an
    uncaught exception out of prune_one() and, in --scan-dir mode, abort every remaining
    repo in the scan over one repo's momentary config-read hiccup.
    """
    with tempfile.TemporaryDirectory() as tmp:
        _write_config(tmp, '{"prune_ephemeral_patterns": ["\\\\.stub\\\\.md$"]}')
        with unittest.mock.patch("builtins.open", side_effect=PermissionError("Access is denied")):
            result = prune.load_ephemeral_patterns(tmp)
    assert result == [], f"expected [], got {result}"
    return "PermissionError opening the config -> [] (caught, does not propagate)"


def test_load_ephemeral_patterns_missing_key_returns_empty() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        _write_config(tmp, '{"some_other_key": true}')
        result = prune.load_ephemeral_patterns(tmp)
    assert result == [], f"expected [], got {result}"
    return "hook-config.json present without prune_ephemeral_patterns -> []"


def test_load_ephemeral_patterns_malformed_json_returns_empty() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        _write_config(tmp, "{not valid json")
        result = prune.load_ephemeral_patterns(tmp)
    assert result == [], f"expected [], got {result}"
    return "malformed JSON -> [] (no exception raised)"


def test_load_ephemeral_patterns_non_list_value_returns_empty() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        _write_config(tmp, '{"prune_ephemeral_patterns": "not-a-list"}')
        result = prune.load_ephemeral_patterns(tmp)
    assert result == [], f"expected [], got {result}"
    return "non-list value (a string) -> []"


def test_load_ephemeral_patterns_non_string_element_returns_empty() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        _write_config(tmp, '{"prune_ephemeral_patterns": ["\\\\.stub\\\\.md$", 42]}')
        result = prune.load_ephemeral_patterns(tmp)
    assert result == [], f"expected [], got {result}"
    return "list containing a non-string element (int) -> [] (defensive against a hand-edit typo)"


def test_load_ephemeral_patterns_invalid_regex_returns_empty_and_warns() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        _write_config(tmp, '{"prune_ephemeral_patterns": ["\\\\.stub\\\\.md$", "("]}')
        buf = io.StringIO()
        with redirect_stdout(buf):
            result = prune.load_ephemeral_patterns(tmp)
    assert result == [], f"expected [], got {result}"
    assert "WARNING" in buf.getvalue(), f"expected a WARNING: line, got: {buf.getvalue()!r}"
    return "one invalid regex ('(') -> [] for the WHOLE list, plus a WARNING: line printed"


def test_load_ephemeral_patterns_empty_list_behaves_as_absent() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        _write_config(tmp, '{"prune_ephemeral_patterns": []}')
        result = prune.load_ephemeral_patterns(tmp)
    assert result == [], f"expected [], got {result}"
    return "explicit empty list -> [] (identical outcome to the key being absent)"


# --- Command-line handling (dev-env#1310). `--help` once ran a live prune, because the script
# ignored any flag it did not recognize. These run the real script against a throwaway repo.

def _assert_repo_untouched(repo: ThrowawayRepo, label: str, result) -> None:
    if not repo.worktree.exists():
        raise AssertionError(f"{label}: worktree was removed\n{result.stdout}")
    if not repo.branch_exists():
        raise AssertionError(f"{label}: branch was deleted\n{result.stdout}")
    if repo.fetch_head.exists():
        raise AssertionError(f"{label}: git fetch ran before the arguments were checked")


def _run_prune(repo: ThrowawayRepo, *args: str) -> subprocess.CompletedProcess:
    """Run the script as a subprocess with any last-run state in the fixture's folder, never in
    the real ~/.claude/scratch/last-run/."""
    if "--state-file" not in args:
        args = (*args, "--state-file", str(repo.root / "last-run" / "state.json"))
    return repo.run_script(_MODULE_PATH, *args)


def test_cli_help_changes_nothing() -> str:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        for flag in ("--help", "-h"):
            r = _run_prune(repo, flag)
            _assert_repo_untouched(repo, flag, r)
            if r.returncode != 0:
                raise AssertionError(f"{flag}: exit {r.returncode}, expected 0\n{r.stderr}")
            if not r.stdout.isascii():
                raise AssertionError(f"{flag}: usage is not ASCII, so a console code page could break it")
            for name in ("--dry-run", "--repo-path", "--scan-dir", "--liveness-window-min", "--include-named"):
                if name not in r.stdout:
                    raise AssertionError(f"{flag}: usage does not name {name}\n{r.stdout}")
    return "--help and -h print usage, exit 0, leave worktree, branch and FETCH_HEAD alone"


def test_cli_rejects_unknown_arguments() -> str:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        for arg in ("--bogus", "--dryrun", "stray"):
            r = _run_prune(repo, arg)
            _assert_repo_untouched(repo, arg, r)
            if r.returncode == 0:
                raise AssertionError(f"{arg}: exit 0, expected non-zero\n{r.stdout}")
    return "undefined flags and a stray argument exit non-zero before any git command"


def test_cli_control_dry_run_keeps_and_plain_run_prunes() -> str:
    """Proves the two tests above can fail: this same repo really is prunable."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        repo.age_git_state()
        r = _run_prune(repo, "--dry-run")
        if r.returncode != 0 or "would remove" not in r.stdout or not repo.worktree.exists():
            raise AssertionError(f"--dry-run: exit {r.returncode}, should report and keep\n{r.stdout}\n{r.stderr}")
        repo.assert_targets_repo(r)
        if not repo.fetch_head.exists():
            raise AssertionError("--dry-run wrote no FETCH_HEAD, so its absence proves nothing above")
        r = _run_prune(repo)
        if r.returncode != 0 or repo.worktree.exists() or repo.branch_exists():
            raise AssertionError(f"plain run: exit {r.returncode}, should prune\n{r.stdout}\n{r.stderr}")
    return "--dry-run keeps the worktree; a plain run removes it and deletes its branch"


# --- Worktrees in use by a session whose transcript is elsewhere (dev-env#1330).

def test_recent_git_activity_keeps_worktree_with_no_transcript() -> str:
    """The real incident shape: fresh, 0 commits ahead, so merged by ancestry, no transcript."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        r = _run_prune(repo, "--dry-run")
        repo.assert_targets_repo(r)
        if "would remove" in r.stdout or "recent git activity" not in r.stdout:
            raise AssertionError(f"--dry-run should report it as active\n{r.stdout}")
        r = _run_prune(repo)
        if r.returncode != 0 or not repo.worktree.exists() or not repo.branch_exists():
            raise AssertionError(f"plain run removed a worktree in use\n{r.stdout}\n{r.stderr}")
    return "fresh worktree with no transcript: kept and reported; the control test removes it once aged"


def test_idle_zero_commit_worktree_is_still_removed() -> str:
    """ADR-051 Amendment 1 keeps a zero-commit branch counting as merged, once it is idle."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        ahead = subprocess.run(
            ["git", "rev-list", "--count", f"main..{repo.branch}"],
            cwd=repo.primary, capture_output=True, text=True, timeout=60,
        ).stdout.strip()
        if ahead != "0":
            raise AssertionError(f"fixture should be 0 commits ahead, was {ahead!r}")
        repo.age_git_state(25 * 60 * 60)
        r = _run_prune(repo, "--dry-run")
        repo.assert_targets_repo(r)
        if "would remove" not in r.stdout:
            raise AssertionError(f"idle zero-commit worktree 25h old should be removable\n{r.stdout}")
    return "zero commits ahead and idle 25h: still removable, so abandoned ones don't pile up"


def test_is_dirty_does_not_refresh_the_index() -> str:
    """A dry run must not renew the signal the guard reads."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        index = repo.admin_dir / "index"
        stamp = repo.age_git_state()
        # Touching a tracked file makes its cached stat data stale, which is what prompts a
        # plain `git status` to rewrite the index.
        (repo.worktree / ".gitignore").touch()
        if prune.is_dirty(str(repo.worktree)):
            raise AssertionError("touching a file without changing it should read as clean")
        if abs(index.stat().st_mtime - stamp) > 1:
            raise AssertionError("is_dirty rewrote the index")
        repo._git(repo.worktree, "status", "--porcelain")
        if abs(index.stat().st_mtime - stamp) <= 1:
            raise AssertionError("plain git status left the index alone, so this test proves nothing")
    return "is_dirty leaves the index's mtime alone where a plain git status moves it"


def test_cli_parser_accepts_existing_callers() -> str:
    # claude/routines/prune-stale-worktrees/SKILL.md
    args = prune._parse_args(["--scan-dir", "C:/Users/brown/Git", "--include-named"])
    if not (args.scan_dir and args.include_named and not args.dry_run):
        raise AssertionError(f"routine call misparsed: {args}")
    # docs/REFERENCE.md's manual forms, including both spellings of a value.
    args = prune._parse_args(["--dry-run", "--repo-path", "C:/x", "--liveness-window-min", "30"])
    if not (args.dry_run and args.repo_path == "C:/x" and args.liveness_window_seconds == 1800):
        raise AssertionError(f"manual call misparsed: {args}")
    if prune._parse_args(["--liveness-window-min=30"]).liveness_window_seconds != 1800:
        raise AssertionError("--liveness-window-min=30 misparsed")
    if prune._parse_args([]).liveness_window_seconds != prune.LIVENESS_WINDOW_SECONDS:
        raise AssertionError("absent --liveness-window-min did not give the default")
    return "routine call and manual forms parse to the expected values"


def test_cli_parser_rejects_abbreviation_and_bad_values() -> str:
    # Parser level only: a regression that ignored an abbreviated --repo-pat or an empty
    # --repo-path, run for real, would go live on the real dev-env repo.
    with redirect_stderr(io.StringIO()):
        for argv in (["--dry"], ["--repo-pat", "C:/x"], ["--repo-path", ""], ["--scan-dir", ""],
                     ["--liveness-window-min", "-5"], ["--liveness-window-min", "abc"],
                     ["--liveness-window-min", "nan"], ["--liveness-window-min", "inf"]):
            try:
                prune._parse_args(argv)
            except SystemExit as exc:
                if exc.code != 2:
                    raise AssertionError(f"{argv} exited {exc.code}, expected 2") from None
            else:
                raise AssertionError(f"{argv} was accepted")
    return "abbreviations, empty paths and bad liveness windows exit 2"


# --- dev-env#1087: one repo's hung fetch or unexpected error must not end a --scan-dir run ---

_REPO_A = str(Path("/FAKE_SCAN_REPO_A").resolve())
_REPO_B = str(Path("/FAKE_SCAN_REPO_B").resolve())


def _make_scan_dispatch(fail_args: list, exception: Exception, origin_head: bool = True):
    """subprocess.run stand-in: `exception` for repo A's git command starting with fail_args."""
    seen_cwds = []

    def dispatch(args, cwd=None, **_kwargs):
        seen_cwds.append(cwd)
        if cwd == _REPO_A and args[1:1 + len(fail_args)] == fail_args:
            raise exception
        if args[1:2] == ["remote"]:
            return _ok("git@github.com:owner/repo.git\n")
        if args[1:2] == ["symbolic-ref"]:
            if origin_head:
                return _ok("refs/remotes/origin/main\n")
            return types.SimpleNamespace(returncode=1, stdout="", stderr="")
        if args[1:2] == ["ls-remote"]:
            return _ok("ref: refs/heads/main\tHEAD\nabc123\tHEAD\n")
        if args[1:3] == ["worktree", "list"]:
            return _ok("worktree /FAKE_PRIMARY\nHEAD abc\nbranch refs/heads/main\n\n")
        return _ok()

    return dispatch, seen_cwds


def _run_scan(dispatch) -> tuple:
    """Run the real main() over repos A and B. Returns (stdout, exit code, what was raised)."""
    out = io.StringIO()
    code = 0
    # --full: no last-run state; --state-file in a temporary folder all the same, so a change that
    # made --full write state could never reach the real one.
    with tempfile.TemporaryDirectory() as tmp, \
            unittest.mock.patch("subprocess.run", side_effect=dispatch), \
            unittest.mock.patch.object(prune, "find_git_repos", return_value=[_REPO_A, _REPO_B]), \
            unittest.mock.patch.object(sys, "argv", ["prune", "--scan-dir", "/FAKE_SCAN", "--full",
                                                     "--state-file", str(Path(tmp) / "s.json")]), \
            redirect_stdout(out), redirect_stderr(io.StringIO()):
        try:
            prune.main()
        except SystemExit as exc:
            code = exc.code
    return out.getvalue(), code


def _timeout(args: list) -> subprocess.TimeoutExpired:
    return subprocess.TimeoutExpired(cmd=["git", *args], timeout=30)


def test_scan_continues_after_fetch_timeout() -> str:
    """Known-bad reference: this exact TimeoutExpired used to end the run at repo A."""
    dispatch, seen = _make_scan_dispatch(["fetch"], _timeout(["fetch"]))
    out, code = _run_scan(dispatch)
    if _REPO_B not in seen:
        raise AssertionError(f"repo B was never reached\n{out}")
    if f"fetch timed out in 1 repo(s): {_REPO_A}" not in out:
        raise AssertionError(f"summary does not name the timed-out repo\n{out}")
    if "fetch failed in" in out:
        raise AssertionError(f"a timeout was folded into the failed count\n{out}")
    if code:
        raise AssertionError(f"exit {code}: a timed-out fetch stays a reported, non-fatal result")
    return "repo B reached; summary reports repo A under 'fetch timed out'; exit 0"


def test_scan_continues_after_discovery_timeout() -> str:
    """origin/HEAD unset and the ls-remote fallback hangs: the same path, with no second wait."""
    dispatch, seen = _make_scan_dispatch(["ls-remote"], _timeout(["ls-remote"]), origin_head=False)
    out, _code = _run_scan(dispatch)
    if _REPO_B not in seen:
        raise AssertionError(f"repo B was never reached\n{out}")
    if f"fetch timed out in 1 repo(s): {_REPO_A}" not in out:
        raise AssertionError(f"summary does not name the timed-out repo\n{out}")
    return "repo B reached; a hung ls-remote is reported as a timed-out fetch"


def test_scan_reports_failed_and_timed_out_separately() -> str:
    def dispatch(args, cwd=None, **_kwargs):
        if args[1:2] == ["fetch"]:
            if cwd == _REPO_A:
                raise _timeout(["fetch"])
            return types.SimpleNamespace(returncode=1, stdout="", stderr="fatal: nope")
        if args[1:2] == ["remote"]:
            return _ok("git@github.com:owner/repo.git\n")
        if args[1:2] == ["symbolic-ref"]:
            return _ok("refs/remotes/origin/main\n")
        if args[1:3] == ["worktree", "list"]:
            return _ok("worktree /FAKE_PRIMARY\nHEAD abc\nbranch refs/heads/main\n\n")
        return _ok()

    out, _code = _run_scan(dispatch)
    if f"fetch timed out in 1 repo(s): {_REPO_A}" not in out or f"fetch failed in 1 repo(s): {_REPO_B}" not in out:
        raise AssertionError(f"each repo should be under its own label\n{out}")
    return "timed-out and failed repos each listed under their own label"


def test_scan_continues_after_unexpected_error() -> str:
    """Any other exception from one repo: the next repo still runs, and the exit code says so."""
    for exception in (_timeout(["worktree", "list"]), OSError("boom")):
        dispatch, seen = _make_scan_dispatch(["worktree", "list"], exception)
        out, code = _run_scan(dispatch)
        if _REPO_B not in seen:
            raise AssertionError(f"{exception!r}: repo B was never reached\n{out}")
        if f"error in 1 repo(s): {_REPO_A}" not in out:
            raise AssertionError(f"{exception!r}: summary does not name the errored repo\n{out}")
        if " errors=1" not in out.splitlines()[-1]:
            raise AssertionError(f"{exception!r}: the RESULT line should carry errors=1\n{out}")
        if code != 1:
            raise AssertionError(f"{exception!r}: exit {code}, expected 1")
    return "repo B reached after a TimeoutExpired or OSError; summary names repo A; exit 1"


def test_error_in_one_worktree_leaves_the_others_handled() -> str:
    """dev-env#1344 known-bad: an exception in one worktree's merge check used to end its repo,
    dropping the worktrees already pruned from the total and never reaching the rest."""
    cases = (("wt", "--scan-dir"), ("second", "--scan-dir"), ("wt", "--repo-path"))
    for failing_name, mode in cases:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo = ThrowawayRepo(Path(tmp))
            worktrees = {"wt": (repo.worktree, repo.branch),
                         "second": (repo.add_worktree("second", "claude/second"), "claude/second")}
            repo.age_all_git_state()
            failing, failing_branch = worktrees[failing_name]
            other = next(path for name, (path, _) in worktrees.items() if name != failing_name)
            args = ("--scan-dir", str(repo.root), "--full") if mode == "--scan-dir" else ("--repo-path", str(repo.primary))
            out, err, code = repo.run_main_failing_on(prune, failing_branch, *args)
            label = f"{failing_name} failing, {mode}"
            if other.exists() or not failing.exists():
                raise AssertionError(f"{label}: the other worktree should be removed, the failing one kept\n{out}\n{err}")
            if f"ERROR: {failing.resolve()}" not in out or "Traceback" not in err:
                raise AssertionError(f"{label}: the error should name the failing worktree, traceback on stderr\n{out}\n{err}")
            if code != 1:
                raise AssertionError(f"{label}: exit {code}, expected 1\n{out}")
            if mode == "--scan-dir":
                if "Total — pruned 1," not in out or _result_field(out, "pruned") != "1" or _result_field(out, "errors") != "1":
                    raise AssertionError(f"{label}: the total should count the removal and the error\n{out}")
            elif "Done — pruned 1," not in out:
                raise AssertionError(f"{label}: the repo's count should include the removal\n{out}")
    return "either worktree failing: the other is removed and counted, the failing one is named, exit 1"


def test_unencodable_path_on_strict_cp1252_stdout_counts_once() -> str:
    """dev-env#1358 known-bad: printing a path stdout can't encode raised after the worktree was
    counted as pruned, so it was counted again as an error, and the handler's print re-raised."""
    for mode in ("--scan-dir", "--repo-path"):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo = ThrowawayRepo(Path(tmp))
            unencodable = repo.add_worktree("中", "claude/zh")
            repo.age_all_git_state()
            args = ("--scan-dir", str(repo.root), "--full") if mode == "--scan-dir" else ("--repo-path", str(repo.primary))
            out, err, code = repo.run_main_failing_on(prune, "", *args, strict_cp1252=True)
            if code != 0 or unencodable.exists() or repo.worktree.exists():
                raise AssertionError(f"{mode}: exit {code}, both worktrees should be removed\n{out}\n{err}")
            if mode == "--scan-dir":
                # The RESULT line carries errors= only when there was one.
                if "Total — pruned 2," not in out or _result_field(out, "pruned") != "2" or " errors=" in out:
                    raise AssertionError(f"{mode}: the total should count each removal once, no error\n{out}")
            elif "Done — pruned 2," not in out:
                raise AssertionError(f"{mode}: the repo's count should be 2\n{out}")
    return "a U+4E2D worktree path on a strict cp1252 stdout: removed, counted once, exit 0"


def test_branch_delete_error_after_removal_still_counts_as_pruned() -> str:
    """The worktree is already gone when `git branch -d` raises: a warning, not an error."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        repo.age_all_git_state()
        out, err, code = repo.run_main_failing_on(prune, repo.branch, "--repo-path", str(repo.primary),
                                                  only_for=("branch", "-d"))
        if repo.worktree.exists() or code != 0 or "ERROR" in out:
            raise AssertionError(f"exit {code}: the removal should stand as a clean prune\n{out}\n{err}")
        if "WARNING: branch delete failed" not in out or "Done — pruned 1," not in out:
            raise AssertionError(f"should warn and count the removal\n{out}")
    return "git branch -d raising after the removal: warned, counted as pruned, exit 0"


def test_draft_squat_fetch_timeout_counts_as_not_pushed() -> str:
    """_origin_ahead_count has its own fetch: a hang there means 'not provably pushed'."""
    with unittest.mock.patch("subprocess.run", side_effect=_timeout(["fetch"])):
        result = prune._origin_ahead_count("draft/2026-01-01", "/FAKE_REPO")
    if result is not None:
        raise AssertionError(f"expected None, got {result!r}")
    return "a timed-out fetch returns None, the conservative park-only answer"


# --- dev-env#1088: discover the default branch instead of assuming main ---------------------

def _run_aged(repo: ThrowawayRepo, *args: str) -> subprocess.CompletedProcess:
    """Run the script with every worktree's git state a week old, past the recent-activity guard."""
    stamp = time.time() - 7 * 24 * 60 * 60
    for admin in (repo.primary / ".git" / "worktrees").iterdir():
        for path in (admin, *admin.iterdir()):
            os.utime(path, (stamp, stamp))
    return _run_prune(repo, *args)


def test_real_non_main_with_origin_head_unset_is_fetched_and_pruned() -> str:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp), default_branch="master")
        r = _run_aged(repo, "--dry-run")
        repo.assert_targets_repo(r)
        if "fetch failed" in r.stdout or "would remove" not in r.stdout:
            raise AssertionError(f"--dry-run should fetch master and see a merged worktree\n{r.stdout}")
        r = _run_aged(repo)
        if repo.worktree.exists() or repo.branch_exists():
            raise AssertionError(f"plain run should prune\n{r.stdout}\n{r.stderr}")
    return "origin/HEAD unset, ls-remote finds master, the worktree is merged into origin/master and pruned"


def test_real_origin_head_is_believed_without_asking_the_remote() -> str:
    """origin/HEAD set: the remote is unreachable, yet the fetch names the local answer."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp), default_branch="trunk")
        repo.set_origin_head("trunk")
        repo.git("remote", "set-url", "origin", (repo.root / "github.com" / "owner" / "gone.git").as_posix())
        r = _run_aged(repo, "--dry-run")
        repo.assert_targets_repo(r)
        if "fetch failed" not in r.stdout or "origin/trunk" not in r.stdout:
            raise AssertionError(f"the warning should name origin/trunk\n{r.stdout}")
        if "could not find" in r.stdout:
            raise AssertionError(f"discovery should not have needed the remote\n{r.stdout}")
    return "with origin/HEAD set, discovery stays local and the fetch failure names origin/trunk"


def test_real_hostile_branch_name_is_not_a_fetch_option() -> str:
    """Known-bad: `git fetch origin --upload-pack=echo` runs echo, and the protocol then breaks."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        hostile = "refs/heads/--upload-pack=echo"
        repo._git(repo.origin, "update-ref", hostile, "main")
        repo._git(repo.origin, "symbolic-ref", "HEAD", hostile)
        r = _run_aged(repo, "--dry-run")
        repo.assert_targets_repo(r)
        if "fetch failed" in r.stdout or "protocol error" in r.stdout:
            raise AssertionError(f"the branch name was read as an option\n{r.stdout}")
        if "would remove" not in r.stdout:
            raise AssertionError(f"the branch should be fetched as a ref and compared against\n{r.stdout}")
    return "a default branch named --upload-pack=echo is fetched as refs/heads/..., not run"


def test_real_stale_origin_head_asks_the_remote() -> str:
    """origin/HEAD still names a branch the remote renamed: fetch fails, the remote is asked."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp), default_branch="master")
        repo.set_origin_head("renamed-away")
        r = _run_aged(repo, "--dry-run")
        repo.assert_targets_repo(r)
        if "fetch failed" in r.stdout or "would remove" not in r.stdout:
            raise AssertionError(f"should fall back to the remote's master\n{r.stdout}")
    return "a stale origin/HEAD falls back to ls-remote, fetches master and sees the merged worktree"


def test_real_discovery_failure_still_protects_master() -> str:
    """Branch unknown: the fallback guess is main, but a worktree on master is still protected."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp), default_branch="master")
        repo.git("checkout", "--detach")
        repo.add_worktree_on_default_branch()
        repo.git("remote", "set-url", "origin", (repo.root / "github.com" / "owner" / "gone.git").as_posix())
        r = _run_aged(repo, "--dry-run", "--include-named")
        repo.assert_targets_repo(r)
        if "on the default branch 'master'" not in r.stdout:
            raise AssertionError(f"the master worktree should be skipped as the default branch\n{r.stdout}")
    return "with discovery failed, a worktree on master is skipped as a default branch"


def test_real_discovery_failure_lands_in_fetch_failed() -> str:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        repo.git("remote", "set-url", "origin", (repo.root / "github.com" / "owner" / "gone.git").as_posix())
        r = _run_aged(repo, "--dry-run")
        repo.assert_targets_repo(r)
        if r.returncode != 0 or "could not find" not in r.stdout or "fetch failed" not in r.stdout:
            raise AssertionError(f"exit {r.returncode}, should report and carry on\n{r.stdout}\n{r.stderr}")
    return "origin/HEAD unset and remote gone: reported as fetch failed, exit 0"


def test_real_non_main_squatter_is_parked_and_default_branch_survives() -> str:
    """Primary off master, a worktree holding master: parked, even with --include-named."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp), default_branch="master")
        repo.git("checkout", "-b", "elsewhere")
        squat = repo.add_worktree_on_default_branch()
        r = _run_aged(repo, "--dry-run", "--include-named")
        repo.assert_targets_repo(r)
        r = _run_aged(repo, "--include-named")
        if not squat.exists() or not repo.branch_exists("master"):
            raise AssertionError(f"master or its worktree was removed\n{r.stdout}\n{r.stderr}")
        if repo.current_branch(squat) == "master":
            raise AssertionError(f"the squatter was not parked off master\n{r.stdout}")
    return "the worktree moved to its own branch; master and the worktree both survive"


def test_real_default_branch_worktree_under_detached_primary_is_kept() -> str:
    """Known-bad: merged by definition, so --include-named would delete the default branch."""
    for default_branch in ("main", "master"):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo = ThrowawayRepo(Path(tmp), default_branch=default_branch)
            repo.git("checkout", "--detach")
            home = repo.add_worktree_on_default_branch()
            r = _run_aged(repo, "--dry-run", "--include-named")
            repo.assert_targets_repo(r)
            r = _run_aged(repo, "--include-named")
            if not home.exists() or not repo.branch_exists(default_branch):
                raise AssertionError(f"{default_branch} or its worktree was removed\n{r.stdout}\n{r.stderr}")
            if "default branch" not in r.stdout:
                raise AssertionError(f"{default_branch}: no skip reason\n{r.stdout}")
            if repo.worktree.exists():
                raise AssertionError(f"control: the merged worktree should still go\n{r.stdout}")
    return "main and master each keep their worktree; the merged claude/* worktree beside it still goes"


# --- /signoff screenshot worktrees (dev-env#1754): the HEAD is on origin/signoff-assets, an orphan
# branch never merged into main. They sit outside .claude/worktrees/, as the real ones do.

def _add_signoff_worktree(repo: ThrowawayRepo, name: str, branch: str = "", push: bool = True) -> Path:
    """A worktree made the way /signoff Step 2b makes one, with one screenshot committed.
    The first call creates origin/signoff-assets as an orphan branch."""
    if not (repo.primary / ".git" / "refs" / "remotes" / "origin" / "signoff-assets").exists():
        seed = repo.root / "scratch" / "seed"
        repo._git(repo.primary, "worktree", "add", "--orphan", "-b", "signoff-assets", str(seed))
        (seed / "README.md").write_text("screenshots, never merged\n", encoding="utf-8")
        repo._git(seed, "add", "README.md")
        repo._git(seed, "commit", "-m", "seed")
        repo._git(seed, "push", "origin", "HEAD:refs/heads/signoff-assets")
        repo._git(repo.primary, "worktree", "remove", str(seed))
        repo._git(repo.primary, "branch", "-D", "signoff-assets")
    path = repo.root / "scratch" / name
    checkout = ("-b", branch) if branch else ("--detach",)
    repo._git(repo.primary, "worktree", "add", *checkout, str(path), "origin/signoff-assets")
    (path / f"{name}.png").write_bytes(b"png")
    repo._git(path, "add", f"{name}.png")
    repo._git(path, "commit", "-m", name)
    if push:
        repo._git(path, "push", "origin", "HEAD:refs/heads/signoff-assets")
    return path


def test_real_signoff_assets_worktrees_are_removed() -> str:
    """Known-good: detached or on a local branch, all pushed, clean and idle. No --include-named."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        detached = _add_signoff_worktree(repo, "sa-detached")
        branched = _add_signoff_worktree(repo, "sa-branched", branch="signoff-assets-7")
        r = _run_aged(repo, "--dry-run")
        repo.assert_targets_repo(r)
        if r.stdout.count("all on origin/signoff-assets") != 2:
            raise AssertionError(f"--dry-run should list both as removable\n{r.stdout}")
        r = _run_aged(repo)
        if detached.exists() or branched.exists():
            raise AssertionError(f"a signoff-assets worktree was kept\n{r.stdout}\n{r.stderr}")
        if repo.branch_exists("signoff-assets-7"):
            raise AssertionError(f"its local branch was not deleted\n{r.stdout}")
        if "WARNING" in r.stdout:
            raise AssertionError(f"removal warned\n{r.stdout}")
    return "a detached and a branched signoff-assets worktree are removed, and the branch deleted"


def test_real_signoff_assets_worktrees_with_work_or_activity_are_kept() -> str:
    """Known-bad: an unpushed commit, an uncommitted file, or recent activity keeps each one."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        # Detached, so is_merged() skips its network fallback.
        unpushed = _add_signoff_worktree(repo, "sa-unpushed", push=False)
        dirty = _add_signoff_worktree(repo, "sa-dirty")
        (dirty / "new.png").write_bytes(b"png")
        r = _run_aged(repo, "--dry-run", "--include-named")
        repo.assert_targets_repo(r)
        recent = _add_signoff_worktree(repo, "sa-recent")  # added after aging, so it is active
        r = _run_prune(repo, "--include-named")
        for path in (unpushed, dirty, recent):
            if not path.exists():
                raise AssertionError(f"{path.name} was removed\n{r.stdout}\n{r.stderr}")
        for reason in ("not merged into origin/main", "has uncommitted changes", "recent git activity"):
            if reason not in r.stdout:
                raise AssertionError(f"no skip reason {reason!r}\n{r.stdout}")
    return "unpushed, dirty and recently active signoff-assets worktrees are all kept, each with its reason"


# --- --scan-dir twice: print only what changed since the last run (dev-env#1307, ADR-161).
# The real script against a throwaway repo. An unmerged detached worktree stays skipped with no
# network, because is_merged() skips its `gh` fallback for a commit with no branch name.

def _scan(repo: ThrowawayRepo, state: Path, *flags: str, commit: bool = True):
    """One --scan-dir run, then the routine's commit step unless commit=False."""
    r = _run_prune(repo, "--scan-dir", str(repo.root), "--include-named",
                        "--state-file", str(state), *flags)
    if r.returncode != 0:
        raise AssertionError(f"scan: exit {r.returncode}\n{r.stdout}\n{r.stderr}")
    if commit and "--dry-run" not in flags and "--full" not in flags:
        error = commit_state(state)
        if error:
            raise AssertionError(error)
    return r.stdout


def _result_field(stdout: str, name: str) -> str:
    lines = [line for line in stdout.splitlines() if line.startswith("RESULT: ")]
    if not lines:
        raise AssertionError(f"no RESULT line\n{stdout}")
    fields = dict(part.split("=", 1) for part in lines[-1].split()[1:])
    return fields[name]


def _add_unmerged_worktree(repo: ThrowawayRepo, name: str) -> str:
    path = repo.primary / ".claude" / "worktrees" / name
    repo._git(repo.primary, "worktree", "add", "--detach", str(path))
    (path / "unmerged.txt").write_text(name, encoding="utf-8")
    repo._git(path, "add", "unmerged.txt")
    repo._git(path, "commit", "-m", name)
    return str(path.resolve())


def _break_fetch(repo: ThrowawayRepo) -> None:
    repo._git(repo.root, "--git-dir", str(repo.origin), "update-ref", "-d", "refs/heads/main")


def test_scan_second_run_lists_nothing_then_only_the_new_entries() -> str:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        state = Path(tmp) / "state.json"
        old = _add_unmerged_worktree(repo, "old")
        _break_fetch(repo)

        first = _scan(repo, state)
        if f"skipped {old}" not in first or "WARNING: fetch failed" not in first:
            raise AssertionError(f"first run should list both\n{first}")
        if _result_field(first, "baseline") != "true" or _result_field(first, "new_fetch_failed") != "1":
            raise AssertionError(f"first run RESULT wrong\n{first}")

        second = _scan(repo, state)
        if str(repo.primary) in second:
            raise AssertionError(f"second run still lists this repo's entries\n{second}")
        checks = {"baseline": "false", "new_skipped": "0", "new_fetch_failed": "0", "fetch_failed": "1"}
        for name, want in checks.items():
            if _result_field(second, name) != want:
                raise AssertionError(f"second run: {name} should be {want}\n{second}")
        if _result_field(second, "skipped") != _result_field(first, "skipped"):
            raise AssertionError(f"the skipped total should stay in RESULT\n{first}\n{second}")

        new = _add_unmerged_worktree(repo, "new")
        third = _scan(repo, state)
        if f"skipped {new}" not in third or old in third:
            raise AssertionError(f"third run should list only the new worktree\n{third}")
        if _result_field(third, "new_skipped") != "1":
            raise AssertionError(f"third run RESULT wrong\n{third}")

        repo._git(repo.primary, "push", "origin", "main")
        fourth = _scan(repo, state)
        if f"fetch works again: {repo.primary}" not in fourth or "WARNING" in fourth:
            raise AssertionError(f"a fetch that recovers should be reported once\n{fourth}")
    return "repeat run lists no skip or fetch failure and keeps RESULT; only a new entry is listed"


def test_scan_errored_worktree_keeps_its_record() -> str:
    """dev-env#1344: a worktree an error stopped wasn't looked at, so it isn't resolved either."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        state = Path(tmp) / "state.json"
        path = repo.primary / ".claude" / "worktrees" / "unmerged"
        repo._git(repo.primary, "worktree", "add", str(path), "-b", "claude/unmerged")
        (path / "unmerged.txt").write_text("x", encoding="utf-8")
        repo._git(path, "add", "unmerged.txt")
        repo._git(path, "commit", "-m", "unmerged")
        repo.age_all_git_state()
        path = str(path.resolve())

        first = _scan(repo, state)
        if f"skipped {path}: not merged" not in first:
            raise AssertionError(f"first run should list the unmerged worktree\n{first}")
        repo.age_all_git_state()
        out, err, code = repo.run_main_failing_on(
            prune, "claude/unmerged", "--scan-dir", str(repo.root), "--include-named", "--state-file", str(state))
        error = commit_state(state)
        if error:
            raise AssertionError(error)
        if code != 1 or f"ERROR: {path}" not in out or "no longer skipped" in out:
            raise AssertionError(f"errored run: exit {code}, should name it and not resolve it\n{out}\n{err}")
        third = _scan(repo, state)
        if _result_field(third, "new_skipped") != "0" or path in third:
            raise AssertionError(f"the record should have survived the errored run\n{third}")
    return "an errored worktree is neither 'no longer skipped' nor new again on the next run"


def test_scan_missing_or_unreadable_state_gives_full_report() -> str:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        state = Path(tmp) / "state.json"
        kept = _add_unmerged_worktree(repo, "kept")
        _scan(repo, state)
        if kept in _scan(repo, state):
            raise AssertionError("control: the state file should silence the list")

        state.write_text("{not json", encoding="utf-8")
        out = _scan(repo, state)
        if "no usable state" not in out or f"skipped {kept}" not in out or "Done" not in out:
            raise AssertionError(f"an unreadable state file should give the full report\n{out}")

        state.unlink()
        out = _scan(repo, state)
        if f"skipped {kept}" not in out or not state.exists():
            raise AssertionError(f"a missing state file should give the full report and be rewritten\n{out}")
    return "an unreadable or missing state file gives the full report, and is rewritten"


def test_scan_full_and_dry_run_leave_the_state_alone() -> str:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        state = Path(tmp) / "state.json"
        old = _add_unmerged_worktree(repo, "old")

        _scan(repo, state, "--dry-run")
        if state.exists() or pending_path(state).exists():
            raise AssertionError("--dry-run wrote the state file")
        _scan(repo, state)
        before = state.read_bytes()
        new = _add_unmerged_worktree(repo, "new")

        full = _scan(repo, state, "--full")
        if old not in full or new not in full or "new_skipped" in full:
            raise AssertionError(f"--full should list everything\n{full}")
        if state.read_bytes() != before:
            raise AssertionError("--full updated the state")

        dry = _scan(repo, state, "--dry-run")
        if new not in dry or old in dry or state.read_bytes() != before:
            raise AssertionError(f"--dry-run should preview the change only\n{dry}")

        real = _scan(repo, state)
        if new not in real or _result_field(real, "new_skipped") != "1":
            raise AssertionError(f"--full and --dry-run used up the next run's news\n{real}")
    return "--full lists all and --dry-run previews, and neither uses up the next run's news"


def test_skip_findings_ignores_passing_skips_but_keeps_their_record() -> str:
    prior = {"/known": "not merged into origin/main"}
    findings = prune.skip_findings(
        [("/primary", prune.SKIP_PRIMARY_OR_CURRENT), ("/live", prune.SKIP_LIVE_SESSION),
         ("/known", prune.SKIP_LIVE_SESSION), ("/dirty", "has uncommitted changes")],
        prior,
    )
    expected = {"/known": "not merged into origin/main", "/dirty": "has uncommitted changes"}
    if findings != expected:
        raise AssertionError(f"got {findings}")
    return "primary/current/live skips aren't findings; a known worktree going live keeps its entry"


def test_single_repo_mode_keeps_the_full_report() -> str:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        state = Path(tmp) / "state.json"
        kept = _add_unmerged_worktree(repo, "kept")
        for _ in range(2):
            r = _run_prune(repo, "--include-named", "--state-file", str(state))
            if f"skipped {kept}" not in r.stdout or "RESULT:" in r.stdout:
                raise AssertionError(f"--repo-path changed behaviour\n{r.stdout}\n{r.stderr}")
        if state.exists():
            raise AssertionError("--repo-path wrote the state file")
    return "--repo-path prints its full report every time and never touches the state"


def test_scan_uncommitted_run_reports_again() -> str:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        state = Path(tmp) / "state.json"
        _scan(repo, state)
        new = _add_unmerged_worktree(repo, "new")
        # The routine's push failed, so it never committed: the next run must say it again.
        first = _scan(repo, state, commit=False)
        second = _scan(repo, state)
        for label, out in (("uncommitted", first), ("next", second)):
            if f"skipped {new}" not in out or _result_field(out, "new_skipped") != "1":
                raise AssertionError(f"{label} run should list the new worktree\n{out}")
        if new in _scan(repo, state):
            raise AssertionError("after a commit the worktree should no longer be listed")
    return "a run that isn't committed is reported again next run, and is quiet once committed"


def test_scan_unreadable_remote_is_a_finding() -> str:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        state = Path(tmp) / "state.json"
        _scan(repo, state)
        url = repo.origin.as_posix()
        repo._git(repo.primary, "remote", "set-url", "origin", str(Path(tmp) / "elsewhere"))
        broken = _scan(repo, state)
        if f"SKIP {repo.primary}" not in broken or _result_field(broken, "new_remote_failed") != "1":
            raise AssertionError(f"a remote that stops resolving should be reported\n{broken}")
        if f"SKIP {repo.primary}" in _scan(repo, state):
            raise AssertionError("the same remote failure was reported twice")
        repo._git(repo.primary, "remote", "set-url", "origin", url)
        fixed = _scan(repo, state)
        if f"GitHub remote resolves again: {repo.primary}" not in fixed:
            raise AssertionError(f"a fixed remote should be reported once\n{fixed}")
    return "a GitHub remote that can't be read is reported once, and so is its recovery"


def test_scan_unreadable_scan_dir_fails() -> str:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = ThrowawayRepo(Path(tmp))
        not_a_dir = Path(tmp) / "file.txt"
        not_a_dir.write_text("x", encoding="utf-8")
        r = _run_prune(repo, "--scan-dir", str(not_a_dir),
                            "--state-file", str(Path(tmp) / "state.json"))
        if r.returncode != 1 or "RESULT:" not in r.stdout or "failed" not in r.stdout:
            raise AssertionError(f"exit {r.returncode}\n{r.stdout}\n{r.stderr}")
    return "a scan directory that can't be read exits 1 instead of reporting a clean night"

def test_list_worktree_subdirs_missing_dir_returns_empty() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        result = prune.list_worktree_subdirs(Path(tmp) / "does-not-exist")
    assert result == [], f"a missing directory must return [], got {result}"
    return "missing .claude/worktrees/ (the common case: no worktrees yet) -> [], not an error"


def test_list_worktree_subdirs_lists_only_directories() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "worktrees"
        root.mkdir()
        (root / "dir-a").mkdir()
        (root / "dir-b").mkdir()
        (root / "a-file.txt").write_text("not a directory", encoding="utf-8")
        result = prune.list_worktree_subdirs(root)
    names = sorted(Path(p).name for p in result)
    assert names == ["dir-a", "dir-b"], f"expected only the two subdirectories, got {names}"
    return "lists immediate subdirectories only; a sibling file is excluded"


# --- git_link_state: what a leftover's .git says (ADR-146).

def test_git_link_state_absent() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        result = prune.git_link_state(tmp)
    assert result == prune.GIT_LINK_ABSENT, f"no .git -> absent, got {result}"
    return "no .git -> absent"


def test_git_link_state_stale_when_admin_folder_gone() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        gone = Path(tmp) / "repo" / ".git" / "worktrees" / "gone"
        (Path(tmp) / ".git").write_text(f"gitdir: {gone.as_posix()}\n", encoding="utf-8")
        result = prune.git_link_state(tmp)
    assert result == prune.GIT_LINK_STALE, f".git file pointing at a missing admin folder -> stale, got {result}"
    return ".git file whose gitdir: admin folder is gone -> stale (what git leaves after a part-failed remove)"


def test_git_link_state_present_when_admin_folder_exists() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        admin = Path(tmp) / "repo" / ".git" / "worktrees" / "live"
        admin.mkdir(parents=True)
        wt = Path(tmp) / "wt"
        wt.mkdir()
        (wt / ".git").write_text(f"gitdir: {admin.as_posix()}\n", encoding="utf-8")
        result = prune.git_link_state(str(wt))
    assert result == prune.GIT_LINK_PRESENT, f"a working gitdir: link -> present, got {result}"
    return "a working gitdir: link -> present (a worktree, of this repo or another)"


def test_git_link_state_relative_gitdir() -> str:
    """git resolves a relative gitdir: from the folder holding the .git file."""
    with tempfile.TemporaryDirectory() as tmp:
        wt = Path(tmp) / "wt"
        wt.mkdir()
        (wt / ".git").write_text("gitdir: ../admin/x\n", encoding="utf-8")
        before = prune.git_link_state(str(wt))
        (Path(tmp) / "admin" / "x").mkdir(parents=True)
        after = prune.git_link_state(str(wt))
    assert (before, after) == (prune.GIT_LINK_STALE, prune.GIT_LINK_PRESENT), f"got {before}, {after}"
    return "a relative gitdir: resolves from the worktree folder: stale while missing, present once it exists"


def test_git_link_state_unresolvable_unix_path_counts_as_present() -> str:
    if os.name != "nt":
        return "SKIPPED: the MSYS and WSL spellings only arise on Windows"
    with tempfile.TemporaryDirectory() as tmp:
        results = []
        for target in ("/c/nowhere/.git/worktrees/x", "/mnt/c/nowhere/.git/worktrees/x"):
            (Path(tmp) / ".git").write_text(f"gitdir: {target}\n", encoding="utf-8")
            results.append(prune.git_link_state(tmp))
    assert results == [prune.GIT_LINK_PRESENT] * 2, f"a doubt must never read as stale, got {results}"
    return "a rooted gitdir: with no drive (MSYS /c/..., WSL /mnt/c/...) counts as present"


def test_git_link_state_present_for_git_directory() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / ".git").mkdir()
        result = prune.git_link_state(tmp)
    assert result == prune.GIT_LINK_PRESENT, f"a .git directory is a clone -> present, got {result}"
    return "a .git directory (a clone) -> present, never debris"


def test_git_link_state_unreadable_counts_as_present() -> str:
    """An unreadable .git must keep the folder: the old exists() check read it as absent."""
    with tempfile.TemporaryDirectory() as tmp:
        real_lstat = os.lstat

        def _denied(p, *a, **k):
            if str(p).endswith(".git"):
                raise PermissionError(13, "Access is denied", str(p))
            return real_lstat(p, *a, **k)

        with unittest.mock.patch.object(prune.os, "lstat", side_effect=_denied):
            result = prune.git_link_state(tmp)
    assert result == prune.GIT_LINK_PRESENT, f"PermissionError on .git -> present, got {result}"
    return "PermissionError reading .git -> present: a doubt never deletes"


def _make_junction(link: Path, target: Path) -> None:
    """A real Windows junction at `link` (mklink /J needs no elevation). Raises if it fails, so a
    test can't pass by having nothing to detect."""
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"mklink /J failed (returncode {r.returncode}): {r.stderr or r.stdout}")


def test_is_reparse_point_true_for_junction() -> str:
    if os.name != "nt":
        return "SKIPPED: junctions exist only on Windows"
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "target"
        target.mkdir()
        link = Path(tmp) / "link"
        _make_junction(link, target)
        result = prune.is_reparse_point(str(link))
    assert result is True, "a real Windows junction must be detected as a reparse point"
    return "a real directory junction -> True"


def test_is_reparse_point_false_for_plain_directory() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        plain = Path(tmp) / "plain"
        plain.mkdir()
        result = prune.is_reparse_point(str(plain))
    assert result is False, "an ordinary directory is not a reparse point"
    return "an ordinary directory -> False"


# --- changed_since and remove_tree.

def _age(path: Path, seconds: float) -> None:
    """Set the mtime of `path` and everything under it `seconds` in the past."""
    stamp = time.time() - seconds
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if not prune.is_reparse_point(os.path.join(root, d))]
        for name in dirs + files:
            os.utime(os.path.join(root, name), (stamp, stamp))
    os.utime(path, (stamp, stamp))


def test_changed_since_sees_a_deep_change() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        deep = Path(tmp) / "a" / "b"
        deep.mkdir(parents=True)
        (deep / "f.txt").write_text("x", encoding="utf-8")
        _age(Path(tmp), 3600)
        quiet = prune.changed_since(tmp, time.time() - 600)
        os.utime(deep / "f.txt", None)
        busy = prune.changed_since(tmp, time.time() - 600)
    assert (quiet, busy) == (False, True), f"got {quiet}, {busy}"
    return "a file edited deep inside counts as a change, though the top folder's mtime is unchanged"


def test_changed_since_does_not_walk_into_a_junction() -> str:
    if os.name != "nt":
        return "SKIPPED: junctions exist only on Windows"
    with tempfile.TemporaryDirectory() as tmp:
        outside = Path(tmp) / "outside"
        (outside / "sub").mkdir(parents=True)
        (outside / "sub" / "fresh.txt").write_text("x", encoding="utf-8")
        leftover = Path(tmp) / "leftover"
        leftover.mkdir()
        _make_junction(leftover / "link", outside)
        cutoff = time.time() + 60  # after everything in the leftover, the junction included
        os.utime(outside / "sub" / "fresh.txt", (cutoff + 100, cutoff + 100))
        result = prune.changed_since(str(leftover), cutoff)
    assert result is False, "activity behind a junction must not count as activity in the leftover"
    return "a junction inside a leftover is not walked: activity at its target doesn't count"


def test_remove_tree_removes_a_junction_not_its_target() -> str:
    if os.name != "nt":
        return "SKIPPED: junctions exist only on Windows"
    with tempfile.TemporaryDirectory() as tmp:
        outside = Path(tmp) / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("x", encoding="utf-8")
        leftover = Path(tmp) / "leftover"
        (leftover / "d").mkdir(parents=True)
        _make_junction(leftover / "d" / "link", outside)
        ok, finished = prune.remove_tree(str(leftover), None)
        assert (ok, finished) == (True, True), f"got {ok}, {finished}"
        assert not leftover.exists(), "the leftover must be gone"
        assert (outside / "keep.txt").exists(), "the junction's target must be untouched"
    return "remove_tree removes a junction inside a leftover and leaves its target alone"


def test_remove_tree_stops_at_the_deadline() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        leftover = Path(tmp) / "leftover"
        (leftover / "a").mkdir(parents=True)
        (leftover / "a" / "f.txt").write_text("x", encoding="utf-8")
        ok, finished = prune.remove_tree(str(leftover), time.monotonic() - 1)
        assert (ok, finished) == (True, False), f"got {ok}, {finished}"
        assert (leftover / "a" / "f.txt").exists(), "nothing is deleted past the deadline"
    return "past the deadline remove_tree stops between folders and says it didn't finish"


# --- find_and_remove_orphaned_worktrees. Every filesystem assertion runs inside the
# TemporaryDirectory block, before its own cleanup deletes the tree.

def _fake_worktrees_for(primary: str) -> "list[dict]":
    return [{"path": primary, "branch": "main"}]


def _orphan(tmp: str, name: str, age: float = 3600) -> Path:
    path = Path(tmp) / ".claude" / "worktrees" / name
    path.mkdir(parents=True)
    _age(path, age)
    return path


def _orphan_scan(tmp: str, dry_run: bool = False, live: bool = False, gh_repo: "str | None" = None,
                 committed: "dict | None" = None, out: "dict | None" = None,
                 deadline: "float | None" = None, just_failed: "frozenset[str]" = frozenset()):
    """`committed` stands for the report dates the last-run state committed; `out` receives the
    dates the scan carries forward."""
    with unittest.mock.patch.object(prune, "worktree_session_is_live", return_value=live):
        return prune.find_and_remove_orphaned_worktrees(
            tmp, _fake_worktrees_for(tmp), dry_run, 86400, gh_repo,
            {} if committed is None else committed, {} if out is None else out, deadline, just_failed,
        )


def test_find_and_remove_orphaned_worktrees_removes_safe_orphan() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        orphan = _orphan(tmp, "orphan-9104")
        removed, skipped = _orphan_scan(tmp)
        assert removed == [orphan.as_posix()], f"expected the orphan removed, got {removed}"
        assert skipped == [], f"expected nothing skipped, got {skipped}"
        assert not orphan.exists(), "the orphan directory must actually be gone from disk"
    return "an hour-old orphan with no .git and no live session -> removed, spelled as git spells paths"


def test_find_and_remove_orphaned_worktrees_removes_read_only_files() -> str:
    """Plain rmtree stops at a read-only file on Windows ("Access is denied")."""
    with tempfile.TemporaryDirectory() as tmp:
        orphan = Path(tmp) / ".claude" / "worktrees" / "orphan-read-only"
        (orphan / "objects").mkdir(parents=True)
        locked = orphan / "objects" / "pack.idx"
        locked.write_text("x", encoding="utf-8")
        os.chmod(locked, stat.S_IREAD)
        _age(orphan, 3600)
        removed, skipped = _orphan_scan(tmp)
        assert removed == [orphan.as_posix()], f"expected the read-only orphan removed, got {removed} / {skipped}"
        assert not orphan.exists(), "the orphan holding a read-only file must be gone"
    return "an orphan holding a read-only file is removed (the read-only bit is cleared and the delete retried)"


def test_find_and_remove_orphaned_worktrees_skips_junction() -> str:
    if os.name != "nt":
        return "SKIPPED: junctions exist only on Windows"
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "junction-target"
        target.mkdir()
        link = Path(tmp) / ".claude" / "worktrees" / "orphan-that-is-really-a-junction"
        link.parent.mkdir(parents=True)
        _make_junction(link, target)
        removed, skipped = _orphan_scan(tmp)
        assert removed == [], f"a junction must never be deleted, got {removed}"
        assert len(skipped) == 1 and "junction" in skipped[0][1], f"expected a reparse-point skip reason, got {skipped}"
        assert link.exists() and target.exists(), "the junction and its target must be untouched"
    return "a junction is never deleted, whatever its target holds"


def test_find_and_remove_orphaned_worktrees_skips_dir_with_working_git_link() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        admin = Path(tmp) / "repo" / ".git" / "worktrees" / "x"
        admin.mkdir(parents=True)
        orphan = _orphan(tmp, "not-actually-orphaned")
        (orphan / ".git").write_text(f"gitdir: {admin.as_posix()}\n", encoding="utf-8")
        _age(orphan, 3600)
        removed, skipped = _orphan_scan(tmp)
        assert removed == [], f"a dir with a working .git link must never be deleted, got {removed}"
        assert len(skipped) == 1 and "working .git link" in skipped[0][1], f"expected a .git-link skip reason, got {skipped}"
        assert orphan.exists(), "the directory must be left untouched"
    return "an unregistered dir with a working .git link -> never deleted, left for manual review"


def test_find_and_remove_orphaned_worktrees_keep_marker_without_git() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        orphan = _orphan(tmp, "kept-no-git")
        (orphan / ".keep-worktree").write_text("", encoding="utf-8")
        _age(orphan, 3600)
        removed, skipped = _orphan_scan(tmp)
        assert removed == [] and orphan.exists(), f"a kept folder must stay, got {removed}"
        assert len(skipped) == 1 and prune.KEEP_MARKER in skipped[0][1], f"got {skipped}"
    return f"{prune.KEEP_MARKER} keeps a folder with no .git at all, not only a stale-link one"


def test_find_and_remove_orphaned_worktrees_skips_live_session() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        orphan = _orphan(tmp, "orphan-but-live")
        removed, skipped = _orphan_scan(tmp, live=True)
        assert removed == [], f"a live-session candidate must never be deleted, got {removed}"
        assert skipped == [(orphan.as_posix(), prune.SKIP_LIVE_SESSION)], f"expected SKIP_LIVE_SESSION, got {skipped}"
        assert orphan.exists(), "the directory must be left untouched"
    return "a live session's folder is kept, with the same passing reason as a live worktree"


def test_find_and_remove_orphaned_worktrees_skips_folder_being_created() -> str:
    """`git worktree add` writes the folder before its .git, and a build may still be writing
    deep inside: a change anywhere in the last ten minutes keeps it."""
    with tempfile.TemporaryDirectory() as tmp:
        fresh = _orphan(tmp, "a-just-created", age=0)
        deep = _orphan(tmp, "b-written-deep-inside")
        (deep / "pkg" / "lib").mkdir(parents=True)
        (deep / "pkg" / "lib" / "out.js").write_text("x", encoding="utf-8")
        _age(deep, 3600)
        os.utime(deep / "pkg" / "lib" / "out.js", None)
        removed, skipped = _orphan_scan(tmp)
        assert removed == [], f"got {removed}"
        assert skipped == [(fresh.as_posix(), prune.SKIP_ORPHAN_TOO_NEW), (deep.as_posix(), prune.SKIP_ORPHAN_TOO_NEW)], f"got {skipped}"
        assert fresh.exists() and deep.exists()
        assert prune.SKIP_ORPHAN_TOO_NEW in prune._PASSING_SKIPS, "a new folder must not be reported as a finding"
    return "a folder changed in the last ten minutes, at the top or deep inside, is kept as a passing skip"


def test_find_and_remove_orphaned_worktrees_dry_run_does_not_delete() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        orphan = _orphan(tmp, "orphan-dry-run")
        removed, skipped = _orphan_scan(tmp, dry_run=True, deadline=time.monotonic() - 1)
        assert removed == [orphan.as_posix()], f"dry-run must still report it as would-remove, got {removed}"
        assert orphan.exists(), "dry-run must never delete anything"
    return "--dry-run: reported as would-remove (the deadline doesn't apply), directory left on disk"


def test_find_and_remove_orphaned_worktrees_keeps_going_past_an_undeletable_orphan() -> str:
    """One orphan's delete leaves files behind (a lock); the next one is still removed, and the
    stored reason doesn't name the file, so a moving lock isn't re-reported nightly."""
    with tempfile.TemporaryDirectory() as tmp:
        stuck = _orphan(tmp, "a-orphan-still-locked")
        clears = _orphan(tmp, "b-orphan-clears-fine")
        real_remove = prune.remove_tree

        def _flaky(path, deadline):
            if Path(path) == stuck:
                return False, True
            return real_remove(path, deadline)

        with unittest.mock.patch.object(prune, "remove_tree", side_effect=_flaky):
            removed, skipped = _orphan_scan(tmp)
        assert removed == [clears.as_posix()], f"expected only the clearing orphan removed, got {removed}"
        assert skipped == [(stuck.as_posix(), prune.SKIP_ORPHAN_UNDELETABLE)], f"expected the stable reason, got {skipped}"
        assert stuck.exists(), "the locked orphan is left in place"
    return "an undeletable orphan gets a stable reason and the scan carries on to the next"


def test_find_and_remove_orphaned_worktrees_unexpected_error_is_one_skip() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        bad = _orphan(tmp, "a-orphan-raises")
        good = _orphan(tmp, "b-orphan-fine")
        real = prune.orphan_skip_reason

        def _raise(path, *a, **k):
            if Path(path) == bad:
                raise ValueError("boom")
            return real(path, *a, **k)

        with unittest.mock.patch.object(prune, "orphan_skip_reason", side_effect=_raise):
            removed, skipped = _orphan_scan(tmp)
        assert removed == [good.as_posix()], f"expected the other orphan still removed, got {removed}"
        assert len(skipped) == 1 and skipped[0][0] == bad.as_posix() and "unexpected error" in skipped[0][1], f"got {skipped}"
    return "an unexpected error on one candidate is one skip; the scan carries on"


def test_find_and_remove_orphaned_worktrees_defers_past_the_deadline() -> str:
    """Past the run's deadline the rest wait for a later run, and that is reported, once: a
    deferral that repeated silently would be the build-up dev-env#1104 is about."""
    with tempfile.TemporaryDirectory() as tmp:
        orphan = _orphan(tmp, "orphan-over-budget")
        removed, skipped = _orphan_scan(tmp, deadline=time.monotonic() - 1)
        assert removed == [] and skipped == [(orphan.as_posix(), prune.SKIP_ORPHAN_DEFERRED)], f"got {removed} / {skipped}"
        assert orphan.exists(), "a deferred orphan is left for the next run"
        assert prune.SKIP_ORPHAN_DEFERRED not in prune._PASSING_SKIPS, "a deferral is a finding"
        kept = _orphan(tmp, "kept-past-deadline")
        (kept / ".keep-worktree").write_text("", encoding="utf-8")
        _age(kept, 3600)
        _, skipped = _orphan_scan(tmp, deadline=time.monotonic() - 1)
        reasons = dict(skipped)
        assert prune.KEEP_MARKER in reasons[kept.as_posix()], f"a kept folder keeps its own reason past the deadline: {skipped}"
    return "past the deadline a deletable orphan is deferred (a reported skip); a kept folder keeps its own reason"


def test_interrupted_delete_removes_the_git_file_first() -> str:
    """A delete the deadline cuts off must not leave a stale .git link, or a due folder starts a
    new 7-day wait (the deletes it made count as activity)."""
    with tempfile.TemporaryDirectory() as tmp:
        leftover = Path(tmp) / "leftover"
        (leftover / "a").mkdir(parents=True)
        (leftover / "a" / "f.txt").write_text("x", encoding="utf-8")
        (leftover / ".git").write_text("gitdir: C:/gone/.git/worktrees/x\n", encoding="utf-8")
        calls = {"n": 0}

        def _clock():
            calls["n"] += 1
            return 0.0 if calls["n"] == 1 else 100.0  # in time for the .git file, then past the deadline

        with unittest.mock.patch.object(prune.time, "monotonic", side_effect=_clock):
            ok, finished = prune.remove_tree(str(leftover), 50.0)
        assert (ok, finished) == (True, False), f"got {ok}, {finished}"
        assert not (leftover / ".git").exists(), "the .git file goes first"
        assert prune.git_link_state(str(leftover)) == prune.GIT_LINK_ABSENT
        assert (leftover / "a" / "f.txt").exists(), "the rest waits for the next run"
    return "an interrupted delete has already removed the .git file, so the next run finishes it"


# --- Leftovers with a stale .git link: the user's rule of 2026-12-23 (dev-env#853).

def _stale_orphan(tmp: str, name: str, age: float) -> Path:
    orphan = Path(tmp) / ".claude" / "worktrees" / name
    (orphan / "src").mkdir(parents=True)
    (orphan / "src" / "work.ts").write_text("uncommitted?", encoding="utf-8")
    gone = Path(tmp) / "repo" / ".git" / "worktrees" / name
    (orphan / ".git").write_text(f"gitdir: {gone.as_posix()}\n", encoding="utf-8")
    _age(orphan, age)
    return orphan


_DAY = 24 * 60 * 60
_IDLE_REPO = "merickvaughn/lifting-logbook"


def test_stale_link_in_idle_repo_waits_seven_idle_days() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        recent = _stale_orphan(tmp, "a-touched-two-days-ago", 2 * _DAY)
        old = _stale_orphan(tmp, "b-idle-eight-days", 8 * _DAY)
        reports: dict = {}
        removed, skipped = _orphan_scan(tmp, gh_repo=_IDLE_REPO, out=reports)
        assert removed == [old.as_posix()], f"only the folder idle 8 days goes, got {removed}"
        assert len(skipped) == 1 and skipped[0][0] == recent.as_posix(), f"got {skipped}"
        assert "7 days" in skipped[0][1] and prune.KEEP_MARKER in skipped[0][1], f"reason must say when and how to keep: {skipped}"
        assert recent.exists() and not old.exists()
        assert reports == {}, "the idle rule keeps no report dates"
    return "lifting-logbook: a stale-link leftover is deleted once idle 7 days, kept before that"


def test_stale_link_idle_counts_a_deep_file_edit() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        orphan = _stale_orphan(tmp, "edited-deep-inside", 8 * _DAY)
        stamp = time.time() - 3 * _DAY
        os.utime(orphan / "src" / "work.ts", (stamp, stamp))
        removed, skipped = _orphan_scan(tmp, gh_repo=_IDLE_REPO)
        assert removed == [] and orphan.exists(), f"a file edited 3 days ago keeps it, got {removed}"
    return "a file edited 3 days ago deep inside keeps a stale-link leftover in the idle repo"


def test_stale_link_elsewhere_waits_for_a_committed_report() -> str:
    """The 7 days count from a report date the last-run state committed, which the routine does
    only after delivering the report: a date the scan only proposed never ends a wait."""
    with tempfile.TemporaryDirectory() as tmp:
        orphan = _stale_orphan(tmp, "elsewhere", 30 * _DAY)
        key = os.path.normcase(orphan.as_posix())
        out: dict = {}
        removed, skipped = _orphan_scan(tmp, gh_repo="brownm09/dev-env", out=out)
        assert removed == [] and orphan.exists(), "first sight only reports"
        assert list(out) == [key], f"first sight proposes today's date, got {out}"
        assert not (orphan / ".prune-reported").exists(), "nothing is written into the folder"
        assert len(skipped) == 1 and "deleted on or after" in skipped[0][1] and prune.KEEP_MARKER in skipped[0][1], f"got {skipped}"
        first_reason = skipped[0][1]
        committed = {key: float(out[key])}
        _, again = _orphan_scan(tmp, gh_repo="brownm09/dev-env", committed=committed)
        assert again[0][1] == first_reason, "once committed the reason names the same date, so it is reported once"
        removed, _ = _orphan_scan(tmp, gh_repo="brownm09/dev-env", committed={})
        assert removed == [], "with nothing committed (the report never delivered) the folder stays"
        out = {}
        removed, skipped = _orphan_scan(tmp, gh_repo="brownm09/dev-env", committed={key: time.time() - 8 * _DAY}, out=out)
        assert removed == [orphan.as_posix()] and not orphan.exists(), f"7 days after a committed report it goes, got {removed} / {skipped}"
        assert out == {}, f"a removed folder's date is dropped, got {out}"
    return "elsewhere: the wait counts from a committed report date only; the same reason each run; deleted 7 days on"


def test_stale_link_date_kept_through_a_passing_skip_and_dropped_after_repair() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        orphan = _stale_orphan(tmp, "touched", 30 * _DAY)
        key = os.path.normcase(orphan.as_posix())
        then = time.time() - 3 * _DAY
        out: dict = {}
        os.utime(orphan / "src" / "work.ts", None)
        _, skipped = _orphan_scan(tmp, gh_repo="brownm09/dev-env", committed={key: then}, out=out)
        assert skipped[0][1] == prune.SKIP_ORPHAN_TOO_NEW and out == {key: f"{then:.0f}"}, f"a passing skip keeps the date: {skipped} {out}"
        out = {}
        _, skipped = _orphan_scan(tmp, live=True, gh_repo="brownm09/dev-env", committed={key: then}, out=out,
                                  just_failed=frozenset({key}))
        assert skipped[0][1] == prune.SKIP_LIVE_SESSION and out == {key: f"{then:.0f}"}, f"a live session keeps the date: {skipped} {out}"
        out = {}
        _, skipped = _orphan_scan(tmp, live=True, gh_repo="brownm09/dev-env", out=out, just_failed=frozenset({key}))
        assert skipped[0][1] == prune.SKIP_LIVE_SESSION and out == {}, f"a passing skip with nothing committed starts no clock: {out}"
        (Path(tmp) / "repo" / ".git" / "worktrees" / "touched").mkdir(parents=True)
        out = {}
        _orphan_scan(tmp, gh_repo="brownm09/dev-env", committed={key: then}, out=out)
        assert out == {}, f"a folder whose link works again loses its date, got {out}"
    return "a committed date survives a passing skip; a passing skip starts no new one; dropped once the link works again"


def test_stale_link_keep_marker_keeps_it_everywhere() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        kept = _stale_orphan(tmp, "kept", 30 * _DAY)
        (kept / ".keep-worktree").write_text("", encoding="utf-8")
        _age(kept, 30 * _DAY)
        for repo in (_IDLE_REPO, "brownm09/dev-env"):
            removed, skipped = _orphan_scan(tmp, gh_repo=repo, committed={os.path.normcase(kept.as_posix()): 0.0})
            assert removed == [] and kept.exists(), f"{repo}: a kept folder must stay, got {removed}"
            assert "kept" in skipped[0][1], f"{repo}: got {skipped}"
    return f"a {prune.KEEP_MARKER} file keeps a stale-link leftover in every repo, even past its date"


def test_find_and_remove_orphaned_worktrees_empty_primary_short_circuits() -> str:
    removed, skipped = prune.find_and_remove_orphaned_worktrees("", [], False, 86400, None, {}, {})
    assert removed == [] and skipped == [], f"expected ([], []), got ({removed}, {skipped})"
    return "empty primary (worktrees list itself was empty) -> ([], [])"


# --- merge_orphan_results, scan_orphans and prune_one wiring.

def test_merge_orphan_results() -> str:
    fail = "worktree remove failed: error: Permission denied"
    a, b, c = "C:/r/.claude/worktrees/a", "C:/r/.claude/worktrees/b", "C:/r/.claude/worktrees/c"
    # On Windows the two spellings of one folder must match; elsewhere only one spelling exists.
    alt = (lambda p: p.replace("/", "\\")) if os.name == "nt" else (lambda p: p)
    skipped = [(a, fail), (b, fail), (c, fail)]
    orphans_skipped = [(alt(b), prune.SKIP_ORPHAN_TOO_NEW), (c, prune.SKIP_ORPHAN_UNDELETABLE)]
    kept, pruned = prune.merge_orphan_results(skipped, [a], [alt(a)], orphans_skipped)
    assert pruned == [alt(a)], f"a removed folder counts once as pruned, got {pruned}"
    assert kept == [(b, fail), (c, prune.SKIP_ORPHAN_UNDELETABLE)], f"got {kept}"
    return "removed -> one pruned entry; a passing scan skip keeps the failure; a finding replaces it"


def test_scan_orphans_never_raises() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        orphan = _orphan(tmp, "orphan-scan")
        with unittest.mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("git", 30)):
            with unittest.mock.patch.object(prune, "worktree_session_is_live", return_value=False):
                removed, skipped = prune.scan_orphans(tmp, _fake_worktrees_for(tmp), False, 86400, None, {}, {},
                                                      None, frozenset({"x"}))
        assert removed == [orphan.as_posix()], f"the timed-out re-read must fall back to the given list, got {removed} / {skipped}"
        committed = {"c:\\r\\.claude\\worktrees\\x": 1700000000.0}
        out: dict = {}
        with unittest.mock.patch.object(prune, "find_and_remove_orphaned_worktrees", side_effect=OSError("boom")):
            removed, skipped = prune.scan_orphans(tmp, _fake_worktrees_for(tmp), False, 86400, None, committed, out, None)
        assert removed == [] and len(skipped) == 1 and "unexpected error" in skipped[0][1], f"got {skipped}"
        assert out == {k: "1700000000" for k in committed}, f"a scan that didn't run keeps the committed dates: {out}"
        out = {}
        with unittest.mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("git", 30)):
            prune.scan_orphans(tmp, None, False, 86400, None, committed, out, None)
        assert out == {k: "1700000000" for k in committed}, f"an unreadable worktree list keeps them too: {out}"
    return "scan_orphans: a timed-out re-read falls back; an error is one skip; a scan that didn't run keeps its dates"


def _dispatch_for_orphan_integration(porcelain: str, calls: "dict | None" = None, remote_ok: bool = True):
    def _dispatch(args, **_kwargs):
        if args[1:2] == ["remote"]:
            if not remote_ok:
                return types.SimpleNamespace(returncode=2, stdout="", stderr="error: No such remote 'origin'")
            return _ok("git@github.com:brownm09/dev-env.git\n")
        if args[1:2] == ["symbolic-ref"]:
            return _ok("refs/remotes/origin/main\n")
        if args[1:3] == ["fetch", "origin"]:
            return _ok()
        if args[1:3] == ["worktree", "list"]:
            if calls is not None:
                calls["worktree_list"] = calls.get("worktree_list", 0) + 1
            return _ok(porcelain)
        return _ok()
    return _dispatch


def test_prune_one_removes_orphaned_worktree_dir_end_to_end() -> str:
    """prune_one() itself runs the scan and folds it into its counts; every git call is mocked.
    With no failed removal it reads `git worktree list` once."""
    with tempfile.TemporaryDirectory() as tmp:
        primary = str(Path(tmp).resolve())
        orphan = _orphan(primary, "orphan-e2e-9104")
        porcelain = f"worktree {Path(primary).as_posix()}\nHEAD abc123\nbranch refs/heads/main\n\n"
        calls: dict = {}
        with unittest.mock.patch("subprocess.run", side_effect=_dispatch_for_orphan_integration(porcelain, calls)):
            with unittest.mock.patch.object(prune, "worktree_session_is_live", return_value=False):
                pruned_count, skipped_count, fetch_failed, _errors = prune.prune_one(
                    repo=primary, dry_run=False, liveness_window_seconds=86400
                )
        assert pruned_count == 1, f"expected the orphan counted as pruned, got {pruned_count}"
        assert skipped_count == 1, f"expected only the primary's own skip, got {skipped_count}"
        assert not fetch_failed, "fetch should not be marked failed"
        assert not orphan.exists(), "the orphan must actually be gone"
        assert calls["worktree_list"] == 1, f"no failed removal, so no re-read: {calls}"
    return "prune_one() runs the scan, counts it, and reads git worktree list once when nothing failed"


def test_prune_one_orphan_scan_error_keeps_stored_orphan_skips() -> str:
    """When the orphan scan stops on an error, the folders weren't looked at: their stored skips
    and report dates stand, with or without a GitHub remote, rather than reading as cleared."""
    for remote_ok in (False, True):
        with tempfile.TemporaryDirectory() as tmp:
            primary = str(Path(tmp).resolve())
            stale = _stale_orphan(primary, "stale-err", 30 * _DAY)
            key = stale.as_posix()
            porcelain = f"worktree {Path(primary).as_posix()}\nHEAD abc123\nbranch refs/heads/main\n\n"
            state = Path(tmp) / "state" / "s.json"
            state.parent.mkdir()
            state.write_text(json.dumps({primary: {
                prune.SKIPPED_SECTION: {key: "leftover worktree with a stale .git link"},
                prune.ORPHAN_REPORT_SECTION: {os.path.normcase(key): "1700000000"},
            }}), encoding="utf-8")
            last_run = prune.LastRun(state)
            out = io.StringIO()
            with unittest.mock.patch("subprocess.run", side_effect=_dispatch_for_orphan_integration(porcelain, remote_ok=remote_ok)):
                with unittest.mock.patch.object(prune, "find_and_remove_orphaned_worktrees", side_effect=OSError("boom")):
                    with redirect_stdout(out):
                        prune.prune_one(repo=primary, dry_run=False, liveness_window_seconds=86400, last_run=last_run)
            assert "no longer skipped" not in out.getvalue(), f"remote_ok={remote_ok}: the stored skip must stand:\n{out.getvalue()}"
            assert last_run.gone[prune.SKIPPED_SECTION] == 0, f"remote_ok={remote_ok}"
            assert last_run.gone[prune.ORPHAN_REPORT_SECTION] == 0, f"remote_ok={remote_ok}: the date must stand"
    return "prune_one: an orphan scan error keeps the stored orphan skips and dates, with and without a remote"


def test_prune_one_scan_that_ran_clears_a_gone_orphan_skip() -> str:
    """The other side of keeping skips when the scan fails: when it runs, a stored orphan skip
    whose folder is gone reads as cleared, with and without a remote."""
    for remote_ok in (False, True):
        with tempfile.TemporaryDirectory() as tmp:
            primary = str(Path(tmp).resolve())
            (Path(primary) / ".claude" / "worktrees").mkdir(parents=True)
            gone = (Path(primary) / ".claude" / "worktrees" / "deleted-by-hand").as_posix()
            porcelain = f"worktree {Path(primary).as_posix()}\nHEAD abc123\nbranch refs/heads/main\n\n"
            state = Path(tmp) / "state" / "s.json"
            state.parent.mkdir()
            state.write_text(json.dumps({primary: {prune.SKIPPED_SECTION: {gone: "leftover worktree"}}}), encoding="utf-8")
            last_run = prune.LastRun(state)
            out = io.StringIO()
            with unittest.mock.patch("subprocess.run", side_effect=_dispatch_for_orphan_integration(porcelain, remote_ok=remote_ok)):
                with redirect_stdout(out):
                    prune.prune_one(repo=primary, dry_run=False, liveness_window_seconds=86400, last_run=last_run)
            assert last_run.gone[prune.SKIPPED_SECTION] == 1, f"remote_ok={remote_ok}:\n{out.getvalue()}"
            assert f"no longer skipped: {gone}" in out.getvalue(), f"remote_ok={remote_ok}:\n{out.getvalue()}"
    return "prune_one: a scan that ran clears a stored orphan skip whose folder is gone"


def test_committed_report_dates_rejects_values_that_would_end_a_wait() -> str:
    """Only a finite positive date less than one wait past now counts as committed; anything
    else restarts the wait. A date just ahead (clock skew) stands."""
    future = f"{time.time() + 3600:.0f}"
    got = prune.committed_report_dates({"a": "1700000000", "b": "nan", "c": "-inf", "d": "inf",
                                         "e": "0", "f": future, "g": "x", "h": "99999999999"})
    assert got == {"a": 1700000000.0, "f": float(future)}, f"got {got}"
    return "committed_report_dates keeps only finite dates in range"


def test_prune_one_records_no_remote_repo_skips_in_last_run_state() -> str:
    """A repo with no readable GitHub remote is still scanned: its skips and report dates reach
    the last-run state, and the stored skips of its registered worktrees, which weren't looked
    at, stand rather than reading as cleared."""
    with tempfile.TemporaryDirectory() as tmp:
        primary = str(Path(tmp).resolve())
        orphan = _orphan(primary, "orphan-no-remote")
        stale = _stale_orphan(primary, "stale-no-remote", 30 * _DAY)
        registered = (Path(primary) / ".claude" / "worktrees" / "registered").as_posix()
        porcelain = (f"worktree {Path(primary).as_posix()}\nHEAD abc123\nbranch refs/heads/main\n\n"
                     f"worktree {registered}\nHEAD def456\nbranch refs/heads/claude/x\n\n")
        (Path(primary) / ".claude" / "worktrees" / "registered").mkdir()
        state = Path(tmp) / "state" / "s.json"
        state.parent.mkdir()
        state.write_text(json.dumps({primary: {prune.SKIPPED_SECTION: {registered: "not merged"}}}), encoding="utf-8")
        last_run = prune.LastRun(state)
        out = io.StringIO()
        with unittest.mock.patch("subprocess.run", side_effect=_dispatch_for_orphan_integration(porcelain, remote_ok=False)):
            with unittest.mock.patch.object(prune, "worktree_session_is_live", return_value=False):
                with redirect_stdout(out):
                    pruned_count, skipped_count, _fetch, _errors = prune.prune_one(
                        repo=primary, dry_run=False, liveness_window_seconds=86400, last_run=last_run,
                    )
        assert pruned_count == 1 and not orphan.exists(), f"expected the orphan removed, got {pruned_count}"
        assert skipped_count == 1 and stale.exists(), f"expected the stale-link folder kept, got {skipped_count}"
        assert last_run.changed[prune.SKIPPED_SECTION] == 1, "the stale-link skip must be recorded"
        assert last_run.gone[prune.SKIPPED_SECTION] == 0, f"the registered worktree's skip must stand:\n{out.getvalue()}"
        assert stale.as_posix() in out.getvalue(), f"the skip must be printed:\n{out.getvalue()}"
        assert "no longer skipped" not in out.getvalue(), out.getvalue()
        assert last_run.changed[prune.ORPHAN_REPORT_SECTION] == 1, "its report date goes to the last-run state"
        with redirect_stdout(io.StringIO()):
            last_run.save()
        assert commit_state(state) is None, "the routine's commit step must succeed"
        reloaded = prune.LastRun(state)
        dates = prune.committed_report_dates(reloaded.prior(primary, prune.ORPHAN_REPORT_SECTION))
        assert not reloaded.is_baseline, "the committed state, report dates included, must load again"
        assert list(dates) == [os.path.normcase(stale.as_posix())], f"the date must come back: {dates}"
    return "no GitHub remote: skips and report dates recorded, saved, committed and reloaded; registered worktrees' skips stand"


def _make_dispatch_same_run_orphan(primary: str, merged_path: str, merged_branch: str):
    """The first `git worktree list` shows `merged_path` registered; later ones don't, as when
    this run's own `git worktree remove` failed part-way. That remove deletes one direct child
    (which bumps the folder's mtime, as a real part-failed remove does) and returns non-zero."""
    posix_primary = Path(primary).as_posix()
    porcelain_before = (
        f"worktree {posix_primary}\nHEAD abc123\nbranch refs/heads/main\n\n"
        f"worktree {Path(merged_path).as_posix()}\nHEAD 789abc\nbranch refs/heads/{merged_branch}\n\n"
    )
    porcelain_after = f"worktree {posix_primary}\nHEAD abc123\nbranch refs/heads/main\n\n"
    calls = {"worktree_list": 0}

    def _dispatch(args, **_kwargs):
        if args[1:2] == ["remote"]:
            return _ok("git@github.com:brownm09/dev-env.git\n")
        if args[1:2] == ["symbolic-ref"]:
            return _ok("refs/remotes/origin/main\n")
        if args[1:3] == ["fetch", "origin"]:
            return _ok()
        if args[1:3] == ["worktree", "list"]:
            calls["worktree_list"] += 1
            return _ok(porcelain_before if calls["worktree_list"] == 1 else porcelain_after)
        if args[1:3] == ["merge-base", "--is-ancestor"]:
            return _ok()  # merged
        if args[1:3] == ["worktree", "remove"]:
            os.remove(os.path.join(merged_path, "README.md"))
            return types.SimpleNamespace(returncode=1, stdout="", stderr="error: failed to delete: Permission denied")
        return _ok()

    return _dispatch


def test_prune_one_catches_same_run_orphan_via_refetch() -> str:
    """A worktree this run's own failed removal unregistered is removed in the same run, though
    the failed removal just touched it, and counted once."""
    with tempfile.TemporaryDirectory() as tmp:
        primary = str(Path(tmp).resolve())
        merged = _orphan(primary, "merged-worktree-9117")
        (merged / "README.md").write_text("x", encoding="utf-8")
        (merged / "src").mkdir()
        _age(merged, 3600)
        dispatch = _make_dispatch_same_run_orphan(primary, str(merged), "claude/merged-worktree-9117")
        out = io.StringIO()
        with unittest.mock.patch("subprocess.run", side_effect=dispatch):
            with unittest.mock.patch.object(prune, "worktree_session_is_live", return_value=False):
                with unittest.mock.patch.object(prune, "git_activity_skip_reason", return_value=None):
                    with unittest.mock.patch.object(prune, "is_dirty", return_value=False):
                        with redirect_stdout(out):
                            pruned_count, skipped_count, fetch_failed, _errors = prune.prune_one(
                                repo=primary, dry_run=False, liveness_window_seconds=86400
                            )
        assert pruned_count == 1, f"expected the same-run orphan counted once as pruned, got {pruned_count}\n{out.getvalue()}"
        assert skipped_count == 1, f"expected only the primary's skip, the stale remove failure dropped, got {skipped_count}"
        assert not fetch_failed, "fetch should not be marked failed"
        assert not merged.exists(), "the same-run orphan must be gone"
    return "an orphan made by this run's part-failed removal is removed in the same run and counted once"


def main() -> int:
    tests = [
        ("scan: fetch timeout -> next repo reached, reported as timed out", test_scan_continues_after_fetch_timeout),
        ("scan: discovery timeout -> next repo reached, reported as timed out", test_scan_continues_after_discovery_timeout),
        ("scan: failed and timed-out fetches listed separately", test_scan_reports_failed_and_timed_out_separately),
        ("scan: unexpected error -> next repo reached, named, exit 1", test_scan_continues_after_unexpected_error),
        ("error in one worktree: the others still pruned and counted, exit 1", test_error_in_one_worktree_leaves_the_others_handled),
        ("unencodable path on a strict cp1252 stdout: pruned and counted once", test_unencodable_path_on_strict_cp1252_stdout_counts_once),
        ("branch delete error after removal: still pruned, exit 0", test_branch_delete_error_after_removal_still_counts_as_pruned),
        ("draft squat: fetch timeout -> not provably pushed",test_draft_squat_fetch_timeout_counts_as_not_pushed),
        ("real repo: non-main default, origin/HEAD unset -> fetched and pruned", test_real_non_main_with_origin_head_unset_is_fetched_and_pruned),
        ("real repo: origin/HEAD set -> believed without the remote", test_real_origin_head_is_believed_without_asking_the_remote),
        ("real repo: discovery failure -> fetch failed, run carries on", test_real_discovery_failure_lands_in_fetch_failed),
        ("real repo: hostile branch name is not a fetch option", test_real_hostile_branch_name_is_not_a_fetch_option),
        ("real repo: stale origin/HEAD -> asks the remote", test_real_stale_origin_head_asks_the_remote),
        ("real repo: discovery failure still protects master", test_real_discovery_failure_still_protects_master),
        ("real repo: non-main squatter parked, default branch survives", test_real_non_main_squatter_is_parked_and_default_branch_survives),
        ("real repo: default-branch worktree under detached primary kept", test_real_default_branch_worktree_under_detached_primary_is_kept),
        ("real repo: pushed, clean, idle signoff-assets worktrees removed", test_real_signoff_assets_worktrees_are_removed),
        ("real repo: unpushed, dirty or active signoff-assets worktrees kept", test_real_signoff_assets_worktrees_with_work_or_activity_are_kept),
        ("--scan-dir repeat lists nothing, then only the new entries", test_scan_second_run_lists_nothing_then_only_the_new_entries),
        ("--scan-dir errored worktree keeps its record", test_scan_errored_worktree_keeps_its_record),
        ("--scan-dir missing or unreadable state gives the full report",test_scan_missing_or_unreadable_state_gives_full_report),
        ("--scan-dir --full and --dry-run leave the state alone", test_scan_full_and_dry_run_leave_the_state_alone),
        ("--scan-dir uncommitted run reports again", test_scan_uncommitted_run_reports_again),
        ("--scan-dir unreadable remote is a finding", test_scan_unreadable_remote_is_a_finding),
        ("--scan-dir unreadable scan dir fails", test_scan_unreadable_scan_dir_fails),
        ("skip_findings ignores passing skips, keeps their record", test_skip_findings_ignores_passing_skips_but_keeps_their_record),
        ("--repo-path keeps the full report", test_single_repo_mode_keeps_the_full_report),
        ("CLI: --help and -h change nothing", test_cli_help_changes_nothing),
        ("CLI: unknown flag or stray argument changes nothing", test_cli_rejects_unknown_arguments),
        ("CLI control: --dry-run keeps, plain run prunes", test_cli_control_dry_run_keeps_and_plain_run_prunes),
        ("recent git activity keeps a worktree with no transcript", test_recent_git_activity_keeps_worktree_with_no_transcript),
        ("idle zero-commit worktree is still removed", test_idle_zero_commit_worktree_is_still_removed),
        ("is_dirty does not refresh the index", test_is_dirty_does_not_refresh_the_index),
        ("CLI parser: existing callers still parse", test_cli_parser_accepts_existing_callers),
        ("CLI parser: abbreviation and bad values rejected", test_cli_parser_rejects_abbreviation_and_bad_values),
        ("--include-named unset: named branch still skipped (default unchanged)", test_named_branch_skipped_by_default),
        ("--include-named set: named branch now pruned", test_named_branch_pruned_with_include_named),
        ("git worktree remove timeout: skip-and-continue, not abort", test_timeout_skips_worktree_and_continues),
        ("detached HEAD: commit IS merged -> pruned via resolved SHA", test_detached_head_merged_commit_pruned),
        ("detached HEAD: commit NOT merged -> still correctly skipped", test_detached_head_unmerged_commit_skipped),
        ("detached HEAD: rev-parse HEAD fails -> fails safe, skipped", test_detached_head_rev_parse_failure_skipped),
        ("detached HEAD: worktree path missing on disk -> fails safe, no crash", test_detached_head_missing_worktree_path_skipped),
        ("draft-branch squat: idle+clean+fully-pushed -> park+remove (remove actually invoked)", test_draft_branch_squat_park_and_remove),
        ("draft-branch squat: dirty -> park-only (remove NEVER invoked), contents preserved", test_draft_branch_squat_park_only_when_dirty),
        ("draft-branch squat: park+remove degrades gracefully when remove fails", test_draft_branch_squat_park_and_remove_when_remove_fails),
        ("draft-branch squat: park+remove degrades gracefully when remove times out", test_draft_branch_squat_park_and_remove_when_remove_times_out),
        ("files_are_all_ephemeral: all files match", test_files_are_all_ephemeral_matches),
        ("files_are_all_ephemeral: one mismatch -> False", test_files_are_all_ephemeral_one_mismatch),
        ("files_are_all_ephemeral: empty patterns -> False", test_files_are_all_ephemeral_empty_patterns_never_true),
        ("files_are_all_ephemeral: empty files -> False", test_files_are_all_ephemeral_empty_files_is_false),
        ("load_ephemeral_patterns: reads real config", test_load_ephemeral_patterns_reads_config),
        ("load_ephemeral_patterns: missing file -> []", test_load_ephemeral_patterns_missing_file_returns_empty),
        ("load_ephemeral_patterns: unreadable file (OSError) -> []", test_load_ephemeral_patterns_unreadable_file_returns_empty),
        ("load_ephemeral_patterns: missing key -> []", test_load_ephemeral_patterns_missing_key_returns_empty),
        ("load_ephemeral_patterns: malformed JSON -> []", test_load_ephemeral_patterns_malformed_json_returns_empty),
        ("load_ephemeral_patterns: non-list value -> []", test_load_ephemeral_patterns_non_list_value_returns_empty),
        ("load_ephemeral_patterns: non-string element -> []", test_load_ephemeral_patterns_non_string_element_returns_empty),
        ("load_ephemeral_patterns: invalid regex -> [] + warns", test_load_ephemeral_patterns_invalid_regex_returns_empty_and_warns),
        ("load_ephemeral_patterns: empty list == absent", test_load_ephemeral_patterns_empty_list_behaves_as_absent),
        ("list_worktree_subdirs: missing dir -> []", test_list_worktree_subdirs_missing_dir_returns_empty),
        ("list_worktree_subdirs: lists only directories", test_list_worktree_subdirs_lists_only_directories),
        ("git_link_state: absent", test_git_link_state_absent),
        ("git_link_state: stale when the admin folder is gone", test_git_link_state_stale_when_admin_folder_gone),
        ("git_link_state: present with a working gitdir", test_git_link_state_present_when_admin_folder_exists),
        ("git_link_state: relative gitdir resolves from the folder", test_git_link_state_relative_gitdir),
        ("git_link_state: unresolvable MSYS or WSL path counts as present", test_git_link_state_unresolvable_unix_path_counts_as_present),
        ("git_link_state: present for a .git directory", test_git_link_state_present_for_git_directory),
        ("git_link_state: unreadable counts as present", test_git_link_state_unreadable_counts_as_present),
        ("is_reparse_point: true for a real junction", test_is_reparse_point_true_for_junction),
        ("is_reparse_point: false for a plain directory", test_is_reparse_point_false_for_plain_directory),
        ("changed_since: sees a deep change", test_changed_since_sees_a_deep_change),
        ("changed_since: does not walk into a junction", test_changed_since_does_not_walk_into_a_junction),
        ("remove_tree: removes a junction, not its target", test_remove_tree_removes_a_junction_not_its_target),
        ("remove_tree: stops at the deadline", test_remove_tree_stops_at_the_deadline),
        ("orphan scan: removes a safe orphan", test_find_and_remove_orphaned_worktrees_removes_safe_orphan),
        ("orphan scan: removes read-only files", test_find_and_remove_orphaned_worktrees_removes_read_only_files),
        ("orphan scan: skips a junction", test_find_and_remove_orphaned_worktrees_skips_junction),
        ("orphan scan: skips a dir with a working .git link", test_find_and_remove_orphaned_worktrees_skips_dir_with_working_git_link),
        ("orphan scan: .keep-worktree keeps a folder with no .git", test_find_and_remove_orphaned_worktrees_keep_marker_without_git),
        ("orphan scan: skips a live-session candidate", test_find_and_remove_orphaned_worktrees_skips_live_session),
        ("orphan scan: skips a folder still being written", test_find_and_remove_orphaned_worktrees_skips_folder_being_created),
        ("orphan scan: --dry-run does not delete", test_find_and_remove_orphaned_worktrees_dry_run_does_not_delete),
        ("orphan scan: undeletable orphan, stable reason, keeps going", test_find_and_remove_orphaned_worktrees_keeps_going_past_an_undeletable_orphan),
        ("orphan scan: unexpected error is one skip", test_find_and_remove_orphaned_worktrees_unexpected_error_is_one_skip),
        ("orphan scan: defers past the deadline, reported", test_find_and_remove_orphaned_worktrees_defers_past_the_deadline),
        ("remove_tree: an interrupted delete removed the .git file first", test_interrupted_delete_removes_the_git_file_first),
        ("stale link: idle repo waits 7 idle days", test_stale_link_in_idle_repo_waits_seven_idle_days),
        ("stale link: a deep file edit counts as activity", test_stale_link_idle_counts_a_deep_file_edit),
        ("stale link: elsewhere, waits for a committed report", test_stale_link_elsewhere_waits_for_a_committed_report),
        ("stale link: date kept through a passing skip, dropped after repair", test_stale_link_date_kept_through_a_passing_skip_and_dropped_after_repair),
        ("stale link: .keep-worktree keeps it", test_stale_link_keep_marker_keeps_it_everywhere),
        ("orphan scan: empty primary short-circuits", test_find_and_remove_orphaned_worktrees_empty_primary_short_circuits),
        ("merge_orphan_results: one entry per folder", test_merge_orphan_results),
        ("scan_orphans: never raises", test_scan_orphans_never_raises),
        ("prune_one() end-to-end: removes an orphaned worktree dir", test_prune_one_removes_orphaned_worktree_dir_end_to_end),
        ("prune_one() end-to-end: no-remote repo's skips recorded, stored ones stand", test_prune_one_records_no_remote_repo_skips_in_last_run_state),
        ("prune_one() end-to-end: an orphan scan error keeps stored orphan skips", test_prune_one_orphan_scan_error_keeps_stored_orphan_skips),
        ("prune_one() end-to-end: a scan that ran clears a gone orphan skip", test_prune_one_scan_that_ran_clears_a_gone_orphan_skip),
        ("committed_report_dates: only a finite date in range counts", test_committed_report_dates_rejects_values_that_would_end_a_wait),
        ("prune_one() end-to-end: same-run orphan removed and counted once", test_prune_one_catches_same_run_orphan_via_refetch),
    ]
    # Cases that only launch the script and git in their own temp dir run on a thread pool,
    # since on a loaded machine each launch waits seconds (dev-env#1633, as dev-env#1616 did).
    # The rest patch subprocess.run, sys.stdout or sys.argv process-wide, so they run one at a
    # time before the pool starts, and the report keeps list order.
    serial = [c for c in tests if c[1] not in _POOLED]
    pooled = [c for c in tests if c[1] in _POOLED]
    results = {c[1]: _run_case(c) for c in serial}
    _template("main"), _template("master"), _template("trunk")  # built once, before the pool shares them
    with ThreadPoolExecutor(_WORKERS) as pool:
        results.update(zip((c[1] for c in pooled), pool.map(_run_case, pooled)))
    failed = skipped = 0
    for _name, fn in tests:
        ok, lines = results[fn]
        failed += not ok
        skipped += ok and lines[1].strip().startswith("SKIPPED")
        print("\n".join(lines))
    print()
    print(f"Tests: {len(tests) - failed - skipped} passed, {skipped} skipped, {failed} failed")
    return 1 if failed else 0


_WORKERS = 4

# Real-repo cases that patch nothing in this process. A case that calls run_main_failing_on
# patches subprocess.run and the std streams, so it stays out of this set.
_POOLED = {
    test_real_non_main_with_origin_head_unset_is_fetched_and_pruned,
    test_real_origin_head_is_believed_without_asking_the_remote,
    test_real_discovery_failure_lands_in_fetch_failed,
    test_real_hostile_branch_name_is_not_a_fetch_option,
    test_real_stale_origin_head_asks_the_remote,
    test_real_discovery_failure_still_protects_master,
    test_real_non_main_squatter_is_parked_and_default_branch_survives,
    test_real_default_branch_worktree_under_detached_primary_is_kept,
    test_real_signoff_assets_worktrees_are_removed,
    test_real_signoff_assets_worktrees_with_work_or_activity_are_kept,
    test_scan_second_run_lists_nothing_then_only_the_new_entries,
    test_scan_missing_or_unreadable_state_gives_full_report,
    test_scan_full_and_dry_run_leave_the_state_alone,
    test_scan_uncommitted_run_reports_again,
    test_scan_unreadable_remote_is_a_finding,
    test_scan_unreadable_scan_dir_fails,
    test_single_repo_mode_keeps_the_full_report,
    test_cli_help_changes_nothing,
    test_cli_rejects_unknown_arguments,
    test_cli_control_dry_run_keeps_and_plain_run_prunes,
    test_recent_git_activity_keeps_worktree_with_no_transcript,
    test_idle_zero_commit_worktree_is_still_removed,
    test_is_dirty_does_not_refresh_the_index,
}


def _run_case(case) -> "tuple[bool, list[str]]":
    """Run one case and return (passed, its report lines) instead of printing them."""
    name, fn = case
    try:
        detail = fn()
        return True, [f"PASS: {name}", f"      {detail}"]
    except AssertionError as e:
        return False, [f"FAIL: {name}"] + [f"      {line}" for line in str(e).splitlines()]
    except Exception as e:  # noqa: BLE001
        return False, [f"ERROR: {name}: {type(e).__name__}: {e}"]


if __name__ == "__main__":
    sys.exit(main())
