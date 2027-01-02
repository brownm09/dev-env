#!/usr/bin/env python3
"""run-hook-tests.py -- discover and run the dev-env hook/script test suite.

Discovers every ``claude/scripts/tests/test_*.py`` plus the bash self-tests
(``claude/scripts/tests/*.sh`` and ``claude/hooks/tests/*.sh``), runs each as a
subprocess, and reports pass / fail / skip. Exit code is 0 iff every test
passed; a *self-skip* -- a bash gate that prints a leading ``SKIP:`` line and
exits 0 because an optional tool (shellcheck, an authenticated gh) is absent --
counts as non-failing.

This is the engine behind ``.github/workflows/hook-tests.yml`` (windows-latest,
``pull_request``). It is equally runnable by hand:

    py -3 claude/scripts/run-hook-tests.py            # run the whole suite
    py -3 claude/scripts/run-hook-tests.py --list     # just list what would run
    py -3 claude/scripts/run-hook-tests.py --timeout 600
    py -3 claude/scripts/run-hook-tests.py --serial   # one file at a time, old order

**Parallelism** (``--jobs N``, dev-env#843): up to N test files run at once,
default the CPU count capped at 4; ``--serial`` is ``--jobs 1``. Each file's
lines are held until it finishes and printed whole, so they never interleave,
and the summary's counts and lists follow discovery order whatever the finish
order. A file that can't share the machine with others would go on a documented
serial list; none has needed one (three runs each way, dev-env#843). While free
memory is under ``LOW_MEMORY_GB``, files start one at a time (``MemoryGate``,
dev-env#1720), and every repo a test creates has git's automatic maintenance off
(``quiet_git_template``), cutting launches that a paging machine makes slow.

Discovery is glob-based on purpose: a new ``test_*.py`` or a new ``*.sh`` in
either dedicated test directory is picked up automatically, so the runner covers
tests that no hand-maintained list names, including every test added since the
``## Testing`` list stopped growing (dev-env#1309).
Python tests are named ``test_*.py`` (so the shared ``_hook_wiring.py`` helper is
never mistaken for a test); a leading underscore also excludes any future shared
``.sh`` helper.

**Runner-level skips** (``SKIP_TESTS``): a small, documented set of tests that
cannot run *faithfully* under a non-interactive CI runner. Skipping here does not
weaken the test -- run it locally on Windows instead. Currently only
``test_pyw_stdio.py`` (it spawns real ``pythonw.exe`` to probe Windows-subsystem
stdio behavior under parent-supplied pipes -- a GUI-subsystem probe that is
unreliable with no attached console; see the hook-reliability plan gotcha #7 and
the test's own docstring). This is distinct from a self-skip: a runner-skip never
launches the subprocess at all.

**Retries** (``--max-retries``, default 2): a test FILE that fails is re-run,
unmodified, up to N additional times before the suite counts it as a final
failure. This exists to absorb transient Windows-runner resource contention
(subprocess-spawn overhead, antivirus/indexer scanning of fresh temp files,
cumulative load from 85+ sequential subprocess-launching test files) without
masking a genuine code-level regression: a deterministically broken test fails
on every retry and is still reported FAIL after exhausting them (dev-env#994,
ADR-134). Retries are never applied to a self-skip -- ``run_with_retries`` only
re-attempts a ``"fail"`` status, by construction, never ``"pass"``/``"skip"``.
Every attempt is printed (a ``RETRY`` line per re-attempt); an eventual pass is
marked ``[retried Nx]`` and never silently folded into a plain ``PASS``. A retry
after a timeout gets twice the ``--timeout`` limit (``attempt_timeout``,
dev-env#1766): on a machine short of memory every file runs about ten times
slower, so a working file can outlast the first limit, while a hung one still
fails.

**TEMP per file** (dev-env#1781): each file runs with ``TEMP``, ``TMP`` and ``TMPDIR``
pointing at a fresh folder of its own, removed afterwards, so nothing a test leaves reaches
the machine's temp folder. A file that passes but leaves anything in that folder fails with a
``LEAKED TEMP ENTRIES`` line naming what it left; a failed file's leftovers are not counted.

**Test slot**: before running anything, the suite waits for a machine-wide test
slot (``_test_slot.py``, dev-env#1452, ADR-169), so several sessions on one host
don't run full suites at once. ``--list`` never waits; ``CLAUDE_TEST_SLOTS=0``
turns the limit off.

Pure helpers (``discover_python_tests`` / ``discover_bash_tests`` /
``runner_skip_reason`` / ``classify_result`` / ``run_with_retries``) are
unit-tested offline in ``tests/test_run_hook_tests.py``; the acceptance test for
the end-to-end runner is the first green CI run on the PR that adds it.
"""
from __future__ import annotations

import _winsubp  # noqa: F401  -- suppress console windows on Windows
import _test_slot
import argparse
import concurrent.futures
import contextlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

# repo root == .../claude/scripts/run-hook-tests.py -> parents[2]
REPO_ROOT = Path(__file__).resolve().parents[2]
# Both dedicated test directories. Python (`test_*.py`) and bash (`*.sh`) gates
# are discovered from the SAME set, so a test can never be silently missed by
# living in the "wrong" one -- e.g. a hook's Python test placed under
# claude/hooks/tests (which already hosts test-pre-push-lockfile.sh).
TESTS_DIRS = (
    REPO_ROOT / "claude" / "scripts" / "tests",
    REPO_ROOT / "claude" / "hooks" / "tests",
)

# Whole-file skips that cannot run faithfully in CI. Keyed by basename; the value
# is the human-readable reason printed in the summary. Keep this list tiny and
# documented -- every entry is a test that is still expected to pass *locally*.
SKIP_TESTS = {
    "test_pyw_stdio.py": (
        "spawns real pythonw.exe (pyw -3) to probe Windows-subsystem stdio "
        "behavior under parent-supplied pipes; that GUI-subsystem probe is "
        "unreliable on a non-interactive CI runner (no attached console). "
        "Run locally: py -3 claude/scripts/tests/test_pyw_stdio.py"
    ),
}

# A self-skipping bash gate prints a leading "SKIP:" line and exits 0. This is the
# whole-gate skip signal (a gate that self-skips one optional sub-check but still
# runs must NOT print "SKIP:" -- it would be mislabeled a whole-file skip). It can
# never mask a *failure*: exit 0 is required, and classify_result checks the exit
# code first.
_SELF_SKIP_RE = re.compile(r"(?m)^\s*SKIP:")

DEFAULT_TIMEOUT_SECONDS = 300
DEFAULT_MAX_RETRIES = 2
# A retry after a timeout gets this many times the limit (dev-env#1766, ADR-134 Amendment 3).
TIMEOUT_RETRY_FACTOR = 2
_TIMEOUT_MARKER = "TIMEOUT after "
# The issue's cap (dev-env#843): a test file can itself launch dozens of processes.
MAX_DEFAULT_JOBS = 4
# Below this much free memory, files start one at a time (dev-env#1720). It is the test
# slot's per-suite figure (``GB_PER_SLOT``), set from load flakes recorded with up to
# 4.5 GB free; a paging machine makes every git launch 30 to 150 times slower.
LOW_MEMORY_GB = _test_slot.GB_PER_SLOT
# How often a file held by the memory gate reads free memory again.
MEMORY_POLL_SECONDS = 5
READ_MEMORY = _test_slot.available_memory_gb
# Held for every line printed while files run, so two files' output never interleaves.
PRINT_LOCK = threading.Lock()
# Set when the run is interrupted, so a worker starts no further retry.
STOP = threading.Event()


class MemoryGate:
    """Lets a test file start alongside others only while free memory is at least ``low_gb``
    (dev-env#1720). On a paging machine every git launch is many times slower, and files
    running side by side make it worse, so a short machine runs the suite one file at a time
    until memory recovers. Memory is read again every ``poll_s`` while a file waits; memory
    that can't be read never holds a file. ``notify`` gets one line the first time it holds."""

    def __init__(self, low_gb=LOW_MEMORY_GB, read_memory=None, poll_s=MEMORY_POLL_SECONDS, notify=None):
        self._low_gb, self._poll, self._notify = low_gb, poll_s, notify
        self._read = read_memory or READ_MEMORY
        self._cond = threading.Condition()
        self._running = 0
        self._told = False

    @contextlib.contextmanager
    def slot(self):
        with self._cond:
            while self._running:
                free = self._read()
                if free is None or free >= self._low_gb:
                    break
                if not self._told and self._notify:
                    self._told = True
                    self._notify(
                        f"Free memory is {free:.1f} GB, under {self._low_gb} GB: starting one test "
                        "file at a time until it recovers (dev-env#1720)."
                    )
                self._cond.wait(self._poll)
            self._running += 1
        try:
            yield
        finally:
            with self._cond:
                self._running -= 1
                self._cond.notify_all()


@contextlib.contextmanager
def quiet_git_template():
    """Point ``GIT_TEMPLATE_DIR`` at a template whose config turns git's automatic maintenance
    off, for every repo a test creates (dev-env#1720). After a commit, fetch or push git
    otherwise launches ``git maintenance run --auto``, which does nothing for a throwaway
    repo: 8 to 15 percent of the git launches in the git-heavy files. The template keeps an
    ``info/exclude`` and a ``hooks/`` folder, which tests write to. Restores the variable after."""
    before = os.environ.get("GIT_TEMPLATE_DIR")
    with tempfile.TemporaryDirectory(prefix="run-hook-tests-git-template-") as tpl:
        root = Path(tpl)
        (root / "config").write_text("[maintenance]\n\tauto = false\n[gc]\n\tauto = 0\n", encoding="utf-8")
        (root / "info").mkdir()
        (root / "info" / "exclude").write_text("", encoding="utf-8")
        (root / "hooks").mkdir()
        os.environ["GIT_TEMPLATE_DIR"] = tpl
        try:
            yield root
        finally:
            if before is None:
                os.environ.pop("GIT_TEMPLATE_DIR", None)
            else:
                os.environ["GIT_TEMPLATE_DIR"] = before


def _discover(dirs, pattern, name_ok):
    """Sorted files matching ``pattern`` across ``dirs`` (non-recursive).

    Both dedicated test directories are searched so a test is never silently
    missed by directory asymmetry. Deduplicated by resolved path in case the
    dirs ever overlap; sorted by ``(name, path)`` for deterministic ordering.
    """
    found = {}
    for d in dirs:
        if not d.is_dir():
            continue
        for p in d.glob(pattern):
            if p.is_file() and name_ok(p.name):
                found.setdefault(p.resolve(), p)
    return sorted(found.values(), key=lambda p: (p.name, str(p)))


def discover_python_tests(dirs):
    """Sorted ``test_*.py`` files across the given dedicated test directories.

    The ``test_`` prefix is the naming convention every Python test in the repo
    follows, and it deliberately excludes shared helpers like ``_hook_wiring.py``.
    Searched across *both* test dirs (mirroring ``discover_bash_tests``) so a
    Python test under either is always run.
    """
    return _discover(dirs, "test_*.py", lambda _n: True)


def discover_bash_tests(dirs):
    """Sorted ``*.sh`` files across the given dedicated test directories.

    Every ``.sh`` in these directories is a test/gate by convention. A leading
    underscore is excluded so a future shared ``_helper.sh`` would not be run as a
    test.
    """
    return _discover(dirs, "*.sh", lambda n: not n.startswith("_"))


def runner_skip_reason(path: Path):
    """Return the runner-skip reason for ``path`` (by basename), or ``None``."""
    return SKIP_TESTS.get(path.name)


def suite_discovery_error(py_tests):
    """Error message if discovery found no Python tests, else ``None``.

    A CI gate whose whole purpose is to run the suite must never report success
    while running nothing. Zero Python tests means a broken ``REPO_ROOT`` (a
    moved script -> wrong ``parents[2]``) or a renamed/relocated test dir; the
    repo always has 50+ ``test_*.py``. Guarding on the Python set (bash tests can
    legitimately be absent in a stripped checkout) turns that silent-green hole
    into a loud failure.
    """
    if not py_tests:
        return (
            "discovered 0 Python test files under "
            f"{', '.join(str(d) for d in TESTS_DIRS)} -- REPO_ROOT or the test "
            "glob is broken; refusing to report success on an empty suite"
        )
    return None


def classify_result(returncode: int, output: str) -> str:
    """Map a finished subprocess to ``"pass"`` / ``"skip"`` / ``"fail"``.

    Non-zero exit is always a fail. On a clean (exit-0) run, a leading
    ``SKIP:`` line means the test self-skipped for a missing optional tool --
    non-failing, but reported distinctly so an environment gap is visible rather
    than silently counted as a pass.
    """
    if returncode != 0:
        return "fail"
    if _SELF_SKIP_RE.search(output or ""):
        return "skip"
    return "pass"


def is_wsl_launcher(bash_path, system_root) -> bool:
    """True if ``bash_path`` is Windows' WSL launcher, not Git Bash (dev-env#887).

    PowerShell's PATH puts ``%SystemRoot%\\System32`` ahead of Git, so
    ``shutil.which("bash")`` there finds ``System32\\bash.exe`` (or the
    ``WindowsApps`` alias), which runs the tests inside a Linux distro, or fails
    with ``execvpe(/bin/bash) failed`` when none is installed.
    """
    parent = os.path.normcase(os.path.dirname(os.path.abspath(bash_path)))
    if "windowsapps" in parent.split(os.sep):
        return True
    return bool(system_root) and parent in {
        os.path.normcase(os.path.join(system_root, sub)) for sub in ("System32", "Sysnative")
    }


def resolve_bash(which, exists, system_root, program_files):
    """Path of the bash to run ``.sh`` tests with, or ``None`` (dev-env#887).

    ``which`` is ``shutil.which``-shaped and ``exists`` is ``os.path.isfile``-shaped,
    so the logic is testable without the host's PATH. Outside Windows (no
    ``system_root``) PATH's bash is used as-is. On Windows, PATH's bash is used
    unless it is the WSL launcher; then Git Bash is found next to the ``git`` on
    PATH, else under ``program_files``. ``bin/bash.exe`` comes first: unlike
    ``usr/bin/bash.exe`` it puts Git's tools on PATH, as CI's bash does.
    """
    found = which("bash")
    if not system_root:
        return found
    if found and not is_wsl_launcher(found, system_root):
        return found
    roots = []
    git = which("git")
    if git:
        # <root>\cmd\git.exe, <root>\bin\git.exe or <root>\mingw64\bin\git.exe
        roots += list(Path(os.path.abspath(git)).parents)[:3]
    if program_files:
        roots.append(Path(program_files) / "Git")
    for root in roots:
        for rel in (("bin", "bash.exe"), ("usr", "bin", "bash.exe")):
            candidate = root.joinpath(*rel)
            if exists(str(candidate)):
                return str(candidate)
    return None


_TESTS_SUMMARY_RE = re.compile(
    r"(?m)^(?:Tests:\s*\d+ passed,\s*(\d+) skipped|OK \([^)\n]*?skipped=(\d+))"
)


def case_skips(output: str) -> int:
    """Skipped *cases* a passing file reports in its own summary line.

    A file that skips one platform-gated case but passes the rest is a ``pass``
    (see ``classify_result``), so the suite would otherwise print a plain ``PASS``
    and a degraded run would look identical to a full one (Test Integrity Rule 2,
    dev-env#1728). Reads the LAST ``Tests: N passed, K skipped`` line, or a
    unittest ``OK (skipped=K)`` line; ``0`` when there is none or it carries no
    skipped figure (bash gates print ``Tests: N passed, N failed``).
    """
    matches = _TESTS_SUMMARY_RE.findall(output or "")
    return int(next(g for g in matches[-1] if g)) if matches else 0


def _command_for(path: Path, bash_bin):
    """Argv to run one test file, or ``None`` if its interpreter is unavailable."""
    if path.suffix == ".py":
        return [sys.executable, str(path)]
    if path.suffix == ".sh":
        if not bash_bin:
            return None
        return [bash_bin, str(path)]
    return None


_TEMP_VARS = ("TMPDIR", "TEMP", "TMP")
_LEAK_MARKER = "LEAKED TEMP ENTRIES"


def _remove_tree(path) -> None:
    """Best-effort rmtree that also clears git's read-only object files (dev-env#1749)."""
    def clear_readonly(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass
    hook = "onexc" if sys.version_info >= (3, 12) else "onerror"
    shutil.rmtree(path, **{hook: clear_readonly})


def leak_report(entries) -> str:
    """The lines a passing file's output gets when it left ``entries`` in its TEMP folder."""
    names = ", ".join(entries)
    return (f"\n{_LEAK_MARKER}: the file passed but left {len(entries)} entr"
            f"{'y' if len(entries) == 1 else 'ies'} in the TEMP folder the runner gave it: {names}. "
            "Make each test remove every folder and file it creates, including those its "
            "child processes create (dev-env#1781).\n")


def check_temp_leaks(status: str, output: str, temp_dir) -> "tuple[str, str]":
    """A file that did not fail must leave its TEMP folder empty (dev-env#1781). A failed
    file's leftovers are not counted: a test that stops early may skip its cleanup."""
    if status == "fail":
        return status, output
    leaked = sorted(os.listdir(temp_dir))
    if not leaked:
        return status, output
    return "fail", output + leak_report(leaked)


def _run_one(path: Path, bash_bin, timeout: int):
    """Run one test file with TEMP, TMP and TMPDIR pointing at a folder of its own, which is
    removed afterwards; leftovers in it fail a passing file. Returns ``(status, seconds,
    output)``."""
    cmd = _command_for(path, bash_bin)
    if cmd is None:
        return "skip", 0.0, "SKIP: no usable bash interpreter (see the WARNING above)"
    temp_dir = tempfile.mkdtemp(prefix="run-hook-tests-temp-")
    try:
        status, elapsed, output = _run_in(cmd, timeout, temp_dir)
        status, output = check_temp_leaks(status, output, temp_dir)
    finally:
        _remove_tree(temp_dir)
    if os.path.exists(temp_dir):
        output += (f"\nCould not remove {temp_dir}: a process this file started may still hold "
                   "it. This doesn't change the file's result; make the test stop what it "
                   "starts, and delete the folder once that process ends (dev-env#1781).\n")
    return status, elapsed, output


def _run_in(cmd, timeout: int, temp_dir):
    env = dict(os.environ)
    env.update({name: temp_dir for name in _TEMP_VARS})
    env["CLAUDE_RECLAIM_SWEEP"] = "off"  # no test may sweep the real machine (dev-env#1881)
    start = time.monotonic()
    try:
        # Deliberate encoding tradeoff: capture as utf-8/replace so a chatty test
        # can never crash the capture, and DON'T force the child's stdio encoding
        # (no PYTHONUTF8/PYTHONIOENCODING) -- that would perturb the cp1252 runtime
        # several tests assert against. A Windows Python child writes its pipe in
        # cp1252, so a non-ASCII byte in a *failing* test's dump may render as
        # U+FFFD; harmless, since classification is exit-code-based and the SKIP
        # marker is ASCII. `timeout` kills only the direct child, not any
        # grandchildren it spawned (no Windows process-group kill); acceptable
        # because CI job teardown reaps everything at timeout-minutes.
        proc = subprocess.run(
            cmd,
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        elapsed = time.monotonic() - start
        output = (proc.stdout or "") + (proc.stderr or "")
        return classify_result(proc.returncode, output), elapsed, output
    except subprocess.TimeoutExpired as exc:
        elapsed = time.monotonic() - start
        partial = ""
        if exc.stdout:
            partial += exc.stdout if isinstance(exc.stdout, str) else exc.stdout.decode("utf-8", "replace")
        if exc.stderr:
            partial += exc.stderr if isinstance(exc.stderr, str) else exc.stderr.decode("utf-8", "replace")
        return "fail", elapsed, f"{_TIMEOUT_MARKER}{timeout}s\n{partial}"
    except OSError as exc:
        # dev-env#994 / PR review: a severe manifestation of the exact Windows
        # resource contention run_with_retries exists to absorb is a spawn-time
        # OSError (e.g. WinError 1450 "Insufficient system resources") rather
        # than a slow-but-successful run -- subprocess.run() can raise this
        # BEFORE returning a CompletedProcess at all. Left uncaught, this
        # exception would propagate through run_with_retries' run_one() call
        # and crash main() entirely (past the top-level KeyboardInterrupt-only
        # guard), aborting the whole suite instead of failing (and letting
        # run_with_retries retry) just this one file. Converting it to a
        # normal "fail" status is what makes it retriable like any other
        # failure -- the retry mechanism's whole point.
        elapsed = time.monotonic() - start
        return "fail", elapsed, f"OSError launching subprocess: {exc}"


def attempt_timeout(base: int, previous_output) -> int:
    """The limit for the next attempt: ``base``, or ``TIMEOUT_RETRY_FACTOR`` times it when the
    previous attempt timed out. On a machine short of memory every file runs about ten times
    slower, so a file that works can outlast ``base``; a file that hangs still fails, and pays
    the longer limit once per retry (dev-env#1766)."""
    if previous_output is not None and previous_output.startswith(_TIMEOUT_MARKER):
        return base * TIMEOUT_RETRY_FACTOR
    return base


def run_with_retries(run_one, max_retries: int, on_attempt=None):
    """Call ``run_one()`` up to ``1 + max_retries`` times; stop at the first
    non-"fail" status. Returns ``(status, elapsed, output, retries_used)``.

    ``run_one`` is a zero-arg callable returning the same ``(status, elapsed,
    output)`` shape as ``_run_one`` -- the real call site passes a closure
    over ``_run_one(path, bash_bin, timeout)``. Only ``"fail"``
    is ever retried: ``"pass"`` and ``"skip"`` return immediately with
    ``retries_used == 0`` on the very first attempt, by construction (the loop
    only continues when the just-run attempt's status is exactly "fail") --
    this is the mechanical guarantee that a self-skip is never re-attempted,
    not a special case bolted on top.

    ``elapsed``/``output`` in the return value are always the FINAL attempt's:
    an eventual pass' output must not be contaminated by an earlier failed
    attempt's, and a final fail's dumped output must be the one that actually
    explains the final, reported failure -- not diluted by an earlier attempt.

    ``retries_used`` counts additional attempts beyond the first (0 == passed
    or skipped on the first try; N == N extra attempts were made after the
    first, for a total of N+1 calls to ``run_one``).

    ``on_attempt``, if given, is called after EVERY attempt (including the
    first and the last) as ``on_attempt(attempt_index, status, elapsed,
    output, is_final)`` -- 0-based ``attempt_index``, ``is_final`` True on the
    attempt whose result this function returns. It is a pure notification
    hook with no return value and no effect on the retry decision, so the
    loop's control flow here stays a function of only ``run_one``'s return
    values and ``max_retries`` -- callers that want live per-attempt output
    (main()'s RETRY line) supply a printing callback; the unit tests pass
    none and assert only the returned tuple.
    """
    attempt = 0
    while True:
        status, elapsed, output = run_one()
        # STOP: the run was interrupted, so a failure is final (dev-env#843).
        is_final = status != "fail" or attempt >= max_retries or STOP.is_set()
        if on_attempt is not None:
            on_attempt(attempt, status, elapsed, output, is_final)
        if is_final:
            return status, elapsed, output, attempt
        attempt += 1


def run_file(path: Path, bash_bin, timeout: int, max_retries: int, on_attempt=None):
    """Run one file with retries; a retry after a timeout gets ``attempt_timeout``'s longer
    limit. Returns ``(status, seconds over all attempts, final output, retries_used)``."""
    times = []
    last_output = [None]

    def runner():
        result = _run_one(path, bash_bin, attempt_timeout(timeout, last_output[0]))
        times.append(result[1])
        last_output[0] = result[2]
        return result

    status, _last, output, retries_used = run_with_retries(runner, max_retries, on_attempt)
    # Report the time over all attempts, so a retried file doesn't look fast (dev-env#1617).
    return status, sum(times), output, retries_used


def _parse_args(argv):
    ap = argparse.ArgumentParser(
        description="Discover and run the dev-env hook/script test suite."
    )
    ap.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"Per-test timeout in seconds (default {DEFAULT_TIMEOUT_SECONDS}).",
    )
    ap.add_argument(
        "--max-retries",
        type=int,
        default=DEFAULT_MAX_RETRIES,
        help=(
            "Re-run a failing test file up to N additional times before "
            f"counting it as a final failure (default {DEFAULT_MAX_RETRIES}; "
            "0 disables retries). Never applied to a self-skip."
        ),
    )
    ap.add_argument(
        "--list",
        action="store_true",
        help="List the tests that would run (and any runner-skips), then exit.",
    )
    ap.add_argument(
        "--jobs",
        type=int,
        default=default_jobs(os.cpu_count()),
        help=(
            "Run up to N test files at once (default: the CPU count, at most "
            f"{MAX_DEFAULT_JOBS})."
        ),
    )
    ap.add_argument(
        "--serial",
        action="store_true",
        help="Run one file at a time in discovery order; the same as --jobs 1.",
    )
    args = ap.parse_args(argv)
    if args.serial:
        args.jobs = 1
    if args.jobs < 1:
        ap.error("--jobs must be at least 1")
    return args


def default_jobs(cpu_count) -> int:
    """Default ``--jobs``: the CPU count, at most ``MAX_DEFAULT_JOBS``, at least 1."""
    return max(1, min(cpu_count or 1, MAX_DEFAULT_JOBS))


def _make_stdout_crash_proof():
    """Ensure printing captured test output never crashes the runner.

    On Windows/CI the runner's own stdout defaults to cp1252; a failing test's
    captured output can contain bytes that decoded (errors="replace") to U+FFFD
    or other non-cp1252 characters. Printing those to a cp1252 stream raises
    ``UnicodeEncodeError``, which would abort the runner mid-suite and mask every
    later test. Reconfiguring to UTF-8/replace makes the runner's *own* output
    robust; it does NOT touch the test subprocesses' stdio, which keep their
    native (cp1252) encoding via their pipes -- the runtime the tests target.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):  # not a reconfigurable TextIOWrapper
            pass


def main(argv=None) -> int:
    _make_stdout_crash_proof()
    # A cloud session exports this for every command (dev-env#1409); inherited by a test, it
    # outranks the home or per-hook override the test sets.
    os.environ.pop("DEV_ENV_JOURNAL_PATH", None)
    args = _parse_args(argv)
    bash_bin = resolve_bash(
        shutil.which,
        os.path.isfile,
        os.environ.get("SystemRoot") if os.name == "nt" else None,
        os.environ.get("ProgramFiles"),
    )

    py_tests = discover_python_tests(TESTS_DIRS)
    sh_tests = discover_bash_tests(TESTS_DIRS)
    all_tests = py_tests + sh_tests

    runner_skipped = [p for p in all_tests if runner_skip_reason(p)]
    to_run = [p for p in all_tests if not runner_skip_reason(p)]

    print(
        f"Discovered {len(py_tests)} Python + {len(sh_tests)} bash test files "
        f"({len(runner_skipped)} on the runner's skip list).",
        flush=True,
    )
    discovery_error = suite_discovery_error(py_tests)
    if discovery_error:
        print(f"ERROR: {discovery_error}", flush=True)
        return 1
    if bash_bin is None and sh_tests:
        print(
            "WARNING: no usable bash (none on PATH, or only the WSL launcher and no "
            "Git Bash found) -- bash tests will be skipped.",
            flush=True,
        )
    elif sh_tests:
        print(f"bash: {bash_bin}", flush=True)

    if args.list:
        for p in to_run:
            print(f"  run   {p.name}")
        for p in runner_skipped:
            print(f"  skip  {p.name}  (runner's skip list: {runner_skip_reason(p)})")
        return 0

    # Wait for a machine-wide test slot so concurrent sessions' suites don't
    # overload the host (dev-env#1452, ADR-169).
    with _test_slot.hold_slot(f"{REPO_ROOT.name}: run-hook-tests.py"), quiet_git_template():
        code = _run_suite(args, bash_bin, to_run, runner_skipped)
        _test_slot.record_exit(code)
        return code


def retried_label(retries_used) -> str:
    """The one wording for a retry count, on a file's line and in ``Retried:`` alike."""
    return f"[retried {retries_used}x]"


def result_block(name, status, elapsed, output, retries_used) -> str:
    """The lines one finished test file prints, as one string (no trailing newline).

    ``elapsed`` is the file's time over all its attempts; a retried file says so
    (dev-env#1617), since its ``RETRY`` lines show each failed attempt's own time.
    """
    if retries_used:
        timing = f"({elapsed:5.1f}s, all {retries_used + 1} attempts)  {retried_label(retries_used)}"
    else:
        timing = f"({elapsed:5.1f}s)"
    if status == "pass":
        n_case_skips = case_skips(output)
        skip_suffix = f"  [{n_case_skips} case(s) skipped]" if n_case_skips else ""
        return f"PASS  {name:<42}  {timing}{skip_suffix}"
    if status == "skip":
        lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
        first = next((ln for ln in lines if ln.startswith("SKIP:")), lines[0] if lines else "SKIP")
        return f"SKIP  {name:<42}  (not runnable here: {first})"
    # A leak fails a file whose own output ends in OK, so the FAIL line says why (dev-env#1781).
    leak = "  [left files or folders in TEMP]" if f"{_LEAK_MARKER}:" in (output or "") else ""
    lines = [f"FAIL  {name:<42}  {timing}{leak}", "      " + "-" * 66]
    lines += [f"      | {line}" for line in (output or "").rstrip().splitlines()]
    lines.append("      " + "-" * 66)
    return "\n".join(lines)


def run_files(paths, run_file, jobs: int, emit, gate=None):
    """Run ``run_file(path)`` for every path, ``jobs`` at a time, and return the
    results in ``paths`` order whatever order they finish in (dev-env#843).

    ``run_file`` returns ``(status, elapsed, output, retries_used)``. ``emit`` is
    called once per finished file with its whole ``result_block``, under
    ``PRINT_LOCK``, so two files' lines never interleave. Threads are enough: each test is its own
    subprocess, and the threads only wait on it. ``jobs`` of 1 is the old serial
    run, in discovery order. A ``gate`` (``MemoryGate``) decides when each file may start.
    """
    def _one(path):
        with gate.slot() if gate else contextlib.nullcontext():
            # A file held by the gate when Ctrl-C came is past map's cancelling; don't start it.
            result = ("fail", 0.0, "not run: the run was interrupted", 0) if STOP.is_set() else run_file(path)
        with PRINT_LOCK:
            emit(result_block(path.name, *result))
        return result

    if jobs <= 1:
        return [_one(p) for p in paths]
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        try:
            return list(pool.map(_one, paths))
        except BaseException:
            # Ctrl-C reaches only this thread. map cancels the queued files, but
            # leaving the pool waits for the running ones, whose workers would
            # retry the files the interrupt killed. STOP ends those retries.
            STOP.set()
            raise


def _run_suite(args, bash_bin, to_run, runner_skipped) -> int:
    """Run every discovered test and print the summary; returns the exit code."""
    passed = failed = skipped = 0
    failures = []
    flaky = []               # [(name, retries_used)] -- passed only after >=1 retry
    hard_failed_retried = []  # [(name, retries_used)] -- still failing after exhausting retries
    case_skip_files = []     # [(name, n)] -- passed, but skipped n platform-gated cases
    suite_start = time.monotonic()

    for p in runner_skipped:
        print(f"SKIP  {p.name:<42}  (runner's skip list: {runner_skip_reason(p)})", flush=True)
        skipped += 1

    def _make_on_attempt(name):
        def _cb(attempt_index, status, elapsed, output, is_final):
            if is_final:
                return
            with PRINT_LOCK:
                print(
                    f"RETRY {name:<42}  (attempt {attempt_index + 1} failed, "
                    f"{elapsed:5.1f}s; retrying)",
                    flush=True,
                )
        return _cb

    def _run_file(p):
        return run_file(p, bash_bin, args.timeout, args.max_retries, _make_on_attempt(p.name))

    if args.jobs > 1:
        print(
            f"Running {args.jobs} test files at a time; each prints when it finishes, "
            "and the Failed: and Retried: lists keep discovery order.",
            flush=True,
        )
    def _notify(line):
        with PRINT_LOCK:
            print(line, flush=True)

    gate = MemoryGate(notify=_notify) if args.jobs > 1 else None
    results = run_files(to_run, _run_file, args.jobs, lambda block: print(block, flush=True), gate)
    # Counted in discovery order, so the summary's lists don't depend on finish order.
    for p, (status, _elapsed, output, retries_used) in zip(to_run, results):
        if status == "pass":
            n_case_skips = case_skips(output)
            passed += 1
            if n_case_skips:
                case_skip_files.append((p.name, n_case_skips))
            if retries_used:
                flaky.append((p.name, retries_used))
        elif status == "skip":
            skipped += 1
        else:  # fail
            failed += 1
            failures.append(p.name)
            if retries_used:
                hard_failed_retried.append((p.name, retries_used))

    total = time.monotonic() - suite_start
    print("", flush=True)
    # One count line, labelled, not a "Suite:" line repeating it (dev-env#1617).
    print(
        "Summary (counts are test files, each by its final result; the time is the "
        "whole run's; a PR body quotes the Tests: line):",
        flush=True,
    )
    # The CLAUDE.md test-integrity summary shape for PR-body use (ADR-029).
    # Byte-for-byte unchanged in format from before retries existed -- counts
    # are FINAL status only, so a flaky-but-passed file still counts as passed
    # and a hard-failed-after-retries file still counts as failed here.
    print(f"Tests: {passed} passed, {skipped} skipped, {failed} failed ({total:.1f}s)", flush=True)
    if case_skip_files:
        # Not folded into the Tests: line above (its shape is pinned and counts
        # FILES); a separate line keeps degraded-but-passing files visible.
        total_case_skips = sum(n for _, n in case_skip_files)
        detail = ", ".join(f"{name} ({n})" for name, n in case_skip_files)
        print(f"Case skips: {total_case_skips} across passing files: {detail}", flush=True)
    if failures:
        print("Failed: " + ", ".join(failures), flush=True)
    if flaky or hard_failed_retried:
        flaky_str = ", ".join(f"{n} {retried_label(r)}" for n, r in flaky) or "none"
        hard_str = ", ".join(f"{n} {retried_label(r)}" for n, r in hard_failed_retried) or "none"
        print(f"Retried: flaky-passed={flaky_str}  hard-failed={hard_str}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
