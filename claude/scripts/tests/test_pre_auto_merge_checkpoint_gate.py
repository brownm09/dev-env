#!/usr/bin/env python3
"""Tests for pre-auto-merge-checkpoint-gate.py's pure helpers (ADR-083).

Exercises the hook's flag-parsing, marker-parsing, freshness-comparison, and qualifying-comment
selection logic offline (no disk, no network, no gh) -- the pure-helper coverage layer, added
alongside the behavioral self-test `test-auto-merge-checkpoint-gate.sh` (which drives the real
hook end-to-end via the MERGE_GATE_TEST_JSON seam to pin the allow/block decision paths named in
ADR-083's Follow-up item 3). `main()`'s stdin/exit-2 plumbing and the live `gh pr view` call
(`_fetch_pr_json`, reused from `pre-merge-findings-gate.py` and already covered by that file's own
test suite) are not covered here -- pure-helper convention, matching
`test_pre_merge_findings_gate.py`'s own scope note.

Exception: the author-filter cases (dev-env#1464) run the real hook through the
MERGE_GATE_TEST_JSON seam, since the filter lives in `main()`; they isolate the heartbeat ledger.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _heartbeat_isolation import isolate_heartbeat  # noqa: E402

isolate_heartbeat()  # the author-filter cases below run the real hook (dev-env#1464)

# ---------------------------------------------------------------------------
# Load the module under test without executing main()
# ---------------------------------------------------------------------------
_SCRIPT = os.path.join(os.path.dirname(__file__), "..", "pre-auto-merge-checkpoint-gate.py")
# The script imports _winsubp/_hookio (siblings in scripts/) and dynamically loads its own sibling
# pre-merge-findings-gate.py; make all of them resolvable.
sys.path.insert(0, os.path.dirname(_SCRIPT))
spec = importlib.util.spec_from_file_location("pre_auto_merge_checkpoint_gate", _SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

wants_auto_merge = mod.wants_auto_merge
_merge_tail = mod._merge_tail
_is_stale = mod._is_stale
_qualifying_comment = mod._qualifying_comment
_CHECKPOINTS_RE = mod._CHECKPOINTS_RE
_VALID_ADR_WARRANT = mod._VALID_ADR_WARRANT
_VALID_DOC_RECONCILIATION = mod._VALID_DOC_RECONCILIATION
is_pr_merge_command = mod.is_pr_merge_command

# is_merge_help_only lives in _hookio (a sibling); its directory is already on sys.path.
from _hookio import is_merge_help_only  # noqa: E402


# ---------------------------------------------------------------------------
# wants_auto_merge / --auto flag detection
# ---------------------------------------------------------------------------

def test_bare_auto():
    assert wants_auto_merge("gh pr merge 999 --auto --squash")

def test_auto_every_predicate_spelling():
    # dev-env#1168 review: gh.exe/uppercase merges reach this gate now, so
    # --auto must be seen on them too, or the fail-closed gate is bypassed.
    for command in ("gh.exe pr merge 999 --auto", "GH PR MERGE 999 --auto", "X=1 gh pr merge 999 --auto"):
        assert is_pr_merge_command(command), command
        assert wants_auto_merge(command), command

def test_auto_equals_true():
    assert wants_auto_merge("gh pr merge --auto=true --squash")

def test_auto_equals_false_is_falsy():
    assert not wants_auto_merge("gh pr merge --auto=false --squash")

def test_auto_equals_zero_is_falsy():
    assert not wants_auto_merge("gh pr merge --auto=0 --squash")

def test_auto_equals_no_is_falsy():
    assert not wants_auto_merge("gh pr merge --auto=no --squash")

def test_auto_equals_quoted_false_is_falsy():
    # Quote-stripping is a deliberate improvement over is_mutating_gh_segment's
    # --delete-branch=false precedent, which doesn't strip quotes.
    assert not wants_auto_merge("gh pr merge --auto='false' --squash")
    assert not wants_auto_merge('gh pr merge --auto="false" --squash')

def test_no_auto_at_all():
    assert not wants_auto_merge("gh pr merge --squash --delete-branch")

def test_disable_auto_is_not_auto():
    # --disable-auto turns OFF a pending auto-merge -- always safe, never in scope here.
    assert not wants_auto_merge("gh pr merge --disable-auto")

def test_auto_survives_cd_chain():
    assert wants_auto_merge("cd C:/Users/brown/Git/dev-env && gh pr merge --auto --squash")

def test_auto_scoped_to_merge_tail_not_earlier_chain_segment():
    # --auto appearing before the merge statement, in an unrelated earlier command, must not count.
    assert not wants_auto_merge("echo --auto && gh pr merge --squash")

def test_auto_scoped_to_merge_tail_before_a_background_ampersand():
    # dev-env#1474: a background `&` ends the merge statement, as `_parse_merge_target` reads it.
    assert not wants_auto_merge("gh pr merge 5 --squash & echo --auto")
    assert wants_auto_merge("gh pr merge 5 --auto 2>&1")

def test_non_merge_command_never_matches():
    assert not wants_auto_merge("git status --auto")

def test_auto_inside_unrelated_flag_value_not_detected():
    # "--auto" appearing as prose inside a --body value's quoted text is not a real flag --
    # a plain whitespace-bounded regex (the pre-fix implementation) incorrectly matched this;
    # shlex tokenization correctly keeps it inside the --body token's own value.
    assert not wants_auto_merge('gh pr merge 123 --squash --body "please --auto merge this"')

def test_auto_shell_quoted_is_still_detected():
    # The shell strips quotes before gh ever sees argv, so `gh pr merge 123 --squash "--auto"`
    # is identical to an unquoted --auto from gh's own perspective -- a plain whitespace-bounded
    # regex (the pre-fix implementation) missed this because the quote character, not whitespace,
    # sat at the token boundary. This was a real bypass: a quoted --auto skipped this hook
    # entirely and reached the sibling gate alone.
    assert wants_auto_merge('gh pr merge 123 --squash "--auto"')

def test_unparseable_tail_defaults_to_wanting_auto():
    # An unterminated quote makes shlex.split raise ValueError -- fail toward the stricter gate
    # (assume --auto) rather than silently letting an unparseable command through ungated.
    assert wants_auto_merge('gh pr merge 123 --body "unterminated')

def test_merge_tail_boundary_not_truncated_by_quoted_separator():
    # dev-env#660, ADR-050 Amendment 20: _merge_tail's own end-boundary search
    # ("Stop at a shell separator") mirrored _parse_merge_target's PRE-fix
    # logic and ran against RAW (unmasked) text -- a && inside a quoted
    # --subject/--body value was mistaken for the real end of the invocation,
    # truncating away a real --auto that comes after it. Before this fix, this
    # specific shape happened to still resolve correctly (True) only because
    # the truncated, now-unterminated-quote tail made shlex.split raise
    # ValueError, landing on the fail-closed fallback above -- not because it
    # was actually parsed. This test pins the CORRECT parse, not the
    # accidental fallback: a real --auto after the quoted value is now found
    # directly, and _merge_tail itself returns the full, untruncated tail.
    command = 'gh pr merge 42 --subject "part1 && part2" --auto'
    assert _merge_tail(command) == ' 42 --subject "part1 && part2" --auto', _merge_tail(command)
    assert wants_auto_merge(command)

def test_merge_tail_boundary_still_excludes_real_chained_command():
    # A REAL top-level && chaining a sibling command must still bound the
    # tail -- the fix must not simply widen the boundary unconditionally.
    command = "gh pr merge 42 --auto && rm -rf /"
    assert _merge_tail(command) == " 42 --auto ", _merge_tail(command)
    assert wants_auto_merge(command)

def test_merge_tail_boundary_quoted_decoy_and_real_chain_combined():
    # Review finding on PR #668: a quoted && decoy AND a real trailing &&
    # chain combined in the SAME command -- the boundary-finder must pick the
    # FIRST unmasked separator, not be shadowed by the earlier masked decoy.
    command = 'gh pr merge 42 --subject "a && b" --auto && rm -rf /'
    assert _merge_tail(command) == ' 42 --subject "a && b" --auto ', _merge_tail(command)
    assert wants_auto_merge(command)


# ---------------------------------------------------------------------------
# Multi-line command shape (dev-env#823) -- shell backslash-newline continuations
# ---------------------------------------------------------------------------
# Each `\\\n` below is a Python-source escape for a single backslash followed by a newline,
# i.e. exactly the `\<newline>` line-continuation the shell joins into one logical command.

def test_multiline_plain_merge_not_detected_as_auto():
    # dev-env#823 root cause: a plain (non---auto) multi-line `gh pr merge --squash` written with
    # shell line-continuations must NOT be misdetected as --auto. Before the fix, _merge_tail's
    # \n-split truncated the tail at the first continuation, leaving a trailing backslash that made
    # wants_auto_merge's shlex.split raise ValueError and fall through to its fail-closed
    # `return True` -- blocking a plain merge (incident: PR #820, 2026-07-16).
    command = (
        'gh pr merge 820 --repo brownm09/dev-env --squash \\\n'
        '  --subject "docs(handoff): cross-session hand-offs are tiles" \\\n'
        '  --body "Closes #820."'
    )
    assert wants_auto_merge(command) is False

def test_multiline_merge_with_auto_same_line_still_detected():
    # The fix must not open a bypass: a multi-line command whose merge line GENUINELY carries
    # --auto must still be detected (the token would otherwise be dropped by the truncation the
    # pre-fix code applied, silently ungating a real --auto -- the exact hole the fail-closed
    # fallback exists to prevent).
    command = (
        'gh pr merge 820 --repo brownm09/dev-env --squash --auto \\\n'
        '  --subject "s" \\\n'
        '  --body "b"'
    )
    assert wants_auto_merge(command) is True

def test_multiline_merge_with_auto_on_continued_line_still_detected():
    # --auto living on a CONTINUED line (after a line-continuation) is the case the pre-fix
    # truncation dropped most directly -- it must survive the join and be detected.
    command = 'gh pr merge 820 --squash \\\n  --auto'
    assert wants_auto_merge(command) is True

def test_merge_tail_joins_multiline_continuations():
    # _merge_tail returns the single logical line the shell sees: no backslash-newline survives,
    # no dangling trailing backslash, and the full argument set (not just the first physical line)
    # is preserved -- so shlex downstream can tokenize it without raising.
    command = 'gh pr merge 820 --squash \\\n  --subject "x" \\\n  --body "y"'
    tail = _merge_tail(command)
    assert '\\\n' not in tail
    assert not tail.rstrip().endswith('\\')
    assert '--subject' in tail and '--body' in tail


# ---------------------------------------------------------------------------
# is_merge_help_only composition with --auto (dev-env#557's guard, exercised alongside --auto)
# ---------------------------------------------------------------------------

def test_auto_help_is_help_only():
    # gh pr merge --auto --help must still resolve as help-only downstream, even though
    # wants_auto_merge itself correctly reports True for the --auto token's presence -- the hook's
    # actual check order (is_pr_merge_command -> wants_auto_merge -> is_merge_help_only) reaches
    # this guard and exits 0 before any live PR lookup.
    command = "gh pr merge --auto --help"
    assert wants_auto_merge(command) is True
    assert is_merge_help_only(command) is True
    return "gh pr merge --auto --help: wants_auto_merge True, is_merge_help_only True -> hook exits 0 via the help-only check"


# ---------------------------------------------------------------------------
# premerge-checkpoints marker parsing
# ---------------------------------------------------------------------------

def test_checkpoints_marker_parses_valid_values():
    body = "<!-- premerge-checkpoints: adr_warrant=written doc_reconciliation=updated -->"
    m = _CHECKPOINTS_RE.search(body)
    assert m is not None
    assert m.groups() == ("written", "updated")

def test_checkpoints_marker_parses_missing_values():
    body = "<!-- premerge-checkpoints: adr_warrant=missing doc_reconciliation=missing -->"
    m = _CHECKPOINTS_RE.search(body)
    assert m is not None
    assert m.groups() == ("missing", "missing")

def test_checkpoints_marker_absent():
    assert _CHECKPOINTS_RE.search("just a normal comment, no marker here") is None

def test_checkpoints_marker_alongside_review_findings_marker():
    body = (
        "Review done.\n"
        "<!-- review-findings: blocking=0 non_blocking=0 -->\n"
        "<!-- premerge-checkpoints: adr_warrant=not-warranted doc_reconciliation=not-applicable -->"
    )
    m = _CHECKPOINTS_RE.search(body)
    assert m is not None
    assert m.groups() == ("not-warranted", "not-applicable")

def test_valid_value_sets_reject_missing():
    # "missing" is a deliberate third literal that must NOT satisfy either valid-value set --
    # it exists so an unresolved gap is visibly recorded rather than silently blank, while still
    # correctly failing the hook's validity check.
    assert "missing" not in _VALID_ADR_WARRANT
    assert "missing" not in _VALID_DOC_RECONCILIATION
    assert _VALID_ADR_WARRANT == {"written", "not-warranted"}
    assert _VALID_DOC_RECONCILIATION == {"updated", "not-applicable"}


# ---------------------------------------------------------------------------
# freshness comparison (_is_stale)
# ---------------------------------------------------------------------------

def test_fresh_comment_after_head_commit_is_not_stale():
    assert not _is_stale(comment_created_at="2026-07-05T10:00:00Z", head_committed_at="2026-07-05T09:00:00Z")

def test_stale_comment_before_head_commit_is_stale():
    assert _is_stale(comment_created_at="2026-07-04T06:52:08Z", head_committed_at="2026-07-04T06:54:43Z")

def test_equal_timestamps_are_not_stale():
    # "not older than" -- equal counts as fresh, not stale.
    ts = "2026-07-05T10:00:00Z"
    assert not _is_stale(comment_created_at=ts, head_committed_at=ts)


# ---------------------------------------------------------------------------
# _qualifying_comment -- single-comment-carries-both-markers requirement
# ---------------------------------------------------------------------------

_FINDINGS_CLEAN = "<!-- review-findings: blocking=0 non_blocking=0 -->"
_CHECKPOINTS_OK = "<!-- premerge-checkpoints: adr_warrant=written doc_reconciliation=updated -->"

def test_qualifying_comment_requires_both_markers_together():
    # Each comment carries only ONE of the two markers -- neither qualifies on its own, and
    # crucially this must not be satisfied by combining across the two comments.
    comments = [
        {"body": _FINDINGS_CLEAN},
        {"body": _CHECKPOINTS_OK},
    ]
    assert _qualifying_comment(comments) is None

def test_qualifying_comment_finds_comment_with_both():
    comments = [
        {"body": "unrelated comment"},
        {"body": f"{_FINDINGS_CLEAN}\n{_CHECKPOINTS_OK}"},
    ]
    found = _qualifying_comment(comments)
    assert found is not None
    _, mk, ck = found
    assert mk.groups() == ("0", "0")
    assert ck.groups() == ("written", "updated")

def test_qualifying_comment_last_wins_over_earlier_qualifying_comment():
    older = f"{_FINDINGS_CLEAN}\n<!-- premerge-checkpoints: adr_warrant=missing doc_reconciliation=updated -->"
    newer = f"{_FINDINGS_CLEAN}\n{_CHECKPOINTS_OK}"
    comments = [{"body": older}, {"body": newer}]
    _, _, ck = _qualifying_comment(comments)
    assert ck.groups() == ("written", "updated")  # the LATER comment's values win, not the earlier

def test_qualifying_comment_marker_order_within_comment_does_not_matter():
    reversed_order = f"{_CHECKPOINTS_OK}\n{_FINDINGS_CLEAN}"
    assert _qualifying_comment([{"body": reversed_order}]) is not None

def test_qualifying_comment_empty_list():
    assert _qualifying_comment([]) is None

def test_qualifying_comment_last_match_wins_within_a_single_comment_body():
    # A single comment quoting an earlier stale marker for context, followed by its own real,
    # current marker later in the same body -- must bind to the LATER occurrence, not the
    # first one .search() would return. Confirmed as a real (if inherited from the sibling
    # gate's identical pattern) gap during review; higher-stakes here given fail-closed/no-override.
    body = (
        f"quoting the old review for context: {_FINDINGS_CLEAN.replace('blocking=0', 'blocking=5')}"
        f"<!-- premerge-checkpoints: adr_warrant=missing doc_reconciliation=missing -->\n"
        f"actual current status: {_FINDINGS_CLEAN}{_CHECKPOINTS_OK}"
    )
    found = _qualifying_comment([{"body": body}])
    assert found is not None
    _, mk, ck = found
    assert mk.groups() == ("0", "0")
    assert ck.groups() == ("written", "updated")


# ---------------------------------------------------------------------------
# Only the user's own markers count (dev-env#1464): the real hook, via MERGE_GATE_TEST_JSON
# ---------------------------------------------------------------------------

def _run_auto_gate(comments, unknown=False):
    pr = {"number": 7, "body": "no disposition", "comments": comments,
          "commits": [{"committedDate": "2026-07-05T09:00:00Z"}]}
    if unknown:
        pr["viewerUnknown"] = True
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "pr.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(pr, f)
        payload = json.dumps({"tool_name": "Bash", "cwd": d,
                              "tool_input": {"command": "gh pr merge 7 --repo o/r --auto --squash"}})
        return subprocess.run([sys.executable, os.path.abspath(_SCRIPT)], input=payload, text=True,
                              capture_output=True, env=dict(os.environ, MERGE_GATE_TEST_JSON=path))


def _review(mine, findings=_FINDINGS_CLEAN):
    return {"body": f"{findings}\n{_CHECKPOINTS_OK}", "createdAt": "2026-07-05T10:00:00Z",
            "viewerDidAuthor": mine}


def test_auto_gate_known_good_own_review_allows():
    r = _run_auto_gate([_review(True)])
    assert r.returncode == 0, r.stderr

def test_auto_gate_known_bad_stranger_review_blocks():
    r = _run_auto_gate([_review(True, "<!-- review-findings: blocking=1 non_blocking=0 -->"), _review(False)])
    assert r.returncode == 2, r.stderr
    assert "1 blocking" in r.stderr, r.stderr  # the user's own review decides, not the stranger's

def test_auto_gate_stranger_review_alone_is_no_review():
    r = _run_auto_gate([_review(False)])
    assert r.returncode == 2 and "no single comment of the user's" in r.stderr, r.stderr

def test_auto_gate_unknown_viewer_blocks():
    r = _run_auto_gate([_review(True)], unknown=True)
    assert r.returncode == 2 and "GET /user" in r.stderr, r.stderr


# ---------------------------------------------------------------------------
# Reused is_pr_merge_command composition sanity (imported from pre-merge-findings-gate.py)
# ---------------------------------------------------------------------------

def test_is_pr_merge_command_reused_correctly():
    assert is_pr_merge_command("gh pr merge 999 --auto --squash") is True
    assert is_pr_merge_command("git status") is False


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = failed = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
            passed += 1
        except Exception as e:
            print(f"  FAIL  {t.__name__}: {e}")
            failed += 1
    total = passed + failed
    print(f"\nTests: {passed} passed, 0 skipped, {failed} failed")
    sys.exit(1 if failed else 0)
