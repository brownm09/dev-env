#!/usr/bin/env python3
"""Tests for signoff-queue.py, the page for working through design sign-off readouts (dev-env#1462).

Required when changing `signoff-queue.py`, or the parts of `_signoff_gate.py` it imports
(`required`, `decide`, `approved_in`, `readout_comment`, `UNTICKED_BOX_RE`, `PENDING_LABEL`, and the
reason constants the page words its state line from).
Run: `py -3 claude/scripts/tests/test_signoff_queue.py`

`gh` is replaced by FakeGh, an in-memory GitHub holding PRs and comments, so nothing touches the
network. The approval cases hand the faked PR to the real merge gate, `pre-merge-findings-gate.py`,
through its MERGE_GATE_TEST_JSON seam. The page cases run the real server on 127.0.0.1.

`py -3 claude/scripts/tests/test_signoff_queue.py --demo` serves the page over three fixture PRs
(nothing is written to GitHub), for looking at the interface by hand.
"""
import atexit
import copy
import http.client
import importlib.util
import io
import json
import os
import re
import shutil
from _throwaway_repo import _rmtree  # clears read-only git files (dev-env#1749)
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from contextlib import redirect_stdout
from urllib.parse import urlencode, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)

from _heartbeat_isolation import isolate_heartbeat  # noqa: E402

isolate_heartbeat()

import _signoff_gate as gate  # noqa: E402

_spec = importlib.util.spec_from_file_location("signoff_queue", os.path.join(SCRIPTS, "signoff-queue.py"))
sq = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sq)

# `main` runs the real `switchyard` unless given one. Tests that don't give one see it missing, on
# every machine, whether or not it is installed; the Switchyard tests below use FakeSwitchyard.
REAL_RUN_SWITCHYARD = sq.run_switchyard


def _no_switchyard(args):
    raise sq.SwitchyardError(sq.NO_SWITCHYARD)


sq.run_switchyard = _no_switchyard

# Waiting sessions (dev-env#1655): never this machine's records or its `claude`. Tests that don't
# pass their own see an empty records folder; the WaitingSessions tests below use fixture records.
EMPTY_RECORDS = tempfile.mkdtemp()
atexit.register(shutil.rmtree, EMPTY_RECORDS, True)  # dev-env#1781
sq.WAITING_DIR = EMPTY_RECORDS
REAL_RUN_AGENTS = sq.run_agents


def _no_claude():
    raise sq.AgentsError(sq.NO_CLAUDE)


sq.run_agents = _no_claude

HOOK = os.path.join(SCRIPTS, "pre-merge-findings-gate.py")
ME, STRANGER = "me", "stranger"
HEAD = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
OLD = "0f0e0d0c0b0a09080706050403020100ffeeddcc"
YES = "Summary.\n\n## Design sign-off\n\nRequired: yes — changes the UI\n"
NO = "Summary.\n\n## Design sign-off\n\nRequired: no — docs only\n"
FENCE = "```"


def readout(head, ticked=False, quoted_example=False):
    """A readout comment body as /signoff Step 3 writes it."""
    box = "x" if ticked else " "
    example = (f"\n{FENCE}\n- [ ] **Approve merge** for `{head[:7]}`\n{FENCE}\n" if quoted_example else "")
    return (f"## Sign-off readout for `{head[:7]}`\n{example}\n"
            f"- [{box}] **Approve merge** for `{head[:7]}`\n\n"
            "Tick the box to approve on GitHub, or answer in the Claude session; either one records the approval.\n"
            "To request changes, reply below.\n\n"
            f"<!-- design-signoff-readout: sha={head} -->\n\n"
            "## Review\n\nNo blocking findings.\n\n### For the approver\n\n| # | Tradeoff |\n|---|---|\n| 1 | x |\n")


class FakeGh:
    """In-memory GitHub answering the `gh` calls signoff-queue.py makes."""

    def __init__(self, viewer=ME):
        self.viewer = viewer
        self.prs = {}  # (repo, number) -> dict
        self.comments = {}  # id -> dict
        self.next_id = 100
        self.writes = []
        self.searches = []
        self.fail_patch = False

    def add_pr(self, repo, number, body, state="open", labels=(), head=HEAD, title=None, author=ME):
        self.prs[(repo, number)] = {"repo": repo, "number": number, "body": body, "state": state,
                                    "labels": list(labels), "head": head, "author": author,
                                    "title": title or f"PR {number} of {repo}"}

    def comment(self, repo, number, body, author=ME, rendered=None):
        self.next_id += 1
        self.comments[self.next_id] = {"id": self.next_id, "repo": repo, "number": number,
                                       "body": body, "user": author, "rendered": rendered}
        return self.next_id

    def _pr_url(self, repo, n):
        return f"https://github.com/{repo}/pull/{n}"

    def _comment_json(self, c):
        return {"id": c["id"], "body": c["body"], "user": {"login": c["user"]},
                "body_html": c.get("rendered") or "<p>" + c["body"].replace("<", "&lt;") + "</p>",
                "html_url": f"{self._pr_url(c['repo'], c['number'])}#issuecomment-{c['id']}"}

    def __call__(self, args, payload=None):
        if args[:2] == ["api", "user"]:
            return {"login": self.viewer}
        if args[:2] == ["search", "prs"]:
            return self._search(args)
        method = args[args.index("-X") + 1] if "-X" in args else ("POST" if payload is not None else "GET")
        path = next(a for a in args if a.startswith("repos/")).split("?")[0]
        if method != "GET":
            self.writes.append((method, path, copy.deepcopy(payload)))
        return self._api(method, path, payload)

    def _search(self, args):
        self.searches.append(args)
        kind, scope = args[2], args[3]
        extra = args[4:args.index("--limit")]
        rows = []
        for (repo, n), p in sorted(self.prs.items()):
            if (kind == "--owner" and repo.split("/")[0] != scope) or (kind == "--repo" and repo != scope):
                continue
            state = "open" if p["state"] == "open" else "closed"
            if "--state" in extra and extra[extra.index("--state") + 1] != state:
                continue
            if "--merged" in extra and p["state"] != "merged":
                continue
            if "--author" in extra and extra[extra.index("--author") + 1] != p["author"]:
                continue
            if extra[0] == "--label" and extra[1] not in p["labels"]:
                continue
            if "--match" in extra and extra[extra.index("--match") + 2].lower() not in p["body"].lower():
                continue
            rows.append({"number": n, "repository": {"nameWithOwner": repo}, "title": p["title"],
                         "url": self._pr_url(repo, n), "body": p["body"],
                         "labels": [{"name": lb} for lb in p["labels"]], "state": state})
        return rows

    def _api(self, method, path, payload):
        m = re.fullmatch(r"repos/([^/]+/[^/]+)/pulls/(\d+)", path)
        if m:
            p = self.prs[(m.group(1), int(m.group(2)))]
            return {"number": p["number"], "html_url": self._pr_url(p["repo"], p["number"]),
                    "title": p["title"], "body": p["body"], "head": {"sha": p["head"]},
                    "state": "open" if p["state"] == "open" else "closed",
                    "merged_at": "2026-12-06T00:00:00Z" if p["state"] == "merged" else None,
                    "labels": [{"name": lb} for lb in p["labels"]]}
        m = re.fullmatch(r"repos/([^/]+/[^/]+)/issues/(\d+)/comments", path)
        if m:
            repo, n = m.group(1), int(m.group(2))
            if method == "POST":
                cid = self.comment(repo, n, payload["body"], self.viewer)
                return self._comment_json(self.comments[cid])
            return [[self._comment_json(c) for c in self.comments.values()
                     if c["repo"] == repo and c["number"] == n]]
        m = re.fullmatch(r"repos/([^/]+/[^/]+)/issues/comments/(\d+)", path)
        if m:
            c = self.comments[int(m.group(2))]
            if method == "PATCH":
                if self.fail_patch:
                    raise sq.GhError("HTTP 502: Bad Gateway")
                c["body"] = payload["body"]
            return self._comment_json(c)
        m = re.fullmatch(r"repos/([^/]+/[^/]+)/issues/(\d+)/labels/(.+)", path)
        if m and method == "DELETE":
            labels = self.prs[(m.group(1), int(m.group(2)))]["labels"]
            if m.group(3) not in labels:
                raise sq.GhError("HTTP 404: Label does not exist")
            labels.remove(m.group(3))
            return []
        raise AssertionError(f"unexpected gh call: {method} {path}")

    def gate_json(self, repo, n, review_findings=True):
        """The PR as the merge gate reads it (`gh pr view --json ...`)."""
        p = self.prs[(repo, n)]
        comments = [{"body": c["body"], "viewerDidAuthor": c["user"] == self.viewer}
                    for c in self.comments.values() if c["repo"] == repo and c["number"] == n]
        if review_findings:
            comments.insert(0, {"body": "<!-- review-findings: blocking=0 non_blocking=0 -->",
                                "viewerDidAuthor": True})
        return {"number": n, "url": self._pr_url(repo, n), "state": p["state"].upper(), "body": p["body"],
                "headRefOid": p["head"], "labels": [{"name": lb} for lb in p["labels"]],
                "comments": comments, "commits": []}


def run_gate(pr_json):
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "pr.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(pr_json, f)
        env = dict(os.environ, MERGE_GATE_TEST_JSON=path)
        payload = json.dumps({"tool_name": "Bash", "cwd": d,
                              "tool_input": {"command": f"gh pr merge {pr_json['url']} --squash"}})
        return subprocess.run([sys.executable, HOOK], input=payload, capture_output=True, text=True,
                              encoding="utf-8", env=env, timeout=60)


def world():
    """Ten PRs: the ones the queue must list, and the ones it must leave out."""
    g = FakeGh()
    g.add_pr("brownm09/dev-env", 1, YES)                                   # ready
    g.comment("brownm09/dev-env", 1, readout(HEAD))
    g.add_pr("brownm09/dev-env", 2, NO)                                    # not required: out
    g.add_pr("merickvaughn/lifting-logbook", 3, YES, state="merged", labels=[gate.PENDING_LABEL])
    g.comment("merickvaughn/lifting-logbook", 3, readout(HEAD))            # merged, flagged: in
    g.add_pr("brownm09/dev-env", 4, YES)                                   # already approved: out
    g.comment("brownm09/dev-env", 4, readout(HEAD, ticked=True))
    g.add_pr("someone-else/repo", 5, YES)                                  # out of scope: out
    g.comment("someone-else/repo", 5, readout(HEAD))
    g.add_pr("brownm09/career-playbook", 6, YES, state="closed", labels=[gate.PENDING_LABEL])  # closed: out
    g.add_pr("brownm09/dev-env", 7, YES, state="merged", labels=[gate.PENDING_LABEL])
    g.comment("brownm09/dev-env", 7, readout(HEAD, ticked=True))           # approved, label left: in
    g.add_pr("brownm09/dev-env", 8, YES)                                   # no readout: in
    g.add_pr("brownm09/dev-env", 9, YES)                                   # readout for old commit: in
    g.comment("brownm09/dev-env", 9, readout(OLD))
    g.add_pr("brownm09/dev-env", 10, YES)                                  # stranger ticked: in
    g.comment("brownm09/dev-env", 10, readout(HEAD, ticked=True), author=STRANGER)
    g.add_pr("brownm09/dev-env", 11, YES, state="closed")                  # closed, no label: out
    return g


def build(g):
    return sq.build_queue(g, ["brownm09"], ["merickvaughn/lifting-logbook"])


def by_name(items):
    return {f"{it['repo']}#{it['number']}": it for it in items}


class BuildQueue(unittest.TestCase):
    def test_lists_exactly_the_waiting_prs_across_scopes(self):
        _, items = build(world())
        self.assertEqual(sorted(by_name(items)), sorted([
            "brownm09/dev-env#1", "merickvaughn/lifting-logbook#3", "brownm09/dev-env#7",
            "brownm09/dev-env#8", "brownm09/dev-env#9", "brownm09/dev-env#10"]))

    def test_status_of_each(self):
        got = {k: v["status"] for k, v in by_name(build(world())[1]).items()}
        self.assertEqual(got["brownm09/dev-env#1"], "ready")
        self.assertEqual(got["merickvaughn/lifting-logbook#3"], "ready")
        self.assertEqual(got["brownm09/dev-env#7"], "approved")
        self.assertEqual(got["brownm09/dev-env#8"], "no-readout")
        self.assertEqual(got["brownm09/dev-env#9"], "no-readout")
        # A stranger's ticked readout is neither an approval nor the user's readout.
        self.assertEqual(got["brownm09/dev-env#10"], "no-readout")

    def test_approval_carried_forward_is_not_waiting(self):
        # dev-env#1494: /signoff carried the approval of OLD forward to the head commit.
        g = FakeGh()
        carried = f"Carried forward.\n\n<!-- design-signoff-carried: sha={HEAD} from={OLD} -->"
        g.add_pr("brownm09/dev-env", 12, YES)
        g.comment("brownm09/dev-env", 12, readout(OLD, ticked=True))
        g.comment("brownm09/dev-env", 12, carried)
        g.add_pr("brownm09/dev-env", 13, YES)                  # the carried approval was never ticked
        g.comment("brownm09/dev-env", 13, readout(OLD))
        g.comment("brownm09/dev-env", 13, carried)
        items = by_name(build(g)[1])
        self.assertEqual(sorted(items), ["brownm09/dev-env#13"])
        self.assertFalse(items["brownm09/dev-env#13"]["allow"])
        twelve = sq.classify(sq.load(g, ME, "brownm09/dev-env", 12))
        self.assertEqual((twelve["status"], twelve["allow"]), ("approved", True))

    def test_status_agrees_with_the_gate(self):
        for it in build(world())[1]:
            if it["state"] == "open":
                self.assertFalse(it["allow"], it["repo"] + str(it["number"]))

    def test_unreadable_pr_is_listed_as_an_error(self):
        g = world()
        real = g._api

        def flaky(method, path, payload):
            if path == "repos/brownm09/dev-env/pulls/8":
                raise sq.GhError("HTTP 502")
            return real(method, path, payload)
        g._api = flaky
        it = by_name(build(g)[1])["brownm09/dev-env#8"]
        self.assertEqual((it["status"], it["error"]), ("error", "HTTP 502"))

    def test_searches_ask_github_only_for_what_can_wait(self):
        g = world()
        build(g)
        wanted = [["--state", "open", "--match", "body", "Required: yes"],
                  ["--label", gate.PENDING_LABEL, "--state", "open"],
                  ["--label", gate.PENDING_LABEL, "--merged"]]
        got = [a[4:a.index("--limit")] for a in g.searches]
        self.assertEqual(got, wanted * 2)  # each, in both scopes
        urls = {r["url"] for r in sq.search(g, ["brownm09"], ["merickvaughn/lifting-logbook"])}
        for n in (6, 11):  # closed and unmerged, with and without the label: never read
            self.assertNotIn(f"https://github.com/brownm09/{'career-playbook' if n == 6 else 'dev-env'}/pull/{n}", urls)

    def test_search_cap_is_reported(self):
        logged = []
        with mock.patch.object(sq, "SEARCH_LIMIT", 1):
            sq.build_queue(world(), ["brownm09"], [], logged.append)
        self.assertTrue(any("cap" in m for m in logged), logged)

    def test_unknown_viewer_stops(self):
        g = world()
        g.viewer = ""
        with self.assertRaises(sq.GhError):
            build(g)


class Approve(unittest.TestCase):
    def setUp(self):
        self.g = world()
        self.viewer, items = build(self.g)
        self.items = by_name(items)

    def test_gate_blocks_before_and_accepts_after(self):
        before = run_gate(self.g.gate_json("brownm09/dev-env", 1))
        self.assertEqual(before.returncode, 2, before.stderr)
        fresh, notes = sq.approve(self.g, self.viewer, self.items["brownm09/dev-env#1"])
        self.assertEqual(fresh["status"], "approved")
        self.assertIn("ticked Approve merge in the readout", notes)
        after = run_gate(self.g.gate_json("brownm09/dev-env", 1))
        self.assertEqual(after.returncode, 0, after.stderr)
        self.assertEqual(gate.decide(self.g.gate_json("brownm09/dev-env", 1)), (True, "signed off"))

    def test_only_the_box_line_changes(self):
        cid = self.items["brownm09/dev-env#1"]["readout"]["id"]
        before = self.g.comments[cid]["body"]
        sq.approve(self.g, self.viewer, self.items["brownm09/dev-env#1"])
        after = self.g.comments[cid]["body"]
        self.assertEqual(after, before.replace("- [ ] **Approve merge**", "- [x] **Approve merge**", 1))

    def test_quoted_example_is_not_the_box_ticked(self):
        g = FakeGh()
        g.add_pr("brownm09/dev-env", 1, YES)
        cid = g.comment("brownm09/dev-env", 1, readout(HEAD, quoted_example=True))
        viewer, items = build(g)
        sq.approve(g, viewer, items[0])
        body = g.comments[cid]["body"]
        self.assertIn(f"{FENCE}\n- [ ] **Approve merge**", body)  # the fenced example is untouched
        self.assertEqual(gate.decide(g.gate_json("brownm09/dev-env", 1)), (True, "signed off"))

    def test_merged_flagged_pr_loses_the_label(self):
        fresh, notes = sq.approve(self.g, self.viewer, self.items["merickvaughn/lifting-logbook#3"])
        self.assertNotIn(gate.PENDING_LABEL, fresh["labels"])
        self.assertIn(f"removed the {gate.PENDING_LABEL} label", notes)
        self.assertIn(("DELETE", f"repos/merickvaughn/lifting-logbook/issues/3/labels/{gate.PENDING_LABEL}", None),
                      self.g.writes)

    def test_approved_with_label_left_only_removes_the_label(self):
        sq.approve(self.g, self.viewer, self.items["brownm09/dev-env#7"])
        self.assertEqual([w[0] for w in self.g.writes], ["DELETE"])

    def test_tick_made_on_github_meanwhile_is_kept(self):
        item = self.items["brownm09/dev-env#1"]
        cid = item["readout"]["id"]
        self.g.comments[cid]["body"] = readout(HEAD, ticked=True)
        _, notes = sq.approve(self.g, self.viewer, item)
        self.assertEqual(self.g.writes, [])
        self.assertIn("the box was already ticked on GitHub", notes)

    def test_tick_on_github_meanwhile_still_removes_the_label(self):
        item = self.items["merickvaughn/lifting-logbook#3"]
        self.g.comments[item["readout"]["id"]]["body"] = readout(HEAD, ticked=True)
        fresh, notes = sq.approve(self.g, self.viewer, item)
        self.assertEqual([w[0] for w in self.g.writes], ["DELETE"])  # the comment is left alone
        self.assertEqual(notes, ["the box was already ticked on GitHub", f"removed the {gate.PENDING_LABEL} label"])
        self.assertEqual(fresh["status"], "approved")

    def test_older_readout_ticked_newer_not_clears_the_label(self):
        g = FakeGh()
        g.add_pr("brownm09/dev-env", 23, YES, state="merged", labels=[gate.PENDING_LABEL])
        older = g.comment("brownm09/dev-env", 23, readout(HEAD, ticked=True))  # ticked from the notification
        g.comment("brownm09/dev-env", 23, readout(HEAD))                       # a later /signoff, held
        viewer, (item,) = build(g)
        self.assertEqual((item["status"], item["readout"]["id"]), ("approved", older))
        q = sq.Queue(g, viewer, [item], token="t")
        self.assertTrue(q.act(0, "approve", ""), q.flash)
        self.assertEqual([w[0] for w in g.writes], ["DELETE"])
        self.assertEqual(gate.decide(g.gate_json("brownm09/dev-env", 23)), (True, "signed off"))

    def test_tick_on_github_meanwhile_leaves_a_quoted_example_alone(self):
        g = FakeGh()
        g.add_pr("brownm09/dev-env", 20, YES)
        cid = g.comment("brownm09/dev-env", 20, readout(HEAD, quoted_example=True))
        viewer, (item,) = build(g)
        g.comments[cid]["body"] = readout(HEAD, ticked=True, quoted_example=True)
        _, notes = sq.approve(g, viewer, item)
        self.assertEqual(g.writes, [])
        self.assertIn("the box was already ticked on GitHub", notes)
        self.assertIsNone(sq.tick(g.comments[cid]["body"], HEAD))

    def test_label_removed_meanwhile_is_not_deleted_again(self):
        self.g.prs[("merickvaughn/lifting-logbook", 3)]["labels"].clear()
        fresh, notes = sq.approve(self.g, self.viewer, self.items["merickvaughn/lifting-logbook#3"])
        self.assertEqual(fresh["status"], "approved")
        self.assertEqual([w[0] for w in self.g.writes], ["PATCH"])
        self.assertNotIn(f"removed the {gate.PENDING_LABEL} label", notes)

    def test_new_head_commit_refuses_and_writes_nothing(self):
        self.g.prs[("brownm09/dev-env", 1)]["head"] = OLD
        with self.assertRaises(sq.ActionError) as cm:
            sq.approve(self.g, self.viewer, self.items["brownm09/dev-env#1"])
        self.assertIn("new commit", str(cm.exception))
        self.assertEqual(self.g.writes, [])

    def test_unticked_on_github_meanwhile_keeps_the_label(self):
        cid = self.items["brownm09/dev-env#7"]["readout"]["id"]
        self.g.comments[cid]["body"] = readout(HEAD)
        with self.assertRaises(sq.ActionError) as cm:
            sq.approve(self.g, self.viewer, self.items["brownm09/dev-env#7"])
        self.assertIn("unticked on GitHub", str(cm.exception))
        self.assertEqual(self.g.writes, [])
        self.assertIn(gate.PENDING_LABEL, self.g.prs[("brownm09/dev-env", 7)]["labels"])

    def test_readout_edited_after_it_was_shown_is_not_approved(self):
        item = self.items["brownm09/dev-env#1"]
        cid = item["readout"]["id"]
        self.g.comments[cid]["body"] = readout(HEAD) + "\nA design decision added later.\n"
        with self.assertRaises(sq.ActionError) as cm:
            sq.approve(self.g, self.viewer, item)
        self.assertIn("changed on GitHub after this page showed it", str(cm.exception))
        self.assertEqual(self.g.writes, [])
        # Once the page shows the edited readout, Approve ticks it.
        fresh = sq.load(self.g, self.viewer, "brownm09/dev-env", 1)
        self.assertEqual(sq.approve(self.g, self.viewer, fresh)[0]["status"], "approved")

    def test_crlf_readout_is_ticked_and_keeps_its_line_endings(self):
        g = FakeGh()
        g.add_pr("brownm09/dev-env", 22, YES)
        cid = g.comment("brownm09/dev-env", 22, readout(HEAD).replace("\n", "\r\n"))
        viewer, (item,) = build(g)
        self.assertEqual(item["status"], "ready")
        sq.approve(g, viewer, item)
        body = g.comments[cid]["body"]
        self.assertIn(f"- [x] **Approve merge** for `{HEAD[:7]}`\r\n", body)
        self.assertEqual(body.count("\r\n"), body.count("\n"))
        self.assertEqual(run_gate(g.gate_json("brownm09/dev-env", 22)).returncode, 0)

    def test_no_readout_refuses_and_writes_nothing(self):
        for name in ("brownm09/dev-env#8", "brownm09/dev-env#9", "brownm09/dev-env#10"):
            with self.assertRaises(sq.ActionError):
                sq.approve(self.g, self.viewer, self.items[name])
        self.assertEqual(self.g.writes, [])

    def test_failed_write_is_reported(self):
        self.g.fail_patch = True
        with self.assertRaises(sq.GhError):
            sq.approve(self.g, self.viewer, self.items["brownm09/dev-env#1"])


class RequestChangesAndHold(unittest.TestCase):
    def setUp(self):
        self.g = world()
        self.viewer, items = build(self.g)
        self.items = by_name(items)

    def test_posts_the_users_words(self):
        sq.request_changes(self.g, self.items["brownm09/dev-env#1"], "Rename the button, it's unclear.")
        (method, path, payload), = self.g.writes
        self.assertEqual((method, path), ("POST", "repos/brownm09/dev-env/issues/1/comments"))
        self.assertIn("Rename the button, it's unclear.", payload["body"])
        self.assertIn(f"`{HEAD[:7]}`", payload["body"])

    def test_merged_pr_reply_names_the_follow_up(self):
        sq.request_changes(self.g, self.items["merickvaughn/lifting-logbook#3"], "Revisit the copy.")
        self.assertIn("follow-up issue", self.g.writes[0][2]["body"])

    def test_empty_or_huge_text_refused(self):
        for text in ("", "   ", "x" * (sq.MAX_TEXT + 1)):
            with self.assertRaises(sq.ActionError):
                sq.request_changes(self.g, self.items["brownm09/dev-env#1"], text)
        self.assertEqual(self.g.writes, [])

    def test_unexpected_failure_is_shown_and_the_pr_reread(self):
        q = sq.Queue(self.g, self.viewer, [self.items["brownm09/dev-env#1"]], token="t")
        self.g.prs[("brownm09/dev-env", 1)]["head"] = OLD  # a push since the queue was built
        with mock.patch.object(sq, "approve", side_effect=KeyError("head")):
            self.assertFalse(q.act(0, "approve", ""))
        self.assertEqual(q.flash[0], 0)
        self.assertTrue(q.flash[2])
        self.assertIn("head", q.flash[1])
        self.assertEqual(q.items[0]["head"], OLD)  # a retry starts from GitHub as it is now

    def test_hold_writes_nothing(self):
        q = sq.Queue(self.g, self.viewer, [self.items["brownm09/dev-env#1"]], token="t")
        self.assertTrue(q.act(0, "hold", ""))
        self.assertEqual(self.g.writes, [])
        self.assertEqual(q.done[0][0], "Held")


class Page(unittest.TestCase):
    """The real server on 127.0.0.1, driven like a browser would."""

    def setUp(self):
        self.g = FakeGh()
        for n, title in ((11, "Queue page"), (12, "Gate wording"), (13, "Logbook chart")):
            self.g.add_pr("brownm09/dev-env", n, YES, title=title)
            self.g.comment("brownm09/dev-env", n, readout(HEAD) + f"\nReadout text for PR {n}.\n")
        viewer, items = build(self.g)
        self.q = sq.Queue(self.g, viewer, items, token="s3cret")
        self.server, self.url = sq.start_server(self.q)
        self.host = urlsplit(self.url).netloc
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, form=None, headers=None):
        conn = http.client.HTTPConnection(self.host, timeout=10)
        hdrs = {"Host": self.host}
        body = None
        if form is not None:
            body = urlencode(form)
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
            hdrs["Origin"] = f"http://{self.host}"
        hdrs.update(headers or {})
        conn.request(method, path, body=body, headers=hdrs)
        r = conn.getresponse()
        data = r.read().decode("utf-8")
        conn.close()
        return r, data

    def test_walkthrough_three_prs_one_screen_and_one_action_each(self):
        screens, actions = [], [("approve", ""), ("hold", ""), ("changes", "Use plainer words.")]
        for action, text in actions:
            r, page = self.request("GET", "/s3cret/")
            self.assertEqual(r.status, 200)
            shown = re.findall(r"Readout text for PR (\d+)", page)
            self.assertEqual(len(shown), 1, "one PR's readout per screen")
            screens.append(int(shown[0]))
            item = screens[-1] - 11
            r, _ = self.request("POST", f"/s3cret/item/{item}", {"action": action, "text": text})
            self.assertEqual((r.status, r.getheader("Location")), (303, "/s3cret/"))
        self.assertEqual(screens, [11, 12, 13])
        r, page = self.request("GET", "/s3cret/")
        self.assertIn("Sign-off queue: done", page)
        # Hold writes nothing, so it isn't counted with the decisions (dev-env#1479).
        self.assertIn("Of 3: 2 decided, 1 held. Nothing was written for it, and it stays", page)
        self.assertNotIn("answered", page)
        self.assertEqual(gate.decide(self.g.gate_json("brownm09/dev-env", 11)), (True, "signed off"))
        self.assertFalse(gate.decide(self.g.gate_json("brownm09/dev-env", 12))[0])
        self.assertEqual([(m, p) for m, p, _ in self.g.writes],
                         [("PATCH", f"repos/brownm09/dev-env/issues/comments/{self.q.items[0]['readout']['id']}"),
                          ("POST", "repos/brownm09/dev-env/issues/13/comments")])

    # dev-env#1501: an answer moves on, so the page says so first, and every answered PR can be reopened.

    def test_before_the_first_answer_the_page_says_it_moves_on(self):
        _, page = self.request("GET", "/s3cret/")
        self.assertIn("After you answer, the next PR opens. To come back to this one, pick it in the list "
                      "at the top.", page)

    def test_held_pr_is_reopened_and_answered(self):
        self.request("POST", "/s3cret/item/0", {"action": "hold"})
        _, page = self.request("GET", "/s3cret/")
        self.assertIn("Readout text for PR 12", page)
        self.assertIn('<a href="/s3cret/item/0">1. dev-env#11 (Held)</a>', page)
        _, page = self.request("GET", "/s3cret/item/0")
        self.assertIn("You held this PR earlier in this run, so nothing was written for it.", page)
        self.assertEqual(len(re.findall(r'value="approve"', page)), 1)
        shown = re.search(r'name="shown" value="([0-9a-f]{64})"', page).group(1)
        r, _ = self.request("POST", "/s3cret/item/0", {"action": "approve", "shown": shown})
        self.assertEqual((r.status, r.getheader("Location")), (303, "/s3cret/"))
        self.assertEqual(self.q.done[0][0], "Approved")
        self.assertEqual(gate.decide(self.g.gate_json("brownm09/dev-env", 11)), (True, "signed off"))
        _, page = self.request("GET", "/s3cret/")
        self.assertIn("Readout text for PR 12", page)  # on to the first PR not yet answered

    def test_skipped_pr_reopened_says_it_waits_for_a_readout(self):
        self.q.items[2].update(status="no-readout", readout=None)
        self.request("POST", "/s3cret/item/2", {"action": "hold"})
        self.assertEqual(self.q.done[2][0], "Skipped")
        _, page = self.request("GET", "/s3cret/item/2")
        self.assertIn("You skipped this PR earlier in this run, so nothing was written for it. It can be "
                      "answered once its readout is posted.", page)
        self.assertNotIn("Answer it now", page)  # only Skip is offered without a readout

    def test_approved_or_changes_requested_pr_reopens_to_what_was_written(self):
        self.request("POST", "/s3cret/item/0", {"action": "approve"})
        self.request("POST", "/s3cret/item/1", {"action": "changes", "text": "Use plainer words."})
        writes = list(self.g.writes)
        _, page = self.request("GET", "/s3cret/item/0")
        self.assertIn("Approved (ticked Approve merge in the readout).", page)
        self.assertIn(f'href="{self.q.items[0]["readout"]["url"]}" target="_blank" rel="noreferrer noopener">'
                      'your approved readout on GitHub</a>', page)
        self.assertIn("The readout you approved, as posted on GitHub:", page)
        self.assertIn("Readout text for PR 11", page)
        self.assertIn("To change your answer, edit or reply on GitHub.", page)
        self.assertNotIn("<form", page)  # nothing more is written from here
        _, page = self.request("GET", "/s3cret/item/1")
        self.assertIn("Changes requested (posted your words as a reply).", page)
        self.assertIn("What you posted:</p><pre>Use plainer words.</pre>", page)
        self.assertIn(">your reply on GitHub</a>", page)
        self.assertNotIn("<form", page)
        # A stale form posted again writes nothing more.
        r, _ = self.request("POST", "/s3cret/item/0", {"action": "approve"})
        self.assertEqual(r.getheader("Location"), "/s3cret/")
        self.assertEqual(self.g.writes, writes)

    def test_wrong_secret_is_not_found(self):
        self.assertEqual(self.request("GET", "/guess/")[0].status, 404)
        self.assertEqual(self.request("POST", "/guess/item/0", {"action": "approve"})[0].status, 404)
        self.assertEqual(self.g.writes, [])

    def test_other_host_refused(self):  # DNS rebinding
        self.assertEqual(self.request("GET", "/s3cret/", headers={"Host": "evil.example"})[0].status, 403)

    def test_cross_site_post_refused(self):
        for hdr in ({"Origin": "https://evil.example"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}):
            r, _ = self.request("POST", "/s3cret/item/0", {"action": "approve"}, headers=hdr)
            self.assertEqual(r.status, 403)
        self.assertEqual(self.g.writes, [])

    def test_security_headers(self):
        r, _ = self.request("GET", "/s3cret/")
        csp = r.getheader("Content-Security-Policy")
        self.assertIn("default-src 'none'", csp)
        self.assertNotIn("script-src", csp)
        # Not `no-referrer`: under it a browser sends `Origin: null` on the page's own form posts,
        # which the Origin check refuses (found in the browser walkthrough, not by these tests).
        self.assertEqual(r.getheader("Referrer-Policy"), "same-origin")

    def test_page_runs_no_script_and_links_carry_no_referrer(self):
        _, page = self.request("GET", "/s3cret/")
        self.assertNotIn("<script", page.lower())
        for tag in re.findall(r'<a [^>]*target="_blank"[^>]*>', page):
            self.assertIn('rel="noreferrer noopener"', tag)

    def test_failed_action_stays_on_the_pr_with_the_error(self):
        self.g.fail_patch = True
        r, _ = self.request("POST", "/s3cret/item/0", {"action": "approve"})
        self.assertEqual(r.getheader("Location"), "/s3cret/item/0")
        _, page = self.request("GET", "/s3cret/item/0")
        self.assertIn("HTTP 502: Bad Gateway", page)
        self.assertIn('role="alert"', page)

    def test_request_changes_is_open_beside_approve(self):
        _, page = self.request("GET", "/s3cret/")
        self.assertNotIn("<details", page)
        self.assertIn(f'<textarea id="text" name="text" maxlength="{sq.MAX_TEXT}" accesskey="r"', page)
        self.assertIn('value="changes">Post request</button>', page)

    def test_approve_checks_the_readout_this_tab_showed(self):
        _, page = self.request("GET", "/s3cret/item/0")
        shown = re.search(r'name="shown" value="([0-9a-f]{64})"', page).group(1)
        cid = self.q.items[0]["readout"]["id"]
        self.g.comments[cid]["body"] += "\nA design decision added later.\n"
        # Another tab's failed action makes the queue re-read the edited readout...
        self.q.items[0] = sq.load(self.g, self.q.viewer, "brownm09/dev-env", 11)
        # ...but this tab still shows the old one, so its Approve writes nothing.
        r, _ = self.request("POST", "/s3cret/item/0", {"action": "approve", "shown": shown})
        self.assertEqual(r.getheader("Location"), "/s3cret/item/0")
        self.assertEqual(self.g.writes, [])
        _, page = self.request("GET", "/s3cret/item/0")
        self.assertIn("changed on GitHub after this page showed it", page)
        self.assertIn("A design decision added later.", page)

    def test_state_line_follows_the_gate(self):
        _, page = self.request("GET", "/s3cret/")
        self.assertIn("the merge is blocked until you approve", page)
        hidden = "Summary.\n\n<!--\n## Design sign-off\n\nRequired: yes\n-->\n"
        cases = [  # (body, comments, gate's verdict, words the page must use)
            (YES, [readout(HEAD), f"<!-- design-signoff: sha={HEAD} outcome=pending -->"],
             (True, gate.PENDING_REASON), "the merge gate allows it on a pending sign-off"),
            (YES, [readout(HEAD, ticked=True)], (True, "signed off"), "signed off; the merge gate allows it"),
            (NO, [], (True, "sign-off not required"), "the merge gate allows it: sign-off not required"),
            (hidden, [], (False, gate.HIDDEN_YES_REASON), "Edit the PR body"),
        ]
        for n, (body, comments, verdict, words) in enumerate(cases, 30):
            g = FakeGh()
            g.add_pr("brownm09/dev-env", n, body, labels=[gate.PENDING_LABEL])
            for c in comments:
                g.comment("brownm09/dev-env", n, c)
            viewer, (item,) = build(g)
            self.assertEqual((item["allow"], item["gate"]), verdict)
            html_ = sq.render_item(sq.Queue(g, viewer, [item], token="t"), 0)
            self.assertIn(words, html_)
            if verdict[0]:
                self.assertNotIn("blocked until you approve", html_)
            if verdict[1] == gate.HIDDEN_YES_REASON:
                self.assertNotIn("/signoff", html_)

    def test_page_waits_for_an_action_in_progress(self):
        conn = http.client.HTTPConnection(self.host, timeout=1)
        self.addCleanup(conn.close)
        with self.q.lock:  # as Queue.act holds it while it writes to GitHub
            with self.assertRaises(OSError):  # the page isn't drawn from half-changed state
                conn.request("GET", "/s3cret/", headers={"Host": self.host})
                conn.getresponse()
        self.assertEqual(self.request("GET", "/s3cret/")[0].status, 200)

    # The five problems a fresh-agent task test found on this page (dev-env#1479).

    def rendered(self, state="open", labels=(), ticked=False):
        """One PR whose readout carries GitHub's rendering of the /signoff template, drawn by the page."""
        g = FakeGh()
        g.add_pr("brownm09/dev-env", 40, YES, state=state, labels=labels)
        html_ = DEMO_HTML.format(title="t", sha7=HEAD[:7])
        g.comment("brownm09/dev-env", 40, readout(HEAD, ticked=ticked),
                  rendered=html_.replace("disabled>", "checked disabled>") if ticked else html_)
        viewer, (item,) = build(g)
        return item, sq.render_item(sq.Queue(g, viewer, [item], token="t"), 0)

    def test_done_screen_counts_holds_apart_from_decisions(self):
        q = sq.Queue(self.g, self.q.viewer, self.q.items, token="t")
        q.done = {0: ("Approved", [], ""), 1: ("Held", [], ""), 2: ("Skipped", [], "")}
        page = sq.render_summary(q)
        self.assertIn("Of 3: 1 decided, 1 held, 1 skipped. Nothing was written for them, and they stay", page)
        q.done = {0: ("Approved", [], ""), 1: ("Changes requested", [], ""), 2: ("Approved", [], "")}
        page = sq.render_summary(q)
        self.assertIn("<p>Of 3: 3 decided.</p>", page)
        self.assertNotIn("held", page.split("<table")[0])
        # The one control left says it discards nothing (a hesitation in the task test).
        self.assertRegex(page, r'aria-describedby="what-quit"[^>]*>Stop the queue</button><span class="what" '
                               r'id="what-quit">What your answers wrote is already on GitHub')

    def test_done_screen_links_only_what_was_written(self):
        # A Hold, a Skip or no answer wrote nothing: its Written cell says so, with no link (dev-env#1505).
        q = sq.Queue(self.g, self.q.viewer, self.q.items, token="t")
        q.done = {0: ("Approved", ["ticked Approve merge in the readout"], "https://github.com/r/1#c"),
                  1: ("Held", ["nothing written"], self.q.items[1]["url"])}
        rows = re.findall(r"<tr><td>\d.*?</tr>", sq.render_summary(q))
        self.assertIn('href="https://github.com/r/1#c"', rows[0])
        for row in rows[1:]:  # held, and not decided
            self.assertTrue(row.endswith("<td>Nothing written</td></tr>"), row)
            self.assertNotIn("nothing written</a>", row)

    def test_stopped_page_says_how_to_run_the_queue_again(self):
        r, page = self.request("POST", "/s3cret/quit", {"action": "quit"})
        self.assertEqual(r.status, 200)
        self.assertIn("The sign-off queue has stopped.", page)
        self.assertIn("run the queue again from a terminal: <code>py -3 ~/.claude/scripts/signoff-queue.py</code>",
                      page)
        self.assertIn("py -3 ~/.claude/scripts/signoff-queue.py ", sq.__doc__)  # the command the docstring documents
        # The done page says it before the user stops the queue, beside Stop the queue.
        q = sq.Queue(self.g, self.q.viewer, self.q.items, token="t")
        self.assertRegex(sq.render_summary(q), r'id="what-quit">[^<]*run the queue again from a terminal: '
                                               r'<code>py -3 ~/.claude/scripts/signoff-queue.py</code>')

    def test_merged_pr_request_changes_says_it_cannot_stop_the_merge(self):
        _, page = self.rendered(state="merged", labels=[gate.PENDING_LABEL])
        self.assertIn('id="what-changes">Posts your words as a reply on the PR. The PR has already merged, so '
                      "this can&#x27;t stop or undo the merge: the reply asks for a follow-up issue.</span>", page)
        _, page = self.rendered()
        self.assertNotIn("can&#x27;t stop", page)

    def test_one_approve_control_the_readouts_own_box_is_not_drawn(self):
        for ticked in (False, True):
            item, page = self.rendered(labels=[gate.PENDING_LABEL] if ticked else [], ticked=ticked)
            self.assertIn('class="task-list-item-checkbox"', item["readout"]["html"])  # GitHub draws one
            self.assertNotIn("<input type=\"checkbox\"", page)
            self.assertIsNone(re.search(r"<input\b[^>]*checkbox", page, re.IGNORECASE))
            self.assertEqual(len(re.findall(r'value="approve"', page)), 1)
            self.assertIn("Below is the readout as posted on GitHub. Its Approve merge checkbox is left out here: "
                          + ("it is already ticked." if ticked else "the Approve button above ticks it."), page)

    def test_only_the_approve_box_is_left_out(self):
        # A checklist the readout copies from the PR body keeps its boxes and their state.
        later = '<ul><li><input type="checkbox" class="task-list-item-checkbox" checked disabled> Docs</li></ul>'
        html_ = sq.readout_html({"html": DEMO_HTML.format(title="t", sha7=HEAD[:7]) + later, "body": ""})
        self.assertEqual(len(re.findall(r"<input\b[^>]*checkbox", html_)), 1)
        self.assertIn("checked disabled> Docs", html_)
        # The box's whole line goes, not just the box: no bare "Approve merge for <sha>" (dev-env#1505).
        self.assertNotIn("Approve merge</strong>", html_)
        self.assertNotIn(f"for <code>{HEAD[:7]}</code></li>", html_)
        self.assertIn("<li><input", html_)  # the later list item is whole
        self.assertNotIn('<ul class="contains-task-list">', html_)  # and the emptied list is gone with it
        self.assertEqual(sq.readout_html({"html": "<ul><li><input type=checkbox> A</li><li>B</li></ul>"}),
                         "<ul><li>B</li></ul>")  # a list with items left keeps them
        # A box not drawn inside a list item loses just the box.
        self.assertEqual(sq.readout_html({"html": '<p><input type="checkbox"> x</p>'}), "<p> x</p>")
        # With no rendering from GitHub, the raw text loses the box line, as the caption says.
        raw = sq.readout_html({"html": "", "body": readout(HEAD)})
        self.assertTrue(raw.startswith("<pre>"))
        self.assertNotIn("**Approve merge**", raw)
        self.assertIn("Sign-off readout for", raw)

    def test_readout_directions_for_github_are_reworded(self):
        _, page = self.rendered()
        self.assertNotIn("reply below", page)
        self.assertNotIn("Tick the box to approve on GitHub", page)
        self.assertIn("To request changes, use the Request changes box above.", page)
        self.assertIn("On this page, answer with the controls above.", page)
        # The rewording matches only while /signoff writes these exact sentences.
        skill = os.path.join(SCRIPTS, "..", "skills", "signoff", "SKILL.md")
        with open(skill, encoding="utf-8") as f:
            template = f.read()
        current = list(sq.READOUT_REWORD)[:2]
        for sentence in current:
            self.assertIn(sentence, template)
            self.assertIn(sentence, DEMO_HTML)  # so the demo shows the rewording too
        # A readout posted before dev-env#1494 changed the template is reworded too.
        old = ("<p>Tick the box to approve on GitHub, or answer in the Claude session. "
               "Request changes: reply below.</p>")
        self.assertEqual(sq.readout_html({"html": old}),
                         "<p>On this page, answer with the controls above. "
                         "To request changes, use the Request changes box above.</p>")
        # The mod's pane rewords the same sentences, old and new (dev-env#1493).
        with open(os.path.join(SCRIPTS, "..", "mods", "signoff-queue", "hooks", "register.tsx"),
                  encoding="utf-8") as f:
            mod = f.read()
        for sentence in sq.READOUT_REWORD:
            self.assertTrue(f"'{sentence}'" in mod, f"register.tsx does not reword: {sentence}")

    def test_merged_pr_approve_says_it_records_the_sign_off_and_clears_the_label(self):
        _, page = self.rendered(state="merged", labels=[gate.PENDING_LABEL])
        self.assertIn('accesskey="a">Approve (already merged)</button>', page)
        self.assertIn("The PR has merged, so this records your sign-off: it ticks the Approve merge box "
                      f"in your readout on GitHub and removes the {gate.PENDING_LABEL} label.", page)
        _, page = self.rendered()  # an open PR keeps the button's name
        self.assertIn('accesskey="a">Approve merge</button>', page)
        self.assertNotIn("already merged", page)

    def test_what_each_button_writes_is_said_beside_it(self):
        _, page = self.rendered()
        for key, words in (("approve", "Ticks the Approve merge box in your readout on GitHub, the record "
                                       "the merge gate reads."),
                           ("hold", "Writes nothing: the PR stays in the queue for next time."),
                           ("changes", "Posts your words as a reply on the PR.")):
            # The button names its description, which follows it in the same group...
            self.assertRegex(page, rf'<button [^>]*aria-describedby="what-{key}"[^>]*>[^<]*</button>'
                                   rf'(</span>)?<span class="what" id="what-{key}">{re.escape(words)}</span>')
        # ...and the small help line is left with the keys alone.
        help_line = re.search(r'<p class="help">(.*?)</p>', page).group(1)
        self.assertNotIn("writes", help_line.lower())
        self.assertNotIn("ticks", help_line.lower())

    def test_approved_pr_says_only_the_label_is_left(self):
        _, page = self.rendered(state="merged", labels=[gate.PENDING_LABEL], ticked=True)
        self.assertIn(f'accesskey="a">Remove the {gate.PENDING_LABEL} label</button>', page)
        self.assertIn("Your readout&#x27;s box is already ticked on GitHub, so this removes the label", page)

    def test_accessible_controls(self):
        _, page = self.request("GET", "/s3cret/")
        self.assertIn('<html lang="en">', page)
        self.assertIn('accesskey="a">Approve merge</button>', page)
        self.assertIn('<label for="text">', page)
        self.assertIn('aria-label="Sign-off queue"', page)


class CommandLine(unittest.TestCase):
    def test_list_prints_numbered_queue(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = sq.main(["--list"], gh=world())
        self.assertEqual(code, 0)
        # The sign-off table: what is printed before the Switchyard section's blank line (dev-env#1656).
        lines = out.getvalue().split("\n\n")[0].splitlines()
        self.assertEqual(len(lines), 7)  # header and six waiting PRs
        self.assertIn("brownm09/dev-env#1", lines[1])

    def test_page_opens_in_the_browser_unless_told_not_to(self):
        for argv, opened in (([], True), (["--no-browser"], False)):
            out = io.StringIO()
            with mock.patch.object(sq.webbrowser, "open") as browser, \
                    mock.patch.object(sq.ThreadingHTTPServer, "serve_forever", lambda self: None), \
                    redirect_stdout(out):
                self.assertEqual(sq.main(argv, gh=world()), 0)
            url = re.search(r"Sign-off queue: (http://127\.0\.0\.1:\d+/[^/\s]+/)", out.getvalue()).group(1)
            self.assertEqual(browser.call_args_list, [mock.call(url)] if opened else [])

    def test_page_url_reaches_a_pipe_while_the_server_runs(self):
        # dev-env#1653: run as a background task, stdout is a pipe, which Python buffers in blocks,
        # so the URL line must be flushed before `serve_forever` blocks or the reader never sees it.
        child = ("import sys; sys.path.insert(0, sys.argv[1]); import test_signoff_queue as t; "
                 "t.sq.main(['--no-browser'], gh=t.world())")
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
        # The child imports this module, which makes EMPTY_RECORDS, and is killed before its
        # atexit runs: give it a temp folder this test removes (dev-env#1781).
        child_temp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, child_temp, True)
        env.update(TEMP=child_temp, TMP=child_temp, TMPDIR=child_temp)
        proc = subprocess.Popen([sys.executable, "-c", child, HERE], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=env)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.kill)
        found = []

        def read():
            for line in iter(proc.stdout.readline, b""):
                if b"Sign-off queue: http://127.0.0.1:" in line:
                    found.append(line)
                    return

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        reader.join(30)
        self.assertIsNone(proc.poll(), "the server should still be running")
        self.assertTrue(found, "the page URL never reached the pipe while the server ran")

    def test_empty_queue_says_so(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(sq.main([], gh=FakeGh()), 0)
        self.assertIn("Nothing awaits your sign-off.", out.getvalue())


def run_main(argv, g, stdin=b""):
    """sq.main as the mod runs it: returns (exit code, the JSON object it printed)."""
    out = io.StringIO()
    with redirect_stdout(out), \
            mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin), encoding="utf-8")):
        code = sq.main(argv, gh=g)
    return code, json.loads(out.getvalue())


class ModBackend(unittest.TestCase):
    """The modes the sign-off queue mod (claude/mods/signoff-queue/, dev-env#1477) calls."""

    def setUp(self):
        self.g = world()
        self.code, self.queue = run_main(["--json"], self.g)
        self.items = {f"{it['repo']}#{it['number']}": it for it in self.queue["items"]}

    def approve(self, ref, head=HEAD, shown=None):
        shown = shown or self.items[ref]["readout"]["digest"]
        return run_main(["--approve", ref, "--head", head, "--shown", shown], self.g)

    def test_json_lists_what_list_lists(self):
        out = io.StringIO()
        with redirect_stdout(out):
            sq.main(["--list"], gh=world())
        listed = re.findall(r"^\s+\d+\s+(\S+#\d+)", out.getvalue(), re.MULTILINE)
        self.assertEqual(self.code, 0)
        self.assertEqual(list(self.items), listed)
        self.assertEqual(len(listed), 6)

    def test_json_item_carries_what_the_mod_draws(self):
        it = self.items["merickvaughn/lifting-logbook#3"]
        body = self.g.comments[min(c for c in self.g.comments
                                   if self.g.comments[c]["number"] == 3)]["body"]
        self.assertEqual(it["readout"]["body"], body)
        self.assertEqual(it["readout"]["digest"], sq.digest(body))
        self.assertEqual((it["status"], it["head"], it["state"]), ("ready", HEAD, "merged"))
        self.assertEqual(it["stateLine"], f"Merged, not yet signed off by you (labelled {gate.PENDING_LABEL})")
        self.assertIsNone(self.items["brownm09/dev-env#8"]["readout"])
        self.assertEqual(self.items["brownm09/dev-env#1"]["stateLine"],
                         "Open: the merge is blocked until you approve")

    def test_merged_state_line_says_whether_the_sign_off_still_waits(self):
        merged = {"state": "merged", "labels": [gate.PENDING_LABEL], "status": "approved"}
        self.assertEqual(sq.state_line(merged), f"Merged, then signed off by you (labelled {gate.PENDING_LABEL})")
        self.assertEqual(sq.state_line({**merged, "labels": [], "status": "ready"}),
                         f"Merged, not yet signed off by you (no {gate.PENDING_LABEL} label)")

    def test_json_says_why_the_queue_could_not_be_built(self):
        g = world()
        g.viewer = ""
        code, out = run_main(["--json"], g)
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertIn("which account", out["error"])

    def test_approve_ticks_the_box_and_the_real_gate_accepts(self):
        self.assertEqual(run_gate(self.g.gate_json("brownm09/dev-env", 1)).returncode, 2)
        code, out = self.approve("brownm09/dev-env#1")
        self.assertEqual((code, out["ok"], out["decision"]), (0, True, "Approved"))
        self.assertIn("ticked Approve merge in the readout", out["notes"])
        self.assertEqual((out["item"]["status"], out["item"]["waiting"]), ("approved", False))
        self.assertTrue(self.items["brownm09/dev-env#1"]["waiting"])
        after = run_gate(self.g.gate_json("brownm09/dev-env", 1))
        self.assertEqual(after.returncode, 0, after.stderr)
        self.assertEqual(gate.decide(self.g.gate_json("brownm09/dev-env", 1)), (True, "signed off"))

    def test_approve_removes_the_pending_label(self):
        code, out = self.approve("merickvaughn/lifting-logbook#3")
        self.assertEqual(code, 0)
        self.assertNotIn(gate.PENDING_LABEL, self.g.prs[("merickvaughn/lifting-logbook", 3)]["labels"])

    def test_approve_writes_nothing_when_the_head_commit_moved(self):
        self.g.prs[("brownm09/dev-env", 1)]["head"] = OLD
        self.g.comment("brownm09/dev-env", 1, readout(OLD))  # even with a readout for the new head
        code, out = self.approve("brownm09/dev-env#1")
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertIn("new commit", out["error"])
        self.assertEqual(self.g.writes, [])
        self.assertIs(out["written"], False)  # the mod may say "Not written"
        self.assertEqual(out["item"]["head"], OLD)  # the mod redraws the PR as it is now

    def test_a_failure_after_a_write_does_not_say_nothing_was_written(self):
        real = self.g._api

        def label_fails(method, path, payload):
            if method == "DELETE":
                raise sq.GhError("HTTP 502")
            return real(method, path, payload)
        self.g._api = label_fails
        code, out = self.approve("merickvaughn/lifting-logbook#3")
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertIs(out["written"], True)
        self.assertEqual(out["item"]["status"], "approved")  # read again: the tick landed

    def test_approve_writes_nothing_when_the_readout_changed_after_it_was_shown(self):
        cid = next(c for c, v in self.g.comments.items() if v["number"] == 1 and v["repo"] == "brownm09/dev-env")
        self.g.comments[cid]["body"] = readout(HEAD).replace("No blocking findings.", "One blocking finding.")
        code, out = self.approve("brownm09/dev-env#1")
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertIn("changed on GitHub after this page showed it", out["error"])
        self.assertEqual(self.g.writes, [])
        self.assertEqual(out["item"]["readout"]["digest"], sq.digest(self.g.comments[cid]["body"]))

    def test_approve_writes_nothing_when_a_newer_readout_was_posted(self):
        self.g.comment("brownm09/dev-env", 1, readout(HEAD) + "\nRevised.\n")
        code, out = self.approve("brownm09/dev-env#1")
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertEqual(self.g.writes, [])

    def test_approve_refuses_bad_arguments_and_writes_nothing(self):
        for argv in (["--approve", "brownm09/dev-env#1", "--head", HEAD],               # no fingerprint
                     ["--approve", "brownm09/dev-env#1", "--head", HEAD[:7], "--shown", "0" * 64],
                     ["--approve", "brownm09/dev-env/../x#1", "--head", HEAD, "--shown", "0" * 64],
                     ["--approve", "brownm09/..#1", "--head", HEAD, "--shown", "0" * 64],
                     ["--approve", "brown.m09/dev-env#1", "--head", HEAD, "--shown", "0" * 64]):
            g = world()
            code, out = run_main(argv, g)
            self.assertEqual((code, out["ok"]), (1, False), argv)
            self.assertEqual(g.writes, [], argv)

    def test_pr_names_github_cannot_have_are_refused_before_any_read(self):
        for ref in ("brownm09/..#1", "brownm09/.#1", "brown.m09/dev-env#1", "../..#1"):
            self.assertIsNone(sq.PR_REF_RE.fullmatch(ref), ref)
        for ref in ("brownm09/dev-env#1", "merickvaughn/lifting-logbook#3", "brownm09/.github#2"):
            self.assertIsNotNone(sq.PR_REF_RE.fullmatch(ref), ref)

    def test_no_readout_offers_nothing_to_approve(self):
        code, out = run_main(["--approve", "brownm09/dev-env#8", "--head", HEAD, "--shown", "0" * 64], self.g)
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertIn("/signoff", out["error"])
        self.assertEqual(self.g.writes, [])

    def test_request_changes_posts_the_users_words_from_stdin(self):
        words = "Rename the button — and keep the émigré check.".encode("utf-8")
        code, out = run_main(["--request-changes", "brownm09/dev-env#1", "--head", HEAD], self.g, words)
        self.assertEqual((code, out["ok"], out["decision"]), (0, True, "Changes requested"))
        (method, path, payload), = self.g.writes
        self.assertEqual((method, path), ("POST", "repos/brownm09/dev-env/issues/1/comments"))
        self.assertIn(words.decode("utf-8"), payload["body"])
        self.assertIn(f"`{HEAD[:7]}`", payload["body"])

    def test_request_changes_names_the_commit_the_user_read(self):
        self.g.prs[("brownm09/dev-env", 1)]["head"] = OLD
        run_main(["--request-changes", "brownm09/dev-env#1", "--head", HEAD], self.g, b"x")
        self.assertIn(f"`{HEAD[:7]}`", self.g.writes[0][2]["body"])

    def test_request_changes_refuses_empty_text(self):
        code, out = run_main(["--request-changes", "brownm09/dev-env#1", "--head", HEAD], self.g, b"  ")
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertEqual(self.g.writes, [])

    def test_request_changes_refuses_text_the_gate_would_read_as_approval(self):
        # Pasted from a readout's source: the gate counts the user's comments with these as approval.
        pasted = f"<!-- design-signoff-readout: sha={HEAD} -->\n- [x] **Approve merge** for `{HEAD[:7]}`"
        for text in (pasted, pasted.splitlines()[1]):
            g = world()
            code, out = run_main(["--request-changes", "brownm09/dev-env#1", "--head", HEAD], g,
                                 text.encode("utf-8"))
            self.assertEqual((code, out["ok"], out["written"]), (1, False, False), text)
            self.assertEqual(g.writes, [], text)
            self.assertEqual(run_gate(g.gate_json("brownm09/dev-env", 1)).returncode, 2)

    def test_json_keys_match_the_mods_types(self):
        # CI has no `claude` to type-check the mod, so the contract it reads is pinned here.
        types = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "mods",
                                  "signoff-queue", "types", "index.d.ts"), encoding="utf-8").read()

        def keys(name):
            body = re.search(r"export type %s = \{(.*?)\n?\}" % name, types, re.DOTALL)
            self.assertIsNotNone(body, name)
            found = set(re.findall(r"(\w+)\??:", body.group(1)))
            self.assertTrue(found, name)
            return found
        it = self.items["brownm09/dev-env#1"]
        self.assertEqual(set(it), keys("QueueItem"))
        self.assertEqual(set(it["readout"]), keys("Readout"))
        # Switchyard's waits (dev-env#1656), from a build that has one of each kind.
        code, out = run_main_sy(["--json"], switchyard_world(), FakeSwitchyard())
        self.assertEqual(set(out["switchyard"]), keys("Switchyard"))
        self.assertEqual({w["kind"] for w in out["switchyard"]["entries"]},
                         {"merge", "escalation", "capacity", "plan"})
        for w in out["switchyard"]["entries"]:
            self.assertEqual(set(w), keys("SwitchyardWait"), w["kind"])
            for link in w["links"]:
                self.assertEqual(set(link), keys("SwitchyardLink"), w["kind"])


# ---------------------------------------------------------------------------------------------
# Switchyard's waits on the user (dev-env#1656)

RUN, OTHER_RUN, PLAN_HASH = "run-7", "run-5", "f" * 64
WORKER_PR = "https://github.com/brownm09/lifting-logbook/pull/40"
QUESTION = "The gate failed on lint for brownm09/lifting-logbook#31. Check again, or skip that check?"
CONTROL = ("answer", "approve", "approve-fallback", "wait", "pause", "resume", "cancel", "merged", "run")


def status_payload(run_status="running"):
    """`switchyard waits --json` with one open gate question and a capacity wait in RUN, an unanswered
    closed PR from OTHER_RUN, and, when `run_status` is awaiting_approval, a plan in RUN."""
    return {
        "plans": [{"run": RUN, "plan_hash": PLAN_HASH, "items": 2, "created_at": "2026-12-13T09:00:00Z"}]
        if run_status == "awaiting_approval" else [],
        "escalations": [
            {"run": RUN, "run_status": run_status, "id": "esc-12", "kind": "question",
             "item": "brownm09/lifting-logbook#31", "message": QUESTION, "options": ["retry", "run-anyway"]},
            {"run": RUN, "run_status": run_status, "id": "esc-cap", "kind": "capacity", "item": None,
             "message": "The subscription limit was reached. Fall back to the API, within the run's cap?",
             "options": ["approve_fallback", "wait"], "raised_at": "2026-12-13T09:30:00Z"},
            {"run": OTHER_RUN, "run_status": "running", "id": "esc-closed-3", "kind": "question",
             "item": "brownm09/dev-env#77",
             "message": "closed without merging: https://github.com/brownm09/dev-env/pull/78. Why?",
             "options": ["unclear spec", "wrong approach", "other"]}],
        "escalations_total": 3,
    }


class FakeSwitchyard:
    """`switchyard <args> --json` as run_switchyard returns it, from fixture payloads."""

    def __init__(self, status=None, error=None, plan_error=None, code="", pr_url=WORKER_PR):
        self.status = status if status is not None else status_payload("awaiting_approval")
        self.error, self.plan_error, self.code, self.pr_url = error, plan_error, code, pr_url
        self.calls, self.page = [], 100

    def __call__(self, args):
        self.calls.append(list(args))
        if args[0] in CONTROL:
            raise AssertionError(f"the queue ran a Switchyard control command: {args}")
        if self.error:
            raise sq.SwitchyardError(self.error, self.code)
        if args[0] == "waits":  # pages of at most PAGE escalations, as `--offset` asks for them
            offset = int(args[args.index("--offset") + 1]) if "--offset" in args else 0
            return {**self.status, "escalations": self.status["escalations"][offset:offset + self.page]}
        if args[0] == "item":
            item = args[1]
            return {"run": args[args.index("--run") + 1], "id": item,
                    "pr_url": self.pr_url if item.endswith("#31") else None}
        if args[0] == "plan":
            if self.plan_error:
                raise sq.SwitchyardError(self.plan_error)
            return {"run": args[1], "plan_hash": PLAN_HASH, "lanes": [
                {"id": "lane-1", "items": [{"id": "brownm09/dev-env#90"}, {"id": "brownm09/dev-env#91"}]}]}
        raise AssertionError(f"unexpected switchyard call: {args}")


def switchyard_world():
    """world(), plus a worker PR waiting for merge, and a worker PR that also asks for sign-off."""
    g = world()
    g.add_pr("brownm09/lifting-logbook", 40, "Closes #31.", title="Lint fix", author=sq.SWITCHYARD_LOGIN)
    g.add_pr("brownm09/dev-env", 41, YES, title="Worker PR asking sign-off", author=sq.SWITCHYARD_LOGIN)
    g.comment("brownm09/dev-env", 41, readout(HEAD))
    g.add_pr("brownm09/dev-env", 42, "Done.", state="closed", author=sq.SWITCHYARD_LOGIN)  # closed: out
    return g


def run_main_sy(argv, g, sy):
    out = io.StringIO()
    with redirect_stdout(out):
        code = sq.main(argv, gh=g, sy=sy)
    text = out.getvalue()
    return code, (json.loads(text) if "--json" in argv else text)


def entries_of(out, kind):
    return [w for w in out["switchyard"]["entries"] if w["kind"] == kind]


def urls_of(w):
    return [link["url"] for link in w["links"]]


def escalation(out, item):
    """The escalation about `item`, found by its title (`run <run>, item <item>`)."""
    return next(w for w in entries_of(out, "escalation") if w["title"].endswith(f"item {item}"))


class SwitchyardWaits(unittest.TestCase):
    def test_merge_wait_shows_its_full_url_marked_as_a_merge_wait(self):
        code, out = run_main_sy(["--json"], switchyard_world(), FakeSwitchyard())
        self.assertEqual(code, 0)
        merges = entries_of(out, "merge")
        self.assertEqual([w["links"] for w in merges], [[{"label": "Pull request", "url": WORKER_PR}]])
        self.assertEqual(merges[0]["label"], "Merge wait")
        self.assertEqual(merges[0]["title"], "brownm09/lifting-logbook#40: Lint fix")
        # Its gate's question is open too (esc-12 names PR 40), so it isn't called ready to merge.
        self.assertIn("has a question about it, listed below: answer that first", merges[0]["question"])
        self.assertNotIn("gate passed", merges[0]["question"])
        _, alone = run_main_sy(["--json"], switchyard_world(), FakeSwitchyard(error=sq.NO_SWITCHYARD))
        self.assertEqual(entries_of(alone, "merge")[0]["question"],
                         "Switchyard opened this PR and its gate passed it: review it, then merge or close it.")
        # Not a sign-off: absent from the sign-off items, and named a merge wait wherever it shows.
        self.assertNotIn(WORKER_PR, [it["url"] for it in out["items"]])
        _, text = run_main_sy(["--list"], switchyard_world(), FakeSwitchyard())
        self.assertRegex(text, r"\n\s+\d+  Merge wait, brownm09/lifting-logbook#40: Lint fix\n\s+.*\n\s+Pull request: "
                         + re.escape(WORKER_PR))
        self.assertNotIn("sign-off", text.split("Switchyard waits on you")[1].split("$")[0].lower())

    def test_worker_pr_asking_sign_off_is_listed_once_as_a_sign_off(self):
        _, out = run_main_sy(["--json"], switchyard_world(), FakeSwitchyard())
        url = "https://github.com/brownm09/dev-env/pull/41"
        self.assertIn(url, [it["url"] for it in out["items"]])
        self.assertNotIn(url, [u for w in out["switchyard"]["entries"] for u in urls_of(w)])

    def test_escalation_shows_question_options_commands_and_urls(self):
        _, out = run_main_sy(["--json"], switchyard_world(), FakeSwitchyard())
        esc = escalation(out, "brownm09/lifting-logbook#31")
        self.assertEqual((esc["label"], esc["question"]), ("Escalation", QUESTION))
        self.assertEqual(esc["options"], ["retry", "run-anyway"])
        self.assertEqual(esc["commands"], ["switchyard answer esc-12 retry", "switchyard answer esc-12 run-anyway"])
        self.assertEqual(esc["links"], [{"label": "Pull request", "url": WORKER_PR},
                                        {"label": "Issue", "url": "https://github.com/brownm09/lifting-logbook/issues/31"}])
        # Another run's closed PR: options with a space are single-quoted, which neither Bash nor
        # PowerShell expands, and `other` asks for --note.
        closed = escalation(out, "brownm09/dev-env#77")
        self.assertTrue(closed["title"].startswith(f"run {OTHER_RUN},"))
        self.assertEqual(closed["commands"], [
            "switchyard answer esc-closed-3 'unclear spec'", "switchyard answer esc-closed-3 'wrong approach'",
            'switchyard answer esc-closed-3 other --note "<why>"'])
        self.assertEqual(urls_of(closed), ["https://github.com/brownm09/dev-env/issues/77"])

    def test_pasted_commands_are_safe_in_bash_and_powershell(self):
        status = status_payload()
        status["escalations"][0]["options"] = [
            "$(switchyard approve-fallback run-7)",  # Bash would run it inside double quotes
            'a"; Remove-Item ~ -Recurse; "',  # PowerShell would, past an escaped double quote
            "it's",  # no quoting makes a single quote safe in both
            "--note",  # would read as a flag
            "#retry",  # would start a comment
            "retry\n     $ switchyard approve-fallback run-7"]  # would draw a second command
        _, out = run_main_sy(["--json"], switchyard_world(), FakeSwitchyard(status=status))
        esc = escalation(out, "brownm09/lifting-logbook#31")
        self.assertEqual(esc["commands"], [
            "switchyard answer esc-12 '$(switchyard approve-fallback run-7)'",
            """switchyard answer esc-12 'a"; Remove-Item ~ -Recurse; "'""",
            "switchyard answer esc-12 '#retry'"])
        self.assertIn(sq.UNSAFE_COMMAND, esc["note"])
        # Text is drawn on one line, so no option or question can look like a command of its own.
        self.assertEqual(esc["options"][-1], "retry $ switchyard approve-fallback run-7")
        status["escalations"][0]["message"] = "Retry?\n     $ switchyard approve-fallback run-7"
        _, text = run_main_sy(["--list"], switchyard_world(), FakeSwitchyard(status=status))
        self.assertNotRegex(text, r"\n\s*\$ switchyard approve-fallback run-7\n")
        self.assertIn("Retry? $ switchyard approve-fallback run-7", text)

    def test_unexpected_status_shape_leaves_the_rest_and_says_why(self):
        _, plain = run_main_sy(["--json"], switchyard_world(), FakeSwitchyard(error=sq.NO_SWITCHYARD))
        for broken in ({"escalations": ["not an object"]}, {"escalations": [None]},
                       {"plans": [None]}, {"escalations": 5}):
            code, out = run_main_sy(["--json"], switchyard_world(), FakeSwitchyard(status={**status_payload(), **broken}))
            self.assertEqual(code, 0, broken)
            self.assertEqual(out["items"], plain["items"], broken)  # the sign-offs are untouched
            self.assertEqual([w["kind"] for w in out["switchyard"]["entries"]], ["merge"], broken)
            self.assertIn("had an unexpected shape", out["switchyard"]["note"], broken)

    def test_a_pr_link_that_is_not_github_is_not_shown(self):
        _, out = run_main_sy(["--json"], switchyard_world(), FakeSwitchyard(pr_url="file:///C:/Windows/notepad.exe"))
        esc = escalation(out, "brownm09/lifting-logbook#31")
        self.assertEqual(urls_of(esc), ["https://github.com/brownm09/lifting-logbook/issues/31"])
        self.assertIn("not a GitHub URL", esc["note"])

    def test_one_deadline_for_all_calls_and_each_call_made_once(self):
        status = status_payload()
        status["escalations"].append({**status["escalations"][0], "id": "esc-13"})  # same item again
        sy = FakeSwitchyard(status=status)
        run_main_sy(["--json"], switchyard_world(), sy)
        self.assertEqual(sy.calls.count(["item", "brownm09/lifting-logbook#31", "--run", RUN]), 1)
        with mock.patch.object(sq, "SWITCHYARD_BUDGET", -1):
            sy = FakeSwitchyard()
            _, out = run_main_sy(["--json"], switchyard_world(), sy)
        self.assertEqual(sy.calls, [])
        self.assertEqual([w["kind"] for w in out["switchyard"]["entries"]], ["merge"])
        self.assertIn("Switchyard took over -1 s, so `switchyard waits` was skipped", out["switchyard"]["note"])

    def test_list_prints_the_escalation_in_full(self):
        _, text = run_main_sy(["--list"], switchyard_world(), FakeSwitchyard())
        section = text.split("Switchyard waits on you")[1]
        for line in (QUESTION, "Options: retry, run-anyway", "$ switchyard answer esc-12 retry",
                     "$ switchyard answer esc-12 run-anyway", f"Pull request: {WORKER_PR}",
                     "Issue: https://github.com/brownm09/lifting-logbook/issues/31"):
            self.assertIn(line, section)

    def test_capacity_and_plan_waits_name_their_commands(self):
        _, out = run_main_sy(["--json"], switchyard_world(), FakeSwitchyard())
        cap = entries_of(out, "capacity")[0]
        # Switchyard's internal option names (`approve_fallback`) would contradict the commands.
        self.assertEqual(cap["options"], [])
        self.assertTrue(cap["commands"][0].startswith(f"switchyard approve-fallback {RUN}   # spends money"))
        self.assertEqual(cap["commands"][1], f"switchyard wait {RUN}   # spends nothing")
        plan = entries_of(out, "plan")[0]
        self.assertEqual(plan["commands"], [f"switchyard plan {RUN} --raw",
                                            f"switchyard approve {RUN} --plan-hash {PLAN_HASH}"])
        self.assertEqual(urls_of(plan), ["https://github.com/brownm09/dev-env/issues/90",
                                        "https://github.com/brownm09/dev-env/issues/91"])
        # A running run's plan is approved already: no plan entry, and its plan is not read.
        sy = FakeSwitchyard(status=status_payload("running"))
        _, out = run_main_sy(["--json"], switchyard_world(), sy)
        self.assertEqual(entries_of(out, "plan"), [])
        self.assertNotIn("plan", [c[0] for c in sy.calls])

    def test_every_runs_waits_are_read_with_waits_paged_and_no_older_run_note(self):
        sy = FakeSwitchyard(status=status_payload("awaiting_approval"))
        sy.page = 1  # one escalation a page: the queue must follow --offset until a page is empty
        _, out = run_main_sy(["--json"], switchyard_world(), sy)
        self.assertEqual([c[0] for c in sy.calls if c[0] in ("waits", "status")], ["waits"] * 3)
        self.assertEqual([c for c in sy.calls if c[0] == "waits"][1:],
                         [["waits", "--offset", "1"], ["waits", "--offset", "2"]])
        self.assertEqual(out["switchyard"]["note"], "")
        self.assertEqual({w["title"].split(",")[0] for w in out["switchyard"]["entries"] if w["kind"] != "merge"},
                         {f"run {RUN}", f"run {OTHER_RUN}"})
        self.assertEqual(len([w for w in out["switchyard"]["entries"] if w["kind"] != "merge"]), 4)
        cap = entries_of(out, "capacity")[0]
        self.assertEqual(cap["commands"][1], f"switchyard wait {RUN}   # spends nothing")
        self.assertEqual(entries_of(out, "plan")[0]["commands"][1],
                         f"switchyard approve {RUN} --plan-hash {PLAN_HASH}")

    def test_clipped_question_says_where_the_full_text_is(self):
        status = status_payload()
        status["escalations"][0]["message"] = "x" * (sq.SWITCHYARD_CLIP - 1) + "\N{HORIZONTAL ELLIPSIS}"
        _, out = run_main_sy(["--json"], switchyard_world(), FakeSwitchyard(status=status))
        esc = escalation(out, "brownm09/lifting-logbook#31")
        self.assertIn(f"switchyard events --run {RUN} --type escalated --raw", esc["note"])

    def test_missing_or_failing_switchyard_leaves_the_rest_and_says_why(self):
        _, plain = run_main(["--json"], world())
        for why, expect in ((sq.NO_SWITCHYARD, "not on PATH"),
                            ("`switchyard waits` failed: database is locked", "database is locked")):
            _, out = run_main_sy(["--json"], switchyard_world(), FakeSwitchyard(error=why))
            # The sign-off entries are what they are without Switchyard, plus the worker's sign-off PR.
            self.assertEqual([it for it in out["items"] if not it["url"].endswith("/41")], plain["items"])
            # Merge waits come from GitHub, so they still show.
            self.assertEqual([w["kind"] for w in out["switchyard"]["entries"]], ["merge"])
            self.assertIn(expect, out["switchyard"]["note"])
            _, text = run_main_sy(["--list"], switchyard_world(), FakeSwitchyard(error=why))
            self.assertIn(f"Note: Switchyard's escalations and plan approvals are not listed: {why}", text)
        # And with nothing to sign off, the terminal still says why.
        _, text = run_main_sy([], FakeGh(), FakeSwitchyard(error=sq.NO_SWITCHYARD))
        self.assertIn("Nothing awaits your sign-off.", text)
        self.assertIn("not on PATH", text)

    def test_failed_merge_search_leaves_the_rest_and_says_why(self):
        g = switchyard_world()
        real = g._search

        def search(args):
            if "--author" in args:
                raise sq.GhError("HTTP 403: API rate limit exceeded")
            return real(args)
        g._search = search
        code, out = run_main_sy(["--json"], g, FakeSwitchyard())
        self.assertEqual(code, 0)
        self.assertEqual(len(out["items"]), 7)
        self.assertEqual(entries_of(out, "merge"), [])
        self.assertIn("escalation", [w["kind"] for w in out["switchyard"]["entries"]])
        self.assertIn("merge waits are not listed", out["switchyard"]["note"])
        self.assertIn("rate limit", out["switchyard"]["note"])

    def test_no_runs_is_not_an_error(self):
        _, out = run_main_sy(["--json"], switchyard_world(),
                             FakeSwitchyard(error="no_run: There are no runs yet.", code="no_run"))
        self.assertEqual(out["switchyard"]["note"], "")
        # Known by its code, not its wording: another error that starts the same way is still said.
        _, out = run_main_sy(["--json"], switchyard_world(), FakeSwitchyard(error="no_run is not set", code="io"))
        self.assertIn("no_run is not set", out["switchyard"]["note"])
        _, out = run_main_sy(["--json"], switchyard_world(),
                             FakeSwitchyard(error="no_run: There are no runs yet.", code="no_run"))
        self.assertEqual([w["kind"] for w in out["switchyard"]["entries"]], ["merge"])
        self.assertEqual(out["switchyard"]["note"], "")

    def test_unreadable_plan_still_lists_the_wait(self):
        _, out = run_main_sy(["--json"], switchyard_world(), FakeSwitchyard(plan_error="no_run: No run run-7."))
        plan = entries_of(out, "plan")[0]
        self.assertEqual(plan["commands"], [f"switchyard plan {RUN}"])
        self.assertIn("could not be read", plan["note"])

    def test_page_lists_the_waits_escaped_and_links_them_from_every_screen(self):
        g = switchyard_world()
        sy = FakeSwitchyard()
        status = status_payload()
        status["escalations"][0]["message"] = "<script>alert(1)</script> Retry?"
        sy.status = status
        viewer, items = build(g)
        waits = sq.build_waits(g, sy, ["brownm09"], ["merickvaughn/lifting-logbook"], {it["url"] for it in items})
        q = sq.Queue(g, viewer, items, token="s3cret", waits=waits)
        page = sq.render_waits(q)
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn("switchyard answer esc-12 retry", page)
        self.assertIn(f'Pull request: <a href="{WORKER_PR}"', page)
        self.assertIn('Issue: <a href="https://github.com/brownm09/lifting-logbook/issues/31"', page)
        # The directions are in the page, not the sticky header, which would cover a phone's screen.
        self.assertIn("This page runs no Switchyard command", page.split("</header>")[1])
        self.assertIn("This page runs no Switchyard command", page)
        self.assertNotIn("<form", page)  # nothing on it acts
        # The view marks itself current in words, as a sign-off screen does.
        self.assertIn(f"<strong>Switchyard waits ({len(waits['entries'])}) (current)</strong>", page)
        n = len(waits["entries"])
        self.assertIn(f'<a href="/s3cret/switchyard">Switchyard waits ({n})</a>', sq.render_item(q, 0))
        for i in range(len(items)):
            q.done[i] = ("Held", ["nothing written"], items[i]["url"])
        self.assertIn('<a href="/s3cret/switchyard">see what, and the commands', sq.render_summary(q))
        server, url = sq.start_server(q)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        host = urlsplit(url).netloc
        conn = http.client.HTTPConnection(host, timeout=10)
        conn.request("GET", "/s3cret/switchyard", headers={"Host": host})
        r = conn.getresponse()
        self.assertEqual((r.status, "Switchyard waits on you" in r.read().decode("utf-8")), (200, True))
        conn.close()


class SwitchyardReadOnly(unittest.TestCase):
    """The queue runs no Switchyard control command: every subprocess it starts is checked."""

    def test_a_whole_build_runs_only_read_commands(self):
        status = json.dumps(status_payload("awaiting_approval")).encode("utf-8")
        started = []

        def fake_popen(argv, **kw):
            started.append(list(argv))
            if argv[1] in CONTROL:
                raise AssertionError(f"the queue ran `switchyard {argv[1]}`")
            self.assertEqual(argv[-1], "--json")
            out = {"waits": status, "item": json.dumps({"pr_url": WORKER_PR}).encode("utf-8"),
                   "plan": json.dumps({"plan_hash": PLAN_HASH, "lanes": []}).encode("utf-8")}[argv[1]]
            return FakePopen(out)
        with mock.patch.object(sq.shutil, "which", return_value="C:/bin/switchyard.cmd"), \
                mock.patch.object(sq.subprocess, "Popen", side_effect=fake_popen):
            code, out = run_main_sy(["--json"], switchyard_world(), REAL_RUN_SWITCHYARD)
        self.assertEqual(code, 0)
        self.assertEqual({a[1] for a in started}, {"waits", "item", "plan"})
        self.assertEqual(len(out["switchyard"]["entries"]), 5)

    def test_run_switchyard_refuses_control_commands_before_starting_anything(self):
        with mock.patch.object(sq.shutil, "which", return_value="C:/bin/switchyard.cmd"), \
                mock.patch.object(sq.subprocess, "Popen") as started:
            for cmd in CONTROL + ("", "events"):
                with self.assertRaisesRegex(sq.SwitchyardError, "only reads Switchyard"):
                    REAL_RUN_SWITCHYARD([cmd, "esc-12", "retry"] if cmd else [])
        started.assert_not_called()

    def test_run_switchyard_refuses_a_value_cmd_exe_would_split(self):
        # On Windows `switchyard` is npm's `.cmd` shim, so cmd.exe reads the line: a run id of
        # `run1&echo.INJECTED` ran `echo.INJECTED` there, and could have run `approve-fallback`.
        with mock.patch.object(sq.shutil, "which", return_value="C:/bin/switchyard.cmd"), \
                mock.patch.object(sq.subprocess, "Popen") as started:
            for value in ("run1&echo.INJECTED", "run1|calc", "r,approve-fallback", "%PATH%", 'r"x',
                          "run 7", "-x", "run;7", "run^7"):
                with self.assertRaisesRegex(sq.SwitchyardError, "won't pass to a command"):
                    REAL_RUN_SWITCHYARD(["item", "brownm09/dev-env#1", "--run", value])
        started.assert_not_called()

    def test_run_switchyard_reports_switchyards_own_error(self):
        printed = json.dumps({"as_of": None, "as_of_seq": None, "error": "no_run",
                              "message": "There are no runs yet."}).encode("utf-8")
        cases = ((FakePopen(printed, code=1), "no_run: There are no runs yet."),
                 (FakePopen(json.dumps({"error": "busy", "message": "x:"}).encode(), code=1), "busy: x:"),
                 (FakePopen(b"", b"node: not found", 1), "failed: node: not found"),
                 (FakePopen(b"not json"), "failed: not json"),
                 (FakePopen(hang=True), f"did not finish in {sq.SWITCHYARD_TIMEOUT} s"))
        for proc, expect in cases:
            # `taskkill` and `killpg` are mocked so no real process with the fake's pid is touched.
            with mock.patch.object(sq.shutil, "which", return_value="switchyard"), \
                    mock.patch.object(sq.subprocess, "Popen", return_value=proc), \
                    mock.patch.object(sq.subprocess, "run") as taskkill, \
                    mock.patch.object(sq.os, "killpg", create=True) as killpg:
                with self.assertRaises(sq.SwitchyardError) as ctx:
                    REAL_RUN_SWITCHYARD(["waits"])
                self.assertIn(expect, str(ctx.exception))
                self.assertEqual(taskkill.called or killpg.called, proc.hang)
        self.assertEqual((cases[0][0].killed, cases[-1][0].killed), (False, True))
        with mock.patch.object(sq.shutil, "which", return_value="switchyard"), \
                mock.patch.object(sq.subprocess, "Popen", return_value=FakePopen(printed, code=1)):
            with self.assertRaises(sq.SwitchyardError) as ctx:
                REAL_RUN_SWITCHYARD(["waits"])
            self.assertEqual(ctx.exception.code, "no_run")
        with mock.patch.object(sq.shutil, "which", return_value=None):
            with self.assertRaisesRegex(sq.SwitchyardError, "not on PATH"):
                REAL_RUN_SWITCHYARD(["waits"])

    def test_a_hung_switchyard_is_stopped_with_its_children(self):
        # A real shim whose child sleeps, as npm's `switchyard.cmd` starts `node`: killing only the
        # shim would leave the child holding the output pipes, and the queue waiting on them.
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        pid_file = os.path.join(tmp, "child.pid").replace("\\", "/")
        sleeper = (f'"{sys.executable}" -c "import os, time; '
                   f"open('{pid_file}', 'w').write(str(os.getpid())); time.sleep(60)\"")
        if os.name == "nt":
            path = os.path.join(tmp, "switchyard.cmd")
            body = f"@echo off\r\n{sleeper}\r\n"
        else:
            path = os.path.join(tmp, "switchyard")
            body = f"#!/bin/sh\n{sleeper}\n"
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(body)
        os.chmod(path, 0o755)
        start = time.monotonic()
        with mock.patch.object(sq.shutil, "which", return_value=path), \
                mock.patch.object(sq, "SWITCHYARD_TIMEOUT", 2):
            with self.assertRaisesRegex(sq.SwitchyardError, "did not finish in 2 s"):
                REAL_RUN_SWITCHYARD(["waits"])
        self.assertLess(time.monotonic() - start, 15)
        with open(pid_file, encoding="utf-8") as f:
            child = int(f.read())
        self.assertFalse(_alive(child), f"the shim's child {child} outlived the timeout")


def _alive(pid):
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True).stdout
        return str(pid).encode() in out
    for _ in range(20):  # a killed child is gone once its parent, or init, reaps it
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        time.sleep(0.1)
    return True


class FakePopen:
    """`subprocess.Popen` for one `switchyard` call: its output, exit code, or a hang."""

    def __init__(self, out=b"", err=b"", code=0, hang=False):
        self.out, self.err, self.returncode, self.hang = out, err, code, hang
        self.pid, self.killed = 4242, False

    def communicate(self, timeout=None):
        if self.hang and not self.killed:
            raise subprocess.TimeoutExpired("switchyard", timeout)
        return self.out, self.err

    def kill(self):
        self.killed = True


# Roughly what GitHub's body_html looks like for a readout, so the demo reads like the real page.
DEMO_HTML = """<h2>Sign-off readout for <code>{sha7}</code></h2>
<ul class="contains-task-list"><li class="task-list-item"><input type="checkbox" class="task-list-item-checkbox" disabled>
<strong>Approve merge</strong> for <code>{sha7}</code></li></ul>
<p>Tick the box to approve on GitHub, or answer in the Claude session; either one records the approval.<br>
To request changes, reply below.</p>
<h2>Review: {title}</h2><h3>Summary</h3><p>Fixture review text. No blocking findings; two non-blocking, both fixed.</p>
<h3>For the approver</h3><p>Mainly about: usability of the approval step, reliability of the gate.</p>
<table><thead><tr><th>#</th><th>Tradeoff</th><th>Improves</th><th>Costs</th><th>Why acceptable</th></tr></thead>
<tbody><tr><td>1</td><td>Local page instead of a terminal</td><td>Readable readout</td><td>A local listener</td>
<td>Guarded by a per-run secret and origin checks</td></tr></tbody></table>
<h3>Findings disposition</h3><p>1. fixed in <code>1234abc</code>. 2. filed #1500.</p>
<h3>Tests</h3><p><code>Tests: 27 passed, 0 skipped, 0 failed (6s)</code></p>"""


# ---------------------------------------------------------------------------------------------
# Claude sessions waiting on the user's answer (dev-env#1655)

SID_A, HOST_A = "aaaa1111-0000-4000-8000-000000000001", "local_aaaa1111-0000-4000-8000-00000000000a"
SID_B, HOST_B = "bbbb2222-0000-4000-8000-000000000002", "local_bbbb2222-0000-4000-8000-00000000000b"
ASKED = [{"question": "Merge #12 now, or wait for CI?\nCI takes 9 minutes.", "header": "Merge",
          "multiSelect": False,
          "options": [{"label": "Merge now (Recommended)", "description": "CI passed on the last commit"},
                      {"label": "Wait for CI", "description": ""}]}]


def write_record(folder, sid, host, asked_at=1797959000.0, questions=None, cwd="C:/Git/dev-env"):
    """A record as waiting-session-record.py writes it."""
    with open(os.path.join(folder, f"{sid}.json"), "w", encoding="utf-8") as f:
        json.dump({"version": 1, "sessionId": sid, "hostSessionId": host, "cwd": cwd,
                   "askedAt": asked_at, "questions": questions or ASKED}, f)


class FakeAgents:
    """`claude agents --json` as run_agents returns it."""

    def __init__(self, sessions=(), error=None):
        self.sessions, self.error, self.calls, self.called_at = list(sessions), error, 0, None

    def __call__(self):
        self.calls += 1
        self.called_at = time.time() * 1000
        if self.error:
            raise sq.AgentsError(self.error)
        return self.sessions


def agent(sid, status="waiting", name="dev-env#1655: waiting sessions"):
    return {"pid": 1, "cwd": "C:/Git/dev-env", "kind": "interactive", "startedAt": 1,
            "sessionId": sid, "name": name, "status": status}


class WaitingSessions(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(_rmtree, self.dir, ignore_errors=True)

    def json_for(self, agents):
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(sq, "WAITING_DIR", self.dir):
            code = sq.main(["--json"], gh=world(), agents=agents)
        self.assertEqual(code, 0)
        return json.loads(out.getvalue())

    def test_waiting_session_shows_its_link_and_question_and_options_verbatim(self):
        write_record(self.dir, SID_A, HOST_A)
        out = self.json_for(FakeAgents([agent(SID_A)]))
        self.assertEqual(len(out["items"]), 6, "sign-off entries are unchanged")
        [s] = out["sessions"]["entries"]
        self.assertEqual((s["id"], s["link"], s["title"]), (HOST_A, f"#{HOST_A}", "dev-env#1655: waiting sessions"))
        self.assertEqual(s["questions"], ASKED)  # verbatim, line break included
        self.assertEqual(out["sessions"]["note"], "")

    def test_a_busy_session_is_not_waiting_so_its_record_is_left_out(self):
        # A record a clear missed (another hook blocked the call) while the session works on.
        write_record(self.dir, SID_A, HOST_A)
        out = self.json_for(FakeAgents([agent(SID_A, status="busy")]))
        self.assertEqual(out["sessions"]["entries"], [])

    def test_a_session_no_longer_waiting_drops_out_at_the_next_build(self):
        write_record(self.dir, SID_A, HOST_A, asked_at=2.0)
        write_record(self.dir, SID_B, HOST_B, asked_at=1.0)
        both = self.json_for(FakeAgents([agent(SID_A), agent(SID_B)]))
        self.assertEqual([s["id"] for s in both["sessions"]["entries"]], [HOST_B, HOST_A], "oldest first")
        idle = self.json_for(FakeAgents([agent(SID_A, status="idle"), agent(SID_B)]))
        self.assertEqual([s["id"] for s in idle["sessions"]["entries"]], [HOST_B])
        gone = self.json_for(FakeAgents([agent(SID_B)]))
        self.assertEqual([s["id"] for s in gone["sessions"]["entries"]], [HOST_B])

    def test_no_records_does_not_run_claude(self):
        agents = FakeAgents([agent(SID_A)])
        out = self.json_for(agents)
        self.assertEqual((out["sessions"]["entries"], out["sessions"]["note"], agents.calls), ([], "", 0))

    def test_sessions_mode_prints_what_json_does_without_reading_github(self):
        # A GitHub build can outlast the dialog, so the mod reads the sessions alone (dev-env#1821).
        write_record(self.dir, SID_A, HOST_A)
        agents = FakeAgents([agent(SID_A)])

        def no_github(*args, **kwargs):
            raise AssertionError(f"--sessions called gh: {args}")

        out, before = io.StringIO(), int(time.time() * 1000)
        with redirect_stdout(out), mock.patch.object(sq, "WAITING_DIR", self.dir):
            code = sq.main(["--sessions"], gh=no_github, sy=no_github, agents=agents)
        self.assertEqual(code, 0)
        asked_claude = agents.called_at
        alone, built = json.loads(out.getvalue()), self.json_for(agents)["sessions"]
        self.assertEqual(len(alone["sessions"]["entries"]), 1)
        # The mod draws whichever list was read later, so each says when, in the milliseconds its own
        # clock counts in, and from before it looked (review of dev-env#1883).
        read_at = alone["sessions"].pop("readAt")
        self.assertTrue(before <= read_at <= asked_claude, (before, read_at, asked_claude))
        self.assertLessEqual(read_at, built.pop("readAt"))
        self.assertEqual(alone, {"ok": True, "sessions": built})

    def test_claude_missing_lists_the_records_and_says_they_were_not_checked(self):
        write_record(self.dir, SID_A, HOST_A, asked_at=time.time(), cwd="C:/Git/lifting-logbook")
        write_record(self.dir, SID_B, HOST_B, asked_at=time.time() - 8 * 24 * 3600)  # a week gone
        out = self.json_for(FakeAgents(error=sq.NO_CLAUDE))
        [s] = out["sessions"]["entries"]
        self.assertEqual(s["title"], "lifting-logbook", "named by its folder when claude can't name it")
        self.assertIn("still wait was not checked (claude is not on PATH)", out["sessions"]["note"])
        self.assertEqual(len(out["items"]), 6)

    def test_unreadable_records_are_skipped_and_counted(self):
        write_record(self.dir, SID_A, HOST_A)
        bad = {"bad1.json": "not json", "bad2.json": json.dumps({"hostSessionId": "session_x", "questions": ASKED}),
               "bad3.json": json.dumps({"sessionId": "x", "hostSessionId": HOST_B, "askedAt": 1, "questions": []}),
               "bad4.json": '{"sessionId": "x", "hostSessionId": "%s", "askedAt": NaN, "questions": %s}' % (HOST_B, json.dumps(ASKED)),
               "bad5.json": json.dumps({"sessionId": "x", "hostSessionId": HOST_B, "askedAt": -1.0, "questions": ASKED}),
               "bad6.json": "[" * 100000 + "]" * 100000}
        for name, text in bad.items():
            with open(os.path.join(self.dir, name), "w", encoding="utf-8") as f:
                f.write(text)
        out = self.json_for(FakeAgents([agent(SID_A)]))
        self.assertEqual([s["id"] for s in out["sessions"]["entries"]], [HOST_A])
        self.assertIn("6 records in", out["sessions"]["note"])

    def test_list_prints_each_session_with_its_link_question_and_options(self):
        write_record(self.dir, SID_A, HOST_A)
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(sq, "WAITING_DIR", self.dir):
            sq.main(["--list"], gh=world(), agents=FakeAgents([agent(SID_A)]))
        text = out.getvalue()
        self.assertIn("Claude sessions waiting on you (1):", text)
        self.assertIn(f"Session: [dev-env#1655: waiting sessions](#{HOST_A})", text)
        self.assertIn("Merge: Merge #12 now, or wait for CI?", text)
        self.assertIn("- Merge now (Recommended): CI passed on the last commit", text)
        self.assertIn("- Wait for CI\n", text)

    def test_page_lists_the_sessions_escaped_and_links_them_from_every_screen(self):
        questions = [dict(ASKED[0], question="<script>alert(1)</script> Go?")]
        write_record(self.dir, SID_A, HOST_A, questions=questions)
        g = world()
        viewer, items = build(g)
        sessions = sq.build_sessions(FakeAgents([agent(SID_A)]), self.dir)
        q = sq.Queue(g, viewer, items, token="s3cret", sessions=sessions)
        page = sq.render_sessions(q)
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn(f"<code>[dev-env#1655: waiting sessions](#{HOST_A})</code>", page)
        self.assertIn("<li><strong>Merge now (Recommended)</strong>: CI passed on the last commit</li>", page)
        self.assertNotIn("<form", page)  # nothing on it acts
        self.assertIn("<strong>Claude sessions waiting (1) (current)</strong>", page)
        self.assertIn('<a href="/s3cret/sessions">Claude sessions waiting (1)</a>', sq.render_item(q, 0))
        for i in range(len(items)):
            q.done[i] = ("Held", ["nothing written"], items[i]["url"])
        self.assertIn('<a href="/s3cret/sessions">see which, and their questions</a>', sq.render_summary(q))
        server, url = sq.start_server(q)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        host = urlsplit(url).netloc
        conn = http.client.HTTPConnection(host, timeout=10)
        conn.request("GET", "/s3cret/sessions", headers={"Host": host})
        r = conn.getresponse()
        self.assertEqual((r.status, "Claude sessions waiting on you" in r.read().decode("utf-8")), (200, True))
        conn.close()

    def test_run_agents_reads_claudes_json_and_reports_a_failure(self):
        listed = json.dumps([agent(SID_A)]).encode("utf-8")
        for stdout, code, want in ((listed, 0, None), (b"nope", 0, "failed"), (b"[]", 3, "failed")):
            fake = mock.Mock(returncode=code, communicate=mock.Mock(return_value=(stdout, b"")))
            with mock.patch.dict(os.environ, {"CLAUDE_CODE_EXECPATH": ""}), \
                    mock.patch.object(sq.shutil, "which", return_value="C:/bin/claude.exe"), \
                    mock.patch.object(sq.subprocess, "Popen", return_value=fake) as popen:
                if want:
                    with self.assertRaisesRegex(sq.AgentsError, want):
                        REAL_RUN_AGENTS()
                else:
                    self.assertEqual(REAL_RUN_AGENTS()[0]["sessionId"], SID_A)
            self.assertEqual(popen.call_args[0][0], ["C:/bin/claude.exe", "agents", "--json"])
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_EXECPATH": ""}), \
                mock.patch.object(sq.shutil, "which", return_value=None):
            with self.assertRaisesRegex(sq.AgentsError, sq.NO_CLAUDE):
                REAL_RUN_AGENTS()


def demo():
    g = FakeGh()
    for n, title in ((1463, "Design and UI/UX PRs wait for the user's sign-off"),
                     (1464, "Sign-off queue page"), (12, "Lifting chart layout")):
        repo = "merickvaughn/lifting-logbook" if n == 12 else "brownm09/dev-env"
        g.add_pr(repo, n, YES, title=title, state="merged" if n == 12 else "open",
                 labels=[gate.PENDING_LABEL] if n == 12 else [])
        g.comment(repo, n, readout(HEAD), rendered=DEMO_HTML.format(title=title, sha7=HEAD[:7]))
    g.add_pr("brownm09/lifting-logbook", 40, "Closes #31.", title="Lint fix", author=sq.SWITCHYARD_LOGIN)
    viewer, items = build(g)
    waits = sq.build_waits(g, FakeSwitchyard(), ["brownm09"], ["merickvaughn/lifting-logbook"],
                           {it["url"] for it in items})
    records = tempfile.mkdtemp()
    write_record(records, SID_A, HOST_A, asked_at=time.time() - 600)
    write_record(records, SID_B, HOST_B, cwd="C:/Git/lifting-logbook", questions=[
        {"question": "Which screens should the new focus chart appear on?", "header": "Screens", "multiSelect": True,
         "options": [{"label": "Dashboard", "description": "The first screen after sign-in"},
                     {"label": "Workout log", "description": "Under each finished workout"}]}])
    sessions = sq.build_sessions(FakeAgents([agent(SID_A), agent(SID_B, name="Focus chart (#2623)")]), records)
    q = sq.Queue(g, viewer, items, waits=waits, sessions=sessions)
    server, url = sq.start_server(q)
    print(f"Demo queue (fixture data, nothing is written to GitHub): {url}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    if "--demo" in sys.argv:
        demo()
    else:
        unittest.main()
