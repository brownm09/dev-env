#!/usr/bin/env python3
"""Serve one variant of the sign-off queue page over the demo fixture (dev-env#1481).

    py -3 experiments/2026-12-usability-tester-calibration/serve_signoff.py <folder>

<folder> is one `corpus.py <folder> signoff <good|bad>` wrote. This is the demo that
`claude/scripts/tests/test_signoff_queue.py --demo` serves (three fixture PRs, an in-memory GitHub,
nothing written anywhere), with the page's module loaded from <folder> instead of
`claude/scripts/signoff-queue.py`. Prints the page's URL, then serves until killed.
"""
import importlib.util
import inspect
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.join(HERE, "..", "..", "claude", "scripts", "tests")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    tests = load("test_signoff_queue", os.path.join(TESTS, "test_signoff_queue.py"))
    tests.sq = load("signoff_queue_variant", os.path.join(sys.argv[1], "signoff_queue.py"))
    # The swap works only while demo() looks the page up through the module name at call time.
    # Added after the runs (#1507 review): fail loudly rather than serve main's page for both variants.
    demo_src = inspect.getsource(tests.demo)
    if "sq.Queue(" not in demo_src or "sq.start_server(" not in demo_src:
        raise SystemExit("test_signoff_queue.demo() no longer builds the page through `sq.`; "
                         "the variant would not be served")
    tests.demo()  # the test module's own demo, now on the variant's page


if __name__ == "__main__":
    main()
