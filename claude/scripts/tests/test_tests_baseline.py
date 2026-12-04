#!/usr/bin/env python3
"""Unit tests for tests-baseline.py, the ADR-168 prototype (dev-env#1445).
Required when tests-baseline.py changes.
Run: py -3 claude/scripts/tests/test_tests_baseline.py

Pins the three blocking diff outcomes from ADR-168 (a new failure, a removed entry whose issue
stays open, an added entry without an open cited issue), the advisory stale entry, the
runner parsers, and the issue-citation parser that skips the PR's own closing references.
Pure functions, no gh, no git.

Exit 0 = all pass.
"""
import importlib.util
import os
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "tests-baseline.py"
sys.path.insert(0, str(SCRIPT.parent))  # for the script's _winsubp import
spec = importlib.util.spec_from_file_location("tb", SCRIPT)
tb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tb)

FAILS = []


def check(name, got, want):
    if got != want:
        FAILS.append(f"{name}: got {got!r}, want {want!r}")


def baseline(*entries):
    return {"schema": 1, "runner": "jest", "failures": [{"id": i, "issue": n} for i, n in entries]}


STATES = {10: "OPEN", 11: "CLOSED", 12: "OPEN"}


def run(base, head, current, body):
    return [(b, k, t) for b, k, t, _ in tb.diff(base, head, set(current), body, STATES.get)]


A, B = "api/a.test.ts::a works", "api/b.test.ts::b works"

# 1. Clean: the only failure is in both baselines with an open issue.
check("clean", run(baseline((A, 10)), baseline((A, 10)), [A], "Tests: 4 passed, 0 skipped, 1 failed. #10"), [])

# 2. New failure absent from the PR's baseline blocks.
check("new failure", run(baseline(), baseline(), [B], ""), [(True, "new-failure", B)])

# 3. Removed entry whose issue is still open and not closed by the PR blocks.
check("removed, issue open", run(baseline((A, 10)), baseline(), [], ""), [(True, "removed-entry", A)])
# ...but passes when the issue is already closed, or when this PR closes it.
check("removed, issue closed", run(baseline((A, 11)), baseline(), [], ""), [])
check("removed, PR closes it", run(baseline((A, 10)), baseline(), [], "Fixes #10"), [])

# 4. Added entry: needs an issue, the issue open, and the PR body citing it.
check("added, no issue", run(baseline(), baseline((B, None)), [B], ""), [(True, "added-entry", B)])
check("added, closed issue", run(baseline(), baseline((B, 11)), [B], "#11"), [(True, "added-entry", B)])
check("added, not cited", run(baseline(), baseline((B, 12)), [B], "Closes #12"), [(True, "added-entry", B)])
check("added, cited", run(baseline(), baseline((B, 12)), [B], "B fails, tracked in #12"), [])

# 5. A baseline entry that now passes is advisory, not blocking.
check("stale entry", run(baseline((A, 10)), baseline((A, 10)), [], ""), [(False, "stale-entry", A)])

# 6. Citation parser: #N, owner/repo#N and issue URLs count; closing references do not.
check("cited", tb.cited_issues("Closes #1. See #2, brownm09/dev-env#3 and "
                               "https://github.com/brownm09/dev-env/issues/4"), {2, 3, 4})
check("closing", tb.closing_issues("Closes #1, fixes owner/r#5, resolved #6"), {1, 5, 6})

# 6b. A closing reference by URL counts as closing, so removing its entry passes.
check("closing by URL", tb.closing_issues("Closes https://github.com/brownm09/dev-env/issues/7"), {7})
check("removed, PR closes it by URL",
      run(baseline((A, 10)), baseline(), [], "Closes https://github.com/o/r/issues/10"), [])

# 6c. With a repo given, a reference qualified with another repo does not count.
check("other repo ignored", tb.cited_issues("o/other#2, o/r#3, #4, https://github.com/o/other/issues/5", "o/r"),
      {3, 4})
check("added, cited only in another repo",
      [(b, k) for b, k, *_ in tb.diff(baseline(), baseline((B, 12)), {B}, "x/y#12", STATES.get, "o/r")],
      [(True, "added-entry")])

# 6d. A removed entry that listed no issue blocks with a message naming no issue.
removed = tb.diff(baseline((A, None)), baseline(), set(), "", STATES.get)
check("removed, no issue", [(b, k) for b, k, *_ in removed], [(True, "removed-entry")])
check("removed, no issue message", "#None" in removed[0][3], False)

# 7. Jest parser: failed assertions, plus a suite that failed to load. Jest reports absolute
# paths; ids are relative to the root, so two checkouts at different paths agree.
ids_by_root = []
for root in (os.path.abspath("checkout-one"), os.path.abspath("elsewhere/checkout-two")):
    jest = {"testResults": [
        {"name": os.path.join(root, "src", "x.test.ts"), "status": "failed",
         "assertionResults": [{"fullName": "x one", "status": "failed"}, {"fullName": "x two", "status": "passed"}]},
        {"name": os.path.join(root, "src", "y.test.ts"), "status": "failed", "assertionResults": []},
        {"name": os.path.join(root, "z.test.ts"), "status": "passed", "assertionResults": [{"fullName": "z", "status": "passed"}]},
    ]}
    ids_by_root.append(tb.failures_from_jest(jest, root))
check("jest", ids_by_root[0], {"src/x.test.ts::x one", "src/y.test.ts::<suite failed to run>"})
check("jest ids independent of checkout path", ids_by_root[0], ids_by_root[1])

# 8. JUnit parser: failure and error count, passing and skipped cases do not.
junit = """<testsuites><testsuite>
<testcase classname="t.test_a" name="test_one"><failure message="x"/></testcase>
<testcase classname="t.test_a" name="test_two"/>
<testcase classname="t.test_b" name="test_three"><error message="y"/></testcase>
<testcase classname="t.test_b" name="test_four"><skipped/></testcase>
</testsuite></testsuites>"""
check("junit", tb.failures_from_junit(junit), {"t.test_a::test_one", "t.test_b::test_three"})

# 9. generate keeps known issue numbers and leaves a new failure's issue null.
check("generate", tb.generate({A, B}, baseline((A, 10)), "jest")["failures"],
      [{"id": A, "issue": 10}, {"id": B, "issue": None}])

if FAILS:
    print("\n".join(FAILS))
    sys.exit(1)
print("test_tests_baseline: all passed")
