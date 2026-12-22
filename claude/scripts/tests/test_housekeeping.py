#!/usr/bin/env python3
"""Tests for housekeeping.py, the checks behind /housekeeping (dev-env#1714).

Required when changing claude/scripts/housekeeping.py or claude/skills/housekeeping/SKILL.md's use of it.
Run: py -3 claude/scripts/tests/test_housekeeping.py

Builds throwaway git repos, worktrees and plain folders in a temp directory, and fakes the gh and
journal lookups, so no network or real ~/Git is touched. Checks each archive criterion the script
settles, both met and unmet, and that every folder category lands where it should: a canonical
clone, a dirty worktree, a clone with unpushed commits and a folder a live session uses are never
offered, and `delete` refuses anything not offered.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import housekeeping as hk  # noqa: E402


def sh(cwd, *args):
    subprocess.run(["git", "-c", "core.hooksPath=", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def make_repo(path: Path, slug: str = "o/r", files=("a.txt", "b.txt", "c.txt", "d.txt")) -> Path:
    path.mkdir(parents=True)
    sh(path, "init", "-q", "-b", "main")
    sh(path, "config", "user.email", "t@example.com")
    sh(path, "config", "user.name", "t")
    for f in files:
        (path / f).write_text(f, encoding="utf-8")
    sh(path, "add", ".")
    sh(path, "commit", "-q", "-m", "init")
    sh(path, "remote", "add", "origin", f"https://github.com/{slug}.git")
    return path


def merged_pr(n=7, when="2026-12-01T00:00:00Z"):
    return {"number": n, "state": "closed", "merged_at": when, "url": f"u/{n}"}


def open_pr(n=8):
    return {"number": n, "state": "open", "merged_at": None, "url": f"u/{n}"}


class SessionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        make_repo(self.root / "r")
        self.cwd = str(self.root / "r" / ".claude" / "worktrees" / "x")

    def tearDown(self):
        self.tmp.cleanup()

    def assess(self, s, sessions=(), prs=(), stubs=()):
        by_parent = {}
        for c in sessions:
            by_parent.setdefault(c["startedBy"], []).append(c)
        return hk.assess_session(s, by_parent, journal="j",
                                 prs_for=lambda slug, b, n: list(prs),
                                 journal_stubs=lambda j, p, n, t: list(stubs))

    def session(self, sid="s1", **kw):
        base = {"sessionId": sid, "title": sid, "cwd": self.cwd, "branch": "claude/x", "state": "idle"}
        base.update(kw)
        return base

    def test_merged_and_journaled_is_check_transcript(self):
        r = self.assess(self.session(), prs=[merged_pr()], stubs=["sessions/r/a.stub.md"])
        self.assertEqual(r["repo"], "o/r")
        self.assertEqual(r["verdict"], "check-transcript")
        self.assertTrue(r["criteria"]["1_prs_merged"]["met"])
        self.assertTrue(r["criteria"]["5_journaled"]["met"])
        for name in hk.TRANSCRIPT_CRITERIA:
            self.assertIsNone(r["criteria"][name]["met"])

    def test_open_pr_fails_criterion_1(self):
        r = self.assess(self.session(), prs=[merged_pr(), open_pr()], stubs=["sessions/r/a.stub.md"])
        self.assertFalse(r["criteria"]["1_prs_merged"]["met"])
        self.assertIn("#8", r["criteria"]["1_prs_merged"]["why"])
        self.assertEqual(r["verdict"], "not-ready")

    def test_no_stub_after_merge_fails_criterion_5(self):
        r = self.assess(self.session(), prs=[merged_pr()], stubs=[])
        self.assertFalse(r["criteria"]["5_journaled"]["met"])
        self.assertEqual(r["verdict"], "not-ready")

    def test_busy_session_not_ready(self):
        r = self.assess(self.session(state="needs_input"))
        self.assertFalse(r["criteria"]["busy"]["met"])
        self.assertEqual(r["verdict"], "not-ready")

    def test_child_not_ready_fails_criterion_6(self):
        child = self.session("c1", startedBy="s1", state="working")
        r = self.assess(self.session(), sessions=[child])
        self.assertFalse(r["criteria"]["6_children"]["met"])
        self.assertIn("c1", r["criteria"]["6_children"]["why"])

    def test_ready_child_passes_criterion_6(self):
        child = self.session("c1", startedBy="s1")
        r = self.assess(self.session(), sessions=[child])
        self.assertTrue(r["criteria"]["6_children"]["met"])

    def test_child_cycle_terminates(self):
        a = self.session("a", startedBy="b")
        b = self.session("b", startedBy="a")
        r = self.assess(a, sessions=[a, b])
        self.assertIn(r["verdict"], ("check-transcript", "not-ready"))

    def test_scratch_cwd_has_no_repo(self):
        r = self.assess(self.session(cwd=str(self.root / "scratch"), branch=None))
        self.assertIsNone(r["repo"])
        self.assertTrue(r["criteria"]["1_prs_merged"]["met"])

    def commit_at(self, repo, epoch, message):
        env = dict(os.environ, GIT_COMMITTER_DATE=f"@{epoch} +0000", GIT_AUTHOR_DATE=f"@{epoch} +0000")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-c", "core.hooksPath=", "-C", str(repo), "commit", "-q", "-m", message], check=True,
                       capture_output=True, env=env)

    def test_journal_stub_after_merge_that_names_the_pr(self):
        merge = hk.iso_epoch("2026-12-01T00:00:00Z")
        j = make_repo(self.root / "journal", files=("x",))
        d = j / "sessions" / "r"
        d.mkdir(parents=True)
        (d / "2026-11-30_000000.stub.md").write_text("Opened PR #17.\n", encoding="utf-8")
        self.commit_at(j, int(merge) - 3600, "stub at PR open")
        self.assertEqual(hk.journal_stubs_after(j, "r", 17, merge), [])  # written before the merge
        (d / "2026-11-30_000000.manifest.jsonl").write_text(
            json.dumps({"prs_closed": [17]}) + "\n", encoding="utf-8")
        self.commit_at(j, int(merge) + 3600, "manifest only")
        self.assertEqual(hk.journal_stubs_after(j, "r", 17, merge), [])  # a manifest line doesn't count
        (d / "2026-11-30_000000.stub.md").unlink()
        self.commit_at(j, int(merge) + 7200, "compose removes stub")
        self.assertEqual(hk.journal_stubs_after(j, "r", 17, merge), [])  # deleting isn't updating
        (d / "2026-12-01_000000.stub.md").write_text("Merged #170 and https://github.com/o/r/pull/17.\n", encoding="utf-8")
        self.commit_at(j, int(merge) + 9000, "stub at merge")
        self.assertEqual(hk.journal_stubs_after(j, "r", 17, merge), ["sessions/r/2026-12-01_000000.stub.md"])
        self.assertEqual(hk.journal_stubs_after(j, "r", 1, merge), [])  # #170 is not #1 or #17


class FoldersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "Git"
        self.root.mkdir()
        canon = make_repo(self.root / "r")
        (self.root / "empty").mkdir()
        copy = self.root / "r-copy"
        (copy / "node_modules").mkdir(parents=True)
        for name in ("a.txt", "b.txt", "c.txt"):
            (copy / name).write_text("x", encoding="utf-8")
        home = self.root / "Home"
        home.mkdir()
        (home / ".obsidian").mkdir()
        (home / "note.md").write_text("x", encoding="utf-8")
        (self.root / "npm-ci-1.log").write_text("x", encoding="utf-8")
        (self.root / "notes.txt").write_text("x", encoding="utf-8")
        sh(canon, "worktree", "add", "-q", "-b", "dirty-br", str(self.root / "r-wt-dirty"))
        (self.root / "r-wt-dirty" / "a.txt").write_text("changed", encoding="utf-8")
        sh(canon, "worktree", "add", "-q", "-b", "merged-br", str(self.root / "r-wt-merged"))
        sh(canon, "worktree", "add", "-q", "-b", "open-br", str(self.root / "r-wt-open"))
        extra = make_repo(self.root / "r-extra")
        (extra / "e.txt").write_text("x", encoding="utf-8")
        sh(extra, "add", ".")
        sh(extra, "commit", "-q", "-m", "local only")
        (self.root / "in-use").mkdir()
        (self.root / "in-use" / "f").write_text("x", encoding="utf-8")
        tool = make_repo(self.root / "tool-clone", slug="o/tool")
        self.cfg = Path(self.tmp.name) / "switchyard"
        self.cfg.mkdir()
        (self.cfg / "c.json").write_text(json.dumps({"p": str(tool).replace("\\", "/")}), encoding="utf-8")
        self.old_cfgs, self.old_fetch = hk.SWITCHYARD_CONFIGS, hk.fetch_prs
        hk.SWITCHYARD_CONFIGS = (self.cfg,)
        hk.fetch_prs = self.prs_for  # delete runs scan with its defaults: never call gh from a test

    def tearDown(self):
        hk.SWITCHYARD_CONFIGS, hk.fetch_prs = self.old_cfgs, self.old_fetch
        self.tmp.cleanup()

    @staticmethod
    def prs_for(slug, branch, n):
        return {"merged-br": [merged_pr()], "open-br": [open_pr()]}.get(branch, [])

    def rows(self):
        rows = hk.scan(self.root, [str(self.root / "in-use" / "sub")], sizes=False,
                       prs_for=self.prs_for, live_check=lambda p: False)
        return {r["name"]: r for r in rows}

    def test_each_entry_once(self):
        rows = hk.scan(self.root, [], sizes=False, prs_for=self.prs_for, live_check=lambda p: False)
        names = [r["name"] for r in rows]
        self.assertEqual(sorted(names), sorted(p.name for p in self.root.iterdir()))
        self.assertEqual(len(names), len(set(names)))

    def test_categories_and_offers(self):
        rows = self.rows()
        expect = {
            "r": ("canonical", False),
            "empty": ("empty", True),
            "r-copy": ("stale-copy", True),
            "Home": ("unknown", False),
            "npm-ci-1.log": ("stray-file", True),
            "notes.txt": ("stray-file", False),
            "r-wt-dirty": ("worktree", False),
            "r-wt-merged": ("worktree", True),
            "r-wt-open": ("worktree", False),
            "r-extra": ("extra-clone", False),
            "in-use": ("in-use", False),
            "tool-clone": ("tool-clone", False),
        }
        for name, (category, offer) in expect.items():
            with self.subTest(name=name):
                self.assertEqual(rows[name]["category"], category, rows[name])
                self.assertEqual(rows[name]["offer"], offer, rows[name])
        self.assertIn("uncommitted", rows["r-wt-dirty"]["why"])
        self.assertIn("unpushed", rows["r-extra"]["why"])

    def test_delete_refuses_unoffered_and_removes_offered(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = hk.main(["delete", "--root", str(self.root),
                          str(self.root / "r-copy"), str(self.root / "r-wt-dirty"), str(self.root / "r")])
        results = {Path(r["path"]).name: r for r in json.loads(out.getvalue())}
        self.assertEqual(rc, 1)
        self.assertTrue(results["r-copy"]["deleted"])
        self.assertFalse((self.root / "r-copy").exists())
        self.assertFalse(results["r-wt-dirty"]["deleted"])
        self.assertTrue((self.root / "r-wt-dirty" / "a.txt").exists())
        self.assertFalse(results["r"]["deleted"])
        self.assertTrue((self.root / "r" / ".git").exists())

    def test_delete_removes_junction_not_its_target(self):
        # npm workspaces link packages with junctions; deleting a copy must not follow one.
        target = Path(self.tmp.name) / "linked-package"
        target.mkdir()
        (target / "keep.txt").write_text("x", encoding="utf-8")
        link = self.root / "r-copy" / "node_modules" / "pkg"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
        else:
            link.symlink_to(target, target_is_directory=True)
        with contextlib.redirect_stdout(io.StringIO()):
            rc = hk.main(["delete", "--root", str(self.root), str(self.root / "r-copy")])
        self.assertEqual(rc, 0)
        self.assertFalse((self.root / "r-copy").exists())
        self.assertTrue((target / "keep.txt").exists())

    def test_delete_refuses_path_outside_root(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = hk.main(["delete", "--root", str(self.root / "empty"), str(self.root / "r-copy")])
        self.assertEqual(rc, 1)
        self.assertTrue((self.root / "r-copy").exists())


if __name__ == "__main__":
    unittest.main(verbosity=1)
