#!/usr/bin/env python3
"""Tests for main-red-notify.py (dev-env#1509), including the two-branches reproduction.

Required when changing `claude/scripts/main-red-notify.py` or the `main-red-notify` job in
`.github/workflows/hook-tests.yml`.
Run: `py -3 claude/scripts/tests/test_main_red_notify.py`

The reproduction mirrors #1497 and #1499: in a throwaway git repo, branch A adds a check that pins a
line of a skill file, branch B rewords that line. Each branch passes its check alone; merging both
fails. The fake GitHub below answers from that repo (commits, ancestry) and from the check results
the test records per commit, so `run()` sees what the workflow job would see.
"""
import importlib.util
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
_spec = importlib.util.spec_from_file_location("main_red_notify", os.path.join(HERE, "..", "main-red-notify.py"))
mrn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mrn)

RUN = "https://example.invalid/run"


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                          encoding="utf-8", check=True).stdout.strip()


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

    def commit(self, sha):
        parents = git(self.repo, "rev-list", "--parents", "-n", "1", sha).split()[1:]
        return (parents[0] if parents else None), git(self.repo, "log", "-1", "--format=%B", sha)

    def run_result(self, sha):
        return self.results.get(sha)

    def open_issue(self):
        for i in self.issues:
            if i["state"] == "open":
                return {"number": i["number"], "first": mrn._MARKER_RE.search(i["body"]).group(1)}
        return None

    def ancestry(self, a, b):
        return subprocess.run(["git", "-C", self.repo, "merge-base", "--is-ancestor", a, b]).returncode == 0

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


def build_two_branches():
    repo = tempfile.mkdtemp(prefix="mrn-")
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
    return repo, base, alone_a, alone_b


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
    write(repo, "pin.txt", "New wording\n")
    git(repo, "commit", "-q", "-am", "fix the pin (#1508)")
    c = git(repo, "rev-parse", "HEAD")
    gh.results[c] = check(repo)
    assert mrn.run(gh, gh.results[c], c, RUN).startswith("closed"), gh.issues
    assert "#1508" in issue["comments"][-1]
    return "two-branches case opens one issue naming the second merge, closed by the fix"


def test_out_of_order_runs_parent_pending_then_late_green_does_not_close():
    repo, base, _, _ = build_two_branches()
    gh = FakeGitHub(repo)
    a = squash_merge(repo, "pin", "pin the readout (#1497)")
    b = squash_merge(repo, "reword", "reword the readout (#1499)")
    # B's run finishes first, while A's is still running.
    out = mrn.run(gh, "failure", b, RUN)
    assert out.startswith("opened")
    assert "has no finished hook-tests run yet" in gh.issues[0]["body"]
    gh.results[b] = "failure"
    # A's green run finishes late: it does not contain B, so it must not close the issue.
    assert mrn.run(gh, "success", a, RUN).startswith("none:")
    assert gh.issues[0]["state"] == "open"
    return "late green run on an older commit leaves the issue open"


def test_earlier_red_commit_is_called_out_as_the_earlier_start():
    repo, base, _, _ = build_two_branches()
    gh = FakeGitHub(repo)
    a = squash_merge(repo, "pin", "pin the readout (#1497)")
    b = squash_merge(repo, "reword", "reword the readout (#1499)")
    mrn.run(gh, "failure", b, RUN)
    assert mrn.run(gh, "failure", a, RUN).startswith("commented")
    assert "started at or before this merge" in gh.issues[0]["comments"][-1]
    return "an earlier red run comments that the failure started at or before it"


def test_still_red_comments_once_per_run_without_a_second_issue():
    repo, base, _, _ = build_two_branches()
    gh = FakeGitHub(repo)
    squash_merge(repo, "pin", "pin the readout (#1497)")
    b = squash_merge(repo, "reword", "reword the readout (#1499)")
    mrn.run(gh, "failure", b, RUN)
    write(repo, "other.txt", "x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "unrelated (#1503)")
    d = git(repo, "rev-parse", "HEAD")
    assert mrn.run(gh, "failure", d, RUN).startswith("commented")
    assert len(gh.issues) == 1 and "Still red" in gh.issues[0]["comments"][-1]
    return "a later red run comments on the open issue"


def test_pr_number_and_unknown_result():
    assert mrn.pr_number("fix: thing (#12) (#34)\n\nbody (#99)") == "34"
    assert mrn.pr_number("direct push") is None
    assert mrn.pr_number("") is None
    action, _ = mrn.decide("cancelled", "a" * 40, None, RUN, None, None, None, lambda a, b: True)
    assert action == "none"
    action, (title, body) = mrn.decide("failure", "a" * 40, None, RUN, None, None, None,
                                       lambda a, b: True, notify="@owner")
    assert "PR unknown" in body and body.startswith("@owner") and "(#" not in title
    return "PR extraction falls back to unknown; non-success results do nothing"


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            print(f"PASS {t.__name__}: {t()}")
        except Exception as e:  # report every test, then fail the file
            failed += 1
            print(f"FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
