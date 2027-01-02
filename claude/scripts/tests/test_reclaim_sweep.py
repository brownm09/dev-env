#!/usr/bin/env python3
"""Tests for _reclaim_sweep.py, the sweep every memory check triggers (dev-env#1881, ADR-188).

Required when changing claude/scripts/_reclaim_sweep.py, any script that reads the machine's memory, or the Reclaim line in claude/skills/workstreams/SKILL.md.
Run: py -3 claude/scripts/tests/test_reclaim_sweep.py

CORPUS is the calibration set (ADR-144): every known-good case must be kept and every known-bad
case found, and the hit rates are printed. The real-process tests stop only children they started:
``OwnChildren`` hides every other process from the sweep and refuses to stop one. The caller test
fails when a file that reads the machine's memory is neither wired to the sweep nor exempt.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ["CLAUDE_RECLAIM_SWEEP"] = "off"  # a test must never sweep the real machine
SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "tests"))
import _reclaim_sweep as rs  # noqa: E402
from _heartbeat_isolation import isolate_heartbeat  # noqa: E402

isolate_heartbeat()

ARCHIVED = "local_aaaaaaaa-0000-0000-0000-000000000001"
LIVE = "local_bbbbbbbb-0000-0000-0000-000000000002"
ENDED = "local_cccccccc-0000-0000-0000-000000000003"
MISSING = "local_dddddddd-0000-0000-0000-000000000004"
RECORDS = {ARCHIVED: {"isArchived": True, "title": "Done"}, LIVE: {"isArchived": False}, ENDED: {"isArchived": False}}
NOW = 1_800_000_000.0
NODE = '"C:\\Program Files\\nodejs\\node.exe" node_modules/expo/bin/cli start --port 8081'


def proc(pid, name="node.exe", owner=ARCHIVED, ppid=1, cmd=NODE, cwd="", created=None, mb=100):
    return {"pid": pid, "ppid": ppid, "name": name, "cmd": cmd, "cwd": cwd, "mb": mb,
            "created": 1000 + pid if created is None else created,
            "owner": {"CLAUDE_CODE_HOST_SESSION_ID": owner, "CLAUDE_CODE_SESSION_ID": "s-" + owner[6:14]} if owner else {}}


A, B = (b"\x7f\0\0\1", 8081), (b"\x7f\0\0\1", 50000)
CONNECTED = ({(8081, 10)}, [(A, B, 10), (B, A, 99)])
SELF_CONNECTED = ({(8081, 10)}, [(A, B, 10), (B, A, 11)])

# (name, processes, extra judge arguments). Pid 10 is the process under test.
KNOWN_BAD = [
    ("orphaned dev server", [proc(10)], {}),
    ("python job whose launcher is gone", [proc(10, "py.exe", cmd="py.exe -3 job.py", cwd="C:\\Windows"),
                                            proc(11, "python.exe", ppid=10, cmd="python.exe job.py")], {}),
    ("shell loop", [proc(10, "bash.exe", cmd='bash.exe -c "while :; do sleep 60; done"'),
                    proc(11, "sleep.exe", ppid=10, cmd="sleep.exe 60")], {}),
    ("test runner behind cmd, run in band", [proc(10, "cmd.exe", cmd="cmd.exe /d /s /c jest -i"),
                                             proc(11, ppid=10, cmd="node.exe jest.js -i")], {}),
    ("command in a shell at a path with a space", [proc(10, "bash.exe", cmd='"C:\\Program Files\\Git\\bin\\bash.exe" -lc "npm run dev"')], {}),
    ("under the app's own process", [proc(5, "claude.exe", owner="", cmd="claude.exe"), proc(10, ppid=5)], {}),
    ("PowerShell script with a policy", [proc(10, "powershell.exe", cmd='powershell.exe -nop -ExecutionPolicy Bypass -File "C:\\a b\\x.ps1"')], {}),
    ("PowerShell command", [proc(10, "pwsh.exe", cmd="pwsh.exe -NoProfile -NonInteractive -Command npm run dev")], {}),
    ("test run that held a test slot", [proc(10, "python.exe", cmd="python.exe C:/Users/x/.claude/scripts/test-slot.py -- npm test")], {}),
    ("server only its own child is connected to", [proc(10), proc(11, ppid=10)], {"connections": SELF_CONNECTED}),
    ("child with no owner of its own, known by its parent", [
        proc(10), proc(11, "esbuild.exe", owner="", ppid=10, cmd="esbuild.exe --service")], {}),
    ("headless browser with a console host", [proc(10, "chrome-headless-shell.exe", cmd="chrome-headless-shell.exe --x"),
                                              proc(11, "conhost.exe", ppid=10, cmd="")], {}),
]
KNOWN_GOOD = [
    ("process of an open session", [proc(10, owner=LIVE)], {}),
    ("detached job of an open session, parent gone", [proc(10, owner=LIVE, ppid=77)], {}),
    ("process the owner started", [proc(10, owner="")], {}),
    ("session ended but not archived", [proc(10, owner=ENDED)], {}),
    ("session whose record can't be read", [proc(10, owner=MISSING)], {}),
    ("emulator", [proc(10, "qemu-system-x86_64-headless.exe", cmd="qemu -avd pixel_8_api_36")], {}),
    ("shell that started an emulator", [proc(10, "bash.exe", cmd='bash.exe -c "emulator -avd x"'),
                                        proc(11, "emulator.exe", ppid=10, cmd="emulator.exe -avd x")], {}),
    ("adb server", [proc(10, "adb.exe", cmd="adb -L tcp:5037 fork-server server")], {}),
    ("Docker", [proc(10, "docker.exe", cmd="docker.exe run x")], {}),
    ("Gradle daemon", [proc(10, "java.exe", cmd="java.exe GradleDaemon")], {}),
    ("desktop app a session opened", [proc(10, "Obsidian.exe", cmd="Obsidian.exe")], {}),
    ("headless claude run", [proc(10, "cmd.exe", cmd="cmd.exe /c claude -p x"), proc(11, "claude.exe", ppid=10, cmd="claude.exe -p x")], {}),
    ("machine-wide helper", [proc(10, "pythonw.exe", cmd="pythonw.exe C:\\Users\\x\\Git\\dev-env\\claude\\scripts\\awake-blocker.py --watcher")], {}),
    ("helper by relative path", [proc(10, "python.exe", cmd="python.exe claude/scripts/awake-blocker.py --watcher")], {}),
    ("Switchyard run", [proc(10, cmd="node.exe C:\\Users\\x\\Git\\switchyard\\dist\\cli.js run")], {}),
    ("window open", [proc(10, "python.exe", cmd="python.exe app.py")], {"windows": {10}}),
    ("interactive shell", [proc(10, "powershell.exe", cmd="powershell.exe -NoProfile -NoExit -Command x")], {}),
    ("bare shell", [proc(10, "powershell.exe", cmd="powershell.exe")], {}),
    ("login shell", [proc(10, "bash.exe", cmd="bash.exe --login -i")], {}),
    ("bare shell at a path with a space", [proc(10, "bash.exe", cmd='"C:\\Program Files\\Git\\bin\\bash.exe"')], {}),
    ("bare PowerShell 7", [proc(10, "pwsh.exe", cmd='"C:\\Program Files\\PowerShell\\7\\pwsh.exe"')], {}),
    ("PowerShell with options only", [proc(10, "powershell.exe", cmd="powershell.exe -NoLogo")], {}),
    ("PowerShell with a policy only", [proc(10, "powershell.exe", cmd="powershell.exe -ExecutionPolicy Bypass")], {}),
    ("login shell, options joined", [proc(10, "bash.exe", cmd="bash.exe -li")], {}),
    ("login shell, options joined the other way", [proc(10, "bash.exe", cmd="bash.exe -il")], {}),
    ("cmd kept open", [proc(10, "cmd.exe", cmd="cmd.exe /d /k npm run dev")], {}),
    ("cmd kept open, its command has a /c", [proc(10, "cmd.exe", cmd="cmd.exe /k findstr /c:x log.txt")], {}),
    ("interactive shell given a command", [proc(10, "bash.exe", cmd='bash.exe -ic "npm run dev"')], {}),
    ("under a running shell with no readable owner", [proc(5, "bash.exe", owner="", cmd="bash.exe deploy.sh"), proc(10, ppid=5)], {}),
    ("under a running terminal with no readable owner", [proc(5, "mintty.exe", owner="", cmd="mintty.exe"), proc(10, ppid=5)], {"windows": {5}}),
    ("on another desktop", [dict(proc(10), elsewhere=True)], {}),
    ("PowerShell kept open with a slash", [proc(10, "powershell.exe", cmd="powershell.exe /NoExit -Command x")], {}),
    ("PowerShell with an option not known", [proc(10, "powershell.exe", cmd="powershell.exe -PSConsoleFile x -Command y")], {}),
    ("PowerShell reading typed commands", [proc(10, "powershell.exe", cmd="powershell.exe -NoProfile -Command -")], {}),
    ("bash with a plus option", [proc(10, "bash.exe", cmd="bash.exe +O extglob")], {}),
    ("open session with its own id run through node", [
        proc(10, "bash.exe", cmd='bash.exe -c "claude -p x"'), proc(11, ppid=10, cmd="node.exe cli.js -p x")],
     {"live": [{"hostSessionId": None, "sessionId": "other", "pid": 11, "cwd": ""}]}),
    ("leftover test run doing this sweep", [proc(10, "bash.exe", cmd='bash.exe -c "test-slot.py -- npm test"'),
                                            proc(os.getpid(), "python.exe", ppid=10, cmd="python.exe test-slot.py")], {}),
    ("server something is connected to", [proc(10)], {"connections": CONNECTED}),
    ("folder an open session works in", [proc(10, cwd="<checkout>\\apps\\mobile")], {"live_cwd": "<checkout>"}),
    ("folder an open session's process works in", [proc(10, cwd="<checkout>"), proc(20, owner=LIVE, cwd="<checkout>\\x")], {}),
    ("open session's process in the family", [proc(10), proc(11, owner=LIVE, ppid=10)], {}),
    ("another ended session's process in the family", [proc(10), proc(11, owner=ENDED, ppid=10)], {}),
    ("command line unreadable", [proc(10, cmd="")], {}),
    ("unreadable child", [proc(10), proc(11, owner="", ppid=10, cmd="")], {}),
]


def judge(procs, connections=(set(), []), windows=frozenset(), live_cwd="", records=RECORDS, live=None):
    live = [{"hostSessionId": LIVE, "sessionId": "live", "cwd": live_cwd, "status": "busy"}] if live is None else live
    return rs.judge({p["pid"]: p for p in procs}, live, records.get, connections, windows, NOW)


def stopped(groups):
    return {p["pid"] for item in groups["stop"] for p in item["members"]}


class Corpus(unittest.TestCase):
    """The calibration corpus, with hit rates."""

    def run_case(self, procs, extra):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".git").mkdir()
            procs = [dict(p, cwd=p["cwd"].replace("<checkout>", tmp)) for p in procs]
            extra = {k: v.replace("<checkout>", tmp) if isinstance(v, str) else v for k, v in extra.items()}
            return judge(procs, **extra)

    def test_every_known_good_case_is_kept(self):
        wrong = [name for name, procs, extra in KNOWN_GOOD if stopped(self.run_case(procs, extra))]
        print(f"calibration: known-good kept {len(KNOWN_GOOD) - len(wrong)}/{len(KNOWN_GOOD)}")
        self.assertEqual(wrong, [])

    def test_every_known_bad_case_is_found(self):
        missed = [name for name, procs, extra in KNOWN_BAD
                  if not {p["pid"] for p in procs if p["owner"]} <= stopped(self.run_case(procs, extra))]
        print(f"calibration: known-bad found {len(KNOWN_BAD) - len(missed)}/{len(KNOWN_BAD)}")
        self.assertEqual(missed, [])

    def test_an_unowned_member_of_a_group_is_not_also_counted_as_unowned(self):
        groups = judge([proc(10), proc(11, "esbuild.exe", owner="", ppid=10, cmd="esbuild.exe --service"), proc(12, owner="")])
        self.assertEqual((stopped(groups), groups["unowned"]["processes"]), ({10, 11}, 1))

    def test_an_ended_session_is_reported_with_its_reason(self):
        for owner, why in ((ENDED, "isn't archived"), (MISSING, "can't be read")):
            self.assertIn(why, judge([proc(10, owner=owner)])["ended"][0]["why"])

    def test_a_reused_parent_id_makes_no_family(self):
        # Pid 20 is younger than its "child" 10: the real parent is gone and its id was reused.
        groups = judge([proc(20, created=5000), proc(10, owner="", ppid=20, created=10)])
        self.assertEqual(stopped(groups), {20})

    def test_parents_are_listed_before_children(self):
        procs = [proc(12, ppid=11), proc(11, "cmd.exe", ppid=10, cmd="cmd.exe /c x"), proc(10, "bash.exe", cmd="bash.exe -c x")]
        for i, p in enumerate(sorted(procs, key=lambda p: p["pid"])):
            p["created"] = i + 1
        self.assertEqual([p["pid"] for p in judge(procs)["stop"][0]["members"]], [10, 11, 12])

    def test_idle_open_sessions_are_counted_not_stopped(self):
        live = [{"hostSessionId": LIVE, "sessionId": "x", "status": "idle", "updatedAt": (NOW - 3 * 3600) * 1000}]
        groups = judge([proc(10, "claude.exe", owner=LIVE, mb=300)], live=live)
        self.assertEqual((groups["idle"], stopped(groups)), ({"sessions": 1, "mb": 300}, set()))


class ReadingSessions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def entry(self, pid, text):
        (self.root / f"{pid}.json").write_text(text, encoding="utf-8")

    def test_only_a_running_process_with_the_same_start_is_live(self):
        self.entry(10, json.dumps({"procStart": "1010", "sessionId": "a"}))
        self.entry(11, json.dumps({"procStart": "9", "sessionId": "id reused"}))
        self.entry(12, json.dumps({"procStart": "1012", "sessionId": "exited"}))
        live = rs.read_live({10: proc(10, "claude.exe"), 11: proc(11)}, self.root)
        self.assertEqual([e["sessionId"] for e in live], ["a"])

    def test_an_unreadable_entry_of_a_running_session_stops_the_sweep(self):
        self.entry(10, "{")
        with self.assertRaises(OSError):
            rs.read_live({10: proc(10, "claude.exe")}, self.root)
        with self.assertRaises(OSError):  # whatever the process is called
            rs.read_live({10: proc(10)}, self.root)
        younger = int((time.time() + 60 + 11644473600) * 1e7)
        self.assertEqual(rs.read_live({10: proc(10, created=younger)}, self.root), [])  # the id was reused
        gone = mock.Mock(glob=lambda _: [self.root / "absent" / "10.json"])  # listed, then deleted as its session exited
        self.assertEqual(rs.read_live({10: dict(proc(10), created=None)}, gone), [])

    def test_no_registry_stops_the_sweep(self):
        with self.assertRaises(OSError):
            rs.read_live({}, self.root / "absent")

    def test_a_record_is_read_by_id_and_a_bad_id_or_file_is_none(self):
        folder = self.root / "pkg" / "claude-code-sessions" / "acct" / "org"
        folder.mkdir(parents=True)
        (folder / f"{ARCHIVED}.json").write_text('{"isArchived": true}', encoding="utf-8")
        (folder / f"{LIVE}.json").write_text("{", encoding="utf-8")
        self.assertEqual(rs.read_record(ARCHIVED, self.root), {"isArchived": True})
        for bad in (LIVE, ENDED, "", "local_*", "../x"):
            self.assertIsNone(rs.read_record(bad, self.root), bad)


class Line(unittest.TestCase):
    ROW = {"ts": NOW, "stopped": [], "gave_back_mb": 0, "kept": [], "ended": [], "idle": {"sessions": 0, "mb": 0}}

    def test_forms(self):
        gave = dict(self.ROW, gave_back_mb=1500, stopped=[{"result": "stopped", "session": "a"}] * 2 + [{"result": "process id reused", "session": "b"}])
        self.assertIn("gave back 1.5 GB from 2 processes of 1 archived session", rs.status_line([gave]))
        quiet = dict(self.ROW, idle={"sessions": 6, "mb": 1741}, ended=[{"mb": 80}], kept=[{"mb": 30}, {"mb": 10}])
        line = rs.status_line([quiet, gave])
        self.assertIn("gave back nothing this time (last: 1.5 GB at ", line)
        self.assertIn("40 MB of archived sessions left running, as something may be using it · 80 MB left running by ended sessions not known to be archived", line)
        self.assertTrue(line.endswith(" · to list what was left running: py -3 ~/.claude/scripts/_reclaim_sweep.py --dry-run"), line)
        stuck = dict(self.ROW, stopped=[{"result": "still exiting", "session": "a"}, {"result": "already gone", "session": "a"}])
        self.assertIn("gave back nothing this time · 1 process not stopped (still exiting; see Documents\\LOGS\\reclaim-sweep.jsonl)", rs.status_line([stuck]))
        self.assertIn("6 open sessions idle 2+ h hold 1.7 GB (archiving needs your yes: /housekeeping sessions --all)", line)
        self.assertIn("could be given back, but stopping is turned off (by the file ", rs.status_line([dict(self.ROW, would_stop_mb=90)]))

    def test_a_label_shows_only_a_script_name(self):
        self.assertEqual(rs.label(proc(1, cmd="node.exe C:/x/server.mjs --token=abc")), "node.exe (server.mjs)")
        self.assertEqual(rs.label(proc(1, cmd="node.exe --token=abc")), "node.exe")

    def test_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            self.assertEqual(rs.mode({}, state), "stop")
            for text, want in (('{"mode": "report"}', "report"), ('{"mode": "off"}', "off"), ("{", "report"), ('{"mode": "x"}', "report")):
                (state / "config.json").write_text(text, encoding="utf-8")
                self.assertEqual(rs.mode({}, state), want, text)
            self.assertEqual(rs.mode({rs.MODE_ENV: "off"}, state), "off")

    def test_a_full_log_is_renamed_and_still_read(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(rs, "LOG_CAP_BYTES", 10):
            log = Path(tmp) / "reclaim-sweep.jsonl"
            for ts in (1, 2, 3):
                rs.append(log, {"ts": ts})
            self.assertEqual([r["ts"] for r in rs.history(log)], [3, 2])
            self.assertEqual(len(list(log.parent.iterdir())), 3)  # nothing is overwritten

    def test_the_skill_shows_the_line(self):
        text = (REPO / "claude" / "skills" / "workstreams" / "SKILL.md").read_text(encoding="utf-8")
        example = text[text.index("Rendered example from the Step 1 file"):]
        self.assertRegex(example, r"\nHost: .*\nReclaim \(swept \d\d:\d\d\): gave back .*\nKernel: ")
        self.assertIn("_reclaim_sweep.py --caller", text)


@unittest.skipUnless(os.name == "nt", "Windows only: the sweep reads Win32 process tables")
class RealProcesses(unittest.TestCase):
    """End to end on children this test starts, with a session registry and app records of its own."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.children = children = []

        class OwnChildren(rs._Native):
            def sees_desktop(self):
                return True  # a CI runner may be a service; these children open no window

            def processes(self):
                everything, mine = super().processes(), {c.pid for c in children}
                # This process stands in for an open session's claude.exe; its real owner is hidden.
                return {os.getpid(): dict(everything[os.getpid()], owner={}, name="claude.exe"),
                        **{pid: p for pid, p in everything.items() if pid in mine}}

            def stop(self, procs):
                assert {p["pid"] for p in procs} <= {c.pid for c in children}, "the test may stop only its own children"
                return super().stop(procs)

        self.native = OwnChildren()
        patience = mock.patch.object(rs, "EXIT_WAIT_MS", 30_000)  # a loaded CI runner is slow
        patience.start()
        self.addCleanup(patience.stop)
        sessions, records = self.root / "sessions", self.root / "app" / "pkg" / "claude-code-sessions" / "a" / "o"
        sessions.mkdir()
        records.mkdir(parents=True)
        me = rs._Native()._details(os.getpid())
        (sessions / f"{os.getpid()}.json").write_text(json.dumps(
            {"procStart": str(me["created"]), "sessionId": "x", "hostSessionId": LIVE, "cwd": "", "status": "busy"}), encoding="utf-8")
        for host, record in RECORDS.items():
            (records / f"{host}.json").write_text(json.dumps(record), encoding="utf-8")
        self.records = records
        self.roots = {"sessions_dir": sessions, "app_root": self.root / "app"}
        self.log = self.root / "logs" / "reclaim-sweep.jsonl"
        self.addCleanup(self.end_children)
        self.child(LIVE)

    def end_children(self):
        for c in self.children:
            if c.poll() is None:
                c.kill()
            c.wait(10)
            for stream in (c.stdout, c.stdin):
                if stream:
                    stream.close()

    def child(self, owner, code=""):
        env = dict(os.environ, CLAUDE_CODE_HOST_SESSION_ID=owner, CLAUDE_CODE_SESSION_ID="s-" + owner[6:14])
        c = subprocess.Popen([sys.executable, "-c", code + "\nprint('up', flush=True)\nimport time; time.sleep(120)"],
                             env=env, cwd=self.root, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
        self.children.append(c)
        limit = threading.Timer(60, c.kill)
        limit.start()
        up = c.stdout.readline()
        limit.cancel()
        self.assertEqual(up.strip(), b"up")
        return c

    def sweep(self, **kw):
        kw.setdefault("run_mode", "stop")
        return rs.sweep("test", self.log, now=time.time(), native=self.native, **self.roots, **kw)

    def test_only_the_archived_sessions_process_is_stopped_and_it_is_logged(self):
        self.child(ENDED)
        archived = self.child(ARCHIVED)
        readings = iter([(8000, 32000), (8800, 32000)])
        row, _ = self.sweep(memory=lambda: next(readings))
        archived.wait(10)
        self.assertEqual([c.poll() is None for c in self.children], [True, True, False])
        logged = json.loads(self.log.read_text(encoding="utf-8"))
        self.assertEqual(logged, row)
        self.assertEqual((logged["used_pct_before"], logged["used_pct_after"], logged["caller"]), (75.0, 72.5, "test"))
        self.assertEqual([(r["pid"], r["why"], r["result"]) for r in logged["stopped"]],
                         [(archived.pid, "its session is archived", "stopped")])
        self.assertGreater(logged["gave_back_mb"], 0)

    def test_report_mode_and_dry_run_stop_nothing(self):
        c = self.child(ARCHIVED)
        row, groups = self.sweep(run_mode="report")
        self.assertIsNone(c.poll())
        self.assertEqual(row["stopped"], [])
        text = rs.dry_run_text(groups)
        self.assertIn(f"pid {c.pid}", text)
        self.assertIn(ARCHIVED, text)

    def test_a_reused_process_id_is_left_alone(self):
        c = self.child(ARCHIVED)
        listed = self.native.processes()[c.pid]
        self.assertEqual(self.native.stop([dict(listed, created=listed["created"] - 1)]), ["process id reused"])
        self.assertIsNone(c.poll())
        other = self.child(ARCHIVED)
        self.assertEqual(self.native.stop([listed, self.native.processes()[other.pid]]), ["stopped", "stopped"])

    def test_a_process_that_exited_by_itself_is_already_gone(self):
        c = self.child(ARCHIVED)
        listed = self.native.processes()[c.pid]
        c.kill()  # `c` keeps a handle, so the id still opens
        c.wait(10)
        self.assertEqual(self.native.stop([listed]), ["already gone"])

    def test_a_stop_is_logged_when_memory_cannot_be_read_again(self):
        c = self.child(ARCHIVED)
        readings = iter([(8000, 32000)])

        def memory():
            try:
                return next(readings)
            except StopIteration:
                raise OSError("memory unread") from None
        self.assertIn("gave back", self.trigger(memory=memory))
        logged = json.loads(self.log.read_text(encoding="utf-8"))
        self.assertEqual(([r["pid"] for r in logged["stopped"]], logged["used_pct_after"]), ([c.pid], None))

    def test_a_shell_that_cannot_see_the_desktop_stops_nothing(self):
        c = self.child(ARCHIVED)
        with mock.patch.object(self.native, "sees_desktop", return_value=False):
            self.assertIn("not swept (this shell can't see", self.trigger())
        self.assertIsNone(c.poll())

    def test_a_program_in_windows_terminal_counts_as_having_a_window(self):
        kinds = {1: ("CASCADIA_HOSTING_WINDOW_CLASS", True, 501), 2: ("PseudoConsoleWindow", False, 502), 3: ("Other", False, 503)}

        class User32:
            def EnumWindows(self, each, _):
                return all(each(h, 0) for h in kinds)

            def GetClassNameW(self, hwnd, buf, _):
                buf.value = kinds[hwnd][0]

            def IsWindowVisible(self, hwnd):
                return kinds[hwnd][1]

            def GetWindowThreadProcessId(self, hwnd, pid):
                pid._obj.value = kinds[hwnd][2]
        native = rs._Native()
        native.u = User32()
        self.assertEqual(native.windows(), {501, 502})

    def test_a_session_opened_again_since_the_scan_is_left_alone(self):
        c = self.child(ARCHIVED)
        groups = rs.scan(self.native, **self.roots)
        (self.records / f"{ARCHIVED}.json").write_text('{"isArchived": false}', encoding="utf-8")
        rows = rs.stop_all(self.native, groups["stop"], **self.roots)
        self.assertEqual([r["result"] for r in rows], ["its session was opened again"])
        self.assertIsNone(c.poll())

    def test_a_server_is_kept_while_something_is_connected(self):
        c = self.child(ARCHIVED, "import socket; s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(); open('port', 'w').write(str(s.getsockname()[1]))")
        with socket.create_connection(("127.0.0.1", int((self.root / "port").read_text())), timeout=5):
            self.sweep()
            self.assertIsNone(c.poll())
        deadline = time.time() + 20
        while c.poll() is None and time.time() < deadline:
            self.sweep()
            time.sleep(0.2)
        self.assertIsNotNone(c.poll())

    def test_unreadable_owners_stop_the_sweep(self):
        with mock.patch.object(rs, "OWNER_VARS", ()), self.assertRaisesRegex(OSError, "couldn't read which session started each process"):
            rs.scan(self.native, **self.roots)

    def trigger(self, **kw):
        with mock.patch.dict(os.environ, {rs.MODE_ENV: "stop"}):
            return rs.trigger("test", log=self.log, native=self.native, **self.roots, **kw)

    def test_a_second_trigger_within_the_window_reuses_the_first(self):
        now = time.time()
        first = self.trigger(now=now)
        self.assertEqual(self.trigger(now=now + rs.REPEAT_SECONDS - 1), first)
        self.assertEqual(len(list(rs.history(self.log))), 1)
        self.trigger(now=now + rs.REPEAT_SECONDS + 1)
        self.assertEqual(len(list(rs.history(self.log))), 2)

    def test_a_stop_that_cannot_be_logged_still_shows_on_the_line(self):
        c = self.child(ARCHIVED)
        with mock.patch.object(rs, "append", side_effect=OSError("disk full")):
            self.assertIn("gave back", self.trigger())
        c.wait(10)
        self.assertIn(f'"pid": {c.pid}', self.log.with_name("reclaim-sweep-errors.log").read_text(encoding="utf-8"))

    def test_a_fault_never_reaches_the_memory_check(self):
        with mock.patch.object(self.native, "processes", side_effect=OSError("boom")):
            self.assertEqual(self.trigger(), "Reclaim: not swept (boom); the memory reading still counts")
        self.assertIn("boom", self.log.with_name("reclaim-sweep-errors.log").read_text(encoding="utf-8"))


# Every file under claude/ that reads the machine's memory: how it triggers the sweep, or why not.
# It matches spellings, so a new way to read memory, or a second read in a wired file, can pass it.
READS_MEMORY = re.compile(r"GlobalMemoryStatusEx|FreePhysicalMemory|\bavailable_memory_gb\b|\bfree_memory_mb\b|virtual_memory"
                          r"|Available MBytes|PerfOS_Memory|/proc/meminfo|\bfreemem\(|\bsysteminfo\b|\bfree -[bkmgh]\b")
SPELLINGS = ("k.GlobalMemoryStatusEx(x)", "(Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory", "READ = _test_slot.available_memory_gb",
             "from psutil import virtual_memory as vm", r"Get-Counter '\Memory\Available MBytes'", "Win32_PerfFormattedData_PerfOS_Memory",
             "open('/proc/meminfo')", "os.freemem()", "systeminfo | findstr Memory", "free -m", "free -h")
CALLERS = {"scripts/memory-trend.py", "scripts/throughput-check.py", "scripts/_test_slot.py", "skills/workstreams/SKILL.md"}
EXEMPT = {
    "scripts/_docker_lifecycle.py": "writes free memory into a repair's log line while Docker hangs; decides nothing",
    "scripts/_reclaim_sweep.py": "the sweep itself",
    "scripts/run-hook-tests.py": "decides how many files to run at once, inside a test slot that has just swept",
}


def _load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class EveryMemoryCheckSweeps(unittest.TestCase):
    def test_every_known_spelling_is_matched(self):
        self.assertEqual([s for s in SPELLINGS if not READS_MEMORY.search(s)], [])

    def test_no_memory_check_is_missing(self):
        found = set()
        for path in (REPO / "claude").rglob("*"):
            rel = path.relative_to(REPO / "claude").as_posix()
            if path.is_file() and path.suffix in ("", ".py", ".ps1", ".sh", ".md", ".js", ".mjs", ".ts") and "/tests/" not in rel and \
                    READS_MEMORY.search(path.read_text(encoding="utf-8", errors="replace")):
                found.add(rel)
        self.assertEqual(found, CALLERS | set(EXEMPT), "wire a new memory check to _reclaim_sweep.trigger, or exempt it with a reason")
        for rel in CALLERS:
            self.assertRegex((REPO / "claude" / rel).read_text(encoding="utf-8"), r"_reclaim_sweep(\.trigger\(|\.py --caller)", rel)

    def calls(self, module, argv, **patches):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(rs, "trigger") as trigger, \
                contextlib.redirect_stdout(io.StringIO()):
            with mock.patch.multiple(module, **patches):
                module.main(argv + ["--log", str(Path(tmp) / "x.jsonl")])
            return trigger.call_count

    def test_memory_trend_sweeps_on_a_live_reading_only(self):
        mt = _load("memory-trend")
        failing = mock.Mock(side_effect=RuntimeError("stub"))
        self.assertEqual([self.calls(mt, [m], read_live=failing) for m in ("sample", "status", "report")], [1, 1, 0])

    def test_throughput_check_sweeps_on_a_live_reading_only(self):
        tc = _load("throughput-check")
        reading = {"ts": "2027-01-02T12:00:00+00:00", "host": {"unread": "stub"}, "repos": {}}
        got = [self.calls(tc, argv + ["--repo", "a/b"], take_reading=mock.Mock(return_value=reading))
               for argv in (["sample"], ["status"], ["report"], ["latest"])]
        self.assertEqual(got, [1, 1, 1, 0])

    def test_a_test_slot_sweeps_once_per_run_and_shows_a_stop(self):
        ts = _load("_test_slot")
        for line, shown in (("Reclaim (swept 10:05): gave back 1.5 GB from 9 processes", True), ("Reclaim: not swept (x)", True),
                            ("Reclaim (swept 10:05): gave back nothing this time", False), ("Reclaim: off", False)):
            err = io.StringIO()
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(rs, "trigger", return_value=line) as trigger, \
                    mock.patch.dict(os.environ, {ts.SLOT_DIR_ENV: tmp, ts.SLOTS_ENV: "1"}), contextlib.redirect_stderr(err):
                os.environ.pop(ts.HELD_ENV, None)
                with ts.hold_slot("outer"), ts.hold_slot("nested"):
                    pass
            self.assertEqual((trigger.call_count, line in err.getvalue()), (1, shown), line)


if __name__ == "__main__":
    result = unittest.main(exit=False).result
    bad, skipped = len(result.failures) + len(result.errors), len(result.skipped)
    print(f"Tests: {result.testsRun - bad - skipped} passed, {skipped} skipped, {bad} failed")
    sys.exit(bool(bad))
