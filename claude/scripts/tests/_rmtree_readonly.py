"""The one test-cleanup rmtree that also removes git's read-only files (dev-env#1749, #1783).

Git writes its object files read-only. On Windows ``shutil.rmtree`` can't unlink them, and
``ignore_errors=True`` hides that, so the folder stays in %TEMP%. Every test cleanup that may
hold a git repo calls ``rmtree_readonly`` instead of keeping its own copy of the handler.
"""
import os
import shutil
import stat
import sys


def rmtree_readonly(path, ignore_errors: bool = False) -> None:
    """rmtree that clears the read-only bit on what it can't remove, then retries.

    ``ignore_errors`` keeps ``shutil.rmtree``'s best-effort behaviour for anything still
    undeletable, such as a file another process holds open, but names what it left on stderr
    so a leak shows.
    """
    def clear_readonly(func, p, _exc):  # git writes its object files read-only
        try:
            os.chmod(p, os.stat(p).st_mode | stat.S_IWRITE)
            func(p)
        except Exception as exc:  # a retried os.open (POSIX fd path) raises TypeError
            if not ignore_errors:
                raise
            if not isinstance(exc, FileNotFoundError):
                print(f"rmtree_readonly: left {p}: {exc}", file=sys.stderr)
    hook = "onexc" if sys.version_info >= (3, 12) else "onerror"
    shutil.rmtree(path, **{hook: clear_readonly})
