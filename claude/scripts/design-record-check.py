#!/usr/bin/env python3
"""Report whether an issue's description carries a complete `## Design record` (dev-env#1461).

Purpose: the presence check for the design record the global `claude/CLAUDE.md` Git Workflow
requires on each issue a PR closes. It reads structure only (the section and its five labels), as
defined in `claude/templates/design-record.md` §3; whether the record matches the diff is `/review`
Step 2g's judgement. It is advisory (ADR-144, ADR-172): it reports and always exits 0 on a result,
and nothing blocks on it.

Usage:
    py -3 claude/scripts/design-record-check.py --repo <owner>/<repo> <issue-number>...
    py -3 claude/scripts/design-record-check.py --body-file <path>

Prints one line per issue: `#<N>: <outcome>`, plus `; missing: <labels>` for `incomplete`.
Exit 0 on any outcome; exit 1 when an issue body can't be read (a failed read is not a result).
"""
import argparse
import json
import re
import subprocess
import sys

import _winsubp  # noqa: F401 -- no console flash, UTF-8 decoding for gh output (ADR-007)
from _signoff_gate import strip_fences

# A level-2 heading starting "Design record"; the section runs to the next level-1 or -2 heading.
_SECTION_RE = re.compile(r"^##[ \t]+design record\b.*$", re.IGNORECASE | re.MULTILINE)
_NEXT_RE = re.compile(r"^#{1,2}[ \t]", re.MULTILINE)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_EXEMPT_RE = re.compile(r"^\**exempt\**\s*:\s*\S", re.IGNORECASE)
# A label's start: optional heading marks, list marker and bold, then the label word.
_LEAD = r"^[ \t]*(?:#{3,6}[ \t]+)?(?:(?:[-*+]|\d+\.)[ \t]+)?(?:\*\*|__)?[ \t]*"
LABELS = (
    ("Driving attributes", re.compile(_LEAD + r"driving attributes?\b", re.IGNORECASE | re.MULTILINE)),
    ("Tradeoff points", re.compile(_LEAD + r"trade-?offs?\b", re.IGNORECASE | re.MULTILINE)),
    ("Alternatives rejected",
     re.compile(_LEAD + r"(?:alternatives?\b|[\w ]{0,40}\bcompared[ \t]*(?:\*\*|__|:|$))", re.IGNORECASE | re.MULTILINE)),
    ("Pass 3", re.compile(_LEAD + r"pass 3\b", re.IGNORECASE | re.MULTILINE)),
    ("Artifacts", re.compile(_LEAD + r"artifacts?\b", re.IGNORECASE | re.MULTILINE)),
)


def section(body):
    """The `## Design record` section's text without its heading, or None. Fences and HTML comments
    are removed first: a fenced example (such as the template's skeleton) is never the record, and
    neither is text GitHub doesn't show."""
    text = _COMMENT_RE.sub("", strip_fences(body))
    m = _SECTION_RE.search(text)
    if not m:
        return None
    end = _NEXT_RE.search(text, m.end())
    return text[m.end():end.start() if end else len(text)]


def check(body):
    """(outcome, missing labels): outcome is complete, incomplete, empty, exempt or none."""
    sec = section(body)
    if sec is None:
        return "none", []
    lines = [ln.strip() for ln in sec.splitlines() if ln.strip()]
    if not lines:
        return "empty", []
    if _EXEMPT_RE.match(lines[0]):
        return "exempt", []
    missing = [name for name, rx in LABELS if not rx.search(sec)]
    return ("incomplete" if missing else "complete"), missing


def report(label, body):
    outcome, missing = check(body)
    return "%s: %s%s" % (label, outcome, "; missing: " + ", ".join(missing) if missing else "")


def issue_body(repo, number):
    proc = subprocess.run(["gh", "issue", "view", str(number), "--repo", repo, "--json", "body"],
                          capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "gh exited %d" % proc.returncode)
    return json.loads(proc.stdout)["body"] or ""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", help="owner/repo of the issues")
    ap.add_argument("--body-file", help="read one issue body from this file instead of GitHub")
    ap.add_argument("issues", nargs="*", type=int)
    args = ap.parse_args(argv)
    if args.body_file:
        with open(args.body_file, encoding="utf-8") as fh:
            print(report(args.body_file, fh.read()))
        return 0
    if not args.repo or not args.issues:
        ap.error("give --repo and at least one issue number, or --body-file")
    status = 0
    for n in args.issues:
        try:
            print(report("#%d" % n, issue_body(args.repo, n)))
        except (RuntimeError, OSError, ValueError, KeyError) as exc:
            print("#%d: error: could not read the issue (%s)" % (n, exc), file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
