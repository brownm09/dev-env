#!/usr/bin/env python3
"""End-to-end tests for leftover journal edits (dev-env#1699): journal-stop-check.py's
Check 0, commit-idle-journal-edits.py and _journal_leftover.py.

Required when changing _journal_leftover.py, commit-idle-journal-edits.py, Check 0 of
journal-stop-check.py, or the leftover-edit call in new-day-journal-check.py,
journal-compose-with-retry.sh or the journal-compose skill.
Run: py -3 claude/scripts/tests/test_journal_leftover_edits.py

The incident (2026-12-14): a session rewrote its manifest after committing it and stopped.
The uncommitted rewrite kept the shared checkout on draft/2026-12-14, so the next day's
sessions couldn't commit their stubs and the 07:03 compose stopped at its liveness check.

Every git command runs for real against a throwaway bare origin and clone under a fake
HOME, and the hook and script run as subprocesses, the way Claude Code and the compose
wrapper run them. Time passing is simulated by moving the writer record's Stop time back.
"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import _journal_leftover as jl  # noqa: E402
from _throwaway_repo import _rmtree  # noqa: E402

DAY = "2026-12-14"
MANIFEST = f"sessions/lifting-logbook/{DAY}_145527.manifest.jsonl"
STUB = f"sessions/lifting-logbook/{DAY}_145527.stub.md"
OTHER = f"sessions/dev-env/{DAY}_090000.stub.md"
SID = "aaaaaaaa-1111-2222-3333-444444444444"


def git(repo, *args, check=True):
    r = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8")
    if check and r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {r.stderr}")
    return r.stdout.strip()


_TEMPLATE = None


def _template():
    """The fixture's git state (origin and canonical clone, before the session writes),
    built once per process. Each case copies it: under load every git launch waits seconds,
    and building it per case took 13 launches (dev-env#1716)."""
    global _TEMPLATE
    if _TEMPLATE is None:
        home = Path(tempfile.mkdtemp(prefix="leftover-template-"))
        atexit.register(_rmtree, home)
        origin = home / "origin.git"
        repo = home / "Git" / "engineering-journal"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True,
                       capture_output=True)
        git(repo, "config", "user.email", "t@example.com")
        git(repo, "config", "user.name", "t")
        git(repo, "checkout", "-q", "-b", "main")
        (repo / "README.md").write_text("journal\n", encoding="utf-8", newline="\n")
        git(repo, "add", "README.md")
        git(repo, "commit", "-q", "-m", "init")
        git(repo, "push", "-q", "origin", "main")
        git(repo, "checkout", "-q", "-b", f"draft/{DAY}")
        for rel, text in ((MANIFEST, '{"stub": "a", "tokens": null}\n'), (STUB, "# stub\n")):
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text, encoding="utf-8", newline="\n")
        git(repo, "add", MANIFEST, STUB)
        git(repo, "commit", "-q", "-m", f"draft: {DAY} session 1")
        git(repo, "push", "-q", "-u", "origin", f"draft/{DAY}")
        git(repo, "fetch", "-q", "origin")
        _TEMPLATE = home
    return _TEMPLATE


class Fixture:
    """A fake HOME holding a bare origin, the canonical clone at ~/Git/engineering-journal on
    draft/<DAY> with a committed manifest, and the writing session's transcript."""

    def __init__(self):
        self.home = Path(tempfile.mkdtemp(prefix="leftover-"))
        self.origin = self.home / "origin.git"
        self.repo = self.home / "Git" / "engineering-journal"
        self.writers = self.home / ".claude" / "scratch" / "journal-writers"
        shutil.copytree(_template(), self.home, dirs_exist_ok=True)
        # The clone's origin URL is the template's absolute path; point it at this copy.
        git(self.repo, "remote", "set-url", "origin", str(self.origin))
        self.transcript = self.home / ".claude" / "projects" / "C--proj" / f"{SID}.jsonl"
        self.transcript.parent.mkdir(parents=True)
        self.tool_ids = 0
        # The session wrote the manifest with Write (a backslash path), committed it, then
        # rewrote it with Edit (a posix path) and left the rewrite uncommitted, as in the incident.
        self.session_write(MANIFEST, '{"stub": "a", "tokens": null}\n', "Write", backslash=True,
                           touch=False)
        self.session_write(MANIFEST, '{"stub": "a", "tokens": {"input": 0}}\n', "Edit")

    def session_write(self, rel, text, tool="Edit", transcript=None, backslash=False, touch=True):
        """The session writes `rel` with a Write/Edit tool call: the file changes, then the
        transcript gets the tool_use and its successful tool_result, as Claude Code records them."""
        transcript = transcript or self.transcript
        transcript.parent.mkdir(parents=True, exist_ok=True)
        if touch:
            self.write(rel, text)
        self.tool_ids += 1
        tid = f"t{self.tool_ids}"
        fp = str(self.repo / rel).replace("/", "\\") if backslash else (self.repo / rel).as_posix()
        stamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        self.append({"type": "assistant", "timestamp": stamp, "message": {"content": [
            {"type": "tool_use", "id": tid, "name": tool, "input": {"file_path": fp}}]}}, transcript)
        self.append({"type": "user", "timestamp": stamp, "message": {"content": [
            {"type": "tool_result", "tool_use_id": tid, "content": "ok"}]}}, transcript)

    def env(self):
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        env.pop("DEV_ENV_JOURNAL_PATH", None)
        env["HOOK_HEARTBEAT_DIR_OVERRIDE"] = str(self.home / "heartbeat")
        return env

    def write(self, rel, text):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")

    def append(self, record, transcript=None):
        target = transcript or self.transcript
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")

    def stop(self, active=False):
        payload = {"session_id": SID, "transcript_path": str(self.transcript),
                   "stop_hook_active": active, "hook_event_name": "Stop"}
        r = subprocess.run([sys.executable, str(SCRIPTS / "journal-stop-check.py")],
                           input=json.dumps(payload), capture_output=True, text=True,
                           encoding="utf-8", env=self.env(), timeout=60)
        return r.returncode, r.stderr

    def age_record(self, path, minutes):
        rec = jl._record_file(path, self.writers)
        data = json.loads(rec.read_text(encoding="utf-8"))
        data["stopped_at"] -= minutes * 60
        rec.write_text(json.dumps(data), encoding="utf-8")

    def commit_idle(self):
        r = subprocess.run([sys.executable, str(SCRIPTS / "commit-idle-journal-edits.py")],
                           capture_output=True, text=True, encoding="utf-8", env=self.env(),
                           timeout=60)
        assert r.returncode == 0, r.stderr
        return r.stdout

    def dirty(self):
        return git(self.repo, "status", "--porcelain", "--untracked-files=all")

    def liveness_passes(self):
        r = subprocess.run([sys.executable, str(SCRIPTS / "check-journal-compose-liveness.py"), DAY],
                           input=self.dirty(), capture_output=True, text=True, encoding="utf-8")
        return r.returncode == 0

    def cleanup(self):
        _rmtree(self.home)  # git's object files are read-only; plain rmtree left them behind


class IncidentTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()

    def tearDown(self):
        self.f.cleanup()

    def test_incident_session_told_then_edit_committed_once_idle(self):
        """Acceptance 1: the writing session is told at its Stop; once it has been idle,
        the edit is committed to draft/<D> and pushed, and the compose liveness check
        passes. Before dev-env#1699 the Stop exited 0 and nothing ever committed it."""
        self.assertFalse(self.f.liveness_passes())
        rc, err = self.f.stop()
        self.assertEqual(rc, 2, err)
        self.assertIn(MANIFEST, err)
        self.assertIn(f"draft/{DAY}", err)
        # Claude Code appends housekeeping records after a Stop; they are not activity. This
        # is the sequence seen in a real transcript after a turn ended.
        for rec in ({"type": "system", "subtype": "stop_hook_summary"},
                    {"type": "system", "subtype": "subagent_file_changes"},
                    {"type": "data-flow-records"}, {"type": "queue-operation"},
                    {"type": "last-prompt"}, {"type": "custom-title", "title": "x"},
                    {"type": "api-request"}, {"type": "bridge-session"}):
            self.f.append(rec)
        self.f.age_record(MANIFEST, jl.LEFTOVER_IDLE_MINUTES + 1)
        out = self.f.commit_idle()
        self.assertIn("committed and pushed to draft/" + DAY, out)
        self.assertEqual(self.f.dirty(), "")
        self.assertTrue(self.f.liveness_passes())
        pushed = git(self.f.repo, "show", f"origin/draft/{DAY}:{MANIFEST}")
        self.assertIn('"input": 0', pushed)
        self.assertIsNone(jl.read_writer(MANIFEST, self.f.writers))

    def test_active_after_stop_not_touched(self):
        """Acceptance 2: a session that did anything after its Stop (a new prompt, or a
        mid-turn wait on a question) is active, however long ago that was."""
        self.f.stop()
        self.f.append({"type": "user", "message": {"content": "next prompt"}})
        self.f.age_record(MANIFEST, 600)
        head = git(self.f.repo, "rev-parse", "HEAD")
        self.assertIn("writer active", self.f.commit_idle())
        self.assertIn(MANIFEST, self.f.dirty())
        self.assertEqual(git(self.f.repo, "rev-parse", "HEAD"), head)

    def test_recent_stop_not_touched(self):
        """Acceptance 2: under LEFTOVER_IDLE_MINUTES since the Stop counts as active."""
        self.f.stop()
        self.f.age_record(MANIFEST, jl.LEFTOVER_IDLE_MINUTES - 1)
        self.f.commit_idle()
        self.assertIn(MANIFEST, self.f.dirty())

    def test_unknown_writer_not_touched(self):
        """Acceptance 2: no recorded writer means nothing is committed, moved or reported."""
        head = git(self.f.repo, "rev-parse", "HEAD")
        self.assertEqual(self.f.commit_idle(), "")
        self.assertIn(MANIFEST, self.f.dirty())
        self.assertEqual(git(self.f.repo, "rev-parse", "HEAD"), head)

    def test_unreadable_transcript_is_unknown(self):
        self.f.stop()
        self.f.age_record(MANIFEST, 600)
        self.f.transcript.unlink()
        self.assertIn("writer unknown", self.f.commit_idle())
        self.assertIn(MANIFEST, self.f.dirty())

    def test_other_branch_not_switched(self):
        """An idle edit is never carried to another branch: with the canonical on the next
        day's branch, the file and the branch stay as they are."""
        self.f.stop()
        self.f.age_record(MANIFEST, 600)
        git(self.f.repo, "checkout", "-q", "-b", "draft/2026-12-15")  # carries the edit
        self.assertIn("not draft/" + DAY, self.f.commit_idle())
        self.assertEqual(git(self.f.repo, "branch", "--show-current"), "draft/2026-12-15")
        self.assertIn(MANIFEST, self.f.dirty())

    def test_composed_day_left_alone(self):
        self.f.stop()
        self.f.age_record(MANIFEST, 600)
        # Compose the day on main from a separate worktree, as /journal-compose does.
        wt = self.f.home / "compose"
        git(self.f.repo, "worktree", "add", "-q", str(wt), "main")
        composed = wt / "sessions" / "lifting-logbook" / f"{DAY}-composed.md"
        composed.parent.mkdir(parents=True)
        composed.write_text("x\n", encoding="utf-8")
        git(wt, "add", "sessions")
        git(wt, "commit", "-q", "-m", "compose")
        git(wt, "push", "-q", "origin", "main")
        git(self.f.repo, "fetch", "-q", "origin")
        self.assertIn("already composed", self.f.commit_idle())
        self.assertIn(MANIFEST, self.f.dirty())

    def test_continuation_stop_records_but_does_not_block(self):
        """A continuation Stop (stop_hook_active) never blocks, but refreshes the record so
        activity during the continuation doesn't keep the writer active forever."""
        self.f.stop()
        self.f.append({"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}})
        rc, _err = self.f.stop(active=True)
        self.assertEqual(rc, 0)
        self.f.age_record(MANIFEST, jl.LEFTOVER_IDLE_MINUTES + 1)
        self.assertIn("committed", self.f.commit_idle())

    def test_another_sessions_file_does_not_block(self):
        """A dirty file this session never wrote is another session's: no block, no record."""
        git(self.f.repo, "checkout", "-q", "--", MANIFEST)
        self.f.write(OTHER, "# someone else\n")
        rc, err = self.f.stop()
        self.assertEqual(rc, 0, err)
        self.assertIsNone(jl.read_writer(OTHER, self.f.writers))

    def test_committed_edit_does_not_block(self):
        git(self.f.repo, "commit", "-q", "-m", "fix", "--", MANIFEST)
        rc, err = self.f.stop()
        self.assertEqual(rc, 0, err)


    def test_blocks_once_per_content(self):
        """A file left uncommitted blocks the Stop that first sees it, not every later Stop;
        a new edit blocks again."""
        self.assertEqual(self.f.stop()[0], 2)
        self.assertEqual(self.f.stop()[0], 0)
        self.f.session_write(MANIFEST, '{"stub": "b"}\n')
        self.assertEqual(self.f.stop()[0], 2)

    def test_off_branch_message_says_how_to_get_there(self):
        """With the canonical on another day's branch, the message says to check out the
        file's own branch, commit, and go back, and that the hook won't commit it."""
        git(self.f.repo, "checkout", "-q", "-b", "draft/2026-12-15")
        rc, err = self.f.stop()
        self.assertEqual(rc, 2, err)
        self.assertIn(f"checkout draft/{DAY}", err)
        self.assertIn("checkout draft/2026-12-15", err)
        self.assertIn("NOT be committed automatically", err)

    def test_later_content_by_another_session_not_claimed(self):
        """A file this session wrote earlier, then changed by someone else afterwards, is not
        this session's: no block, no record (review finding: stale ownership)."""
        later = time.time() + 600
        os.utime(self.f.repo / MANIFEST, (later, later))
        rc, err = self.f.stop()
        self.assertEqual(rc, 0, err)
        self.assertIsNone(jl.read_writer(MANIFEST, self.f.writers))

    def test_content_changed_after_stop_not_committed(self):
        """Another session rewrites the file after this one's Stop: the recorded hash no
        longer matches, so the idle commit leaves it."""
        self.f.stop()
        self.f.write(MANIFEST, '{"stub": "someone else"}\n')
        self.f.age_record(MANIFEST, 600)
        self.assertIn("changed since its writer's Stop", self.f.commit_idle())
        self.assertIn(MANIFEST, self.f.dirty())

    def test_staged_unrelated_file_not_swept_in(self):
        self.f.write(OTHER, "# someone else, staged\n")
        git(self.f.repo, "add", OTHER)
        self.f.stop()
        self.f.age_record(MANIFEST, 600)
        self.assertIn("committed and pushed to draft/" + DAY, self.f.commit_idle())
        self.assertEqual(git(self.f.repo, "show", "--name-only", "--format=", "HEAD"), MANIFEST)
        self.assertIn(f"A  {OTHER}", self.f.dirty())

    def test_merge_in_progress_not_committed(self):
        self.f.stop()
        self.f.age_record(MANIFEST, 600)
        git_dir = Path(git(self.f.repo, "rev-parse", "--absolute-git-dir"))
        (git_dir / "MERGE_HEAD").write_text(git(self.f.repo, "rev-parse", "HEAD") + "\n")
        self.assertIn("in progress", self.f.commit_idle())
        self.assertIn(MANIFEST, self.f.dirty())

    def test_subagent_activity_keeps_writer_active(self):
        self.f.stop()
        self.f.age_record(MANIFEST, 600)
        sub = self.f.transcript.with_suffix("") / "subagents" / "agent-a1.jsonl"
        self.f.append({"type": "assistant", "message": {"content": []}}, sub)
        self.assertIn("writer active", self.f.commit_idle())
        self.assertIn(MANIFEST, self.f.dirty())

    def test_subagent_write_is_claimed(self):
        """A file written only by the session's subagent is the session's to commit."""
        git(self.f.repo, "checkout", "-q", "--", MANIFEST)
        sub = self.f.transcript.with_suffix("") / "subagents" / "agent-a1.jsonl"
        self.f.session_write(STUB, "# subagent edit\n", transcript=sub)
        rc, err = self.f.stop()
        self.assertEqual(rc, 2, err)
        self.assertIn(STUB, err)

    def test_deleted_branch_not_recreated(self):
        """A draft branch deleted on origin (its compose merged) is not pushed back."""
        self.f.stop()
        self.f.age_record(MANIFEST, 600)
        git(self.f.repo, "push", "-q", "origin", "--delete", f"draft/{DAY}")
        out = self.f.commit_idle()
        self.assertIn("no longer exists on origin", out)
        self.assertEqual(git(self.f.repo, "ls-remote", "origin", f"refs/heads/draft/{DAY}"), "")

    def test_unreachable_origin_reported(self):
        self.f.stop()
        self.f.age_record(MANIFEST, 600)
        git(self.f.repo, "remote", "set-url", "origin", str(self.f.home / "missing.git"))
        out = self.f.commit_idle()
        self.assertIn("committed to draft/" + DAY, out)
        self.assertIn("origin unreachable", out)


class PureTests(unittest.TestCase):
    def test_dirty_dated_files(self):
        porcelain = "\n".join([
            f" M {MANIFEST}",
            f"?? {STUB}",
            f" D {OTHER}",
            "R  sessions/a/2026-12-14_000000.stub.md -> sessions/a/2026-12-15_000000.stub.md",
            " M README.md",
            " M sessions/lifting-logbook/open-prs/12.json",
            "UU sessions/a/2026-12-14_000001.stub.md",
            "AA sessions/a/2026-12-14_000002.stub.md",
        ])
        self.assertEqual(jl.dirty_dated_files(porcelain), [MANIFEST, STUB])

    def test_relative_path_ignores_case_and_separators(self):
        root = Path("C:/Users/x/Git/engineering-journal")
        self.assertEqual(jl.relative_journal_path(
            "c:\\users\\x\\git\\engineering-journal\\sessions\\p\\a.md", root), "sessions/p/a.md")
        self.assertIsNone(jl.relative_journal_path("C:/Users/x/Git/other/sessions/p/a.md", root))

    def test_writer_state_without_record(self):
        self.assertEqual(jl.writer_state(None, time.time()), "unknown")
        self.assertEqual(jl.writer_state({"transcript": "x"}, time.time()), "unknown")


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1] + sys.argv[1:], verbosity=2)
