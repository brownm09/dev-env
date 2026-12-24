#!/usr/bin/env python3
"""No test cleans up with a plain rmtree(..., ignore_errors=True) (dev-env#1749).

Required when adding or changing any Python file in claude/scripts/tests or claude/hooks/tests.
Run: py -3 claude/scripts/tests/test_no_ignore_errors_rmtree.py

Git writes its object files read-only. On Windows shutil.rmtree can't unlink them, and
ignore_errors=True hides that, so every throwaway repo a test made stayed in %TEMP%: about 950
folders from one test file on one machine (dev-env#1716). Use _throwaway_repo._rmtree(path,
ignore_errors=True) instead, which clears the read-only bit first.

The check parses each file and flags a call to a function named exactly ``rmtree`` (shutil.rmtree,
or rmtree imported from shutil) whose ignore_errors is True, by keyword or as the second positional
argument. Calls to a helper with another name, such as _rmtree, pass. Its known-bad and known-good
fixtures are below; origin/main before this check had 47 such calls in 14 test files.
"""
import ast
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCANNED = [REPO / "claude" / "scripts" / "tests", REPO / "claude" / "hooks" / "tests"]


def _is_true(node) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def offending_calls(source: str, filename: str = "<string>") -> "list[int]":
    """Line numbers of rmtree calls that ignore errors."""
    lines = []
    for node in ast.walk(ast.parse(source, filename)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if name != "rmtree":
            continue
        by_keyword = any(k.arg == "ignore_errors" and _is_true(k.value) for k in node.keywords)
        by_position = len(node.args) >= 2 and _is_true(node.args[1])
        if by_keyword or by_position:
            lines.append(node.lineno)
    return lines


KNOWN_BAD = [
    "import shutil\nshutil.rmtree(p, ignore_errors=True)\n",
    "import shutil\nshutil.rmtree(\n    p,\n    ignore_errors=True,\n)\n",
    "import shutil\nshutil.rmtree(p, True)\n",
    "from shutil import rmtree\nrmtree(p, ignore_errors=True)\n",
    "import shutil\natexit.register(lambda: [shutil.rmtree(d, ignore_errors=True) for d in ds])\n",
]
KNOWN_GOOD = [
    "from _throwaway_repo import _rmtree\n_rmtree(p, ignore_errors=True)\n",
    "import shutil\nshutil.rmtree(p)\n",
    "import shutil\nshutil.rmtree(p, ignore_errors=False)\n",
    "import shutil\nshutil.rmtree(p, onexc=handler)\n",
    "# shutil.rmtree(p, ignore_errors=True) in a comment\nx = 'shutil.rmtree(p, ignore_errors=True)'\n",
]


def test_every_known_bad_call_is_flagged():
    for src in KNOWN_BAD:
        assert offending_calls(src), f"not flagged: {src!r}"


def test_no_known_good_call_is_flagged():
    for src in KNOWN_GOOD:
        assert not offending_calls(src), f"flagged: {src!r}"


def test_the_scan_reads_files():
    files = [f for d in SCANNED for f in sorted(d.glob("*.py"))]
    assert len(files) > 100, f"only {len(files)} Python files found under {SCANNED}"


def test_no_test_file_ignores_rmtree_errors():
    found = []
    for directory in SCANNED:
        for path in sorted(directory.glob("*.py")):
            source = path.read_text(encoding="utf-8")
            for line in offending_calls(source, str(path)):
                found.append(f"{path.relative_to(REPO).as_posix()}:{line}")
    assert not found, (
        "rmtree(..., ignore_errors=True) leaves git's read-only files in %TEMP% on Windows; "
        "use _throwaway_repo._rmtree(path, ignore_errors=True):\n  " + "\n  ".join(found)
    )


def main() -> int:
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS: {name}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL: {name}: {e}")
    print()
    print(f"Tests: {len(tests) - failed} passed, 0 skipped, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
