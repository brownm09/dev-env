#!/usr/bin/env python3
"""Tests for pre-merge-findings-gate.py's is_pr_merge_command pure helper, and for the
author filter (dev-env#1464): `_own_comments` and `_findings_block` count a /review marker only
from the user's own comment (`viewerDidAuthor`), and with an unknown viewer let the marker with
the most findings decide.

Exercises the command-detection predicate offline (no disk, no network, no
gh). This is the file's *pure-helper* coverage layer, added alongside the
existing behavioral self-test `test-merge-findings-gate.sh` (which drives the
real hook end-to-end via the MERGE_GATE_TEST_JSON seam to pin the
clean-review / open-findings / disposition-recorded / no-marker / gh-failure
decision paths). `_parse_merge_target`, `_fetch_pr_json`, and the stdin/exit-2
plumbing are not covered here (pure-helper convention; `_parse_merge_target`
is already exercised by the shell test's step 7).

dev-env#557: `main()` adds `if is_merge_help_only(command): sys.exit(0)`
immediately after its existing `if not is_pr_merge_command(command): sys.exit(0)`
gate, so a `gh pr merge --help` command is never evaluated against — or
blocked on — an unrelated PR's review findings (it exits before ever reaching
`_fetch_pr_json`'s live `gh pr view` call). `is_merge_help_only` itself is
exhaustively tested in `test_hookio.py`; the shell test's new case [6b] proves
the guard fires end-to-end with no `MERGE_GATE_TEST_JSON` seam set at all
(if the guard did not fire, that would fall through to a live `gh` call). The
pure test below additionally pins that `is_pr_merge_command` (the predicate
the new guard sits behind) is True for the same `--help` command
`is_merge_help_only` also returns True for — i.e. the guard's own upstream
gate does not accidentally exclude the shape the fix targets.
"""
import importlib.util
import os
import sys

# ---------------------------------------------------------------------------
# Load the module under test without executing main()
# ---------------------------------------------------------------------------
_SCRIPT = os.path.join(os.path.dirname(__file__), "..", "pre-merge-findings-gate.py")
# The script imports _winsubp and _hookio (siblings in scripts/); make them resolvable.
sys.path.insert(0, os.path.dirname(_SCRIPT))
spec = importlib.util.spec_from_file_location("pre_merge_findings_gate", _SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

is_pr_merge_command = mod.is_pr_merge_command

# is_merge_help_only lives in _hookio (a sibling); its directory is already
# on sys.path via the insert above.
from _hookio import is_merge_help_only  # noqa: E402


# ---------------------------------------------------------------------------
# is_pr_merge_command tests
# ---------------------------------------------------------------------------

def test_bare_merge():
    assert is_pr_merge_command("gh pr merge 999 --repo o/r --squash --delete-branch")

def test_merge_chained():
    assert is_pr_merge_command("git fetch origin && gh pr merge --squash")

def test_merge_cd_chained():
    assert is_pr_merge_command("cd C:/Users/brown/Git/dev-env && gh pr merge --squash")

def test_non_merge_gh_command():
    assert not is_pr_merge_command("gh pr view 999 --repo o/r")

def test_unrelated_command():
    assert not is_pr_merge_command("git status")

def test_parse_merge_target_every_predicate_spelling():
    # dev-env#1168 review: is_pr_merge_command admits gh.exe, uppercase and
    # env-prefixed merges, so the target parser must too, or the gate fetches
    # the cwd branch's PR instead of the one named in the command.
    for command in ("gh.exe pr merge 42 --repo o/r", "GH PR MERGE 42 --repo o/r",
                    "ALLOW_CANONICAL_MUTATE=1 gh pr merge 42 --repo o/r -d"):
        assert is_pr_merge_command(command), command
        assert mod._parse_merge_target(command) == ("42", "o/r"), command

def test_parse_merge_target_gh_repo_and_attached_r():
    # dev-env#1468: these name the repo, so the gate must read that repo's PR.
    for command in ("GH_REPO=o/r gh pr merge 5", "gh pr merge 5 -Ro/r", "GH_REPO='o/r' gh pr merge 5",
                    "X=1 GH_REPO=o/r gh pr merge 5 --squash", "cd /x && GH_REPO=o/r gh pr merge 5"):
        assert mod._parse_merge_target(command) == ("5", "o/r"), command
    # gh lets --repo override GH_REPO.
    assert mod._parse_merge_target("GH_REPO=a/b gh pr merge 5 --repo o/r") == ("5", "o/r")
    # Known-good: no repo named, or the name only appears in prose.
    assert mod._parse_merge_target("gh pr merge 5 -r") == ("5", None)
    assert mod._parse_merge_target('gh pr merge 5 --subject "GH_REPO=o/r"') == ("5", None)


def test_parse_merge_target_stops_at_a_background_ampersand():
    # dev-env#1474: the `&` was read as the PR, so the gate read no PR and failed open.
    assert mod._parse_merge_target("gh pr merge --squash & sleep 1") == (None, None)
    assert mod._parse_merge_target("gh pr merge 5 --repo o/r 2>&1") == ("5", "o/r")


def test_parse_merge_target_reads_quoted_values():
    # Review finding: quoted values came back masked (`"$N"` as `####`), so the PR read failed and
    # the gate failed open. The real text comes back, quotes removed.
    assert mod._parse_merge_target('gh pr merge "$N" --squash') == ("$N", None)
    assert mod._parse_merge_target('gh pr merge 5 --repo "o/r"') == ("5", "o/r")
    assert mod._parse_merge_target("gh pr merge 5 -R'o/r'") == ("5", "o/r")
    assert mod._parse_merge_target('gh pr merge "https://github.com/o/r/pull/5"') == (
        "https://github.com/o/r/pull/5", None)
    # A quoted --subject value is still skipped whole.
    assert mod._parse_merge_target('gh pr merge 5 --subject "a b --repo x/y" --repo o/r') == ("5", "o/r")
    # Re-review findings: a merge mentioned inside quotes isn't the merge, and the -F/--body-file
    # and -A values aren't the PR.
    assert mod._parse_merge_target('echo "gh pr merge 99"; gh pr merge 5') == ("5", None)
    for flag in ("-F", "--body-file", "-A"):
        assert mod._parse_merge_target(f"gh pr merge {flag} x.txt 5") == ("5", None), flag


def test_parse_merge_target_stops_at_subshell_close():
    # dev-env#1468: `(gh pr merge 5)` read the ref as "5)".
    assert mod._parse_merge_target("(gh pr merge 5 --squash)") == ("5", None)
    assert mod._parse_merge_target("(gh pr merge 5 -R o/r) && echo done") == ("5", "o/r")
    assert mod._parse_merge_target('gh pr merge 5 --subject "fix (x)" --repo o/r') == ("5", "o/r")


def test_merge_heredoc_body_not_matched():
    # dev-env#499: a "gh pr merge" mentioned only inside a heredoc body
    # (e.g. as prose in a commit message) must not count as a genuine
    # top-level invocation -- it must not pay this hook's live `gh pr view`
    # call for a command that never actually merges.
    command = 'git commit -m "$(cat <<\'EOF\'\nmentions gh pr merge in prose\nEOF\n)"'
    assert is_pr_merge_command(command) is False


# ---------------------------------------------------------------------------
# is_merge_help_only composition (dev-env#557)
# ---------------------------------------------------------------------------

def test_help_command_is_pr_merge_command_and_is_help_only():
    # The new guard sits BEHIND is_pr_merge_command's own gate -- confirm a
    # --help command still passes that upstream gate (so the new guard is
    # actually reached), and that is_merge_help_only correctly classifies it.
    command = "gh pr merge --help"
    assert is_pr_merge_command(command) is True, "gh pr merge --help must still pass the upstream gate"
    assert is_merge_help_only(command) is True
    return "gh pr merge --help: passes is_pr_merge_command, is_merge_help_only True -> new guard fires (dev-env#557)"


def test_unresolved_real_merge_command_is_not_help_only():
    # A genuine merge command (no --help anywhere) must not be excluded by
    # the new guard -- the findings-gate evaluation must still proceed.
    command = "gh pr merge 999 --repo o/r --squash --delete-branch"
    assert is_pr_merge_command(command) is True
    assert is_merge_help_only(command) is False
    return "real merge command (no --help) -> is_merge_help_only False (findings evaluation unaffected)"


# ---------------------------------------------------------------------------
# Only the user's own /review markers count (dev-env#1464)
# ---------------------------------------------------------------------------

OPEN = "<!-- review-findings: blocking=1 non_blocking=0 -->"
CLEAN = "<!-- review-findings: blocking=0 non_blocking=0 -->"


def _pr(*comments, unknown=False):
    p = {"number": 7, "body": "no disposition here",
         "comments": [{"body": b, "viewerDidAuthor": mine} for b, mine in comments]}
    if unknown:
        p["viewerUnknown"] = True
    return p


def test_own_comments_keeps_only_viewer_authored():
    p = {"comments": [{"body": "a", "viewerDidAuthor": True}, {"body": "b", "viewerDidAuthor": False},
                      {"body": "c"}, {"body": "d", "viewerDidAuthor": "true"}]}
    assert [c["body"] for c in mod._own_comments(p)] == ["a"]


def test_known_good_own_clean_rereview_allows():
    assert mod._findings_block(_pr((OPEN, True), (CLEAN, True)), "7") is None


def test_known_bad_stranger_clean_marker_after_real_review_blocks():
    msg = mod._findings_block(_pr((OPEN, True), (CLEAN, False)), "7")
    assert msg and "1 blocking" in msg, msg


def test_stranger_marker_alone_is_not_a_review():
    assert mod._findings_block(_pr((OPEN, False)), "7") is None


def test_unknown_viewer_most_findings_decides():
    # Nobody can be shown to be the user, so a later clean marker can't hide the open one.
    msg = mod._findings_block(_pr((OPEN, False), (CLEAN, False), unknown=True), "7")
    assert msg and "1 blocking" in msg, msg
    assert "may be a stranger's" in msg, msg  # says why an earlier review still counts
    assert mod._findings_block(_pr((CLEAN, False), unknown=True), "7") is None
    assert "stranger" not in mod._findings_block(_pr((OPEN, True)), "7")


def test_disposition_still_clears_own_findings():
    p = _pr((OPEN, True))
    p["body"] = "## Review findings disposition\n- fixed"
    assert mod._findings_block(p, "7") is None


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
