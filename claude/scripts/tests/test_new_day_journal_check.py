#!/usr/bin/env python3
"""Unit tests for new-day-journal-check.py's day-rollover detection (ADR-119, dev-env#866).

The day-rollover check exists because every journal discovery path keys on BOTH halves of
`draft/<DATE>` + `sessions/*/<DATE>_*.stub.md`: `/journal-compose` resolves its source
branch from the date, and `daily-journal-compose` gates on
`show-ref --verify refs/remotes/origin/draft/${DATE} || exit 0`. A stub written onto a
branch named for a different day is therefore composed by nothing and reported by nothing,
*silently* — the failure that left 26 stubs across 5 dates uncomposed on `origin/main`.

These tests pin the two pure helpers behind that check:

  - `branch_date` — the `draft/<date>[-suffix]` name parse, including the documented
    `-recovery` suffix form, and rejection of anything that isn't a real date.
  - `mismatched_stub_paths` — deliberately ONE-SIDED: only a stub dated *after* the branch
    is the rollover failure. Older-dated stubs are branch-lineage artifacts that
    `stale_draft_artifacts`/`unmerged_draft_branches` already cover, and including them
    buried the 6 real hits under 27 unrelated ones on the first live run.

The git-reading helpers (`canonical_current_branch`, `branch_stub_paths`,
`branch_exists`, `canonical_is_dirty`) remain untested subprocess boundaries, matching
`check_pr_state` in `test_reconcile_open_prs.py`. Everything above them is covered:
`format_day_rollover` is pure, and `main()`'s worktree gating is driven end-to-end by
stubbing the module's own check functions and redirecting SCRATCH — no git, no network.

Check 5 (stale-canonical self-healing, ADR-119 Amendment 1 / dev-env#911) gets the same
pure-function coverage (`stale_canonical_recovery_decision` — named `_decision`, not
`format_*`, because unlike `format_day_rollover` a non-None return here ALSO authorizes the
actual checkout, not just advisory text), PLUS — unlike every other check in this file — a
set of real-repo end-to-end tests. Check 5 is the one check whose action mutates the
canonical (`git checkout main`) rather than only printing advice, so proving the single most
important safety property ("a dirty tree is never auto-touched") requires actually asserting
on a real repo's branch after the call, not just on a returned string. Those tests drive the
real `stale_canonical_recovery_message()` against a disposable throwaway git repo, borrowing
the init-a-real-repo fixture technique from this repo's closest analog for a mutating journal
hook, `test_journal_canonical_guard.py` — the only other test file in this family that
asserts on real post-call git state. One of the four (`test_stale_recovery_noop_when_just_checked_out`)
pins a real bug PR #912's own review caught: idle time must be measured from the last time
HEAD moved (checkout OR commit), never from the stale branch's own tip-commit time, or a
session that just legitimately checked the branch out finds idle_minutes already past
threshold at the instant of checkout — see `canonical_head_idle_minutes`'s docstring.

Usage:
    py -3 claude/scripts/tests/test_new_day_journal_check.py

Exit 0 = all pass.
"""

import atexit
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from _heartbeat_isolation import isolate_heartbeat

isolate_heartbeat()  # keep this file's hook fires out of the real heartbeat ledger (dev-env#1163)

# tests/ -> scripts/ -> claude/ -> repo root
REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "claude" / "scripts" / "new-day-journal-check.py"

# The script imports _winsubp / _hookutil (siblings in scripts/); make them resolvable.
sys.path.insert(0, str(SCRIPT.parent))

# Hyphenated filename — import by path rather than `import`.
_spec = importlib.util.spec_from_file_location("new_day_journal_check", SCRIPT)
assert _spec and _spec.loader, f"cannot load module spec from {SCRIPT}"
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)  # safe: main() is guarded by __main__

branch_date = mod.branch_date
mismatched_stub_paths = mod.mismatched_stub_paths
format_day_rollover = mod.format_day_rollover
summarize_by_project = mod.summarize_by_project
stale_canonical_recovery_decision = mod.stale_canonical_recovery_decision


def test_branch_date_parses_plain_and_suffixed() -> str:
    assert branch_date("draft/2026-07-21") == "2026-07-21"
    assert branch_date("draft/2026-07-21-recovery") == "2026-07-21", \
        "the documented -recovery form is still a dated draft branch"
    assert branch_date("draft/2026-05-09-lifting-logbook-s6") == "2026-05-09", \
        "arbitrary suffixes (these exist on the remote today) still parse"
    return "draft/<date> parses, with or without the documented suffix forms"


def test_branch_date_rejects_non_draft_and_non_dates() -> str:
    assert branch_date("main") is None
    assert branch_date("fix/866-day-rollover") is None
    assert branch_date("draft/not-a-date") is None
    assert branch_date("draft/2026-7-21") is None, "non-zero-padded is not the convention"
    assert branch_date("draft/") is None
    assert branch_date("draft/20260721") is None, "separators are required"
    return "main, feature branches, and malformed draft names yield None (no false rollover)"


def test_mismatched_stub_paths_flags_only_newer_dates() -> str:
    tree = [
        "sessions/dev-env/2026-07-21_040731.stub.md",        # same day — fine
        "sessions/dev-env/2026-07-22_123151.stub.md",        # NEWER — the rollover failure
        "sessions/career-playbook/2026-07-22_021500.stub.md",  # NEWER
        "sessions/lifting-logbook/2026-06-29_002505.stub.md",  # OLDER — lineage artifact
        "sessions/dev-env/2026-07-21_040731.manifest.jsonl",   # not a stub
        "sessions/dev-env/open-prs/770.json",                  # not a stub
        "sessions/meta/2026-07-20-some-composed-entry.md",     # composed doc, not a stub
    ]
    got = mismatched_stub_paths(tree, "2026-07-21")
    assert got == [
        "sessions/career-playbook/2026-07-22_021500.stub.md",
        "sessions/dev-env/2026-07-22_123151.stub.md",
    ], f"only newer-dated stubs, sorted; got {got}"
    return "only stubs dated after the branch are flagged — older ones are lineage, not rollover"


def test_mismatched_stub_paths_ignores_non_convention_names() -> str:
    tree = [
        "sessions/dev-env/2026-07-22-no-underscore.stub.md",  # no HHMMSS separator
        "sessions/dev-env/20260722_010101.stub.md",           # no date separators
        "sessions/dev-env/short.stub.md",                     # too short to carry a date
        "sessions/dev-env/2026-07-22_010101.stub.md",         # the one real match
    ]
    got = mismatched_stub_paths(tree, "2026-07-21")
    assert got == ["sessions/dev-env/2026-07-22_010101.stub.md"], \
        f"names compose's own glob would not match are not mismatches this check can speak to; got {got}"
    return "non-convention filenames are ignored — they are invisible to compose's glob anyway"


def test_mismatched_stub_paths_empty_when_branch_is_current() -> str:
    tree = [
        "sessions/dev-env/2026-07-22_123151.stub.md",
        "sessions/dev-env/2026-07-21_040731.stub.md",
    ]
    assert mismatched_stub_paths(tree, "2026-07-22") == [], \
        "on its own day's branch, an older stub is not a rollover finding"
    assert mismatched_stub_paths([], "2026-07-22") == [], "empty tree -> no findings"
    return "a branch on its own date reports nothing, and an empty tree does not crash"


# --- format_day_rollover: now pure, so the message itself is testable ---------
# (dev-env#873 review — the previous version hard-wired its git calls and could not be
# tested at all; none of the branches below had any coverage.)

TREE = [
    "sessions/dev-env/2026-07-21_040731.stub.md",
    "sessions/dev-env/2026-07-22_123151.stub.md",
    "sessions/career-playbook/2026-07-22_021500.stub.md",
    "sessions/lifting-logbook/2026-07-22_121303.stub.md",
]


def _msg(**kw):
    args = dict(
        branch="draft/2026-07-21",
        tree_paths=TREE,
        today="2026-07-22",
        today_branch_exists=False,
        canonical_dirty=False,
    )
    args.update(kw)
    return format_day_rollover(**args)


def test_format_day_rollover_silent_on_same_date_and_non_draft() -> str:
    assert _msg(branch="draft/2026-07-22") is None, "branch matching today must not fire"
    assert _msg(branch="main") is None, "a non-draft branch must not fire"
    assert _msg(branch="draft/nonsense") is None, "an unparseable draft name must not fire"
    return "no rollover reported when the branch is today's, not a draft, or unparseable"


def test_format_day_rollover_command_is_idempotent_when_branch_exists() -> str:
    """`checkout -b` fails when the branch already exists — and fails AFTER `checkout main`
    has moved the SHARED canonical, parking it on main for every concurrent session. When
    today's branch exists the advisory must switch to it instead of trying to create it."""
    fresh = _msg(today_branch_exists=False)
    assert "checkout -b draft/2026-07-22" in fresh, fresh
    assert "checkout main" in fresh

    exists = _msg(today_branch_exists=True)
    assert "checkout -b" not in exists, "must not try to re-create an existing branch"
    assert "checkout main" not in exists, "must not move the shared canonical to main"
    assert "checkout draft/2026-07-22" in exists, exists
    return "the recommended command matches reality: create when absent, switch when present"


def test_format_day_rollover_command_never_pulls() -> str:
    """`git pull` merges .git/FETCH_HEAD, which concurrent sessions in the shared canonical
    overwrite between fetch and merge (dev-env#1166). The advisory must merge the
    remote-tracking ref instead."""
    fresh = _msg(today_branch_exists=False)
    exists = _msg(today_branch_exists=True)
    for msg in (fresh, exists):
        assert not re.search(r"\bpull\b", msg), msg
    assert "merge --ff-only origin/main" in fresh, fresh
    assert "merge --ff-only origin/draft/2026-07-22" in exists, exists
    return "both recommended commands fetch + merge --ff-only a remote-tracking ref, never pull"


def test_format_day_rollover_warns_on_dirty_canonical() -> str:
    """journal-canonical-guard.py refuses to switch a dirty canonical; this hook must not
    hand out contradictory advice about the same shared checkout."""
    assert "CAUTION" not in _msg(canonical_dirty=False)
    dirty = _msg(canonical_dirty=True)
    assert "CAUTION" in dirty and "uncommitted changes" in dirty, dirty
    # ADR-119 Amendment 2: "let them settle" must not contradict the clean-fix rule.
    assert "24+ hours ago is stale" in dirty and "clean fix" in dirty, dirty
    return "a dirty canonical adds an explicit caution rather than advising a blind switch"


def test_format_day_rollover_states_the_ordering_constraint() -> str:
    """The two journal hooks both fire on turn 1, and acting on the shard-deletion commit
    first strands it on the stale branch. The ordering has to be in the message, not only
    in the ADR."""
    msg = _msg()
    assert "BEFORE" in msg and "shard deletion" in msg, msg
    assert "durable only once its carrying branch merges" in msg, msg
    return "the message states that the branch move precedes any shard-deletion commit"


def test_format_day_rollover_summarizes_projects() -> str:
    msg = _msg()
    assert "3 stub(s) across 3 project(s)" in msg, msg
    for proj in ("career-playbook 1", "dev-env 1", "lifting-logbook 1"):
        assert proj in msg, f"{proj} missing from {msg}"
    return "the mismatch summary names every affected project, not just the first few paths"


def test_summarize_by_project_counts_and_sorts() -> str:
    paths = [
        "sessions/dev-env/a_1.stub.md",
        "sessions/dev-env/b_2.stub.md",
        "sessions/career-playbook/c_3.stub.md",
    ]
    got = summarize_by_project(paths)
    assert got == "3 stub(s) across 2 project(s): career-playbook 1, dev-env 2", got
    assert summarize_by_project([]) == "0 stub(s) across 0 project(s): "
    return "per-project counts are alphabetised and totals are honest"


def test_composed_dates_count_only_files_directly_in_a_project_dir() -> str:
    tree = "\n".join([
        "sessions/p/reports/2026-06-29-x.md",
        "sessions/p/retro/2026-06-30-x.md",
        "sessions/p/memory-audit/2026-07-01-x.md",
        "sessions/p/2026-07-02-slug.md",
        "sessions/p/2026-07-03_120000.stub.md",
    ])
    orig_run = mod.subprocess.run
    mod.subprocess.run = lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=tree, stderr="")
    mod.composed_dates_on_main.cache_clear()
    try:
        got = mod.composed_dates_on_main()
    finally:
        mod.subprocess.run = orig_run
        mod.composed_dates_on_main.cache_clear()
    assert "2026-06-29" not in got, f"a report alone must not count as composed: {got}"
    assert got == {"2026-07-02"}, got
    return "only a journal directly in sessions/<project>/ marks a date composed"


def test_composed_project_dates_count_only_files_directly_in_a_project_dir() -> str:
    tree = "\n".join([
        "sessions/p/reports/2026-06-29-x.md",
        "sessions/p/retro/2026-06-30-x.md",
        "sessions/p/memory-audit/2026-07-01-x.md",
        "sessions/p/2026-07-02-slug.md",
        "sessions/p/2026-07-03_120000.stub.md",
    ])
    orig_run = mod.subprocess.run
    mod.subprocess.run = lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=tree, stderr="")
    mod.composed_project_dates_on_main.cache_clear()
    try:
        got = mod.composed_project_dates_on_main()
    finally:
        mod.subprocess.run = orig_run
        mod.composed_project_dates_on_main.cache_clear()
    assert ("p", "2026-06-29") not in got, f"a report alone must not count as composed: {got}"
    assert got == {("p", "2026-07-02")}, got
    return "only a journal directly in sessions/<project>/ marks a project and date composed"


def test_mismatched_stub_paths_requires_digits_not_just_separators() -> str:
    """The date check must be digit-strict: a name like `abcd-fg-ij_010101.stub.md` has
    separators in the right places and compares lexicographically GREATER than any real
    date, so a separator-only check reported it as mismatched."""
    tree = ["sessions/x/abcd-fg-ij_010101.stub.md", "sessions/x/2026-07-22_010101.stub.md"]
    got = mismatched_stub_paths(tree, "2026-07-21")
    assert got == ["sessions/x/2026-07-22_010101.stub.md"], got
    return "non-digit date-shaped filenames are rejected, matching branch_date's strictness"


# --- stale_canonical_recovery_decision: pure decision + formatting (dev-env#911) ---------


def test_stale_canonical_recovery_decision_silent_cases() -> str:
    assert stale_canonical_recovery_decision("draft/2026-07-22", "2026-07-22", False, 999) is None, \
        "today's own branch must never fire, no matter how idle"
    assert stale_canonical_recovery_decision("main", "2026-07-22", False, 999) is None, \
        "a non-draft branch must never fire"
    assert stale_canonical_recovery_decision("draft/2026-07-21", "2026-07-22", True, 999) is None, \
        "a dirty tree must never fire, no matter how idle"
    assert stale_canonical_recovery_decision("draft/2026-07-21", "2026-07-22", False, 5) is None, \
        "under the idle threshold (15min) must not fire"
    assert stale_canonical_recovery_decision("draft/2026-07-21", "2026-07-22", False, None) is None, \
        "unknown idle time must not fire (fails toward inaction, never toward acting)"
    return "silent on: today's branch, non-draft branch, dirty tree, under-threshold idle, unknown idle"


def test_stale_canonical_recovery_decision_dirty_short_circuits_before_idle() -> str:
    """Regression pin for the single most important safety property (dev-env#911): dirty
    must be checked BEFORE idle_minutes is even consulted, so a dirty+unknown-idle or a
    dirty+enormously-idle branch is silent either way -- the ordering must not silently drift
    so that some future edit lets an absent idle reading coincidentally short-circuit ahead of
    the dirty check instead of the dirty check owning that job unconditionally."""
    assert stale_canonical_recovery_decision("draft/2026-07-21", "2026-07-22", True, None) is None
    assert stale_canonical_recovery_decision("draft/2026-07-21", "2026-07-22", True, 999999) is None
    return "dirty is silent regardless of idle_minutes being absent or enormous"


def test_stale_canonical_recovery_decision_fires_when_clean_and_idle() -> str:
    msg = stale_canonical_recovery_decision("draft/2026-07-21", "2026-07-22", False, 15)
    assert msg is not None, "exactly at the 15min threshold must fire (not-less-than, not strictly-greater)"
    assert "draft/2026-07-21" in msg, msg
    assert "restored to main" in msg, msg
    assert "15min" in msg, msg
    assert "dev-env#911" in msg, msg
    return "clean + idle >= threshold fires, naming the branch, the restore, and the idle minutes"


def test_stale_canonical_recovery_decision_suffixed_branch_matches_today() -> str:
    """branch_date() parses through documented suffix forms (e.g. -recovery); reusing it here
    means a suffixed branch whose DATE is today is treated as current, exactly like check 4's
    own semantics -- the two checks must agree on what "today's branch" means."""
    assert stale_canonical_recovery_decision("draft/2026-07-22-recovery", "2026-07-22", False, 999) is None
    return "a suffixed branch dated today is treated as today's branch, same as format_day_rollover"


# --- end-to-end main() gating (dev-env#873 review) ---------------------------
# The worktree branching had ZERO coverage: a future edit hoisting the in_worktree
# early-return above the rollover check, or restoring the old blanket sys.exit(0), would
# silently reinstate the exact dev-env#866 blind spot with a green suite.


def _run_main(cwd, session_id, scratch, rollover="ROLLOVER-MSG", resurrected=lambda: [], remote_ahead=False,
              unmerged=("2026-07-01",), prs=None):
    """Drive main() with stubbed checks; return the emitted systemMessage ('' if silent)."""
    orig = {
        name: getattr(mod, name)
        for name in (
            "day_rollover_message", "stale_draft_artifacts", "unmerged_draft_branches",
            "late_commit_branches", "cleanup_stale_flags", "SCRATCH", "remote_today_not_in_head",
            "open_journal_prs", "stale_canonical_recovery_message",
        )
    }
    # The real check reads, and can check out, the real journal canonical (dev-env#1644).
    mod.stale_canonical_recovery_message = lambda: None
    mod.remote_today_not_in_head = lambda: remote_ahead
    mod.day_rollover_message = lambda: rollover
    mod.stale_draft_artifacts = lambda: ["/x/sessions/dev-env/2026-07-01_010101.stub.md"]
    mod.unmerged_draft_branches = lambda: None if unmerged is None else list(unmerged)
    mod.open_journal_prs = lambda: prs
    mod.late_commit_branches = resurrected
    mod.cleanup_stale_flags = lambda: None
    mod.SCRATCH = scratch
    payload = json.dumps({"session_id": session_id, "cwd": cwd})
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            sys.stdin = io.StringIO(payload)
            try:
                mod.main()
            except SystemExit:
                pass
    finally:
        sys.stdin = sys.__stdin__
        for name, value in orig.items():
            setattr(mod, name, value)
    out = buf.getvalue().strip()
    return json.loads(out)["systemMessage"] if out else ""


WORKTREE_CWD = "C:/Users/brown/Git/lifting-logbook/.claude/worktrees/some-wt"
MAIN_CWD = "C:/Users/brown/Git/dev-env"


def test_main_worktree_session_gets_rollover_and_incomplete_journals() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        msg = _run_main(WORKTREE_CWD, "sid-wt", Path(tmp), resurrected=lambda: ["draft/2026-06-01"])
        assert "ROLLOVER-MSG" in msg, "the rollover check MUST fire in a worktree session"
        assert "Stale draft artifact" not in msg, "check 1 must stay suppressed in a worktree"
        assert "Late commits" not in msg, "check 3 must stay suppressed in a worktree"
        assert "Incomplete journals" in msg and "2026-07-01" in msg, \
            f"a worktree session must hear which draft branches are uncomposed (dev-env#1571); got {msg!r}"
        assert "/journal-compose 2026-07-01" in msg, msg
    return "worktree session emits the rollover check and the incomplete-journals list, not checks 1 and 3"


def test_main_worktree_lists_open_journal_prs() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        prs = ["#401 Compose 2026-07-02 (compose/2026-07-02)", "#402 Memory audit (chore/memory-audit)"]
        msg = _run_main(WORKTREE_CWD, "sid-prs", Path(tmp), rollover=None, prs=prs)
        assert msg.count("[journal-hook]") == 1, f"branches and PRs share one message; got {msg!r}"
        for needle in ("2026-07-01", "#401 Compose 2026-07-02", "#402 Memory audit",
                       "Tell the user once", "never compose, merge or ask on your own initiative", "brownm09/engineering-journal PR"):
            assert needle in msg, f"message must carry {needle!r}; got {msg!r}"
        only_prs = _run_main(WORKTREE_CWD, "sid-prs-only", Path(tmp), rollover=None, unmerged=(), prs=prs)
        assert "#401" in only_prs and "/journal-compose" not in only_prs, \
            f"with no uncomposed date there is no date to suggest; got {only_prs!r}"
    return "open journal PRs are named in the same message as the uncomposed draft branches"


def test_main_gh_failure_fails_open() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        silent = _run_main(WORKTREE_CWD, "sid-gh-fail", Path(tmp), rollover=None, unmerged=(), prs=None)
        assert silent == "", f"a failed gh with no draft branches must print nothing; got {silent!r}"
        branches = _run_main(WORKTREE_CWD, "sid-gh-fail-2", Path(tmp), rollover=None, prs=None)
        assert "2026-07-01" in branches and "engineering-journal PR" not in branches, branches
    return "a failed gh leaves the PRs out and still reports the draft branches"


def test_main_incomplete_journals_told_once_per_session() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        scratch, sid = Path(tmp), "sid-told"
        first = _run_main(WORKTREE_CWD, sid, scratch, rollover=None, prs=["#401 x (y)"])
        assert "Incomplete journals" in first, first
        # Age every sentinel past the recheck window: the told sentinel still holds.
        old = time.time() - (mod.RECHECK_MINUTES + 5) * 60
        for flag in scratch.glob("*.flag"):
            os.utime(flag, (old, old))
        second = _run_main(WORKTREE_CWD, sid, scratch, rollover=None, prs=["#401 x (y)"])
        assert second == "", f"the list is told once per session; got {second!r}"
        quiet_sid = "sid-quiet-incomplete"
        assert _run_main(WORKTREE_CWD, quiet_sid, scratch, rollover=None, unmerged=(), prs=[]) == ""
        flag = scratch / f"journal_hook_incomplete_{quiet_sid}.flag"
        os.utime(flag, (old, old))
        later = _run_main(WORKTREE_CWD, quiet_sid, scratch, rollover=None, prs=[])
        assert "2026-07-01" in later, \
            f"a quiet run re-arms on age, so a day that becomes incomplete mid-session is caught; got {later!r}"
    return "told once per session; a quiet run still re-checks after the recheck window"


def _age_flags(scratch: Path) -> None:
    old = time.time() - (mod.RECHECK_MINUTES + 5) * 60
    for flag in scratch.glob("*.flag"):
        os.utime(flag, (old, old))


def test_main_partial_read_tells_the_rest_later_without_repeating() -> str:
    """A source that failed to read must not be skipped for the session: the told-once
    sentinel used to arm on whatever one source returned, so a failed gh hid the PRs (and a
    failed ls-remote hid the branches) until the next session."""
    with tempfile.TemporaryDirectory() as tmp:
        scratch, sid, prs = Path(tmp), "sid-partial", ["#401 x (y)"]
        first = _run_main(WORKTREE_CWD, sid, scratch, rollover=None, prs=None)
        assert "2026-07-01" in first and "#401" not in first, first
        _age_flags(scratch)
        second = _run_main(WORKTREE_CWD, sid, scratch, rollover=None, prs=prs)
        assert "#401" in second, f"the PRs gh failed to read must be told once it reads; got {second!r}"
        assert "2026-07-01" not in second, f"an item already told must not be repeated; got {second!r}"
        _age_flags(scratch)
        third = _run_main(WORKTREE_CWD, sid, scratch, rollover=None, prs=prs)
        assert third == "", f"both sources read and the list told: done for the session; got {third!r}"
        sid2 = "sid-partial-branches"
        first = _run_main(WORKTREE_CWD, sid2, scratch, rollover=None, unmerged=None, prs=prs)
        assert "#401" in first and "no composed journal" not in first, first
        _age_flags(scratch)
        second = _run_main(WORKTREE_CWD, sid2, scratch, rollover=None, prs=prs)
        assert "2026-07-01" in second and "#401" not in second, \
            f"branches a failed ls-remote hid are told later, PRs not repeated; got {second!r}"
    return "a source that failed is read again later; only items not yet told are told"


def _open_journal_prs_with(run) -> list[str] | None:
    orig_run, orig_started = mod.subprocess.run, mod.HOOK_STARTED
    mod.subprocess.run, mod.HOOK_STARTED = run, time.monotonic()
    try:
        return mod.open_journal_prs()
    finally:
        mod.subprocess.run, mod.HOOK_STARTED = orig_run, orig_started


def test_open_journal_prs_parses_and_fails_open() -> str:
    calls = []

    def listed(cmd, **kw):
        calls.append(cmd)
        out = json.dumps([
            {"number": 12, "title": "Compose 2026-07-02", "headRefName": "compose/2026-07-02"},
            {"number": 9, "title": "Retro", "headRefName": "retro/x"},
        ])
        return subprocess.CompletedProcess(cmd, 0, out, "")

    got = _open_journal_prs_with(listed)
    assert got == ["#9 Retro (retro/x)", "#12 Compose 2026-07-02 (compose/2026-07-02)"], got
    assert len(calls) == 1 and calls[0][:3] == ["gh", "pr", "list"], calls
    assert "brownm09/engineering-journal" in calls[0] and "open" in calls[0], calls

    def failing(cmd, **kw):
        raise subprocess.CalledProcessError(1, cmd, "", "HTTP 502")

    def missing(cmd, **kw):
        raise FileNotFoundError("gh")

    assert _open_journal_prs_with(failing) is None
    assert _open_journal_prs_with(missing) is None
    return "one gh pr list call parses to sorted PR lines; a failing or missing gh yields None"


def test_main_non_worktree_session_gets_everything() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        msg = _run_main(MAIN_CWD, "sid-main", Path(tmp))
        assert "ROLLOVER-MSG" in msg, msg
        assert "Stale draft artifact" in msg, msg
        assert "no composed journal on main" in msg, msg
    return "main-checkout session emits the rollover check plus checks 1-3"


def test_main_worktree_emission_does_not_suppress_canonical_checks() -> str:
    """The regression this PR's review caught: with ONE shared flag, a worktree session that
    emitted the rollover burned the sentinel, so when the same session's cwd later left the
    worktree, checks 1-3 were silently skipped for the rest of it."""
    with tempfile.TemporaryDirectory() as tmp:
        scratch, sid = Path(tmp), "sid-moves"
        first = _run_main(WORKTREE_CWD, sid, scratch)
        assert "ROLLOVER-MSG" in first and "Stale draft artifact" not in first, first
        second = _run_main(MAIN_CWD, sid, scratch)
        assert "Stale draft artifact" in second, \
            f"checks 1-3 must still fire after the cwd leaves the worktree; got {second!r}"
    return "a worktree session's rollover emission no longer suppresses checks 1-3 later on"


def test_main_rollover_resuppresses_within_the_recheck_window() -> str:
    """The rollover sentinel must actually gate, or the git spawns run on every prompt."""
    with tempfile.TemporaryDirectory() as tmp:
        scratch, sid = Path(tmp), "sid-repeat"
        first = _run_main(WORKTREE_CWD, sid, scratch)
        assert "ROLLOVER-MSG" in first
        second = _run_main(WORKTREE_CWD, sid, scratch)
        assert second == "", f"second prompt in the window must be silent; got {second!r}"
    return "the rollover check re-arms on age, so it does not respawn git on every prompt"


def test_main_quiet_run_still_arms_the_sentinel() -> str:
    """A quiet run previously wrote no flag, so the whole check set re-ran every prompt
    (measured 1.74s/prompt). Arming on a quiet run is the fix."""
    with tempfile.TemporaryDirectory() as tmp:
        scratch, sid = Path(tmp), "sid-quiet"
        msg = _run_main(WORKTREE_CWD, sid, scratch, rollover=None, unmerged=())
        assert msg == "", "no findings -> no output"
        assert (scratch / f"journal_hook_rollover_{sid}.flag").exists(), \
            "a quiet run must still arm the sentinel, or every prompt respawns git"
    return "a quiet run arms its sentinel instead of re-running the check on the next prompt"


def test_main_remote_ahead_advisory_prints_once_per_window() -> str:
    """Check 6 rides check 4's sentinel: it fires in a worktree session and prints once."""
    with tempfile.TemporaryDirectory() as tmp:
        scratch, sid = Path(tmp), "sid-remote-ahead"
        first = _run_main(WORKTREE_CWD, sid, scratch, rollover=None, remote_ahead=True, unmerged=())
        assert f"origin/draft/{mod.TODAY}" in first, first
        for needle in ("fetch", f"checkout draft/{mod.TODAY}", f"merge --ff-only origin/draft/{mod.TODAY}", "without --ff-only", "Never force-push"):
            assert needle in first, f"advisory must say {needle!r}; got {first!r}"
        assert first.count("[journal-hook]") == 1, first
        second = _run_main(WORKTREE_CWD, sid, scratch, rollover=None, remote_ahead=True, unmerged=())
        assert second == "", f"the advisory must print once per sentinel window; got {second!r}"
    return "the remote-ahead advisory names the branch and the recovery, and prints once"


# --- Check 6: remote-ahead, against a real bare origin and two clones (dev-env#1111) --------
REMOTE_TODAY = "2099-02-02"


def _two_clones(tmp: str) -> tuple[Path, Path]:
    """A copy of `_build_two_clones`' repos in `tmp`; returns the two clones (dev-env#1644)."""
    _from_template(_build_two_clones, Path(tmp))
    return Path(tmp) / "a", Path(tmp) / "b"


def _build_two_clones(tmp: Path) -> None:
    """A bare origin with one commit on main, and two clones of it (two machines)."""
    origin = tmp / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)
    a, b = tmp / "a", tmp / "b"
    for clone in (a, b):
        _clone_of(origin, clone)
    _run_git(a, "checkout", "-q", "-b", "main")
    _run_git(a, "commit", "-q", "--allow-empty", "-m", "init")
    _run_git(a, "push", "-q", "origin", "main")
    _run_git(b, "fetch", "-q", "origin")
    _run_git(b, "checkout", "-q", "main")


def _stub_commit(clone: Path, stem: str) -> None:
    (clone / "sessions" / "p").mkdir(parents=True, exist_ok=True)
    (clone / "sessions" / "p" / f"{stem}.stub.md").write_text("a session\n", encoding="utf-8")
    _run_git(clone, "add", "-A")
    _run_git(clone, "commit", "-q", "-m", f"stub {stem}")


def _remote_ahead_against(clone: Path) -> bool:
    with _MOD_LOCK:
        orig = (mod.JOURNAL_REPO, mod.TODAY)
        mod.JOURNAL_REPO, mod.TODAY = clone, REMOTE_TODAY
        mod.composed_dates_on_main.cache_clear()  # memoized per process; each fixture is a new repo
        try:
            return mod.remote_today_not_in_head()
        finally:
            mod.JOURNAL_REPO, mod.TODAY = orig
            mod.composed_dates_on_main.cache_clear()


def test_remote_ahead_true_when_remote_tip_not_in_head() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        a, b = _two_clones(tmp)
        _run_git(a, "checkout", "-q", "-b", f"draft/{REMOTE_TODAY}")
        _stub_commit(a, f"{REMOTE_TODAY}_090000")
        _run_git(a, "push", "-q", "-u", "origin", f"draft/{REMOTE_TODAY}")
        _run_git(b, "checkout", "-q", "-b", f"draft/{REMOTE_TODAY}")
        _stub_commit(b, f"{REMOTE_TODAY}_100000")
        _run_git(b, "fetch", "-q", "origin")
        assert _remote_ahead_against(b), "machine B lacks machine A's pushed stub: expected the advisory"
    return "origin/draft/<today> holding a commit HEAD lacks -> advisory"


def test_remote_ahead_false_after_merging_the_remote_tip() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        a, b = _two_clones(tmp)
        _run_git(a, "checkout", "-q", "-b", f"draft/{REMOTE_TODAY}")
        _stub_commit(a, f"{REMOTE_TODAY}_090000")
        _run_git(a, "push", "-q", "-u", "origin", f"draft/{REMOTE_TODAY}")
        _run_git(b, "checkout", "-q", "-b", f"draft/{REMOTE_TODAY}")
        _stub_commit(b, f"{REMOTE_TODAY}_100000")
        _run_git(b, "fetch", "-q", "origin")
        _run_git(b, "merge", "-q", "--no-edit", f"origin/draft/{REMOTE_TODAY}")
        assert not _remote_ahead_against(b), "the remote tip is now in HEAD: no advisory"
    return "after merging origin/draft/<today>, its tip is contained -> no advisory"


def test_remote_ahead_false_without_a_remote_branch_for_today() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        a, b = _two_clones(tmp)
        _run_git(a, "checkout", "-q", "-b", "draft/2099-02-01")
        _stub_commit(a, "2099-02-01_090000")
        _run_git(a, "push", "-q", "-u", "origin", "draft/2099-02-01")
        _run_git(b, "fetch", "-q", "origin")
        assert not _remote_ahead_against(b), "no origin/draft/<today>: no advisory"
    return "no remote branch for today (only another day's) -> no advisory"


def test_remote_ahead_false_once_today_is_composed_on_main() -> str:
    """After the day's compose squash-merges draft/<today>, the deleted branch's remote-tracking
    ref lingers until a prune and its tip is never in main's ancestry. That is not another
    clone's unseen work, so no advisory."""
    with tempfile.TemporaryDirectory() as tmp:
        a, b = _two_clones(tmp)
        _run_git(a, "checkout", "-q", "-b", f"draft/{REMOTE_TODAY}")
        _stub_commit(a, f"{REMOTE_TODAY}_090000")
        _run_git(a, "push", "-q", "-u", "origin", f"draft/{REMOTE_TODAY}")
        _run_git(b, "fetch", "-q", "origin")
        assert _remote_ahead_against(b), "precondition: before the compose, B is told"
        _run_git(a, "checkout", "-q", "main")
        (a / "sessions" / "p").mkdir(parents=True, exist_ok=True)
        (a / "sessions" / "p" / f"{REMOTE_TODAY}-composed.md").write_text("journal\n", encoding="utf-8")
        _run_git(a, "add", "-A")
        _run_git(a, "commit", "-q", "-m", "compose (squash)")
        _run_git(a, "push", "-q", "origin", "main")
        _run_git(b, "fetch", "-q", "origin")
        _run_git(b, "merge", "-q", "--ff-only", "origin/main")
        assert not _remote_ahead_against(b), "today is composed on origin/main: no advisory"
    return "today composed on origin/main, stale origin/draft/<today> left behind -> no advisory"


# --- Check 5: stale-canonical self-healing — real-repo end-to-end tests (dev-env#911) -----
# Unlike every other check in this file, check 5's action is a REAL git mutation
# (`git checkout main`), not just advisory text. The pure tests above prove the decision
# logic; they cannot prove the wrapper actually leaves a dirty repo untouched. These four
# tests drive the real `stale_canonical_recovery_message()` against a disposable throwaway
# git repo and assert on the repo's ACTUAL branch afterward — borrowing the init-a-real-repo
# fixture technique from `test_journal_canonical_guard.py`'s `_init_throwaway_repo`, this
# repo's only other test file that asserts on real post-call git state for a mutating
# journal hook.

# Synthetic, wall-clock-independent dates (never a real "today") so these tests stay
# deterministic regardless of which real date they happen to run on.
FAKE_TODAY = "2099-01-01"
FAKE_STALE_DATE = "2098-06-15"


def _run_git(root: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=True, capture_output=True, text=True, env=env,
    )


_TEMPLATES: dict = {}
_TEMPLATES_LOCK = threading.Lock()
# Held while a test points the hook's module globals (JOURNAL_REPO, TODAY, ...) at its own
# fixture, so the real-repo tests can build their fixtures at the same time (see main()).
_MOD_LOCK = threading.Lock()
# How many real-repo tests run at a time.
_WORKERS = 4


def _rmtree(path: Path) -> None:
    def clear_readonly(func, p, _exc):  # git writes its object files read-only
        os.chmod(p, stat.S_IWRITE)
        func(p)
    hook = "onexc" if sys.version_info >= (3, 12) else "onerror"
    shutil.rmtree(path, **{hook: clear_readonly})


def _from_template(builder, dest: Path) -> None:
    """Copy into `dest` the repos `builder` makes, built once per process (dev-env#1644).

    Each git launch costs about 0.1 s idle and seconds under load, and the real-repo tests
    here built the same fixture about 25 times over. Every builder names its remote and hooks
    path relative to the clone, so a copy is complete in its new place.
    """
    with _TEMPLATES_LOCK:
        if builder not in _TEMPLATES:
            root = Path(tempfile.mkdtemp(prefix="ndjc-template-")).resolve()
            atexit.register(_rmtree, root)
            builder(root)
            for config in root.glob("**/config"):
                if root.name in config.read_text(encoding="utf-8"):
                    raise AssertionError(f"{config} names its own folder, so a copy can't stand alone")
            _TEMPLATES[builder] = root
    shutil.copytree(_TEMPLATES[builder], dest, dirs_exist_ok=True)


def _init_canonical_fixture(root: Path) -> None:
    """A copy of `_build_canonical_fixture`'s repo at `root` (dev-env#1644)."""
    _from_template(_build_canonical_fixture, root)


def _build_canonical_fixture(root: Path) -> None:
    """Minimal real git repo at `root`, branch `main`, one empty commit. Mirrors
    test_journal_canonical_guard.py's `_init_throwaway_repo` fixture helper exactly (same
    target repo family, same convention) -- `-c init.templateDir= -c core.hooksPath=`
    neutralizes any global template/hooks directory the developer's machine has configured."""
    subprocess.run(
        ["git", "-c", "init.templateDir=", "-c", "core.hooksPath=", "init", "-q", str(root)],
        check=True, capture_output=True,
    )
    _run_git(root, "config", "user.email", "test@example.com")
    _run_git(root, "config", "user.name", "Test")
    _run_git(root, "commit", "--allow-empty", "-q", "-m", "init")
    _run_git(root, "branch", "-M", "main")


def _checkout_draft_branch(root: Path, date_str: str, minutes_ago: float) -> None:
    """Create and check out `draft/<date_str>` with one commit, backdated `minutes_ago`
    minutes via GIT_AUTHOR_DATE/GIT_COMMITTER_DATE so canonical_branch_idle_minutes() can be
    exercised against a real repo without sleeping in the test."""
    _run_git(root, "checkout", "-q", "-b", f"draft/{date_str}")
    env = dict(os.environ)
    commit_epoch = int(time.time() - minutes_ago * 60)
    env["GIT_AUTHOR_DATE"] = f"{commit_epoch} +0000"
    env["GIT_COMMITTER_DATE"] = f"{commit_epoch} +0000"
    subprocess.run(
        ["git", "-C", str(root), "commit", "--allow-empty", "-q", "-m", f"draft: {date_str} session 1"],
        check=True, capture_output=True, text=True, env=env,
    )


def _make_dirty(root: Path) -> None:
    """Stage an uncommitted change. Staged (not left untracked) so `git status --porcelain`
    shows it regardless of the ambient `status.showUntrackedFiles` config -- same caution
    test_journal_canonical_guard.py's dirty-canonical fixture documents."""
    (root / "dirty.txt").write_text("uncommitted", encoding="utf-8")
    _run_git(root, "add", "dirty.txt")


def _current_branch(root: Path) -> str:
    return _run_git(root, "branch", "--show-current").stdout.strip()


def _stale_recovery_against(root: Path):
    """Call the real stale_canonical_recovery_message() with mod.JOURNAL_REPO/mod.TODAY
    patched to this fixture, restoring both afterward regardless of outcome -- same
    direct-module-attribute-patching style _run_main() above already uses for mod.SCRATCH."""
    with _MOD_LOCK:
        orig_repo, orig_today = mod.JOURNAL_REPO, mod.TODAY
        mod.JOURNAL_REPO, mod.TODAY = root, FAKE_TODAY
        try:
            return mod.stale_canonical_recovery_message()
        finally:
            mod.JOURNAL_REPO, mod.TODAY = orig_repo, orig_today


# --- Check 3: late commits on a composed day's branch (dev-env#1262) -----------------------
# A real bare origin and clone, with only the merged-PR lookup faked. The incident: the old
# check flagged every kept branch of a composed day, late commits or not.
LATE_MERGED_AT = "2098-01-02T12:00:00Z"
LATE_BEFORE = "2098-01-02T11:00:00+00:00"
LATE_AFTER = "2098-01-02T13:00:00+00:00"


def _clone_of(origin: Path, clone: Path) -> None:
    """Clone `origin` with its remote and hooks path named relative to the clone, so a copy
    of both folders is still a working pair (dev-env#1644). Git runs here, and in the hook,
    from the clone's own top folder, where `../origin.git` resolves."""
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True, capture_output=True)
    _run_git(clone, "config", "remote.origin.url", f"../{origin.name}")
    _run_git(clone, "config", "user.email", "test@example.com")
    _run_git(clone, "config", "user.name", "Test")
    _run_git(clone, "config", "core.hooksPath", "../no-hooks")


def _late_fixture(tmp: str) -> Path:
    """A copy of `_build_late_fixture`'s pair in `tmp`; returns the clone (dev-env#1644)."""
    _from_template(_build_late_fixture, Path(tmp))
    return Path(tmp) / "clone"


def _build_late_fixture(tmp: Path) -> None:
    """A clone whose origin has `main` with composed journals for 2098-01-01..04."""
    origin, clone = tmp / "origin.git", tmp / "clone"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)
    _clone_of(origin, clone)
    _run_git(clone, "checkout", "-q", "-b", "main")
    (clone / "sessions" / "p").mkdir(parents=True)
    for day in ("01", "02", "03", "04"):
        (clone / "sessions" / "p" / f"2098-01-{day}-journal.md").write_text("composed\n", encoding="utf-8")
    _late_commit(clone, "compose", LATE_BEFORE)
    _run_git(clone, "push", "-q", "origin", "main")


def _late_commit(clone: Path, message: str, when: str) -> None:
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    _run_git(clone, "add", "-A")
    _run_git(clone, "commit", "-q", "--allow-empty", "-m", message, env=env)


def _late_stub(clone: Path, stem: str, when: str) -> None:
    (clone / "sessions" / "p" / f"{stem}.stub.md").write_text("a session\n", encoding="utf-8")
    _late_commit(clone, f"stub {stem}", when)


def _late_branch(clone: Path, branch: str, when: str | None) -> str:
    """Push `branch` from main, with one commit at `when` unless it is None. Returns its tip."""
    _run_git(clone, "checkout", "-q", "-b", branch, "main")
    if when:
        _late_stub(clone, f"{branch[6:]}_120000", when)
    _run_git(clone, "push", "-q", "origin", branch)
    tip = _run_git(clone, "rev-parse", "HEAD").stdout.strip()
    _run_git(clone, "checkout", "-q", "main")
    return tip


def _resurrected_against(clone: Path, merged: dict[str, str], started: float | None = None) -> list[str]:
    """Run the real check against the fixture, with last_merged_at answering from `merged`.

    The hook's clock starts at import because it times one hook run, and this file runs
    many checks in one process, so each check gets its own clock unless `started` sets it
    (dev-env#1288). A failed check returns [], the same as a clean one, so any failure it
    would log raises here instead: a `found == []` test can't pass without the check running.
    """
    _run_git(clone, "fetch", "-q", "origin")
    failures: list[str] = []
    with _MOD_LOCK:  # the clock starts once the lock is held, so waiting spends none of it
        orig = (mod.JOURNAL_REPO, mod.TODAY, mod.last_merged_at, mod.HOOK_STARTED, mod.note_late_check_failure)
        mod.JOURNAL_REPO, mod.TODAY = clone, "2098-01-04"
        mod.last_merged_at = lambda dates: {d: at for d, at in merged.items() if d in dates}
        mod.note_late_check_failure = failures.append
        mod.composed_dates_on_main.cache_clear()
        mod.remote_draft_refs.cache_clear()
        mod.HOOK_STARTED = time.monotonic() if started is None else started
        try:
            found = mod.late_commit_branches()
            assert not failures, f"the check failed instead of running: {failures}"
            # This lookup swallows its own errors, so a failure here never reaches `failures`.
            assert mod.composed_dates_on_main(), "the check read no composed days from the fixture"
            return found
        finally:
            mod.JOURNAL_REPO, mod.TODAY, mod.last_merged_at, mod.HOOK_STARTED, mod.note_late_check_failure = orig
            mod.composed_dates_on_main.cache_clear()
            mod.remote_draft_refs.cache_clear()


def test_late_commits_kept_branch_without_them_is_not_flagged() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        clone = _late_fixture(tmp)
        _late_branch(clone, "draft/2098-01-01", LATE_BEFORE)
        _late_branch(clone, "draft/2098-01-02", LATE_AFTER)
        found = _resurrected_against(clone, {"2098-01-01": LATE_MERGED_AT, "2098-01-02": LATE_MERGED_AT})
        assert found == ["draft/2098-01-02"], found
    return "a branch with commits after the merge is flagged; one with none is not"


def test_late_commits_cutoff_is_the_days_last_merge() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        clone = _late_fixture(tmp)
        _late_branch(clone, "draft/2098-01-02", LATE_AFTER)
        found = _resurrected_against(clone, {"2098-01-02": "2098-01-02T14:00:00Z"})
        assert found == [], found
    return "commits before a later merge (such as one from compose/<D>) are not late"


def test_last_merged_at_reads_both_heads_and_takes_the_latest() -> str:
    orig_run, orig_started = mod.subprocess.run, mod.HOOK_STARTED
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["query"] = cmd[-1]
        data = {"h0": {"nodes": [{"mergedAt": "2098-01-02T10:00:00Z"}]},
                "h1": {"nodes": [{"mergedAt": "2098-01-02T12:00:00Z"}]},
                "h2": {"nodes": []}, "h3": {"nodes": []}}
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"data": {"repository": data}}), "")

    mod.subprocess.run, mod.HOOK_STARTED = fake_run, time.monotonic()
    try:
        merged = mod.last_merged_at({"2098-01-02", "2098-01-03"})
    finally:
        mod.subprocess.run, mod.HOOK_STARTED = orig_run, orig_started
    assert merged == {"2098-01-02": "2098-01-02T12:00:00Z"}, merged
    for head in ("draft/2098-01-02", "compose/2098-01-02"):
        assert f'"{head}"' in captured["query"], captured["query"]
    return "draft/<D> and compose/<D> are both read; the later merge wins; no PR means no entry"


def test_late_commits_main_history_on_a_later_cut_is_not_late() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        clone = _late_fixture(tmp)
        _late_commit(clone, "a later commit on main", LATE_AFTER)
        _run_git(clone, "push", "-q", "origin", "main")
        _late_branch(clone, "draft/2098-01-02", None)
        found = _resurrected_against(clone, {"2098-01-02": LATE_MERGED_AT})
        assert found == [], found
    return "a branch cut from main after the compose has no late commits of its own"


def test_late_commits_suffixed_branch_is_named_in_full() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        clone = _late_fixture(tmp)
        _late_branch(clone, "draft/2098-01-02-late", LATE_AFTER)
        found = _resurrected_against(clone, {"2098-01-02": LATE_MERGED_AT})
        assert found == ["draft/2098-01-02-late"], found
    return "a suffixed branch is checked against its date and reported by its real name"


def test_late_commits_already_reconciled_are_not_flagged() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        clone = _late_fixture(tmp)
        tip = _late_branch(clone, "draft/2098-01-02", LATE_AFTER)
        _run_git(clone, "push", "-q", "origin", f"{tip}:refs/tags/reconciled/draft/2098-01-02")
        assert _resurrected_against(clone, {"2098-01-02": LATE_MERGED_AT}) == []
        _run_git(clone, "checkout", "-q", "draft/2098-01-02")
        _late_stub(clone, "2098-01-02_150000", "2098-01-02T15:00:00+00:00")
        _run_git(clone, "push", "-q", "origin", "draft/2098-01-02")
        _run_git(clone, "checkout", "-q", "main")
        found = _resurrected_against(clone, {"2098-01-02": LATE_MERGED_AT})
        assert found == ["draft/2098-01-02"], found
    return "a reconciled tip is silent, and a commit pushed after it is flagged again"


def test_late_commits_uncomposed_today_and_no_pr_are_not_flagged() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        clone = _late_fixture(tmp)
        _late_branch(clone, "draft/2098-01-03", LATE_AFTER)  # composed, no PR at either head
        _late_branch(clone, "draft/2098-01-04", LATE_AFTER)  # today
        _late_branch(clone, "draft/2098-01-09", LATE_AFTER)  # no composed journal
        found = _resurrected_against(clone, {"2098-01-04": LATE_MERGED_AT, "2098-01-09": LATE_MERGED_AT})
        assert found == [], found
    return "no known cutoff, today's branch, and an uncomposed day are each left alone"


def test_late_commits_failed_lookup_reports_nothing_and_logs_it() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        clone = _late_fixture(tmp)
        _late_branch(clone, "draft/2098-01-02", LATE_AFTER)
        _run_git(clone, "fetch", "-q", "origin")

        def boom(_dates):
            raise subprocess.CalledProcessError(1, "gh")

        with _MOD_LOCK:
            orig = (mod.JOURNAL_REPO, mod.last_merged_at, mod.SCRATCH, mod.HOOK_STARTED)
            mod.JOURNAL_REPO, mod.SCRATCH = clone, Path(tmp) / "scratch"
            mod.HOOK_STARTED = time.monotonic()
            mod.last_merged_at = boom
            mod.composed_dates_on_main.cache_clear()
            mod.remote_draft_refs.cache_clear()
            try:
                assert mod.late_commit_branches() == []
                log = (Path(tmp) / "scratch" / "journal_hook_late_check_failures.log").read_text(encoding="utf-8")
                assert "CalledProcessError" in log, log
            finally:
                mod.JOURNAL_REPO, mod.last_merged_at, mod.SCRATCH, mod.HOOK_STARTED = orig
                mod.composed_dates_on_main.cache_clear()
                mod.remote_draft_refs.cache_clear()
    return "a failed PR lookup stays silent, leaves a line in the log, and doesn't raise out of the hook"


def test_late_commits_without_session_content_are_not_flagged() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        clone = _late_fixture(tmp)
        _run_git(clone, "checkout", "-q", "-b", "draft/2098-01-02", "main")
        (clone / "sessions" / "p" / "open-prs").mkdir()
        (clone / "sessions" / "p" / "open-prs" / "7.json").write_text("{}\n", encoding="utf-8")
        _late_commit(clone, "open-PR shard only", LATE_AFTER)
        _run_git(clone, "push", "-q", "origin", "draft/2098-01-02")
        _run_git(clone, "checkout", "-q", "main")
        found = _resurrected_against(clone, {"2098-01-02": LATE_MERGED_AT})
        assert found == [], found
    return "a late commit touching only an open-PR shard leaves nothing to reconcile"


def test_late_commits_with_an_older_child_are_still_found() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        clone = _late_fixture(tmp)
        _run_git(clone, "checkout", "-q", "-b", "draft/2098-01-02", "main")
        _late_stub(clone, "2098-01-02_130000", LATE_AFTER)
        _late_stub(clone, "2098-01-02_140000", LATE_BEFORE)  # a slow clock on a later commit
        _run_git(clone, "push", "-q", "origin", "draft/2098-01-02")
        _run_git(clone, "checkout", "-q", "main")
        found = _resurrected_against(clone, {"2098-01-02": LATE_MERGED_AT})
        assert found == ["draft/2098-01-02"], found
    return "a late commit under a child with an older date is not hidden, as git log --after would"


def test_late_commits_branch_with_shell_characters_is_never_reported() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        clone = _late_fixture(tmp)
        _late_branch(clone, "draft/2098-01-02;touch${IFS}x", LATE_AFTER)
        found = _resurrected_against(clone, {"2098-01-02": LATE_MERGED_AT})
        assert found == [], found
    return "the warning prints runnable commands, so only a strict branch name reaches it"


def test_seconds_left_raises_once_the_budget_is_spent() -> str:
    orig = mod.HOOK_STARTED
    mod.HOOK_STARTED = time.monotonic() - mod.HOOK_BUDGET_SECONDS
    try:
        mod.seconds_left()
    except TimeoutError:
        return "the late-commits check stops rather than running past the hook's timeout"
    else:
        raise AssertionError("a spent budget must raise")
    finally:
        mod.HOOK_STARTED = orig


def test_late_commits_spent_budget_fails_the_helper() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        clone = _late_fixture(tmp)
        _late_branch(clone, "draft/2098-01-02", LATE_BEFORE)
        merged = {"2098-01-02": LATE_MERGED_AT}
        assert _resurrected_against(clone, merged) == []
        try:
            found = _resurrected_against(clone, merged, started=time.monotonic() - mod.HOOK_BUDGET_SECONDS)
        except AssertionError as exc:
            assert "budget" in str(exc), exc
            return "an expected [] passes with time left, and raises rather than passing once the budget is spent"
    raise AssertionError(f"a spent budget returned {found} instead of raising")


def test_late_commits_message_says_who_acts_and_gives_each_command() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        msg = _run_main(MAIN_CWD, "sid-late", Path(tmp),
                        resurrected=lambda: ["draft/2098-01-02", "draft/2098-01-01-late"])
    assert "The first session to see this" in msg, msg
    for branch in ("draft/2098-01-02", "draft/2098-01-01-late"):
        assert f"reconcile-late-stubs.py {branch}" in msg, msg
    assert "resurrected" not in msg.lower(), msg
    return "the warning names who acts, and gives a runnable command for each flagged branch"


def test_stale_recovery_noop_on_todays_branch() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "engineering-journal"
        root.mkdir()
        _init_canonical_fixture(root)
        _checkout_draft_branch(root, FAKE_TODAY, minutes_ago=20)  # idle, but it IS today
        result = _stale_recovery_against(root)
        assert result is None, f"today's branch must never be touched; got {result!r}"
        assert _current_branch(root) == f"draft/{FAKE_TODAY}", \
            f"branch must be unchanged; got {_current_branch(root)!r}"
    return "on today's own draft branch, no message and no checkout, regardless of idle time"


def test_stale_recovery_noop_when_dirty() -> str:
    """THE core safety-property proof (dev-env#911): a stale, sufficiently idle branch with
    an uncommitted change must NEVER be auto-checked-out, no matter how safe the idle time
    alone would otherwise make it look."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "engineering-journal"
        root.mkdir()
        _init_canonical_fixture(root)
        _checkout_draft_branch(root, FAKE_STALE_DATE, minutes_ago=60)  # plenty idle
        _make_dirty(root)
        result = _stale_recovery_against(root)
        assert result is None, f"a dirty tree must never be auto-touched; got {result!r}"
        assert _current_branch(root) == f"draft/{FAKE_STALE_DATE}", \
            f"checkout must NOT happen on a dirty tree; got {_current_branch(root)!r}"
        status = _run_git(root, "status", "--porcelain").stdout
        assert "dirty.txt" in status, "the uncommitted change itself must also be untouched"
    return "stale + idle + DIRTY -> no message, no checkout: the single most important safety property"


def test_stale_recovery_noop_when_recently_committed() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "engineering-journal"
        root.mkdir()
        _init_canonical_fixture(root)
        _checkout_draft_branch(root, FAKE_STALE_DATE, minutes_ago=2)  # well under the 15min bar
        result = _stale_recovery_against(root)
        assert result is None, f"a recent (in-flight) hop must not be touched; got {result!r}"
        assert _current_branch(root) == f"draft/{FAKE_STALE_DATE}", \
            f"branch must be unchanged; got {_current_branch(root)!r}"
    return "stale + clean but recently committed (<15min) -> no message, no checkout"


def test_stale_recovery_noop_when_just_checked_out() -> str:
    """THE regression pin for the bug PR #912's own review caught: idle time must be measured
    from the last time HEAD moved (checkout OR commit), never from the stale branch's own
    tip-commit time. A naive tip-commit-time signal would already read as "idle" the INSTANT
    a session checks the branch out, since a genuinely stale branch's last real commit is, by
    construction, already old -- giving a legitimate in-flight checkout ZERO of the headroom
    STALE_CANONICAL_IDLE_MINUTES is meant to provide, and exposing it to exactly the
    collision dev-env#911 is about."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "engineering-journal"
        root.mkdir()
        _init_canonical_fixture(root)
        # The branch's own tip commit is VERY old -- this alone would satisfy a (buggy)
        # tip-commit-time idle check immediately, with no checkout-time protection at all.
        _checkout_draft_branch(root, FAKE_STALE_DATE, minutes_ago=1000)
        _run_git(root, "checkout", "-q", "main")
        # Simulate a session legitimately (and freshly) checking the stale branch back out
        # right now -- e.g. to commit an orphaned shard deletion per ADR-119 decision 3 --
        # with no new commit yet.
        _run_git(root, "checkout", "-q", f"draft/{FAKE_STALE_DATE}")
        result = _stale_recovery_against(root)
        assert result is None, \
            f"a just-checked-out branch must not be touched, even if its OWN tip commit is ancient; got {result!r}"
        assert _current_branch(root) == f"draft/{FAKE_STALE_DATE}", \
            f"checkout must NOT happen right after a fresh legitimate checkout; got {_current_branch(root)!r}"
    return "stale branch with an ancient tip commit, but JUST checked out -> no message, no checkout"


def test_stale_recovery_restores_when_clean_and_idle() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "engineering-journal"
        root.mkdir()
        _init_canonical_fixture(root)
        _checkout_draft_branch(root, FAKE_STALE_DATE, minutes_ago=20)
        result = _stale_recovery_against(root)
        assert result and f"draft/{FAKE_STALE_DATE}" in result, f"expected a recovery message; got {result!r}"
        assert "restored to main" in result, result
        assert _current_branch(root) == "main", \
            f"the canonical must actually be back on main; got {_current_branch(root)!r}"
    return "stale + clean + idle >=15min -> auto-restored to main, confirmed against the real repo"


def main() -> int:
    tests = [
        ("branch_date parses plain and suffixed draft branches", test_branch_date_parses_plain_and_suffixed),
        ("branch_date rejects non-draft and malformed names", test_branch_date_rejects_non_draft_and_non_dates),
        ("mismatched stubs are only the newer-dated ones", test_mismatched_stub_paths_flags_only_newer_dates),
        ("non-convention stub filenames ignored", test_mismatched_stub_paths_ignores_non_convention_names),
        ("no findings on a branch matching its own date", test_mismatched_stub_paths_empty_when_branch_is_current),
        ("date check is digit-strict, not separator-only", test_mismatched_stub_paths_requires_digits_not_just_separators),
        ("rollover silent on same-date / non-draft branches", test_format_day_rollover_silent_on_same_date_and_non_draft),
        ("recommended command is idempotent when today's branch exists", test_format_day_rollover_command_is_idempotent_when_branch_exists),
        ("recommended command never pulls through FETCH_HEAD", test_format_day_rollover_command_never_pulls),
        ("dirty canonical gets a caution, not a blind switch", test_format_day_rollover_warns_on_dirty_canonical),
        ("message states the branch-move-before-commit ordering", test_format_day_rollover_states_the_ordering_constraint),
        ("mismatch summary names every affected project", test_format_day_rollover_summarizes_projects),
        ("summarize_by_project counts and sorts", test_summarize_by_project_counts_and_sorts),
        ("composed dates count only files directly in a project dir", test_composed_dates_count_only_files_directly_in_a_project_dir),
        ("composed project dates count only files directly in a project dir", test_composed_project_dates_count_only_files_directly_in_a_project_dir),
        ("worktree session: rollover and incomplete journals, not checks 1 and 3", test_main_worktree_session_gets_rollover_and_incomplete_journals),
        ("worktree session: open journal PRs listed in the same message", test_main_worktree_lists_open_journal_prs),
        ("a failed gh fails open", test_main_gh_failure_fails_open),
        ("incomplete journals told once per session; quiet runs re-check", test_main_incomplete_journals_told_once_per_session),
        ("open_journal_prs parses one gh call and fails open", test_open_journal_prs_parses_and_fails_open),
        ("a partial read tells the rest later without repeating", test_main_partial_read_tells_the_rest_later_without_repeating),
        ("main checkout: rollover plus checks 1-3", test_main_non_worktree_session_gets_everything),
        ("worktree emission does not suppress checks 1-3", test_main_worktree_emission_does_not_suppress_canonical_checks),
        ("rollover re-suppresses within the recheck window", test_main_rollover_resuppresses_within_the_recheck_window),
        ("a quiet run still arms the sentinel", test_main_quiet_run_still_arms_the_sentinel),
        ("remote-ahead advisory names the recovery and prints once", test_main_remote_ahead_advisory_prints_once_per_window),
        ("remote-ahead (two clones): remote tip not in HEAD -> advisory", test_remote_ahead_true_when_remote_tip_not_in_head),
        ("remote-ahead (two clones): after merging the tip -> no advisory", test_remote_ahead_false_after_merging_the_remote_tip),
        ("remote-ahead (two clones): no remote branch for today -> no advisory", test_remote_ahead_false_without_a_remote_branch_for_today),
        ("remote-ahead (two clones): today composed on main -> no advisory", test_remote_ahead_false_once_today_is_composed_on_main),
        ("stale-recovery: silent cases (today/non-draft/dirty/under-threshold/unknown-idle)", test_stale_canonical_recovery_decision_silent_cases),
        ("stale-recovery: dirty short-circuits before idle is consulted", test_stale_canonical_recovery_decision_dirty_short_circuits_before_idle),
        ("stale-recovery: fires when clean and idle >= threshold", test_stale_canonical_recovery_decision_fires_when_clean_and_idle),
        ("stale-recovery: suffixed branch dated today is not stale", test_stale_canonical_recovery_decision_suffixed_branch_matches_today),
        ("late commits: a kept branch without them is not flagged, one with them is", test_late_commits_kept_branch_without_them_is_not_flagged),
        ("late commits: the cutoff is the day's last merge", test_late_commits_cutoff_is_the_days_last_merge),
        ("late commits: both heads are read and the latest merge wins", test_last_merged_at_reads_both_heads_and_takes_the_latest),
        ("late commits: main's history on a later-cut branch is not late", test_late_commits_main_history_on_a_later_cut_is_not_late),
        ("late commits: a suffixed branch is named in full", test_late_commits_suffixed_branch_is_named_in_full),
        ("late commits: already reconciled commits are not flagged", test_late_commits_already_reconciled_are_not_flagged),
        ("late commits: no PR, today and uncomposed days are left alone", test_late_commits_uncomposed_today_and_no_pr_are_not_flagged),
        ("late commits: a failed lookup reports nothing and logs it", test_late_commits_failed_lookup_reports_nothing_and_logs_it),
        ("late commits: commits with no session content are not flagged", test_late_commits_without_session_content_are_not_flagged),
        ("late commits: a late parent under an older child is found", test_late_commits_with_an_older_child_are_still_found),
        ("late commits: a branch name with shell characters is never reported", test_late_commits_branch_with_shell_characters_is_never_reported),
        ("late commits: a spent time budget stops the check", test_seconds_left_raises_once_the_budget_is_spent),
        ("late commits: a spent budget fails the helper instead of reading as no findings", test_late_commits_spent_budget_fails_the_helper),
        ("late commits: the message says who acts and gives each command", test_late_commits_message_says_who_acts_and_gives_each_command),
        ("stale-recovery (real repo): today's branch never touched", test_stale_recovery_noop_on_todays_branch),
        ("stale-recovery (real repo): dirty tree -> checkout does NOT happen", test_stale_recovery_noop_when_dirty),
        ("stale-recovery (real repo): recent commit (<15min) -> no-op", test_stale_recovery_noop_when_recently_committed),
        ("stale-recovery (real repo): just checked out (ancient tip commit) -> no-op", test_stale_recovery_noop_when_just_checked_out),
        ("stale-recovery (real repo): clean + idle -> auto-restores to main", test_stale_recovery_restores_when_clean_and_idle),
    ]
    # A test reading the hook's import-time clock would pass or fail by how long earlier tests
    # took (dev-env#1288). Spent from the start, it fails on every run instead.
    mod.HOOK_STARTED = time.monotonic() - mod.HOOK_BUDGET_SECONDS
    # The real-repo tests spend nearly all their time launching git, each launch waiting
    # seconds on a loaded machine, so they run on a pool after every other test has finished:
    # some of those swap module-wide state (subprocess.run, stdin, stdout) that a pooled test
    # would see. Results print in list order (dev-env#1644, as dev-env#1616 did).
    serial = [case for case in tests if case[1] not in _REAL_REPO]
    pooled = [case for case in tests if case[1] in _REAL_REPO]
    assert len(pooled) == len(_REAL_REPO), "a _REAL_REPO test is missing from the list"
    results = {case[1]: _run_case(case) for case in serial}
    with ThreadPoolExecutor(_WORKERS) as pool:
        results.update(zip((case[1] for case in pooled), pool.map(_run_case, pooled)))
    failed = 0
    for _name, fn in tests:
        ok, lines = results[fn]
        failed += not ok
        print("\n".join(lines))
    print(f"\nTests: {len(tests) - failed} passed, 0 skipped, {failed} failed")
    return 1 if failed else 0


def _run_case(case) -> tuple[bool, list[str]]:
    name, fn = case
    try:
        return True, [f"PASS: {name}", f"      {fn()}"]
    except AssertionError as exc:
        return False, [f"FAIL: {name}", f"      {exc}"]
    except Exception as exc:  # noqa: BLE001 -- the real-repo tests spawn git subprocesses
        # (check=True) that can raise CalledProcessError on unexpected fixture failure;
        # without this, an uncaught non-AssertionError exception would abort main()'s
        # loop entirely (killing every subsequent test) instead of reporting one clean
        # FAIL line, matching test_journal_canonical_guard.py's more defensive pattern
        # for the same real-subprocess-fixture test style.
        return False, [f"ERROR: {name}: {type(exc).__name__}: {exc}"]


# Each builds its own repos in its own temp folder, and holds _MOD_LOCK while it points the
# hook's module globals at them, so these may run at the same time as each other.
_REAL_REPO = {
    test_remote_ahead_true_when_remote_tip_not_in_head,
    test_remote_ahead_false_after_merging_the_remote_tip,
    test_remote_ahead_false_without_a_remote_branch_for_today,
    test_remote_ahead_false_once_today_is_composed_on_main,
    test_late_commits_kept_branch_without_them_is_not_flagged,
    test_late_commits_cutoff_is_the_days_last_merge,
    test_late_commits_main_history_on_a_later_cut_is_not_late,
    test_late_commits_suffixed_branch_is_named_in_full,
    test_late_commits_already_reconciled_are_not_flagged,
    test_late_commits_uncomposed_today_and_no_pr_are_not_flagged,
    test_late_commits_failed_lookup_reports_nothing_and_logs_it,
    test_late_commits_without_session_content_are_not_flagged,
    test_late_commits_with_an_older_child_are_still_found,
    test_late_commits_branch_with_shell_characters_is_never_reported,
    test_late_commits_spent_budget_fails_the_helper,
    test_stale_recovery_noop_on_todays_branch,
    test_stale_recovery_noop_when_dirty,
    test_stale_recovery_noop_when_recently_committed,
    test_stale_recovery_noop_when_just_checked_out,
    test_stale_recovery_restores_when_clean_and_idle,
}


if __name__ == "__main__":
    sys.exit(main())
