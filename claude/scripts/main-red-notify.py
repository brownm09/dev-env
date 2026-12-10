#!/usr/bin/env python3
"""main-red-notify.py -- report a red hook-tests run on main as one rolling issue (dev-env#1509).

Purpose: Called by the `main-red-notify` job of `.github/workflows/hook-tests.yml` after each push
run on `main`. A red run opens one issue naming the merge commit and its PR (or comments on the
open one); a green run on a commit that descends from the first red one closes it. This is how a
failure that only appears once two PRs are combined reaches a person, attributed to the merge that
caused it. ADR-177.

    python3 claude/scripts/main-red-notify.py --repo OWNER/NAME --sha SHA --result success|failure \
        --run-url URL [--workflow hook-tests.yml] [--notify @login]

Needs GH_TOKEN with issues: write and actions: read. Prints the action it took.
"""
from __future__ import annotations

import _winsubp  # noqa: F401  -- suppress console windows + default UTF-8 decoding on Windows
import argparse
import json
import re
import subprocess
import sys

MARKER = "<!-- main-red-notify first="
_MARKER_RE = re.compile(r"<!-- main-red-notify first=([0-9a-f]{7,40}) -->")
_PR_RE = re.compile(r"\(#(\d+)\)")


def pr_number(message: str) -> str | None:
    """The PR a squash or merge commit came from: the last `(#N)` on its title line."""
    found = _PR_RE.findall((message or "").splitlines()[0] if message else "")
    return found[-1] if found else None


def _describe(sha: str, pr: str | None) -> str:
    return f"`{sha[:8]}` ({'#' + pr if pr else 'PR unknown'})"


def _parent_line(parent: str | None, parent_result: str | None) -> str:
    if not parent:
        return "It has no parent commit to compare with."
    if parent_result == "success":
        return f"Its parent `{parent[:8]}` passed, so **this merge turned `main` red**."
    if parent_result == "failure":
        return f"Its parent `{parent[:8]}` was already red, so the failure started earlier."
    return (f"Its parent `{parent[:8]}` has no finished hook-tests run yet, so an earlier merge "
            "may be the cause: check the parent's run when it finishes.")


def decide(result, sha, pr, run_url, parent, parent_result, issue, ancestry, notify=""):
    """Pick one action. Pure, so the reproduction can drive it.

    issue: None or {"number", "first"}; ancestry(a, b) -> True when a is an ancestor of b (or equal).
    Returns (action, payload): ("open", (title, body)), ("comment", body), ("close", body),
    or ("none", reason).
    """
    what = _describe(sha, pr)
    if result == "failure":
        if issue is None:
            title = f"main is red: hook-tests failed at {sha[:8]}" + (f" (#{pr})" if pr else "")
            body = (f"{notify + ' ' if notify else ''}hook-tests failed on `main` at merge {what}.\n\n"
                    f"{_parent_line(parent, parent_result)}\n\nRun: {run_url}\n\n"
                    "Every PR's CI now runs against this red `main`, and the required check blocks "
                    "their merges until a fix lands. This issue closes itself when a later commit "
                    f"passes.\n\n{MARKER}{sha} -->\n")
            return "open", (title, body)
        first = issue["first"]
        if first and sha != first and ancestry(sha, first):
            return "comment", (f"Also red at {what}, which is earlier than `{first[:8]}`: the failure "
                               f"started at or before this merge. {_parent_line(parent, parent_result)}"
                               f"\n\nRun: {run_url}")
        return "comment", f"Still red at {what}.\n\nRun: {run_url}"
    if result == "success":
        if issue is None:
            return "none", "main is green and no main-red issue is open"
        first = issue["first"]
        if first and not ancestry(first, sha):
            return "none", (f"{sha[:8]} passed but does not contain the first red commit "
                            f"{first[:8]}: an older run finished late")
        return "close", f"Green again at {what}.\n\nRun: {run_url}"
    return "none", f"result {result!r} is neither success nor failure"


class GitHub:
    """The few REST calls the job needs, through `gh api`."""

    def __init__(self, repo: str, workflow: str):
        self.repo, self.workflow = repo, workflow

    def _api(self, path, *args, data=None):
        cmd = ["gh", "api", path, *args]
        if data is not None:
            cmd += ["--input", "-"]
        out = subprocess.run(cmd, input=json.dumps(data) if data is not None else None,
                             capture_output=True, text=True, check=True).stdout
        return json.loads(out) if out.strip() else None

    def commit(self, sha):
        c = self._api(f"repos/{self.repo}/commits/{sha}")
        parents = c.get("parents") or []
        return (parents[0]["sha"] if parents else None), c["commit"]["message"]

    def run_result(self, sha):
        runs = self._api(f"repos/{self.repo}/actions/workflows/{self.workflow}/runs"
                         f"?head_sha={sha}&event=push&per_page=5").get("workflow_runs") or []
        return runs[0].get("conclusion") if runs else None

    def open_issue(self):
        issues = self._api(f"repos/{self.repo}/issues?state=open&creator=github-actions%5Bbot%5D"
                           "&per_page=100") or []
        for i in issues:
            m = _MARKER_RE.search(i.get("body") or "")
            if m and "pull_request" not in i:
                return {"number": i["number"], "first": m.group(1)}
        return None

    def ancestry(self, a, b):
        if a == b:
            return True
        status = self._api(f"repos/{self.repo}/compare/{a}...{b}").get("status")
        return status in ("ahead", "identical")

    def create_issue(self, title, body):
        return self._api(f"repos/{self.repo}/issues", "-X", "POST",
                         data={"title": title, "body": body})["html_url"]

    def comment(self, number, body):
        self._api(f"repos/{self.repo}/issues/{number}/comments", "-X", "POST", data={"body": body})

    def close(self, number):
        self._api(f"repos/{self.repo}/issues/{number}", "-X", "PATCH",
                  data={"state": "closed", "state_reason": "completed"})


def run(gh, result, sha, run_url, notify=""):
    """Gather the inputs, decide, act. Returns the line it prints."""
    parent, message = gh.commit(sha)
    parent_result = gh.run_result(parent) if parent else None
    issue = gh.open_issue()
    action, payload = decide(result, sha, pr_number(message), run_url, parent, parent_result,
                             issue, gh.ancestry, notify)
    if action == "open":
        return f"opened {gh.create_issue(*payload)}"
    if action == "comment":
        gh.comment(issue["number"], payload)
        return f"commented on #{issue['number']}"
    if action == "close":
        gh.comment(issue["number"], payload)
        gh.close(issue["number"])
        return f"closed #{issue['number']}"
    return f"none: {payload}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--sha", required=True)
    ap.add_argument("--result", required=True)
    ap.add_argument("--run-url", required=True)
    ap.add_argument("--workflow", default="hook-tests.yml")
    ap.add_argument("--notify", default="")
    a = ap.parse_args(argv)
    print(f"[main-red-notify] {run(GitHub(a.repo, a.workflow), a.result, a.sha, a.run_url, a.notify)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
