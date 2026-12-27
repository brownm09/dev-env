#!/usr/bin/env python3
"""Tests for run-hook-tests.py -- the CI/local test-suite runner (dev-env #721,
ADR-103).

Exercises the pure helpers offline (no subprocess, no network, no disk beyond
``tempfile`` fixtures): ``discover_python_tests`` / ``discover_bash_tests``
(glob + naming-convention filtering), ``runner_skip_reason`` / ``SKIP_TESTS``
(the documented whole-file skip list), ``_command_for`` (interpreter argv, incl.
the bash-missing and non-test-suffix cases), ``classify_result`` (the
pass / self-skip / fail mapping, incl. non-zero-exit winning over a SKIP marker),
and ``run_with_retries`` (dev-env#994, ADR-134 -- the file-level retry helper,
exercised with a canned zero-arg callable so no real subprocess is spawned), and
``resolve_bash`` / ``is_wsl_launcher`` (dev-env#887 -- the bash that runs ``.sh``
tests, never WSL's launcher, pinned with stub ``which``/``exists`` callables).
The one exception to the pure-helper rule is the dev-env#1212 regression test,
which runs test_worktree_npm_install.py's own cases in-process.

The ``--jobs`` / ``--serial`` cases (dev-env#843) do run ``main`` for real, over
tiny fake test files in a temp dir: retries, self-skips, timeouts, matching counts
in both modes, discovery-order summaries and unbroken output blocks. Beyond those,
the end-to-end acceptance test for the runner is a green CI run, per ADR-103's
Enforcement & migration section.

Run: py -3 claude/scripts/tests/test_run_hook_tests.py
"""
import _thread
import contextlib
import importlib.util
import io
import os
import re
import sys
import tempfile
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "run-hook-tests.py"
sys.path.insert(0, str(SCRIPT.parent))
_spec = importlib.util.spec_from_file_location("run_hook_tests", SCRIPT)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------

def _touch(dirpath, name):
    p = Path(dirpath) / name
    p.write_text("# fixture\n", encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# discover_python_tests
# ---------------------------------------------------------------------------

def test_discover_python_tests_matches_prefix_only():
    with tempfile.TemporaryDirectory() as d:
        _touch(d, "test_alpha.py")
        _touch(d, "test_beta.py")
        _touch(d, "notatest.py")       # no test_ prefix
        _touch(d, "_hook_wiring.py")   # shared helper, underscore
        _touch(d, "test_gamma.txt")    # not .py
        _touch(d, "README.md")
        got = [p.name for p in mod.discover_python_tests([Path(d)])]
    assert got == ["test_alpha.py", "test_beta.py"], got


def test_discover_python_tests_sorted():
    with tempfile.TemporaryDirectory() as d:
        for name in ("test_z.py", "test_a.py", "test_m.py"):
            _touch(d, name)
        got = [p.name for p in mod.discover_python_tests([Path(d)])]
    assert got == ["test_a.py", "test_m.py", "test_z.py"], got


def test_discover_python_tests_missing_dir_is_empty():
    assert mod.discover_python_tests([Path(os.sep) / "no" / "such" / "dir"]) == []


def test_discover_python_tests_spans_multiple_dirs_and_skips_missing():
    # dev-env#730 review (A-1): Python tests must be found in BOTH test dirs, so a
    # test_*.py under claude/hooks/tests is never silently missed.
    with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
        _touch(d1, "test_a.py")
        _touch(d2, "test_b.py")
        missing = Path(os.sep) / "no" / "such" / "dir"
        got = [p.name for p in mod.discover_python_tests([Path(d1), missing, Path(d2)])]
    assert got == ["test_a.py", "test_b.py"], got


# ---------------------------------------------------------------------------
# discover_bash_tests
# ---------------------------------------------------------------------------

def test_discover_bash_tests_globs_sh_excluding_underscore():
    with tempfile.TemporaryDirectory() as d:
        _touch(d, "test-foo.sh")
        _touch(d, "check-bar.sh")      # a non-test- prefixed gate still counts
        _touch(d, "run-shellcheck.sh")
        _touch(d, "_shared.sh")        # shared helper, excluded
        _touch(d, "notsh.txt")
        got = [p.name for p in mod.discover_bash_tests([Path(d)])]
    assert got == ["check-bar.sh", "run-shellcheck.sh", "test-foo.sh"], got


def test_discover_bash_tests_spans_multiple_dirs_and_skips_missing():
    with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
        _touch(d1, "test-a.sh")
        _touch(d2, "test-b.sh")
        missing = Path(os.sep) / "no" / "such" / "dir"
        got = [p.name for p in mod.discover_bash_tests([Path(d1), missing, Path(d2)])]
    assert got == ["test-a.sh", "test-b.sh"], got


# ---------------------------------------------------------------------------
# SKIP_TESTS / runner_skip_reason
# ---------------------------------------------------------------------------

def test_skip_list_is_exactly_the_documented_entry():
    # Pinning the list makes any future runner-skip a deliberate, test-visible
    # change rather than a silent one.
    assert set(mod.SKIP_TESTS) == {"test_pyw_stdio.py"}, set(mod.SKIP_TESTS)
    assert mod.SKIP_TESTS["test_pyw_stdio.py"].strip(), "reason must be non-empty"


def test_runner_skip_reason_by_basename():
    assert mod.runner_skip_reason(Path("claude/scripts/tests/test_pyw_stdio.py"))
    assert mod.runner_skip_reason(Path("test_pyw_stdio.py"))
    assert mod.runner_skip_reason(Path("claude/scripts/tests/test_hookout.py")) is None


# ---------------------------------------------------------------------------
# suite_discovery_error (dev-env#730 review B-1: zero-discovery silent-green guard)
# ---------------------------------------------------------------------------

def test_suite_discovery_error_flags_empty():
    msg = mod.suite_discovery_error([])
    assert msg is not None and "0 Python test files" in msg, msg


def test_suite_discovery_error_ok_when_nonempty():
    assert mod.suite_discovery_error([Path("test_x.py")]) is None


# ---------------------------------------------------------------------------
# classify_result
# ---------------------------------------------------------------------------

def test_classify_pass_on_clean_exit():
    assert mod.classify_result(0, "Tests: 5 passed, 0 skipped, 0 failed") == "pass"
    assert mod.classify_result(0, "") == "pass"


def test_classify_fail_on_nonzero_exit():
    assert mod.classify_result(1, "boom") == "fail"
    assert mod.classify_result(2, "assert failed") == "fail"


def test_classify_self_skip_on_leading_skip_marker():
    assert mod.classify_result(0, "SKIP: gh not authenticated") == "skip"
    # Indented / not-first-line SKIP still counts (multiline anchor).
    assert mod.classify_result(0, "banner line\n  SKIP: shellcheck not found") == "skip"


def test_classify_per_case_skip_is_not_a_whole_file_skip():
    # dev-env#1138: a file that skips ONE case and passes the rest must classify
    # "pass". The per-case marker is "skipped: <name>" / "  SKIP  <name> -- ..."
    # (no colon), and the skip stays visible in the file's own summary line.
    out = (
        "PASS: scan: healthy tree is clean\n"
        "skipped: scan: workspace junctions skipped\n"
        "      junctions are Windows-only\n"
        "  SKIP  test_somewhere -- platform-gated\n"
        "\nTests: 25 passed, 1 skipped, 0 failed"
    )
    assert mod.classify_result(0, out) == "pass"
    # ...whereas the colon form is the whole-file signal, even mid-output.
    assert mod.classify_result(0, out + "\nSKIP: scan: workspace junctions") == "skip"


def test_case_skips_reads_the_files_own_summary_line():
    assert mod.case_skips("Tests: 25 passed, 1 skipped, 0 failed") == 1
    assert mod.case_skips("noise\n\nTests: 62 passed, 3 skipped, 0 failed (0.4s)\n") == 3
    assert mod.case_skips("Tests: 5 passed, 0 skipped, 0 failed") == 0
    # The LAST summary line wins (a file that prints a sub-summary first).
    assert mod.case_skips("Tests: 1 passed, 9 skipped, 0 failed\nTests: 2 passed, 4 skipped, 0 failed") == 4


def test_case_skips_is_zero_without_a_skipped_figure():
    # Bash gates print "Tests: N passed, N failed" (no skipped figure); empty / None
    # output and an indented or mid-line "Tests:" must not be misread either.
    assert mod.case_skips("Tests: 3 passed, 0 failed") == 0
    assert mod.case_skips("") == 0
    assert mod.case_skips(None) == 0
    assert mod.case_skips("  Tests: 1 passed, 7 skipped, 0 failed") == 0
    assert mod.case_skips("Ran 4 tests in 0.1s\n\nOK") == 0


def test_case_skips_reads_unittest_summary():
    # unittest-based files report skips as "OK (skipped=N)", not a Tests: line.
    assert mod.case_skips("Ran 4 tests in 0.1s\n\nOK (skipped=2)") == 2
    assert mod.case_skips("OK (skipped=3, expected failures=1)") == 3
    assert mod.case_skips("OK (expected failures=1, skipped=5)") == 5


def test_result_block_tags_a_passing_file_with_its_case_skips():
    # dev-env#1728: a degraded-but-passing file must not print the same line as a full one.
    tagged = mod.result_block("t.py", "pass", 1.0, "Tests: 4 passed, 2 skipped, 0 failed", 0)
    assert tagged == f"PASS  {'t.py':<42}  (  1.0s)  [2 case(s) skipped]"
    plain = mod.result_block("t.py", "pass", 1.0, "Tests: 4 passed, 0 skipped, 0 failed", 0)
    assert plain == f"PASS  {'t.py':<42}  (  1.0s)"


def _colon_skip_literals(path):
    """Line numbers of string literals in ``path`` the runner would read as ``SKIP:``.

    AST-based so a comment that quotes the marker, like ``# Not "SKIP:" --``, is
    ignored, and reuses the runner's own regex so the two cannot drift apart. A
    whole-file skip is allowed: a statement printing the marker that is followed
    at once by ``sys.exit(0)`` (or ``exit(0)`` / ``raise SystemExit(0)``), as
    ``test_cloud_setup.py`` does off Linux.
    """
    import ast
    tree = ast.parse(Path(path).read_text(encoding="utf-8"), str(path))

    def _exits_zero(stmt):
        if isinstance(stmt, ast.Raise):
            call = stmt.exc
        elif isinstance(stmt, ast.Expr):
            call = stmt.value
        else:
            return False
        if not isinstance(call, ast.Call):
            return False
        func = call.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        args = call.args
        return name in ("exit", "SystemExit") and (
            not args or (isinstance(args[0], ast.Constant) and args[0].value == 0)
        )

    whole_file = set()
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            stmts = getattr(node, field, None)
            if not isinstance(stmts, list):
                continue
            for stmt, nxt in zip(stmts, stmts[1:]):
                if _exits_zero(nxt):
                    whole_file.update(id(n) for n in ast.walk(stmt))
    return [
        n.lineno
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
        and mod._SELF_SKIP_RE.search(n.value)
        and id(n) not in whole_file
    ]


def test_colon_skip_lint_flags_a_known_bad_producer_and_passes_a_known_good_one():
    # The lint is only meaningful if it can fail: known-bad = the exact line PR
    # #1219 removed from test_worktree_npm_install.py; known-good = its replacement
    # plus the explanatory comment that quotes the marker.
    with tempfile.TemporaryDirectory() as d:
        bad = Path(d) / "test_bad.py"
        bad.write_text('print(f"SKIP: {name}")\n', encoding="utf-8")
        good = Path(d) / "test_good.py"
        good.write_text(
            '# Not "SKIP:" -- the runner reads that as a whole-file skip.\n'
            'print(f"skipped: {name}")\n',
            encoding="utf-8",
        )
        # A whole-file skip (marker, then exit 0) is the runner's real signal.
        whole = Path(d) / "test_whole.py"
        whole.write_text(
            'import sys\n'
            'if True:\n'
            '    print("SKIP: needs Linux")\n'
            '    sys.exit(0)\n',
            encoding="utf-8",
        )
        # ...but the marker followed by more work is still a per-case skip.
        per_case = Path(d) / "test_per_case.py"
        per_case.write_text(
            'import sys\n'
            'print("SKIP: one case")\n'
            'run_the_rest()\n'
            'sys.exit(0)\n',
            encoding="utf-8",
        )
        assert _colon_skip_literals(bad) == [1]
        assert _colon_skip_literals(good) == []
        assert _colon_skip_literals(whole) == []
        assert _colon_skip_literals(per_case) == [2]


def test_no_python_test_prints_a_per_case_colon_skip_marker():
    # dev-env#1138: two files in a row (test_scratch_rm_allow.py, then
    # test_worktree_npm_install.py) printed a per-case "SKIP:" and silently turned
    # a passing file into a whole-file skip. A whole-file skip (the marker, then
    # exit 0) is allowed; any other "SKIP:" literal is flagged -- except in this
    # file, whose fixtures spell it out on purpose.
    files = mod.discover_python_tests(mod.TESTS_DIRS)
    assert files, "discovered 0 Python tests -- the scan below would pass vacuously"
    offenders = {
        p.name: lines
        for p in files
        if p.name != Path(__file__).name
        for lines in [_colon_skip_literals(p)]
        if lines
    }
    assert not offenders, (
        f"per-case skips must not start a line with 'SKIP:' (the runner reads it as "
        f"a whole-file skip; print 'skipped: <name>' instead): {offenders}"
    )


def test_classify_nonzero_exit_beats_skip_marker():
    # A test that printed SKIP: but still exited non-zero is a real failure.
    assert mod.classify_result(2, "SKIP: something\nthen it crashed") == "fail"


def test_per_case_skip_in_worktree_npm_install_does_not_skip_the_file():
    # dev-env#1212: one case that cannot run here must not label a whole file
    # skipped. The case is forced to skip so this holds on a machine that can
    # create symlinks too.
    path = SCRIPT.parent / "tests" / "test_worktree_npm_install.py"
    spec = importlib.util.spec_from_file_location("test_worktree_npm_install", path)
    target = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(target)

    def _forced_skip():
        raise target._Skip("forced by test_run_hook_tests")

    target.test_scan_skips_workspace_links = _forced_skip
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        returncode = target.main()
    output = out.getvalue()
    assert "scan: workspace symlinks skipped" in output, output
    assert "forced by test_run_hook_tests" in output, output
    assert mod.classify_result(returncode, output) == "pass", output


# ---------------------------------------------------------------------------
# _command_for
# ---------------------------------------------------------------------------

def test_command_for_python_uses_current_interpreter():
    p = Path("claude/scripts/tests/test_x.py")
    assert mod._command_for(p, "bash") == [sys.executable, str(p)]


def test_command_for_bash_uses_bash_bin():
    p = Path("claude/scripts/tests/test-x.sh")
    assert mod._command_for(p, "/usr/bin/bash") == ["/usr/bin/bash", str(p)]


def test_command_for_bash_missing_returns_none():
    assert mod._command_for(Path("test-x.sh"), None) is None


def test_command_for_unknown_suffix_returns_none():
    assert mod._command_for(Path("notes.txt"), "bash") is None


# ---------------------------------------------------------------------------
# resolve_bash / is_wsl_launcher (dev-env#887: PowerShell's PATH yields WSL's bash)
# ---------------------------------------------------------------------------

_SYSROOT = r"C:\Windows"
_WSL = r"C:\Windows\System32\bash.exe"
_GIT_ROOT = r"C:\Program Files\Git"
_GIT_BASH = _GIT_ROOT + r"\bin\bash.exe"
_GIT_USR_BASH = _GIT_ROOT + r"\usr\bin\bash.exe"


def _which(**found):
    return lambda name: found.get(name)


def _exists(*paths):
    real = {os.path.normcase(p) for p in paths}
    return lambda p: os.path.normcase(p) in real


def test_is_wsl_launcher_system32_and_windowsapps():
    if os.name != "nt":
        return  # Windows path semantics
    assert mod.is_wsl_launcher(_WSL, _SYSROOT)
    assert mod.is_wsl_launcher(r"c:\WINDOWS\system32\BASH.EXE", _SYSROOT)
    assert mod.is_wsl_launcher(r"C:\Users\u\AppData\Local\Microsoft\WindowsApps\bash.exe", _SYSROOT)
    assert not mod.is_wsl_launcher(_GIT_USR_BASH, _SYSROOT)
    assert not mod.is_wsl_launcher(_GIT_BASH, _SYSROOT)


def test_resolve_bash_keeps_path_bash_when_it_is_git_bash():
    # From Git Bash and on CI, PATH's bash is already right: unchanged behavior.
    if os.name != "nt":
        return
    got = mod.resolve_bash(_which(bash=_GIT_USR_BASH), _exists(), _SYSROOT, None)
    assert got == _GIT_USR_BASH, got


def test_resolve_bash_replaces_wsl_with_git_bash_next_to_git():
    # The #887 case: PowerShell PATH -> System32\bash.exe; git on PATH via Git\cmd.
    if os.name != "nt":
        return
    which = _which(bash=_WSL, git=_GIT_ROOT + r"\cmd\git.exe")
    got = mod.resolve_bash(which, _exists(_GIT_BASH, _GIT_USR_BASH), _SYSROOT, None)
    assert os.path.normcase(got) == os.path.normcase(_GIT_BASH), got


def test_resolve_bash_falls_back_to_usr_bin_bash():
    if os.name != "nt":
        return
    which = _which(bash=_WSL, git=_GIT_ROOT + r"\mingw64\bin\git.exe")
    got = mod.resolve_bash(which, _exists(_GIT_USR_BASH), _SYSROOT, None)
    assert os.path.normcase(got) == os.path.normcase(_GIT_USR_BASH), got


def test_resolve_bash_uses_program_files_when_git_not_on_path():
    if os.name != "nt":
        return
    got = mod.resolve_bash(_which(bash=_WSL), _exists(_GIT_BASH), _SYSROOT, r"C:\Program Files")
    assert os.path.normcase(got) == os.path.normcase(_GIT_BASH), got


def test_resolve_bash_never_returns_wsl_launcher_without_git_bash():
    # No Git Bash anywhere: None (bash tests skip with a WARNING), never WSL.
    if os.name != "nt":
        return
    which = _which(bash=_WSL, git=r"D:\tools\git\cmd\git.exe")
    assert mod.resolve_bash(which, _exists(), _SYSROOT, r"C:\Program Files") is None


def test_resolve_bash_non_windows_uses_path_bash():
    assert mod.resolve_bash(_which(bash="/usr/bin/bash"), _exists(), None, None) == "/usr/bin/bash"
    assert mod.resolve_bash(_which(), _exists(), None, None) is None


# ---------------------------------------------------------------------------
# _run_one -- only the no-subprocess (bash-missing) branch (dev-env#730 review B-4)
# ---------------------------------------------------------------------------

def test_run_one_skips_without_shelling_out_when_bash_missing():
    # cmd is None short-circuits before any subprocess.run, so this branch is
    # pure and covered here even though the rest of _run_one shells out.
    status, seconds, output = mod._run_one(Path("gate.sh"), None, 300)
    assert status == "skip", status
    assert seconds == 0.0, seconds
    assert output.startswith("SKIP:"), output


def test_run_one_converts_oserror_to_fail():
    # dev-env#994 / PR review: an OSError at subprocess-spawn time (e.g. Windows
    # WinError 1450 "Insufficient system resources" under CI resource
    # contention) must convert to a normal "fail" status, not propagate and
    # crash the runner -- that's what makes it retriable by run_with_retries
    # instead of aborting the whole suite. A nonexistent bash_bin triggers a
    # real OSError (FileNotFoundError) at spawn time with no mocking needed.
    bogus_bash = str(Path(os.sep) / "no" / "such" / "bash-binary-xyz")
    status, seconds, output = mod._run_one(Path("dummy_test.sh"), bogus_bash, 5)
    assert status == "fail", (status, output)
    assert "OSError" in output, output


# ---------------------------------------------------------------------------
# Per-file TEMP folder and leak check (dev-env#1781)
# ---------------------------------------------------------------------------

# A fake test that reports where its temp folder is, then makes `leak` entries in it and
# exits `code`. It writes the path to a file beside itself, since the folder itself is gone
# by the time _run_one returns.
_TEMP_PROBE = """\
import os, sys, tempfile
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "seen.txt"), "w") as f:
    f.write(tempfile.gettempdir())
for i in range({leak}):
    tempfile.mkdtemp()
if {extra_file}:
    open(os.path.join(tempfile.gettempdir(), "left.txt"), "w").close()
sys.exit({code})
"""


def _probe(d, leak=0, code=0, extra_file=False):
    p = Path(d) / "test_probe.py"
    p.write_text(_TEMP_PROBE.format(leak=leak, code=code, extra_file=extra_file), encoding="utf-8")
    return p


def test_run_one_gives_each_file_its_own_temp_folder_and_removes_it():
    with tempfile.TemporaryDirectory() as d:
        status, _s, output = mod._run_one(_probe(d), None, 60)
        seen = (Path(d) / "seen.txt").read_text()
    assert status == "pass", output
    outer = tempfile.gettempdir()
    assert os.path.normcase(os.path.dirname(seen)) == os.path.normcase(outer), (seen, outer)
    assert os.path.basename(seen).startswith("run-hook-tests-temp-"), seen
    assert not os.path.exists(seen), "the runner removes the file's TEMP folder afterwards"


def test_a_passing_file_that_leaks_fails_and_names_what_it_left():
    with tempfile.TemporaryDirectory() as d:
        status, _s, output = mod._run_one(_probe(d, leak=2, extra_file=True), None, 60)
        seen = (Path(d) / "seen.txt").read_text()
    assert status == "fail", output
    assert "LEAKED TEMP ENTRIES" in output and "3 entries" in output, output
    assert "left.txt" in output and output.count("tmp") >= 2, output
    assert not os.path.exists(seen), "the leaked entries are removed with the folder"
    first = mod.result_block("test_probe.py", status, 1.0, output, 0).splitlines()[0]
    assert first.startswith("FAIL") and first.endswith("[left files or folders in TEMP]"), first
    assert not mod.result_block("t.py", "fail", 1.0, "boom", 0).splitlines()[0].endswith("TEMP]")


def test_a_failing_file_is_not_charged_with_a_leak():
    with tempfile.TemporaryDirectory() as d:
        status, _s, output = mod._run_one(_probe(d, leak=1, code=1), None, 60)
    assert status == "fail" and "LEAKED" not in output, output


def test_a_temp_folder_the_runner_cannot_remove_is_reported():
    # A failed file can leave a process holding its folder; the runner must say it stayed.
    removed, seen = mod._remove_tree, None
    mod._remove_tree = lambda _path: None
    try:
        with tempfile.TemporaryDirectory() as d:
            status, _s, output = mod._run_one(_probe(d, code=1), None, 60)
            seen = (Path(d) / "seen.txt").read_text()
    finally:
        mod._remove_tree = removed
        if seen and os.path.exists(seen):
            removed(seen)
    assert status == "fail", output
    assert f"Could not remove {seen}" in output, output


def test_check_temp_leaks_keeps_skip_and_pass_when_the_folder_is_empty():
    with tempfile.TemporaryDirectory() as d:
        assert mod.check_temp_leaks("pass", "out", d) == ("pass", "out")
        assert mod.check_temp_leaks("skip", "SKIP: x", d) == ("skip", "SKIP: x")
        os.mkdir(os.path.join(d, "tile_respawn_x"))
        status, output = mod.check_temp_leaks("skip", "SKIP: x", d)
        assert status == "fail" and "1 entry" in output and "tile_respawn_x" in output, output
        assert mod.check_temp_leaks("fail", "boom", d) == ("fail", "boom")


def test_remove_tree_clears_read_only_files():
    d = tempfile.mkdtemp()
    f = Path(d) / "sub" / "obj"
    f.parent.mkdir()
    f.write_text("x", encoding="utf-8")
    os.chmod(f, 0o444)  # git writes its object files read-only
    mod._remove_tree(d)
    assert not os.path.exists(d), d


# ---------------------------------------------------------------------------
# run_with_retries (dev-env#994, ADR-134)
# ---------------------------------------------------------------------------

class _Canned:
    """Zero-arg callable that returns each of *results* in order, then raises
    IndexError if called too many times -- a call-count-verifiable stand-in
    for `functools.partial(_run_one, path, bash_bin, timeout)` with no real
    subprocess spawning."""
    def __init__(self, *results):
        self._results = list(results)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self._results.pop(0)


def test_attempt_timeout_doubles_only_after_a_timeout():
    # dev-env#1766: a retry after a timeout gets the longer limit; any other failure, or the
    # first attempt, keeps the base limit.
    assert mod.attempt_timeout(300, None) == 300
    assert mod.attempt_timeout(300, "AssertionError: boom") == 300
    assert mod.attempt_timeout(300, "OSError launching subprocess: x") == 300
    assert mod.attempt_timeout(300, "TIMEOUT after 300s\npartial") == 600
    assert mod.attempt_timeout(300, "TIMEOUT after 600s\n") == 600, "it never compounds"


def test_run_file_retries_a_timed_out_file_with_the_longer_limit():
    # Through the real run_file and _run_one: a child that sleeps 6 s times out at 5 s, and
    # the retry's 10 s limit lets it finish. With the base limit kept, it would fail twice.
    with tempfile.TemporaryDirectory() as d:
        slow = Path(d) / "test_slow.py"
        slow.write_text("import time\ntime.sleep(6)\n", encoding="utf-8")
        seen = []
        status, elapsed, _output, retries = mod.run_file(
            slow, None, 5, 1, on_attempt=lambda i, s, e, o, final: seen.append((s, o[:12])))
    assert (status, retries) == ("pass", 1), (status, retries, seen)
    assert seen[0] == ("fail", "TIMEOUT afte"), seen
    assert elapsed >= 11, f"the reported time covers both attempts: {elapsed}"


def test_run_with_retries_pass_first_try_zero_retries_used():
    run_one = _Canned(("pass", 0.5, "ok"))
    status, elapsed, output, retries = mod.run_with_retries(run_one, 3)
    assert (status, elapsed, output, retries) == ("pass", 0.5, "ok", 0)
    assert run_one.calls == 1, run_one.calls


def test_run_with_retries_skip_first_try_never_retried():
    # A self-skip must never be re-attempted, regardless of max_retries.
    run_one = _Canned(("skip", 0.0, "SKIP: bash interpreter not found on PATH"))
    status, elapsed, output, retries = mod.run_with_retries(run_one, 5)
    assert status == "skip" and retries == 0, (status, retries)
    assert run_one.calls == 1, run_one.calls


def test_run_with_retries_fails_once_then_passes():
    run_one = _Canned(("fail", 0.2, "boom"), ("pass", 0.3, "ok"))
    status, elapsed, output, retries = mod.run_with_retries(run_one, 2)
    assert (status, elapsed, output, retries) == ("pass", 0.3, "ok", 1)
    assert run_one.calls == 2, run_one.calls


def test_run_with_retries_fails_through_max_retries():
    run_one = _Canned(("fail", 0.1, "a"), ("fail", 0.1, "b"), ("fail", 0.1, "c"))
    status, elapsed, output, retries = mod.run_with_retries(run_one, 2)
    assert (status, retries) == ("fail", 2), (status, retries)
    assert run_one.calls == 3, run_one.calls  # 1 + max_retries


def test_run_with_retries_max_retries_zero_single_attempt():
    run_one = _Canned(("fail", 0.1, "boom"))
    status, elapsed, output, retries = mod.run_with_retries(run_one, 0)
    assert (status, retries) == ("fail", 0), (status, retries)
    assert run_one.calls == 1, run_one.calls  # no retry loop entered


def test_run_with_retries_returns_final_attempt_output_not_first():
    # An eventual pass' output must not be the first (failed) attempt's, and
    # vice versa -- pins the "always the FINAL attempt's" contract.
    run_one = _Canned(("fail", 1.0, "first attempt output"), ("pass", 2.0, "second attempt output"))
    status, elapsed, output, retries = mod.run_with_retries(run_one, 1)
    assert (elapsed, output) == (2.0, "second attempt output"), (elapsed, output)


def test_run_with_retries_on_attempt_called_per_attempt_with_final_flag():
    run_one = _Canned(("fail", 0.1, "a"), ("fail", 0.1, "b"), ("pass", 0.1, "c"))
    seen = []
    mod.run_with_retries(run_one, 5, on_attempt=lambda *args: seen.append(args))
    assert [(a[0], a[1], a[4]) for a in seen] == [
        (0, "fail", False),
        (1, "fail", False),
        (2, "pass", True),
    ], seen


# ---------------------------------------------------------------------------
# main: environment handed to the test processes
# ---------------------------------------------------------------------------


def test_runner_drops_the_session_journal_override():
    # A cloud session exports it, and the test processes would inherit it (dev-env#1409).
    before = os.environ.get("DEV_ENV_JOURNAL_PATH")
    os.environ["DEV_ENV_JOURNAL_PATH"] = "/somewhere/journal"
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            mod.main(["--list"])
        assert os.environ.get("DEV_ENV_JOURNAL_PATH") is None
    finally:
        os.environ.pop("DEV_ENV_JOURNAL_PATH", None)
        if before is not None:
            os.environ["DEV_ENV_JOURNAL_PATH"] = before


# ---------------------------------------------------------------------------
# --jobs / --serial (dev-env#843): main() run for real against tiny fake test files
# ---------------------------------------------------------------------------

# Each fake prints its name. "fail" exits 1; "skip" self-skips; "sleep:S" sleeps S
# seconds then passes; "slowfail:S" sleeps then fails; "flaky" fails once, then passes.
_FAKE = """\
import os, sys, time
kind = {kind!r}
print("ran", os.path.basename(__file__))
if kind.startswith(("sleep:", "slowfail:")):
    time.sleep(float(kind.split(":")[1]))
if kind == "skip":
    print("SKIP: no optional tool")
elif kind == "caseskip":
    print("Tests: 3 passed, 2 skipped, 0 failed")
elif kind == "unittestskip":
    print("OK (skipped=1)")
elif kind == "flaky":
    marker = __file__ + ".seen"
    if not os.path.exists(marker):
        open(marker, "w").close()
        sys.exit(1)
elif kind in ("fail",) or kind.startswith("slowfail:"):
    sys.exit(1)
"""


def _run_main(files: dict, *args: str):
    """Run mod.main() over fake test files {name: kind}. Returns (exit code, output)."""
    with tempfile.TemporaryDirectory() as d:
        for name, kind in files.items():
            (Path(d) / name).write_text(_FAKE.format(kind=kind), encoding="utf-8")
        out = io.StringIO()
        saved_dirs, saved_slots = mod.TESTS_DIRS, os.environ.get("CLAUDE_TEST_SLOTS")
        saved_memory = mod.READ_MEMORY
        mod.TESTS_DIRS = (Path(d),)
        # Plenty of memory, so the parallel cases stay parallel on a starved machine too.
        mod.READ_MEMORY = lambda: 64.0
        os.environ["CLAUDE_TEST_SLOTS"] = "0"
        try:
            with contextlib.redirect_stdout(out):
                code = mod.main(list(args))
        finally:
            mod.TESTS_DIRS, mod.READ_MEMORY = saved_dirs, saved_memory
            if saved_slots is None:
                os.environ.pop("CLAUDE_TEST_SLOTS", None)
            else:
                os.environ["CLAUDE_TEST_SLOTS"] = saved_slots
        return code, out.getvalue()


def _line(out: str, prefix: str) -> str:
    return next((ln for ln in out.splitlines() if ln.startswith(prefix)), "")


def test_parallel_failing_file_gets_its_retries_and_ends_fail():
    code, out = _run_main({"test_bad.py": "fail", "test_ok.py": "pass"}, "--jobs", "3")
    assert code == 1, out
    assert out.count("RETRY test_bad.py") == 2, out
    assert "FAIL  test_bad.py" in out and "[retried 2x]" in out, out
    assert _line(out, "Tests:").startswith("Tests: 1 passed, 0 skipped, 1 failed"), out


def test_parallel_self_skip_is_not_retried():
    code, out = _run_main({"test_skip.py": "skip", "test_ok.py": "pass"}, "--jobs", "3")
    assert code == 0, out
    assert "RETRY" not in out and "SKIP  test_skip.py" in out, out
    assert _line(out, "Tests:").startswith("Tests: 1 passed, 1 skipped, 0 failed"), out


def test_serial_and_parallel_agree_on_counts_and_exit_code():
    files = {"test_a.py": "pass", "test_b.py": "fail", "test_c.py": "skip",
             "test_d.py": "flaky", "test_e.py": "pass"}
    results = {}
    for args in (["--jobs", "1"], ["--jobs", "3"], ["--serial"]):
        code, out = _run_main(files, *args, "--max-retries", "1")
        results[" ".join(args)] = (code, _line(out, "Tests:").split(" (")[0], _line(out, "Failed:"))
    assert len(set(results.values())) == 1, results
    code, tests_line, failed_line = results["--serial"]
    assert code == 1 and tests_line == "Tests: 3 passed, 1 skipped, 1 failed", results
    assert failed_line == "Failed: test_b.py", results


def test_parallel_timeout_in_one_file_does_not_stop_the_others():
    files = {"test_hang.py": "sleep:30", "test_x.py": "pass", "test_y.py": "pass"}
    code, out = _run_main(files, "--jobs", "3", "--timeout", "3", "--max-retries", "0")
    assert code == 1, out
    assert "TIMEOUT after 3s" in out, out
    assert "PASS  test_x.py" in out and "PASS  test_y.py" in out, out
    assert _line(out, "Tests:").startswith("Tests: 2 passed, 0 skipped, 1 failed"), out


def test_parallel_summary_follows_discovery_order_not_finish_order():
    # test_a finishes last but is discovered first: the summary lists it first anyway.
    files = {"test_a.py": "slowfail:3", "test_b.py": "fail", "test_c.py": "flaky", "test_d.py": "flaky"}
    code, out = _run_main(files, "--jobs", "4", "--max-retries", "1")
    assert code == 1, out
    body = [ln for ln in out.splitlines() if ln.startswith(("FAIL ", "PASS "))]
    assert body and body[-1].startswith("FAIL  test_a.py"), f"test_a should finish last:\n{out}"
    assert _line(out, "Failed:") == "Failed: test_a.py, test_b.py", out
    retried = _line(out, "Retried:")
    assert "flaky-passed=test_c.py [retried 1x], test_d.py [retried 1x]" in retried, out
    assert "hard-failed=test_a.py [retried 1x], test_b.py [retried 1x]" in retried, out


def test_summary_has_one_labelled_count_line_in_the_pr_body_shape():
    # dev-env#1617: no "Suite:" line repeating the counts; a label says what the
    # one Tests: line is, and that line keeps the exact shape PR bodies quote (ADR-029).
    code, out = _run_main({"test_bad.py": "fail", "test_ok.py": "pass", "test_skip.py": "skip"},
                          "--max-retries", "0")
    assert code == 1, out
    assert "Suite:" not in out, out
    lines = out.splitlines()
    tests_at = lines.index(_line(out, "Tests:"))
    label = lines[tests_at - 1]
    assert label.startswith("Summary (counts are test files"), out
    # The time is the run's, not the slowest file's, which it can equal when files run in parallel.
    assert "the time is the whole run's" in label, out
    assert re.fullmatch(r"Tests: 1 passed, 1 skipped, 1 failed \(\d+\.\ds\)", lines[tests_at]), out


def test_retry_count_reads_the_same_on_the_file_line_and_in_retried():
    # dev-env#1617: one wording for the count, so "x2" is never read as "failed twice".
    _code, out = _run_main({"test_bad.py": "fail"}, "--max-retries", "2")
    assert _line(out, "FAIL  test_bad.py").endswith("[retried 2x]"), out
    assert _line(out, "Retried:") == "Retried: flaky-passed=none  hard-failed=test_bad.py [retried 2x]", out


def test_retried_file_time_covers_all_attempts():
    # dev-env#1617: three 1 s attempts report about 3 s, labelled, not the last attempt's 1 s.
    _code, out = _run_main({"test_slow.py": "slowfail:1"}, "--max-retries", "2")
    line = _line(out, "FAIL  test_slow.py")
    m = re.search(r"\(\s*([\d.]+)s, all 3 attempts\)  \[retried 2x\]$", line)
    assert m and float(m.group(1)) >= 3.0, out
    assert mod.result_block("t.py", "pass", 1.0, "", 0) == f"PASS  {'t.py':<42}  (  1.0s)"


def test_case_skips_get_their_own_summary_line():
    # dev-env#1728: passing files that skipped cases are tagged and totalled on a
    # separate line; the pinned Tests: line still counts files only.
    code, out = _run_main({"test_a.py": "caseskip", "test_b.py": "unittestskip", "test_ok.py": "pass"})
    assert code == 0, out
    assert _line(out, "PASS  test_a.py").endswith("[2 case(s) skipped]"), out
    assert _line(out, "PASS  test_b.py").endswith("[1 case(s) skipped]"), out
    assert not _line(out, "PASS  test_ok.py").endswith("skipped]"), out
    assert _line(out, "Tests:").startswith("Tests: 3 passed, 0 skipped, 0 failed"), out
    assert _line(out, "Case skips:") == "Case skips: 3 across passing files: test_a.py (2), test_b.py (1)", out


def test_no_case_skips_line_when_nothing_was_skipped():
    _code, out = _run_main({"test_ok.py": "pass"})
    assert "Case skips:" not in out, out


def test_two_kinds_of_skip_are_named_apart():
    # dev-env#1617: the runner's skip list and a test that cannot run here have different names.
    _code, out = _run_main({"test_skip.py": "skip", "test_ok.py": "pass"})
    assert _line(out, "Discovered").endswith("(0 on the runner's skip list)."), out
    assert "(not runnable here: SKIP: no optional tool)" in _line(out, "SKIP  test_skip.py"), out
    assert "runner-skipped" not in out and "(env:" not in out, out


def test_parallel_output_blocks_never_interleave():
    files = {f"test_{i}.py": "fail" for i in "abcdef"}
    _code, out = _run_main(files, "--jobs", "4", "--max-retries", "0")
    # Every FAIL block is its header, a rule, its own "ran" line, a rule -- nothing between.
    lines = out.splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith("FAIL  "):
            name = ln.split()[1]
            assert lines[i + 2] == f"      | ran {name}", "\n".join(lines[i:i + 4])
            assert lines[i + 1] == lines[i + 3] == "      " + "-" * 66, "\n".join(lines[i:i + 4])


def test_parallel_interrupt_sets_stop():
    # Ctrl-C reaches only the main thread; run_files must tell the workers.
    def run_file(path):
        if path == 0:
            _thread.interrupt_main()  # what a real Ctrl-C does: the main thread gets it
        time.sleep(0.2)
        return ("pass", 0.2, "", 0)

    try:
        mod.run_files(list(range(6)), run_file, 2, lambda _block: None)
    except KeyboardInterrupt:
        pass
    else:
        raise AssertionError("the interrupt was swallowed")
    finally:
        was_set = mod.STOP.is_set()
        mod.STOP.clear()
    assert was_set, "STOP was not set, so running workers would retry interrupted files"


def test_stop_makes_a_failure_final():
    # An interrupted child fails; once STOP is set it must not be run again.
    calls = []
    mod.STOP.set()
    try:
        result = mod.run_with_retries(lambda: calls.append(1) or ("fail", 0.1, "x"), 2)
    finally:
        mod.STOP.clear()
    assert len(calls) == 1 and result == ("fail", 0.1, "x", 0), (calls, result)


# ---------------------------------------------------------------------------
# Memory gate and quiet git template (dev-env#1720)
# ---------------------------------------------------------------------------

def _peak_concurrency(free_gb, files=4, jobs=4):
    """Run ``files`` 0.2 s fake files ``jobs`` at a time through a MemoryGate that reads
    ``free_gb``; returns (most running at once, notify lines)."""
    lock, state, told = _thread.allocate_lock(), {"now": 0, "peak": 0}, []

    def run_file(_path):
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.2)
        with lock:
            state["now"] -= 1
        return ("pass", 0.2, "", 0)

    gate = mod.MemoryGate(low_gb=6, read_memory=lambda: free_gb, poll_s=0.05, notify=told.append)
    mod.run_files([Path(f"f{i}") for i in range(files)], run_file, jobs, lambda _b: None, gate)
    return state["peak"], told


def test_memory_gate_runs_one_file_at_a_time_when_memory_is_short():
    peak, told = _peak_concurrency(1.5)
    assert peak == 1, f"{peak} files ran at once with 1.5 GB free"
    assert len(told) == 1 and "1.5 GB, under 6 GB" in told[0], told


def test_memory_gate_keeps_full_width_when_memory_is_plentiful():
    peak, told = _peak_concurrency(12.0)
    assert peak == 4, f"only {peak} files ran at once with 12 GB free"
    assert told == [], told


def test_memory_gate_never_holds_when_memory_cannot_be_read():
    peak, told = _peak_concurrency(None)
    assert peak == 4 and told == [], (peak, told)


def test_a_file_held_by_the_gate_does_not_start_after_an_interrupt():
    calls = []
    gate = mod.MemoryGate(low_gb=6, read_memory=lambda: 1.0, poll_s=0.05)
    mod.STOP.set()
    try:
        results = mod.run_files([Path("a"), Path("b")], lambda p: calls.append(p) or ("pass", 0, "", 0),
                                2, lambda _b: None, gate)
    finally:
        mod.STOP.clear()
    assert calls == [], f"started {calls} after the interrupt"
    assert all(r[0] == "fail" for r in results), results


def test_quiet_git_template_turns_auto_maintenance_off_and_restores_the_variable():
    import subprocess
    before = os.environ.get("GIT_TEMPLATE_DIR")
    with tempfile.TemporaryDirectory() as d, mod.quiet_git_template() as tpl:
        assert os.environ["GIT_TEMPLATE_DIR"] == str(tpl)
        repo = Path(d) / "r"
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        got = subprocess.run(["git", "-C", str(repo), "config", "--local", "maintenance.auto"],
                             capture_output=True, text=True).stdout.strip()
        assert got == "false", f"maintenance.auto is {got!r} in a repo the test created"
        assert (repo / ".git" / "info" / "exclude").is_file(), "tests write .git/info/exclude"
    assert os.environ.get("GIT_TEMPLATE_DIR") == before


def test_jobs_flag_parsing_and_default():
    assert mod._parse_args(["--serial"]).jobs == 1
    assert mod._parse_args(["--jobs", "3"]).jobs == 3
    assert mod.default_jobs(16) == 4 and mod.default_jobs(2) == 2
    assert mod.default_jobs(None) == 1
    with contextlib.redirect_stderr(io.StringIO()):
        try:
            mod._parse_args(["--jobs", "0"])
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("--jobs 0 was accepted")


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
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL  {t.__name__}: {e}")
            failed += 1
    print(f"\nTests: {passed} passed, 0 skipped, {failed} failed")
    sys.exit(1 if failed else 0)
