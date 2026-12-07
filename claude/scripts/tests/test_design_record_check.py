#!/usr/bin/env python3
"""Tests for design-record-check.py, the advisory presence check for an issue's `## Design record`
(dev-env#1461, ADR-172).

Required when changing claude/scripts/design-record-check.py or claude/templates/design-record.md.
Run: py -3 claude/scripts/tests/test_design_record_check.py

Calibration (ADR-144): known-good records must read `complete` or `exempt`, and known-bad bodies
must not. The known-good set includes the template's own skeleton, so the labels the template
defines and the labels the script reads can't drift apart.
"""
import importlib.util
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(SCRIPTS))
SCRIPT = os.path.join(SCRIPTS, "design-record-check.py")
TEMPLATE = os.path.join(REPO, "claude", "templates", "design-record.md")
sys.path.insert(0, SCRIPTS)
_spec = importlib.util.spec_from_file_location("design_record_check", SCRIPT)
drc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(drc)

PROBLEM = "## Problem\n\nSomething is wrong.\n\n## Acceptance criteria\n\n- [ ] It works -> a test.\n"

# --- Known-good: complete records in the shapes people write them --------------------------------

FULL = PROBLEM + """
## Design record

**Driving attributes:** usability of the approval step; reliability of the gate.

**Tradeoff points:**
- Strictness: improves safety; degrades speed; acceptable because merges are rare.

**Alternatives rejected:**
| # | Alternative | Why it lost |
|---|---|---|
| 1 | A hook | Uncalibrated |

**Pass 3:**
1. Testing: fixtures.

**Artifacts:** ADR-172; no mockups.
"""

# The compact bullet form #1459 used, with the two labels the rule added.
BULLETS = PROBLEM + """
## Design record

- **Driving attributes:** usability, reliability.
- **Tradeoff:** enforcement versus friction. Accepted.
- **Alternatives rejected:** native approval; sign-off on every PR.
- **Pass 3:** testing via fixtures; the rest N/A.
- **Artifacts:** none
"""

# Level-3 headings, and "Forms compared" for the alternatives, as #1462 wrote them.
HEADINGS = """## Design record

**Driving attributes:** (1) efficiency; (2) correctness.

### Forms compared

| # | Form | Verdict |
|---|---|---|
| 1 | Local web page | Chosen |

### Tradeoff points

- Security vs usability. Accepted with guards.

### Pass 3

1. Testing: unit tests.

### Artifacts

- ADR-170 Amendment 1.

## Something after

Not part of the record.
"""

EXEMPT = PROBLEM + "\n## Design record\n\nExempt: a typo fix, no design decision.\n"
EXEMPT_BOLD = PROBLEM + "\n## Design record\n\n**Exempt:** tracking issue.\n"

KNOWN_GOOD = (
    ("full record", FULL, "complete"),
    ("bullet record", BULLETS, "complete"),
    ("level-3 headings", HEADINGS, "complete"),
    ("exempt", EXEMPT, "exempt"),
    ("exempt in bold", EXEMPT_BOLD, "exempt"),
)

# --- Known-bad: no record, or one missing what the rule asks for ---------------------------------

NO_SECTION = PROBLEM
# #1477's shape: a criterion that mentions the record, with no section.
MENTION_ONLY = PROBLEM + "- [ ] A `## Design record` on this issue compares two hosts -> issue body.\n"
FENCED_ONLY = PROBLEM + "\n```markdown\n" + FULL.split(PROBLEM, 1)[1] + "```\n"
# A record GitHub doesn't show: inside an HTML comment, whole or just its labels.
COMMENTED_OUT = PROBLEM + "\n<!--\n" + FULL.split(PROBLEM, 1)[1] + "-->\n"
COMMENTED_LABELS = "## Design record\n\nSee the plan.\n<!--\n" + BULLETS.split("## Design record\n\n", 1)[1] + "-->\n"
LEVEL_3 = PROBLEM + "\n### Design record\n\n**Driving attributes:** x\n**Tradeoff:** y\n" \
    "**Alternatives:** z\n**Pass 3:** w\n**Artifacts:** none\n"
EMPTY = PROBLEM + "\n## Design record\n\n\n## Notes\n\nlater\n"
# #1462 as written before the rule: no Artifacts label.
NO_ARTIFACTS = FULL.replace("**Artifacts:** ADR-172; no mockups.\n", "")
# #1459 as written before the rule: no Pass 3, no Artifacts.
NO_PASS3 = BULLETS.replace("- **Pass 3:** testing via fixtures; the rest N/A.\n", "") \
    .replace("- **Artifacts:** none\n", "")
# The words appear, but only mid-sentence, not as labels.
PROSE_ONLY = PROBLEM + """
## Design record

We weighed the driving attributes and the tradeoffs, looked at alternatives, ran a Pass 3,
and there are no artifacts. Alternatively we could have done nothing.
"""
# The record's labels sit under a later level-2 heading, outside the section.
LABELS_AFTER = "## Design record\n\nSee below.\n\n## Notes\n\n" + BULLETS.split("## Design record\n\n", 1)[1]

KNOWN_BAD = (
    ("no section", NO_SECTION, "none", []),
    ("mention in a criterion only", MENTION_ONLY, "none", []),
    ("fenced example only", FENCED_ONLY, "none", []),
    ("record in an HTML comment", COMMENTED_OUT, "none", []),
    ("labels in an HTML comment", COMMENTED_LABELS, "incomplete",
     ["Driving attributes", "Tradeoff points", "Alternatives rejected", "Pass 3", "Artifacts"]),
    ("level-3 heading", LEVEL_3, "none", []),
    ("empty section", EMPTY, "empty", []),
    ("no artifacts label", NO_ARTIFACTS, "incomplete", ["Artifacts"]),
    ("no pass 3 or artifacts", NO_PASS3, "incomplete", ["Pass 3", "Artifacts"]),
    ("words in prose only", PROSE_ONLY, "incomplete",
     ["Driving attributes", "Tradeoff points", "Alternatives rejected", "Pass 3", "Artifacts"]),
    ("labels after the section", LABELS_AFTER, "incomplete",
     ["Driving attributes", "Tradeoff points", "Alternatives rejected", "Pass 3", "Artifacts"]),
)


def test_known_good():
    for name, body, want in KNOWN_GOOD:
        got = drc.check(body)
        assert got == (want, []), "%s: %r" % (name, got)


def test_known_bad():
    for name, body, want, missing in KNOWN_BAD:
        got = drc.check(body)
        assert got == (want, missing), "%s: %r" % (name, got)


def test_crlf_body():
    assert drc.check(FULL.replace("\n", "\r\n")) == ("complete", [])


def test_template_skeleton_is_complete():
    """The skeleton in the template, unfenced, reads complete: the template and the script agree."""
    with open(TEMPLATE, encoding="utf-8") as fh:
        text = fh.read()
    m = re.search(r"^```markdown\n(.*?)^```", text, re.MULTILINE | re.DOTALL)
    assert m, "no fenced skeleton in the template"
    assert drc.check(m.group(1)) == ("complete", [])
    # The template itself is not a record: its only `## Design record` is inside the fence.
    assert drc.check(text)[0] == "none"


def test_template_lists_every_label():
    with open(TEMPLATE, encoding="utf-8") as fh:
        text = fh.read()
    for name, _rx in drc.LABELS:
        assert "| %s |" % name in text, "template §3 has no row for %s" % name


def test_cli_body_file():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "body.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(NO_ARTIFACTS)
        proc = subprocess.run([sys.executable, SCRIPT, "--body-file", path],
                              capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().endswith(": incomplete; missing: Artifacts"), proc.stdout


def test_cli_read_failure_is_an_error():
    """A failed read exits 1 and prints to stderr: it is never reported as a result."""
    old = drc.issue_body

    def boom(repo, number):
        raise RuntimeError("HTTP 404")
    drc.issue_body = boom
    try:
        assert drc.main(["--repo", "o/r", "5"]) == 1
    finally:
        drc.issue_body = old


def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("PASS", name)
        except AssertionError as exc:
            failed += 1
            print("FAIL", name, exc)
    print("Tests: %d passed, 0 skipped, %d failed" % (len(tests) - failed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
