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

``main`` / ``_run_one`` (which shell out) are not covered here -- the end-to-end
acceptance test for the runner is the first green CI run on the PR that adds it,
per ADR-103's Enforcement & migration section (the same pure-helper convention as
the rest of this suite).

Run: py -3 claude/scripts/tests/test_run_hook_tests.py
"""
import contextlib
import importlib.util
import io
import os
import sys
import tempfile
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
