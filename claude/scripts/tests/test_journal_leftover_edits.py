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
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import _journal_leftover as jl  # noqa: E402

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


class Fixture:
    """A fake HOME holding a bare origin, the canonical clone at ~/Git/engineering-journal on
    draft/<DAY> with a committed manifest, and the writing session's transcript."""

    def __init__(self):
        self.home = Path(tempfile.mkdtemp(prefix="leftover-"))
        self.origin = self.home / "origin.git"
        self.repo = self.home / "Git" / "engineering-journal"
        self.writers = self.home / ".claude" / "scratch" / "journal-writers"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.repo)], check=True,
                       capture_output=True)
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        git(self.repo, "checkout", "-q", "-b", "main")
        self.write("README.md", "journal\n")
        git(self.repo, "add", "README.md")
        git(self.repo, "commit", "-q", "-m", "init")
        git(self.repo, "push", "-q", "origin", "main")
        git(self.repo, "checkout", "-q", "-b", f"draft/{DAY}")
        self.write(MANIFEST, '{"stub": "a", "tokens": null}\n')
        self.write(STUB, "# stub\n")
        git(self.repo, "add", MANIFEST, STUB)
        git(self.repo, "commit", "-q", "-m", f"draft: {DAY} session 1")
        git(self.repo, "push", "-q", "-u", "origin", f"draft/{DAY}")
        git(self.repo, "fetch", "-q", "origin")
        self.transcript = self.home / ".claude" / "projects" / "C--proj" / f"{SID}.jsonl"
        self.transcript.parent.mkdir(parents=True)
        # The session wrote the manifest with Write, then rewrote it with Edit.
        self.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Write",
             "input": {"file_path": str(self.repo / MANIFEST).replace("/", "\\")}}]}})
        self.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t2", "name": "Edit",
             "input": {"file_path": (self.repo / MANIFEST).as_posix()}}]}})
        # The rewrite left uncommitted, as in the incident.
        self.write(MANIFEST, '{"stub": "a", "tokens": {"input": 0}}\n')

    def env(self):
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        env.pop("DEV_ENV_JOURNAL_PATH", None)
        env.pop("JOURNAL_WRITERS_DIR", None)
        env["HOOK_HEARTBEAT_DIR_OVERRIDE"] = str(self.home / "heartbeat")
        return env

    def write(self, rel, text):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")

    def append(self, record):
        with open(self.transcript, "a", encoding="utf-8") as fh:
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
        shutil.rmtree(self.home, ignore_errors=True)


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
        # Claude Code appends housekeeping records after a Stop; they are not activity.
        self.f.append({"type": "system", "subtype": "stop_hook_summary"})
        self.f.append({"type": "custom-title", "title": "x"})
        self.f.age_record(MANIFEST, jl.LEFTOVER_IDLE_MINUTES + 1)
        out = self.f.commit_idle()
        self.assertIn("committed to draft/" + DAY, out)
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


class PureTests(unittest.TestCase):
    def test_dirty_dated_files(self):
        porcelain = "\n".join([
            f" M {MANIFEST}",
            f"?? {STUB}",
            f" D {OTHER}",
            "R  sessions/a/2026-12-14_000000.stub.md -> sessions/a/2026-12-15_000000.stub.md",
            " M README.md",
            " M sessions/lifting-logbook/open-prs/12.json",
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
