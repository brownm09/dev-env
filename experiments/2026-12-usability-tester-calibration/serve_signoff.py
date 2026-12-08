#!/usr/bin/env python3
"""Serve one variant of the sign-off queue page over the demo fixture (dev-env#1481).

    py -3 experiments/2026-12-usability-tester-calibration/serve_signoff.py <folder>

<folder> is one `corpus.py <folder> signoff <good|bad>` wrote. This is the demo that
`claude/scripts/tests/test_signoff_queue.py --demo` serves (three fixture PRs, an in-memory GitHub,
nothing written anywhere), with the page's module loaded from <folder> instead of
`claude/scripts/signoff-queue.py`. Prints the page's URL, then serves until killed.
"""
import importlib.util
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
    tests.demo()  # the test module's own demo, now on the variant's page


if __name__ == "__main__":
    main()
