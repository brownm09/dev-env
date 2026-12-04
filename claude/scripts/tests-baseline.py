#!/usr/bin/env python3
"""tests-baseline.py -- prototype of the committed tests-baseline.json gate (ADR-168).

Purpose: implementation sketch for ADR-168, deferred from dev-env#281 and built in
dev-env#1445. A repo that adopts it commits `tests-baseline.json`, listing each test known to
fail together with the open issue that tracks it (ADR-167). On a pull request the check diffs
three things: the base branch's baseline, the PR's baseline, and the PR's own test run.

No repo runs this yet. It is a prototype: adopting it in a repo means calibrating it first
against known-good and known-bad PRs (ADR-144), then wiring `diff` into that repo's CI.

Usage:
  py -3 tests-baseline.py generate --results R --format jest|junit [--baseline OLD]
      Print a baseline for the failures in results file R, keeping the issue number of
      every failure OLD already lists. A new failure gets "issue": null, which `diff`
      rejects until someone fills in its tracking issue.
  py -3 tests-baseline.py diff --base B --head H --results R --format jest|junit --pr-body P
      Exit 1 when any blocking outcome is found, else 0. Looks up issue state with
      `gh issue view`; pass --issue-states FILE (JSON {"N": "OPEN"|"CLOSED"}) to skip gh.

Schema (tests-baseline.json):
  {"schema": 1, "runner": "jest", "failures": [{"id": "<file>::<test name>", "issue": 123}]}
"""
import argparse
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

import _winsubp  # noqa: F401  -- suppress console windows on Windows

SCHEMA = 1
# An issue reference: #N, owner/repo#N, or https://github.com/owner/repo/issues/N.
_REF = (r"(?:https?://github\.com/(?P<urepo>[\w.-]+/[\w.-]+)/issues/(?P<un>\d+)"
        r"|(?<![\w/])(?P<repo>[\w.-]+/[\w.-]+)?#(?P<n>\d+))\b")
ISSUE_REF = re.compile(_REF)
CLOSING_REF = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+" + _REF, re.IGNORECASE)


def _relative(path: str, root: str) -> str:
    """Jest reports absolute paths; an id must not depend on where the repo is checked out."""
    if os.path.isabs(path):
        try:
            path = os.path.relpath(path, root)
        except ValueError:  # on another drive than root (Windows)
            pass
    return path.replace("\\", "/")


def failures_from_jest(data: dict, root: str = ".") -> set:
    """Failing test ids from `jest --json` output, with paths relative to `root`. A suite
    that fails to load has no assertion results, so it is `<file>::<suite failed to run>`."""
    ids = set()
    for suite in data.get("testResults", []):
        path = _relative(suite.get("name", ""), root)
        asserts = suite.get("assertionResults", [])
        for a in asserts:
            if a.get("status") == "failed":
                ids.add(f"{path}::{a.get('fullName') or a.get('title', '')}")
        if suite.get("status") == "failed" and not any(a.get("status") == "failed" for a in asserts):
            ids.add(f"{path}::<suite failed to run>")
    return ids


def failures_from_junit(text: str) -> set:
    """Failing test ids from JUnit XML (pytest --junitxml, Vitest, gotestsum and others)."""
    ids = set()
    for case in ET.fromstring(text).iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            where = (case.get("file") or case.get("classname") or "").replace("\\", "/")
            ids.add(f"{where}::{case.get('name', '')}")
    return ids


def _numbers(regex, body: str, repo) -> set:
    """Issue numbers `regex` finds in `body`. A reference qualified with a repo other than
    `repo` (owner/name) is skipped; with `repo` None, every reference counts."""
    out = set()
    for m in regex.finditer(body):
        where = m.group("urepo") or m.group("repo")
        if where is None or repo is None or where.lower() == repo.lower():
            out.add(int(m.group("un") or m.group("n")))
    return out


def cited_issues(body: str, repo=None) -> set:
    """Issue numbers the PR body references, excluding the ones it closes."""
    return _numbers(ISSUE_REF, body, repo) - closing_issues(body, repo)


def closing_issues(body: str, repo=None) -> set:
    return _numbers(CLOSING_REF, body, repo)


def generate(current: set, old: dict, runner: str) -> dict:
    """A baseline for `current`, carrying over issue numbers from the `old` baseline."""
    known = {f["id"]: f.get("issue") for f in old.get("failures", [])}
    return {"schema": SCHEMA, "runner": runner,
            "failures": [{"id": i, "issue": known.get(i)} for i in sorted(current)]}


def diff(base: dict, head: dict, current: set, body: str, issue_state, repo=None) -> list:
    """Outcomes as (blocking, kind, test id, message). `issue_state(n)` returns
    "OPEN", "CLOSED" or None when unknown. `repo` (owner/name) is where the baseline's
    issues live; PR-body references to another repo don't count."""
    base_map = {f["id"]: f.get("issue") for f in base.get("failures", [])}
    head_map = {f["id"]: f.get("issue") for f in head.get("failures", [])}
    cited, closing = cited_issues(body, repo), closing_issues(body, repo)
    out = []
    for tid in sorted(current - head_map.keys()):
        out.append((True, "new-failure", tid,
                    "fails but is not in tests-baseline.json: fix it, or add it with its open tracking issue"))
    for tid in sorted(base_map.keys() - head_map.keys()):
        n = base_map[tid]
        if n is None:
            out.append((True, "removed-entry", tid,
                        "removed from the baseline, which listed no tracking issue for it"))
        elif issue_state(n) != "CLOSED" and n not in closing:
            out.append((True, "removed-entry", tid,
                        f"removed from the baseline but its issue #{n} is not closed and this PR does not close it"))
    for tid in sorted(head_map.keys() - base_map.keys()):
        n = head_map[tid]
        if n is None:
            out.append((True, "added-entry", tid, "added to the baseline with no tracking issue"))
        elif issue_state(n) != "OPEN":
            out.append((True, "added-entry", tid, f"added to the baseline but issue #{n} is not open"))
        elif n not in cited:
            out.append((True, "added-entry", tid, f"added to the baseline but the PR body does not cite #{n}"))
    for tid in sorted(head_map.keys() - current):
        out.append((False, "stale-entry", tid,
                    "listed in the baseline but passes now: remove it and close its issue"))
    return out


def gh_issue_state(n: int):
    r = subprocess.run(["gh", "issue", "view", str(n), "--json", "state", "-q", ".state"],
                       capture_output=True, encoding="utf-8")
    if r.returncode != 0:
        return None
    return r.stdout.strip() or None


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _load_results(path: str, fmt: str, root: str) -> set:
    text = _read(path)
    return failures_from_jest(json.loads(text), root) if fmt == "jest" else failures_from_junit(text)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate")
    d = sub.add_parser("diff")
    for s in (g, d):
        s.add_argument("--results", required=True)
        s.add_argument("--format", choices=["jest", "junit"], required=True)
        s.add_argument("--root", default=".", help="repo root that Jest's absolute paths are made relative to")
    g.add_argument("--baseline")
    d.add_argument("--base", required=True)
    d.add_argument("--head", required=True)
    d.add_argument("--pr-body", required=True)
    d.add_argument("--issue-states")
    d.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"),
                   help="owner/name the baseline's issues live in (default: $GITHUB_REPOSITORY)")
    a = p.parse_args(argv)

    current = _load_results(a.results, a.format, a.root)
    if a.cmd == "generate":
        old = json.loads(_read(a.baseline)) if a.baseline else {}
        print(json.dumps(generate(current, old, a.format), indent=2))
        return 0

    if a.issue_states:
        states = json.loads(_read(a.issue_states))

        def lookup(n):
            return states.get(str(n))
    else:
        lookup = gh_issue_state
    outcomes = diff(json.loads(_read(a.base)), json.loads(_read(a.head)), current,
                    _read(a.pr_body), lookup, a.repo)
    for blocking, kind, tid, msg in outcomes:
        print(f"{'BLOCK' if blocking else 'note '} {kind}: {tid}: {msg}")
    if not outcomes:
        print("tests-baseline: every failure is in the baseline with an open tracking issue")
    return 1 if any(o[0] for o in outcomes) else 0


if __name__ == "__main__":
    sys.exit(main())
