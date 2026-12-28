#!/usr/bin/env python3
"""No test cleans up with a plain rmtree(..., ignore_errors=True) (dev-env#1749).

Required when adding or changing any Python file in claude/scripts/tests or claude/hooks/tests.
Run: py -3 claude/scripts/tests/test_no_ignore_errors_rmtree.py

Git writes its object files read-only. On Windows shutil.rmtree can't unlink them, and
ignore_errors=True hides that, so every throwaway repo a test made stayed in %TEMP%: about 950
folders from one test file on one machine (dev-env#1716). Use _rmtree_readonly.rmtree_readonly(path,
ignore_errors=True) instead, which clears the read-only bit first (dev-env#1783).

The check parses each file and flags a call to a function named exactly ``rmtree`` (shutil.rmtree,
or rmtree imported from shutil) whose ignore_errors is True, by keyword or as the second positional
argument. It also flags a call that is handed ``rmtree`` itself with ``ignore_errors=True``, as in
``addCleanup(shutil.rmtree, d, ignore_errors=True)`` or ``atexit.register(...)``. Calls to a
helper with another name, such as rmtree_readonly, pass. On origin/main before this check: 45 direct calls
in 14 test files, plus 4 handed-over ones.

Not covered: ``ignore_errors`` passed as a variable or through ``**kwargs``, and an ``onerror=`` or
``onexc=`` handler that swallows everything (``rmtree_readonly`` itself uses ``onexc``, so a handler can't
be judged from the call). claude/hooks/tests holds no Python file today; it is scanned so one
added there is covered.
"""
import ast
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCANNED = [REPO / "claude" / "scripts" / "tests", REPO / "claude" / "hooks" / "tests"]


def _is_true(node) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _name(node):
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)


def offending_calls(source: str, filename: str = "<string>") -> "list[int]":
    """Line numbers of rmtree calls that ignore errors."""
    lines = []
    for node in ast.walk(ast.parse(source, filename)):
        if not isinstance(node, ast.Call):
            continue
        by_keyword = any(k.arg == "ignore_errors" and _is_true(k.value) for k in node.keywords)
        if _name(node.func) == "rmtree":
            if by_keyword or (len(node.args) >= 2 and _is_true(node.args[1])):
                lines.append(node.lineno)
        elif by_keyword and any(_name(a) == "rmtree" for a in node.args):
            lines.append(node.lineno)
    return lines


KNOWN_BAD = [
    "import shutil\nshutil.rmtree(p, ignore_errors=True)\n",
    "import shutil\nshutil.rmtree(\n    p,\n    ignore_errors=True,\n)\n",
    "import shutil\nshutil.rmtree(p, True)\n",
    "from shutil import rmtree\nrmtree(p, ignore_errors=True)\n",
    "import shutil\natexit.register(lambda: [shutil.rmtree(d, ignore_errors=True) for d in ds])\n",
    "import shutil\nself.addCleanup(shutil.rmtree, d, ignore_errors=True)\n",
    "import shutil\natexit.register(shutil.rmtree, p, ignore_errors=True)\n",
]
KNOWN_GOOD = [
    "from _rmtree_readonly import rmtree_readonly\nrmtree_readonly(p, ignore_errors=True)\n",
    "from _rmtree_readonly import rmtree_readonly\natexit.register(rmtree_readonly, p, ignore_errors=True)\n",
    "from _throwaway_repo import _rmtree\n_rmtree(p, ignore_errors=True)\n",
    "import shutil\nshutil.rmtree(p)\n",
    "import shutil\nshutil.rmtree(p, ignore_errors=False)\n",
    "import shutil\nshutil.rmtree(p, onexc=handler)\n",
    "# shutil.rmtree(p, ignore_errors=True) in a comment\nx = 'shutil.rmtree(p, ignore_errors=True)'\n",
    "from _throwaway_repo import _rmtree\nself.addCleanup(_rmtree, d, ignore_errors=True)\n",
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
            rel = path.relative_to(REPO).as_posix()
            try:
                lines = offending_calls(path.read_text(encoding="utf-8"), str(path))
            except (SyntaxError, UnicodeDecodeError) as exc:
                found.append(f"{rel}: could not be parsed ({type(exc).__name__}: {exc})")
                continue
            found.extend(f"{rel}:{line}" for line in lines)
    assert not found, (
        "rmtree(..., ignore_errors=True) leaves git's read-only files in %TEMP% on Windows; "
        "use _rmtree_readonly.rmtree_readonly(path, ignore_errors=True):\n  " + "\n  ".join(found)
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
