#!/usr/bin/env python3
"""Unit tests for _hookio.read_command_output — the shared PostToolUse output read.

Claude Code's Bash hook payload exposes a command's output under
`tool_response.stdout` / `tool_response.stderr`, NOT `output`. `post-tool-use.py`
read the legacy `output` field and therefore silently never fired (dev-env #377 /
ADR-049); the same wrong read existed in four sibling hooks (#380). The fix is the
shared `read_command_output` helper in `claude/scripts/_hookio.py`, imported by all
five hooks. These tests pin its field precedence offline (no network, no gh).

Usage:
    py -3 claude/scripts/tests/test_hookio.py

Exit 0 = all pass.
"""

import os
import re
import sys
import tempfile
from pathlib import Path

# tests/ -> scripts/ -> claude/ -> repo root
REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "claude" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from _hookio import (  # noqa: E402
    created_item_url,
    effective_merge_dir,
    is_absolute_path,
    is_help_only,
    is_merge_help_only,
    is_pr_merge_command,
    is_rest_merge_command,
    load_hook_input,
    mask_prose_flag_values,
    mask_quoted_spans,
    merge_pr_number_from_output,
    output_has_merge_marker,
    output_has_rest_merge_marker,
    read_command,
    resolve_merge_dir,
    rest_merge_endpoints,
    rest_merge_pr_number,
    UNRESOLVED_DIR,
    read_command_output,
    read_cwd,
    read_tool_input_field,
    scan_top_level,
    split_top_level,
    strip_line_continuations,
)

URL = "https://github.com/brownm09/dev-env/issues/377"


def test_reads_stdout() -> str:
    # The real Bash payload shape: output lives under `stdout`, not `output`.
    payload = {"tool_response": {"stdout": URL, "stderr": "", "interrupted": False}}
    assert read_command_output(payload) == URL, "stdout should be read"
    return "stdout-shaped payload -> stdout content (the #377 regression)"


def test_combines_stdout_and_stderr() -> str:
    # `gh pr merge` prints its success line to stderr; both must be captured.
    payload = {"tool_response": {"stdout": "done", "stderr": "warn"}}
    assert read_command_output(payload) == "done\nwarn", "stdout+stderr joined"
    return "stdout + stderr are both captured, newline-joined"


def test_stderr_only() -> str:
    # gh writes the merge success marker to stderr with no stdout.
    payload = {"tool_response": {"stdout": "", "stderr": "Squashed and merged pull request #380"}}
    assert read_command_output(payload) == "Squashed and merged pull request #380"
    return "stderr-only payload -> stderr content (the gh pr merge shape)"


def test_legacy_output_fallback() -> str:
    # If a build ever sends the legacy `output` field, still read it.
    payload = {"tool_response": {"output": URL}}
    assert read_command_output(payload) == URL, "legacy output fallback"
    return "legacy `output` field still works (forward/backward compatible)"


def test_stdout_preferred_over_legacy_output() -> str:
    payload = {"tool_response": {"stdout": "real", "output": "legacy"}}
    assert read_command_output(payload) == "real", "stdout wins over legacy output"
    return "stdout/stderr take precedence over the legacy output field"


def test_empty_and_malformed_payloads() -> str:
    assert read_command_output({}) == "", "missing tool_response -> ''"
    assert read_command_output({"tool_response": {}}) == "", "empty tool_response -> ''"
    assert read_command_output({"tool_response": None}) == "", "None tool_response -> ''"
    assert read_command_output({"tool_response": "x"}) == "", "non-dict tool_response -> ''"
    return "missing/empty/None/non-dict tool_response all yield '' (no crash)"


def test_read_command_output_non_dict_data() -> str:
    # dev-env#1028 post-review finding: a valid-JSON-but-non-dict top-level
    # payload (list/string/int/None) crashed at the FIRST `data.get(...)`
    # inside this function -- one level above the tool_response guard above,
    # added alongside the same guard in the new read_command/read_cwd
    # helpers this dev-env#1028 fix introduces.
    for bad in (["not", "a", "dict"], "just a string", 42, None):
        assert read_command_output(bad) == "", f"non-dict data {bad!r} -> ''"
    return "non-dict top-level data (list/str/int/None) -> '', never raises"


def test_old_output_read_would_have_been_empty() -> str:
    # Pin the root cause: the pre-fix read (`.get("output")`) on the real shape
    # is empty, which is exactly what silently broke the four sibling hooks.
    real_shape = {"stdout": URL, "stderr": "", "interrupted": False, "isImage": False}
    assert real_shape.get("output", "") == "", "pre-fix read must be empty on real shape"
    assert read_command_output({"tool_response": real_shape}) == URL, "fixed read recovers content"
    return "pre-fix `output` read was '' on the real payload; fixed read recovers it"


# ---------------------------------------------------------------------------
# read_command / read_cwd (dev-env#1028) -- extend
# read_command_output's "never raises" contract to more fields
# usage-snapshot.py's main() (and fourteen sibling call sites, not migrated
# here) previously read via an unguarded inline `.get(x, {}).get(...)` chain.
# That chain's `{}` default only substitutes when the KEY is absent -- a
# present-but-None (or otherwise non-dict) tool_input/tool_response passes
# straight through and throws AttributeError on the next .get(), silently
# discarding the event before any trace/action. A non-dict top-level `data`
# (a list/string/number/null -- still valid JSON) is the same class one level
# up (dev-env#1028 post-review finding), added to all four read_* helpers
# including the pre-existing read_command_output.
# ---------------------------------------------------------------------------

def test_read_command_normal_dict() -> str:
    payload = {"tool_input": {"command": "git status"}}
    assert read_command(payload) == "git status"
    return "normal tool_input dict -> its command string"


def test_read_command_missing_and_malformed_tool_input() -> str:
    assert read_command({}) == "", "missing tool_input -> ''"
    assert read_command({"tool_input": {}}) == "", "empty tool_input -> ''"
    assert read_command({"tool_input": None}) == "", "None tool_input -> '' (the dev-env#1028 crash shape)"
    assert read_command({"tool_input": "x"}) == "", "non-dict (str) tool_input -> ''"
    assert read_command({"tool_input": [1, 2]}) == "", "non-dict (list) tool_input -> ''"
    return "missing/empty/None/non-dict tool_input all yield '' (no crash) -- was AttributeError pre-fix"


def test_read_command_non_string_command_field() -> str:
    assert read_command({"tool_input": {"command": 12345}}) == "", "non-string command value -> ''"
    assert read_command({"tool_input": {}}) == "", "missing command key -> ''"
    return "non-string / absent command field -> ''"


def test_read_command_non_dict_data() -> str:
    # dev-env#1028 post-review finding: a valid-JSON-but-non-dict top-level
    # payload (list/string/number/None) crashed at the FIRST `data.get(...)`
    # inside these helpers -- one level above the tool_input/tool_response
    # guard, and the exact same silent-crash class this PR exists to close.
    for bad in (["not", "a", "dict"], "just a string", 42, None):
        assert read_command(bad) == "", f"non-dict data {bad!r} -> ''"
    return "non-dict top-level data (list/str/int/None) -> '', never raises"


# ---------------------------------------------------------------------------
# read_tool_input_field (dev-env#1031/#1033) -- the general form read_command
# is now a thin wrapper over. Same contract, mirrored test shape, generalized
# to an arbitrary field name (memory-write-advisory.py's "file_path"/"content",
# pre-tool-use-worktree-path-check.py's computed _PATH_FIELD[tool_name]).
# ---------------------------------------------------------------------------

def test_read_tool_input_field_normal_dict() -> str:
    payload = {"tool_input": {"file_path": "C:/repo/foo.py", "content": "hello"}}
    assert read_tool_input_field(payload, "file_path") == "C:/repo/foo.py"
    assert read_tool_input_field(payload, "content") == "hello"
    return "normal tool_input dict -> the requested field's string value"


def test_read_tool_input_field_missing_and_malformed_tool_input() -> str:
    assert read_tool_input_field({}, "file_path") == "", "missing tool_input -> ''"
    assert read_tool_input_field({"tool_input": {}}, "file_path") == "", "empty tool_input -> ''"
    assert read_tool_input_field({"tool_input": None}, "file_path") == "", "None tool_input -> '' (the dev-env#1028 crash shape)"
    assert read_tool_input_field({"tool_input": "x"}, "file_path") == "", "non-dict (str) tool_input -> ''"
    assert read_tool_input_field({"tool_input": [1, 2]}, "file_path") == "", "non-dict (list) tool_input -> ''"
    return "missing/empty/None/non-dict tool_input all yield '' (no crash)"


def test_read_tool_input_field_non_string_and_missing_field() -> str:
    assert read_tool_input_field({"tool_input": {"file_path": 42}}, "file_path") == "", "non-string field value -> ''"
    assert read_tool_input_field({"tool_input": {"content": "x"}}, "file_path") == "", "requested field absent (a different one present) -> ''"
    return "non-string / absent requested field -> ''"


def test_read_tool_input_field_non_dict_data() -> str:
    for bad in (["not", "a", "dict"], "just a string", 42, None):
        assert read_tool_input_field(bad, "file_path") == "", f"non-dict data {bad!r} -> ''"
    return "non-dict top-level data (list/str/int/None) -> '', never raises"


def test_read_command_is_read_tool_input_field_command_wrapper() -> str:
    # Pins the delegation relationship directly, not just "same output for
    # these examples" -- read_command must be read_tool_input_field(data,
    # "command"), not a parallel re-implementation the two could drift from.
    for payload in (
        {"tool_input": {"command": "git status"}},
        {"tool_input": None},
        {"tool_input": {"command": 42}},
        ["not", "a", "dict"],
        {},
    ):
        assert read_command(payload) == read_tool_input_field(payload, "command"), payload
    return "read_command(data) == read_tool_input_field(data, 'command') for every payload shape"


def test_read_cwd_normal_dict() -> str:
    assert read_cwd({"cwd": "C:/repo"}) == "C:/repo"
    return "normal dict -> its cwd string"


def test_read_cwd_missing_and_malformed() -> str:
    assert read_cwd({}) == "", "missing cwd -> ''"
    assert read_cwd({"cwd": None}) == "", "None cwd -> '' (the dev-env#1028 post-review crash shape)"
    assert read_cwd({"cwd": 42}) == "", "non-string (int) cwd -> ''"
    for bad in (["not", "a", "dict"], "just a string", 42, None):
        assert read_cwd(bad) == "", f"non-dict data {bad!r} -> ''"
    return "missing/None/non-string cwd, and non-dict data, all yield '' (no crash)"


def test_merge_marker_detected() -> str:
    assert output_has_merge_marker("✓ Squashed and merged pull request #380 (T)")
    assert output_has_merge_marker("✓ Merged pull request #1")
    assert output_has_merge_marker("✓ Rebased and merged pull request brownm09/dev-env#7")
    return "real merge markers (incl. cross-repo owner/repo#N) -> True"


def test_merge_marker_excludes_auto_failure_and_stray() -> str:
    assert not output_has_merge_marker("✓ Pull request #380 will be automatically merged")
    assert not output_has_merge_marker("X Pull request #380 is not mergeable")
    # A stray verb phrase WITHOUT "pull request #N" must not count — this is the
    # chained-output false positive the line-anchored regex closes (#380 review).
    assert not output_has_merge_marker("note: it was 'Squashed and merged' last time")
    assert not output_has_merge_marker("")
    return "queued --auto / failure / stray phrase / empty -> False"


def test_merge_pr_number_from_output() -> str:
    assert merge_pr_number_from_output("✓ Squashed and merged pull request #380 (T)") == 380
    assert merge_pr_number_from_output("✓ Rebased and merged pull request o/r#7") == 7
    assert merge_pr_number_from_output("no marker here") is None
    return "marker PR number extracted; None when absent"


# ---------------------------------------------------------------------------
# effective_merge_dir  (dev-env#446 / ADR-067)
# ---------------------------------------------------------------------------

def test_merge_dir_bare_merge_is_cwd() -> str:
    assert effective_merge_dir("gh pr merge --squash --delete-branch", "/session/cwd") == "/session/cwd"
    return "bare gh pr merge -> session cwd"


# A `cd` is followed only to a directory that exists (dev-env#1467), so these use real ones.
REPO_DIR = os.path.normpath(REPO_ROOT)
SCRIPTS = os.path.normpath(SCRIPTS_DIR)
SESSION = os.path.normpath(REPO_ROOT / "docs")


def test_merge_dir_cd_chain_redirects() -> str:
    out = effective_merge_dir(f"cd {Path(REPO_DIR).as_posix()} && gh pr merge --squash", SESSION)
    assert out == REPO_DIR, f"expected {REPO_DIR}, got {out!r}"
    return "cd <repo> && gh pr merge -> that repo, not session cwd"


def test_merge_dir_cd_chain_multi_segment() -> str:
    # The merge is usually the tail of a longer chain.
    out = effective_merge_dir(
        f"cd {Path(REPO_DIR).as_posix()} && git add . && gh pr merge --squash --delete-branch",
        SESSION,
    )
    assert out == REPO_DIR, f"got {out!r}"
    return "cd <repo> && ... && gh pr merge -> the repo dir"


def test_merge_dir_quoted_path() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        spaced = os.path.join(tmp, "dir with spaces")
        os.mkdir(spaced)
        out = effective_merge_dir(f'cd "{spaced}" && gh pr merge --squash', SESSION)
        assert out == os.path.normpath(spaced), f"got {out!r}"
    return "quoted cd path -> unquoted target dir"


def test_merge_dir_relative_resolved_against_cwd() -> str:
    out = effective_merge_dir("cd claude/scripts && gh pr merge --squash", REPO_DIR)
    # is_absolute_path (not os.path.isabs) so the "was the relative target
    # resolved to a rooted path?" check is itself version-agnostic: on 3.13
    # os.path.isabs("\\base\\sub\\repo") is False, which broke this assertion
    # independently of the effective_merge_dir fix (dev-env#732).
    assert is_absolute_path(out), f"relative target not resolved: {out!r}"
    assert out == SCRIPTS, f"got {out!r}"
    return "relative cd path -> normalized join under cwd"


def test_merge_dir_git_bash_drive_path() -> str:
    # dev-env#1467: `/c/Users` read as C:\c\Users on Windows Python.
    out = effective_merge_dir("cd /c/Users && gh pr merge 5", SESSION)
    if os.name != "nt":
        assert out == SESSION, f"got {out!r}"
        return "non-Windows: /c/Users doesn't exist -> cwd"
    assert out == os.path.normpath("C:/Users"), f"got {out!r}"
    return "cd /c/Users -> C:\\Users (Git Bash drive form translated)"


def test_merge_dir_home_expanded() -> str:
    out = effective_merge_dir("cd ~ && gh pr merge 5", SESSION)
    assert out == os.path.normpath(os.path.expanduser("~")), f"got {out!r}"
    return "cd ~ -> the home directory"


def test_merge_dir_text_that_mentions_cd_is_not_a_cd() -> str:
    # dev-env#1467: the old regex had no word boundary and no quote awareness.
    for cmd in ('git commit -m "run cd build; make" && gh pr merge 5',
                "echo abcd foo; gh pr merge 5",
                f"echo x; cat <<'EOF'\ncd {REPO_DIR}\nEOF\ngh pr merge 5"):
        out = effective_merge_dir(cmd, SESSION)
        assert out == SESSION, f"{cmd!r} -> {out!r}"
    return "a cd inside quotes, a heredoc, or a longer word -> cwd"


def test_resolve_merge_dir_unresolved_vs_fallback() -> str:
    # Gates get the sentinel; the post-merge hooks get None and skip, rather than acting on the
    # session's repo (review finding: post-pr-merge-project would move its board items).
    for cmd in ('cd "$REPO" && gh pr merge 5', "cd /no/such/dir && gh pr merge 5",
                "cd - && gh pr merge 5", f'cd "{REPO_DIR}" || cd "{SCRIPTS}"; gh pr merge 5'):
        assert resolve_merge_dir(cmd, SESSION) is UNRESOLVED_DIR, cmd
        assert effective_merge_dir(cmd, SESSION) is None, cmd
    # A later absolute cd replaces an unresolved one.
    assert resolve_merge_dir(f'cd "$X"; cd "{REPO_DIR}" && gh pr merge 5', SESSION) == REPO_DIR
    return "unfollowable cd -> UNRESOLVED_DIR for gates, None from effective_merge_dir"


def test_resolve_merge_dir_subshells_and_conditional_cds() -> str:
    # Review finding: a cd inside ( ... ) lasts until the subshell closes, and a cd that may not
    # run (an if condition or body, a loop body, after ||) can't be followed.
    r = Path(REPO_DIR).as_posix()
    assert resolve_merge_dir(f"(cd {r} && gh pr merge 5 --squash)", SESSION) == REPO_DIR
    assert resolve_merge_dir(f"cd {r} && (gh pr merge 5)", SESSION) == REPO_DIR
    assert resolve_merge_dir(f"(cd {r}); gh pr merge 5", SESSION) == SESSION
    assert resolve_merge_dir(f"(cd {r} && ls) && gh pr merge 5", SESSION) == SESSION
    assert resolve_merge_dir(f"((cd {r}) && gh pr merge 5)", SESSION) == SESSION
    assert resolve_merge_dir(f"if true; then echo; fi; cd {r} && gh pr merge 5", SESSION) == REPO_DIR
    assert resolve_merge_dir(f"for x in a; do echo; done; cd {r}; gh pr merge 5", SESSION) == REPO_DIR
    for cmd in (f"if cd {r}; then gh pr merge 5; fi", f"if true; then cd {r} && gh pr merge 5; fi",
                f"while true; do cd {r}; gh pr merge 5; break; done",
                f"for x in a; do cd {r}; done; gh pr merge 5", f"cd {r} || cd {SESSION}; gh pr merge 5"):
        assert resolve_merge_dir(cmd, SESSION) is UNRESOLVED_DIR, cmd
    # Re-review findings: a redirect after the subshell's `)` still closes it; `|| {`, `|| \`
    # and a `case` arm hide a cd that may not run; a cd after `&&` in a chain that ends before
    # the merge may not have run.
    assert resolve_merge_dir(f"(cd {r}) >/dev/null 2>&1; gh pr merge 5", SESSION) == SESSION
    assert resolve_merge_dir(f"cd {r} 2>/dev/null && git fetch; gh pr merge 5", SESSION) == REPO_DIR
    assert resolve_merge_dir(f"{{ cd {r}; }} && gh pr merge 5", SESSION) == REPO_DIR
    assert resolve_merge_dir(f"cd {r} && \\\n  gh pr merge 5", SESSION) == REPO_DIR
    for cmd in (f"false || {{ cd {r}; }}; gh pr merge 5", f"false || \\\n  cd {r}; gh pr merge 5",
                f"case $x in a) cd {r};; esac; gh pr merge 5", f"test -d x && cd {r}; gh pr merge 5",
                f"(cd {r}) | cat; gh pr merge 5"):
        assert resolve_merge_dir(cmd, SESSION) is UNRESOLVED_DIR, cmd
    return "subshell cds scoped to their subshell; conditional cds -> UNRESOLVED_DIR"


def test_resolve_merge_dir_background_ampersand() -> str:
    # dev-env#1474: a single `&` ends a statement, so a cd after it runs in this shell and a cd
    # before it runs in the background, where it changes no directory the merge sees.
    r = Path(REPO_DIR).as_posix()
    assert resolve_merge_dir(f"sleep 1 & cd {r}; gh pr merge 5", SESSION) == REPO_DIR
    assert resolve_merge_dir(f"sleep 1 & cd {r} && gh pr merge 5", SESSION) == REPO_DIR
    assert resolve_merge_dir(f"cd {r} & gh pr merge 5", SESSION) == SESSION
    # A `&` backgrounds the `&&` chain before it, unless it sits in a `{ ... }` group (review
    # finding: restoring the chain's start directory read the session repo there), so a cd
    # earlier in the chain is unresolved. A cd before a `;` isn't in the chain.
    for cmd in (f"cd {r} && sleep 1 & gh pr merge 5", f"cd {r} && {{ sleep 1 & }} && gh pr merge 5"):
        assert resolve_merge_dir(cmd, SESSION) is UNRESOLVED_DIR, cmd
    assert resolve_merge_dir(f"cd {r}; sleep 1 & gh pr merge 5", SESSION) == REPO_DIR
    assert resolve_merge_dir(f"cd {r} && (sleep 1 &) && gh pr merge 5", SESSION) == REPO_DIR
    # A redirection's `&` is not a statement end.
    assert resolve_merge_dir(f"cd {r} 2>&1 && gh pr merge 5", SESSION) == REPO_DIR
    assert resolve_merge_dir(f"cd {r} &>/dev/null && gh pr merge 5", SESSION) == REPO_DIR
    # The merge after a background `&` is itself a merge, for every gate.
    assert is_pr_merge_command("sleep 1 & gh pr merge 5")
    assert is_rest_merge_command("sleep 1 & gh api -X PUT repos/o/r/pulls/6/merge", any_number=True)
    # A GET before a background `&` doesn't borrow the next statement's `-X PUT`.
    out = rest_merge_endpoints("gh api repos/o/r/pulls/5/merge & gh api -X PUT repos/o/r/pulls/6/merge")
    assert out == ["repos/o/r/pulls/6/merge"], out
    return "background & ends a statement: cd after it followed, cd before it ignored"


# ---------------------------------------------------------------------------
# is_absolute_path  (dev-env#732 — the ntpath.isabs Python 3.13 regression)
# ---------------------------------------------------------------------------

def test_is_absolute_path_forward_slash_rooted() -> str:
    # The 3.13-sensitive case: a driveless, forward-slash-rooted path. `startswith`
    # carries it True independent of os.path.isabs, which returns False on 3.13
    # (True on <=3.12) for exactly this shape.
    assert is_absolute_path("/Git/dev-env") is True
    assert is_absolute_path("/Git/dir with spaces") is True
    return "forward-slash-rooted driveless path -> absolute"


def test_is_absolute_path_backslash_rooted() -> str:
    assert is_absolute_path("\\Git\\dev-env") is True
    assert is_absolute_path("\\\\server\\share") is True  # UNC
    return "backslash-rooted / UNC path -> absolute"


def test_is_absolute_path_drive_absolute() -> str:
    # Drive-absolute paths are unaffected by the 3.13 change; os.path.isabs
    # keeps them absolute on every version.
    assert is_absolute_path("C:/Git/dev-env") is True
    assert is_absolute_path("C:\\Git\\dev-env") is True
    return "drive-absolute path -> absolute"


def test_is_absolute_path_relative_and_empty() -> str:
    assert is_absolute_path("sub/repo") is False
    assert is_absolute_path("repo") is False
    assert is_absolute_path("") is False  # total: no exception on empty
    return "relative / empty path -> not absolute"


def test_is_absolute_path_simulates_py313_isabs() -> str:
    # Directly simulate Python 3.13 on this 3.12 interpreter: force os.path.isabs
    # to always return False (as 3.13 does for driveless-rooted paths) and prove
    # the leading-separator short-circuit still classifies rooted targets absolute
    # — i.e. the fix does NOT depend on the interpreter's isabs semantics. On bare
    # 3.12 the startswith and isabs branches are indistinguishable for "/x", so
    # this patch is the only way to pin the 3.13 behaviour locally. is_absolute_path
    # resolves os.path.isabs on the shared os.path module at call time, so patching
    # it here reaches _hookio's own lookup.
    import os as _os
    real_isabs = _os.path.isabs
    _os.path.isabs = lambda _p: False
    try:
        assert is_absolute_path("/Git/dev-env") is True
        assert is_absolute_path("\\Git\\dev-env") is True
        # A genuinely relative path is still False when isabs is neutralised.
        assert is_absolute_path("sub/repo") is False
    finally:
        _os.path.isabs = real_isabs
    assert _os.path.isabs("C:/x") is True, "os.path.isabs not restored"
    return "leading-separator short-circuit is independent of os.path.isabs (3.13 sim)"


def test_merge_dir_semicolon_chain() -> str:
    out = effective_merge_dir(f"cd {Path(REPO_DIR).as_posix()} ; gh pr merge --squash", SESSION)
    assert out == REPO_DIR, f"got {out!r}"
    return "cd <repo> ; gh pr merge -> that repo (semicolon chain)"


def test_merge_dir_cd_after_merge_ignored() -> str:
    # A cd appearing only AFTER the merge does not govern it -> fall back to cwd.
    out = effective_merge_dir(f"gh pr merge --squash && cd {Path(REPO_DIR).as_posix()}", SESSION)
    assert out == SESSION, f"cd after merge must not redirect: {out!r}"
    return "cd after the merge -> cwd (merge region excludes it)"


# ---------------------------------------------------------------------------
# scan_top_level  (dev-env#499, ADR-050 Amendment 5)
#
# The generic engine originally written for pr-merge-reminder.py, now the
# shared home for both pr-merge-reminder.py's and post-tool-use.py's command
# detection. Callers anchor check_fn via .match() on the lstripped token; the
# engine's job is only to make sure a top-level `;`/`\n`/`&&`/`||` split never
# happens INSIDE quoted/subshell/heredoc content in a way that would carve out
# a token whose start happens to look like a real invocation.
# ---------------------------------------------------------------------------


def _starts_with(*prefixes: str):
    return lambda token: token.lstrip().startswith(prefixes)


def test_scan_top_level_matches_bare_statement() -> str:
    assert scan_top_level("gh pr create --fill", _starts_with("gh pr create"))
    return "bare statement -> check_fn sees it"


def test_scan_top_level_no_match_returns_false() -> str:
    assert not scan_top_level("echo hello world", _starts_with("gh pr create"))
    return "no matching statement anywhere -> False"


def test_scan_top_level_does_not_split_inside_double_quotes() -> str:
    # Without quote-tracking, the && inside the quoted string would wrongly
    # split into a second token starting with "gh pr merge" -- exactly the
    # dev-env#499 false-positive class. Quote-tracking keeps this one unsplit
    # token, which starts with "git", not "gh pr create"/"gh pr merge".
    cmd = 'git commit -m "gh pr create --fill && gh pr merge --auto"'
    assert not scan_top_level(cmd, _starts_with("gh pr create", "gh pr merge"))
    return "&& inside double quotes is not a statement separator (dev-env#499)"


def test_scan_top_level_does_not_split_inside_single_quotes() -> str:
    cmd = "git commit -m 'gh pr create --fill && gh pr merge --auto'"
    assert not scan_top_level(cmd, _starts_with("gh pr create", "gh pr merge"))
    return "&& inside single quotes is not a statement separator"


def test_scan_top_level_does_not_split_inside_subshell() -> str:
    cmd = "echo $(gh pr create --fill && gh pr merge --auto)"
    assert not scan_top_level(cmd, _starts_with("gh pr create", "gh pr merge"))
    return "&& inside $() subshell is not a statement separator"


def test_scan_top_level_skips_heredoc_body() -> str:
    # The heredoc body is data (e.g. a commit message), not commands -- its
    # internal newline must not be treated as a statement separator, and its
    # content must never reach check_fn as its own token.
    cmd = "git commit -F - <<'EOF'\ngh pr create --fill\nEOF"
    assert not scan_top_level(cmd, _starts_with("gh pr create"))
    return "heredoc body lines are not scanned as top-level statements (dev-env#499)"


def test_scan_top_level_splits_on_and_and() -> str:
    assert scan_top_level("cd /a && gh pr create --fill", _starts_with("gh pr create"))
    return "&& outside quotes splits into independently-checked statements"


def test_scan_top_level_splits_on_semicolon() -> str:
    assert scan_top_level("cd /a ; gh pr create --fill", _starts_with("gh pr create"))
    return "; splits into independently-checked statements"


def test_scan_top_level_splits_on_or_or() -> str:
    assert scan_top_level("false || gh pr create --fill", _starts_with("gh pr create"))
    return "|| splits into independently-checked statements"


def test_scan_top_level_splits_on_newline() -> str:
    assert scan_top_level("echo hi\ngh pr create --fill", _starts_with("gh pr create"))
    return "newline splits into independently-checked statements"


# ---------------------------------------------------------------------------
# split_top_level  (dev-env#511, ADR-050 Amendment 7)
#
# scan_top_level (above) is now a thin `any(check_fn(seg) for seg in
# split_top_level(command))` wrapper over this segment-yielding engine --
# every scan_top_level test above already re-runs against split_top_level's
# implementation, so these tests focus on what only split_top_level exposes:
# the actual segment list (needed by pre-tool-use-canonical-mutate-guard.py's
# per-segment cd-scope / -C-redirect-skip / verb classification) and the
# opt-in split_pipe behavior scan_top_level never uses.
# ---------------------------------------------------------------------------


def test_split_top_level_no_separators_returns_whole_command() -> str:
    assert split_top_level("git status") == ["git status"]
    return "no separators -> single-element list of the whole command"


def test_split_top_level_splits_and_preserves_order() -> str:
    out = split_top_level("git status && git checkout -b foo ; git log")
    assert [s.strip() for s in out] == ["git status", "git checkout -b foo", "git log"], out
    return "&&/; split into segments, in original order"


def test_split_top_level_segments_are_unstripped() -> str:
    out = split_top_level("git status && git log")
    assert out == ["git status ", " git log"], out
    return "segments are returned unstripped (leading/trailing whitespace preserved)"


def test_split_top_level_no_split_inside_double_quotes() -> str:
    # The dev-env#511 false-positive: without quote-tracking, a naive splitter
    # carves "git checkout -b evil" out as its own segment from inside this
    # grep pattern, misclassifying a harmless git log as a checkout.
    cmd = 'git log --grep="foo && git checkout -b evil"'
    assert split_top_level(cmd) == [cmd]
    return "&& inside double quotes stays inside one segment (dev-env#511)"


def test_split_top_level_no_split_inside_single_quotes() -> str:
    cmd = "git log --grep='foo && git checkout -b evil'"
    assert split_top_level(cmd) == [cmd]
    return "&& inside single quotes stays inside one segment"


def test_split_top_level_pipe_not_split_by_default() -> str:
    # split_pipe defaults to False so scan_top_level's existing two callers
    # (pr-merge-reminder.py, post-tool-use.py, neither pipe-aware) see zero
    # behavior change from this function's introduction.
    cmd = "echo hi | git checkout -b foo"
    assert split_top_level(cmd) == [cmd]
    return "lone | is not a split point when split_pipe=False (default)"


def test_split_top_level_pipe_split_when_enabled() -> str:
    out = split_top_level("echo hi | git checkout -b foo", split_pipe=True)
    assert [s.strip() for s in out] == ["echo hi", "git checkout -b foo"], out
    return "lone | splits into segments when split_pipe=True (canonical-mutate-guard's need)"


def test_split_top_level_double_pipe_stays_one_operator_even_with_split_pipe() -> str:
    # || must stay the single or-operator, not two lone-pipe splits, even
    # when split_pipe=True enables lone-| splitting.
    out = split_top_level("false || git checkout -b foo", split_pipe=True)
    assert [s.strip() for s in out] == ["false", "git checkout -b foo"], out
    return "|| is not double-counted as two pipe-splits when split_pipe=True"


def test_split_top_level_pipe_inside_quotes_not_split_even_when_enabled() -> str:
    cmd = 'git log --grep="foo | git checkout -b evil"'
    assert split_top_level(cmd, split_pipe=True) == [cmd]
    return "quote-tracking applies to | too -- not split inside quotes even with split_pipe=True"


def test_split_top_level_bare_heredoc_body_not_its_own_segment() -> str:
    # A body line that itself STARTS with a mutating-looking verb must not
    # become its own segment -- the bare-heredoc analogue of dev-env#481
    # (which only covered a heredoc fed through a $(cat <<...) command sub).
    cmd = "git status <<EOF\ngit commit --amend\nEOF"
    assert split_top_level(cmd) == [cmd]
    return "bare (non-command-sub) heredoc body stays inside one segment"


def test_split_top_level_background_ampersand() -> str:
    # dev-env#1474: a single `&` runs what precedes it in the background and starts a new
    # statement; the `&` of a redirection (`2>&1`, `&>x`, `>&2`, `<&3`, `|&`) or an escaped `\&`
    # doesn't.
    out = split_top_level("sleep 1 & gh pr merge 5")
    assert [s.strip() for s in out] == ["sleep 1", "gh pr merge 5"], out
    for cmd in ("cmd 2>&1", "cmd &>/dev/null", "cmd >&2", "cmd <&3", "cmd |& tee x", "echo a\\&b",
                'echo "a & b"', "echo $(a & b)"):
        assert split_top_level(cmd) == [cmd], (cmd, split_top_level(cmd))
    return "lone & splits; redirection, escaped, quoted and $() & don't"


def test_split_top_level_command_sub_heredoc_not_its_own_segment() -> str:
    cmd = (
        "gh issue create --body \"$(cat <<'EOF'\n"
        "git commit example\n"
        "EOF\n"
        ")\""
    )
    assert split_top_level(cmd) == [cmd]
    return "$(cat <<'MARKER'...) span stays inside one segment (dev-env#481, generalized)"


def test_split_top_level_real_command_after_heredoc_still_split() -> str:
    cmd = (
        "gh issue create --body \"$(cat <<'EOF'\n"
        "git commit example\n"
        "EOF\n"
        ")\" && git checkout -b evil"
    )
    out = split_top_level(cmd)
    assert len(out) == 2 and out[1].strip() == "git checkout -b evil", out
    return "a real segment chained after a heredoc-containing segment still splits out"


def test_split_top_level_unterminated_quote_drops_trailing_segment() -> str:
    # Mirrors scan_top_level's pre-existing fail-permissive contract: an
    # unterminated quote/subshell/heredoc means the trailing segment is
    # dropped rather than returned (matches the original `if stack ==
    # ["top"]: ...` guard this function was extracted from).
    out = split_top_level('git status && git commit -m "unterminated')
    assert out == ["git status "], out
    return "unterminated trailing quote drops that segment (matches scan_top_level's prior contract)"


# ---------------------------------------------------------------------------
# PowerShell here-string + brace-group support  (dev-env#620, ADR-071
# Amendment 4)
#
# PowerShell 5.1 has no && / || (confirmed parser errors in this environment),
# so its documented "run B only if A succeeds" idiom is `A; if ($?) { B }` --
# and split_top_level had no concept of an unquoted `{` as a statement
# boundary, so every check_fn's segment-start-anchored `.match()` never saw
# `B`. Separately, a PowerShell here-string (@'...'@ / @"..."@) is the
# functional equivalent of a bash heredoc but uses a different opener/closer;
# without recognizing it, the naive POSIX single/double-quote tracking can
# close prematurely at a stray quote character embedded in the body, leaving
# the parser desynchronized for the remainder of the command.
# ---------------------------------------------------------------------------


def test_scan_top_level_detects_powershell_conditional_brace_idiom() -> str:
    # Before the { fix: split_top_level never made a new segment at `{`, so
    # this whole tail was one segment starting with "if", never "gh pr merge"
    # -- the PowerShell tool's own documented conditional-chain idiom silently
    # evaded every check_fn anchored via .match() on a segment's start.
    cmd = "git add -A; if ($?) { gh pr merge --squash }"
    assert scan_top_level(cmd, _starts_with("gh pr merge"))
    return "PowerShell 'A; if ($?) { B }' idiom: B is now its own detectable segment"


def test_scan_top_level_detects_bash_brace_group_idiom() -> str:
    # The identical gap already existed for bash's own brace-group syntax.
    cmd = "{ git checkout main; }"
    assert scan_top_level(cmd, _starts_with("git checkout"))
    return "bash brace-group '{ cmd; }' idiom: cmd is now its own detectable segment (bonus fix)"


def test_split_top_level_brace_inside_quotes_not_split() -> str:
    # An unquoted { is a split trigger; one inside a quoted string (e.g. a
    # commit message with a literal brace) must stay protected, exactly like
    # every other separator this engine already respects quote state for.
    cmd = 'git commit -m "release {beta}" && git push'
    out = split_top_level(cmd)
    assert len(out) == 2, out
    assert out[0] == 'git commit -m "release {beta}" ', out
    assert out[1].strip() == "git push", out
    return "{ inside a quoted string is not a split trigger -- only an unquoted { is"


def test_split_top_level_brace_splits_even_with_split_pipe_enabled() -> str:
    # pre-tool-use-canonical-mutate-guard.py runs with split_pipe=True -- the
    # new { handling must not be accidentally scoped out under that mode.
    cmd = "git add -A; if ($?) { git checkout main }"
    out = split_top_level(cmd, split_pipe=True)
    assert any(s.lstrip().startswith("git checkout") for s in out), out
    return "{ splitting still applies when split_pipe=True (canonical-mutate-guard's mode)"


def test_scan_top_level_herestring_with_embedded_quote_no_longer_hides_real_command() -> str:
    # The load-bearing regression. A SYNTACTICALLY VALID PowerShell here-string
    # (opener immediately followed by a line break, per real PowerShell
    # grammar -- dev-env#762 review: an earlier fixture used an invalid
    # same-line body and was rewritten to this valid multi-line form).
    # WITHOUT here-string awareness, the naive POSIX single-quote tracking
    # closes prematurely at the stray apostrophe in "don't" (rather than the
    # real line-start '@ closer), toggles back into "single" state at the
    # closer's own leading ', and then never finds another ' to close it --
    # the entire rest of the command, including the real "gh pr merge"
    # invocation, was silently DROPPED as an "unterminated quote" tail
    # (split_top_level's existing fail-permissive contract) before this fix.
    # Traced by hand against the pre-fix parser: it returns exactly one
    # segment, "@'\ndon't merge yet", with "gh pr merge --squash" gone.
    cmd = "@'\ndon't merge yet\n'@\ngh pr merge --squash"
    assert scan_top_level(cmd, _starts_with("gh pr merge"))
    return "PowerShell here-string body with an embedded apostrophe no longer hides a real command after it"


def test_split_top_level_herestring_literal_embedded_quote_segments_correctly() -> str:
    cmd = "@'\ndon't merge yet\n'@\ngh pr merge --squash"
    out = split_top_level(cmd)
    assert len(out) == 2, out
    assert out[0] == "@'\ndon't merge yet\n'@", out
    assert out[1] == "gh pr merge --squash", out
    return "literal here-string (incl. embedded apostrophe) is one segment; real command after is separate"


def test_scan_top_level_herestring_expandable_with_embedded_quote_no_longer_hides_real_command() -> str:
    # Same regression, expandable (@"..."@) form, also syntactically valid
    # (opener immediately followed by a line break): one embedded " prematurely
    # closes the naive double-quote tracking, then a second " (the real
    # closer's own leading quote) reopens it with nothing left to close --
    # dropping "gh pr merge --squash" the same way.
    cmd = '@"\nsay "hi now\n"@\ngh pr merge --squash'
    assert scan_top_level(cmd, _starts_with("gh pr merge"))
    return "PowerShell expandable here-string body with an embedded double-quote no longer hides a real command after it"


def test_split_top_level_herestring_expandable_embedded_quote_segments_correctly() -> str:
    cmd = '@"\nsay "hi now\n"@\ngh pr merge --squash'
    out = split_top_level(cmd)
    assert len(out) == 2, out
    assert out[0] == '@"\nsay "hi now\n"@', out
    assert out[1] == "gh pr merge --squash", out
    return "expandable here-string (incl. embedded double-quote) is one segment; real command after is separate"


def test_split_top_level_herestring_no_closer_runs_to_end() -> str:
    # Mirrors _find_heredoc_end's own fallback: no closer anywhere -> the
    # entire rest of the string is consumed as one (safely opaque) segment
    # rather than raising or leaving the parser in a dropped-trailing-segment
    # state (that state is specific to an unterminated QUOTE, not a heredoc/
    # here-string, neither of which touch `stack` at all). The opener must
    # still be a syntactically valid one (immediately followed by a line
    # break) for _is_herestring_opener to recognize it at all.
    cmd = "@'\nno closer anywhere\ngh pr merge --squash"
    out = split_top_level(cmd)
    assert out == [cmd], out
    return "here-string with no closer found -> runs to end of string (matches heredoc's fallback)"


def test_split_top_level_herestring_same_line_body_not_recognized_as_opener() -> str:
    # dev-env#762 review regression proof: a bare "@'"/'@"' NOT followed by a
    # line break (real PowerShell requires the opener to be the last thing on
    # its line) must NOT be treated as a here-string opener -- otherwise
    # ordinary bash text containing "@'"/'@"' anywhere (e.g. a stray
    # `user@'host'`-shaped token) would swallow a real trailing separator and
    # command. Both confirmed live regressions before this fix.
    cmd1 = "echo a@'b' ; git checkout -b evil"
    out1 = split_top_level(cmd1)
    assert any(s.lstrip().startswith("git checkout") for s in out1), out1

    cmd2 = 'echo x@"y" && git reset --hard HEAD'
    out2 = split_top_level(cmd2)
    assert any(s.lstrip().startswith("git reset") for s in out2), out2
    return "a same-line '@'/'@\"' (not a real here-string opener) no longer swallows a real trailing command"


# ---------------------------------------------------------------------------
# mask_quoted_spans  (dev-env#626, ADR-050 Amendment 15)
#
# The _REPO_FLAG_RE family's (?<!\S) lookbehind (Amendment 14) stops a
# mid-word match but not a legitimately space-separated "-R other/repo"
# substring sitting inside a quoted --subject/--body value. mask_quoted_spans
# blinds single/double-quoted spans, $() subshells, and heredoc bodies before
# such a regex ever runs.
# ---------------------------------------------------------------------------

def test_mask_quoted_spans_no_quotes_unchanged() -> str:
    cmd = "gh pr merge 42 --repo brownm09/dev-env --squash"
    assert mask_quoted_spans(cmd) == cmd
    return "no quotes/subshells/heredocs anywhere -> unchanged"


def test_mask_quoted_spans_double_quoted_span_masked() -> str:
    # The exact dev-env#626 repro shape.
    cmd = 'gh pr merge 42 --subject "see -R other/repo for context"'
    masked = mask_quoted_spans(cmd)
    assert masked == "gh pr merge 42 --subject " + "#" * len('"see -R other/repo for context"'), masked
    assert "-R" not in masked
    return "double-quoted --subject value (incl. the quote chars) fully masked (dev-env#626 repro)"


def test_mask_quoted_spans_single_quoted_span_masked() -> str:
    cmd = "gh pr merge 42 --subject 'see -R other/repo for context'"
    masked = mask_quoted_spans(cmd)
    assert "-R" not in masked
    assert masked.count("#") == len("'see -R other/repo for context'")
    return "single-quoted value fully masked"


def test_mask_quoted_spans_escaped_quote_does_not_end_span_early() -> str:
    cmd = 'echo "a \\"b\\" -R x/y" && echo done'
    masked = mask_quoted_spans(cmd)
    before, after = masked.split("&&")
    assert "-R" not in before, masked
    assert after == " echo done", masked
    return "an escaped quote inside double quotes does not end the span early"


def test_mask_quoted_spans_subshell_masked() -> str:
    cmd = "echo $(echo -R x/y) && echo done"
    masked = mask_quoted_spans(cmd)
    before, after = masked.split("&&")
    assert "-R" not in before, masked
    assert after == " echo done", masked
    return "$() subshell content masked"


def test_mask_quoted_spans_nested_subshell_inside_double_quotes_is_one_span() -> str:
    # A $() nested inside "..." must close as ONE contiguous opaque span --
    # the inner subshell could itself contain a quote that would otherwise
    # end the outer double-quote early (the reason split_top_level tracks
    # nested state at all, per its own docstring).
    cmd = 'echo "a $(echo -R x/y) c" && echo done'
    masked = mask_quoted_spans(cmd)
    assert masked == "echo " + "#" * len('"a $(echo -R x/y) c"') + " && echo done", masked
    return "nested $() inside double quotes closes as one contiguous opaque span"


def test_mask_quoted_spans_bare_heredoc_body_masked() -> str:
    cmd = "git status <<EOF\nsome -R x/y body\nEOF\necho after"
    masked = mask_quoted_spans(cmd)
    assert "-R" not in masked
    assert masked.endswith("\necho after"), masked
    return "bare heredoc body masked; trailing real command after it survives"


def test_mask_quoted_spans_command_sub_heredoc_masked() -> str:
    cmd = "echo \"$(cat <<'EOF'\n-R x/y\nEOF\n)\" && echo done"
    masked = mask_quoted_spans(cmd)
    assert "-R" not in masked
    assert masked.endswith(" && echo done"), masked
    return "$(cat <<'EOF' ...) heredoc-in-subshell-in-quotes masked as one span"


def test_mask_quoted_spans_herestring_literal_masked() -> str:
    # PowerShell literal here-string (@'...'@) -- the heredoc-equivalent
    # opacity rule, dev-env#620 / ADR-071 Amendment 4. The body deliberately
    # embeds a stray apostrophe ("don't") -- dev-env#762 review: a body with
    # NO embedded quote masks identically under the naive pre-fix parser (it
    # closes "by luck" at the real closer's own leading quote), so it never
    # actually exercised _find_herestring_end's masking path. With the stray
    # apostrophe, the pre-fix parser desyncs (closes early, reopens at the
    # closer, then runs unterminated to end-of-string) and FAILS both
    # assertions below: "-R" survives unmasked (it falls in the gap between
    # the two mis-toggled spans) and "echo after" gets swallowed into the
    # trailing unterminated span instead of surviving. Verified by hand.
    cmd = "echo before && @'\nsome don't merge -R x/y body\n'@\necho after"
    masked = mask_quoted_spans(cmd)
    assert "-R" not in masked, masked
    assert masked.endswith("\necho after"), masked
    return "PowerShell literal here-string body (incl. embedded apostrophe) masked; trailing real command after it survives"


def test_mask_quoted_spans_herestring_expandable_masked() -> str:
    # Same discriminating-fixture rationale as the literal-form test above,
    # with a stray embedded double-quote instead of an apostrophe.
    cmd = 'echo before && @"\nsay "hi -R x/y body\n"@\necho after'
    masked = mask_quoted_spans(cmd)
    assert "-R" not in masked, masked
    assert masked.endswith("\necho after"), masked
    return "PowerShell expandable here-string body (incl. embedded double-quote) masked; trailing real command after it survives"


def test_mask_quoted_spans_preserves_newlines() -> str:
    cmd = 'echo "line1\nline2 -R x/y\nline3"'
    masked = mask_quoted_spans(cmd)
    assert masked.count("\n") == cmd.count("\n"), masked
    assert "-R" not in masked
    return "newlines survive unmasked inside a masked multi-line double-quoted span"


def test_mask_quoted_spans_unterminated_double_quote_masks_tail() -> str:
    cmd = 'git commit -m "unterminated -R x/y'
    masked = mask_quoted_spans(cmd)
    assert "-R" not in masked
    assert masked.startswith("git commit -m "), masked
    return "unterminated double quote masks the rest of the string (fail-permissive, no crash)"


def test_mask_quoted_spans_unterminated_subshell_masks_tail() -> str:
    cmd = "echo $(echo -R x/y"
    masked = mask_quoted_spans(cmd)
    assert "-R" not in masked
    assert masked.startswith("echo "), masked
    return "unterminated $() subshell masks the rest of the string (fail-permissive, no crash)"


def test_mask_quoted_spans_real_flag_survives_alongside_quoted_decoy() -> str:
    cmd = 'gh pr merge 42 --repo brownm09/dev-env --subject "see -R other/repo for context"'
    masked = mask_quoted_spans(cmd)
    assert "--repo brownm09/dev-env" in masked, masked
    assert "-R" not in masked
    return "a real, unquoted --repo flag survives byte-for-byte alongside a masked quoted decoy"


# ---------------------------------------------------------------------------
# mask_quoted_spans / split_top_level cross-consistency  (dev-env#626, ADR-050
# Amendment 15)
#
# mask_quoted_spans is an independent state machine, not a refactor of
# split_top_level's internals (see _hookio.py's module comment for why), so
# nothing statically guarantees the two never drift apart on what counts as
# "inside a quote/subshell/heredoc." This is the enforced, not prose, guard
# against that drift -- ADR-050 Amendment 11's own precedent: a written "keep
# these in sync" reminder is exactly as missable as the bug it guards
# against; the durable form is a running test.
#
# Each fixture places a decoy "&&" INSIDE an opaque span, followed by a real
# top-level "&&" outside it. split_top_level must produce exactly 2 segments
# (the decoy did not split); mask_quoted_spans must mask the decoy (so it no
# longer reads as literal "&&") while leaving the later, real "&&" untouched
# -- tying both functions' opacity judgments to the same fixture string.
# ---------------------------------------------------------------------------

_CONSISTENCY_FIXTURES = [
    'git commit -m "a && b" && git push',
    "git commit -m 'a && b' && git push",
    'echo "$(echo a && b)" && git push',
    "git status <<EOF\na && b\nEOF\ngit push && echo done",
    # PowerShell here-string (dev-env#620, ADR-071 Amendment 4): a decoy &&
    # inside the here-string body, followed by a real && outside it. Opener
    # immediately followed by a line break -- the syntactically valid form.
    "@'\na && b\n'@ && git push",
]


def test_mask_quoted_spans_agrees_with_split_top_level() -> str:
    for cmd in _CONSISTENCY_FIXTURES:
        segments = split_top_level(cmd)
        assert len(segments) == 2, (cmd, segments)
        masked = mask_quoted_spans(cmd)
        real_and_idx = cmd.rindex("&&")
        assert "&&" not in masked[:real_and_idx], (cmd, masked)
        assert masked[real_and_idx:real_and_idx + 2] == "&&", (cmd, masked)
    return (
        f"{len(_CONSISTENCY_FIXTURES)} fixtures: a decoy && inside an opaque span "
        "agrees between split_top_level (does not split there) and "
        "mask_quoted_spans (masks it), while the real && after it still "
        "splits / stays unmasked in both"
    )


# ---------------------------------------------------------------------------
# mask_prose_flag_values  (dev-env#634, ADR-050 Amendment 17)
#
# The PR-URL-regex analog of mask_quoted_spans's own fix: a --subject/--body
# value can hide a URL-shaped decoy the same way it could hide a --repo/-R
# decoy (dev-env#626) -- but mask_quoted_spans itself can't be reused
# unmodified, since a bare quoted positional URL argument is a legitimate,
# already-tested shape (post-pr-merge-project.py's test_repo_from_cross_repo_url)
# that blanket-masking every quoted span would blind along with the decoy.
# mask_prose_flag_values instead masks only the value immediately following a
# --subject/-t/--body/-b flag.
# ---------------------------------------------------------------------------

def test_mask_prose_flag_values_no_prose_flags_unchanged() -> str:
    cmd = 'gh pr merge "https://github.com/brownm09/dev-env/pull/554" --squash'
    assert mask_prose_flag_values(cmd) == cmd
    return "no --subject/--body/-t/-b anywhere -> unchanged"


def test_mask_prose_flag_values_double_quoted_subject_masked() -> str:
    # The dev-env#634 repro shape: a URL-shaped decoy inside --subject prose.
    cmd = 'gh pr merge 42 --subject "see https://github.com/other/repo/pull/1 for context"'
    masked = mask_prose_flag_values(cmd)
    assert masked == "gh pr merge 42 --subject " + "#" * len(
        '"see https://github.com/other/repo/pull/1 for context"'
    ), masked
    assert "github.com" not in masked
    return "URL-shaped decoy inside a double-quoted --subject value fully masked (dev-env#634)"


def test_mask_prose_flag_values_single_quoted_body_masked() -> str:
    cmd = "gh pr merge 42 --body 'see https://github.com/other/repo/pull/1 for context'"
    masked = mask_prose_flag_values(cmd)
    assert "github.com" not in masked
    assert masked.count("#") == len("'see https://github.com/other/repo/pull/1 for context'")
    return "single-quoted --body value fully masked"


def test_mask_prose_flag_values_short_flag_forms_masked() -> str:
    cmd_t = 'gh pr merge 42 -t "see https://github.com/other/repo/pull/1 for context"'
    cmd_b = 'gh pr merge 42 -b "see https://github.com/other/repo/pull/1 for context"'
    assert "github.com" not in mask_prose_flag_values(cmd_t)
    assert "github.com" not in mask_prose_flag_values(cmd_b)
    return "short flag forms -t/-b masked identically to --subject/--body"


def test_mask_prose_flag_values_equals_form_masked() -> str:
    cmd = 'gh pr merge 42 --subject="see https://github.com/other/repo/pull/1 for context"'
    assert "github.com" not in mask_prose_flag_values(cmd)
    return "--subject=<quoted value> (equals form) masked"


def test_mask_prose_flag_values_unquoted_value_also_masked() -> str:
    # Review finding: an unquoted single-token value can ITSELF be the decoy
    # -- no surrounding prose needed to hide in (e.g. --body <bare-decoy-url>
    # with no quotes at all). Masked the same way a quoted value is.
    cmd = "gh pr merge 42 --subject urgent-fix --squash"
    masked = mask_prose_flag_values(cmd)
    assert masked == "gh pr merge 42 --subject " + "#" * len("urgent-fix") + " --squash", masked
    return "unquoted single-token --subject value masked too (not just quoted-with-prose decoys)"


def test_mask_prose_flag_values_unquoted_url_decoy_masked() -> str:
    # The concrete repro this fix closes: an unquoted --body value that IS a
    # decoy URL, with no quotes and no surrounding prose at all.
    cmd = "gh pr merge 380 --body https://github.com/other/repo/pull/1 --squash"
    masked = mask_prose_flag_values(cmd)
    assert "other/repo" not in masked, masked
    assert masked.startswith("gh pr merge 380 --body ") and masked.endswith(" --squash"), masked
    return "unquoted --body value that is itself a URL-shaped decoy is masked"


def test_mask_prose_flag_values_unquoted_value_at_end_of_string_masked() -> str:
    # No trailing whitespace after the unquoted value -- masking must stop at
    # the string's end without running past it or raising.
    cmd = "gh pr merge 380 --body urgent-fix"
    masked = mask_prose_flag_values(cmd)
    assert masked == "gh pr merge 380 --body " + "#" * len("urgent-fix"), masked
    return "unquoted value at end of string masked cleanly to end of string"


def test_mask_prose_flag_values_bare_quoted_url_argument_not_masked() -> str:
    # The critical negative case: a bare quoted PR-URL positional argument
    # (never preceded by --subject/--body/-t/-b) is NOT a prose-flag value,
    # so it must survive byte-for-byte -- this is what keeps
    # test_repo_from_cross_repo_url passing after this fix.
    cmd = 'gh pr merge "https://github.com/brownm09/dev-env/pull/554" --squash --delete-branch'
    assert mask_prose_flag_values(cmd) == cmd
    return "bare quoted positional PR-URL argument untouched (not a prose-flag value)"


def test_mask_prose_flag_values_real_url_survives_alongside_masked_decoy() -> str:
    cmd = (
        'gh pr merge 42 --subject "see https://github.com/other/repo/pull/1 for context" '
        "https://github.com/brownm09/dev-env/pull/42 --squash"
    )
    masked = mask_prose_flag_values(cmd)
    assert "other/repo/pull/1" not in masked, masked
    assert "https://github.com/brownm09/dev-env/pull/42" in masked, masked
    return "decoy URL inside --subject masked while the real, later URL survives byte-for-byte"


def test_mask_prose_flag_values_subshell_body_masked() -> str:
    # A --body value built via $(cat <<'EOF' ... EOF) is a real, precedented
    # shape in this hook family (stop-tile-enumeration-gate.py's own
    # session_resolved_issue_numbers docstring) -- reusing _opaque_spans means
    # this is masked as the single opaque span it already is, with no extra
    # logic in mask_prose_flag_values itself.
    cmd = "gh pr merge 42 --body \"$(cat <<'EOF'\nsee https://github.com/other/repo/pull/1\nEOF\n)\" --squash"
    masked = mask_prose_flag_values(cmd)
    assert "other/repo/pull/1" not in masked, masked
    assert masked.endswith(' --squash'), masked
    return "$(cat <<'EOF' ...) --body value masked as one opaque span"


def test_mask_prose_flag_values_mid_word_flag_not_matched() -> str:
    # The (?<!\S) lookbehind requires -t/-b to start a standalone token, so a
    # flag-like substring mid-word is never mistaken for a real prose flag.
    cmd = 'gh pr merge 42 xx-b "see https://github.com/other/repo/pull/1 for context"'
    assert mask_prose_flag_values(cmd) == cmd
    return "mid-word '-b' (not a standalone token) -> unchanged, not falsely matched"


# ---------------------------------------------------------------------------
# is_merge_help_only  (dev-env#557)
#
# `gh pr merge --help` textually satisfies `is_pr_merge_command`, the merge
# predicate the hook family shares -- it *is* a `gh pr merge`
# invocation. Since --help prints no success marker, a caller would fall
# through to a live `gh pr view` confirmation with no explicit PR number that resolves against cwd's checked-
# out branch and can misattribute an unrelated already-merged PR to the
# --help invocation (dev-env#557 -- a live incident: `gh pr merge --help` run
# purely to check flag semantics moved an unrelated issue's project-board item
# to Done). --help/-h can *categorically never* attempt a real merge, so a
# command consisting only of --help/-h `gh pr merge` invocations should
# short-circuit before that marker logic runs at all.
# ---------------------------------------------------------------------------

def test_is_merge_help_only_bare_help_long_flag() -> str:
    assert is_merge_help_only("gh pr merge --help")
    return "gh pr merge --help -> True"


def test_is_merge_help_only_bare_help_short_flag() -> str:
    assert is_merge_help_only("gh pr merge -h")
    return "gh pr merge -h -> True"


def test_is_merge_help_only_real_merge_with_number_is_false() -> str:
    assert not is_merge_help_only("gh pr merge 380 --squash")
    return "gh pr merge 380 --squash (no --help) -> False"


def test_is_merge_help_only_bare_merge_no_help_is_false() -> str:
    # The dominant workflow form -- current-branch merge, no --help anywhere.
    assert not is_merge_help_only("gh pr merge --squash --delete-branch")
    return "gh pr merge --squash --delete-branch (bare current-branch merge) -> False"


def test_is_merge_help_only_no_merge_invocation_at_all_is_false() -> str:
    # Callers already gate on is_pr_merge_command first, so this predicate seeing zero merge segments must also be
    # False -- it never independently claims "this is a help-only command"
    # when there was no merge command to begin with.
    assert not is_merge_help_only("git status")
    return "no gh pr merge invocation anywhere -> False"


def test_is_merge_help_only_chained_help_then_real_merge_is_false() -> str:
    # A real merge attempt elsewhere in the same command must never be
    # suppressed just because an earlier segment was a harmless --help check.
    assert not is_merge_help_only("gh pr merge --help && gh pr merge 380 --squash")
    return "gh pr merge --help && gh pr merge 380 --squash -> False (real merge not suppressed)"


def test_is_merge_help_only_chained_two_help_invocations_is_true() -> str:
    assert is_merge_help_only("gh pr merge --help && gh pr merge -h")
    return "gh pr merge --help && gh pr merge -h -> True (all segments are help-only)"


def test_is_merge_help_only_heredoc_mention_of_help_text_ignored() -> str:
    # A heredoc body merely mentioning "--help" as prose must not make an
    # unrelated real merge elsewhere in the same command look help-only.
    command = (
        "git commit -m \"$(cat <<'EOF'\n"
        "run gh pr merge --help to see flag semantics\n"
        "EOF\n"
        ")\" && gh pr merge 380 --squash"
    )
    assert not is_merge_help_only(command)
    return "heredoc prose mentioning 'gh pr merge --help' does not affect a real merge elsewhere (dev-env#557)"


def test_is_merge_help_only_heredoc_mention_with_only_help_segment_present() -> str:
    # Same heredoc-mention shape, but this time the only real top-level `gh pr
    # merge` segment IS a genuine --help invocation -- the heredoc prose must
    # not count as a second (non-help) merge segment that would flip the
    # all() to False.
    command = (
        "git commit -m \"$(cat <<'EOF'\n"
        "run gh pr merge --squash to actually merge\n"
        "EOF\n"
        ")\" && gh pr merge --help"
    )
    assert is_merge_help_only(command)
    return "heredoc prose mentioning a non-help 'gh pr merge' is not a segment -> True"


def test_is_merge_help_only_quoted_argument_mention_ignored() -> str:
    # "gh pr merge" appearing only inside a quoted argument (not a genuine
    # invocation) must not be treated as a second merge segment.
    command = 'git commit -m "reminder: gh pr merge --squash later" && gh pr merge --help'
    assert is_merge_help_only(command)
    return "quoted-argument mention of 'gh pr merge' is not a segment -> True"


def test_is_merge_help_only_help_flag_not_confused_with_similar_flag() -> str:
    # --help must be matched as a standalone token, not as a substring of a
    # differently-named flag or value.
    assert not is_merge_help_only("gh pr merge --helpful-flag-name 380")
    return "a flag merely containing 'help' as a substring is not --help -> False"


def test_is_merge_help_only_cd_prefixed_help_is_true() -> str:
    assert is_merge_help_only("cd C:/Users/brown/Git/dev-env && gh pr merge --help")
    return "cd <repo> && gh pr merge --help -> True (cd is its own segment, ignored)"


def test_is_merge_help_only_case_insensitive() -> str:
    # gh.exe on Windows and the invocation itself are matched case-insensitively.
    assert is_merge_help_only("GH.EXE PR MERGE --HELP")
    return "GH.EXE PR MERGE --HELP -> True (case-insensitive)"


# ---------------------------------------------------------------------------
# is_help_only  (dev-env#636)
#
# is_merge_help_only is now a thin wrapper over this generalized core (the
# tests above already pin its externally-visible behavior unchanged). These
# tests exercise is_help_only directly with a NON-merge invocation_re, proving
# the extraction is genuinely generic rather than merge-specific -- the real
# motivating second caller is post-tool-use.py's is_issue_create_help_only /
# is_pr_create_help_only (test_post_tool_use.py), which reuse this exact core.
# ---------------------------------------------------------------------------

_ISSUE_CREATE_INVOCATION_RE = re.compile(r"gh(?:\.exe)?\s+issue\s+create\b", re.IGNORECASE)


def test_is_help_only_generic_help_invocation_is_true() -> str:
    assert is_help_only("gh issue create --help", _ISSUE_CREATE_INVOCATION_RE)
    return "is_help_only with a non-merge invocation_re: --help invocation -> True (dev-env#636)"


def test_is_help_only_generic_real_invocation_is_false() -> str:
    assert not is_help_only('gh issue create --title "x"', _ISSUE_CREATE_INVOCATION_RE)
    return "is_help_only: a real (non-help) invocation of the custom invocation_re -> False"


def test_is_help_only_generic_no_matching_segment_is_false() -> str:
    assert not is_help_only("git status", _ISSUE_CREATE_INVOCATION_RE)
    return "is_help_only: no segment matches invocation_re at all -> False"


def test_is_help_only_generic_chained_help_then_real_is_false() -> str:
    assert not is_help_only(
        'gh issue create --help && gh issue create --title "x"', _ISSUE_CREATE_INVOCATION_RE
    )
    return "is_help_only: real invocation elsewhere in the chain is not suppressed -> False"


# ---------------------------------------------------------------------------
# strip_line_continuations (dev-env#823 fix hoisted to _hookio in dev-env#831)
#
# A backslash immediately followed by LF is a shell line-continuation (a
# line-join), NOT a statement separator. The four `gh pr merge` boundary-finders
# strip these before their newline-split / `[^\n...]` region regex, or a
# multi-line command truncates at the first continuation and a flag/value on a
# continued line is silently lost. LF-only: bash does not treat a backslash
# followed by CRLF as a continuation.
# ---------------------------------------------------------------------------

def test_strip_line_continuations_joins_backslash_lf() -> str:
    assert strip_line_continuations("a \\\nb") == "a b"
    return "a backslash+LF continuation is removed, joining the two physical lines"


def test_strip_line_continuations_bare_newline_untouched() -> str:
    # A bare newline (no preceding backslash) is a real separator -- untouched.
    assert strip_line_continuations("a\nb") == "a\nb"
    return "a bare newline (no backslash) is left intact as a real separator"


def test_strip_line_continuations_crlf_left_intact() -> str:
    # LF-only by design: bash does NOT treat a backslash followed by CRLF as a
    # continuation, so `r"\\\n"` (not `r"\\\r?\n"`) leaves this unchanged.
    assert strip_line_continuations("a \\\r\nb") == "a \\\r\nb"
    return "a backslash+CRLF is left intact (the LF-only rule)"


def test_strip_line_continuations_lone_backslash_untouched() -> str:
    assert strip_line_continuations("a\\b") == "a\\b"
    return "a lone backslash not followed by a newline is untouched"


def test_strip_line_continuations_multiple() -> str:
    assert strip_line_continuations("a \\\nb \\\nc") == "a b c"
    return "every backslash+LF continuation in the string is joined"


def test_strip_line_continuations_realistic_gh_merge() -> str:
    # The dev-env#831 motivating shape: a --repo on a continued line survives.
    cmd = 'gh pr merge 42 --squash \\\n  --repo brownm09/dev-env \\\n  --subject "x"'
    joined = strip_line_continuations(cmd)
    assert "\\\n" not in joined
    assert "--repo brownm09/dev-env" in joined and "--subject" in joined
    return "a multi-line gh pr merge joins to one logical line, --repo preserved"


# --- REST merge fallback detection (dev-env#986) --------------------------

def test_is_rest_merge_command_true() -> str:
    cmd = "gh api -X PUT repos/brownm09/dev-env/pulls/42/merge -f merge_method=squash"
    assert is_rest_merge_command(cmd)
    return "gh api -X PUT .../pulls/N/merge -> is_rest_merge_command True"


def test_is_rest_merge_command_plain_gh_api_not_matched() -> str:
    # A gh api call that isn't targeting a pulls/N/merge path (e.g. a plain
    # read) must not be mistaken for a merge.
    assert not is_rest_merge_command("gh api repos/brownm09/dev-env/pulls/42")
    return "gh api .../pulls/N (no /merge) -> False"


def test_is_rest_merge_command_not_gh_pr_merge() -> str:
    assert not is_rest_merge_command("gh pr merge --squash --delete-branch")
    return "gh pr merge (not gh api) -> False"


def test_is_rest_merge_command_quoted_decoy_not_matched() -> str:
    # scan_top_level-anchored: the REST path text sitting inside a quoted
    # string (not a top-level `gh api` invocation) must not match.
    cmd = 'echo "gh api -X PUT repos/o/r/pulls/1/merge"'
    assert not is_rest_merge_command(cmd)
    return "REST path text inside a quoted string -> not a top-level invocation"


def test_is_rest_merge_command_heredoc_decoy_not_matched() -> str:
    cmd = "cat <<'EOF'\ngh api -X PUT repos/o/r/pulls/1/merge\nEOF"
    assert not is_rest_merge_command(cmd)
    return "REST path text inside a heredoc body -> not a top-level invocation"


def test_is_rest_merge_command_unquoted_placeholder_form() -> str:
    # dev-env#986 review finding: gh api's own documented {owner}/{repo} URL
    # templating (https://cli.github.com/manual/gh_api) -- the form this
    # repo's own runbooks and ADR-050 Amendment 23 itself write the command
    # in -- contains a bare unquoted '{', which split_top_level treats as a
    # statement separator, fragmenting the invocation across segments. An
    # earlier same-segment-only design missed this exact, expected shape.
    cmd = "gh api -X PUT repos/{owner}/{repo}/pulls/42/merge -f merge_method=squash"
    assert is_rest_merge_command(cmd), "unquoted {owner}/{repo} placeholder form must be detected"
    return "gh api -X PUT repos/{owner}/{repo}/pulls/N/merge (unquoted) -> True (dev-env#986)"


def test_is_rest_merge_command_variable_number() -> str:
    # dev-env#1465: the merge gate must see a REST merge whose PR number it can't read; the
    # post-merge hooks, which need the number, keep matching only a literal one.
    for num in ("$N", "${N}", "$(gh pr view --json number -q .number)", "$pr.number", "$($pr.number)",
                "`cat n`", "%N%"):
        cmd = f'gh api -X PUT "repos/brownm09/dev-env/pulls/{num}/merge" -f merge_method=squash'
        assert is_rest_merge_command(cmd, any_number=True), cmd
        assert not is_rest_merge_command(cmd), f"default must stay literal-only: {cmd!r}"
    literal = "gh api -X PUT repos/o/r/pulls/42/merge"
    assert is_rest_merge_command(literal) and is_rest_merge_command(literal, any_number=True)
    # Still needs the PUT: the read-only "check if merged" GET shares the path.
    assert not is_rest_merge_command('gh api "repos/o/r/pulls/$N/merge"', any_number=True)
    assert not is_rest_merge_command('gh api -X PUT "repos/o/r/pulls/$N/files"', any_number=True)
    # Review findings: nested substitutions, split quoting and a jq pipe inside $() still match;
    # a merge path that only appears in a field value or a later statement doesn't.
    for path in ('"repos/o/r/pulls/$(echo $(cat n))/merge"', '"repos/o/r/pulls/"$N"/merge"',
                 "repos/o/r/pulls/$(gh pr list --jq '.[] | select(.headRefName==\"x\") | .number')/merge",
                 'repos/o/r/pulls/"$N"/merge'):
        assert is_rest_merge_command(f"gh api -X PUT {path}", any_number=True), path
    for cmd in ("gh api -X PUT repos/o/r/contents/x.md -f message='doc /pulls/$N/merge' -f content=YQ==",
                'gh api -X PUT repos/o/r/issues/5/lock && git commit -m "pulls/$N/merge"'):
        assert not is_rest_merge_command(cmd, any_number=True), cmd
    return "$N / ${N} / $(...) REST merge -> True with any_number, False by default"


def test_rest_merge_endpoints() -> str:
    # The endpoint is the gh api invocation's own argument, quotes removed, braces kept whole.
    assert rest_merge_endpoints("gh api -X PUT repos/{owner}/{repo}/pulls/5/merge -f m=s") == [
        "repos/{owner}/{repo}/pulls/5/merge"]
    assert rest_merge_endpoints('gh api --method PUT -H "Accept: x" repos/o/r/pulls/9/merge') == [
        "repos/o/r/pulls/9/merge"]
    assert rest_merge_endpoints("gh api -X PUT \\\n  repos/o/r/pulls/9/merge \\\n  -f m=s") == [
        "repos/o/r/pulls/9/merge"]
    assert rest_merge_endpoints("gh api -X PUT repos/o/r/pulls/$N/merge; gh api repos/o/r/pulls/7/merge") == [
        "repos/o/r/pulls/$N/merge"]
    assert rest_merge_pr_number("repos/o/r/pulls/9/merge") == 9
    assert rest_merge_pr_number("repos/o/r/pulls/$N/merge") is None
    # Re-review finding: the forms main's whole-command path search caught must still parse.
    for cmd in ("gh api -X PUT repos/o/r/pulls/9/merge?x=1", "gh api -X PUT repos/o/r/pulls/9/merge>out.json",
                "gh api -X PUT `\r\n  repos/o/r/pulls/9/merge", "gh api -X PUT \\\r\n  repos/o/r/pulls/9/merge"):
        assert rest_merge_endpoints(cmd) and rest_merge_pr_number(rest_merge_endpoints(cmd)[0]) == 9, cmd
    # A merge path outside quotes that no endpoint parse finds still counts as a merge.
    assert is_rest_merge_command("gh api -X PUT -F x=@repos/o/r/pulls/9/merge", any_number=True)
    return "rest_merge_endpoints reads the PUT invocation's own endpoint"


def test_is_rest_merge_command_quoted_placeholder_form() -> str:
    cmd = 'gh api -X PUT "repos/{owner}/{repo}/pulls/42/merge"'
    assert is_rest_merge_command(cmd)
    return "gh api -X PUT \"repos/{owner}/{repo}/pulls/N/merge\" (quoted) -> True"


def test_is_rest_merge_command_line_continuation_form() -> str:
    # dev-env#986 review finding: split_top_level splits on a bare newline by
    # design (its own docstring, dev-env#836) and does not join backslash-LF
    # continuations -- a multi-line gh api invocation must still be detected
    # via the whole-command path search, same as the placeholder form above.
    cmd = "gh api -X PUT \\\n  repos/brownm09/dev-env/pulls/42/merge \\\n  -f merge_method=squash"
    assert is_rest_merge_command(cmd), "a backslash-line-continued REST merge invocation must be detected"
    return "gh api -X PUT <line-continued> .../pulls/N/merge -> True (dev-env#986)"


def test_is_rest_merge_command_get_method_not_matched() -> str:
    # dev-env#986 review finding: gh api's default verb is GET, and
    # GET /repos/{owner}/{repo}/pulls/{N}/merge is GitHub's own documented,
    # genuinely read-only "Check if a pull request has been merged" endpoint
    # -- sharing the identical path shape as the PUT merge endpoint. Without
    # a method-flag requirement, a harmless status check would satisfy this
    # predicate.
    assert not is_rest_merge_command("gh api repos/brownm09/dev-env/pulls/42/merge")
    return "gh api repos/.../pulls/N/merge (no -X PUT, defaults to GET) -> False"


def test_is_rest_merge_command_method_flag_forms() -> str:
    base = "repos/brownm09/dev-env/pulls/42/merge -f merge_method=squash"
    assert is_rest_merge_command(f"gh api -X PUT {base}")
    assert is_rest_merge_command(f"gh api --method PUT {base}")
    assert is_rest_merge_command(f"gh api --method=PUT {base}")
    assert is_rest_merge_command(f"gh api -XPUT {base}")
    assert is_rest_merge_command(f"gh.exe api -X PUT {base}")
    return "-X PUT / --method PUT / --method=PUT / -XPUT / gh.exe -- all recognized"


def test_is_rest_merge_command_method_flag_in_different_segment_not_matched() -> str:
    # The PUT-method flag must be scoped to the SAME top-level segment as the
    # `gh api` verb -- an unrelated `-X PUT` elsewhere in a chained command
    # must not leak in and satisfy a plain read-only `gh api .../merge`.
    cmd = "gh api repos/o/r/pulls/42/merge && curl -X PUT https://example.com"
    assert not is_rest_merge_command(cmd)
    return "-X PUT in a different chained statement does not satisfy the same-segment method check"


def test_output_has_rest_merge_marker_true() -> str:
    output = '{"sha":"abc123","merged":true,"message":"Pull Request successfully merged"}'
    assert output_has_rest_merge_marker(output)
    return '\'"merged":true\' in REST response body -> True'


def test_output_has_rest_merge_marker_false() -> str:
    assert not output_has_rest_merge_marker('{"message":"Merge already in progress"}')
    assert not output_has_rest_merge_marker("")
    return "no \"merged\":true in output -> False"


def test_import_does_not_load_subprocess() -> str:
    """Importing _hookio must stay cheap: `subprocess` and `_winsubp` load only
    inside `confirm_merge_via_gh` (PR #1135 review finding 5). They cost ~20-30 ms,
    paid by every hook that imports this module for a pure read helper -- including
    the per-Bash-call scratch-rm-allow hook. Checked in a fresh interpreter, since
    this test process has already imported both."""
    import subprocess  # noqa: PLC0415 -- the probe itself needs a child process

    probe = (
        "import sys; sys.path.insert(0, sys.argv[1]); import _hookio; "
        "print(sorted(m for m in ('subprocess', '_winsubp') if m in sys.modules))"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe, str(SCRIPTS_DIR)],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, f"probe failed: {result.stderr.strip()}"
    assert result.stdout.strip() == "[]", (
        f"importing _hookio loaded {result.stdout.strip()} -- keep them lazy inside confirm_merge_via_gh"
    )
    return "import _hookio loads neither subprocess nor _winsubp"


def _load(raw: str, tools=None):
    import io  # noqa: PLC0415

    real = sys.stdin
    sys.stdin = io.StringIO(raw)
    try:
        return load_hook_input(tools) if tools is not None else load_hook_input()
    finally:
        sys.stdin = real


def test_load_hook_input_unreadable_is_none() -> str:
    for raw in ("", "   \n", "not json", "[1, 2]", '"x"', "7", "null"):
        assert _load(raw) is None, f"{raw!r} should load as None"
    return "empty, non-JSON, and non-object payloads all load as None (dev-env#1168)"


def test_load_hook_input_returns_dict() -> str:
    data = _load(' {"tool_name": "Bash", "cwd": "C:/x"} \n')
    assert data == {"tool_name": "Bash", "cwd": "C:/x"}, data
    return "a JSON object is returned as a dict, surrounding whitespace ignored"


def test_load_hook_input_tool_filter() -> str:
    from _hookio import SHELL_TOOLS  # noqa: PLC0415

    assert _load('{"tool_name": "PowerShell"}', SHELL_TOOLS) == {"tool_name": "PowerShell"}
    assert _load('{"tool_name": "Write"}', SHELL_TOOLS) is None
    assert _load("{}", SHELL_TOOLS) is None
    assert _load('{"tool_name": "Agent"}', ("Agent",)) == {"tool_name": "Agent"}
    return "tools= keeps listed tool names and drops others, including a missing tool_name"


def test_is_pr_merge_command_shapes() -> str:
    for cmd in ("gh pr merge 5 --squash", "cd /r && gh pr merge", "git fetch; gh pr merge",
                "gh.exe pr merge 5", "GH PR MERGE 5", "ALLOW_CANONICAL_MUTATE=1 gh pr merge 5 -d",
                "A=1 B=x gh pr merge 5", 'X="a b" gh pr merge 5', "X='a b' Y= gh pr merge 5"):
        assert is_pr_merge_command(cmd), f"{cmd!r} should be a merge"
    for cmd in ("gh pr view 5", "echo 'gh pr merge 5'", "git commit -m \"run gh pr merge\"",
                "cat <<'EOF'\ngh pr merge 5\nEOF", "x=$(gh pr merge 5)"):
        assert not is_pr_merge_command(cmd), f"{cmd!r} should not be a merge"
    return "top-level gh/gh.exe pr merge in any case matches; quoted, heredoc and $() mentions do not"


def test_is_pr_merge_command_subshell_and_compound() -> str:
    # dev-env#1468: neither merge gate ran on these.
    for cmd in ("(gh pr merge 5 --squash)", "if true; then gh pr merge 5; fi",
                "if gh pr merge 5 --squash; then echo ok; fi", "while false; do gh pr merge 5; done",
                "if false; then :; else gh pr merge 5; fi", "! gh pr merge 5", "( X=1 gh pr merge 5 )",
                "(cd /r && gh pr merge 5)"):
        assert is_pr_merge_command(cmd), f"{cmd!r} should be a merge"
    for cmd in ("(echo hi)", "iffy gh pr merge 5", "then_x gh pr merge 5", 'echo "(gh pr merge 5)"',
                "cat <<'EOF'\n(gh pr merge 5)\nEOF", "if true; then echo gh pr merge 5; fi"):
        assert not is_pr_merge_command(cmd), f"{cmd!r} should not be a merge"
    assert is_merge_help_only("(gh pr merge --help)")
    assert not is_merge_help_only("(gh pr merge 5)")
    # Review finding: a quoted value mentioning the flag doesn't make a real merge help-only.
    for cmd in ('gh pr merge 5 --squash --subject "docs (alias -h)"',
                'gh pr merge 5 --subject "use -h for help"', "gh pr merge 5 --body '--help'"):
        assert not is_merge_help_only(cmd), cmd
    return "a merge inside ( ... ) or an if/while block matches; prose and lookalike words do not"


def test_is_pr_merge_command_agrees_with_help_only() -> str:
    for cmd in ("gh.exe pr merge --help", "GH pr merge -h", "gh pr merge --help", "X=1 gh pr merge --help"):
        assert is_pr_merge_command(cmd) and is_merge_help_only(cmd), cmd
    for cmd in ("gh.exe pr merge 5", "X=1 gh pr merge 5"):
        assert is_pr_merge_command(cmd) and not is_merge_help_only(cmd), cmd
    return "both helpers agree on gh.exe, uppercase and env-prefixed merges, help-only or not"


def test_merge_parsers_accept_every_predicate_spelling() -> str:
    """Review finding: the predicate admitted gh.exe/uppercase merges that the
    downstream parsers could not parse, so a gate checked the cwd's PR instead."""
    from _repo_target import merge_args, repo_from_flag  # noqa: PLC0415

    for cmd in ("gh.exe pr merge 42 --repo o/r", "GH PR MERGE 42 -R o/r", "X=1 gh pr merge 42 --repo o/r"):
        assert repo_from_flag(merge_args(cmd) or "") == "o/r", cmd
    assert effective_merge_dir(f"cd {Path(REPO_DIR).as_posix()} && gh.exe pr merge 42 && cd /b; ls",
                               SESSION) == REPO_DIR
    return "merge_args and effective_merge_dir locate gh.exe, uppercase and env-prefixed merges"


PR_URL = "https://github.com/brownm09/dev-env/pull/1235"


def test_created_item_url_bare_lines_only() -> str:
    assert created_item_url(PR_URL, "pull") == PR_URL
    assert created_item_url(f"\r\n  {PR_URL}\r\n", "pull") == PR_URL, "CRLF and padding are not part of the URL"
    assert created_item_url(f"{PR_URL}.", "pull") == PR_URL, "a trailing dot is not part of the URL"
    assert created_item_url(URL, "issues") == URL
    assert created_item_url(f"[PR 1218]({PR_URL}). All failed", "pull") is None, "URL in prose"
    assert created_item_url(f"{URL}#issuecomment-123", "issues") is None, "comment URL"
    assert created_item_url(f"{PR_URL}/files", "pull") is None, "sub-page URL"
    assert created_item_url("https://github.com/brownm09/dev-env", "pull") is None, "repo URL"
    assert created_item_url("https://github.com/$(id)/x/pull/1", "pull") is None, "shell syntax in the owner"
    assert created_item_url("", "pull") is None
    return "only a line holding just an item URL counts"


def test_created_item_url_kind_repo_and_last_match() -> str:
    two_prs = f"{PR_URL}\nhttps://github.com/brownm09/dev-env/pull/9\n"
    assert created_item_url(two_prs, "pull").endswith("/pull/9"), "the last match wins"
    both = f"{PR_URL}\n{URL}\n"
    assert created_item_url(both, "pull") == PR_URL
    assert created_item_url(both, "issues") == URL
    assert created_item_url(PR_URL, "issues") is None
    assert created_item_url(PR_URL, "pull", repo="brownm09/dev-env") == PR_URL
    assert created_item_url(PR_URL, "pull", repo="someone/other") is None
    return "kind and repo narrow the match; the last match wins"


def test_created_item_url_skips_already_exists_error() -> str:
    error = f'a pull request for branch "b" into branch "main" already exists:\n{PR_URL}\n'
    assert created_item_url(error, "pull") is None
    created = "https://github.com/brownm09/dev-env/pull/9"
    assert created_item_url(f"{created}\n{error}", "pull") == created, "an earlier real create still counts"
    return "gh's 'already exists' error is not a created PR"


def test_created_item_url_skips_powershell_wrapped_already_exists() -> str:
    # Windows PowerShell 5.1 with `2>&1` wraps gh's first stderr line in an error
    # record, so the URL is no longer directly under "already exists:".
    error = (
        'gh : a pull request for branch "b" into branch "main" already exists:\n'
        "At line:1 char:1\n"
        "+ gh pr create --fill 2>&1; echo next\n"
        "+ ~~~~~~~~~~~~~~~~~~~~~~~~\n"
        '    + CategoryInfo          : NotSpecified: (a pull request ...ready exists::String) [], RemoteException\n'
        "    + FullyQualifiedErrorId : NativeCommandError\n"
        "\n"
        f"{PR_URL}\n"
    )
    assert created_item_url(error, "pull") is None
    return "PowerShell's error record between the error and the URL -> still not a created PR"


def test_created_item_url_known_limits() -> str:
    # Pinned so a change here is a decision, not a surprise. See the docstring.
    assert created_item_url(PR_URL, "pull") == PR_URL, "`2>&1 | tail -1` on the error leaves only the URL"
    assert created_item_url(f"PR: {PR_URL}", "pull") is None, "a create whose URL was reshaped doesn't count"
    return "documented limits: a lone URL counts, and a reshaped URL doesn't"


def test_confirm_merge_refuses_a_number_with_no_repo_or_dir() -> str:
    # dev-env#1143: with neither a repo nor the merge's directory, `gh pr view N`
    # would resolve N against the hook process's own directory's repo. These
    # return before any subprocess or network call.
    import _hookio
    assert _hookio.confirm_merge_via_gh(380, "", None) is None, "number, no repo, no dir -> None"
    assert _hookio.confirm_merge_via_gh(None, "", None) is None, "nothing at all -> None"
    return "a PR number with neither repo nor merge directory is refused, like no number at all"


def main() -> int:
    tests = [
        ("confirm_merge_via_gh: number with no repo or dir -> None (#1143)", test_confirm_merge_refuses_a_number_with_no_repo_or_dir),
        ("load_hook_input: unreadable payload -> None", test_load_hook_input_unreadable_is_none),
        ("load_hook_input: object returned", test_load_hook_input_returns_dict),
        ("load_hook_input: tool filter", test_load_hook_input_tool_filter),
        ("is_pr_merge_command: shapes", test_is_pr_merge_command_shapes),
        ("is_pr_merge_command agrees with is_merge_help_only", test_is_pr_merge_command_agrees_with_help_only),
        ("merge parsers accept every predicate spelling", test_merge_parsers_accept_every_predicate_spelling),
        ("import _hookio stays subprocess-free (finding 5)", test_import_does_not_load_subprocess),
        ("reads command output from stdout", test_reads_stdout),
        ("combines stdout and stderr", test_combines_stdout_and_stderr),
        ("stderr-only (gh pr merge shape)", test_stderr_only),
        ("legacy output field still works", test_legacy_output_fallback),
        ("stdout preferred over legacy output", test_stdout_preferred_over_legacy_output),
        ("empty/malformed payloads yield ''", test_empty_and_malformed_payloads),
        ("pre-fix output read was empty (#377 root cause)", test_old_output_read_would_have_been_empty),
        ("merge marker detected (incl cross-repo)", test_merge_marker_detected),
        ("merge marker excludes auto/failure/stray", test_merge_marker_excludes_auto_failure_and_stray),
        ("merge PR number from output", test_merge_pr_number_from_output),
        ("merge dir: bare merge -> cwd", test_merge_dir_bare_merge_is_cwd),
        ("merge dir: cd <repo> && merge -> that repo", test_merge_dir_cd_chain_redirects),
        ("merge dir: cd <repo> && ... && merge -> repo dir", test_merge_dir_cd_chain_multi_segment),
        ("merge dir: quoted cd path", test_merge_dir_quoted_path),
        ("merge dir: relative path resolved vs cwd", test_merge_dir_relative_resolved_against_cwd),
        ("merge dir: semicolon chain", test_merge_dir_semicolon_chain),
        ("merge dir: cd after merge ignored", test_merge_dir_cd_after_merge_ignored),
        ("merge dir: Git Bash /c/ path translated (dev-env#1467)", test_merge_dir_git_bash_drive_path),
        ("merge dir: ~ expanded (dev-env#1467)", test_merge_dir_home_expanded),
        ("merge dir: text mentioning cd is not a cd (dev-env#1467)", test_merge_dir_text_that_mentions_cd_is_not_a_cd),
        ("resolve_merge_dir: sentinel for gates, None for post-merge hooks (dev-env#1467)",
         test_resolve_merge_dir_unresolved_vs_fallback),
        ("resolve_merge_dir: subshells and conditional cds (dev-env#1467)",
         test_resolve_merge_dir_subshells_and_conditional_cds),
        ("resolve_merge_dir: background & before a cd (dev-env#1474)",
         test_resolve_merge_dir_background_ampersand),
        ("is_pr_merge_command: subshell and compound blocks (dev-env#1468)",
         test_is_pr_merge_command_subshell_and_compound),
        ("is_rest_merge_command: variable PR number (dev-env#1465)", test_is_rest_merge_command_variable_number),
        ("rest_merge_endpoints: the PUT invocation's own endpoint (dev-env#1465)", test_rest_merge_endpoints),
        ("is_absolute_path: forward-slash rooted (dev-env#732)", test_is_absolute_path_forward_slash_rooted),
        ("is_absolute_path: backslash / UNC rooted", test_is_absolute_path_backslash_rooted),
        ("is_absolute_path: drive-absolute", test_is_absolute_path_drive_absolute),
        ("is_absolute_path: relative / empty -> False", test_is_absolute_path_relative_and_empty),
        ("is_absolute_path: 3.13 isabs simulation", test_is_absolute_path_simulates_py313_isabs),
        ("scan_top_level: bare statement matches", test_scan_top_level_matches_bare_statement),
        ("scan_top_level: no match anywhere -> False", test_scan_top_level_no_match_returns_false),
        ("scan_top_level: no split inside double quotes (dev-env#499)", test_scan_top_level_does_not_split_inside_double_quotes),
        ("scan_top_level: no split inside single quotes", test_scan_top_level_does_not_split_inside_single_quotes),
        ("scan_top_level: no split inside $() subshell", test_scan_top_level_does_not_split_inside_subshell),
        ("scan_top_level: heredoc body skipped (dev-env#499)", test_scan_top_level_skips_heredoc_body),
        ("scan_top_level: splits on &&", test_scan_top_level_splits_on_and_and),
        ("scan_top_level: splits on ;", test_scan_top_level_splits_on_semicolon),
        ("scan_top_level: splits on ||", test_scan_top_level_splits_on_or_or),
        ("scan_top_level: splits on newline", test_scan_top_level_splits_on_newline),
        ("split_top_level: no separators -> whole command", test_split_top_level_no_separators_returns_whole_command),
        ("split_top_level: splits and preserves order", test_split_top_level_splits_and_preserves_order),
        ("split_top_level: segments are unstripped", test_split_top_level_segments_are_unstripped),
        ("split_top_level: no split inside double quotes (dev-env#511)", test_split_top_level_no_split_inside_double_quotes),
        ("split_top_level: no split inside single quotes", test_split_top_level_no_split_inside_single_quotes),
        ("split_top_level: pipe not split by default", test_split_top_level_pipe_not_split_by_default),
        ("split_top_level: pipe split when enabled", test_split_top_level_pipe_split_when_enabled),
        ("split_top_level: || stays one operator with split_pipe", test_split_top_level_double_pipe_stays_one_operator_even_with_split_pipe),
        ("split_top_level: pipe inside quotes not split even when enabled", test_split_top_level_pipe_inside_quotes_not_split_even_when_enabled),
        ("split_top_level: bare heredoc body not its own segment", test_split_top_level_bare_heredoc_body_not_its_own_segment),
        ("split_top_level: background & (dev-env#1474)", test_split_top_level_background_ampersand),
        ("split_top_level: $(cat <<'MARKER'...) not its own segment", test_split_top_level_command_sub_heredoc_not_its_own_segment),
        ("split_top_level: real command after heredoc still split", test_split_top_level_real_command_after_heredoc_still_split),
        ("split_top_level: unterminated quote drops trailing segment", test_split_top_level_unterminated_quote_drops_trailing_segment),
        ("scan_top_level: PowerShell 'A; if ($?) { B }' idiom detected (dev-env#620)", test_scan_top_level_detects_powershell_conditional_brace_idiom),
        ("scan_top_level: bash brace-group '{ cmd; }' idiom detected", test_scan_top_level_detects_bash_brace_group_idiom),
        ("split_top_level: { inside quotes is not a split trigger", test_split_top_level_brace_inside_quotes_not_split),
        ("split_top_level: { splits even with split_pipe=True", test_split_top_level_brace_splits_even_with_split_pipe_enabled),
        ("scan_top_level: here-string (literal) no longer hides real command", test_scan_top_level_herestring_with_embedded_quote_no_longer_hides_real_command),
        ("split_top_level: here-string (literal) segments correctly", test_split_top_level_herestring_literal_embedded_quote_segments_correctly),
        ("scan_top_level: here-string (expandable) no longer hides real command", test_scan_top_level_herestring_expandable_with_embedded_quote_no_longer_hides_real_command),
        ("split_top_level: here-string (expandable) segments correctly", test_split_top_level_herestring_expandable_embedded_quote_segments_correctly),
        ("split_top_level: here-string with no closer runs to end", test_split_top_level_herestring_no_closer_runs_to_end),
        ("split_top_level: same-line '@'/'@\"' not a real opener (dev-env#762 review)", test_split_top_level_herestring_same_line_body_not_recognized_as_opener),
        ("mask_quoted_spans: no quotes -> unchanged", test_mask_quoted_spans_no_quotes_unchanged),
        ("mask_quoted_spans: double-quoted span masked (dev-env#626)", test_mask_quoted_spans_double_quoted_span_masked),
        ("mask_quoted_spans: single-quoted span masked", test_mask_quoted_spans_single_quoted_span_masked),
        ("mask_quoted_spans: escaped quote does not end span early", test_mask_quoted_spans_escaped_quote_does_not_end_span_early),
        ("mask_quoted_spans: $() subshell masked", test_mask_quoted_spans_subshell_masked),
        ("mask_quoted_spans: nested $() inside quotes is one span", test_mask_quoted_spans_nested_subshell_inside_double_quotes_is_one_span),
        ("mask_quoted_spans: bare heredoc body masked", test_mask_quoted_spans_bare_heredoc_body_masked),
        ("mask_quoted_spans: $(cat <<'EOF'...) heredoc masked", test_mask_quoted_spans_command_sub_heredoc_masked),
        ("mask_quoted_spans: here-string (literal) masked (dev-env#620)", test_mask_quoted_spans_herestring_literal_masked),
        ("mask_quoted_spans: here-string (expandable) masked", test_mask_quoted_spans_herestring_expandable_masked),
        ("mask_quoted_spans: newlines preserved", test_mask_quoted_spans_preserves_newlines),
        ("mask_quoted_spans: unterminated double quote masks tail", test_mask_quoted_spans_unterminated_double_quote_masks_tail),
        ("mask_quoted_spans: unterminated subshell masks tail", test_mask_quoted_spans_unterminated_subshell_masks_tail),
        ("mask_quoted_spans: real flag survives alongside quoted decoy", test_mask_quoted_spans_real_flag_survives_alongside_quoted_decoy),
        ("mask_quoted_spans: agrees with split_top_level (cross-consistency)", test_mask_quoted_spans_agrees_with_split_top_level),
        ("mask_prose_flag_values: no prose flags -> unchanged", test_mask_prose_flag_values_no_prose_flags_unchanged),
        ("mask_prose_flag_values: double-quoted --subject decoy masked (dev-env#634)", test_mask_prose_flag_values_double_quoted_subject_masked),
        ("mask_prose_flag_values: single-quoted --body decoy masked", test_mask_prose_flag_values_single_quoted_body_masked),
        ("mask_prose_flag_values: -t/-b short forms masked", test_mask_prose_flag_values_short_flag_forms_masked),
        ("mask_prose_flag_values: --subject=<value> equals form masked", test_mask_prose_flag_values_equals_form_masked),
        ("mask_prose_flag_values: unquoted value also masked", test_mask_prose_flag_values_unquoted_value_also_masked),
        ("mask_prose_flag_values: unquoted URL decoy masked", test_mask_prose_flag_values_unquoted_url_decoy_masked),
        ("mask_prose_flag_values: unquoted value at end of string masked", test_mask_prose_flag_values_unquoted_value_at_end_of_string_masked),
        ("mask_prose_flag_values: bare quoted PR-URL argument NOT masked", test_mask_prose_flag_values_bare_quoted_url_argument_not_masked),
        ("mask_prose_flag_values: real URL survives alongside masked decoy", test_mask_prose_flag_values_real_url_survives_alongside_masked_decoy),
        ("mask_prose_flag_values: $(cat <<'EOF'...) --body masked", test_mask_prose_flag_values_subshell_body_masked),
        ("mask_prose_flag_values: mid-word '-b' not matched", test_mask_prose_flag_values_mid_word_flag_not_matched),
        ("is_merge_help_only: --help long flag -> True", test_is_merge_help_only_bare_help_long_flag),
        ("is_merge_help_only: -h short flag -> True", test_is_merge_help_only_bare_help_short_flag),
        ("is_merge_help_only: real merge with number -> False", test_is_merge_help_only_real_merge_with_number_is_false),
        ("is_merge_help_only: bare merge, no --help -> False", test_is_merge_help_only_bare_merge_no_help_is_false),
        ("is_merge_help_only: no merge invocation at all -> False", test_is_merge_help_only_no_merge_invocation_at_all_is_false),
        ("is_merge_help_only: chained help-then-real-merge -> False", test_is_merge_help_only_chained_help_then_real_merge_is_false),
        ("is_merge_help_only: chained two help invocations -> True", test_is_merge_help_only_chained_two_help_invocations_is_true),
        ("is_merge_help_only: heredoc mention of --help ignored (dev-env#557)", test_is_merge_help_only_heredoc_mention_of_help_text_ignored),
        ("is_merge_help_only: heredoc mention, only segment is real --help", test_is_merge_help_only_heredoc_mention_with_only_help_segment_present),
        ("is_merge_help_only: quoted-argument mention ignored", test_is_merge_help_only_quoted_argument_mention_ignored),
        ("is_merge_help_only: --help not confused with similar flag", test_is_merge_help_only_help_flag_not_confused_with_similar_flag),
        ("is_merge_help_only: cd-prefixed --help -> True", test_is_merge_help_only_cd_prefixed_help_is_true),
        ("is_merge_help_only: case-insensitive match", test_is_merge_help_only_case_insensitive),
        ("is_help_only: generic --help invocation -> True (dev-env#636)", test_is_help_only_generic_help_invocation_is_true),
        ("is_help_only: generic real invocation -> False", test_is_help_only_generic_real_invocation_is_false),
        ("is_help_only: generic no matching segment -> False", test_is_help_only_generic_no_matching_segment_is_false),
        ("is_help_only: generic chained help-then-real -> False", test_is_help_only_generic_chained_help_then_real_is_false),
        ("strip_line_continuations: joins backslash+LF", test_strip_line_continuations_joins_backslash_lf),
        ("strip_line_continuations: bare newline untouched", test_strip_line_continuations_bare_newline_untouched),
        ("strip_line_continuations: backslash+CRLF intact (LF-only)", test_strip_line_continuations_crlf_left_intact),
        ("strip_line_continuations: lone backslash untouched", test_strip_line_continuations_lone_backslash_untouched),
        ("strip_line_continuations: multiple continuations", test_strip_line_continuations_multiple),
        ("strip_line_continuations: realistic gh merge (dev-env#831)", test_strip_line_continuations_realistic_gh_merge),
        ("is_rest_merge_command: gh api PUT .../pulls/N/merge -> True (dev-env#986)", test_is_rest_merge_command_true),
        ("is_rest_merge_command: plain gh api (no /merge) -> False", test_is_rest_merge_command_plain_gh_api_not_matched),
        ("is_rest_merge_command: gh pr merge (not gh api) -> False", test_is_rest_merge_command_not_gh_pr_merge),
        ("is_rest_merge_command: quoted decoy not matched", test_is_rest_merge_command_quoted_decoy_not_matched),
        ("is_rest_merge_command: heredoc decoy not matched", test_is_rest_merge_command_heredoc_decoy_not_matched),
        ("is_rest_merge_command: unquoted {owner}/{repo} placeholder (dev-env#986)", test_is_rest_merge_command_unquoted_placeholder_form),
        ("is_rest_merge_command: quoted {owner}/{repo} placeholder", test_is_rest_merge_command_quoted_placeholder_form),
        ("is_rest_merge_command: line-continued invocation (dev-env#986)", test_is_rest_merge_command_line_continuation_form),
        ("is_rest_merge_command: GET method (no -X PUT) not matched (dev-env#986)", test_is_rest_merge_command_get_method_not_matched),
        ("is_rest_merge_command: method flag forms (-X PUT / --method PUT / -XPUT)", test_is_rest_merge_command_method_flag_forms),
        ("is_rest_merge_command: method flag in different segment not matched", test_is_rest_merge_command_method_flag_in_different_segment_not_matched),
        ("output_has_rest_merge_marker: \"merged\":true -> True", test_output_has_rest_merge_marker_true),
        ("output_has_rest_merge_marker: absent -> False", test_output_has_rest_merge_marker_false),
        ("read_command_output: non-dict top-level data -> '' (dev-env#1028 post-review)", test_read_command_output_non_dict_data),
        ("read_command: normal tool_input dict -> command string", test_read_command_normal_dict),
        (
            "read_command: missing/empty/None/non-dict tool_input -> '' (dev-env#1028)",
            test_read_command_missing_and_malformed_tool_input,
        ),
        ("read_command: non-string command field -> ''", test_read_command_non_string_command_field),
        ("read_command: non-dict top-level data -> '' (dev-env#1028 post-review)", test_read_command_non_dict_data),
        ("read_tool_input_field: normal dict -> requested field's value (dev-env#1031/#1033)", test_read_tool_input_field_normal_dict),
        ("read_tool_input_field: missing/malformed tool_input -> ''", test_read_tool_input_field_missing_and_malformed_tool_input),
        ("read_tool_input_field: non-string/missing field -> ''", test_read_tool_input_field_non_string_and_missing_field),
        ("read_tool_input_field: non-dict top-level data -> ''", test_read_tool_input_field_non_dict_data),
        ("read_command delegates to read_tool_input_field(data, 'command')", test_read_command_is_read_tool_input_field_command_wrapper),
        ("read_cwd: normal dict -> cwd string", test_read_cwd_normal_dict),
        (
            "read_cwd: missing/None/non-string cwd, non-dict data -> '' (dev-env#1028 post-review)",
            test_read_cwd_missing_and_malformed,
        ),
        ("created_item_url: bare lines only (dev-env#1243)", test_created_item_url_bare_lines_only),
        ("created_item_url: kind, repo, last match (dev-env#1243)", test_created_item_url_kind_repo_and_last_match),
        ("created_item_url: skips gh's 'already exists' error (dev-env#1243)", test_created_item_url_skips_already_exists_error),
        ("created_item_url: skips the PowerShell-wrapped form (dev-env#1243)", test_created_item_url_skips_powershell_wrapped_already_exists),
        ("created_item_url: known limits pinned (dev-env#1243)", test_created_item_url_known_limits),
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
