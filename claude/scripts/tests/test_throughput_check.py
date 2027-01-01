#!/usr/bin/env python3
"""Tests for throughput-check.py, the workstream throughput watchdog (dev-env#1867, ADR-187).

Required when changing claude/scripts/throughput-check.py or the Throughput line in claude/skills/workstreams/SKILL.md.
Run: py -3 claude/scripts/tests/test_throughput_check.py

Stubs every command with a fake runner, so nothing live is read. Pins: each signal fires on its
known-bad reading from 2027-01-01 and stays quiet on its known-good one; a host or emulator reading
fires only when an earlier reading agrees (sustained); a hung adb is one finding and one call,
not one wait per emulator; a timed-out source prints `unread` and the check still exits 0; every
command the check runs is on the read-only list, and state-changing commands are refused.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SCRIPTS = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("throughput_check", _SCRIPTS / "throughput-check.py")
tc = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(tc)
SKILL = _SCRIPTS.parent / "skills" / "workstreams" / "SKILL.md"
FAILED = tc.lifecycle.RUN_FAILED

NOW = dt.datetime(2027, 1, 1, 17, 0, tzinfo=dt.timezone.utc)
WT = r"C:\Users\brown\Git\lifting-logbook\.claude\worktrees\nifty-williamson-1c5a91"


def ts(minutes_ago: float) -> str:
    return (NOW - dt.timedelta(minutes=minutes_ago)).isoformat()


def host(cpu=45.0, mem=65.0, emus=None, top_cpu=None):
    return {"cpu_pct": cpu, "memory_pct": mem, "free_gb": 10.0,
            "top_cpu": top_cpu or [{"name": "node.exe", "pid": 900, "cores": 3.2, "mem_mb": 4000,
                                    "worktree": "lifting-logbook/nifty-williamson-1c5a91", "ancestors": [800, 25980]}],
            "top_mem": [{"name": "node.exe", "pid": 900, "cores": 3.2, "mem_mb": 9000,
                         "worktree": "lifting-logbook/nifty-williamson-1c5a91", "ancestors": [800, 25980]}],
            "emulators": emus or [], "docker_backend": False}


def emu(serial="emulator-5556", cores=1.0, load5=2.0, hours=1):
    return {"serial": serial, "avd": "pixel_8_api_36_b", "pid": 46160, "start": ts(hours * 60), "cores": cores,
            "guest": {"load1": load5, "load5": load5, "load15": load5,
                      "top": [{"name": "sensors-service.multihal", "cpu": 97.0}]}}


def reading(minutes_ago=0, **kw):
    return {"ts": ts(minutes_ago), "host": kw.pop("host", host()), "adb": kw.pop("adb", "ok"),
            "docker": kw.pop("docker", {"running": False}), "repos": kw.pop("repos", {})}


def subjects(verdict):
    return [f["subject"] for f in verdict["findings"]]


class EmulatorSignal(unittest.TestCase):
    def test_known_bad_spin_sustained_fires(self):
        # 2027-01-01 12:00: about 4 cores, guest load 10 to 15, up 5 to 6 hours.
        bad = host(cpu=96.0, emus=[emu(cores=3.9, load5=14.2, hours=6)])
        v = tc.judge(reading(0, host=bad), [reading(10, host=bad)], now=NOW)
        spin = [f for f in v["findings"] if "spinning" in f["subject"]]
        self.assertEqual(len(spin), 1)
        self.assertIn("cold-reboot emulator-5556", spin[0]["fix"])
        self.assertIn("sensors-service.multihal", spin[0]["evidence"])

    def test_known_good_after_reboot_is_quiet(self):
        # 21:22: 0.8 and 1.3 cores, guest load 1 to 2.3.
        good = host(emus=[emu("emulator-5554", 1.3, 2.3), emu("emulator-5556", 0.8, 1.0)])
        v = tc.judge(reading(0, host=good), [reading(10, host=good)], now=NOW)
        self.assertEqual(v["findings"], [])
        self.assertIn("emulators 5554 1.3 cores, 5556 0.8 cores", " · ".join(v["summary"]))

    def test_one_busy_reading_is_not_a_finding(self):
        # A test run on the lane spikes one reading; the earlier one was idle.
        v = tc.judge(reading(0, host=host(emus=[emu(cores=3.9, load5=14)])),
                     [reading(10, host=host(emus=[emu(cores=1.0, load5=2)]))], now=NOW)
        self.assertEqual(v["findings"], [])
        self.assertIn("emulator-5556 busy in one reading", v["summary"])

    def test_busy_qemu_with_guest_unread_still_fires(self):
        # adb hung: the guest can't be read, so the host side alone decides.
        blind = dict(emu(cores=3.9), guest=None)
        v = tc.judge(reading(0, host=host(emus=[blind])), [reading(10, host=host(emus=[blind]))], now=NOW)
        self.assertIn("emulator-5556 spinning (3.9 cores, guest load unread)", subjects(v))
        quiet = dict(emu(cores=1.0), guest=None)
        self.assertEqual(tc.judge(reading(0, host=host(emus=[quiet])), [reading(10, host=host(emus=[quiet]))],
                                  now=NOW)["findings"], [])

    def test_history_too_recent_does_not_count(self):
        bad = host(emus=[emu(cores=3.9, load5=14)])
        v = tc.judge(reading(0, host=bad), [reading(2, host=bad)], now=NOW)
        self.assertEqual(v["findings"], [])

    def test_hung_adb_is_one_finding_and_one_call(self):
        calls = []

        def runner(args, timeout=30):
            calls.append(args)
            if args[0] == "adb":
                return FAILED, ""
            if args[0] == "powershell":
                return 0, json.dumps(ps_output(emulators=True))
            return 0, "[]" if args[:3] == ["gh", "run", "list"] else "{}"

        r = tc.take_reading(runner, [], now=NOW)
        self.assertEqual(sum(1 for c in calls if c[0] == "adb"), 1)
        v = tc.judge(r, [], now=NOW)
        self.assertIn("adb server not answering (no answer in 10 s)", subjects(v))


class HostSignal(unittest.TestCase):
    def test_known_bad_cpu_sustained_names_worktree_and_session(self):
        bad = host(cpu=98.0)
        sessions = [{"sessionId": "local_abc", "pid": 25980, "state": "working", "lastActivityAt": ts(0),
                     "cwd": WT}]
        v = tc.judge(reading(0, host=bad), [reading(10, host=bad)], sessions, now=NOW)
        f = [x for x in v["findings"] if x["signal"] == "host"]
        self.assertEqual(len(f), 1)
        self.assertIn("lifting-logbook/nifty-williamson-1c5a91", f[0]["evidence"])
        self.assertIn("session local_abc", f[0]["evidence"])

    def test_known_bad_memory_sustained(self):
        bad = host(mem=98.8)
        v = tc.judge(reading(0, host=bad), [reading(10, host=bad)], now=NOW)
        self.assertTrue(any(s.startswith("host memory 98.8%") for s in subjects(v)))

    def test_known_good_is_quiet(self):
        v = tc.judge(reading(0), [reading(10)], now=NOW)
        self.assertEqual(v["findings"], [])

    def test_session_by_worktree_when_no_ancestor(self):
        p = {"name": "java.exe", "pid": 1, "worktree": "lifting-logbook/nifty-williamson-1c5a91", "ancestors": []}
        name = tc._name_process(p, [{"sessionId": "local_x", "pid": 5, "cwd": WT}])
        self.assertIn("session local_x", name)

    def test_worktree_of(self):
        self.assertEqual(tc.worktree_of(f'"node.exe" {WT}\\node_modules\\jest\\bin'), "lifting-logbook/nifty-williamson-1c5a91")
        self.assertEqual(tc.worktree_of(r"py -3 C:\Users\brown\Git\dev-env-wt\throughput-watchdog\x.py"),
                         "dev-env-wt/throughput-watchdog")
        self.assertEqual(tc.worktree_of(r"C:\Users\brown\Git\dev-env\claude\x.py"), "dev-env")
        self.assertEqual(tc.worktree_of("svchost.exe -k netsvcs"), "")
        self.assertEqual(tc.worktree_of(None), "")


class DockerSignal(unittest.TestCase):
    def test_not_answering_fires(self):
        v = tc.judge(reading(0, docker={"running": True, "answering": None, "last_answer": ts(700)}), [], now=NOW)
        self.assertIn("Docker engine not answering", subjects(v))

    def test_answering_or_stopped_is_quiet(self):
        for d in ({"running": True, "answering": True}, {"running": False}):
            self.assertEqual(tc.judge(reading(0, docker=d), [], now=NOW)["findings"], [])


REPO = "merickvaughn/lifting-logbook"


class QueueAndRunSignals(unittest.TestCase):
    def test_drop_in_window_fires_and_old_drop_is_quiet(self):
        repos = {REPO: {"queue": [], "dropped": [{"pr": 3546, "at": ts(60), "reason": "MERGE_CONFLICT"},
                                                  {"pr": 3000, "at": ts(30 * 60), "reason": "MERGE_CONFLICT"}]}}
        s = subjects(tc.judge(reading(0, repos=repos), [], now=NOW))
        self.assertIn(f"{REPO}#3546 dropped from the merge queue", s)
        self.assertFalse(any("#3000" in x for x in s))

    def test_head_held_an_hour_fires(self):
        q = {REPO: {"queue": [{"pr": 3574, "position": 1, "state": "AWAITING_CHECKS"}], "dropped": []}}
        v = tc.judge(reading(0, repos=q), [reading(70, repos=q), reading(40, repos=q)], now=NOW)
        self.assertTrue(any("queue head 1 h 10 m" in x for x in subjects(v)))

    def test_head_for_twenty_minutes_is_quiet(self):
        q = {REPO: {"queue": [{"pr": 3574, "position": 1, "state": "AWAITING_CHECKS"}], "dropped": []}}
        self.assertEqual(tc.judge(reading(0, repos=q), [reading(20, repos=q)], now=NOW)["findings"], [])

    def runs(self, age, status="in_progress", name="CI"):
        done = [{"databaseId": i, "workflowName": name, "status": "completed", "conclusion": "success",
                 "createdAt": ts(300 + i * 40), "updatedAt": ts(300 + i * 40 - 25)} for i in range(6)]
        return done + [{"databaseId": 99, "workflowName": name, "status": status, "createdAt": ts(age)}]

    def test_gate_wait_known_bad_fires(self):
        # Deploy run 53189539437 waited 1 h 40 m at the production gate.
        s = subjects(tc.judge(reading(0, repos={REPO: {"runs": self.runs(100, "waiting", "Deploy")}}), [], now=NOW))
        self.assertTrue(any("waiting at a gate 1 h 40 m" in x for x in s))

    def test_gate_wait_short_is_quiet(self):
        self.assertEqual(tc.judge(reading(0, repos={REPO: {"runs": self.runs(10, "waiting", "Deploy")}}), [],
                                  now=NOW)["findings"], [])

    def test_long_ci_run_fires_and_usual_is_quiet(self):
        self.assertTrue(any("usual 25 m" in x for x in subjects(
            tc.judge(reading(0, repos={REPO: {"runs": self.runs(80)}}), [], now=NOW))))
        self.assertEqual(tc.judge(reading(0, repos={REPO: {"runs": self.runs(40)}}), [], now=NOW)["findings"], [])


class SessionSignal(unittest.TestCase):
    def test_quiet_working_session_fires_others_quiet(self):
        sessions = [{"sessionId": "local_a", "name": "quiet", "state": "working", "lastActivityAt": ts(45)},
                    {"sessionId": "local_b", "name": "busy", "state": "working", "lastActivityAt": ts(1)},
                    {"sessionId": "local_c", "name": "idle", "state": "idle", "lastActivityAt": ts(300)}]
        self.assertEqual(subjects(tc.judge(reading(0), [], sessions, now=NOW)), ["quiet quiet 45 m"])


def ps_output(emulators=False, backend=False):
    procs = [{"pid": 900, "ppid": 800, "name": "node.exe", "cmd": f"node {WT}\\x.js", "start": ts(5)},
             {"pid": 800, "ppid": 25980, "name": "bash.exe", "cmd": "bash", "start": ts(6)}]
    perf = [{"pid": 900, "cpu": 320, "mem_mb": 4000}]
    if emulators:
        for pid, port in ((17012, 5554), (46160, 5556)):
            procs.append({"pid": pid, "ppid": 1, "name": "qemu-system-x86_64-headless.exe",
                          "cmd": f"qemu -avd pixel -port {port} -cores 4", "start": ts(60)})
            perf.append({"pid": pid, "cpu": 100, "mem_mb": 150})
    if backend:
        procs.append({"pid": 7, "ppid": 1, "name": "com.docker.backend.exe", "cmd": "", "start": ts(60)})
    return {"cpu_pct": 45, "total_mb": 32000, "free_mb": 11200, "perf": perf, "procs": procs}


class ReadOnlyAndTimeouts(unittest.TestCase):
    def test_state_changing_commands_are_refused(self):
        for args in (["adb", "-s", "emulator-5554", "reboot"], ["adb", "kill-server"],
                     ["adb", "-s", "emulator-5554", "shell", "reboot"], ["taskkill", "/F", "/PID", "1"],
                     ["powershell", "-NoProfile", "-NonInteractive", "-Command", "Stop-Process -Id 1"],
                     tc.lifecycle.DOCKER + ["stop", "x"], ["gh", "run", "rerun", "1"],
                     ["gh", "api", "-X", "POST", "repos/x/y/actions/runs/1/pending_deployments"],
                     ["gh", "api", "graphql", "-f", "query=mutation{enqueuePullRequest(input:{}){clientMutationId}}",
                      "-f", "owner=x", "-f", "name=y"],
                     ["gh", "api", "graphql", "-f", f"query={tc._QUEUE_QUERY}", "-f", "owner=x", "-f", "name=y",
                      "-X", "POST"]):
            self.assertFalse(tc.allowed(args), args)
            with self.assertRaises(tc.RefusedCommand):
                tc.guarded_run(lambda a, timeout=30: (0, ""))(args)

    def test_every_command_a_full_reading_runs_is_allowed(self):
        calls = []

        def runner(args, timeout=30):
            calls.append((args, timeout))
            if args[0] == "powershell":
                return 0, json.dumps(ps_output(emulators=True, backend=True))
            if args[0] == "adb":
                return 0, "0.50 1.00 1.20 2/900 1\n 12.0 system_server\n"
            if args[:3] == ["gh", "api", "graphql"]:
                return 0, json.dumps({"data": {"repository": {"mergeQueue": {"entries": {"nodes": []}},
                                                             "pullRequests": {"nodes": []}}}})
            if args[:3] == ["gh", "run", "list"]:
                return 0, "[]"
            return 0, "27.0.0"

        with mock.patch.object(tc.lifecycle, "last_answer", return_value=None):
            r = tc.take_reading(runner, [REPO], now=NOW)
        kinds = {a[0] for a, _ in calls}
        self.assertEqual(kinds, {"powershell", "adb", "gh", "docker"})
        for args, timeout in calls:
            self.assertTrue(tc.allowed(args), args)
            self.assertLessEqual(timeout, 60)
        self.assertEqual(r["host"]["emulators"][0]["guest"]["load5"], 1.0)
        self.assertEqual(r["host"]["emulators"][0]["guest"]["top"][0]["name"], "system_server")
        self.assertEqual(r["host"]["top_cpu"][0]["ancestors"], [800, 25980])
        self.assertTrue(r["docker"]["answering"])

    def test_timed_out_host_reads_unread_and_status_exits_zero(self):
        with tempfile.TemporaryDirectory() as d:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = tc.main(["status", "--log", str(Path(d) / "log.jsonl"), "--repo", REPO],
                               runner=lambda a, timeout=30: (FAILED, ""), now=NOW)
            self.assertEqual(code, 0)
            line = out.getvalue().strip()
            self.assertEqual(len(line.splitlines()), 1)
            self.assertTrue(line.startswith("Throughput: no stalls"))
            self.assertIn("host unread (powershell timed out after 45 s)", line)
            self.assertIn(f"{REPO} merge queue unread (timed out)", line)

    def test_latest_reads_log_without_calls(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "log.jsonl"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                tc.main(["latest", "--log", str(log)], runner=None, now=NOW)
            self.assertIn("no reading logged yet", out.getvalue())
            bad = host(emus=[emu(cores=3.9, load5=14)])
            tc.append(log, reading(40, host=bad), NOW)
            tc.append(log, reading(30, host=bad), NOW)

            def no_calls(*_a, **_k):
                raise AssertionError("latest must not run commands")

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                tc.main(["latest", "--log", str(log)], runner=no_calls, now=NOW)
            self.assertIn("1 stall: emulator-5556 spinning", out.getvalue())
            self.assertIn("stale", out.getvalue())

    def test_log_keeps_no_command_lines(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "log.jsonl"
            r = tc.take_reading(lambda a, timeout=30: (0, json.dumps(ps_output())) if a[0] == "powershell" else (0, "[]"),
                                [], now=NOW)
            tc.append(log, r, NOW)
            self.assertNotIn("x.js", log.read_text(encoding="utf-8"))

    def test_workstream_repos(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "a.md").write_text("Repos: lifting-logbook = merickvaughn/lifting-logbook\n", encoding="utf-8")
            Path(d, "b.md").write_text("Repos: dev-env = brownm09/dev-env, x = brownm09/x\n", encoding="utf-8")
            self.assertEqual(tc.workstream_repos(Path(d)),
                             ["brownm09/dev-env", "brownm09/x", "merickvaughn/lifting-logbook"])


class Skill(unittest.TestCase):
    def test_step4_has_the_throughput_line(self):
        text = SKILL.read_text(encoding="utf-8")
        self.assertIn("throughput-check.py status", text)
        self.assertIn("throughput-check.py latest", text)
        self.assertIn("Throughput: no stalls", text)


if __name__ == "__main__":
    unittest.main()
