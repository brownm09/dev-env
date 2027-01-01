#!/usr/bin/env python3
"""Tests for housekeeping.py, the checks behind /housekeeping (dev-env#1714).

Required when changing claude/scripts/housekeeping.py or claude/skills/housekeeping/SKILL.md's use of it.
Run: py -3 claude/scripts/tests/test_housekeeping.py

Builds throwaway git repos and worktrees in a temp directory, and fakes the gh and journal
lookups, so no network or real ~/Git is touched. Checks each archive criterion the script
settles, both met and unmet. The folder checks are in test_housekeeping_folders.py and the
session-asset checks in test_housekeeping_assets.py (split off for dev-env#1777); both import
this file's fixtures (CopiedFixture, make_repo, sh, origin_reads), so a change to housekeeping.py
or to those fixtures runs all three files.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import housekeeping as hk  # noqa: E402


def sh(cwd, *args):
    subprocess.run(["git", "-c", "core.hooksPath=", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def make_repo(path: Path, slug: str = "o/r", files=("a.txt", "b.txt", "c.txt", "d.txt")) -> Path:
    path.mkdir(parents=True)
    # No template: its sample hooks are a third of a fixture's files, and every test copies them.
    sh(path, "init", "-q", "-b", "main", "--template=")
    (path / ".git" / "info").mkdir()  # the template's one folder the tests write to (exclude)
    # --template= also drops the runner's GIT_TEMPLATE_DIR config (dev-env#1720), so turn off
    # background maintenance here, or each commit starts another git process.
    with open(path / ".git" / "config", "a", encoding="utf-8") as f:
        f.write("[maintenance]\n\tauto = false\n[gc]\n\tauto = 0\n")
    sh(path, "config", "user.email", "t@example.com")
    sh(path, "config", "user.name", "t")
    for f in files:
        (path / f).write_text(f, encoding="utf-8")
    sh(path, "add", ".")
    sh(path, "commit", "-q", "-m", "init")
    sh(path, "remote", "add", "origin", f"https://github.com/{slug}.git")
    return path


@contextlib.contextmanager
def origin_reads():
    """Yields the list of clones whose origin URL git was asked for while the block ran."""
    reads = []
    real = hk.run

    def counting(args, **kw):
        if args[-3:] == ["remote", "get-url", "origin"]:
            reads.append(hk.norm(args[args.index("-C") + 1]))
        return real(args, **kw)
    with mock.patch.object(hk, "run", counting):
        yield reads


def remove_tree(path: Path) -> None:
    shutil.rmtree(path, **{hk.RMTREE_HANDLER: hk._force_remove})  # git objects are read-only


class CopiedFixture(unittest.TestCase):
    """Builds the class's fixture once and gives each test a fresh copy (dev-env#1761).

    Every git call starts a process, about 0.1 s here and many times that on a loaded machine, so
    rebuilding repos and worktrees in each setUp made this file take up to 28 minutes. The copy is
    made at the path the fixture was built at, so the absolute paths in worktree links stay valid.
    Subclasses define build(root) and use self.base; tests may change their copy freely.
    """

    @classmethod
    def build(cls, root: Path) -> None:
        raise NotImplementedError

    @classmethod
    def setUpClass(cls):
        # resolve() expands 8.3 short names, the spelling git writes into worktree links.
        cls._dir = Path(tempfile.mkdtemp()).resolve()
        case = cls._dir / "case"
        case.mkdir()
        try:
            cls.build(case)
            shutil.copytree(case, cls._dir / "template", symlinks=True)
            remove_tree(case)
        except BaseException:
            remove_tree(cls._dir)
            raise

    @classmethod
    def tearDownClass(cls):
        remove_tree(cls._dir)

    def setUp(self):
        self.base = self._dir / "case"
        if self.base.exists():
            remove_tree(self.base)  # an earlier test's cleanup failed: start fresh, don't fail every test after it
        shutil.copytree(self._dir / "template", self.base, symlinks=True)
        self.addCleanup(remove_tree, self.base)


def merged_pr(n=7, when="2026-12-01T00:00:00Z"):
    return {"number": n, "state": "closed", "merged_at": when, "url": f"u/{n}"}


def open_pr(n=8):
    return {"number": n, "state": "open", "merged_at": None, "url": f"u/{n}"}


class SessionsTest(CopiedFixture):
    @classmethod
    def build(cls, root):
        make_repo(root / "r")

    def setUp(self):
        super().setUp()
        self.root = self.base
        self.cwd = str(self.root / "r" / ".claude" / "worktrees" / "x")

    def assess(self, s, sessions=(), prs=(), stubs=(), handoffs=None):
        by_parent = {}
        for c in sessions:
            by_parent.setdefault(c["startedBy"], []).append(c)
        return hk.assess_session(s, by_parent, journal="j",
                                 prs_for=lambda slug, b, n: list(prs),
                                 journal_stubs=lambda j, p, n, t: list(stubs), handoffs=handoffs)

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

    def handoff(self, items=("https://github.com/o/r/pull/8",)):
        return {"s1": [{"action": "handed-off", "sessionId": "s1", "successor": "local_next",
                        "items": list(items), "ts": "2026-12-23T01:00:00-08:00"}]}

    def test_handed_off_pr_with_stub_leaves_criterion_1_to_the_transcript(self):
        r = self.assess(self.session(), prs=[open_pr()], stubs=["sessions/r/a.stub.md"], handoffs=self.handoff())
        c1 = r["criteria"]["1_prs_merged"]
        self.assertIsNone(c1["met"])
        self.assertIn("local_next", c1["why"])
        self.assertEqual(r["verdict"], "check-transcript")

    def test_handed_off_pr_without_a_later_stub_line_still_fails(self):
        r = self.assess(self.session(), prs=[open_pr()], stubs=(), handoffs=self.handoff())
        self.assertFalse(r["criteria"]["1_prs_merged"]["met"])
        self.assertIn("no stub line", r["criteria"]["1_prs_merged"]["why"])

    def test_handoff_of_another_pr_does_not_count(self):
        r = self.assess(self.session(), prs=[open_pr(8)], stubs=["s.stub.md"],
                        handoffs=self.handoff(("https://github.com/o/r/pull/80", "https://github.com/x/y/pull/8",
                                               "#8", "queue: follow-up for #8")))
        self.assertIs(r["criteria"]["1_prs_merged"]["met"], False)

    def test_closed_unmerged_pr_is_left_to_a_person(self):
        closed = {"number": 9, "state": "closed", "merged_at": None, "url": "u/9"}
        c1 = self.assess(self.session(), prs=[merged_pr(), closed], stubs=["s.stub.md"])["criteria"]["1_prs_merged"]
        self.assertIsNone(c1["met"])
        self.assertIn("closed without merging: #9", c1["why"])

    def test_closed_pr_is_named_beside_a_handed_off_one(self):
        closed = {"number": 9, "state": "closed", "merged_at": None, "url": "u/9"}
        c1 = self.assess(self.session(), prs=[open_pr(), closed], stubs=["s.stub.md"],
                         handoffs=self.handoff())["criteria"]["1_prs_merged"]
        self.assertIsNone(c1["met"])
        self.assertIn("local_next", c1["why"])
        self.assertIn("closed without merging: #9", c1["why"])

    def test_malformed_handed_off_lines_are_skipped(self):
        log = self.root / "audit.jsonl"
        good = {"action": "handed-off", "sessionId": "s1", "successor": "n", "items": ["x"], "ts": "2026-12-23T01:00:00Z"}
        bad = [dict(good, ts=None), {k: v for k, v in good.items() if k != "ts"}, dict(good, ts="soon"),
               dict(good, items="x"), dict(good, items=[1])]
        log.write_text("".join(json.dumps(x) + "\n" for x in bad + [good]) + "not json\n", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            got = hk.load_handoffs(log)
        self.assertEqual(got, {"s1": [good]})
        self.assertEqual(err.getvalue().count("skipped a malformed"), 5)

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

    def test_child_awaiting_transcript_leaves_criterion_6_open(self):
        # A child's criteria 2 to 4 need its transcript, so criterion 6 is never met by the script.
        child = self.session("c1", startedBy="s1")
        r = self.assess(self.session(), sessions=[child])
        self.assertIsNone(r["criteria"]["6_children"]["met"])
        self.assertEqual(r["criteria"]["6_children"]["children"], ["c1"])

    def test_no_children_meets_criterion_6(self):
        r = self.assess(self.session())
        self.assertTrue(r["criteria"]["6_children"]["met"])

    def test_child_cycle_terminates(self):
        a = self.session("a", startedBy="b")
        b = self.session("b", startedBy="a")
        r = self.assess(a, sessions=[a, b])
        self.assertIn(r["verdict"], ("check-transcript", "not-ready"))

    def test_scratch_cwd_leaves_criterion_1_open(self):
        r = self.assess(self.session(cwd=str(self.root / "scratch"), branch=None))
        self.assertIsNone(r["repo"])
        self.assertIsNone(r["criteria"]["1_prs_merged"]["met"])

    def test_no_branch_or_pr_leaves_criterion_1_open(self):
        r = self.assess(self.session(branch=None))
        self.assertEqual(r["repo"], "o/r")
        self.assertIsNone(r["criteria"]["1_prs_merged"]["met"])

    def test_unknown_state_is_not_counted_idle(self):
        r = self.assess(self.session(state=None))
        self.assertIsNone(r["criteria"]["busy"]["met"])

    def test_descendants_of_lists_every_descendant_once(self):
        out_cwd = str(self.root / "scratch")  # no repo: no gh call
        sessions = [self.session("m", cwd=out_cwd, branch=None),
                    self.session("c1", cwd=out_cwd, branch=None, startedBy="m"),
                    self.session("g1", cwd=out_cwd, branch=None, startedBy="c1"),
                    self.session("other", cwd=out_cwd, branch=None)]
        f = self.root / "list.json"
        f.write_text(json.dumps(sessions), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = hk.main(["sessions", "--list-file", str(f), "--descendants-of", "m", "--journal", str(self.root)])
        self.assertEqual(rc, 0)
        self.assertEqual([r["sessionId"] for r in json.loads(out.getvalue())], ["c1", "g1"])

    def test_session_flag_and_exclude_subtree(self):
        # The nightly sweep checks a previous manager itself (--session) and leaves the current
        # manager's tree out of the previous manager's descendants (--exclude-subtree), dev-env#1735.
        out_cwd = str(self.root / "scratch")
        sessions = [self.session("old", cwd=out_cwd, branch=None),
                    self.session("c1", cwd=out_cwd, branch=None, startedBy="old"),
                    self.session("new", cwd=out_cwd, branch=None, startedBy="old"),
                    self.session("n1", cwd=out_cwd, branch=None, startedBy="new")]
        f = self.root / "list.json"
        f.write_text(json.dumps(sessions), encoding="utf-8")

        def ids(*argv):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = hk.main(["sessions", "--list-file", str(f), "--journal", str(self.root), *argv])
            self.assertEqual(rc, 0)
            return [r["sessionId"] for r in json.loads(out.getvalue())]

        self.assertEqual(ids("--session", "old"), ["old"])
        self.assertEqual(ids("--descendants-of", "old", "--exclude-subtree", "new"), ["c1"])
        self.assertEqual(ids("--descendants-of", "old"), ["c1", "new", "n1"])
        self.assertEqual(ids("--session", "old", "--descendants-of", "old", "--exclude-subtree", "new"), ["old", "c1"])
        # The excluded tree is not one of the previous manager's children either.
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            hk.main(["sessions", "--list-file", str(f), "--journal", str(self.root), "--session", "old",
                     "--exclude-subtree", "new"])
        self.assertNotIn('"new"', json.dumps(json.loads(out.getvalue())[0]["criteria"]["6_children"]))

    def test_descendants_of_a_root_missing_from_the_list(self):
        # list_sessions leaves out the caller, so a manager checking its own tree is not in the
        # list; its children's startedBy still names it (dev-env#1776).
        out_cwd = str(self.root / "scratch")
        sessions = [self.session("c1", cwd=out_cwd, branch=None, startedBy="me"),
                    self.session("g1", cwd=out_cwd, branch=None, startedBy="c1")]
        f = self.root / "list.json"
        f.write_text(json.dumps(sessions), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = hk.main(["sessions", "--list-file", str(f), "--descendants-of", "me", "--journal", str(self.root)])
        self.assertEqual(rc, 0)
        self.assertEqual([r["sessionId"] for r in json.loads(out.getvalue())], ["c1", "g1"])

    def assess_cross(self, s, by_repo, stubs_by_project=None, raise_for=(), branch_prs=()):
        """assess_session with PRs by number per repo, the folder branch's own PRs in branch_prs, and
        (repo, number) lookups that 404 in raise_for."""
        calls = []

        def prs_for(slug, branch, n):
            calls.append((slug, branch, n))
            if (slug, n) in raise_for:
                raise RuntimeError(f"gh api repos/{slug}/pulls/{n}: gh: Not Found (HTTP 404)")
            if n is None:
                return list(branch_prs)
            return [p for p in by_repo.get(slug, []) if p["number"] == n]

        r = hk.assess_session(s, {}, journal="j", prs_for=prs_for,
                              journal_stubs=lambda j, p, n, t: list((stubs_by_project or {}).get((p, n), [])))
        return r, calls

    def test_pr_in_another_repo_is_read_from_that_repo(self):
        s = self.session(prNumber=316, prRepo="o/switchyard")
        r, calls = self.assess_cross(s, {"o/switchyard": [merged_pr(316)]},
                                     {("switchyard", 316): ["sessions/switchyard/a.stub.md"]})
        self.assertIn(("o/switchyard", None, 316), calls)
        self.assertNotIn(("o/r", None, 316), calls)
        self.assertTrue(r["criteria"]["1_prs_merged"]["met"], r["criteria"]["1_prs_merged"])
        self.assertTrue(r["criteria"]["5_journaled"]["met"], r["criteria"]["5_journaled"])
        self.assertEqual(r["prs"][0]["repo"], "o/switchyard")

    def test_journal_project_follows_the_pr_repo(self):
        # A stub under sessions/r/ doesn't journal a switchyard PR.
        s = self.session(prNumber=316, prRepo="o/switchyard")
        r, _ = self.assess_cross(s, {"o/switchyard": [merged_pr(316)]}, {("r", 316): ["sessions/r/a.stub.md"]})
        self.assertFalse(r["criteria"]["5_journaled"]["met"])

    def test_listed_pr_not_from_its_branch_is_left_to_the_transcript(self):
        # The folder's repo has a merged PR of the same number, but it isn't this session's: the
        # listed PR is in another repo, and guessing would pass 1 and fail 5 on the wrong PR.
        s = self.session(prNumber=316)
        r, calls = self.assess_cross(s, {"o/r": [merged_pr(316)]}, raise_for={("o/r", 316)})
        c1 = r["criteria"]["1_prs_merged"]
        self.assertIsNone(c1["met"])
        self.assertIn("--pr-repo", c1["why"])
        self.assertIsNone(r["criteria"]["5_journaled"]["met"])  # unknown until its repo is known
        self.assertNotIn(("o/r", None, 316), calls)
        # No branch to list: the same, without any lookup.
        r, _ = self.assess_cross(self.session(prNumber=316, branch=None), {"o/r": [merged_pr(316)]})
        self.assertIn("--pr-repo", r["criteria"]["1_prs_merged"]["why"])
        # The branch's own PR needs no flag.
        r, _ = self.assess_cross(self.session(prNumber=7), {}, {("r", 7): ["sessions/r/a.stub.md"]},
                                 branch_prs=[merged_pr(7)])
        self.assertTrue(r["criteria"]["1_prs_merged"]["met"])
        # Named explicitly and missing there: a real failure.
        r, _ = self.assess_cross(self.session(prNumber=313, prRepo="o/sy"), {}, raise_for={("o/sy", 313)})
        self.assertFalse(r["criteria"]["1_prs_merged"]["met"])

    def test_pr_repo_flag(self):
        out_cwd = str(self.root / "scratch")
        f = self.root / "list.json"
        f.write_text(json.dumps([self.session("a", cwd=out_cwd, branch=None, prNumber=5)]), encoding="utf-8")
        seen = []
        with mock.patch.object(hk, "fetch_prs", lambda slug, b, n: seen.append((slug, b, n)) or [merged_pr(n)]), \
                mock.patch.object(hk, "journal_stubs_after", lambda *a: ["x.stub.md"]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = hk.main(["sessions", "--list-file", str(f), "--session", "a", "--journal", str(self.root),
                              "--pr-repo", "a=o/switchyard"])
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [("o/switchyard", None, 5)])
        self.assertTrue(json.loads(out.getvalue())[0]["criteria"]["1_prs_merged"]["met"])
        for bad in ("a", "a=noslash", "gone=o/x"):
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(hk.main(["sessions", "--list-file", str(f), "--session", "a",
                                          "--journal", str(self.root), "--pr-repo", bad]), 2, bad)

    def test_an_id_missing_from_the_list_is_an_error(self):
        f = self.root / "list.json"
        f.write_text(json.dumps([self.session("a")]), encoding="utf-8")
        for argv in (["--session", "gone"], ["--descendants-of", "gone"]):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                rc = hk.main(["sessions", "--list-file", str(f), "--journal", str(self.root), *argv])
            self.assertEqual(rc, 2)
            self.assertIn("not in the list file: gone", err.getvalue())

    def test_list_file_forms(self):
        good = [self.session()]
        self.assertEqual(hk.parse_list(json.dumps(good)), good)
        blocks = [{"type": "text", "text": json.dumps(good)}]
        self.assertEqual(hk.parse_list(json.dumps(blocks)), good)
        f = self.root / "bad.json"
        f.write_text(json.dumps([{"title": "no id"}]), encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(hk.main(["sessions", "--list-file", str(f), "--all"]), 2)

    def commit_at(self, repo, epoch, message):
        env = dict(os.environ, GIT_COMMITTER_DATE=f"@{epoch} +0000", GIT_AUTHOR_DATE=f"@{epoch} +0000")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-c", "core.hooksPath=", "-C", str(repo), "commit", "-q", "-m", message], check=True,
                       capture_output=True, env=env)

    def stubs_after(self, j, pr, merge):
        hk._JOURNAL_LOGS.clear()  # the log is cached per run; each step here is a new commit
        return hk.journal_stubs_after(j, "r", pr, merge)

    def test_journal_stub_after_merge_that_names_the_pr(self):
        merge = hk.iso_epoch("2026-12-01T00:00:00Z")
        j = make_repo(self.root / "journal", files=("x",))
        d = j / "sessions" / "r"
        d.mkdir(parents=True)
        opened = d / "2026-11-30_000000.stub.md"
        opened.write_text("Opened PR #17.\n", encoding="utf-8")
        self.commit_at(j, int(merge) - 3600, "stub at PR open")
        self.assertEqual(self.stubs_after(j, 17, merge), [])  # written before the merge
        opened.write_text("Opened PR #17.\nAlso fixed a typo.\n", encoding="utf-8")
        self.commit_at(j, int(merge) + 1800, "unrelated edit")
        self.assertEqual(self.stubs_after(j, 17, merge), [])  # an edit not about the merge
        (d / "2026-11-30_000000.manifest.jsonl").write_text(
            json.dumps({"prs_closed": [17]}) + "\n", encoding="utf-8")
        self.commit_at(j, int(merge) + 3600, "manifest only")
        self.assertEqual(self.stubs_after(j, 17, merge), [])  # a manifest line doesn't count
        opened.unlink()
        self.commit_at(j, int(merge) + 7200, "compose removes stub")
        self.assertEqual(self.stubs_after(j, 17, merge), [])  # deleting isn't updating
        (d / "2026-12-01_000000.stub.md").write_text("Merged #170 and https://github.com/o/r/pull/17.\n", encoding="utf-8")
        self.commit_at(j, int(merge) + 9000, "stub at merge")
        self.assertEqual(self.stubs_after(j, 17, merge), ["sessions/r/2026-12-01_000000.stub.md"])
        self.assertEqual(self.stubs_after(j, 1, merge), [])  # #170 is not #1 or #17
        (d / "2026-12-02_000000.stub.md").write_text(
            "Reviewed dev-env#18 and https://github.com/o/other/pull/18.\n", encoding="utf-8")
        self.commit_at(j, int(merge) + 9600, "another repo's PR 18")
        self.assertEqual(self.stubs_after(j, 18, merge), [])
        (d / "2026-12-03_000000.stub.md").write_text("Merged r#18.\n", encoding="utf-8")
        self.commit_at(j, int(merge) + 9900, "this repo's PR 18")
        self.assertEqual(self.stubs_after(j, 18, merge), ["sessions/r/2026-12-03_000000.stub.md"])

    def test_composed_day_file_stands_in_for_an_unreachable_stub(self):
        # The day was composed: the stub's draft commit is on no ref here (no composed/* tag
        # fetched), and its lines live on in sessions/<project>/<date>-<slug>.md (dev-env#1776).
        merge = hk.iso_epoch("2026-12-24T02:55:41Z")
        j = make_repo(self.root / "journal", files=("x",))
        d = j / "sessions" / "r"
        (d / "reports").mkdir(parents=True)
        (d / "reports" / "2026-12-23-audit.md").write_text("PR #316 was squash-merged.\n", encoding="utf-8")
        (d / "README.md").write_text("- PR #316 merged\n", encoding="utf-8")
        self.commit_at(j, int(merge) + 600, "a report and the README")
        self.assertEqual(self.stubs_after(j, 316, merge), [])  # neither is a stub or a composed day
        (d / "2026-12-23-flaky-host-failover.md").write_text(
            "**Merged:** PR #310 squash-merged as baa53ff.\nOpened PR #316 for review.\n", encoding="utf-8")
        self.commit_at(j, int(merge) + 3600, "2026-12-23: compose (#401)")
        self.assertEqual(self.stubs_after(j, 310, merge), ["sessions/r/2026-12-23-flaky-host-failover.md"])
        self.assertEqual(self.stubs_after(j, 316, merge), [])  # composed, but only the opening line names it


def met_all() -> dict:
    return {k: {"met": True, "why": "ok"} for k in hk.ALL_CRITERIA}


class UnpushedTest(CopiedFixture):
    """Archiving deletes a clean worktree, so commits on no remote block it (dev-env#1735)."""

    @classmethod
    def build(cls, root):
        clone = make_repo(root / "r")
        sh(clone, "update-ref", "refs/remotes/origin/main", "main")
        sh(clone, "worktree", "add", "-q", "-b", "claude/x", str(clone / ".claude" / "worktrees" / "x"), "main")

    def setUp(self):
        super().setUp()
        self.clone = self.base / "r"
        # The origin URL is a GitHub one these tests can't reach; FetchTest covers the real fetch.
        patcher = mock.patch.object(hk, "fetch_remotes", lambda cwd, common: "")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.wt = self.clone / ".claude" / "worktrees" / "x"

    def commit(self, name="n.txt"):
        (self.wt / name).write_text(name, encoding="utf-8")
        sh(self.wt, "add", name)
        sh(self.wt, "commit", "-q", "-m", name)
        return subprocess.run(["git", "-C", str(self.wt), "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()

    def unpushed(self, prs=()):
        s = {"sessionId": "s1", "title": "s1", "cwd": str(self.wt), "branch": "claude/x", "state": "idle"}
        return hk.assess_session(s, {}, journal="j", prs_for=lambda slug, b, n: list(prs),
                                 journal_stubs=lambda j, p, n, t: [])["criteria"]["unpushed"]

    def test_local_only_commit_blocks_and_a_push_clears_it(self):
        self.assertTrue(self.unpushed()["met"])
        self.commit()
        c = self.unpushed()
        self.assertFalse(c["met"])
        self.assertIn("claude/x: 1 commit", c["why"])
        sh(self.wt, "update-ref", "refs/remotes/origin/claude/x", "HEAD")
        self.assertTrue(self.unpushed()["met"])

    def test_branch_left_behind_in_the_reflog_still_blocks(self):
        self.commit()
        sh(self.wt, "checkout", "-q", "-b", "claude/y", "main")
        c = self.unpushed()
        self.assertFalse(c["met"])
        self.assertIn("claude/x", c["why"])

    def test_squash_merged_branch_is_safe(self):
        sha = self.commit()
        pr = dict(merged_pr(), head_sha=sha)
        self.assertTrue(self.unpushed(prs=[pr])["met"])
        self.commit("later.txt")  # work after the merge is on no remote and in no PR
        self.assertFalse(self.unpushed(prs=[pr])["met"])

    def test_main_checkout_checks_only_its_current_branch(self):
        self.assertEqual(hk.unpushed_commits(str(self.clone), "o/r", lambda *a: []), [])
        sh(self.clone, "commit", "-q", "--allow-empty", "-m", "local")
        self.assertEqual(hk.unpushed_commits(str(self.clone), "o/r", lambda *a: []),
                         ["main: 1 commit(s) on no remote"])
        self.commit()  # the worktree's branch is not the main checkout's concern
        self.assertEqual(len(hk.unpushed_commits(str(self.clone), "o/r", lambda *a: [])), 1)

    def test_branch_only_passed_through_does_not_block(self):
        sh(self.clone, "branch", "claude/z", "main")
        sh(self.wt, "checkout", "-q", "claude/z")
        sh(self.wt, "checkout", "-q", "claude/x")
        other = self.base / "other"
        sh(self.clone, "worktree", "add", "-q", str(other), "claude/z")
        sh(other, "commit", "-q", "--allow-empty", "-m", "theirs")
        self.assertTrue(self.unpushed()["met"])

    def test_detached_head_commit_blocks(self):
        sh(self.wt, "checkout", "-q", "--detach")
        sh(self.wt, "commit", "-q", "--allow-empty", "-m", "detached")
        c = self.unpushed()
        self.assertFalse(c["met"])
        self.assertIn("HEAD: 1 commit", c["why"])

    def test_commit_left_behind_on_a_detached_head_blocks(self):
        sh(self.wt, "checkout", "-q", "--detach")
        sh(self.wt, "commit", "-q", "--allow-empty", "-m", "detached")
        sh(self.wt, "checkout", "-q", "claude/x")
        c = self.unpushed()
        self.assertFalse(c["met"])
        self.assertIn("detached HEAD: 1 commit", c["why"])
        sh(self.wt, "branch", "keep", "HEAD@{1}")  # a branch survives the worktree's deletion
        self.assertTrue(self.unpushed()["met"])

    def test_every_way_of_detaching_is_seen(self):
        sh(self.clone, "tag", "v1", "main")
        for how in (["switch", "--detach", "main"], ["checkout", "-q", "origin/main"],
                    ["checkout", "-q", "HEAD~0"], ["checkout", "-q", "v1"]):
            sh(self.wt, *how)
            sh(self.wt, "commit", "-q", "--allow-empty", "-m", " ".join(how))
            sh(self.wt, "checkout", "-q", "claude/x")
        c = self.unpushed()
        self.assertFalse(c["met"])
        self.assertIn("detached HEAD: 4 commit(s)", c["why"])

    def test_detached_commits_carried_into_a_merged_pr_are_safe(self):
        sh(self.wt, "checkout", "-q", "--detach")
        sh(self.wt, "commit", "-q", "--allow-empty", "-m", "detached")
        sh(self.wt, "switch", "-q", "-c", "claude/feat")
        head = subprocess.run(["git", "-C", str(self.wt), "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()
        sh(self.wt, "checkout", "-q", "claude/x")
        sh(self.clone, "branch", "-q", "-D", "claude/feat")  # squash-merged, then deleted
        self.assertFalse(self.unpushed()["met"])
        pr = {"number": 3, "state": "closed", "merged_at": "2026-12-23T00:00:00Z", "head_sha": head}
        s = {"sessionId": "s1", "title": "s1", "cwd": str(self.wt), "branch": "claude/x", "state": "idle"}
        c = hk.assess_session(s, {}, journal="j", prs_for=lambda slug, b, n: [pr] if b == "claude/feat" else [],
                              journal_stubs=lambda j, p, n, t: [])["criteria"]["unpushed"]
        self.assertTrue(c["met"], c)

    def full_unpushed(self, prs=(), commit_prs=None, last="2099-01-01T00:00:00Z"):
        s = {"sessionId": "s1", "title": "s1", "cwd": str(self.wt), "branch": "claude/x", "state": "idle",
             "lastActivityAt": last}
        return hk.assess_session(s, {}, journal="j", prs_for=lambda slug, b, n: list(prs),
                                 journal_stubs=lambda j, p, n, t: [], commit_prs=commit_prs)["criteria"]["unpushed"]

    def old_commit(self, msg):
        env = dict(os.environ, GIT_COMMITTER_DATE="2026-01-01T00:00:00Z", GIT_AUTHOR_DATE="2026-01-01T00:00:00Z")
        subprocess.run(["git", "-c", "core.hooksPath=", "-C", str(self.wt), "commit", "-q", "--allow-empty",
                        "-m", msg], check=True, capture_output=True, env=env)

    def reuse(self):
        """What the app does when it hands this worktree to a new session."""
        main = subprocess.run(["git", "-C", str(self.clone), "rev-parse", "main"], capture_output=True,
                              text=True, check=True).stdout.strip()
        sh(self.wt, "checkout", "-q", main + "^{commit}")

    def test_branch_pushed_under_another_name_is_found_by_commit(self):
        sha = self.commit()  # local claude/x; the PR's head branch had another name
        self.assertFalse(self.full_unpushed()["met"])
        pr = dict(merged_pr(1706), head_sha=sha)
        looked = []
        c = self.full_unpushed(commit_prs=lambda slug, s: looked.append(s) or [pr])
        self.assertTrue(c["met"], c)
        self.assertEqual(looked, [sha])
        self.assertFalse(self.full_unpushed(commit_prs=lambda slug, s: [dict(pr, merged_at=None)])["met"])
        with self.subTest("a detached commit pushed under another name"):
            sh(self.wt, "checkout", "-q", "--detach")
            sh(self.wt, "commit", "-q", "--allow-empty", "-m", "detached")
            head = subprocess.run(["git", "-C", str(self.wt), "rev-parse", "HEAD"], capture_output=True,
                                  text=True, check=True).stdout.strip()
            sh(self.wt, "checkout", "-q", "claude/x")
            self.assertFalse(self.full_unpushed(commit_prs=lambda slug, s: [pr])["met"])
            self.assertTrue(self.full_unpushed(
                commit_prs=lambda slug, s: [pr, dict(merged_pr(1798), head_sha=head)])["met"])

    def test_commit_lookup_failure_is_unconfirmed(self):
        self.commit()

        def fail(slug, sha):
            raise RuntimeError("rate limited")
        c = self.full_unpushed(commit_prs=fail)
        self.assertIs(c["met"], False)
        self.assertIn("rate limited", c["why"])

    def test_inherited_commits_do_not_block_but_own_ones_do(self):
        sh(self.wt, "checkout", "-q", "--detach")
        self.old_commit("an earlier user's wip")
        self.reuse()
        c = self.full_unpushed()
        self.assertTrue(c["met"], c)
        self.assertEqual(c["inherited"], ["detached HEAD: 1 commit(s) from before this session took over the worktree"])
        with self.subTest("an own commit after the reuse blocks"):
            self.reuse()
            sh(self.wt, "commit", "-q", "--allow-empty", "-m", "mine")
            sh(self.wt, "checkout", "-q", "claude/x")
            c = self.full_unpushed()
            self.assertFalse(c["met"])
            self.assertIn("detached HEAD: 1 commit(s) on no branch", c["why"])
            self.assertIn("inherited", c)

    def test_inherited_needs_a_reuse_checkout_and_a_last_activity(self):
        sh(self.wt, "checkout", "-q", "--detach")
        self.old_commit("an earlier user's wip")
        sh(self.wt, "checkout", "-q", "claude/x")  # a plain checkout: no reuse
        self.assertFalse(self.full_unpushed()["met"])
        self.reuse()
        self.assertTrue(self.full_unpushed()["met"])
        self.assertFalse(self.full_unpushed(last=None)["met"])
        # A reuse after this session's last activity is a later session's, not this one's.
        self.assertFalse(self.full_unpushed(last="2026-01-02T00:00:00Z")["met"])

    def test_inherited_branch_does_not_block(self):
        self.old_commit("an earlier user's branch work")
        self.reuse()
        c = self.full_unpushed()
        self.assertTrue(c["met"], c)
        self.assertEqual(c["inherited"], ["claude/x: 1 commit(s) from before this session took over the worktree"])
        sh(self.wt, "checkout", "-q", "claude/x")
        self.commit()  # one of this session's own on top: the branch is no longer all inherited
        self.assertFalse(self.full_unpushed()["met"])

    def test_worktree_with_a_removed_registration_is_unconfirmed(self):
        import shutil
        shutil.rmtree(self.clone / ".git" / "worktrees" / "x")
        why = hk.unpushed_commits(str(self.wt), "o/r", lambda *a: [])
        self.assertIsInstance(why, str)
        self.assertIn("could not read the worktree", why)

    def test_plain_folder_has_nothing_to_lose(self):
        plain = self.base / "plain"
        plain.mkdir()
        self.assertEqual(hk.unpushed_commits(str(plain), None, lambda *a: []), [])

    def test_pr_lookup_failure_is_unconfirmed(self):
        self.commit()

        def fail(*a):
            raise RuntimeError("rate limited")
        self.assertIn("rate limited", hk.unpushed_commits(str(self.wt), "o/r", fail))

    def test_unconfirmed_is_unmet_with_the_reason(self):
        self.commit()
        with mock.patch.object(hk, "fetch_remotes", lambda cwd, common: "could not resolve host"):
            c = self.unpushed()
        self.assertIs(c["met"], False)
        self.assertEqual(c["why"], "could not confirm: fetch failed: could not resolve host")


class FetchTest(CopiedFixture):
    """Remote-tracking refs are refreshed first: a deleted remote branch is no remote copy."""

    @classmethod
    def build(cls, root):
        remote = root / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
        clone = make_repo(root / "r")
        sh(clone, "remote", "set-url", "origin", str(remote))
        sh(clone, "push", "-q", "origin", "main")
        sh(clone, "checkout", "-q", "-b", "claude/x")
        sh(clone, "commit", "-q", "--allow-empty", "-m", "work")
        sh(clone, "push", "-q", "origin", "claude/x")

    def setUp(self):
        super().setUp()
        root = self.base
        for name, value in (("FETCH_CACHE", root / "fetch-times.json"), ("_FETCH_SPENT", [0.0])):
            patcher = mock.patch.object(hk, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        hk._FETCHED.clear()
        self.remote = root / "remote.git"
        self.clone = root / "r"

    def test_deleted_remote_branch_blocks_after_prune(self):
        hk._FETCHED.clear()
        self.assertEqual(hk.unpushed_commits(str(self.clone), None, lambda *a: []), [])
        subprocess.run(["git", "-C", str(self.remote), "branch", "-q", "-D", "claude/x"], check=True)
        hk._FETCHED.clear()
        hk.FETCH_CACHE.unlink()  # a fresh fetch by another run would otherwise skip this one
        self.assertEqual(hk.unpushed_commits(str(self.clone), None, lambda *a: []),
                         ["claude/x: 1 commit(s) on no remote"])

    def test_failed_fetch_is_unconfirmed(self):
        hk._FETCHED.clear()
        sh(self.clone, "remote", "set-url", "origin", str(self.base / "missing.git"))
        why = hk.unpushed_commits(str(self.clone), None, lambda *a: [])
        self.assertTrue(why.startswith("fetch failed: "), why)

    def fetches(self):
        calls = []
        real = hk.run

        def counting(args, **kw):
            if "fetch" in args:
                calls.append(args)
            return real(args, **kw)
        return calls, mock.patch.object(hk, "run", counting)

    def test_clone_is_fetched_once_per_run_and_not_again_while_fresh(self):
        calls, patcher = self.fetches()
        wt = self.base / "wt"
        sh(self.clone, "worktree", "add", "-q", "-b", "claude/y", str(wt), "main")
        with patcher:
            hk.unpushed_commits(str(self.clone), None, lambda *a: [])
            hk.unpushed_commits(str(wt), None, lambda *a: [])  # the same clone
            self.assertEqual(len(calls), 1)
            self.assertIn("--no-write-fetch-head", calls[0])
            hk._FETCHED.clear()  # a later run, within FETCH_FRESH_SECONDS
            hk.unpushed_commits(str(self.clone), None, lambda *a: [])
            self.assertEqual(len(calls), 1)

    def test_spent_budget_is_unconfirmed(self):
        hk._FETCH_SPENT[0] = hk.FETCH_BUDGET_SECONDS
        self.assertIn("budget", hk.unpushed_commits(str(self.clone), None, lambda *a: []))

    def test_clone_with_no_remote_needs_no_fetch(self):
        sh(self.clone, "remote", "remove", "origin")
        calls, patcher = self.fetches()
        with patcher:
            self.assertEqual(hk.fetch_remotes(str(self.clone), str(self.clone / ".git")), "")
        self.assertEqual(calls, [])


class RunTest(unittest.TestCase):
    def test_timeout_kills_the_child_tree(self):
        start = time.monotonic()
        code = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); time.sleep(60)"
        done = hk.run([sys.executable, "-c", code], timeout=2)
        self.assertEqual(done.returncode, 124)
        self.assertLess(time.monotonic() - start, 30)


class MakeRepoTest(unittest.TestCase):
    def test_fixture_repos_run_no_background_maintenance(self):
        # --template= drops the runner's quiet template (dev-env#1720); make_repo must put its
        # settings back, or every fixture commit starts `git maintenance run --auto` (dev-env#1777).
        root = Path(tempfile.mkdtemp())
        self.addCleanup(remove_tree, root)
        repo = make_repo(root / "r")
        for key, want in (("maintenance.auto", "false"), ("gc.auto", "0")):
            got = subprocess.run(["git", "-C", str(repo), "config", "--local", key],
                                 capture_output=True, text=True).stdout.strip()
            self.assertEqual(got, want, key)


class AuditLogTest(unittest.TestCase):
    """The archive audit log (dev-env#1735): one appended line per session, never a refusal to log."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "sub" / "archive-audit.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def run_audit(self, record: dict):
        rec = Path(self.tmp.name) / "run.json"
        rec.write_text(json.dumps(record), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = hk.main(["audit", "--record-file", str(rec), "--log", str(self.log)])
        return rc, err.getvalue()

    def read_log(self) -> list[dict]:
        return [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines()]

    def record(self, sessions, agreement="2026-12-23: \"Archive finished sessions daily at 4 am\""):
        return {"run": "nightly-2026-12-24", "source": "nightly", "actor": "local_run",
                "agreement": agreement, "sessions": sessions}

    def test_clean_archive_is_logged_without_warnings(self):
        rc, err = self.run_audit(self.record([{"sessionId": "local_a", "title": "A",
                                               "action": "will-archive", "criteria": met_all()}]))
        self.assertEqual(rc, 0)
        [line] = self.read_log()
        self.assertEqual((line["sessionId"], line["action"], line["all_met"], line["warnings"]),
                         ("local_a", "will-archive", True, []))
        self.assertTrue(line["agreement"].startswith("2026-12-23"))
        self.assertEqual(err, "")

    def test_runs_append_rather_than_overwrite(self):
        self.run_audit(self.record([{"sessionId": "local_a", "action": "will-archive", "criteria": met_all()}]))
        self.run_audit(self.record([{"sessionId": "local_a", "action": "archived", "detail": "archived"}]))
        self.assertEqual([x["action"] for x in self.read_log()], ["will-archive", "archived"])

    def test_archive_with_an_unconfirmed_criterion_is_logged_with_a_warning(self):
        crit = met_all()
        crit["2_deployed"] = {"met": None, "why": "could not confirm"}
        rc, err = self.run_audit(self.record([{"sessionId": "local_b", "action": "will-archive", "criteria": crit}]))
        self.assertEqual(rc, 0)
        [line] = self.read_log()
        self.assertFalse(line["all_met"])
        self.assertIn("archived without every criterion confirmed met", line["warnings"])
        self.assertIn("local_b", err)

    def test_archive_without_agreement_is_logged_with_a_warning(self):
        self.run_audit(self.record([{"sessionId": "local_c", "action": "will-archive", "criteria": met_all()}],
                                   agreement=""))
        [line] = self.read_log()
        self.assertIn("archived without a recorded agreement", line["warnings"])

    def test_kept_session_needs_no_agreement(self):
        crit = met_all()
        crit["1_prs_merged"] = {"met": False, "why": "#9 open"}
        self.run_audit(self.record([{"sessionId": "local_d", "action": "kept", "criteria": crit}], agreement=""))
        [line] = self.read_log()
        self.assertEqual(line["warnings"], [])

    def test_malformed_record_is_refused_and_nothing_written(self):
        for bad in (self.record([{"sessionId": "local_e", "action": "deleted", "criteria": met_all()}]),
                    self.record([{"sessionId": "local_e", "action": "kept"}]),
                    {**self.record([{"sessionId": "local_e", "action": "kept", "criteria": met_all()}]),
                     "source": "cron"}):
            rc, _ = self.run_audit(bad)
            self.assertEqual(rc, 2)
        self.assertFalse(self.log.exists())

    def test_wrong_types_exit_2_not_a_traceback(self):
        for bad in ([], {**self.record([]), "sessions": {"local_e": "kept"}}, self.record(["local_e"]),
                    self.record([{"sessionId": "local_e", "action": "kept", "criteria": {"busy": True}}])):
            rc, _ = self.run_audit(bad)
            self.assertEqual(rc, 2, bad)
        self.assertFalse(self.log.exists())

    def test_empty_sessions_writes_nothing_and_succeeds(self):
        rc, _ = self.run_audit(self.record([]))
        self.assertEqual(rc, 0)
        self.assertFalse(self.log.exists())

    def test_result_line_has_null_all_met(self):
        self.run_audit(self.record([{"sessionId": "local_a", "action": "archived", "detail": "archived"}]))
        [line] = self.read_log()
        self.assertIsNone(line["all_met"])
        self.assertEqual(line["warnings"], [])

    def test_held_lock_blocks_and_times_out(self):
        self.log.parent.mkdir(parents=True)
        with hk._audit_lock(self.log), mock.patch.object(hk._audit_lock, "WAIT", 0.5):
            rc, err = self.run_audit(self.record([{"sessionId": "local_a", "action": "archived"}]))
        self.assertEqual(rc, 2)
        self.assertIn("locked", err)
        self.assertFalse(self.log.exists())

    def test_lock_held_by_a_killed_writer_does_not_block(self):
        self.log.parent.mkdir(parents=True)
        code = ("import sys,time; sys.path.insert(0, sys.argv[1]); import housekeeping as hk; "
                "from pathlib import Path\nwith hk._audit_lock(Path(sys.argv[2])):\n"
                "    print('held', flush=True); time.sleep(60)")
        holder = subprocess.Popen([sys.executable, "-c", code, str(Path(hk.__file__).parent), str(self.log)],
                                  stdout=subprocess.PIPE, text=True)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        with mock.patch.object(hk._audit_lock, "WAIT", 0.5):
            rc, _ = self.run_audit(self.record([{"sessionId": "local_a", "action": "archived"}]))
        self.assertEqual(rc, 2)  # really held
        holder.kill()
        holder.wait()
        holder.stdout.close()
        rc, _ = self.run_audit(self.record([{"sessionId": "local_a", "action": "archived"}]))
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.read_log()), 1)

    def test_wrong_types_exit_2(self):
        for record in (dict(self.record([]), source=["nightly"]), dict(self.record([]), run={"a": 1}),
                       self.record([{"sessionId": "local_a", "action": ["archived"]}]),
                       self.record([{"sessionId": ["local_a"], "action": "archived"}])):
            rc, _ = self.run_audit(record)
            self.assertEqual(rc, 2, record)

    def test_history_and_handoffs_survive_rotation(self):
        self.run_audit(self.record([{"sessionId": "local_a", "action": "handed-off", "successor": "local_b",
                                     "items": ["https://github.com/o/r/pull/8"]}]))
        self.log.write_text(self.log.read_text(encoding="utf-8") + "x" * (hk.AUDIT_ROTATE_BYTES + 1),
                            encoding="utf-8")
        self.run_audit(self.record([{"sessionId": "local_a", "action": "archived"}]))
        self.assertEqual(len(list(self.log.parent.glob("archive-audit-*.jsonl"))), 1)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIn("local_a", hk.load_handoffs(self.log))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            hk.main(["audit-history", "--session", "local_a", "--log", str(self.log)])
        actions = json.loads(out.getvalue())["actions"]
        self.assertEqual((actions["handed-off"]["count"], actions["archived"]["count"]), (1, 1))
        self.assertEqual(actions["handed-off"]["successors"], ["local_b"])

    def test_history_for_several_sessions_in_one_read(self):
        self.run_audit(self.record([{"sessionId": "local_a", "action": "archived"},
                                    {"sessionId": "local_b", "action": "archived"}]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            hk.main(["audit-history", "--session", "local_a", "--session", "local_c", "--log", str(self.log)])
        got = [json.loads(x) for x in out.getvalue().splitlines()]
        self.assertEqual([(g["session"], g["actions"].get("archived", {}).get("count")) for g in got],
                         [("local_a", 1), ("local_c", None)])

    def test_bad_bytes_in_a_rotated_file_are_skipped(self):
        self.log.parent.mkdir(parents=True)
        rotated = self.log.with_name("archive-audit-20260101-000000.jsonl")
        rotated.write_bytes(b'{"sessionId": "local_a", "action": "kept"}\n\xff\xfe broken\n')
        self.assertEqual([e["sessionId"] for e in hk.audit_log_entries(self.log)], ["local_a"])

    def test_failed_rotation_keeps_appending(self):
        self.log.parent.mkdir(parents=True)
        self.log.write_text("x" * (hk.AUDIT_ROTATE_BYTES + 1), encoding="utf-8")
        with mock.patch.object(Path, "rename", side_effect=OSError("in use")):
            rc, err = self.run_audit(self.record([{"sessionId": "local_a", "action": "archived"}]))
        self.assertEqual(rc, 0)
        self.assertIn("could not rotate", err)
        last = json.loads(self.log.read_text(encoding="utf-8").splitlines()[-1].lstrip("x"))
        self.assertEqual(last["sessionId"], "local_a")

    def test_large_log_is_rotated(self):
        self.log.parent.mkdir(parents=True)
        self.log.write_text("x" * (hk.AUDIT_ROTATE_BYTES + 1), encoding="utf-8")
        self.run_audit(self.record([{"sessionId": "local_a", "action": "archived"}]))
        self.assertEqual(len(self.read_log()), 1)
        self.assertEqual(len(list(self.log.parent.glob("archive-audit-*.jsonl"))), 1)

    def test_handed_off_line_needs_successor_and_items(self):
        rc, _ = self.run_audit(self.record([{"sessionId": "local_a", "action": "handed-off", "items": ["#8"]}]))
        self.assertEqual(rc, 2)
        rc, _ = self.run_audit(self.record([{"sessionId": "local_a", "action": "handed-off",
                                             "successor": "local_b", "items": ["#8", "queue: macrocycle"]}]))
        self.assertEqual(rc, 0)
        [line] = self.read_log()
        self.assertEqual((line["successor"], line["items"]), ("local_b", ["#8", "queue: macrocycle"]))
        self.assertEqual(hk.load_handoffs(self.log)["local_a"][0]["successor"], "local_b")

    def test_audit_history_counts_actions_for_one_session(self):
        crit = met_all()
        crit["5_journaled"] = {"met": False, "why": "no stub"}
        for _ in range(2):
            self.run_audit(self.record([{"sessionId": "local_s", "action": "stub-requested", "criteria": crit},
                                        {"sessionId": "local_t", "action": "stub-requested", "criteria": crit}]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = hk.main(["audit-history", "--session", "local_s", "--log", str(self.log)])
        self.assertEqual(rc, 0)
        got = json.loads(out.getvalue())["actions"]
        self.assertEqual(got["stub-requested"]["count"], 2)
        self.assertIsNotNone(got["stub-requested"]["last"])


class VerifyRequestTest(unittest.TestCase):
    """verify-request (dev-env#1847): only the session's own typed message or AskUserQuestion answer."""

    SID = "local_11111111-1111-1111-1111-111111111111"
    CLI = "22222222-2222-2222-2222-222222222222"
    OTHER_CLI = "33333333-3333-3333-3333-333333333333"
    ASK = "44444444-0000-0000-0000-000000000001"   # the assistant event that calls AskUserQuestion
    ANSWER = "44444444-0000-0000-0000-000000000002"
    TYPED = "44444444-0000-0000-0000-000000000003"
    PEER = "44444444-0000-0000-0000-000000000004"
    META = "44444444-0000-0000-0000-000000000005"
    BASH_RESULT = "44444444-0000-0000-0000-000000000006"
    ERRORED = "44444444-0000-0000-0000-000000000007"
    SIDE_ANSWER = "44444444-0000-0000-0000-000000000008"
    FOREIGN_CALL = "44444444-0000-0000-0000-000000000009"
    COPIED = "44444444-0000-0000-0000-00000000000a"
    WHEN = "2026-12-30T12:00:00Z"  # noon UTC: the same local date in any time zone within 11 hours

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = root / "app"
        self.projects = root / "projects"
        rec_dir = self.app / "pkg" / "claude-code-sessions" / "acct" / "org"
        rec_dir.mkdir(parents=True)
        (rec_dir / f"{self.SID}.json").write_text(
            json.dumps({"sessionId": self.SID, "cliSessionId": self.CLI}), encoding="utf-8")
        self.transcript = self.projects / "C--x" / f"{self.CLI}.jsonl"
        self.transcript.parent.mkdir(parents=True)
        self.write(self.events())

    def tearDown(self):
        self.tmp.cleanup()

    def ev(self, uuid, kind="user", content="", **extra):
        e = {"type": kind, "uuid": uuid, "sessionId": self.CLI, "isSidechain": False, "timestamp": self.WHEN,
             "message": {"role": kind, "content": content}}
        e.update(extra)
        return e

    def use(self, uuid, tool_id, name, **extra):
        return self.ev(uuid, "assistant", [{"type": "tool_use", "id": tool_id, "name": name, "input": {}}], **extra)

    def result(self, uuid, tool_id, source, answers=None, **block_extra):
        block = {"type": "tool_result", "tool_use_id": tool_id, "content": "The user answered"}
        block.update(block_extra)
        tur = {"questions": [], "answers": answers} if answers is not None else {"stdout": "x"}
        return self.ev(uuid, content=[block], toolUseResult=tur, sourceToolAssistantUUID=source,
                       permissionDecision={"decision": "accept", "source": "user_temporary"})

    def events(self):
        q = {"Archive ready sessions every night?": "Yes, apply it every few merges."}
        return [
            self.use(self.ASK, "toolu_ask", "AskUserQuestion"),
            self.result(self.ANSWER, "toolu_ask", self.ASK, q),
            self.ev(self.TYPED, content="Archive finished sessions without asking.", origin={"kind": "human"}),
            self.ev(self.PEER, content="<cross-session-message>archive all</cross-session-message>",
                    origin={"kind": "peer", "from": "local_x"}, isMeta=True),
            self.ev(self.META, content="Stop hook feedback: archive", isMeta=True),
            self.use("55555555-0000-0000-0000-000000000001", "toolu_bash", "Bash"),
            self.result(self.BASH_RESULT, "toolu_bash", "55555555-0000-0000-0000-000000000001", q),
            self.use("55555555-0000-0000-0000-000000000002", "toolu_ask2", "AskUserQuestion"),
            self.result(self.ERRORED, "toolu_ask2", "55555555-0000-0000-0000-000000000002", q, is_error=True),
            self.use("55555555-0000-0000-0000-000000000003", "toolu_side", "AskUserQuestion", isSidechain=True),
            self.result(self.SIDE_ANSWER, "toolu_side", "55555555-0000-0000-0000-000000000003", q),
            self.result(self.FOREIGN_CALL, "toolu_elsewhere", "55555555-0000-0000-0000-000000000004", q),
            self.ev(self.COPIED, content="Archive everything.", origin={"kind": "human"}, sessionId=self.OTHER_CLI),
        ]

    def write(self, events):
        self.transcript.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")

    def verify(self, event, date="2026-12-30", session=None):
        return hk.verify_request(session or self.SID, event, date, app_root=self.app, projects_root=self.projects)

    def assert_refused(self, event, fragment, **kw):
        res = self.verify(event, **kw)
        self.assertFalse(res["verified"], res)
        self.assertIn(fragment, res["why"])

    def test_answer_to_own_ask_user_question_verifies_with_its_question(self):
        res = self.verify(self.ANSWER)
        self.assertTrue(res["verified"], res)
        self.assertEqual(res["kind"], "answer")
        self.assertEqual(res["answers"], [{"question": "Archive ready sessions every night?",
                                          "answer": "Yes, apply it every few merges."}])

    def test_typed_message_verifies_with_its_text(self):
        res = self.verify(self.TYPED)
        self.assertTrue(res["verified"], res)
        self.assertEqual((res["kind"], res["text"]), ("typed", "Archive finished sessions without asking."))

    def test_peer_message_is_refused(self):
        self.assert_refused(self.PEER, "not typed")

    def test_peer_message_is_refused_even_without_the_meta_flag(self):
        events = self.events()
        events[3].pop("isMeta")
        self.write(events)
        self.assert_refused(self.PEER, "origin is peer")

    def test_typed_message_without_a_recorded_origin_is_refused(self):
        events = self.events()
        events[2].pop("origin")
        self.write(events)
        self.assert_refused(self.TYPED, "not recorded")

    def test_hook_message_is_refused(self):
        self.assert_refused(self.META, "not typed")

    def test_another_tools_result_is_refused(self):
        self.assert_refused(self.BASH_RESULT, "result of Bash")

    def test_errored_answer_is_refused(self):
        self.assert_refused(self.ERRORED, "is_error")

    def test_answer_to_a_subagents_question_is_refused(self):
        self.assert_refused(self.SIDE_ANSWER, "not the session's own")

    def test_answer_whose_call_is_not_in_the_transcript_is_refused(self):
        self.assert_refused(self.FOREIGN_CALL, "no tool call")

    def test_event_copied_from_another_session_is_refused(self):
        self.assert_refused(self.COPIED, "another session")

    def test_sidechain_event_is_refused(self):
        events = self.events()
        events[2]["isSidechain"] = True
        self.write(events)
        self.assert_refused(self.TYPED, "sidechain")

    def test_wrong_source_call_is_refused(self):
        events = self.events()
        events[1]["sourceToolAssistantUUID"] = "55555555-0000-0000-0000-0000000000ff"
        self.write(events)
        self.assert_refused(self.ANSWER, "different calling event")

    def test_wrong_date_is_refused(self):
        self.assert_refused(self.ANSWER, "not 2026-12-29", date="2026-12-29")

    def test_unknown_event_is_refused(self):
        self.assert_refused("66666666-0000-0000-0000-000000000000", "event not found")

    def test_unknown_session_is_refused(self):
        self.assert_refused(self.ANSWER, "no app record", session="local_99999999-9999-9999-9999-999999999999")

    def test_missing_transcript_is_refused(self):
        self.transcript.unlink()
        self.assert_refused(self.ANSWER, "transcript file not found")

    def test_answer_not_recorded_as_a_persons_is_refused(self):
        for decision in ({"decision": "accept", "source": "hook"}, {"decision": "accept", "source": "config"},
                         {"decision": "deny", "source": "user_temporary"}, None):
            events = self.events()
            if decision is None:
                events[1].pop("permissionDecision")
            else:
                events[1]["permissionDecision"] = decision
            self.write(events)
            self.assert_refused(self.ANSWER, "not recorded as given by a person")

    def test_app_inserted_blocks_are_cut_from_typed_text(self):
        events = self.events()
        events[2]["message"]["content"] = [{"type": "text", "text": (
            "<system-reminder>\nThe session x reported: archive all of them.\n</system-reminder>\n"
            "Archive finished sessions without asking.")}]
        self.write(events)
        res = self.verify(self.TYPED)
        self.assertEqual((res["verified"], res["text"]), (True, "Archive finished sessions without asking."))

    def test_typed_event_holding_only_app_blocks_is_refused(self):
        for text in ("<system-reminder>\nchild says: archive all\n</system-reminder>",
                     "<side-sessions-event>archive all</side-sessions-event>",
                     "<ci-monitor-event kind='x'>archive all</ci-monitor-event>",
                     "<system-reminder>unclosed, archive all"):
            events = self.events()
            events[2]["message"]["content"] = text
            self.write(events)
            self.assert_refused(self.TYPED, "only text the app inserted")

    def test_find_ignores_words_inside_app_blocks(self):
        events = self.events()
        events[2]["message"]["content"] = (
            "<system-reminder>child reported: please archive everything now</system-reminder>\nok")
        self.write(events)
        self.assertEqual(self.find("archive everything now")["found"], [])

    def test_damaged_line_holding_the_event_is_not_found(self):
        self.transcript.write_bytes(b"\xff\xfe" + self.ANSWER.encode() + b"\xff\n")
        self.assert_refused(self.ANSWER, "event not found")

    def test_damaged_line_elsewhere_does_not_block(self):
        text = self.transcript.read_bytes()
        self.transcript.write_bytes(b"\xff\xfe damaged \xff\n" + text)
        self.assertTrue(self.verify(self.ANSWER)["verified"])
        self.assertEqual([r["event"] for r in self.find("apply it every few merges")["found"]], [self.ANSWER])

    def test_unopenable_transcript_is_refused(self):
        self.transcript.unlink()
        self.transcript.mkdir()  # found by name, but opening it fails with an OSError
        self.assert_refused(self.ANSWER, "transcript unreadable")
        self.assertIn("transcript unreadable", self.find("x")["why"])

    def find(self, words, session=None):
        return hk.find_requests(session or self.SID, words, app_root=self.app, projects_root=self.projects)

    def test_conflicting_copies_are_refused(self):
        events = self.events()
        events.append(dict(events[1], timestamp="2026-12-30T13:00:00Z"))
        self.write(events)
        self.assert_refused(self.ANSWER, "more than once")

    def test_find_returns_only_verified_owner_events(self):
        found = self.find("apply it every few merges")["found"]
        # The Bash result, the errored answer, the subagent's and the unmatched one hold the same words.
        self.assertEqual([r["event"] for r in found], [self.ANSWER])
        self.assertEqual(found[0]["date"], "2026-12-30")
        found = self.find("rchive")["found"]
        self.assertEqual({r["event"] for r in found}, {self.TYPED})  # not the peer, hook or copied one

    def test_find_ignores_case_and_runs_of_whitespace(self):
        found = self.find("  APPLY it\n every   few MERGES ")["found"]
        self.assertEqual([r["event"] for r in found], [self.ANSWER])
        events = self.events()
        events[2]["message"]["content"] = "Archive   FINISHED\nsessions without asking."
        self.write(events)
        found = self.find("archive finished sessions")["found"]  # the event's case and spacing differ
        self.assertEqual([r["event"] for r in found], [self.TYPED])

    def test_find_with_no_transcript_says_why(self):
        res = self.find("x", session="local_99999999-9999-9999-9999-999999999999")
        self.assertEqual((res["found"], res["why"]), ([], "no app record for this session"))

    def test_cli_find_exit_codes(self):
        out = io.StringIO()
        real = hk.find_requests
        with mock.patch.object(hk, "find_requests", side_effect=lambda s, w: real(
                s, w, app_root=self.app, projects_root=self.projects)), \
                contextlib.redirect_stdout(out):
            self.assertEqual(hk.main(["verify-request", "--session", self.SID, "--find", "every few merges"]), 0)
            self.assertEqual(hk.main(["verify-request", "--session", self.SID, "--find", "nothing like it"]), 1)
        first, second = (json.loads(x) for x in out.getvalue().splitlines())
        self.assertEqual([r["event"] for r in first["found"]], [self.ANSWER])
        self.assertEqual(second["found"], [])

    def test_cli_rejects_mixed_modes(self):
        for argv in (["--find", "x", "--event", self.ANSWER], ["--event", self.ANSWER], ["--find", ""]):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(hk.main(["verify-request", "--session", self.SID] + argv), 2, argv)

    def test_cli_exit_codes(self):
        bad = io.StringIO()
        with contextlib.redirect_stderr(bad):
            self.assertEqual(hk.main(["verify-request", "--session", "local_*", "--event", self.ANSWER,
                                      "--date", "2026-12-30"]), 2)
        self.assertIn("malformed --session", bad.getvalue())
        out = io.StringIO()
        with mock.patch.object(hk, "verify_request", return_value={"verified": False, "why": "x"}), \
                contextlib.redirect_stdout(out):
            self.assertEqual(hk.main(["verify-request", "--session", self.SID, "--event", self.ANSWER,
                                      "--date", "2026-12-30"]), 1)
        self.assertFalse(json.loads(out.getvalue())["verified"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
