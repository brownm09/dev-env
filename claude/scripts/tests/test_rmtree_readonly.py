#!/usr/bin/env python3
"""Tests for _rmtree_readonly.py, the one test-cleanup rmtree (dev-env#1749, dev-env#1783).
Required when changing claude/scripts/tests/_rmtree_readonly.py.
Run: py -3 claude/scripts/tests/test_rmtree_readonly.py

Pins: a tree holding a read-only file, as git writes its objects, is removed; a file that still
can't be removed raises by default, and with ignore_errors is left and named on stderr; and
_throwaway_repo._rmtree is the same function, so its importers get every fix.
"""
import contextlib
import io
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _throwaway_repo  # noqa: E402
from _rmtree_readonly import rmtree_readonly  # noqa: E402


def _tree_with_readonly_file(test):
    """A tree like a git object store, removed best-effort after the test even if it fails."""
    root = tempfile.mkdtemp(prefix="rmtree-readonly-test-")
    test.addCleanup(rmtree_readonly, root, ignore_errors=True)
    os.makedirs(os.path.join(root, "objects", "ab"))
    obj = os.path.join(root, "objects", "ab", "cdef")
    with open(obj, "w", encoding="utf-8") as fh:
        fh.write("x")
    os.chmod(obj, stat.S_IREAD)
    return root


@contextlib.contextmanager
def _held(name):
    """os.unlink refuses the file called name, as when another process holds it open."""
    real_unlink = os.unlink

    def unlink(path, *args, **kwargs):
        if os.path.basename(os.fsdecode(path)) == name:
            raise PermissionError(13, "held by another process", path)
        return real_unlink(path, *args, **kwargs)

    with mock.patch("os.unlink", unlink):
        yield


class RmtreeReadonlyTests(unittest.TestCase):
    def test_removes_a_tree_holding_a_readonly_file(self):
        root = _tree_with_readonly_file(self)
        rmtree_readonly(root)
        self.assertFalse(os.path.exists(root))

    def test_an_undeletable_file_raises_by_default(self):
        root = _tree_with_readonly_file(self)
        with _held("cdef"), self.assertRaises(PermissionError):
            rmtree_readonly(root)

    def test_ignore_errors_leaves_an_undeletable_file_and_names_it(self):
        root = _tree_with_readonly_file(self)
        err = io.StringIO()
        with _held("cdef"), contextlib.redirect_stderr(err):
            rmtree_readonly(root, ignore_errors=True)
        self.assertTrue(os.path.exists(os.path.join(root, "objects", "ab", "cdef")))
        self.assertIn("rmtree_readonly: left", err.getvalue())
        self.assertIn("cdef", err.getvalue())

    def test_throwaway_repo_rmtree_is_this_function(self):
        self.assertIs(_throwaway_repo._rmtree, rmtree_readonly)


if __name__ == "__main__":
    unittest.main()
