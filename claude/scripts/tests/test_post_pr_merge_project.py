#!/usr/bin/env python3
"""Unit tests for post-pr-merge-project.py's PR-number extraction and merge gate.

`post-pr-merge-project.py` is a PostToolUse hook that, after a successful
`gh pr merge`, moves the linked issue's GitHub Project item to Done. Before #380
it read the legacy `tool_response["output"]` (always empty on the real payload)
and only looked for a `/pull/N` URL — which `gh pr merge` output never contains —
so it never fired; the board move was masked by GitHub's native issue-closed
automation (ADR-049 / ADR-050).

The fix: read output via the shared `read_command_output`, derive the PR number
from the command (`gh pr merge 380` / a `/pull/380` URL) with a fallback to gh's
success marker in the output, and gate the move on a confirmed merge marker so a
queued `--auto` or a failed merge does not move an issue to Done.

dev-env#489: gh's success marker does not always survive to this hook's captured
output when gh exits abruptly right after a worktree's local-cleanup git
subprocess fails ("main is already checked out") — even though gh prints the
marker before that failure. `main()` now falls back to a live `gh pr view`
confirmation (`_hookio.confirm_merge_via_gh`) when the marker is absent,
since a missed move-to-Done has no other backstop. An exit-code condition on
that fallback was removed in dev-env#1251: the payload never carries one.
`confirm_merge_via_gh` itself is not tested (it shells out to `gh pr view`).

dev-env#557: `main()` gates that live-confirmation fallback behind a new
`_hookio.is_merge_help_only(command)` check (`if is_merge_help_only(command):
sys.exit(0)`, right after `if not merge_succeeded(command, output):`, before computing
`exit_code`) — `gh pr merge --help` textually satisfies `merge_succeeded`'s
own upstream `scan_top_level` gate but can never complete a real merge, and
without this guard the live `gh pr view` fallback resolves with no PR number
against cwd's checked-out branch, misattributing an unrelated already-merged
PR to the harmless `--help` invocation (a confirmed live incident). `main()`'s
stdin/live-`gh` plumbing is not driven end-to-end here (pure-helper
convention, and this hook's `main()` requires a `.claude/hook-config.json`
fixture to reach the guard at all) — `is_merge_help_only` itself is
exhaustively tested in `test_hookio.py`. The composition test below instead
pins that `merge_succeeded` (the predicate the guard sits behind) returns
False for exactly the `--help` shape that `is_merge_help_only` returns True
for, proving the two predicates line up the way `main()`'s guard depends on,
while a genuine unresolved-marker real-merge scenario is unaffected.

dev-env#559: `repo` previously always came from cwd's own `.claude/hook-config.json`
via `load_config(cwd)`, never from the merge command itself — a `gh pr merge
<cross-repo URL>` run from an unrelated cwd (no `cd`-chain, no `--repo` flag)
silently resolved to cwd's own repo, fetched the WRONG PR's body via `get_pr_body`,
and moved an unrelated same-numbered issue to Done on cwd's own project board.
`extract_repo_from_command` parses the owner/repo out of a PR URL argument
(mirroring `extract_pr_number_from_command`); `main()` also skips the whole
operation when that parsed repo does not match cwd's config, since
`find_project_item`/`move_to_done` use cwd's own project-board fields
(`project_number`/`project_node_id`/etc.), which do not apply to a different
repo regardless of which PR's body was fetched.

dev-env#664: `extract_pr_number_from_command`'s own `_PR_URL_RE` fallback (checked
when no positional number matches) ran on the raw, unmasked args even after
dev-env#650/ADR-050 Amendment 19 masked the positional-number search above it — a
`--subject`/`--body` value containing a URL-shaped decoy (e.g. "see
https://github.com/other/repo/pull/99 for context") could hijack the extracted PR
number when the command named no real PR. Fixed by running the fallback against a
`mask_prose_flag_values`-masked copy of `args` (ADR-050 Amendment 21), mirroring
`extract_repo_from_command`'s own `_PR_URL_REPO_RE` fix (dev-env#634, Amendment 17).

These tests exercise the pure helpers offline (no network, no gh). The live gh
calls (`get_pr_body`, `move_to_done`, `confirm_merge_via_gh`) are intentionally
not tested. `find_project_item` is the one exception, partially: its cache-hit
path (dev-env#1057, ADR-141) returns before ever reaching `subprocess.run`, so it
is tested directly (isolated to a tmp-dir cache via `_gh_project`'s
`cache_path`/`PROJECT_ITEM_CACHE_PATH_OVERRIDE`); its cache-miss lookup still
shells out to `gh`, so only its pure board filter (`_match_project_item`) is
tested here.

Usage:
    py -3 claude/scripts/tests/test_post_pr_merge_project.py

Exit 0 = all pass.
"""

import importlib.util
import os
import re
import sys
import tempfile
from pathlib import Path

# tests/ -> scripts/ -> claude/ -> repo root
REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "claude" / "scripts" / "post-pr-merge-project.py"

# The script imports _winsubp and _hookio (siblings in scripts/); make resolvable.
sys.path.insert(0, str(SCRIPT.parent))

# Hyphenated filename — import by path rather than `import`.
_spec = importlib.util.spec_from_file_location("post_pr_merge_project", SCRIPT)
assert _spec and _spec.loader, f"cannot load module spec from {SCRIPT}"
ppmp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ppmp)  # safe: main() is guarded by __main__
extract_pr_number_from_command = ppmp.extract_pr_number_from_command
extract_pr_number = ppmp.extract_pr_number
merge_succeeded = ppmp.merge_succeeded
extract_repo_from_command = ppmp.extract_repo_from_command
resolve_command_repo = ppmp.resolve_command_repo
resolve_command_pr_number = ppmp.resolve_command_pr_number
find_project_item = ppmp.find_project_item
_match_project_item = ppmp._match_project_item

# is_merge_help_only lives in _hookio (a sibling); SCRIPT.parent already on
# sys.path via the insert above.
from _hookio import is_merge_help_only  # noqa: E402

# _gh_project (a sibling too) -- to pre-seed the cache find_project_item now
# checks first (dev-env#1057, ADR-141), isolated to a tmp-dir cache_path.
import _gh_project  # noqa: E402


# --- extract_pr_number_from_command --------------------------------------

def test_cmd_bare_number() -> str:
    assert extract_pr_number_from_command("gh pr merge 380 --squash --delete-branch") == 380
    return "gh pr merge 380 ... -> 380"


def test_cmd_url() -> str:
    cmd = "gh pr merge https://github.com/brownm09/dev-env/pull/380 --squash"
    assert extract_pr_number_from_command(cmd) == 380
    return "gh pr merge <pull-url> -> 380"


def test_cmd_with_cd_prefix() -> str:
    cmd = "cd /c/Users/brown/Git/dev-env && gh pr merge 412 --squash --delete-branch"
    assert extract_pr_number_from_command(cmd) == 412
    return "cd ... && gh pr merge 412 -> 412"


def test_cmd_bare_no_number_is_none() -> str:
    # The dominant workflow form names no PR — number must come from the output.
    assert extract_pr_number_from_command("gh pr merge --squash --delete-branch") is None
    return "bare gh pr merge --squash --delete-branch -> None (falls back to output)"


def test_cmd_flag_before_arg() -> str:
    assert extract_pr_number_from_command("gh pr merge --squash 380") == 380
    return "gh pr merge --squash 380 (flag before positional) -> 380"


def test_cmd_url_in_flag_value_not_hijacked() -> str:
    # A /pull/N URL inside a --subject value must NOT override the merged number
    # (the whole-command search bug the review caught).
    cmd = 'gh pr merge 380 --squash --subject "see https://github.com/o/r/pull/200"'
    assert extract_pr_number_from_command(cmd) == 380
    return "URL in --subject value does not hijack the number -> 380"


def test_cmd_chained_url_ignored() -> str:
    # A /pull/N URL in a chained sibling command must not be picked up.
    cmd = "echo https://github.com/o/r/pull/55 && gh pr merge 380 --squash"
    assert extract_pr_number_from_command(cmd) == 380
    return "chained-command URL ignored (statement-scoped) -> 380"


def test_cmd_branch_name_no_number() -> str:
    # Merging by branch name names no PR number -> None (falls back to output).
    assert extract_pr_number_from_command("gh pr merge my-feature-2 --squash") is None
    return "merge by branch name -> None (digit inside name is not a token)"


def test_cmd_bare_number_decoy_in_subject_not_hijacked() -> str:
    # dev-env#650, ADR-050 Amendment 19: a --subject/--body value containing a
    # bare decoy number ("resolves 42 items") must not be mistaken for the
    # real merged PR number when no real number is present.
    cmd = 'gh pr merge --subject "resolves 42 items" --squash'
    assert extract_pr_number_from_command(cmd) is None
    return "bare number decoy inside quoted --subject -> None, not falsely matched (dev-env#650)"


def test_cmd_real_number_survives_alongside_bare_number_decoy() -> str:
    cmd = 'gh pr merge 380 --subject "resolves 42 items" --squash'
    assert extract_pr_number_from_command(cmd) == 380
    return "real positional number resolves correctly alongside a quoted bare-number decoy (dev-env#650)"


def test_cmd_url_decoy_in_subject_not_hijacked() -> str:
    # dev-env#664, ADR-050 Amendment 21: the _PR_URL_RE fallback (checked when
    # no positional number matches) previously ran on the raw, unmasked args --
    # a --subject/--body value containing a URL-shaped decoy ("see
    # https://github.com/other/repo/pull/99 for context") must not be mistaken
    # for the real merged PR number when no real number or URL is present. This
    # is the fallback's own analog of dev-env#650's bare-number-decoy fix above,
    # for a URL shape instead of a bare digit.
    cmd = 'gh pr merge --squash --subject "see https://github.com/other/repo/pull/99 for context"'
    assert extract_pr_number_from_command(cmd) is None
    return "URL-shaped decoy inside quoted --subject -> None, not falsely matched (dev-env#664)"


def test_cmd_real_number_survives_alongside_url_decoy() -> str:
    cmd = 'gh pr merge 380 --squash --subject "see https://github.com/other/repo/pull/99 for context"'
    assert extract_pr_number_from_command(cmd) == 380
    return "real positional number resolves correctly alongside a quoted URL-shaped decoy (dev-env#664)"


def test_cmd_real_url_survives_alongside_url_decoy() -> str:
    # No positional number here, so this is the only case that actually drives
    # execution into the _PR_URL_RE fallback branch itself (the two tests above
    # both short-circuit on the earlier positional-number match) -- proving the
    # fix's mask_prose_flag_values doesn't blind the legitimate bare-URL case
    # even when a decoy is also present elsewhere in the same command.
    cmd = (
        'gh pr merge https://github.com/brownm09/dev-env/pull/380 --subject '
        '"see https://github.com/other/repo/pull/99 for context" --squash'
    )
    assert extract_pr_number_from_command(cmd) == 380
    return "real bare PR URL resolves correctly alongside a quoted URL-shaped decoy (dev-env#664)"


# --- extract_repo_from_command (dev-env#559) ------------------------------

def test_repo_from_cross_repo_url() -> str:
    # The #559 repro: a PR URL naming a repo different from cwd's own config.
    cmd = 'gh pr merge "https://github.com/brownm09/dev-env/pull/554" --squash --delete-branch'
    assert extract_repo_from_command(cmd) == "brownm09/dev-env"
    return "gh pr merge <cross-repo pull-url> -> owner/repo parsed from the URL"


def test_repo_from_bare_number_is_none() -> str:
    # A bare positional number names no repo -- caller falls back to config.
    assert extract_repo_from_command("gh pr merge 380 --squash") is None
    return "gh pr merge <number> (no URL) -> None"


def test_repo_from_bare_form_is_none() -> str:
    assert extract_repo_from_command("gh pr merge --squash --delete-branch") is None
    return "bare gh pr merge --squash --delete-branch -> None"


def test_repo_from_cd_prefixed_url() -> str:
    cmd = "cd /c/Users/brown/Git/dev-env && gh pr merge https://github.com/brownm09/dev-env/pull/412 --squash"
    assert extract_repo_from_command(cmd) == "brownm09/dev-env"
    return "cd ... && gh pr merge <pull-url> -> owner/repo parsed"


def test_repo_from_chained_command_ignored() -> str:
    # A /pull/N URL in a chained sibling command must not be picked up --
    # mirrors extract_pr_number_from_command's identical statement-scoping.
    cmd = "echo https://github.com/o/r/pull/55 && gh pr merge 380 --squash"
    assert extract_repo_from_command(cmd) is None
    return "chained-command URL ignored (statement-scoped) -> None"


def test_repo_from_url_case_preserved() -> str:
    # Extraction preserves the URL's own casing; callers compare case-insensitively.
    cmd = 'gh pr merge "https://github.com/BrownM09/Dev-Env/pull/554" --squash'
    assert extract_repo_from_command(cmd) == "BrownM09/Dev-Env"
    return "mixed-case owner/repo in URL -> parsed verbatim (caller lower()s to compare)"


def test_repo_from_repo_flag_wins_over_subject_url() -> str:
    # Review finding on PR #572: an explicit --repo flag must win over an
    # unrelated PR URL mentioned in a --subject value, or a legitimate
    # same-repo merge would falsely mismatch and skip the Done-move.
    cmd = (
        'gh pr merge --repo brownm09/dev-env 380 --subject '
        '"duplicate of https://github.com/other/repo/pull/1"'
    )
    assert extract_repo_from_command(cmd) == "brownm09/dev-env"
    return "--repo flag wins over an unrelated URL in --subject value -> correct repo, not hijacked"


def test_repo_from_repo_flag_no_url() -> str:
    cmd = "gh pr merge 42 --repo brownm09/engineering-journal --squash"
    assert extract_repo_from_command(cmd) == "brownm09/engineering-journal"
    return "--repo flag, no PR URL -> flag's repo"


def test_repo_from_repo_flag_short_form() -> str:
    # dev-env#616: gh's -R shorthand for --repo was not recognized, so a
    # `-R owner/repo` merge command fell through to None and silently
    # resolved against cwd's own config instead of the command's actual
    # target repo (the filed incident: a dev-env merge run with `-R
    # brownm09/dev-env` from a lifting-logbook cwd moved a lifting-logbook
    # issue's board item instead of dev-env's).
    cmd = "gh pr merge 611 -R brownm09/dev-env --squash"
    assert extract_repo_from_command(cmd) == "brownm09/dev-env"
    return "-R flag (gh's --repo shorthand) resolves identically to --repo (dev-env#616)"


def test_repo_from_dash_r_mid_word_not_matched() -> str:
    # dev-env#626 / review finding on PR #623: the (?<!\S) lookbehind requires
    # -R to start a standalone token, so a coincidental "-R" mid-word (e.g. a
    # PR title fragment like "xx-R") must not be mistaken for the flag.
    cmd = "gh pr merge 42 xx-R brownm09/dev-env --squash"
    assert extract_repo_from_command(cmd) is None
    return "mid-word '-R' (not a standalone token) -> None, not falsely matched (dev-env#626)"


def test_repo_from_dash_r_inside_quoted_subject_not_matched() -> str:
    # dev-env#626, ADR-050 Amendment 15: the (?<!\S) lookbehind alone can't
    # distinguish "whitespace inside a quoted value" from "whitespace between
    # top-level tokens" -- a --subject value containing a legitimately
    # space-separated "-R other/repo" substring must not be mistaken for the
    # flag. mask_quoted_spans blinds the whole quoted span before the regex
    # runs, so this now falls through to None (no --repo flag, no PR URL).
    cmd = 'gh pr merge 42 --subject "see -R other/repo for context"'
    assert extract_repo_from_command(cmd) is None
    return "quoted --subject decoy '-R other/repo' -> None, not falsely matched (dev-env#626)"


def test_repo_from_repo_flag_survives_alongside_quoted_decoy() -> str:
    # A real, unquoted --repo flag must still resolve correctly even when a
    # quoted --subject value elsewhere in the same command contains a decoy.
    cmd = (
        'gh pr merge 42 --repo brownm09/dev-env --subject '
        '"see -R other/repo for context"'
    )
    assert extract_repo_from_command(cmd) == "brownm09/dev-env"
    return "real --repo flag resolves correctly alongside a quoted decoy (dev-env#626)"


def test_repo_from_url_shaped_decoy_inside_subject_not_matched() -> str:
    # dev-env#634, ADR-050 Amendment 17: the PR-URL fallback (_PR_URL_REPO_RE)
    # has the identical quoted-value blind spot the repo-flag regex had before
    # dev-env#626 -- a --subject value containing a URL-shaped decoy must not
    # be mistaken for the merge's actual target repo. No --repo flag and no
    # bare URL elsewhere, so this falls through to None.
    cmd = 'gh pr merge 42 --subject "see https://github.com/other/repo/pull/1 for context"'
    assert extract_repo_from_command(cmd) is None
    return "quoted --subject decoy URL -> None, not falsely matched (dev-env#634)"


def test_repo_from_real_url_survives_alongside_quoted_url_decoy() -> str:
    # A real, bare positional PR URL must still resolve correctly even when a
    # quoted --subject value elsewhere in the same command contains a
    # URL-shaped decoy for a different repo.
    cmd = (
        'gh pr merge 42 --subject "see https://github.com/other/repo/pull/1 for context" '
        "https://github.com/brownm09/dev-env/pull/42 --squash"
    )
    assert extract_repo_from_command(cmd) == "brownm09/dev-env"
    return "real PR URL resolves correctly alongside a quoted URL-shaped decoy (dev-env#634)"


# ---------------------------------------------------------------------------
# _merge_args boundary quote-awareness (dev-env#660, ADR-050 Amendment 20)
#
# Amendments 15/17 made the SEARCH within the args region quote-aware, but the
# args region's own END BOUNDARY (_MERGE_ARGS_RE's negated character class
# `[^\n;|&]*`) still stopped at ANY single `&`/`|` (not just doubled `&&`/`||`)
# found anywhere in the RAW command, including inside a quoted --subject/--body
# value -- with no quote-awareness of its own. This is the opposite failure
# direction from #626/#634's decoy-hijack: instead of a FAKE flag being
# mistaken for real, a REAL trailing flag or PR number gets silently DROPPED
# because the args region never reaches it. Confirmed live before the fix:
# extract_repo_from_command('gh pr merge 42 --subject "part1 && part2" --repo
# brownm09/dev-env') returned None, not 'brownm09/dev-env'.
# ---------------------------------------------------------------------------

def test_repo_from_repo_flag_after_quoted_double_ampersand_not_dropped() -> str:
    cmd = 'gh pr merge 42 --subject "part1 && part2" --repo brownm09/dev-env'
    assert extract_repo_from_command(cmd) == "brownm09/dev-env"
    return "--repo after a quoted && value resolves correctly, not silently dropped (dev-env#660)"


def test_repo_from_repo_flag_after_quoted_bare_ampersand_not_dropped() -> str:
    # _MERGE_ARGS_RE's negated class excludes a SINGLE '&' too, not just '&&' --
    # an entirely ordinary commit subject like "R&D tracking" already triggers
    # the truncation, no deliberately-crafted && required.
    cmd = 'gh pr merge 42 --subject "R&D tracking" --repo brownm09/dev-env'
    assert extract_repo_from_command(cmd) == "brownm09/dev-env"
    return "--repo after a quoted bare '&' value resolves correctly (dev-env#660)"


def test_repo_from_repo_flag_after_quoted_pipe_not_dropped() -> str:
    cmd = 'gh pr merge 42 --subject "read | write path" --repo brownm09/dev-env'
    assert extract_repo_from_command(cmd) == "brownm09/dev-env"
    return "--repo after a quoted '|' value resolves correctly (dev-env#660)"


def test_number_after_quoted_ampersand_value_not_dropped() -> str:
    # The positional PR number extraction has the identical boundary bug when
    # the number is placed AFTER the quoted value instead of before it.
    cmd = 'gh pr merge --subject "part1 && part2" 42 --repo brownm09/dev-env'
    assert extract_pr_number_from_command(cmd) == 42
    return "positional number after a quoted && value resolves correctly (dev-env#660)"


def test_merge_args_chained_command_still_excluded_after_fix() -> str:
    # The fix must not simply widen the boundary unconditionally -- a REAL
    # top-level && chaining a sibling command must still bound the args region.
    cmd = "gh pr merge 42 --repo brownm09/dev-env && rm -rf /"
    assert extract_repo_from_command(cmd) == "brownm09/dev-env"
    assert extract_pr_number_from_command(cmd) == 42
    return "real top-level && after the merge still bounds the args region (no over-widening)"


def test_merge_args_quoted_decoy_and_real_chain_combined() -> str:
    # Review finding on PR #668: neither existing case combines a quoted
    # separator-decoy WITH a real trailing chain in the SAME command. The
    # fix's correctness depends on the boundary-finder picking the FIRST
    # unmasked separator when both are present -- the masked decoy && must
    # not shadow the real one, and the real one must still correctly exclude
    # the chained sibling command.
    cmd = 'gh pr merge 42 --subject "a && b" --repo brownm09/dev-env && rm -rf /'
    assert extract_repo_from_command(cmd) == "brownm09/dev-env"
    assert extract_pr_number_from_command(cmd) == 42
    return "quoted && decoy alongside a real trailing && chain both resolve correctly (dev-env#660)"


# --- extract_pr_number (output) ------------------------------------------

def test_output_squash_marker() -> str:
    out = "✓ Squashed and merged pull request #380 (Fix sibling hooks)"
    assert extract_pr_number(out) == 380
    return "'Squashed and merged pull request #380' -> 380"


def test_output_merged_marker() -> str:
    assert extract_pr_number("✓ Merged pull request #5 (Title)") == 5
    return "'Merged pull request #5' -> 5"


def test_output_cross_repo_marker() -> str:
    out = "✓ Rebased and merged pull request brownm09/dev-env#7"
    assert extract_pr_number(out) == 7
    return "cross-repo 'owner/repo#7' marker -> 7"


def test_output_legacy_url() -> str:
    assert extract_pr_number("https://github.com/brownm09/dev-env/pull/42") == 42
    return "legacy /pull/N URL in output -> 42"


def test_output_auto_queue_is_none() -> str:
    # A queued --auto prints "Pull request #N will be automatically merged" — no
    # action verb before "pull request", so it must NOT be read as a merge.
    out = "✓ Pull request #380 will be automatically merged when all requirements are met"
    assert extract_pr_number(out) is None
    return "queued --auto message -> None (no completed-merge number)"


def test_output_empty_is_none() -> str:
    assert extract_pr_number("") is None
    assert extract_pr_number("no pr here") is None
    return "empty / marker-less output -> None"


# --- merge_succeeded -----------------------------------------------------

_MERGE_CMD = "gh pr merge --squash --delete-branch"


def test_merge_succeeded_true() -> str:
    assert merge_succeeded(_MERGE_CMD, "✓ Squashed and merged pull request #380 (Title)")
    assert merge_succeeded(_MERGE_CMD, "✓ Merged pull request #1")
    assert merge_succeeded(_MERGE_CMD, "✓ Rebased and merged pull request #2")
    return "real merge markers -> True"


def test_merge_succeeded_excludes_auto_and_failure() -> str:
    assert not merge_succeeded(_MERGE_CMD, "✓ Pull request #380 will be automatically merged")
    assert not merge_succeeded(_MERGE_CMD, "X Pull request #380 is not mergeable")
    assert not merge_succeeded(_MERGE_CMD, ""), "empty output -> not a merge"
    return "queued --auto / failed / empty -> False (no premature Done move)"


def test_merge_succeeded_rest_api() -> str:
    cmd = "gh api -X PUT repos/brownm09/dev-env/pulls/42/merge -f merge_method=squash"
    ok_output = '{"sha":"abc123","merged":true,"message":"Pull Request successfully merged"}'
    assert merge_succeeded(cmd, ok_output), "REST merge with \"merged\":true -> True (dev-env#986)"
    assert not merge_succeeded(cmd, '{"message":"Merge already in progress"}'), \
        "REST call without \"merged\":true -> False"
    quoted = 'echo "gh api -X PUT repos/o/r/pulls/1/merge"'
    assert not merge_succeeded(quoted, ok_output), \
        "REST path text inside a quoted string is not a top-level invocation"
    return "gh api PUT .../pulls/N/merge + \"merged\":true -> merge_succeeded True (dev-env#986)"


def test_merge_succeeded_rest_command_unrelated_gh_pr_merge_marker_not_confirmed() -> str:
    # dev-env#986 review finding: merge_succeeded's first branch previously
    # checked output_has_merge_marker(output) alone, with no command-shape
    # condition -- harmless while main()'s gate only admitted genuine
    # gh-pr-merge commands, but once the gate widened to also admit
    # REST-shaped commands, a REST command whose combined output happened to
    # carry an UNRELATED chained command's own "Squashed and merged pull
    # request #N" text (gh's marker, not the REST "merged":true field) could
    # be wrongly confirmed via that first branch. The first branch must
    # require the gh-pr-merge command shape too, matching the four sibling
    # hooks' own OR-extension.
    cmd = "gh api -X PUT repos/brownm09/dev-env/pulls/42/merge -f merge_method=squash"
    output = "Squashed and merged pull request #99 (an unrelated PR's marker text)"
    assert not merge_succeeded(cmd, output), (
        "a REST-shaped command must not be confirmed by an unrelated gh-pr-merge text marker"
    )
    return "REST-shaped command + unrelated gh-pr-merge text marker -> not confirmed (dev-env#986)"


# ---------------------------------------------------------------------------
# is_merge_help_only composition (dev-env#557)
#
# main()'s guard sits behind `if not merge_succeeded(command, output):` — these tests
# pin that merge_succeeded returns False for exactly the --help shape
# is_merge_help_only returns True for (so the guard actually fires for the
# command it's meant to catch), and that a genuine unresolved-marker,
# non-help merge still leaves is_merge_help_only False (so the guard never
# suppresses a real merge's live gh-pr-view fallback).
# ---------------------------------------------------------------------------

def test_help_command_not_merge_succeeded_and_is_help_only() -> str:
    command = "gh pr merge --help"
    output = "FLAGS\n      --admin   Use administrator privileges to merge a pull request"
    assert not merge_succeeded(command, output), "no success marker -> not merge_succeeded"
    assert is_merge_help_only(command), "gh pr merge --help -> is_merge_help_only True"
    return "gh pr merge --help: merge_succeeded False, is_merge_help_only True -> guard fires (dev-env#557)"


def test_unresolved_real_merge_is_not_help_only() -> str:
    # A genuine merge with no marker (e.g. dev-env#489's lost-marker shape) and
    # a non-zero exit must NOT be classified as help-only -- the live gh-pr-view
    # fallback must still be attempted for this shape, unchanged.
    command = "gh pr merge --squash --delete-branch"
    output = "failed to run git: fatal: 'main' is already checked out at 'C:/Users/brown/Git/dev-env'"
    assert not merge_succeeded(command, output)
    assert not is_merge_help_only(command), "bare merge, no --help -> guard must not suppress it"
    return "unresolved real merge (no marker, non-help) -> is_merge_help_only False (fallback unaffected)"


# --- resolve_command_repo / resolve_command_pr_number (REST fallback, dev-env#986) ---

def test_resolve_command_repo_from_rest_merge_path() -> str:
    cmd = "gh api -X PUT repos/brownm09/dev-env/pulls/42/merge -f merge_method=squash"
    assert resolve_command_repo(cmd) == "brownm09/dev-env"
    return "REST merge path -> repo extracted (dev-env#986)"


def test_resolve_command_repo_prefers_gh_pr_merge_over_rest() -> str:
    # A `gh pr merge --repo` flag is a different command shape than the REST
    # fallback -- resolve_command_repo must still resolve it via the ordinary
    # `extract_repo_from_command` path (the REST fallback is checked only when
    # that returns None).
    cmd = "gh pr merge --repo brownm09/lifting-logbook 42 --squash"
    assert resolve_command_repo(cmd) == "brownm09/lifting-logbook"
    return "gh pr merge --repo still resolves via extract_repo_from_command (REST fallback unused)"


def test_resolve_command_repo_none_when_neither_shape_names_one() -> str:
    assert resolve_command_repo("gh pr merge --squash --delete-branch") is None
    return "bare gh pr merge, no REST path -> None"


def test_resolve_command_repo_rest_decoy_in_subject_not_hijacked() -> str:
    # dev-env#986 review finding: calling repo_from_rest_merge_path
    # unconditionally on the raw command let a --subject value shaped like a
    # REST merge path hijack resolution even on an ordinary gh pr merge
    # command that named no repo of its own -- resolve_command_repo must
    # gate the REST fallback behind is_rest_merge_command(command), which is
    # False here (no genuine top-level `gh api` invocation is present).
    cmd = 'gh pr merge 42 --squash --subject "fix: handle repos/other/repo/pulls/9/merge path"'
    assert resolve_command_repo(cmd) is None, "a --subject decoy must not hijack repo resolution"
    return "REST-path-shaped decoy inside --subject on a real gh pr merge -> None, not hijacked (dev-env#986)"


def test_resolve_command_pr_number_rest_decoy_in_subject_not_hijacked() -> str:
    cmd = 'gh pr merge --squash --delete-branch --subject "fix: handle repos/other/repo/pulls/9/merge path"'
    assert resolve_command_pr_number(cmd, "") is None, "a --subject decoy must not hijack PR-number resolution"
    return "REST-path-shaped decoy inside --subject on a real gh pr merge -> None, not hijacked (dev-env#986)"


def test_resolve_command_pr_number_from_rest_merge_path() -> str:
    cmd = "gh api -X PUT repos/brownm09/dev-env/pulls/42/merge -f merge_method=squash"
    assert resolve_command_pr_number(cmd, "") == 42
    return "REST merge path -> PR number extracted (dev-env#986)"


def test_resolve_command_pr_number_prefers_command_over_rest_and_output() -> str:
    cmd = "gh pr merge 380 --squash --delete-branch"
    assert resolve_command_pr_number(cmd, "") == 380
    return "gh pr merge <N> still resolves via extract_pr_number_from_command"


def test_resolve_command_pr_number_falls_back_to_output() -> str:
    cmd = "gh pr merge --squash --delete-branch"
    output = "✓ Squashed and merged pull request #380 (Title)"
    assert resolve_command_pr_number(cmd, output) == 380
    return "bare gh pr merge, no REST path -> falls back to output success marker"


def test_load_config_scoped_to_merge_dir() -> str:
    # dev-env#569: main() now resolves config via effective_merge_dir(command,
    # cwd), so a `cd <other-repo> && gh pr merge` (no --repo flag, no PR URL)
    # loads the MERGED repo's .claude/hook-config.json, not the session cwd's --
    # the cd-chain analog of the dev-env#559 URL-case guard. A filesystem test
    # (load_config reads a file) proving the resolved dir actually reaches
    # load_config, mirroring test_pr_merge_reminder.py's
    # test_merge_dir_cd_chain_redirects_for_reminder (which pins effective_merge_dir
    # itself). effective_merge_dir is exercised here via ppmp's own import of it.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        target = root / "dev-env"
        session = root / "lifting-logbook"
        for d, repo in ((target, "brownm09/dev-env"), (session, "brownm09/lifting-logbook")):
            (d / ".claude").mkdir(parents=True)
            (d / ".claude" / "hook-config.json").write_text(
                '{"repo": "%s"}' % repo, encoding="utf-8"
            )
        command = f'cd "{target.as_posix()}" && gh pr merge --squash --delete-branch'
        merge_dir = ppmp.effective_merge_dir(command, session.as_posix())
        config = ppmp.load_config(merge_dir)
        assert config is not None and config.get("repo") == "brownm09/dev-env", (
            f"expected the MERGED (dev-env) repo's config, got {config!r}"
        )
        # dev-env#1467 review finding: a cd it can't follow gives None, which main() exits on,
        # rather than the session directory, whose board it would then change.
        for command in ('cd "$X" && gh pr merge 5', f'cd "{target.as_posix()}" || cd x; gh pr merge 5'):
            assert ppmp.effective_merge_dir(command, session.as_posix()) is None, command
    return "cd <repo> && gh pr merge -> load_config resolves the MERGED repo's config, not cwd's (dev-env#569)"


# ---------------------------------------------------------------------------
# Multi-line shell line-continuations (dev-env#831)
#
# Both extractors route through _repo_target.merge_args, which now strips
# backslash+LF continuations before bounding the args region, so a --repo /
# PR-number sitting on a continued line is no longer truncated away.
# ---------------------------------------------------------------------------

def test_extract_repo_from_command_repo_on_continued_line() -> str:
    cmd = 'gh pr merge 42 --squash \\\n  --repo brownm09/dev-env'
    assert extract_repo_from_command(cmd) == "brownm09/dev-env"
    return "extract_repo_from_command resolves a --repo on a continued line (dev-env#831)"


def test_extract_pr_number_from_command_number_on_continued_line() -> str:
    cmd = 'gh pr merge \\\n  42 --repo brownm09/dev-env'
    assert extract_pr_number_from_command(cmd) == 42
    return "extract_pr_number_from_command resolves a PR number on a continued line (dev-env#831)"


# --- find_project_item: cache-hit path (dev-env#1057, ADR-141) --------------

def test_find_project_item_cache_hit_returns_without_subprocess() -> str:
    """A cached entry short-circuits before `subprocess.run` is ever reached --
    isolated to a tmp-dir cache_path so this never touches the real
    ~/.claude/scratch/project-item-cache.json."""
    with tempfile.TemporaryDirectory() as tmp:
        cache_path = Path(tmp) / "cache.json"
        _gh_project.write_item_cache_entry("brownm09", "3", "brownm09/dev-env", 1057, "PVTI_cached", cache_path)
        config = {"repo": "brownm09/dev-env", "project_number": "3", "project_owner": "brownm09"}
        real_env = os.environ.get("PROJECT_ITEM_CACHE_PATH_OVERRIDE")
        os.environ["PROJECT_ITEM_CACHE_PATH_OVERRIDE"] = str(cache_path)
        try:
            result = find_project_item(1057, config)
        finally:
            if real_env is None:
                del os.environ["PROJECT_ITEM_CACHE_PATH_OVERRIDE"]
            else:
                os.environ["PROJECT_ITEM_CACHE_PATH_OVERRIDE"] = real_env
        assert result == "PVTI_cached", f"expected the cached id, got {result!r}"
    return "find_project_item returns a cached item id directly, without calling gh"


def test_find_project_item_cache_miss_on_different_project() -> str:
    """A cache entry belonging to a different project board is correctly a miss --
    the specific gap dev-env#1057's /review pass caught in the original key format
    (repo/number alone, with no project scope)."""
    with tempfile.TemporaryDirectory() as tmp:
        cache_path = Path(tmp) / "cache.json"
        _gh_project.write_item_cache_entry("brownm09", "5", "brownm09/dev-env", 1057, "PVTI_wrong_board", cache_path)
        config = {"repo": "brownm09/dev-env", "project_number": "3", "project_owner": "brownm09"}
        real_env = os.environ.get("PROJECT_ITEM_CACHE_PATH_OVERRIDE")
        os.environ["PROJECT_ITEM_CACHE_PATH_OVERRIDE"] = str(cache_path)
        try:
            cached = _gh_project.lookup_cached_item_id(
                config["project_owner"], config["project_number"], config["repo"], 1057, cache_path
            )
        finally:
            if real_env is None:
                del os.environ["PROJECT_ITEM_CACHE_PATH_OVERRIDE"]
            else:
                os.environ["PROJECT_ITEM_CACHE_PATH_OVERRIDE"] = real_env
        assert cached is None, f"expected a miss across project boards, got {cached!r}"
    return "an entry cached under project 5 is not returned for a project-3 lookup of the same repo#number"


# --- _match_project_item: the cache-miss lookup's board filter (dev-env#1246) ---

def _lookup_response(*boards):
    """An `_ITEM_LOOKUP_QUERY` response, one node per (item_id, number, owner)."""
    nodes = [
        {"id": item_id, "project": {"number": number, "owner": {"login": owner}}}
        for item_id, number, owner in boards
    ]
    return {"data": {"repository": {"issueOrPullRequest": {"projectItems": {"nodes": nodes}}}}}


def test_match_project_item_finds_the_named_board() -> str:
    response = _lookup_response(("PVTI_1057", 3, "brownm09"))
    assert _match_project_item(response, "3", "brownm09") == "PVTI_1057"
    return "_match_project_item finds the item on the board named by number and owner"


def test_match_project_item_rejects_same_number_other_owner() -> str:
    """A real collision, not a contrived one: brownm09 and merickvaughn each have a
    board 2, so matching on the number alone would return the wrong board's item."""
    response = _lookup_response(("PVTI_other_owner", 2, "merickvaughn"))
    assert _match_project_item(response, "2", "brownm09") is None
    return "_match_project_item rejects a same-numbered board under another owner"


def test_match_project_item_rejects_other_number_same_owner() -> str:
    response = _lookup_response(("PVTI_other_board", 2, "brownm09"))
    assert _match_project_item(response, "3", "brownm09") is None
    return "_match_project_item rejects another board under the same owner"


def test_match_project_item_picks_named_board_among_several() -> str:
    response = _lookup_response(
        ("PVTI_wrong_owner", 3, "merickvaughn"),
        ("PVTI_wrong_number", 2, "brownm09"),
        ("PVTI_right", 3, "brownm09"),
    )
    assert _match_project_item(response, "3", "brownm09") == "PVTI_right"
    return "_match_project_item picks the named board when the item sits on several"


def test_match_project_item_owner_is_case_insensitive() -> str:
    """GitHub logins are case-insensitive, and hook-config.json is hand-typed."""
    response = _lookup_response(("PVTI_1057", 3, "BrownM09"))
    assert _match_project_item(response, "3", "brownm09") == "PVTI_1057"
    return "_match_project_item compares owners case-insensitively"


def test_match_project_item_handles_absent_shapes() -> str:
    """A number or repo that doesn't exist comes back as a null, and an item on no
    board as an empty list. None of those may raise."""
    empty_shapes = [
        {},
        {"data": None},
        {"data": {"repository": None}},
        {"data": {"repository": {"issueOrPullRequest": None}}},
        _lookup_response(),
    ]
    for response in empty_shapes:
        assert _match_project_item(response, "3", "brownm09") is None, f"expected None for {response!r}"
    return "_match_project_item returns None for null targets and an empty board list"


def test_match_project_item_survives_a_null_node() -> str:
    """A board the token can't read comes back as a null element beside an error, and
    must not stop the wanted board's item being found."""
    response = _lookup_response(("PVTI_right", 3, "brownm09"))
    nodes = response["data"]["repository"]["issueOrPullRequest"]["projectItems"]["nodes"]
    nodes.insert(0, None)
    response["errors"] = [{"type": "FORBIDDEN", "message": "Resource not accessible"}]
    assert _match_project_item(response, "3", "brownm09") == "PVTI_right"
    return "_match_project_item finds the wanted board past a null element and a partial error"


def test_lookup_query_matches_the_shell_copy() -> str:
    """Both copies feed the same shared cache, so a change to one alone (includeArchived,
    say) would make the two callers answer differently for the same item, silently."""
    shell = (SCRIPT.parent / "get-project-item.sh").read_text(encoding="utf-8")
    match = re.search(r"-f query='(.*?)' \\", shell, re.DOTALL)
    assert match, "could not find the query in get-project-item.sh -- this comparison would be vacuous"
    shell_query = "".join(match.group(1).split())
    python_query = "".join(ppmp._ITEM_LOOKUP_QUERY.split())
    assert shell_query == python_query, "the two lookup queries have drifted"
    return "get-project-item.sh and _ITEM_LOOKUP_QUERY ask the same query"


def main() -> int:
    tests = [
        ("command: bare number", test_cmd_bare_number),
        ("command: pull URL", test_cmd_url),
        ("command: cd-prefixed", test_cmd_with_cd_prefix),
        ("command: bare merge has no number", test_cmd_bare_no_number_is_none),
        ("command: flag before arg", test_cmd_flag_before_arg),
        ("command: URL in flag value not hijacked", test_cmd_url_in_flag_value_not_hijacked),
        ("command: chained URL ignored", test_cmd_chained_url_ignored),
        ("command: branch name -> None", test_cmd_branch_name_no_number),
        ("command: bare number decoy inside quoted --subject not hijacked (dev-env#650)", test_cmd_bare_number_decoy_in_subject_not_hijacked),
        ("command: real number survives alongside bare-number decoy (dev-env#650)", test_cmd_real_number_survives_alongside_bare_number_decoy),
        ("command: URL-shaped decoy inside quoted --subject not hijacked (dev-env#664)", test_cmd_url_decoy_in_subject_not_hijacked),
        ("command: real number survives alongside URL-shaped decoy (dev-env#664)", test_cmd_real_number_survives_alongside_url_decoy),
        ("command: real bare URL survives alongside URL-shaped decoy (dev-env#664)", test_cmd_real_url_survives_alongside_url_decoy),
        ("repo: cross-repo URL parsed (dev-env#559)", test_repo_from_cross_repo_url),
        ("repo: bare number -> None", test_repo_from_bare_number_is_none),
        ("repo: bare form -> None", test_repo_from_bare_form_is_none),
        ("repo: cd-prefixed URL parsed", test_repo_from_cd_prefixed_url),
        ("repo: chained URL ignored", test_repo_from_chained_command_ignored),
        ("repo: mixed-case URL preserved", test_repo_from_url_case_preserved),
        ("repo: --repo flag wins over subject URL", test_repo_from_repo_flag_wins_over_subject_url),
        ("repo: --repo flag, no URL", test_repo_from_repo_flag_no_url),
        ("repo: -R shorthand resolves same as --repo (dev-env#616)", test_repo_from_repo_flag_short_form),
        ("repo: mid-word '-R' not matched (dev-env#626)", test_repo_from_dash_r_mid_word_not_matched),
        ("repo: '-R' inside quoted --subject not matched (dev-env#626)", test_repo_from_dash_r_inside_quoted_subject_not_matched),
        ("repo: --repo flag survives alongside quoted decoy (dev-env#626)", test_repo_from_repo_flag_survives_alongside_quoted_decoy),
        ("repo: URL-shaped decoy inside quoted --subject not matched (dev-env#634)", test_repo_from_url_shaped_decoy_inside_subject_not_matched),
        ("repo: real URL survives alongside quoted URL-shaped decoy (dev-env#634)", test_repo_from_real_url_survives_alongside_quoted_url_decoy),
        ("repo: --repo after quoted && value not dropped (dev-env#660)", test_repo_from_repo_flag_after_quoted_double_ampersand_not_dropped),
        ("repo: --repo after quoted bare '&' value not dropped (dev-env#660)", test_repo_from_repo_flag_after_quoted_bare_ampersand_not_dropped),
        ("repo: --repo after quoted '|' value not dropped (dev-env#660)", test_repo_from_repo_flag_after_quoted_pipe_not_dropped),
        ("command: number after quoted && value not dropped (dev-env#660)", test_number_after_quoted_ampersand_value_not_dropped),
        ("args: real chained && command still excluded after fix (dev-env#660)", test_merge_args_chained_command_still_excluded_after_fix),
        ("args: quoted decoy && real chain combined (dev-env#660)", test_merge_args_quoted_decoy_and_real_chain_combined),
        ("output: squash marker", test_output_squash_marker),
        ("output: merged marker", test_output_merged_marker),
        ("output: cross-repo marker", test_output_cross_repo_marker),
        ("output: legacy URL", test_output_legacy_url),
        ("output: --auto queue is None", test_output_auto_queue_is_none),
        ("output: empty is None", test_output_empty_is_none),
        ("merge_succeeded: real markers True", test_merge_succeeded_true),
        ("merge_succeeded: excludes auto/failure", test_merge_succeeded_excludes_auto_and_failure),
        ("merge_succeeded: REST api merge marker (dev-env#986)", test_merge_succeeded_rest_api),
        ("merge_succeeded: REST command + unrelated gh-pr-merge marker not confirmed (dev-env#986)", test_merge_succeeded_rest_command_unrelated_gh_pr_merge_marker_not_confirmed),
        ("resolve_command_repo: REST merge path (dev-env#986)", test_resolve_command_repo_from_rest_merge_path),
        ("resolve_command_repo: prefers gh pr merge --repo over REST", test_resolve_command_repo_prefers_gh_pr_merge_over_rest),
        ("resolve_command_repo: None when neither shape names one", test_resolve_command_repo_none_when_neither_shape_names_one),
        ("resolve_command_repo: REST-path decoy in --subject not hijacked (dev-env#986)", test_resolve_command_repo_rest_decoy_in_subject_not_hijacked),
        ("resolve_command_pr_number: REST-path decoy in --subject not hijacked (dev-env#986)", test_resolve_command_pr_number_rest_decoy_in_subject_not_hijacked),
        ("resolve_command_pr_number: REST merge path (dev-env#986)", test_resolve_command_pr_number_from_rest_merge_path),
        ("resolve_command_pr_number: prefers command over REST/output", test_resolve_command_pr_number_prefers_command_over_rest_and_output),
        ("resolve_command_pr_number: falls back to output marker", test_resolve_command_pr_number_falls_back_to_output),
        ("gh pr merge --help: guard fires (dev-env#557)", test_help_command_not_merge_succeeded_and_is_help_only),
        ("unresolved real merge: guard does not suppress fallback", test_unresolved_real_merge_is_not_help_only),
        ("config: cd-chain merge -> load_config scoped to merged repo (dev-env#569)", test_load_config_scoped_to_merge_dir),
        ("repo: --repo on a continued line (dev-env#831)", test_extract_repo_from_command_repo_on_continued_line),
        ("command: PR number on a continued line (dev-env#831)", test_extract_pr_number_from_command_number_on_continued_line),
        ("find_project_item: cache hit returns without gh (dev-env#1057)", test_find_project_item_cache_hit_returns_without_subprocess),
        ("find_project_item: cache miss across project boards (dev-env#1057)", test_find_project_item_cache_miss_on_different_project),
        ("_match_project_item: finds the named board", test_match_project_item_finds_the_named_board),
        ("_match_project_item: same number, other owner rejected", test_match_project_item_rejects_same_number_other_owner),
        ("_match_project_item: other number, same owner rejected", test_match_project_item_rejects_other_number_same_owner),
        ("_match_project_item: picks the named board among several", test_match_project_item_picks_named_board_among_several),
        ("_match_project_item: owner compared case-insensitively", test_match_project_item_owner_is_case_insensitive),
        ("_match_project_item: absent shapes return None", test_match_project_item_handles_absent_shapes),
        ("_match_project_item: survives a null node and a partial error", test_match_project_item_survives_a_null_node),
        ("_ITEM_LOOKUP_QUERY matches get-project-item.sh", test_lookup_query_matches_the_shell_copy),
    ]
    failed = 0
    for name, fn in tests:
        try:
            detail = fn()
            print(f"PASS: {name}")
            print(f"      {detail}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL: {name}")
            for line in str(e).splitlines():
                print(f"      {line}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"ERROR: {name}: {type(e).__name__}: {e}")
    print()
    print(f"Tests: {len(tests) - failed} passed, 0 skipped, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
