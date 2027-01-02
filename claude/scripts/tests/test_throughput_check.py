#!/usr/bin/env python3
"""Tests for throughput-check.py, the workstream throughput watchdog (dev-env#1867, ADR-187).

Required when changing claude/scripts/throughput-check.py or the Throughput line in claude/skills/workstreams/SKILL.md.
Run: py -3 claude/scripts/tests/test_throughput_check.py

Stubs every command with a fake runner, so nothing live is read. Pins: each signal fires on its
known-bad reading from 2027-01-01 and stays quiet on its known-good one; a host, emulator or
Docker reading fires only when an earlier reading agrees (sustained); a hung adb is one finding
and one call, and adb is never called without a listening server; a timed-out or malformed
source prints `unread` and the check still exits 0; the whole reading fits the scheduled task's
limit; every command the check runs is on the read-only list, and anything else is refused.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["CLAUDE_RECLAIM_SWEEP"] = "off"  # a test must never sweep the real machine
_SCRIPTS = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("throughput_check", _SCRIPTS / "throughput-check.py")
tc = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(tc)
SKILL = _SCRIPTS.parent / "skills" / "workstreams" / "SKILL.md"
FAILED = tc.lifecycle.RUN_FAILED

NOW = dt.datetime(2027, 1, 1, 17, 0, tzinfo=dt.timezone.utc)
GIT = r"C:\Users\brown\Git"
WT = GIT + r"\lifting-logbook\.claude\worktrees\nifty-williamson-1c5a91"
WT_REL = "lifting-logbook/.claude/worktrees/nifty-williamson-1c5a91"
REPO = "merickvaughn/lifting-logbook"


def setUpModule():
    patcher = mock.patch.object(tc, "GIT_ROOT", Path(GIT))
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


def ts(minutes_ago: float) -> str:
    return (NOW - dt.timedelta(minutes=minutes_ago)).isoformat()


def host(cpu=45.0, mem=65.0, emus=None):
    proc = {"name": "node.exe", "pid": 900, "cores": 3.2, "mem_mb": 9000, "worktree": WT_REL, "ancestors": [800, 25980]}
    return {"cpu_pct": cpu, "memory_pct": mem, "top_cpu": [proc], "top_mem": [proc],
            "emulators": emus or [], "docker_backend": False}


def emu(serial="emulator-5556", cores=1.0, load5=2.0, hours=6, pid=46160):
    return {"serial": serial, "pid": pid, "start": ts(hours * 60), "cores": cores,
            "guest": {"load1": load5, "load5": load5, "load15": load5,
                      "top": [{"name": "sensors-service.multihal", "cpu": 97.0}]}}


def reading(minutes_ago=0, **kw):
    return {"ts": ts(minutes_ago), "host": kw.pop("host", host()), "adb": kw.pop("adb", {"state": "ok"}),
            "docker": kw.pop("docker", {"running": False}), "repos": kw.pop("repos", {})}


def subjects(verdict):
    return [f["subject"] for f in verdict["findings"]]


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


def fake_runner(calls=None, adb=(0, "0.50 1.00 1.20 2/900 1\n 12.0 system_server\n"), ps=None):
    def runner(args, timeout=30):
        if calls is not None:
            calls.append((args, timeout))
        prog = tc._program(args[0])
        if prog == "powershell":
            return 0, json.dumps(ps if ps is not None else ps_output(emulators=True, backend=True))
        if prog == "adb":
            return adb
        if args[:3] == ["gh", "api", "graphql"]:
            return 0, json.dumps({"data": {"repository": {"mergeQueue": {"entries": {"nodes": []}},
                                                         "pullRequests": {"nodes": []}}}})
        if args[:3] == ["gh", "run", "list"]:
            return 0, "[]"
        return 0, "27.0.0"
    return runner


@contextlib.contextmanager
def tools_present():
    with mock.patch.object(tc.shutil, "which", return_value="/usr/bin/tool"), \
            mock.patch.object(tc.lifecycle, "last_answer", return_value=None):
        yield


class EmulatorSignal(unittest.TestCase):
    def test_known_bad_spin_sustained_fires(self):
        # 2027-01-01 12:00: about 4 cores, guest load 10 to 15, up 5 to 6 hours.
        bad = host(cpu=96.0, emus=[emu(cores=3.9, load5=14.2)])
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
        v = tc.judge(reading(0, host=host(emus=[emu(cores=3.9, load5=14)])),
                     [reading(10, host=host(emus=[emu(cores=1.0, load5=2)]))], now=NOW)
        self.assertEqual(v["findings"], [])
        self.assertIn("emulator-5556 busy in one reading", v["summary"])

    def test_fresh_boot_is_not_a_spin(self):
        booting = host(emus=[emu(cores=3.9, load5=14, hours=0.25)])
        self.assertEqual(tc.judge(reading(0, host=booting), [reading(10, host=booting)], now=NOW)["findings"], [])

    def test_busy_qemu_decides_alone_only_while_adb_hangs(self):
        blind = dict(emu(cores=3.9), guest=None)
        hung = {"state": "hung", "serial": "emulator-5556"}
        v = tc.judge(reading(0, host=host(emus=[blind]), adb=hung), [reading(10, host=host(emus=[blind]), adb=hung)], now=NOW)
        self.assertIn("emulator-5556 spinning (3.9 cores, guest load unread)", subjects(v))
        # adb answered but the guest was offline or booting: no guess.
        offline = dict(emu(cores=3.9), guest=None, guest_error="adb exit 1")
        self.assertFalse(any("spinning" in s for s in subjects(
            tc.judge(reading(0, host=host(emus=[offline])), [reading(10, host=host(emus=[offline]))], now=NOW))))

    def test_emulator_without_a_serial_is_keyed_by_pid(self):
        a = host(emus=[emu("", 3.9, 14, pid=1), emu("", 1.0, 1.0, pid=2)])
        quiet_a = host(emus=[emu("", 1.0, 1.0, pid=1), emu("", 3.9, 14, pid=2)])
        self.assertEqual(subjects(tc.judge(reading(0, host=a), [reading(10, host=a)], now=NOW)),
                         ["pid 1 spinning (3.9 cores, guest load 14)"])
        self.assertEqual(tc.judge(reading(0, host=a), [reading(10, host=quiet_a)], now=NOW)["findings"], [])

    def test_history_too_recent_does_not_count(self):
        bad = host(emus=[emu(cores=3.9, load5=14)])
        self.assertEqual(tc.judge(reading(0, host=bad), [reading(2, host=bad)], now=NOW)["findings"], [])

    def test_hung_adb_is_one_finding_and_one_call(self):
        calls = []
        with tools_present():
            r = tc.take_reading(fake_runner(calls, adb=(FAILED, "")), [], now=NOW, adb="adb", adb_listening=True)
        self.assertEqual(sum(1 for c, _ in calls if c[0] == "adb"), 1)
        self.assertIn("adb server not answering (no answer in 10 s)", subjects(tc.judge(r, [], now=NOW)))
        self.assertIn("emulator-5554", tc.judge(r, [], now=NOW)["findings"][0]["evidence"])

    def test_adb_not_called_without_a_listening_server(self):
        calls = []
        with tools_present():
            r = tc.take_reading(fake_runner(calls), [], now=NOW, adb="adb", adb_listening=False)
        self.assertFalse(any(c[0] == "adb" for c, _ in calls))
        self.assertIn("adb unread (no server)", tc.judge(r, [], now=NOW)["unread"])


class HostSignal(unittest.TestCase):
    def test_known_bad_cpu_sustained_names_worktree_and_session(self):
        bad = host(cpu=98.0)
        sessions = [{"sessionId": "local_abc", "pid": 25980, "state": "working", "lastActivityAt": ts(0), "cwd": WT}]
        v = tc.judge(reading(0, host=bad), [reading(10, host=bad)], sessions, now=NOW)
        f = [x for x in v["findings"] if x["signal"] == "host"]
        self.assertEqual(len(f), 1)
        self.assertIn(WT_REL, f[0]["evidence"])
        self.assertIn("session local_abc", f[0]["evidence"])

    def test_known_bad_memory_sustained(self):
        bad = host(mem=98.8)
        v = tc.judge(reading(0, host=bad), [reading(10, host=bad)], now=NOW)
        self.assertTrue(any(s.startswith("host memory 98.8%") for s in subjects(v)))

    def test_known_good_is_quiet(self):
        self.assertEqual(tc.judge(reading(0), [reading(10)], now=NOW)["findings"], [])

    def test_findings_come_in_the_skills_order(self):
        # Emulator first, since rebooting it frees the most for the rest (SKILL.md Step 4).
        bad = host(cpu=98.0, emus=[emu(cores=3.9, load5=14)])
        v = tc.judge(reading(0, host=bad), [reading(10, host=bad)], now=NOW)
        self.assertEqual([f["signal"] for f in v["findings"]], ["emulator", "host"])

    def test_session_by_exact_worktree(self):
        p = {"name": "java.exe", "pid": 1, "worktree": WT_REL, "ancestors": []}
        self.assertIn("session local_x", tc._name_process(p, [{"sessionId": "local_x", "pid": 5, "cwd": WT}]))
        # A different repo's worktree of the same name is not this session.
        other = {"sessionId": "local_y", "cwd": GIT + r"\dev-env\.claude\worktrees\nifty-williamson-1c5a91"}
        self.assertNotIn("session", tc._name_process(p, [other]))

    def test_worktree_of(self):
        self.assertEqual(tc.worktree_of(f'"node.exe" {WT}\\node_modules\\jest\\bin'), WT_REL)
        self.assertEqual(tc.worktree_of(GIT + r"\dev-env-wt\throughput-watchdog\x.py"), "dev-env-wt/throughput-watchdog")
        self.assertEqual(tc.worktree_of(GIT + r"\dev-env\claude\x.py"), "dev-env")
        self.assertEqual(tc.worktree_of(r'"C:\Program Files\Git\bin\bash.exe" -c x'), "")
        self.assertEqual(tc.worktree_of("svchost.exe -k netsvcs"), "")
        self.assertEqual(tc.worktree_of(None), "")


class DockerSignal(unittest.TestCase):
    silent = {"running": True, "answering": None, "last_answer": ts(700)}

    def test_not_answering_sustained_fires(self):
        v = tc.judge(reading(0, docker=self.silent), [reading(10, docker=self.silent)], now=NOW)
        self.assertIn("Docker engine not answering", subjects(v))

    def test_one_silent_reading_is_quiet(self):
        # An engine starting up is silent for a while too.
        self.assertEqual(tc.judge(reading(0, docker=self.silent), [reading(10)], now=NOW)["findings"], [])

    def test_answering_or_stopped_is_quiet(self):
        for d in ({"running": True, "answering": True}, {"running": False}):
            self.assertEqual(tc.judge(reading(0, docker=d), [reading(10, docker=d)], now=NOW)["findings"], [])


def queue(pr=3574):
    return {REPO: {"queue": [{"pr": pr, "position": 1, "state": "AWAITING_CHECKS"}], "dropped": []}}


class QueueAndRunSignals(unittest.TestCase):
    def test_drop_in_window_fires_and_old_drop_is_quiet(self):
        repos = {REPO: {"queue": [], "dropped": [{"pr": 3546, "at": ts(60), "reason": "MERGE_CONFLICT"},
                                                  {"pr": 3000, "at": ts(30 * 60), "reason": "MERGE_CONFLICT"}]}}
        v = tc.judge(reading(0, repos=repos), [], now=NOW)
        self.assertIn(f"{REPO}#3546 dropped from the merge queue", subjects(v))
        self.assertFalse(any("#3000" in x for x in subjects(v)))
        self.assertIn("MERGE_CONFLICT", v["findings"][0]["cause"])

    def test_head_held_an_hour_fires(self):
        hist = [reading(m, repos=queue()) for m in (70, 60, 50, 40, 30, 20, 10)]
        self.assertTrue(any("queue head 1 h 10 m" in x for x in subjects(tc.judge(reading(0, repos=queue()), hist, now=NOW))))

    def test_head_with_a_break_counts_from_the_break(self):
        # At the head 70 m ago, then another PR, then back: only the last 20 m count.
        hist = [reading(70, repos=queue()), reading(50, repos=queue(1)), reading(20, repos=queue()), reading(10, repos=queue())]
        self.assertEqual(tc.judge(reading(0, repos=queue()), hist, now=NOW)["findings"], [])

    def test_head_with_a_gap_in_readings_is_quiet(self):
        # The sampler stopped for an hour: no evidence the PR stayed at the head.
        hist = [reading(90, repos=queue()), reading(80, repos=queue()), reading(10, repos=queue())]
        self.assertEqual(tc.judge(reading(0, repos=queue()), hist, now=NOW)["findings"], [])

    def runs(self, age, status="in_progress", name="CI", extra=()):
        done = [{"databaseId": i, "workflowName": name, "status": "completed", "conclusion": "success",
                 "createdAt": ts(300 + i * 40), "startedAt": ts(300 + i * 40),
                 "updatedAt": ts(300 + i * 40 - 25)} for i in range(6)]
        active = {"databaseId": 99, "workflowName": name, "status": status, "conclusion": "",
                  "createdAt": ts(age), "startedAt": ts(age), "updatedAt": ts(age)}
        return {REPO: {"runs": tc.summarize_runs(done + [active] + list(extra))}}

    def test_gate_wait_known_bad_fires(self):
        # Deploy run 53189539437 waited 1 h 40 m at the production gate.
        s = subjects(tc.judge(reading(0, repos=self.runs(100, "waiting", "Deploy")), [], now=NOW))
        self.assertTrue(any("waiting at a gate 1 h 40 m" in x and "superseded" not in x for x in s))

    def test_superseded_gate_wait_says_dont_approve(self):
        newer = {"databaseId": 100, "workflowName": "Deploy", "status": "in_progress", "conclusion": "",
                 "createdAt": ts(20), "startedAt": ts(20), "updatedAt": ts(20)}
        v = tc.judge(reading(0, repos=self.runs(100, "waiting", "Deploy", [newer])), [], now=NOW)
        gate = [f for f in v["findings"] if f["signal"] == "deploy"]
        self.assertIn("(superseded)", gate[0]["subject"])
        self.assertIn("don't approve", gate[0]["fix"])

    def test_gate_wait_short_is_quiet(self):
        self.assertEqual(tc.judge(reading(0, repos=self.runs(10, "waiting", "Deploy")), [], now=NOW)["findings"], [])

    def test_long_ci_run_fires_and_usual_is_quiet(self):
        self.assertTrue(any("usual 25 m" in x for x in subjects(tc.judge(reading(0, repos=self.runs(80)), [], now=NOW))))
        self.assertEqual(tc.judge(reading(0, repos=self.runs(40)), [], now=NOW)["findings"], [])

    def test_run_age_counts_from_start_not_queueing(self):
        r = self.runs(80)
        r[REPO]["runs"]["active"][0]["startedAt"] = ts(20)
        self.assertEqual(tc.judge(reading(0, repos=r), [], now=NOW)["findings"], [])

    def test_summary_keeps_only_what_the_judge_needs(self):
        s = self.runs(80)[REPO]["runs"]
        self.assertEqual(s["usual"], {"CI": 25.0})
        self.assertEqual([r["databaseId"] for r in s["active"]], [99])


class SessionSignal(unittest.TestCase):
    def test_quiet_working_session_fires_others_quiet(self):
        sessions = [{"sessionId": "local_a", "name": "quiet", "state": "working", "lastActivityAt": ts(45)},
                    {"sessionId": "local_b", "name": "busy", "state": "working", "lastActivityAt": ts(1)},
                    {"sessionId": "local_c", "name": "idle", "state": "idle", "lastActivityAt": ts(300)}]
        self.assertEqual(subjects(tc.judge(reading(0), [], sessions, now=NOW)), ["quiet quiet 45 m"])

    def test_sessions_are_judged_at_the_real_time(self):
        # A reading logged 15 m ago and a session last active 10 m ago is not 0 m quiet.
        sessions = [{"sessionId": "local_a", "name": "a", "state": "working", "lastActivityAt": ts(10)}]
        old = dict(reading(15))
        v = tc.judge(old, [], sessions, now=tc._parse(old["ts"]), sessions_now=NOW + dt.timedelta(minutes=15))
        self.assertEqual(subjects(v), ["a quiet 25 m"])


class ReadOnlyAndTimeouts(unittest.TestCase):
    def test_state_changing_commands_are_refused(self):
        q = f"query={tc._QUEUE_QUERY}"
        for args in (["adb", "-s", "emulator-5554", "reboot"], ["adb", "kill-server"],
                     ["adb", "-s", "emulator-5554", "shell", "reboot"], ["taskkill", "/F", "/PID", "1"],
                     ["adb", "-s", "emulator-5554; reboot", "shell", tc.EMULATOR_GUEST_CMD],
                     ["powershell", "-NoProfile", "-NonInteractive", "-Command", "Stop-Process -Id 1"],
                     tc.lifecycle.DOCKER + ["stop", "x"], ["gh", "run", "rerun", "1"],
                     ["gh", "api", "-X", "POST", "repos/x/y/actions/runs/1/pending_deployments"],
                     ["gh", "api", "graphql", "-f", "query=mutation{enqueuePullRequest(input:{}){clientMutationId}}",
                      "-f", "owner=x", "-f", "name=y"],
                     ["gh", "api", "graphql", "-f", q, "-f", "owner=x", "-f", "name=y", "-X", "POST"],
                     ["gh", "api", "graphql", "-f", q, "-f", "query=mutation{x}", "-f", "name=y"],
                     ["gh", "api", "graphql", "-f", q, "-f", "owner=x", "-f", "name=y}mutation"],
                     ["gh", "run", "list", "-R", REPO, "--limit", "100", "--json", "x", "--web"],
                     ["gh", "run", "list", "-R", REPO, "--limit", "100", "--json", "databaseId"]):
            self.assertFalse(tc.allowed(args), args)
            with self.assertRaises(tc.RefusedCommand):
                tc.guarded_run(lambda a, timeout=30: (0, ""))(args)

    def test_adb_by_full_path_is_the_same_program(self):
        full = r"C:\Users\brown\AppData\Local\Android\Sdk\platform-tools\adb.exe"
        self.assertTrue(tc.allowed([full, "-s", "emulator-5554", "shell", tc.EMULATOR_GUEST_CMD]))
        self.assertFalse(tc.allowed([r"C:\x\badb.exe", "-s", "emulator-5554", "shell", tc.EMULATOR_GUEST_CMD]))

    def test_every_command_a_full_reading_runs_is_allowed(self):
        calls = []
        with tools_present():
            r = tc.take_reading(fake_runner(calls), [REPO], now=NOW, adb="adb", adb_listening=True)
        self.assertEqual({a[0] for a, _ in calls}, {"powershell", "adb", "gh", "docker"})
        for args, timeout in calls:
            self.assertTrue(tc.allowed(args), args)
            self.assertLessEqual(timeout, 60)
        self.assertEqual(r["host"]["emulators"][0]["guest"]["load5"], 1.0)
        self.assertEqual(r["host"]["emulators"][0]["guest"]["top"][0]["name"], "system_server")
        self.assertEqual(r["host"]["top_cpu"][0]["ancestors"], [800, 25980])
        self.assertEqual(r["host"]["top_cpu"][0]["worktree"], WT_REL)
        self.assertTrue(r["docker"]["answering"])

    def test_worst_case_timeouts_fit_the_task_limit(self):
        # Six repos today, two emulators (only the first adb call can time out): the sum, or the
        # deadline if smaller, stays inside the 4-minute ExecutionTimeLimit with a margin.
        worst = tc.POWERSHELL_TIMEOUT + tc.ADB_TIMEOUT + tc.DOCKER_TIMEOUT + 6 * 2 * tc.GH_TIMEOUT
        self.assertLessEqual(min(worst, tc.DEADLINE_SECONDS + max(tc.POWERSHELL_TIMEOUT, tc.GH_TIMEOUT)), 4 * 60 - 15)

    def test_deadline_skips_the_remaining_calls(self):
        ticks = iter([0, 0])

        def clock():
            return next(ticks, 200)

        calls = []
        with tools_present():
            r = tc.take_reading(fake_runner(calls), [REPO], now=NOW, budget=tc.Budget(180, clock=clock),
                                adb="adb", adb_listening=True)
        self.assertEqual([a[0] for a, _ in calls], ["powershell"])
        unread = " ".join(tc.judge(r, [], now=NOW)["unread"])
        self.assertIn("out of time", unread)

    def test_malformed_sources_read_unread(self):
        for ps in ([1, 2], {"total_mb": 32000, "free_mb": None}, "text"):
            with tools_present():
                r = tc.take_reading(fake_runner(ps=ps), [], now=NOW, adb="adb", adb_listening=True)
            self.assertIn("unread", r["host"], ps)

        def null_repo(args, timeout=30):
            if args[:3] == ["gh", "api", "graphql"]:
                return 0, json.dumps({"data": {"repository": None}})
            return fake_runner()(args, timeout)

        with tools_present():
            r = tc.take_reading(null_repo, [REPO], now=NOW, adb="adb", adb_listening=True)
        self.assertIn("queue_unread", r["repos"][REPO])

    def test_timed_out_host_says_stalls_unknown_and_exits_zero(self):
        with tempfile.TemporaryDirectory() as d, tools_present():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = tc.main(["status", "--log", str(Path(d) / "log.jsonl"), "--repo", REPO],
                               runner=lambda a, timeout=30: (FAILED, ""), now=NOW)
            self.assertEqual(code, 0)
            line = out.getvalue().strip()
            self.assertEqual(len(line.splitlines()), 1)
            self.assertTrue(line.startswith("Throughput: host not read, so stalls unknown"), line)
            self.assertIn("host unread (powershell timed out after 45 s)", line)
            self.assertIn(f"{REPO} merge queue unread (gh timed out after 20 s)", line)
            self.assertFalse((Path(d) / "log.jsonl").exists(), "only sample writes the log")

    def test_status_uses_a_fresh_logged_reading(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "log.jsonl"
            tc.append(log, reading(3), NOW)

            def no_calls(*_a, **_k):
                raise AssertionError("a fresh logged reading needs no calls")

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                tc.main(["status", "--log", str(log), "--repo", REPO], runner=no_calls, now=NOW)
            self.assertIn("Throughput (as of", out.getvalue())

    def test_latest_reads_log_without_calls(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "log.jsonl"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                tc.main(["latest", "--log", str(log)], runner=None, now=NOW)
            self.assertIn("STALE: no reading logged in the last", out.getvalue())
            self.assertIn("register-throughput-check.ps1", out.getvalue())
            bad = host(emus=[emu(cores=3.9, load5=14)])
            tc.append(log, reading(40, host=bad), NOW)
            tc.append(log, reading(30, host=bad), NOW)

            def no_calls(*_a, **_k):
                raise AssertionError("latest must not run commands")

            for argv in (["latest"], ["report", "--latest"]):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    tc.main(argv + ["--log", str(log)], runner=no_calls, now=NOW)
                line = out.getvalue()
                self.assertIn("1 stall: emulator-5556 spinning", line)
                # Staleness leads the line, before any verdict, and says how to recover.
                self.assertTrue(line.startswith("Throughput (as of ") and "): STALE: the last reading is 30 m old" in line, line)
                self.assertIn("register-throughput-check.ps1", line)

    def test_sample_logs_one_line_and_records_failures(self):
        with tempfile.TemporaryDirectory() as d, tools_present():
            log = Path(d) / "log.jsonl"
            self.assertEqual(tc.main(["sample", "--log", str(log), "--repo", REPO], runner=fake_runner(ps=ps_output()),
                                     now=NOW), 0)
            self.assertEqual(len(log.read_text(encoding="utf-8").splitlines()), 1)
            self.assertNotIn("x.js", log.read_text(encoding="utf-8"))

            def boom(*_a, **_k):
                raise tc.RefusedCommand("nope")

            self.assertEqual(tc.main(["sample", "--log", str(log)], runner=boom, now=NOW), 1)
            self.assertIn("sample failed: RefusedCommand", (Path(d) / "throughput-check-errors.log").read_text(encoding="utf-8"))

    def test_log_trims_past_retention(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "log.jsonl"
            tc.append(log, reading(16 * 1440), NOW)
            tc.append(log, reading(10), NOW)
            self.assertEqual(len(tc.load(log)), 1)
            self.assertEqual(list(Path(d).glob("*.tmp")), [])

    def test_workstream_repos(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "a.md").write_text("Repos: lifting-logbook = merickvaughn/lifting-logbook\n", encoding="utf-8")
            Path(d, "b.md").write_text("Repos: dev-env = brownm09/dev-env, x = brownm09/x\n", encoding="utf-8")
            self.assertEqual(tc.workstream_repos(Path(d)), ["brownm09/dev-env", "brownm09/x", "merickvaughn/lifting-logbook"])


class Skill(unittest.TestCase):
    def test_step4_has_the_throughput_line(self):
        text = SKILL.read_text(encoding="utf-8")
        self.assertIn("throughput-check.py status", text)
        self.assertIn("throughput-check.py latest", text)
        self.assertIn("throughput-check.py report --latest", text)
        self.assertIn("Throughput: no stalls seen", text)


if __name__ == "__main__":
    unittest.main()
