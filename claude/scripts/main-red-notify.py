#!/usr/bin/env python3
"""main-red-notify.py -- report a red hook-tests run on main as one rolling issue (dev-env#1509).

Purpose: Called by the `main-red-notify` job of `.github/workflows/hook-tests.yml` after each push
run on `main`. A red run opens one issue naming the merge commit and its PR (or comments on the
open one); a green run on the current tip of `main` closes it. This is how a failure that only
appears once two PRs are combined reaches a person, attributed to the merge that caused it. ADR-177.

    python3 claude/scripts/main-red-notify.py --repo OWNER/NAME --sha SHA --result success|failure \
        --run-url URL [--notify @login]

Push runs finish in any order, and the job's concurrency group can drop a pending notify job, so
every run settles the issue to the state of the tip of `main` when it runs, never to the order runs
happen to finish in. A commit's own result, and its parent's, come from the test jobs alone
(TEST_JOBS), so a failed notifier never makes a commit look red.

Needs GH_TOKEN with issues: write and actions: read. Prints the action it took; a failed `gh`
call prints gh's stderr and fails the job.
"""
from __future__ import annotations

import _winsubp  # noqa: F401  -- suppress console windows + default UTF-8 decoding on Windows
import argparse
import json
import re
import subprocess
import sys
import time

WORKFLOW = "hook-tests.yml"
TEST_JOBS = ("Hook & script test suite (windows)", "Cloud bootstrap tests (linux)")
BOT = "github-actions[bot]"
MARKER = "<!-- main-red-notify first="
_MARKER_RE = re.compile(r"<!-- main-red-notify first=([0-9a-f]{7,40}) -->")
_PR_RE = re.compile(r"\(#(\d+)\)")
_RED = ("failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale")


def pr_number(message: str) -> str | None:
    """The PR a squash or merge commit came from: the last `(#N)` on its title line."""
    found = _PR_RE.findall((message or "").splitlines()[0] if message else "")
    return found[-1] if found else None


def jobs_result(jobs) -> str:
    """success | failure | pending, from a run's jobs: only the test jobs count. A run whose test
    jobs are not listed yet is pending; "none" (no run at all) comes from tests_result."""
    tests = [j for j in jobs if j.get("name") in TEST_JOBS]
    if any(j.get("conclusion") in _RED for j in tests):
        return "failure"
    if len(tests) == len(TEST_JOBS) and all(j.get("conclusion") == "success" for j in tests):
        return "success"
    return "pending"


def _describe(sha: str, pr: str | None) -> str:
    return f"`{sha[:8]}` ({'#' + pr if pr else 'PR unknown'})"


def _parent_line(parent: str | None, parent_result: str | None) -> str:
    if not parent:
        return "It has no parent commit to compare with."
    p = f"`{parent[:8]}`"
    if parent_result == "success":
        return f"Its parent {p} passed, so **this merge turned `main` red**."
    if parent_result == "failure":
        return f"Its parent {p} was already red, so the failure started earlier."
    if parent_result == "pending":
        return (f"Its parent {p} has not finished its hook-tests run yet, so an earlier merge may "
                "be the cause: check the parent's run when it finishes.")
    return (f"Its parent {p} has no hook-tests push run (it may have arrived in the same push), so "
            "an earlier merge may be the cause.")


def tip_state(result, tip_result):
    """What `main` is now: the tip's test result when it has one, else this run's.

    "pending" means the tip's tests have not finished, so its own notify job is still to come
    (a notify job queues only once its tests finish) and will settle the issue then. A tip with no
    run listed counts as pending too: a just-pushed tip's run may not be listed yet, and that looks
    the same as a tip that will never run ([skip ci]), whose state the next push then settles.
    """
    if result not in ("success", "failure"):
        return None
    return tip_result if tip_result in ("success", "failure") else "pending"


def decide(state, result, subject, run_url, issues, tip, ancestry, notify=""):
    """Pick one action. Pure, so the reproduction can drive it.

    Every notify job settles the issue to the state of the tip of `main` (tip_state), because the
    concurrency group can drop any pending notify job, the tip's included. This run's own result
    only says which merge to blame, or decides while the tip is still running.

    subject: the commit an opened issue names, {"sha", "pr", "parent", "parent_result"}: this run's
    commit when it is red, else the red tip. issues: open main-red issues, oldest first, each
    {"number", "first"}. ancestry(a, b) -> True when a is an ancestor of b (or equal).
    Returns (action, payload): ("open", (title, body)), ("comment", body), ("close", body),
    or ("none", reason).
    """
    if state is None:
        return "none", f"result {result!r} is neither success nor failure"
    if state == "pending" and result == "success":
        return "none", f"the tip {tip[:8]} is still running; its own notify job decides"
    if state == "success":
        if not issues:
            return "none", "main is green and no main-red issue is open"
        return "close", (f"Green again: the tip of `main`, {_describe(tip, subject['pr'])}, passed."
                         f"\n\nRun: {run_url}")
    # main is red: the tip failed, or the tip is still running and this run failed.
    sha, pr = subject["sha"], subject["pr"]
    what = _describe(sha, pr)
    parent_line = _parent_line(subject["parent"], subject["parent_result"])
    if not issues:
        title = f"main is red: hook-tests failed at {sha[:8]}" + (f" (#{pr})" if pr else "")
        body = (f"{notify + ' ' if notify else ''}hook-tests failed on `main` at merge {what}.\n\n"
                f"{parent_line}\n\nRun: {run_url}\n\n"
                "Every PR's CI now runs against this red `main`, so the required check stops "
                "them merging until a fix lands. This issue closes itself when the tip of "
                f"`main` passes.\n\n{MARKER}{sha} -->\n")
        return "open", (title, body)
    if result != "failure":
        return "none", f"main's tip {tip[:8]} is still red and an issue is already open"
    first = issues[0]["first"]
    if first and sha != first and ancestry(sha, first):
        return "comment", (f"Also red at {what}, which is earlier than `{first[:8]}`: the failure "
                           f"started at or before this merge. {parent_line}\n\nRun: {run_url}")
    return "comment", f"Still red at {what}.\n\nRun: {run_url}"


class GitHub:
    """The few REST calls the job needs, through `gh api`."""

    RETRY_DELAYS = (5, 15)
    RECHECK_DELAY = 10

    def __init__(self, repo: str):
        self.repo = repo

    def _api(self, path, *args, data=None):
        cmd = ["gh", "api", path, *args]
        if data is not None:
            cmd += ["--input", "-"]
        # Only reads are retried: a retried write could post a comment twice.
        delays = self.RETRY_DELAYS if data is None and "-X" not in args else ()
        for attempt in range(len(delays) + 1):
            try:
                out = subprocess.run(cmd, input=json.dumps(data) if data is not None else None,
                                     capture_output=True, text=True, encoding="utf-8",
                                     check=True).stdout
                return json.loads(out) if out.strip() else None
            except subprocess.CalledProcessError as e:
                print(f"[main-red-notify] gh api {path} failed (attempt {attempt + 1}): "
                      f"{(e.stderr or '').strip()}", file=sys.stderr)
                if attempt == len(delays):
                    raise
                time.sleep(delays[attempt])

    def commit(self, sha):
        c = self._api(f"repos/{self.repo}/commits/{sha}")
        parents = c.get("parents") or []
        return (parents[0]["sha"] if parents else None), c["commit"]["message"]

    def tip(self):
        return self._api(f"repos/{self.repo}/git/ref/heads/main")["object"]["sha"]

    def tests_result(self, sha):
        runs = self._api(f"repos/{self.repo}/actions/workflows/{WORKFLOW}/runs"
                         f"?head_sha={sha}&event=push&per_page=1").get("workflow_runs") or []
        if not runs:
            return "none"
        jobs = self._api(f"repos/{self.repo}/actions/runs/{runs[0]['id']}/jobs?per_page=100")
        return jobs_result(jobs.get("jobs") or [])

    def open_issues(self):
        """Open main-red issues this job's own token opened, oldest first.

        `creator` keeps the list short (the repo has hundreds of open issues); the login check
        below keeps a marker pasted into someone else's issue from being acted on.
        """
        issues = self._api(f"repos/{self.repo}/issues?state=open&creator=github-actions%5Bbot%5D"
                           "&per_page=100") or []
        found = []
        for i in issues:
            m = _MARKER_RE.search(i.get("body") or "")
            if m and "pull_request" not in i and (i.get("user") or {}).get("login") == BOT:
                found.append({"number": i["number"], "first": m.group(1)})
        return sorted(found, key=lambda i: i["number"])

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
    tip = gh.tip()
    state = tip_state(result, result if tip == sha else gh.tests_result(tip))
    issues = gh.open_issues()
    if state == "success" and not issues:
        # The filtered issue list can lag just after the previous notify job opened one.
        time.sleep(getattr(gh, "RECHECK_DELAY", 0))
        issues = gh.open_issues()
    subject_sha = sha if result == "failure" else tip
    parent, message = gh.commit(subject_sha)
    subject = {"sha": subject_sha, "pr": pr_number(message), "parent": parent,
               "parent_result": gh.tests_result(parent) if parent else None}
    action, payload = decide(state, result, subject, run_url, issues, tip, gh.ancestry, notify)
    if action == "open":
        return f"opened {gh.create_issue(*payload)}"
    if action == "comment":
        keep, dupes = issues[0]["number"], [i["number"] for i in issues[1:]]
        gh.comment(keep, payload)
        for n in dupes:  # left by two notify jobs that raced before the concurrency group held
            gh.comment(n, f"Duplicate of #{keep}.")
            gh.close(n)
        return f"commented on #{keep}" + (f", closed duplicates {dupes}" if dupes else "")
    if action == "close":
        for i in issues:
            gh.comment(i["number"], payload)
            gh.close(i["number"])
        return "closed " + ", ".join(f"#{i['number']}" for i in issues)
    return f"none: {payload}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--sha", required=True)
    ap.add_argument("--result", required=True)
    ap.add_argument("--run-url", required=True)
    ap.add_argument("--notify", default="")
    a = ap.parse_args(argv)
    print(f"[main-red-notify] {run(GitHub(a.repo), a.result, a.sha, a.run_url, a.notify)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
