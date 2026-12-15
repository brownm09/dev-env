#!/usr/bin/env python3
"""Tests for main-red-notify.py (dev-env#1509), including the two-branches reproduction.

Required when changing `claude/scripts/main-red-notify.py` or the `main-red-notify` job in
`.github/workflows/hook-tests.yml`.
Run: `py -3 claude/scripts/tests/test_main_red_notify.py`

The reproduction mirrors #1497 and #1499: in a throwaway git repo, branch A adds a check that pins a
line of a skill file, branch B rewords that line. Each branch passes its check alone; merging both
fails. The fake GitHub below answers from that repo (commits, ancestry, the tip of main) and from
the test results recorded per commit, so `run()` sees what the workflow job would see. Push runs
finish in any order, so several tests finish them out of order. The last tests drive the real
`GitHub` class against canned `gh api` output.
"""
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
_spec = importlib.util.spec_from_file_location("main_red_notify", os.path.join(HERE, "..", "main-red-notify.py"))
mrn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mrn)

RUN = "https://example.invalid/run"
_TEMP_DIRS = []
# Hermetic git: no global or system config (signing, hooks, templates) leaks into the fixture.
_GIT_ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                          encoding="utf-8", check=True, env=_GIT_ENV).stdout.strip()


def write(repo, name, text):
    with open(os.path.join(repo, name), "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def check(repo):
    """The fixture's test suite: if the pin exists, the skill must still carry the pinned line."""
    pin = os.path.join(repo, "pin.txt")
    if not os.path.exists(pin):
        return "success"
    with open(pin, encoding="utf-8") as f:
        wanted = f.read().strip()
    with open(os.path.join(repo, "skill.md"), encoding="utf-8") as f:
        return "success" if wanted in f.read() else "failure"


class FakeGitHub:
    def __init__(self, repo):
        self.repo, self.results, self.issues, self.next_number = repo, {}, [], 100
        self._commits, self._ancestry = {}, {}   # a commit id's parent, message and ancestors never change

    def commit(self, sha):
        if sha not in self._commits:
            parents = git(self.repo, "rev-list", "--parents", "-n", "1", sha).split()[1:]
            self._commits[sha] = (parents[0] if parents else None), git(self.repo, "log", "-1", "--format=%B", sha)
        return self._commits[sha]

    def tip(self):
        return git(self.repo, "rev-parse", "main")

    def tests_result(self, sha):
        return self.results.get(sha, "pending")

    def open_issues(self):
        return [{"number": i["number"], "first": mrn._MARKER_RE.search(i["body"]).group(1)}
                for i in self.issues if i["state"] == "open"]

    def ancestry(self, a, b):
        if (a, b) not in self._ancestry:
            self._ancestry[a, b] = subprocess.run(["git", "-C", self.repo, "merge-base", "--is-ancestor", a, b],
                                                  env=_GIT_ENV).returncode == 0
        return self._ancestry[a, b]

    def create_issue(self, title, body):
        self.next_number += 1
        self.issues.append({"number": self.next_number, "title": title, "body": body,
                            "state": "open", "comments": []})
        return f"issue/{self.next_number}"

    def _issue(self, number):
        return next(i for i in self.issues if i["number"] == number)

    def comment(self, number, body):
        self._issue(number)["comments"].append(body)

    def close(self, number):
        self._issue(number)["state"] = "closed"


def squash_merge(repo, branch, title):
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--squash", branch)
    git(repo, "commit", "-q", "-m", title)
    return git(repo, "rev-parse", "HEAD")


def commit_on_main(repo, name, text, title):
    git(repo, "checkout", "-q", "main")
    write(repo, name, text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", title)
    return git(repo, "rev-parse", "HEAD")


_TEMPLATES = {}


def _copy_of(name, build):
    """A private copy of a repo built once by build(repo) -> metadata (dev-env#1681).

    Every git launch costs most on a loaded machine, and most tests start from the same few
    states, so each state is built once and copied. A copy keeps every commit id."""
    if name not in _TEMPLATES:
        template = tempfile.mkdtemp(prefix=f"mrn-{name}-")
        _TEMP_DIRS.append(template)
        _TEMPLATES[name] = (template, build(template))
    template, meta = _TEMPLATES[name]
    repo = tempfile.mkdtemp(prefix="mrn-")
    _TEMP_DIRS.append(repo)
    shutil.copytree(template, repo, dirs_exist_ok=True)
    return (repo, *meta)


def build_two_branches():
    """main = base, branch pin (A) and branch reword (B) off it, main checked out."""
    return _copy_of("two-branches", _build_two_branches)


def merged_main():
    """build_two_branches() with A then B squash-merged: returns repo, base, a, b."""
    return _copy_of("merged", _build_merged)


def _build_merged(repo):
    shutil.copytree(build_two_branches()[0], repo, dirs_exist_ok=True)
    base = git(repo, "rev-parse", "main")
    a = squash_merge(repo, "pin", "pin the readout (#1497)")
    b = squash_merge(repo, "reword", "reword the readout (#1499)")
    return base, a, b


def _build_two_branches(repo):
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    write(repo, "skill.md", "Step 3: Old wording of the readout.\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "pin", base)          # like #1497: pins the current line
    write(repo, "pin.txt", "Old wording\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "pin the readout")
    alone_a = check(repo)
    git(repo, "checkout", "-q", "-b", "reword", base)       # like #1499: rewords the line
    write(repo, "skill.md", "Step 3: New wording of the readout.\n")
    git(repo, "commit", "-q", "-am", "reword the readout")
    alone_b = check(repo)
    git(repo, "checkout", "-q", "main")
    return base, alone_a, alone_b


def red_main():
    """main = base, A (#1497, green), B (#1499, red), with B's issue open."""
    repo, base, a, b = merged_main()
    gh = FakeGitHub(repo)
    gh.results[base] = "success"
    gh.results[a] = "success"
    gh.results[b] = "failure"
    assert mrn.run(gh, "failure", b, RUN).startswith("opened")
    return repo, gh, a, b


def test_two_branches_pass_alone_fail_together_and_the_issue_names_the_second_merge():
    repo, base, alone_a, alone_b = build_two_branches()
    assert (alone_a, alone_b) == ("success", "success"), (alone_a, alone_b)
    gh = FakeGitHub(repo)
    gh.results[base] = "success"
    a = squash_merge(repo, "pin", "pin the readout (#1497)")
    gh.results[a] = check(repo)
    assert gh.results[a] == "success"
    assert mrn.run(gh, gh.results[a], a, RUN).startswith("none:")
    b = squash_merge(repo, "reword", "reword the readout (#1499)")
    gh.results[b] = check(repo)
    assert gh.results[b] == "failure", "the combination must fail, or this is no reproduction"
    out = mrn.run(gh, gh.results[b], b, RUN)
    assert out.startswith("opened"), out
    issue = gh.issues[0]
    assert b[:8] in issue["title"] and "#1499" in issue["title"], issue["title"]
    assert "this merge turned `main` red" in issue["body"], issue["body"]
    assert a[:8] in issue["body"]
    # A fix lands (like #1508) and closes the issue.
    c = commit_on_main(repo, "pin.txt", "New wording\n", "fix the pin (#1508)")
    gh.results[c] = check(repo)
    assert mrn.run(gh, gh.results[c], c, RUN).startswith("closed"), gh.issues
    assert "#1508" in issue["comments"][-1] and issue["state"] == "closed"
    return "two-branches case opens one issue naming the second merge, closed by the fix"


def test_parent_still_running_is_named_as_a_possible_cause():
    repo, base, _, b = merged_main()
    gh = FakeGitHub(repo)
    assert mrn.run(gh, "failure", b, RUN).startswith("opened")   # A's run has not finished
    assert "has not finished its hook-tests run yet" in gh.issues[0]["body"]
    return "a red run whose parent is still running says so"


def test_late_green_on_an_older_commit_does_not_close():
    repo, gh, a, b = red_main()
    # A's green run finishes after B's red one: A is no longer the tip, so it must not close.
    assert mrn.run(gh, "success", a, RUN).startswith("none:")
    assert gh.issues[0]["state"] == "open"
    return "a late green run on a commit behind the tip leaves the issue open"


def test_late_green_fix_does_not_close_when_a_newer_merge_is_red():
    repo, gh, a, b = red_main()
    g = commit_on_main(repo, "pin.txt", "New wording\n", "fix the pin (#1508)")
    r = commit_on_main(repo, "pin.txt", "Missing wording\n", "break it again (#1510)")
    gh.results[r] = "failure"
    assert mrn.run(gh, "failure", r, RUN).startswith("commented")   # R finishes first
    gh.results[g] = "success"
    assert mrn.run(gh, "success", g, RUN).startswith("none:")       # the fix finishes late
    assert gh.issues[0]["state"] == "open", "main (R) is red, so the issue must stay open"
    return "a late green fix does not close the issue while a newer merge is red"


def test_late_red_after_the_tip_already_passed_opens_nothing():
    repo, base, _, b = merged_main()
    gh = FakeGitHub(repo)
    gh.results[base] = "success"
    c = commit_on_main(repo, "pin.txt", "New wording\n", "fix the pin (#1508)")
    gh.results[c] = "success"
    assert mrn.run(gh, "success", c, RUN).startswith("none:")       # the fix finishes first
    out = mrn.run(gh, "failure", b, RUN)                             # the red run finishes late
    assert out.startswith("none:") and not gh.issues, out
    return "a late red run opens nothing once the tip containing it has passed"


def test_red_while_the_tip_is_still_running_opens_then_the_tip_closes():
    repo, base, _, b = merged_main()
    gh = FakeGitHub(repo)
    c = commit_on_main(repo, "pin.txt", "New wording\n", "fix the pin (#1508)")
    assert mrn.run(gh, "failure", b, RUN).startswith("opened")     # tip C not finished yet
    gh.results[c] = "success"
    assert mrn.run(gh, "success", c, RUN).startswith("closed")
    return "a red run opens while the tip is pending; the tip's green run closes it"


def test_dropped_tip_job_green_tip_closes_from_an_older_green_run():
    repo, gh, a, b = red_main()
    t = commit_on_main(repo, "pin.txt", "New wording\n", "fix the pin (#1508)")
    gh.results[t] = "success"          # T's own notify job was dropped by the concurrency group
    out = mrn.run(gh, "success", a, RUN)   # an older green run is the last notifier to run
    assert out.startswith("closed"), out
    assert "#1508" in gh.issues[0]["comments"][-1]
    return "with the tip's notify job dropped, an older green run settles to the green tip"


def test_dropped_tip_job_green_tip_closes_from_an_older_red_run():
    repo, gh, a, b = red_main()
    t = commit_on_main(repo, "pin.txt", "New wording\n", "fix the pin (#1508)")
    gh.results[t] = "success"
    out = mrn.run(gh, "failure", b, RUN)   # B's run re-reported last
    assert out.startswith("closed"), out
    return "an older red run that finishes last still settles to the green tip"


def test_dropped_tip_job_red_tip_opens_from_an_older_green_run():
    repo, base, a, b = merged_main()
    gh = FakeGitHub(repo)
    gh.results[base] = "success"
    gh.results[a] = "success"
    gh.results[b] = "failure"          # B's notify job was dropped
    out = mrn.run(gh, "success", a, RUN)
    assert out.startswith("opened"), out
    issue = gh.issues[0]
    assert b[:8] in issue["title"] and "#1499" in issue["title"], issue["title"]
    assert "this merge turned `main` red" in issue["body"]
    return "with the red tip's notify job dropped, an older green run opens the issue for the tip"


def test_green_run_waits_while_the_tip_is_pending_or_has_no_run_listed():
    for tip_result in ("pending", "none"):     # "none": the real class finds no run for the tip yet
        repo, gh, a, b = red_main()
        t = commit_on_main(repo, "pin.txt", "New wording\n", "fix the pin (#1508)")
        gh.results[t] = tip_result
        out = mrn.run(gh, "success", a, RUN)
        assert out.startswith("none:") and gh.issues[0]["state"] == "open", (tip_result, out)
        assert not gh.issues[0]["comments"], "no claim that an untested tip passed"
    repo, base, a, b = merged_main()   # no issue open: a green run must not open one
    gh = FakeGitHub(repo)
    assert mrn.run(gh, "success", a, RUN).startswith("none:") and not gh.issues
    return "a green run leaves the decision to a tip whose tests have not finished or are not listed"


def test_a_lagging_issue_list_is_read_again_before_doing_nothing_on_green():
    repo, gh, a, b = red_main()
    t = commit_on_main(repo, "pin.txt", "New wording\n", "fix the pin (#1508)")
    gh.results[t] = "success"
    real, calls = gh.open_issues, []

    def lagging():
        calls.append(1)
        return [] if len(calls) == 1 else real()   # the first read misses the new issue
    gh.open_issues = lagging
    assert mrn.run(gh, "success", t, RUN).startswith("closed"), gh.issues
    return "a green tip re-reads an empty issue list once before concluding nothing is open"


def test_earlier_red_commit_is_called_out_as_the_earlier_start():
    repo, gh, a, b = red_main()
    assert mrn.run(gh, "failure", a, RUN).startswith("commented")
    assert "started at or before this merge" in gh.issues[0]["comments"][-1]
    return "an earlier red run comments that the failure started at or before it"


def test_still_red_comments_without_a_second_issue():
    repo, gh, a, b = red_main()
    d = commit_on_main(repo, "other.txt", "x\n", "unrelated (#1503)")
    assert mrn.run(gh, "failure", d, RUN).startswith("commented")
    assert len(gh.issues) == 1 and "Still red" in gh.issues[0]["comments"][-1]
    return "a later red run comments on the open issue"


def test_duplicate_issues_are_merged_and_all_closed_when_green():
    repo, gh, a, b = red_main()
    gh.create_issue("dupe", f"{mrn.MARKER}{b} -->")                  # a raced second notifier
    d = commit_on_main(repo, "other.txt", "x\n", "unrelated (#1503)")
    out = mrn.run(gh, "failure", d, RUN)
    assert "closed duplicates [102]" in out, out
    assert [i["state"] for i in gh.issues] == ["open", "closed"]
    gh.create_issue("dupe again", f"{mrn.MARKER}{b} -->")
    c = commit_on_main(repo, "pin.txt", "New wording\n", "fix the pin (#1508)")
    gh.results[c] = "success"
    assert mrn.run(gh, "success", c, RUN) == "closed #101, #103"
    assert all(i["state"] == "closed" for i in gh.issues)
    return "duplicates are closed into the oldest; a green tip closes every open one"


def test_pure_helpers():
    assert mrn.pr_number("fix: thing (#12) (#34)\n\nbody (#99)") == "34"
    assert mrn.pr_number("direct push") is None and mrn.pr_number("") is None
    sha = "a" * 40
    subject = {"sha": sha, "pr": None, "parent": None, "parent_result": None}
    assert mrn.tip_state("cancelled", "success") is None
    assert mrn.tip_state("failure", "success") == "success"
    assert mrn.tip_state("success", "pending") == "pending"
    assert mrn.tip_state("failure", "none") == "pending"
    assert mrn.decide(None, "cancelled", subject, RUN, [], sha, lambda a, b: True)[0] == "none"
    action, (title, body) = mrn.decide("failure", "failure", subject, RUN, [], sha,
                                       lambda a, b: True, notify="@owner")
    assert action == "open" and "PR unknown" in body and body.startswith("@owner") and "(#" not in title
    assert "no hook-tests push run" in mrn._parent_line("b" * 40, "none")
    names = mrn.TEST_JOBS
    ok = [{"name": n, "conclusion": "success"} for n in names]
    notifier_red = ok + [{"name": "Report a red main", "conclusion": "failure"}]
    assert mrn.jobs_result(notifier_red) == "success", "the notifier's own job must not count"
    assert mrn.jobs_result([{"name": names[0], "conclusion": "timed_out"}, ok[1]]) == "failure"
    assert mrn.jobs_result([ok[0], {"name": names[1], "conclusion": None}]) == "pending"
    assert mrn.jobs_result([]) == "pending", "a run whose test jobs are not listed yet is pending"
    return "PR extraction, result fallbacks, parent wording and job-only results"


def _done(obj):
    return subprocess.CompletedProcess([], 0, stdout=json.dumps(obj), stderr="")


def test_github_class_against_canned_gh_output():
    gh = mrn.GitHub("o/r")
    gh.RETRY_DELAYS = (0, 0)
    issues = [
        {"number": 5, "body": f"{mrn.MARKER}{'c' * 40} -->", "user": {"login": mrn.BOT}},
        {"number": 3, "body": f"{mrn.MARKER}{'d' * 40} -->", "user": {"login": mrn.BOT}},
        {"number": 4, "body": f"{mrn.MARKER}{'e' * 40} -->", "user": {"login": mrn.BOT},
         "pull_request": {}},
        {"number": 6, "body": f"{mrn.MARKER}{'f' * 40} -->", "user": {"login": "someone"}},
        {"number": 7, "body": "no marker", "user": {"login": mrn.BOT}},
    ]
    with mock.patch.object(mrn.subprocess, "run", return_value=_done(issues)) as m:
        assert gh.open_issues() == [{"number": 3, "first": "d" * 40}, {"number": 5, "first": "c" * 40}]
        assert "creator=github-actions%5Bbot%5D" in m.call_args[0][0][2]
    for status, want in (("ahead", True), ("identical", True), ("behind", False), ("diverged", False)):
        with mock.patch.object(mrn.subprocess, "run", return_value=_done({"status": status})):
            assert gh.ancestry("a", "b") is want, status
    jobs = {"jobs": [{"name": n, "conclusion": "success"} for n in mrn.TEST_JOBS]
            + [{"name": "Report a red main", "conclusion": "failure"}]}
    with mock.patch.object(mrn.subprocess, "run", side_effect=[_done({"workflow_runs": [{"id": 9}]}),
                                                               _done(jobs)]) as m:
        assert gh.tests_result("s") == "success"
        assert m.call_args[0][0][2] == "repos/o/r/actions/runs/9/jobs?per_page=100"
    with mock.patch.object(mrn.subprocess, "run", return_value=_done({"workflow_runs": []})):
        assert gh.tests_result("s") == "none"
    err = subprocess.CalledProcessError(1, "gh", stderr="HTTP 502 Bad Gateway")
    with mock.patch.object(mrn.subprocess, "run", side_effect=[err, _done({"object": {"sha": "t"}})]), \
            redirect_stderr(io.StringIO()):
        assert gh.tip() == "t", "a read is retried after a transient failure"
    buf = io.StringIO()
    with mock.patch.object(mrn.subprocess, "run", side_effect=err) as m, redirect_stderr(buf):
        try:
            gh.comment(1, "x")
            raise AssertionError("a failed write must raise")
        except subprocess.CalledProcessError:
            pass
        assert m.call_count == 1, "a write is never retried: it could post twice"
    assert "HTTP 502 Bad Gateway" in buf.getvalue(), "gh's stderr must reach the job log"
    return "filters, ancestry statuses, job-only results, read retries and write no-retry"


def _rm_readonly(func, path, _):
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _run_case(t):
    """Run one test and return (passed, its report line) instead of printing it."""
    try:
        return True, f"PASS {t.__name__}: {t()}"
    except Exception as e:  # report every test, then fail the file
        return False, f"FAIL {t.__name__}: {type(e).__name__}: {e}"


# These patch subprocess.run for the whole process, so they run alone, before the pool starts.
_SERIAL = {"test_github_class_against_canned_gh_output", "test_pure_helpers"}


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    try:
        results = {t: _run_case(t) for t in tests if t.__name__ in _SERIAL}
        # The git tests wait mostly on process launches, which overlap well (dev-env#1681). Each
        # works in its own copy, and the templates are built here, before the pool shares them.
        try:
            merged_main()
        except Exception:  # noqa: BLE001 -- each test that needs it rebuilds it and reports the failure
            pass
        with ThreadPoolExecutor(4) as pool:
            pooled = [t for t in tests if t.__name__ not in _SERIAL]
            results.update(zip(pooled, pool.map(_run_case, pooled)))
        for t in tests:
            ok, line = results[t]
            failed += not ok
            print(line)
    finally:
        for d in _TEMP_DIRS:
            shutil.rmtree(d, onerror=_rm_readonly)
    print(f"{len(tests) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
