#!/usr/bin/env python3
"""Cloud-session (CLAUDE_CODE_REMOTE=true) REST fallbacks for hooks that called `gh pr` (dev-env#1410).

Required when changing `_gh_rest.py`, or the cloud branch of `_hookio.py` (`confirm_merge_via_gh`),
`post-pr-merge-project.py` (`get_pr_body`), `pr-merge-reminder.py` (`_open_pr_for_cwd`) or
`pre-merge-findings-gate.py` / `pre-auto-merge-checkpoint-gate.py` (`_fetch_pr_json`).
Run: `py -3 claude/scripts/tests/test_gh_rest_cloud.py`

A stub `gh` on PATH rejects `pr` and `issue` subcommands (exit 1, and records the call), and
answers `gh api` from canned REST payloads. Each test asserts the hook got its data AND that
the stub never saw a `pr`/`issue` call.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)

from _heartbeat_isolation import isolate_heartbeat  # noqa: E402

isolate_heartbeat()

STUB_PY = r'''
import json, os, sys
a = sys.argv[1:]
with open(os.environ["GH_STUB_LOG"], "a") as f:
    f.write(" ".join(a) + "\n")
if a[:1] in (["pr"], ["issue"]):
    sys.stderr.write("GraphQL not supported by the cloud proxy\n"); sys.exit(1)
path = [x for x in a if x.startswith("repos/")][0]
P = {"html_url": "https://github.com/o/r/pull/7", "number": 7, "state": "closed", "body": "Closes #3",
     "merged_at": "2026-01-01T00:00:00Z", "title": "T"}
if "/comments" in path:
    out = [[{"body": "<!-- review-findings: blocking=1 non_blocking=0 -->", "created_at": "2026-01-02T00:00:00Z"}]]
elif path.endswith("/commits?per_page=100"):
    out = [[{"commit": {"committer": {"date": "2026-01-01T00:00:00Z"}}}]]
elif "/pulls?" in path:
    out = [dict(P, state="open", merged_at=None)]
else:
    out = P
print(json.dumps(out))
'''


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
        with open(os.path.join(d, "stub.py"), "w") as f:
            f.write(STUB_PY)
        with open(os.path.join(d, "gh"), "w") as f:
            f.write(f'#!/bin/sh\nexec "{sys.executable}" "{d}/stub.py" "$@"\n')
        os.chmod(os.path.join(d, "gh"), 0o755)
        with open(os.path.join(d, "gh.cmd"), "w") as f:
            f.write(f'@"{sys.executable}" "{d}\\stub.py" %*\r\n')
        self._env = dict(os.environ)
        os.environ.update({"PATH": d + os.pathsep + os.environ["PATH"], "CLAUDE_CODE_REMOTE": "true",
                           "GH_STUB_LOG": self.log})
        os.environ.pop("MERGE_GATE_TEST_JSON", None)
        self.repo = os.path.join(d, "repo")
        subprocess.run(["git", "init", "-q", "-b", "feat", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "remote", "add", "origin", "https://github.com/o/r.git"], check=True)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        self.tmp.cleanup()

    def assertNoGraphql(self):
        with open(self.log) as f:
            calls = f.read().splitlines()
        self.assertTrue(calls, "stub gh was never called at all")
        self.assertFalse([c for c in calls if c.split()[0] in ("pr", "issue")], calls)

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

    def test_findings_gate_fetch_and_block(self):
        gate = load("pre-merge-findings-gate")
        pr = gate._fetch_pr_json(["gh", "pr", "view", "7", "--repo", "o/r", "--json", "comments,body,number,url"],
                                 self.repo)
        self.assertEqual(pr["number"], 7)
        self.assertIn("review-findings", pr["comments"][0]["body"])
        payload = json.dumps({"tool_name": "Bash", "cwd": self.repo,
                              "tool_input": {"command": "gh pr merge 7 --repo o/r --squash"}})
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "pre-merge-findings-gate.py")], input=payload,
                           capture_output=True, text=True, cwd=self.repo)
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)  # open finding, no disposition -> blocked
        self.assertNoGraphql()

    def test_auto_merge_gate_fetch_has_commits(self):
        gate = load("pre-merge-findings-gate")
        pr = gate._fetch_pr_json(["gh", "pr", "view", "--json", "comments,body,number,commits"], self.repo)
        self.assertEqual(pr["commits"][-1]["committedDate"], "2026-01-01T00:00:00Z")
        self.assertEqual(pr["comments"][0]["createdAt"], "2026-01-02T00:00:00Z")
        self.assertNoGraphql()


if __name__ == "__main__":
    unittest.main()
