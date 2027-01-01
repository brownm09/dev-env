#!/usr/bin/env python3
"""Tests for housekeeping.py's asset checks: `assets` and `delete --assets-of` (dev-env#1793).

Required when changing claude/scripts/housekeeping.py's asset checks, or test_housekeeping.py's shared fixtures.
Run: py -3 claude/scripts/tests/test_housekeeping_assets.py

Split from test_housekeeping.py (dev-env#1777), as test_housekeeping_folders.py was: each of these
classes makes hundreds of git calls, and in one file they outran the runner's 300 s per-file
limit on a loaded machine. The fixtures (CopiedFixture, make_repo) are imported from
test_housekeeping.py.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import time
import unittest
from unittest import mock
from pathlib import Path

from test_housekeeping import CopiedFixture, hk, make_repo, sh  # puts scripts/ on the path
from _worktree_liveness import encode_project_slug  # noqa: E402


class AssetsTest(CopiedFixture):
    """`assets` and `delete --assets-of`: what an archived session left, and what is safe (dev-env#1793)."""

    NAMES = ("done", "live", "handover", "squash", "unpushed", "dirty", "later", "closing", "accent", "reset",
             "reused")

    @classmethod
    def build(cls, root):
        cls.root = root / "Git"
        cls.root.mkdir()
        canon = make_repo(cls.root / "r")
        (canon / ".git" / "info" / "exclude").write_text(".claude/\nnode_modules/\n", encoding="utf-8")
        init = subprocess.run(["git", "-C", str(canon), "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()
        cls.wt = {}
        for name in cls.NAMES:
            path = canon / ".claude" / "worktrees" / f"w-{name}"
            sh(canon, "worktree", "add", "-q", "-b", f"{name}-br", str(path), init)
            cls.wt[name] = path
        # Pushed: the branch's commit is on a remote, and its worktree holds node_modules.
        for name in ("done", "live", "handover", "later", "closing"):
            (cls.wt[name] / f"{name}.txt").write_text(name, encoding="utf-8")
            sh(cls.wt[name], "add", ".")
            sh(cls.wt[name], "commit", "-q", "-m", name)
            sh(cls.wt[name], "update-ref", f"refs/remotes/origin/{name}-br", "HEAD")
        (cls.wt["done"] / "node_modules").mkdir()
        (cls.wt["done"] / "node_modules" / "m.js").write_text("x", encoding="utf-8")
        # Squash-merged: the branch's commit is on no remote, but main has the same change.
        for where, message in ((cls.wt["squash"], "the change"), (canon, "the change (#7)")):
            (where / "a.txt").write_text("squashed", encoding="utf-8")
            sh(where, "commit", "-q", "-am", message)
        # The same squash merge, of a file with a non-ASCII name.
        for where, message in ((cls.wt["accent"], "accent"), (canon, "accent (#8)")):
            (where / "\N{LATIN SMALL LETTER E WITH ACUTE}.txt").write_text("accent", encoding="utf-8")
            sh(where, "add", ".")
            sh(where, "commit", "-q", "-m", message)
        # A commit reset away: only the branch's and the worktree's reflogs hold it.
        (cls.wt["reset"] / "r.txt").write_text("wip", encoding="utf-8")
        sh(cls.wt["reset"], "add", ".")
        sh(cls.wt["reset"], "commit", "-q", "-m", "wip")
        sh(cls.wt["reset"], "reset", "-q", "--hard", "HEAD~1")
        # Another repo with a worktree on a branch of the same name as one of r's.
        r2 = make_repo(cls.root / "r2", slug="o/r2")
        sh(r2, "worktree", "add", "-q", "-b", "done-br", str(r2 / ".claude" / "worktrees" / "w-r2"))
        # Work on no remote and not on main.
        (cls.wt["unpushed"] / "u.txt").write_text("mine", encoding="utf-8")
        sh(cls.wt["unpushed"], "add", ".")
        sh(cls.wt["unpushed"], "commit", "-q", "-m", "mine")
        (cls.wt["dirty"] / "a.txt").write_text("uncommitted", encoding="utf-8")
        sh(canon, "update-ref", "refs/remotes/origin/main", "main")
        sh(canon, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        cls.scratch = root / "scratch"
        cls.scratch.mkdir()
        (cls.scratch / "w-done_pr_body.md").write_text("x", encoding="utf-8")
        (cls.scratch / "w-live_pr_body.md").write_text("x", encoding="utf-8")
        cls.notes = root / "notes"
        (cls.notes / "mgr").mkdir(parents=True)
        (cls.notes / "mgr" / "row2-handover.md").write_text("Continue in w-handover: the PR is open.",
                                                           encoding="utf-8")
        cls.workstreams = root / "workstreams"
        cls.workstreams.mkdir()
        cls.list_file = root / "sessions.json"
        cls.archived_file = root / "sessions-all.json"

    def setUp(self):
        super().setUp()
        # Each session was last active now, after everything the fixture did in its folders.
        last = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 1))
        sessions = [{"sessionId": f"local_{n}", "title": n, "cwd": str(self.wt[n]), "branch": f"{n}-br",
                     "isArchived": True, "lastActivityAt": last} for n in self.NAMES]
        sessions.append({"sessionId": "local_main", "title": "main", "cwd": str(self.root / "r"),
                         "branch": "done-br", "isArchived": True, "lastActivityAt": last})
        opened = [{"sessionId": "local_open", "title": "open", "cwd": str(self.wt["live"]),
                   "branch": "live-br", "isArchived": False}]
        self.list_file.write_text(json.dumps(opened), encoding="utf-8")
        self.archived_file.write_text(json.dumps(sessions + opened), encoding="utf-8")
        self.projects = self.base / "projects"
        names = ("default_projects_root", "fetch_prs", "fetch_remotes", "gh_json", "notes_roots",
                 "WORKSTREAMS_DIR", "SCRATCH_DIR", "AUDIT_LOG")
        self.saved = {n: getattr(hk, n) for n in names}
        self.addCleanup(lambda: [setattr(hk, n, v) for n, v in self.saved.items()])
        hk.default_projects_root = lambda: self.projects
        hk.fetch_prs = lambda slug, branch, n: []
        hk.fetch_remotes = lambda cwd, common, fresh=False: ""
        hk.gh_json = lambda path: []
        hk.notes_roots = lambda: [self.notes]
        hk.WORKSTREAMS_DIR = self.workstreams
        hk.SCRATCH_DIR = self.scratch
        hk.AUDIT_LOG = self.base / "audit.jsonl"

    def transcript(self, name, *entries, mtime=None):
        d = self.projects / encode_project_slug(str(self.wt[name]))
        d.mkdir(parents=True, exist_ok=True)
        f = d / "t.jsonl"
        f.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
        if mtime:
            os.utime(f, (mtime, mtime))

    def run_cmd(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = hk.main(list(argv))
        return rc, json.loads(out.getvalue())

    def assets(self, *names):
        args = ["assets", "--root", str(self.root), "--list-file", str(self.list_file),
                               "--archived-file", str(self.archived_file)]
        for n in names:
            args += ["--session", f"local_{n}"]
        rc, out = self.run_cmd(*args)
        self.assertEqual(rc, 0)
        return {o["title"]: {(r["kind"], Path(r.get("path") or r.get("branch")).name): r for r in o["assets"]}
                for o in out["sessions"]}

    def test_clean_pushed_session_assets_are_deleted(self):
        reads = []
        real = hk.run

        def counting(args, **kw):
            if args[-3:] == ["remote", "get-url", "origin"]:
                reads.append(hk.norm(args[args.index("-C") + 1]))
            return real(args, **kw)
        with mock.patch.object(hk, "run", counting):
            rows = self.assets("done")["done"]
        # Each git call is a process start: one run reads each clone's origin once (dev-env#1777).
        self.assertEqual(sorted(reads), sorted(hk.norm(self.root / n) for n in ("r", "r2")))
        self.assertEqual(rows[("worktree", "w-done")]["action"], "delete", rows)
        self.assertEqual(rows[("branch", "done-br")]["action"], "delete", rows)
        self.assertEqual(rows[("scratch", "w-done_pr_body.md")]["action"], "delete", rows)
        rc, out = self.run_cmd("delete", "--root", str(self.root), "--list-file", str(self.list_file),
                               "--archived-file", str(self.archived_file),
                               "--assets-of", "local_done")
        self.assertEqual(rc, 0, out)
        self.assertEqual({d["kind"] for d in out["deleted"] if d["deleted"]}, {"worktree", "branch", "scratch"})
        self.assertFalse(self.wt["done"].exists())
        self.assertFalse((self.scratch / "w-done_pr_body.md").exists())
        branches = subprocess.run(["git", "-C", str(self.root / "r"), "branch", "--list", "done-br"],
                                  capture_output=True, text=True).stdout
        self.assertEqual(branches.strip(), "")
        self.assertTrue(self.wt["live"].exists())  # another session's assets are untouched

    def test_folder_a_live_session_works_in_is_kept(self):
        rows = self.assets("live")["live"]
        for key in (("worktree", "w-live"), ("scratch", "w-live_pr_body.md")):
            self.assertEqual(rows[key]["action"], "keep", rows)
            self.assertIn("an open session works in it", rows[key]["why"])
        self.assertEqual(rows[("branch", "live-br")]["action"], "keep")  # checked out in the kept worktree

    def test_folder_named_in_a_handover_note_is_kept(self):
        rows = self.assets("handover")["handover"]
        self.assertEqual(rows[("worktree", "w-handover")]["action"], "keep", rows)
        self.assertIn("row2-handover.md", rows[("worktree", "w-handover")]["why"])

    def test_branch_named_in_a_handed_off_audit_line_is_kept(self):
        hk.AUDIT_LOG.write_text(json.dumps({"action": "handed-off", "ts": "2026-12-01T00:00:00Z", "sessionId": "x",
                                            "successor": "y", "items": ["branch: done-br"]}) + "\n",
                                encoding="utf-8")
        rows = self.assets("done")["done"]
        self.assertEqual(rows[("worktree", "w-done")]["action"], "keep", rows)
        self.assertIn("handed-off", rows[("worktree", "w-done")]["why"])

    def test_squash_merged_branch_is_deleted_by_diff(self):
        rows = self.assets("squash")["squash"]
        self.assertEqual(rows[("worktree", "w-squash")]["action"], "delete", rows)
        self.assertEqual(rows[("branch", "squash-br")]["action"], "delete", rows)
        self.assertIn("by diff", rows[("branch", "squash-br")]["why"])

    def test_inherited_commit_leaves_the_session_ready_and_the_worktree_kept(self):
        """dev-env#1827: an earlier user's commit in a reused worktree is the folder's, not the session's."""
        wt = self.wt["reused"]
        sh(wt, "checkout", "-q", "--detach")
        env = dict(os.environ, GIT_COMMITTER_DATE="2026-01-01T00:00:00Z", GIT_AUTHOR_DATE="2026-01-01T00:00:00Z")
        subprocess.run(["git", "-c", "core.hooksPath=", "-C", str(wt), "commit", "-q", "--allow-empty", "-m", "wip"],
                       check=True, capture_output=True, env=env)
        main = subprocess.run(["git", "-C", str(self.root / "r"), "rev-parse", "main"], capture_output=True,
                              text=True, check=True).stdout.strip()
        sh(wt, "checkout", "-q", main + "^{commit}")  # the app hands the folder to the next session
        s = next(x for x in json.loads(self.archived_file.read_text(encoding="utf-8")) if x["title"] == "reused")
        r = hk.assess_session(dict(s, state="idle"), {}, journal="j", prs_for=lambda *a: [],
                              journal_stubs=lambda *a: [], commit_prs=lambda *a: [])
        self.assertTrue(r["criteria"]["unpushed"]["met"], r["criteria"]["unpushed"])
        self.assertEqual(r["verdict"], "check-transcript")
        self.assertIn("detached HEAD: 1 commit(s) from before", r["criteria"]["unpushed"]["why"])
        rows = self.assets("reused")["reused"]
        self.assertEqual(rows[("worktree", "w-reused")]["action"], "keep", rows)
        self.assertIn("commits no branch or remote has", rows[("worktree", "w-reused")]["why"])

    def test_work_on_no_remote_keeps_the_branch(self):
        rows = self.assets("unpushed")["unpushed"]
        # The worktree may go: its branch stays in the clone, and the branch's own row keeps it.
        self.assertEqual(rows[("worktree", "w-unpushed")]["action"], "delete", rows)
        self.assertEqual(rows[("branch", "unpushed-br")]["action"], "keep", rows)
        self.assertIn("not on origin/main", rows[("branch", "unpushed-br")]["why"])
        rc, out = self.run_cmd("delete", "--root", str(self.root), "--list-file", str(self.list_file),
                               "--archived-file", str(self.archived_file),
                               "--assets-of", "local_unpushed")
        self.assertEqual(rc, 0, out)
        tip = subprocess.run(["git", "-C", str(self.root / "r"), "rev-parse", "--verify", "unpushed-br"],
                             capture_output=True, text=True)
        self.assertEqual(tip.returncode, 0)

    def test_uncommitted_work_keeps_the_worktree(self):
        rows = self.assets("dirty")["dirty"]
        self.assertEqual(rows[("worktree", "w-dirty")]["action"], "keep", rows)
        self.assertIn("uncommitted", rows[("worktree", "w-dirty")]["why"])

    def test_transcript_entry_after_its_last_activity_keeps_it(self):
        later = time.time() + 600
        self.transcript("later", {"timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(later))}, mtime=later)
        rows = self.assets("later")["later"]
        self.assertEqual(rows[("worktree", "w-later")]["action"], "keep", rows)
        self.assertIn("after this session's last activity", rows[("worktree", "w-later")]["why"])

    def test_closing_line_written_on_archive_is_its_own(self):
        # Archiving stops the process, which appends a summary line with no timestamp.
        self.transcript("closing", {"timestamp": "2026-12-01T00:00:00Z"}, {"totalCostUSD": 1})
        rows = self.assets("closing")["closing"]
        self.assertEqual(rows[("worktree", "w-closing")]["action"], "delete", rows)

    def test_open_session_is_refused(self):
        rc, out = self.run_cmd("assets", "--root", str(self.root), "--list-file", str(self.list_file),
                               "--archived-file", str(self.archived_file),
                               "--session", "local_open")
        self.assertEqual(out["sessions"][0]["refused"], "still open: archive it first")
        rc, out = self.run_cmd("delete", "--root", str(self.root), "--list-file", str(self.list_file),
                               "--archived-file", str(self.archived_file),
                               "--assets-of", "local_open")
        self.assertEqual(rc, 1)
        self.assertTrue(self.wt["live"].exists())

    def test_open_session_cwd_ignores_archived_sessions(self):
        # A list made with include_archived holds archived folders: they are not protected.
        self.assertNotIn(str(self.wt["done"]), hk.live_session_cwds(str(self.archived_file)))
        self.assertIn(str(self.wt["live"]), hk.live_session_cwds(str(self.archived_file)))

    def test_branch_ties_only_a_worktree_in_its_own_clone(self):
        # r2 has a worktree on a branch of the same name as done's: a different repo's work.
        rows = self.assets("done")["done"]
        self.assertNotIn(("worktree", "w-r2"), rows)
        # A session in a main clone ties nothing by branch: its branch may be anyone's.
        rows = self.assets("main")["main"]
        self.assertFalse([k for k in rows if k[0] == "worktree"], rows)

    def test_squash_merged_non_ascii_file_is_on_main_by_diff(self):
        rows = self.assets("accent")["accent"]
        self.assertEqual(rows[("branch", "accent-br")]["action"], "delete", rows)
        self.assertIn("by diff", rows[("branch", "accent-br")]["why"])

    def test_commits_reset_away_keep_the_branch_and_worktree(self):
        rows = self.assets("reset")["reset"]
        self.assertEqual(rows[("worktree", "w-reset")]["action"], "keep", rows)
        self.assertIn("HEAD reflog holds commits", rows[("worktree", "w-reset")]["why"])
        self.assertEqual(rows[("branch", "reset-br")]["action"], "keep", rows)
        # With the worktree gone, the branch's own reflog still keeps it.
        why = hk.branch_reflog_lost(self.root / "r", "reset-br", "main")
        self.assertIn("reset or amended away", why or "")
        self.assertIsNone(hk.branch_reflog_lost(self.root / "r", "done-br", "main"))

    def test_reflog_entry_after_its_last_activity_keeps_it_unless_it_moves_nothing(self):
        # Reflog entries carry the committer date, so the test can place them after the session.
        env = dict(os.environ, GIT_COMMITTER_DATE=f"{int(time.time()) + 1000} +0000")
        wt = self.wt["closing"]
        head = subprocess.run(["git", "-C", str(wt), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        # A tool rewriting HEAD to where it already is, with no message: not work.
        subprocess.run(["git", "-C", str(wt), "update-ref", "HEAD", head], env=env, check=True)
        rows = self.assets("closing")["closing"]
        self.assertEqual(rows[("worktree", "w-closing")]["action"], "delete", rows)
        # A commit made after the session's last activity: someone else's work.
        subprocess.run(["git", "-c", "core.hooksPath=", "-C", str(wt), "commit", "-q", "--allow-empty", "-m", "later"],
                       env=env, check=True)
        rows = self.assets("closing")["closing"]
        self.assertEqual(rows[("worktree", "w-closing")]["action"], "keep", rows)
        self.assertIn("HEAD reflog has an entry after", rows[("worktree", "w-closing")]["why"])

    def test_scratch_file_a_note_names_is_kept(self):
        (self.scratch / "w-closing_plan.md").write_text("x", encoding="utf-8")
        (self.notes / "mgr" / "row3.md").write_text("Read w-closing_plan.md first.", encoding="utf-8")
        rows = self.assets("closing")["closing"]
        self.assertEqual(rows[("scratch", "w-closing_plan.md")]["action"], "keep", rows)
        self.assertIn("row3.md", rows[("scratch", "w-closing_plan.md")]["why"])

    def test_worktree_changed_after_assessment_is_not_removed(self):
        real = hk.assess_assets

        def assess_then_dirty(s, **kw):
            out = real(s, **kw)
            (self.wt["done"] / "late.txt").write_text("new work", encoding="utf-8")
            return out
        hk.assess_assets = assess_then_dirty
        self.addCleanup(setattr, hk, "assess_assets", real)
        rc, out = self.run_cmd("delete", "--root", str(self.root), "--list-file", str(self.list_file),
                               "--archived-file", str(self.archived_file), "--assets-of", "local_done")
        self.assertTrue(self.wt["done"].exists())
        self.assertTrue(any("changed since it was assessed" in k["why"] for k in out["kept"]), out)


if __name__ == "__main__":
    unittest.main(verbosity=1)
