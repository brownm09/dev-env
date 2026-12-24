#!/usr/bin/env python3
"""Cloud-session (CLAUDE_CODE_REMOTE=true) REST fallbacks and skips for scripts that called `gh pr` (dev-env#1410).

Required when changing `_gh_rest.py`, the cloud branch of `_hookio.py` (`confirm_merge_via_gh`),
`post-pr-merge-project.py`, `pr-merge-reminder.py`, `pre-merge-findings-gate.py`,
`pre-auto-merge-checkpoint-gate.py`, or the cloud skip in `prune-merged-worktrees.py`,
`reclaim-worktree-disk.py`, `reconcile-late-stubs.py`, `reconcile-project-board.py`,
`merge-ready.sh` or `merge-stale-pr.sh`.
Run: `py -3 claude/scripts/tests/test_gh_rest_cloud.py`

A stub `gh` rejects `pr` and `issue` subcommands (exit 1, and records every call), and answers
`gh api` from canned REST payloads. Each test asserts the script got its data (or skipped) AND
that the stub never saw a `pr`/`issue` call.

The stub is reached by rewriting any `gh` argv at `subprocess.Popen` (`route_gh`), not by putting
a shim on PATH: on Windows `CreateProcess` resolves only `gh`/`gh.exe`, so a `gh.cmd` shim is
never found and the real CLI would answer instead. A Python script run as a child process gets
the same routing through this file's `--routed <stub> <script> [args]` mode.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)

from _heartbeat_isolation import isolate_heartbeat  # noqa: E402
from _patient_timeouts import patient_timeouts  # noqa: E402

isolate_heartbeat()

# The findings gate ends its whole read within READ_BUDGET_SECONDS (24 s) and then fails open. On
# a loaded machine the stub's several Python launches can outlast that, so the read came back
# None (dev-env#1768). These tests are about where the data comes from, not about that budget.
PATIENT_BUDGET_SECONDS = 600

STUB_PY = r'''
import json, os, sys
a = sys.argv[1:]
with open(os.environ["GH_STUB_LOG"], "a") as f:
    f.write(" ".join(a) + "\n")
if a[:1] in (["pr"], ["issue"]):
    sys.stderr.write("GraphQL not supported by the cloud proxy\n"); sys.exit(1)
if a[-1:] == ["user"]:  # _gh_rest.pr_view's viewer lookup for viewerDidAuthor
    print(json.dumps({"login": "me"})); sys.exit(0)
path = [x for x in a if x.startswith("repos/")][0]
P = {"html_url": "https://github.com/o/r/pull/7", "number": 7, "state": "closed", "body": "Closes #3",
     "merged_at": "2026-01-01T00:00:00Z", "title": "T"}
if "/comments" in path:
    out = [[{"body": "<!-- review-findings: blocking=1 non_blocking=0 -->", "created_at": "2026-01-02T00:00:00Z", "user": {"login": "me"}}]]
elif path.endswith("/commits?per_page=100"):
    out = [[{"commit": {"committer": {"date": "2026-01-01T00:00:00Z"}}}]]
elif "/pulls?" in path:
    out = [dict(P, state="open", merged_at=None)]
else:
    out = P
print(json.dumps(out))
'''

SKIP_NOTE = "[cloud] skipped: CLAUDE_CODE_REMOTE=true"


def route_gh(stub):
    """Send every list-form `gh` / `gh.exe` argv to *stub*, on every OS."""
    orig = subprocess.Popen.__init__

    def init(self, args, *a, **kw):
        if isinstance(args, (list, tuple)) and args and \
                os.path.splitext(os.path.basename(str(args[0])))[0].lower() == "gh":
            args = [sys.executable, stub, *args[1:]]
        orig(self, args, *a, **kw)

    subprocess.Popen.__init__ = init
    return orig


def git_bash():
    """Git's bash: on Windows `shutil.which("bash")` can be the WSL launcher in System32."""
    found = shutil.which("bash")
    if found and not any(p in found.lower() for p in ("system32", "windowsapps")):
        return found
    git_dir = os.path.dirname(os.path.realpath(shutil.which("git") or ""))
    for hops in ("", "..", os.path.join("..", "..")):
        candidate = os.path.normpath(os.path.join(git_dir, hops, "bin", "bash.exe"))
        if os.path.isfile(candidate):
            return candidate
    raise AssertionError("no Git bash found")


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), os.path.join(SCRIPTS, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class CloudRest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.log = os.path.join(d, "calls.log")
        open(self.log, "w").close()
        self.stub = os.path.join(d, "stub.py")
        with open(self.stub, "w") as f:
            f.write(STUB_PY)
        # For bash scripts only: bash resolves `gh` by exact name on PATH, so this shim is found first.
        self.bin = os.path.join(d, "bin")
        os.mkdir(self.bin)
        with open(os.path.join(self.bin, "gh"), "w", newline="\n") as f:
            f.write(f'#!/bin/sh\nexec "{sys.executable}" "{self.stub}" "$@"\n'.replace("\\", "/"))
        os.chmod(os.path.join(self.bin, "gh"), 0o755)
        self._env = dict(os.environ)
        os.environ.update({"CLAUDE_CODE_REMOTE": "true", "GH_STUB_LOG": self.log})
        os.environ.pop("MERGE_GATE_TEST_JSON", None)
        self._orig_init = route_gh(self.stub)
        # `_open_pr_for_cwd` gives git 5 s and returns None when it runs out (dev-env#1768).
        self._restore_timeouts = patient_timeouts()
        self.repo = os.path.join(d, "repo")
        subprocess.run(["git", "init", "-q", "-b", "feat", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "remote", "add", "origin", "https://github.com/o/r.git"], check=True)

    def tearDown(self):
        subprocess.Popen.__init__ = self._orig_init
        self._restore_timeouts()
        os.environ.clear()
        os.environ.update(self._env)
        self.tmp.cleanup()

    def calls(self):
        with open(self.log) as f:
            return f.read().splitlines()

    def assertNoGraphql(self, expect_calls=True):
        calls = self.calls()
        if expect_calls:
            self.assertTrue(calls, "stub gh was never called at all")
        self.assertFalse([c for c in calls if c.split()[0] in ("pr", "issue")], calls)

    def run_routed(self, script, *args):
        return subprocess.run([sys.executable, os.path.abspath(__file__), "--routed", self.stub,
                               os.path.join(SCRIPTS, script), *args],
                              capture_output=True, text=True, cwd=self.repo)

    def test_confirm_merge_via_gh(self):
        mod = load("_hookio")
        self.assertEqual(mod.confirm_merge_via_gh(7, "o/r", self.repo), 7)
        self.assertEqual(mod.confirm_merge_via_gh(None, "", self.repo), 7)
        self.assertNoGraphql()

    def test_get_pr_body(self):
        self.assertEqual(load("post-pr-merge-project").get_pr_body(7, "o/r"), "Closes #3")
        self.assertNoGraphql()

    def test_open_pr_for_cwd(self):
        pr = load("pr-merge-reminder")._open_pr_for_cwd(self.repo)
        self.assertEqual(pr["number"], 7)
        self.assertNoGraphql()

    def test_branch_lookup_prefers_open_and_encodes_branch(self):
        import _gh_rest
        self.assertEqual(_gh_rest.resolve_pr("fix#1&x+y", "o/r", self.repo), ("o/r", 7))
        self.assertEqual(self.calls(), ["api repos/o/r/pulls?state=open&head=o:fix%231%26x%2By&per_page=1"])

    def test_findings_gate_fetch_and_block(self):
        gate = load("pre-merge-findings-gate")
        gate.READ_BUDGET_SECONDS = PATIENT_BUDGET_SECONDS
        pr = gate._fetch_pr_json(["gh", "pr", "view", "7", "--repo", "o/r", "--json", "comments,body,number,url"],
                                 self.repo)
        self.assertEqual(pr["number"], 7)
        self.assertIn("review-findings", pr["comments"][0]["body"])
        payload = json.dumps({"tool_name": "Bash", "cwd": self.repo,
                              "tool_input": {"command": "gh pr merge 7 --repo o/r --squash"}})
        r = subprocess.run([sys.executable, os.path.abspath(__file__), "--routed", self.stub,
                            os.path.join(SCRIPTS, "pre-merge-findings-gate.py")], input=payload,
                           capture_output=True, text=True, cwd=self.repo)
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)  # open finding, no disposition -> blocked
        self.assertNoGraphql()

    def test_auto_merge_gate_fetch_has_commits(self):
        gate = load("pre-merge-findings-gate")
        gate.READ_BUDGET_SECONDS = PATIENT_BUDGET_SECONDS
        pr = gate._fetch_pr_json(["gh", "pr", "view", "--json", "comments,body,number,commits"], self.repo)
        self.assertEqual(pr["commits"][-1]["committedDate"], "2026-01-01T00:00:00Z")
        self.assertEqual(pr["comments"][0]["createdAt"], "2026-01-02T00:00:00Z")
        self.assertNoGraphql()

    def test_python_utilities_skip_in_cloud(self):
        cases = [("prune-merged-worktrees.py", [], 0), ("reclaim-worktree-disk.py", [], 0),
                 ("reconcile-project-board.py", [], 0), ("reconcile-late-stubs.py", ["draft/2026-01-01"], 1)]
        for script, args, code in cases:
            with self.subTest(script=script):
                r = self.run_routed(script, *args)
                self.assertEqual(r.returncode, code, r.stderr + r.stdout)
                self.assertIn(SKIP_NOTE, r.stderr)
        self.assertNoGraphql(expect_calls=False)

    def test_shell_utilities_skip_in_cloud(self):
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"], JOURNAL_REPO=self.repo)
        for script, code in (("merge-ready.sh", 0), ("merge-stale-pr.sh", 1)):
            with self.subTest(script=script):
                r = subprocess.run([git_bash(), os.path.join(SCRIPTS, script).replace("\\", "/"), "5"],
                                   capture_output=True, text=True, env=env, cwd=self.repo)
                self.assertEqual(r.returncode, code, r.stderr + r.stdout)
                self.assertIn(SKIP_NOTE, r.stderr)
        self.assertNoGraphql(expect_calls=False)


def _run_routed(stub, script, args):
    import runpy
    route_gh(stub)
    patient_timeouts()
    sys.path.insert(0, os.path.dirname(script))
    sys.argv = [script, *args]
    if os.path.basename(script) == "pre-merge-findings-gate.py":
        # Its read budget is a module constant, so set it before main() rather than run the file.
        gate = load("pre-merge-findings-gate")
        gate.READ_BUDGET_SECONDS = PATIENT_BUDGET_SECONDS
        gate.main()
        return
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--routed"]:
        _run_routed(sys.argv[2], sys.argv[3], sys.argv[4:])
    else:
        unittest.main()
