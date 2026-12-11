#!/usr/bin/env python3
"""Unit tests for post-pr-merge-pull.py's merge-detection predicate.

`post-pr-merge-pull.py` fast-forwards the local `main` after a successful
`gh pr merge`. The "was this a successful merge?" decision is the pure
`is_successful_merge()` predicate (extracted in #380, mirroring
post-pr-merge-reclaim.py), exercised offline here. Before #380 the hook read the
legacy `output` field (always empty on the real payload), so the stdout/stderr
success-marker fallback was dead and only a clean exit-0 merge triggered the
pull; the predicate now receives output via the shared `read_command_output`.

dev-env#485 removed the `exit_code` parameter entirely: `exit_code == 0 OR
marker` fired on any exit-0 command matching "gh pr merge" as a substring,
including `gh pr merge --help`. The predicate now gates solely on the success
marker, matching post-pr-merge-project.py's `merge_succeeded()`.

dev-env#529 (ADR-050 Amendment 9) converged the command-shape check itself
from a raw `"gh pr merge" not in command` substring test onto the
`scan_top_level`-anchored predicate already used by usage-snapshot.py /
pr-merge-reminder.py / post-pr-merge-project.py. The three
heredoc/quote/subshell tests below pin the false-positive shapes that
substring test was blind to (dev-env#499's original repro class) but the
anchored predicate correctly rejects.

`pull_command()` (dev-env#488) is the pure decision of which git invocation
fast-forwards local main: `git fetch origin main:main` fails ('refusing to fetch
into branch ... checked out') whenever main is the branch currently checked out
at the target path — always true for dev-env's own canonical, which must stay on
`main` per its symlink architecture — so a plain `pull --ff-only` is used there
instead; the feature-branch-checked-out case (issue #275) is unchanged.

dev-env#557: `main()` adds a second guard — `if is_merge_help_only(command):
sys.exit(0)`, right after the existing `if not is_pr_merge_command(command):
sys.exit(0)` line, before computing `exit_code` — so a
`gh pr merge --help` command never reaches the live `gh pr view` fallback
that would otherwise misattribute an unrelated already-merged PR to the
harmless `--help` invocation, and never falls through to the live
`extract_repo`/`list_worktrees`/`pull_main` git calls further down `main()`.
`is_merge_help_only` itself is exhaustively tested in `test_hookio.py`; the
composition test below pins that `is_successful_merge` (the predicate the
guard sits behind) returns False for exactly the `--help` shape
`is_merge_help_only` returns True for.

The `pull_main` / `park_worktree_off_main` / `extract_repo` git calls are
intentionally not tested (they shell out and the repo avoids subprocess mocks);
their pure message builders (`format_pull_message` / `format_park_message`) and
the `plan_advisory` channel decision — extracted in PR5 (dev-env#736) so the
hook's advisories route through `_hookout` (park warning -> model via exit-2
stderr, routine pull status -> user systemMessage) — are covered below.

Usage:
    py -3 claude/scripts/tests/test_post_pr_merge_pull.py

Exit 0 = all pass.
"""

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# tests/ -> scripts/ -> claude/ -> repo root
REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "claude" / "scripts" / "post-pr-merge-pull.py"

# The script imports _winsubp and _hookio (siblings in scripts/); make resolvable.
sys.path.insert(0, str(SCRIPT.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _heartbeat_isolation import isolate_heartbeat  # noqa: E402

isolate_heartbeat()  # test_main_pulls_journal_under_fake_home runs the real main()

# Hyphenated filename — import by path rather than `import`.
_spec = importlib.util.spec_from_file_location("post_pr_merge_pull", SCRIPT)
assert _spec and _spec.loader, f"cannot load module spec from {SCRIPT}"
ppmp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ppmp)  # safe: main() is guarded by __main__
is_successful_merge = ppmp.is_successful_merge
extract_repo = ppmp.extract_repo
pull_command = ppmp.pull_command
format_pull_message = ppmp.format_pull_message
format_park_message = ppmp.format_park_message
plan_advisory = ppmp.plan_advisory

# is_merge_help_only lives in _hookio (a sibling); SCRIPT.parent already on
# sys.path via the insert above.
from _hookio import is_merge_help_only  # noqa: E402


def test_clean_merge_with_marker_pulls() -> str:
    # The success marker is what confirms a completed merge; the exit code is
    # no longer consulted at all (dev-env#485) — true whether it came from a
    # clean canonical-checkout exit or a worktree's non-zero cleanup failure
    # (issue #275).
    assert is_successful_merge(
        "gh pr merge 380 --squash --delete-branch",
        "Squashed and merged pull request #380",
    )
    return "'Squashed and merged' marker -> pull"


def test_non_merge_command_ignored() -> str:
    assert not is_successful_merge("gh pr create --fill", "")
    assert not is_successful_merge("git push", "")
    return "non-merge commands -> no-op"


def test_failed_merge_no_marker_ignored() -> str:
    # A genuine merge failure (no success marker) must not pull.
    assert not is_successful_merge(
        "gh pr merge 380 --squash", "X Pull request #380 is not mergeable",
    )
    return "gh pr merge failed (no marker) -> no-op"


def test_help_invocation_no_marker_ignored() -> str:
    # dev-env#485 regression: `gh pr merge --help` exits 0 but prints no
    # success marker. The old exit_code==0 OR marker gate fired here; gating
    # on the marker alone fixes it.
    assert not is_successful_merge(
        "gh pr merge --help",
        "FLAGS\n      --admin   Use administrator privileges to merge a pull request",
    )
    return "gh pr merge --help (exit 0, no marker) -> no-op (dev-env#485)"


def test_rest_merge_fallback_with_marker_pulls() -> str:
    # dev-env#986: the two-step REST merge fallback bypasses `gh pr merge`
    # entirely (e.g. during a GitHub GraphQL rate-limit outage).
    assert is_successful_merge(
        "gh api -X PUT repos/brownm09/dev-env/pulls/42/merge -f merge_method=squash",
        '{"sha":"abc123","merged":true,"message":"Pull Request successfully merged"}',
    )
    return "REST merge fallback + \"merged\":true -> pull (dev-env#986)"


def test_rest_merge_fallback_without_marker_ignored() -> str:
    assert not is_successful_merge(
        "gh api -X PUT repos/brownm09/dev-env/pulls/42/merge -f merge_method=squash",
        '{"message":"Merge already in progress"}',
    )
    return "REST merge call without \"merged\":true -> no-op"


# ---------------------------------------------------------------------------
# command-shape anchoring (dev-env#529, ADR-050 Amendment 9)
#
# Each command below contains the literal substring "gh pr merge" but not as
# a genuine top-level invocation. Paired with an output that DOES carry a
# real success marker, isolating the command-shape check: the old crude
# `"gh pr merge" not in command` substring test would have proceeded past
# this check straight to the (passing) marker check and fired -- a false
# positive. The scan_top_level-anchored check returns False before the
# marker is ever consulted.
# ---------------------------------------------------------------------------

def test_merge_text_in_heredoc_body_not_matched() -> str:
    command = "git commit -F - <<'EOF'\ngh pr merge --squash --delete-branch\nEOF"
    assert not is_successful_merge(command, "Squashed and merged pull request #380")
    return "'gh pr merge' text inside a heredoc body -> no match (dev-env#529)"


def test_merge_text_inside_double_quotes_not_matched() -> str:
    # The && inside the quoted commit message would, without quote-tracking,
    # wrongly carve out a second top-level segment starting with "gh pr
    # merge" -- the dev-env#499 false-positive class scan_top_level exists
    # to prevent.
    command = 'git commit -m "gh pr create --fill && gh pr merge --auto"'
    assert not is_successful_merge(command, "Squashed and merged pull request #380")
    return "'gh pr merge' text inside a double-quoted commit message -> no match (dev-env#529)"


def test_merge_text_inside_subshell_not_matched() -> str:
    command = "echo $(gh pr create --fill && gh pr merge --auto)"
    assert not is_successful_merge(command, "Squashed and merged pull request #380")
    return "'gh pr merge' text inside a $() subshell -> no match (dev-env#529)"


# ---------------------------------------------------------------------------
# extract_repo — pure-string resolution paths (dev-env#446 / ADR-067)
#
# The git-remote subprocess fallback is not tested (repo convention: no mocks).
# The --repo flag path is already exercised implicitly by is_successful_merge
# tests; these cover the new URL-extraction path added in ADR-067.
# ---------------------------------------------------------------------------

def test_extract_repo_from_url_in_command() -> str:
    repo = extract_repo(
        "gh pr merge https://github.com/brownm09/dev-env/pull/443 --squash --delete-branch",
        "/Git/lifting-logbook",
    )
    assert repo == "brownm09/dev-env", f"got {repo!r}"
    return "GitHub PR URL in command -> correct owner/repo regardless of cwd"


def test_extract_repo_rest_merge_path() -> str:
    repo = extract_repo(
        "gh api -X PUT repos/brownm09/dev-env/pulls/42/merge -f merge_method=squash",
        "/Git/lifting-logbook",
    )
    assert repo == "brownm09/dev-env", f"got {repo!r}"
    return "REST merge fallback path -> correct owner/repo regardless of cwd (dev-env#986)"


def test_extract_repo_rest_decoy_in_subject_not_hijacked() -> str:
    # dev-env#986 review finding: repo_from_rest_merge_path was called
    # unconditionally on the raw command, so a --subject value shaped like a
    # REST merge path could hijack resolution even for an ordinary gh pr
    # merge command that named no repo of its own. Gated behind
    # is_rest_merge_command(command) now (False here -- no genuine top-level
    # `gh api` invocation is present), so this falls through to the
    # git-remote subprocess fallback instead of the decoy -- proven with a
    # cwd that has no git repo, so that fallback (uncovered by this suite
    # per its own doc comment above) fails cleanly and returns None rather
    # than the decoy "other/repo".
    cmd = 'gh pr merge 42 --squash --subject "fix: handle repos/other/repo/pulls/9/merge path"'
    repo = extract_repo(cmd, "C:/Users/brown/.claude/scratch/nonexistent-dir-for-dev-env-986-test")
    assert repo != "other/repo", f"decoy repo leaked through: {repo!r}"
    return "REST-path-shaped decoy inside --subject on a real gh pr merge -> not hijacked (dev-env#986)"


def test_extract_repo_from_url_other_repo() -> str:
    repo = extract_repo(
        "gh pr merge https://github.com/brownm09/lifting-logbook/pull/99 --squash",
        "/Git/dev-env",
    )
    assert repo == "brownm09/lifting-logbook", f"got {repo!r}"
    return "GitHub PR URL for a different repo -> that repo's slug"


def test_extract_repo_repo_flag_takes_precedence() -> str:
    # --repo flag wins over any URL in the command string (first check in order).
    repo = extract_repo(
        "gh pr merge --repo brownm09/dev-env https://github.com/brownm09/lifting-logbook/pull/1",
        "/Git/lifting-logbook",
    )
    assert repo == "brownm09/dev-env", f"--repo flag should win: got {repo!r}"
    return "--repo flag takes precedence over GitHub URL in command"


def test_extract_repo_short_flag_form() -> str:
    # dev-env#616: gh's -R shorthand for --repo was not recognized, so a
    # `-R owner/repo` merge command fell through to the URL/cd-chain/cwd
    # fallbacks instead of the flag's own explicit repo.
    repo = extract_repo(
        "gh pr merge 611 -R brownm09/dev-env --squash",
        "/Git/lifting-logbook",
    )
    assert repo == "brownm09/dev-env", f"got {repo!r}"
    return "-R flag (gh's --repo shorthand) resolves identically to --repo (dev-env#616)"


def test_extract_repo_dash_r_mid_word_not_matched() -> str:
    # dev-env#626 / review finding on PR #623: mid-word "-R" (not a standalone
    # token) must not be mistaken for the flag -- proven here by combining it
    # with a real PR URL later in the command; the pre-fix unanchored regex
    # would have wrongly matched the mid-word text first and returned the
    # wrong repo (this file's extract_repo() checks the whole raw command,
    # not just the merge invocation's own arg span, so it is the most exposed
    # of the four fixed sites to this class of false match).
    repo = extract_repo(
        "gh pr merge 42 xx-R brownm09/other-repo https://github.com/brownm09/dev-env/pull/42 --squash",
        "/Git/lifting-logbook",
    )
    assert repo == "brownm09/dev-env", f"got {repo!r}"
    return "mid-word '-R' skipped, falls through to the real PR URL (dev-env#626)"


def test_extract_repo_dash_r_inside_quoted_subject_not_matched() -> str:
    # dev-env#626, ADR-050 Amendment 15: a --subject value containing a
    # legitimately space-separated "-R other/repo" substring must not be
    # mistaken for the flag either -- mirrors the mid-word case above but for
    # the quoted-value shape the (?<!\S) lookbehind alone cannot catch. Falls
    # through to the real PR URL later in the command.
    repo = extract_repo(
        'gh pr merge 42 --subject "see -R other/repo for context" '
        "https://github.com/brownm09/dev-env/pull/42 --squash",
        "/Git/lifting-logbook",
    )
    assert repo == "brownm09/dev-env", f"got {repo!r}"
    return "quoted --subject decoy '-R other/repo' skipped, falls through to the real PR URL (dev-env#626)"


def test_extract_repo_flag_survives_alongside_quoted_decoy() -> str:
    # A real, unquoted --repo flag must still resolve correctly even when a
    # quoted --subject value elsewhere in the same command contains a decoy.
    repo = extract_repo(
        'gh pr merge 42 --repo brownm09/dev-env --subject "see -R other/repo for context"',
        "/Git/lifting-logbook",
    )
    assert repo == "brownm09/dev-env", f"got {repo!r}"
    return "real --repo flag resolves correctly alongside a quoted decoy (dev-env#626)"


def test_extract_repo_url_shaped_decoy_inside_subject_not_matched() -> str:
    # dev-env#634, ADR-050 Amendment 17: this file's own PR-URL fallback
    # (step 2) has the identical quoted-value blind spot the --repo/-R flag
    # regex had before dev-env#626 -- a --subject value containing a
    # URL-shaped decoy must not be mistaken for the merge's actual target
    # repo. Paired with a real trailing URL (mirrors the -R decoy tests
    # above) so resolution happens at step 2 and never falls through to the
    # live git-remote subprocess call.
    repo = extract_repo(
        'gh pr merge 42 --subject "see https://github.com/other/repo/pull/1 for context" '
        "https://github.com/brownm09/dev-env/pull/42 --squash",
        "/Git/lifting-logbook",
    )
    assert repo == "brownm09/dev-env", f"got {repo!r}"
    return "quoted --subject URL-shaped decoy skipped, falls through to the real PR URL (dev-env#634)"


def test_extract_repo_flag_survives_alongside_quoted_url_decoy() -> str:
    # A real, unquoted --repo flag must still resolve correctly even when a
    # quoted --subject value elsewhere in the same command contains a
    # URL-shaped decoy for a different repo.
    repo = extract_repo(
        'gh pr merge 42 --repo brownm09/dev-env --subject '
        '"see https://github.com/other/repo/pull/1 for context"',
        "/Git/lifting-logbook",
    )
    assert repo == "brownm09/dev-env", f"got {repo!r}"
    return "real --repo flag resolves correctly alongside a quoted URL-shaped decoy (dev-env#634)"


def test_extract_repo_equals_flag_form() -> str:
    # The `=` form (--repo=owner/repo) was silently missed by this file's own
    # space-only regex pre-consolidation; the shared _repo_target flag accepts
    # both (dev-env#482 Gap 2 -- sibling of the -R fix already in dev-env#616).
    repo = extract_repo("gh pr merge 5 --repo=brownm09/dev-env --squash", "/Git/lifting-logbook")
    assert repo == "brownm09/dev-env", f"got {repo!r}"
    return "--repo=owner/repo (equals form) now resolves (dev-env#482)"


def test_extract_repo_chained_sibling_flag_not_leaked() -> str:
    # dev-env#482 Gap 1: the --repo flag search was unbounded (the whole
    # command), so a chained sibling `gh pr create --repo X` leaked its flag
    # into the merge's repo resolution -- whichever --repo appeared first won.
    # Scoping the flag to the merge invocation's own args (merge_args, via
    # _repo_target) fixes it: the merge's OWN --repo wins.
    repo = extract_repo(
        "gh pr create --repo brownm09/repo-a --fill && "
        "gh pr merge 5 --repo brownm09/repo-b --squash --delete-branch",
        "/Git/lifting-logbook",
    )
    assert repo == "brownm09/repo-b", f"got {repo!r} (sibling create's --repo leaked?)"
    return "chained sibling `gh pr create --repo X`'s flag no longer leaks into the merge (dev-env#482 Gap 1)"


def test_pull_command_on_main_uses_fetch_then_ff_merge() -> str:
    cmds = pull_command("C:/Users/brown/Git/dev-env", True)
    assert cmds == [
        ["git", "-C", "C:/Users/brown/Git/dev-env", "fetch", "origin", "main"],
        ["git", "-C", "C:/Users/brown/Git/dev-env", "merge", "--ff-only", "origin/main"],
    ], cmds
    assert not any("pull" in c for c in cmds), "pull merges the shared FETCH_HEAD (dev-env#1166)"
    return "canonical on main -> fetch + merge --ff-only origin/main, never pull ('git fetch origin main:main' would fail: refusing to fetch into branch ... checked out)"


def test_pull_main_shares_one_timeout_budget() -> str:
    """fetch + merge run under one deadline below the hook's 30s timeout, so a slow fetch
    cannot leave the merge to be killed by the harness with no status line."""
    clock = [0.0]
    timeouts = []

    def fake_run(cmd, **kw):
        timeouts.append(kw["timeout"])
        clock[0] += 20.0  # the fetch is slow
        return ppmp.subprocess.CompletedProcess(cmd, 0, "", "")

    orig_run, orig_clock = ppmp.subprocess.run, ppmp.time.monotonic
    ppmp.subprocess.run, ppmp.time.monotonic = fake_run, lambda: clock[0]
    try:
        msg = ppmp.pull_main("C:/Users/brown/Git/dev-env", "brownm09/dev-env", True)
    finally:
        ppmp.subprocess.run, ppmp.time.monotonic = orig_run, orig_clock
    assert timeouts == [ppmp.PULL_BUDGET_S, ppmp.PULL_BUDGET_S - 20.0], timeouts
    assert ppmp.PULL_BUDGET_S < 30, "budget must stay under the hook's own 30s timeout"
    assert "local main updated" in msg, msg
    return "fetch + merge share one deadline (25s, then what is left), under the 30s hook timeout"


def test_pull_command_off_main_uses_fetch_into_ref() -> str:
    cmds = pull_command("C:/Users/brown/Git/lifting-logbook", False)
    assert cmds == [["git", "-C", "C:/Users/brown/Git/lifting-logbook", "fetch", "origin", "main:main"]], cmds
    return "canonical on a feature branch (or worktree squatting main) -> fetch-into-ref, unchanged (issue #275)"


# ---------------------------------------------------------------------------
# is_merge_help_only composition (dev-env#557)
# ---------------------------------------------------------------------------

def test_help_command_not_successful_merge_and_is_help_only() -> str:
    command = "gh pr merge --help"
    output = "FLAGS\n      --admin   Use administrator privileges to merge a pull request"
    assert not is_successful_merge(command, output), "no success marker -> not is_successful_merge"
    assert is_merge_help_only(command), "gh pr merge --help -> is_merge_help_only True"
    return "gh pr merge --help: is_successful_merge False, is_merge_help_only True -> guard fires (dev-env#557)"


def test_unresolved_real_merge_is_not_help_only() -> str:
    # A genuine merge with no marker (e.g. dev-env#489's lost-marker shape) and
    # a non-zero exit must NOT be classified as help-only -- the live gh-pr-view
    # fallback must still be attempted for this shape, unchanged.
    command = "gh pr merge --squash --delete-branch"
    output = "failed to run git: fatal: 'main' is already checked out at 'C:/Users/brown/Git/dev-env'"
    assert not is_successful_merge(command, output)
    assert not is_merge_help_only(command), "bare merge, no --help -> guard must not suppress it"
    return "unresolved real merge (no marker, non-help) -> is_merge_help_only False (fallback unaffected)"


# ---------------------------------------------------------------------------
# PR5 (dev-env#736): pure message builders + channel decision. The
# subprocess-bound pull_main / park_worktree_off_main wrappers stay untested
# (repo convention); their message text and the channel routing are pinned here.
# ---------------------------------------------------------------------------

def test_format_pull_message_success_with_detail() -> str:
    msg = format_pull_message(
        "brownm09/dev-env", "pull", returncode=0, stdout="Updating 1abc..2def", stderr="",
    )
    assert msg == "[post-merge-pull] brownm09/dev-env: local main updated — Updating 1abc..2def", msg
    return "returncode 0 with detail -> 'local main updated — <detail>'"


def test_format_pull_message_already_up_to_date() -> str:
    msg = format_pull_message("brownm09/dev-env", "pull", returncode=0, stdout="", stderr="")
    assert msg.endswith("local main updated — already up to date"), msg
    return "returncode 0, no output -> 'already up to date'"


def test_format_pull_message_git_failed() -> str:
    msg = format_pull_message(
        "brownm09/dev-env", "fetch", returncode=1, stdout="", stderr="fatal: refusing",
    )
    assert msg == "[post-merge-pull] brownm09/dev-env: git fetch failed — fatal: refusing", msg
    return "returncode != 0 -> 'git <kind> failed — <err>'"


def test_format_pull_message_timeout() -> str:
    msg = format_pull_message("brownm09/dev-env", "pull", timed_out=True)
    assert msg == "[post-merge-pull] brownm09/dev-env: git pull timed out", msg
    return "timed_out -> 'git pull timed out'"


def test_format_pull_message_exception() -> str:
    msg = format_pull_message("brownm09/dev-env", "fetch", error="boom")
    assert msg == "[post-merge-pull] brownm09/dev-env: unexpected error — boom", msg
    return "error -> 'unexpected error — <exc>'"


def test_format_park_message_success() -> str:
    msg = format_park_message("claude/foo", ok=True)
    assert "parked this worktree off main onto claude/foo" in msg, msg
    assert "freed the main ref" in msg, msg
    return "ok -> 'parked this worktree off main onto <branch> — freed the main ref ...'"


def test_format_park_message_exception() -> str:
    msg = format_park_message("claude/foo", exc="detached HEAD")
    assert msg == "[post-merge-pull] could not park worktree off main — detached HEAD", msg
    return "exc -> 'could not park worktree off main — <exc>'"


def test_format_park_message_branch_exists() -> str:
    msg = format_park_message("claude/foo", detail="fatal: branch 'claude/foo' already exists")
    assert "could not park worktree off main (branch claude/foo may already exist)" in msg, msg
    assert "already exists" in msg, msg
    return "non-zero checkout -> 'could not park ... (branch <b> may already exist) — <detail>'"


def test_plan_advisory_park_present_needs_block() -> str:
    # A park message means the model's own cwd branch changed underneath it, so it
    # must be surfaced to the model (needs_block True -> exit-2 stderr), carrying the
    # routine status too.
    planned = plan_advisory("status line", "parked ...")
    assert planned == (True, "status line\nparked ..."), planned
    return "status + park -> (True, both lines) — model must see it"


def test_plan_advisory_park_only_needs_block() -> str:
    planned = plan_advisory(None, "parked ...")
    assert planned == (True, "parked ..."), planned
    return "park only -> (True, park)"


def test_plan_advisory_status_only_is_user_toast() -> str:
    planned = plan_advisory("status line", None)
    assert planned == (False, "status line"), planned
    return "status only -> (False, status) — systemMessage toast"


def test_plan_advisory_nothing_is_none() -> str:
    assert plan_advisory(None, None) is None
    assert plan_advisory("", "") is None
    return "no messages -> None (nothing to emit)"


def _git(*args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
                           "-c", "init.defaultBranch=main", "-c", "core.hooksPath=", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def test_main_pulls_journal_under_fake_home() -> str:
    """dev-env#1543: a journal merge fast-forwards the journal clone under this machine's home,
    not a literal author path. The real pull runs, but only on a path under the fake home: any
    other path fails the test before git touches it."""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "home"
        journal = home / "Git" / "engineering-journal"
        origin = Path(tmp) / "origin.git"
        other = Path(tmp) / "other"
        journal.mkdir(parents=True)
        _git("init", "-q", str(journal))
        _git("-C", str(journal), "commit", "-q", "--allow-empty", "-m", "one")
        _git("clone", "-q", "--bare", str(journal), str(origin))
        _git("-C", str(journal), "remote", "add", "origin", str(origin))
        _git("-C", str(journal), "fetch", "-q", "origin")
        _git("clone", "-q", str(origin), str(other))
        _git("-C", str(other), "commit", "-q", "--allow-empty", "-m", "merged PR")
        _git("-C", str(other), "push", "-q", "origin", "main")
        want = _git("-C", str(other), "rev-parse", "HEAD")

        real_pull, seen = ppmp.pull_main, []

        def pull_only_under_home(local_path, repo, on_main):
            seen.append(local_path)
            if not Path(local_path).resolve().is_relative_to(home.resolve()):
                raise AssertionError(f"pulled {local_path}, outside the fake home {home}")
            return real_pull(local_path, repo, on_main)

        payload = {"tool_name": "Bash", "cwd": tmp,
                   "tool_input": {"command": "gh pr merge 5 --repo brownm09/engineering-journal --squash"},
                   "tool_response": {"stdout": "Squashed and merged pull request #5"}}
        saved = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "DEV_ENV_JOURNAL_PATH")}
        stdin = sys.stdin
        try:
            os.environ.update(HOME=str(home), USERPROFILE=str(home))
            os.environ.pop("DEV_ENV_JOURNAL_PATH", None)
            ppmp.pull_main = pull_only_under_home
            sys.stdin = io.StringIO(json.dumps(payload))
            try:
                ppmp.main()
            except SystemExit:
                pass
        finally:
            ppmp.pull_main, sys.stdin = real_pull, stdin
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        if not seen:
            raise AssertionError("the hook pulled nothing (journal path not found under the fake home?)")
        got = _git("-C", str(journal), "rev-parse", "main")
        if got != want:
            raise AssertionError(f"journal main at {got[:7]}, expected origin's {want[:7]}")
    return "a journal merge fast-forwards <home>/Git/engineering-journal, and nothing else"


def test_lifting_logbook_both_owners_map_to_one_clone() -> str:
    """dev-env#1014: lifting-logbook moved from brownm09 to merickvaughn. Its clone's remote now
    names merickvaughn, so a merge resolved through `git remote` (the bare-cwd and cd-chain cases)
    yields that owner; a command typed with the old owner still works through GitHub's redirect.
    Both must reach the same clone, or the post-merge pull silently never runs."""
    paths = ppmp.repo_local_paths()
    new, old = paths.get("merickvaughn/lifting-logbook"), paths.get("brownm09/lifting-logbook")
    want = str(Path.home() / "Git" / "lifting-logbook")
    assert new == want, f"merickvaughn/lifting-logbook -> {new!r}, expected {want!r}"
    assert old == want, f"brownm09/lifting-logbook -> {old!r}, expected {want!r}"
    return "merickvaughn/ and brownm09/lifting-logbook both map to <home>/Git/lifting-logbook"


def main() -> int:
    tests = [
        ("main: a journal merge pulls the journal under this home (dev-env#1543)", test_main_pulls_journal_under_fake_home),
        ("repo_local_paths: both lifting-logbook owners -> one clone (dev-env#1014)", test_lifting_logbook_both_owners_map_to_one_clone),
        ("merge marker present -> pulls", test_clean_merge_with_marker_pulls),
        ("non-merge command ignored", test_non_merge_command_ignored),
        ("failed merge with no marker ignored", test_failed_merge_no_marker_ignored),
        ("gh pr merge --help (no marker) ignored (dev-env#485)", test_help_invocation_no_marker_ignored),
        ("'gh pr merge' text in heredoc body ignored (dev-env#529)", test_merge_text_in_heredoc_body_not_matched),
        ("'gh pr merge' text in double quotes ignored (dev-env#529)", test_merge_text_inside_double_quotes_not_matched),
        ("'gh pr merge' text in $() subshell ignored (dev-env#529)", test_merge_text_inside_subshell_not_matched),
        ("REST merge fallback + \"merged\":true -> pulls (dev-env#986)", test_rest_merge_fallback_with_marker_pulls),
        ("REST merge fallback without marker ignored (dev-env#986)", test_rest_merge_fallback_without_marker_ignored),
        ("extract_repo: REST merge fallback path -> owner/repo (dev-env#986)", test_extract_repo_rest_merge_path),
        ("extract_repo: REST-path decoy in --subject not hijacked (dev-env#986)", test_extract_repo_rest_decoy_in_subject_not_hijacked),
        ("extract_repo: GitHub URL in command -> owner/repo", test_extract_repo_from_url_in_command),
        ("extract_repo: URL for different repo", test_extract_repo_from_url_other_repo),
        ("extract_repo: --repo flag beats URL", test_extract_repo_repo_flag_takes_precedence),
        ("extract_repo: -R shorthand resolves same as --repo (dev-env#616)", test_extract_repo_short_flag_form),
        ("extract_repo: mid-word '-R' not matched (dev-env#626)", test_extract_repo_dash_r_mid_word_not_matched),
        ("extract_repo: '-R' inside quoted --subject not matched (dev-env#626)", test_extract_repo_dash_r_inside_quoted_subject_not_matched),
        ("extract_repo: --repo flag survives alongside quoted decoy (dev-env#626)", test_extract_repo_flag_survives_alongside_quoted_decoy),
        ("extract_repo: URL-shaped decoy inside quoted --subject not matched (dev-env#634)", test_extract_repo_url_shaped_decoy_inside_subject_not_matched),
        ("extract_repo: --repo flag survives alongside quoted URL-shaped decoy (dev-env#634)", test_extract_repo_flag_survives_alongside_quoted_url_decoy),
        ("extract_repo: --repo=owner/repo equals form resolves (dev-env#482)", test_extract_repo_equals_flag_form),
        ("extract_repo: chained sibling create's --repo not leaked into merge (dev-env#482)", test_extract_repo_chained_sibling_flag_not_leaked),
        ("pull_command: canonical on main -> fetch + ff-only merge", test_pull_command_on_main_uses_fetch_then_ff_merge),
        ("pull_main: fetch + merge share one timeout budget", test_pull_main_shares_one_timeout_budget),
        ("pull_command: canonical off main -> fetch-into-ref", test_pull_command_off_main_uses_fetch_into_ref),
        ("gh pr merge --help: guard fires (dev-env#557)", test_help_command_not_successful_merge_and_is_help_only),
        ("unresolved real merge: guard does not suppress fallback", test_unresolved_real_merge_is_not_help_only),
        ("format_pull_message: success with detail", test_format_pull_message_success_with_detail),
        ("format_pull_message: already up to date", test_format_pull_message_already_up_to_date),
        ("format_pull_message: git failed", test_format_pull_message_git_failed),
        ("format_pull_message: timeout", test_format_pull_message_timeout),
        ("format_pull_message: exception", test_format_pull_message_exception),
        ("format_park_message: success", test_format_park_message_success),
        ("format_park_message: checkout raised", test_format_park_message_exception),
        ("format_park_message: branch already exists", test_format_park_message_branch_exists),
        ("plan_advisory: status + park -> needs_block", test_plan_advisory_park_present_needs_block),
        ("plan_advisory: park only -> needs_block", test_plan_advisory_park_only_needs_block),
        ("plan_advisory: status only -> user toast", test_plan_advisory_status_only_is_user_toast),
        ("plan_advisory: nothing -> None", test_plan_advisory_nothing_is_none),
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
