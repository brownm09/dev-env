#!/usr/bin/env python3
"""Tests for housekeeping.py's folder checks: `folders` and `delete <paths>` (dev-env#1714).

Required when changing claude/scripts/housekeeping.py's folder checks, or test_housekeeping.py's shared fixtures.
Run: py -3 claude/scripts/tests/test_housekeeping_folders.py

Split from test_housekeeping.py (dev-env#1777), as test_housekeeping_assets.py was: each of these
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

from test_housekeeping import CopiedFixture, hk, make_repo, merged_pr, open_pr, sh  # puts scripts/ on the path
from _worktree_liveness import encode_project_slug  # noqa: E402


def make_link(link: Path, target: Path) -> None:
    """A junction on Windows (what npm workspaces make), a symlink elsewhere."""
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


class FoldersTest(CopiedFixture):
    @classmethod
    def build(cls, root):
        # Each test gets a copy at this same path, so these class attributes hold for all of them.
        cls.root = root / "Git"
        cls.root.mkdir()
        canon = make_repo(cls.root / "r")
        (cls.root / "empty").mkdir()
        copy = cls.root / "r-copy"
        (copy / "node_modules").mkdir(parents=True)
        for name in ("a.txt", "b.txt", "c.txt"):
            (copy / name).write_text("x", encoding="utf-8")
        home = cls.root / "Home"
        home.mkdir()
        (home / ".obsidian").mkdir()
        (home / "note.md").write_text("x", encoding="utf-8")
        (cls.root / "npm-ci-1.log").write_text("x", encoding="utf-8")
        (cls.root / "notes.txt").write_text("x", encoding="utf-8")
        sh(canon, "worktree", "add", "-q", "-b", "dirty-br", str(cls.root / "r-wt-dirty"))
        (cls.root / "r-wt-dirty" / "a.txt").write_text("changed", encoding="utf-8")
        sh(canon, "worktree", "add", "-q", "-b", "merged-br", str(cls.root / "r-wt-merged"))
        sh(canon, "worktree", "add", "-q", "-b", "open-br", str(cls.root / "r-wt-open"))
        # Ignored files: node_modules is rebuilt by an install, a .env is not.
        (canon / ".git" / "info" / "exclude").write_text(".env\nnode_modules/\n", encoding="utf-8")
        (cls.root / "r-wt-merged" / "node_modules").mkdir()
        (cls.root / "r-wt-merged" / "node_modules" / "m.js").write_text("x", encoding="utf-8")
        sh(canon, "worktree", "add", "-q", "-b", "env-br", str(cls.root / "r-wt-env"))
        (cls.root / "r-wt-env" / ".env").write_text("SECRET=1", encoding="utf-8")
        extra = make_repo(cls.root / "r-extra")
        (extra / "e.txt").write_text("x", encoding="utf-8")
        sh(extra, "add", ".")
        sh(extra, "commit", "-q", "-m", "local only")
        for name in ("r-extra-clean", "r-extra-env", "r-extra-nested"):
            clone = make_repo(cls.root / name)
            sh(clone, "update-ref", "refs/remotes/origin/main", "HEAD")  # everything pushed
        (cls.root / "r-extra-env" / ".git" / "info" / "exclude").write_text(".env\n", encoding="utf-8")
        (cls.root / "r-extra-env" / ".env").write_text("SECRET=1", encoding="utf-8")
        nested = cls.root / "r-extra-nested"
        sh(nested, "worktree", "add", "-q", "-b", "wip", str(nested / ".claude" / "worktrees" / "wip"))
        (nested / ".git" / "info" / "exclude").write_text(".claude/\n", encoding="utf-8")
        cls.outside = root / "outside"
        cls.outside.mkdir()
        (cls.outside / "keep.txt").write_text("x", encoding="utf-8")
        (cls.root / "in-use").mkdir()
        (cls.root / "in-use" / "f").write_text("x", encoding="utf-8")
        tool = make_repo(cls.root / "tool-clone", slug="o/tool")
        cls.cfg = root / "switchyard"
        cls.cfg.mkdir()
        (cls.cfg / "c.json").write_text(json.dumps({"p": str(tool).replace("\\", "/")}), encoding="utf-8")
        cls.list_file = root / "sessions.json"
        cls.list_file.write_text("[]", encoding="utf-8")

    def setUp(self):
        super().setUp()
        make_link(self.root / "outside-link", self.outside)  # a junction is made per copy, never copied
        # delete runs scan with its defaults: never call gh, the network or the real session logs.
        self.saved = (hk.SWITCHYARD_CONFIGS, hk.fetch_prs, hk.fetch_origin, hk.worktree_session_is_live,
                      hk.IDLE_WINDOW_SECONDS, hk.default_projects_root)
        hk.SWITCHYARD_CONFIGS = (self.cfg,)
        hk.fetch_prs = self.prs_for
        hk.fetch_origin = lambda p: True
        hk.worktree_session_is_live = lambda p, **kw: False
        # The fixture was just built, so every checkout is inside the real idle window: tests of the
        # other categories turn the window off; the idle-window tests set it back.
        self.real_idle_window = hk.IDLE_WINDOW_SECONDS
        hk.IDLE_WINDOW_SECONDS = 0
        self.projects = self.base / "projects"  # no transcripts unless a test writes one
        hk.default_projects_root = lambda: self.projects

    def tearDown(self):
        (hk.SWITCHYARD_CONFIGS, hk.fetch_prs, hk.fetch_origin, hk.worktree_session_is_live,
         hk.IDLE_WINDOW_SECONDS, hk.default_projects_root) = self.saved

    @staticmethod
    def prs_for(slug, branch, n):
        return {"merged-br": [merged_pr()], "env-br": [merged_pr()], "open-br": [open_pr()]}.get(branch, [])

    def delete(self, *paths, root=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = hk.main(["delete", "--root", str(root or self.root), "--list-file", str(self.list_file),
                          *map(str, paths)])
        return rc, {Path(r["path"]).name: r for r in json.loads(out.getvalue())}

    def rows(self):
        rows = hk.scan(self.root, [str(self.root / "in-use" / "sub")], sizes=False,
                       prs_for=self.prs_for, live_check=lambda p: False)
        return {r["name"]: r for r in rows}

    def test_categories_and_offers(self):
        # One scan checks three things: a scan costs dozens of git process starts, several seconds
        # each on a loaded machine, so read-only checks of the same fixture share it (dev-env#1777).
        reads = []
        real = hk.run

        def counting(args, **kw):
            if args[-3:] == ["remote", "get-url", "origin"]:
                reads.append(hk.norm(args[args.index("-C") + 1]))
            return real(args, **kw)
        with mock.patch.object(hk, "run", counting):
            listed = hk.scan(self.root, [str(self.root / "in-use" / "sub")], sizes=False,
                             prs_for=self.prs_for, live_check=lambda p: False)
        with self.subTest("each entry once"):
            names = [r["name"] for r in listed]
            self.assertEqual(sorted(names), sorted(p.name for p in self.root.iterdir()))
            self.assertEqual(len(names), len(set(names)))
        with self.subTest("each clone's origin read once"):
            # Reading it again for each worktree and in classify made this file outrun its time
            # limit; r has four worktrees here.
            clones = sorted(hk.norm(p) for p in self.root.iterdir() if (p / ".git").is_dir())
            self.assertEqual(sorted(reads), clones)
        rows = {r["name"]: r for r in listed}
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
            "r-wt-env": ("worktree", False),
            "r-extra": ("extra-clone", False),
            "r-extra-clean": ("extra-clone", True),
            "r-extra-env": ("extra-clone", False),
            "r-extra-nested": ("extra-clone", False),
            "outside-link": ("link", False),
            "in-use": ("in-use", False),
            "tool-clone": ("tool-clone", False),
        }
        for name, (category, offer) in expect.items():
            with self.subTest(name=name):
                self.assertEqual(rows[name]["category"], category, rows[name])
                self.assertEqual(rows[name]["offer"], offer, rows[name])
        self.assertIn("uncommitted", rows["r-wt-dirty"]["why"])
        self.assertIn(".env", rows["r-wt-env"]["why"])
        self.assertIn("unpushed", rows["r-extra"]["why"])
        self.assertIn(".env", rows["r-extra-env"]["why"])
        self.assertIn("worktrees", rows["r-extra-nested"]["why"])

    def test_failed_fetch_is_not_offered(self):
        hk.fetch_origin = lambda p: False
        self.assertFalse(self.rows()["r-extra-clean"]["offer"])

    def test_unreadable_folder_is_not_offered_as_empty(self):
        real = hk.top_names
        hk.top_names = lambda p: None if p.name == "empty" else real(p)
        try:
            row = self.rows()["empty"]
        finally:
            hk.top_names = real
        self.assertEqual((row["category"], row["offer"]), ("unknown", False))

    def test_delete_refuses_a_link_and_keeps_its_target(self):
        rc, results = self.delete(self.root / "outside-link")
        self.assertEqual(rc, 1)
        self.assertFalse(results["outside-link"]["deleted"])
        self.assertTrue((self.outside / "keep.txt").exists())

    def test_delete_removes_a_merged_worktree(self):
        rc, results = self.delete(self.root / "r-wt-merged")
        self.assertEqual(rc, 0, results)
        self.assertFalse((self.root / "r-wt-merged").exists())
        listed = subprocess.run(["git", "-C", str(self.root / "r"), "worktree", "list"],
                                capture_output=True, text=True, check=True).stdout
        self.assertNotIn("r-wt-merged", listed)

    def test_delete_refuses_unoffered_and_removes_offered(self):
        rc, results = self.delete(self.root / "r-copy", self.root / "r-wt-dirty", self.root / "r")
        self.assertEqual(rc, 1)
        self.assertTrue(results["r-copy"]["deleted"])
        self.assertFalse((self.root / "r-copy").exists())
        self.assertFalse(results["r-wt-dirty"]["deleted"])
        self.assertTrue((self.root / "r-wt-dirty" / "a.txt").exists())
        self.assertFalse(results["r"]["deleted"])
        self.assertTrue((self.root / "r" / ".git").exists())

    def test_delete_removes_junction_not_its_target(self):
        # npm workspaces link packages with junctions; deleting a copy must not follow one.
        target = self.base / "linked-package"
        target.mkdir()
        (target / "keep.txt").write_text("x", encoding="utf-8")
        make_link(self.root / "r-copy" / "node_modules" / "pkg", target)
        rc, _ = self.delete(self.root / "r-copy")
        self.assertEqual(rc, 0)
        self.assertFalse((self.root / "r-copy").exists())
        self.assertTrue((target / "keep.txt").exists())

    def folders(self, sessions=()):
        self.list_file.write_text(json.dumps(list(sessions)), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(hk.main(["folders", "--root", str(self.root), "--list-file", str(self.list_file)]), 0)
        return {r["name"]: r for r in json.loads(out.getvalue())}

    def fresh_worktree(self, name="r-wt-fresh"):
        """What a session working on another repo does: a worktree on a new branch at origin/main,
        outside its own folder, with no commits yet (dev-env#1746)."""
        canon = self.root / "r"
        sh(canon, "update-ref", "refs/remotes/origin/main", "main")
        sh(canon, "worktree", "add", "-q", "-b", "fix/new", str(self.root / name), "origin/main")
        return self.root / name

    def test_fresh_worktree_is_not_offered_inside_the_idle_window(self):
        wt = self.fresh_worktree()
        hk.IDLE_WINDOW_SECONDS = self.real_idle_window
        row = self.folders()["r-wt-fresh"]
        self.assertEqual((row["category"], row["offer"]), ("worktree", False), row)
        self.assertIn("recent activity", row["why"])
        rc, results = self.delete(wt)
        self.assertEqual(rc, 1)
        self.assertTrue((wt / "a.txt").exists(), results)
        # The same worktree with no activity for two days is offered: the window decided it.
        old = time.time() - 2 * 24 * 3600
        gitdir = self.root / "r" / ".git" / "worktrees" / "r-wt-fresh"
        for d, _, files in os.walk(wt):
            for f in files:
                os.utime(os.path.join(d, f), (old, old))
        os.utime(gitdir / "logs" / "HEAD", (old, old))
        row = self.folders()["r-wt-fresh"]
        self.assertEqual((row["category"], row["offer"]), ("worktree", True), row)

    def test_fresh_clone_is_not_offered_inside_the_idle_window(self):
        hk.IDLE_WINDOW_SECONDS = self.real_idle_window
        row = self.folders()["r-extra-clean"]
        self.assertEqual((row["category"], row["offer"]), ("extra-clone", False), row)
        self.assertIn("recent activity", row["why"])

    def write_transcript(self, cwd: str, text: str, age: float = 0) -> None:
        d = self.projects / encode_project_slug(cwd)
        d.mkdir(parents=True, exist_ok=True)
        f = d / "11111111-2222-3333-4444-555555555555.jsonl"
        f.write_text(text, encoding="utf-8")
        if age:
            os.utime(f, (time.time() - age, time.time() - age))

    def test_worktree_named_by_an_open_session_transcript_is_in_use(self):
        wt = self.fresh_worktree()
        cwd = str(self.base / "elsewhere" / ".claude" / "worktrees" / "child")
        # As a Bash tool call lands in a transcript: a JSON string, Windows path escaped.
        command = f"git -C {self.root / 'r'} worktree add {wt} -b fix/new origin/main"
        self.write_transcript(cwd, json.dumps({"input": {"command": command}}) + "\n")
        session = {"sessionId": "local_child", "cwd": cwd, "state": "working"}
        row = self.folders([session])["r-wt-fresh"]
        self.assertEqual((row["category"], row["offer"]), ("in-use", False), row)
        self.assertIn("git worktree add", row["why"])
        # The same transcript does not protect a folder once its session is closed (not listed).
        self.assertEqual(self.folders([])["r-wt-fresh"]["category"], "worktree")

    def test_worktree_add_matching_is_by_whole_name_and_recent_transcripts_only(self):
        # The matcher alone: a full folders scan per case cost about 45 s on a loaded machine
        # (dev-env#1777). The test above runs a transcript's `worktree add` through folders.
        cwd = str(self.base / "elsewhere")
        session = {"sessionId": "local_s", "cwd": cwd, "state": "idle"}

        def named() -> bool:
            return hk.named_by_worktree_add("r-wt-fresh", hk.transcript_worktree_adds([session]))
        cases = {
            "a longer name": json.dumps({"c": "git worktree add ../r-wt-fresh-2 -b x"}),
            "a rule's text": json.dumps({"c": "use `git worktree add <path> -b <branch>` for repo B"}),
            "another command": json.dumps({"c": "git worktree add ../other -b x && ls r-wt-fresh"}),
            # Both seen in real transcripts during calibration (dev-env#1746):
            "prose after a quoted command": json.dumps({"c": "run `git worktree add` worktree r-wt-fresh here"}),
            "the name mid-path": json.dumps({"c": "git worktree add C:/Git/r-wt-fresh/.claude/worktrees/x -b y"}),
        }
        for label, text in cases.items():
            with self.subTest(label):
                self.write_transcript(cwd, text + "\n")
                self.assertFalse(named())
        with self.subTest("a transcript older than the lookback"):
            self.write_transcript(cwd, json.dumps({"c": "git worktree add ../r-wt-fresh"}) + "\n",
                                  age=hk.TRANSCRIPT_LOOKBACK_SECONDS + 3600)
            self.assertFalse(named())
        with self.subTest("a trailing slash"):
            self.write_transcript(cwd, json.dumps({"c": "git worktree add ../r-wt-fresh/ -b x"}) + "\n")
            self.assertTrue(named())
        with self.subTest("forward slashes, newline-separated"):
            self.write_transcript(cwd, json.dumps({"c": f"cd x\ngit worktree add {self.root.as_posix()}/r-wt-fresh"}) + "\n")
            self.assertTrue(named())

    def test_delete_refuses_path_outside_root(self):
        rc, _ = self.delete(self.root / "r-copy", root=self.root / "empty")
        self.assertEqual(rc, 1)
        self.assertTrue((self.root / "r-copy").exists())


if __name__ == "__main__":
    unittest.main(verbosity=1)
