#!/usr/bin/env python3
"""Tests for memory-trend.py, the kernel-pool and leftover-process tracker (dev-env#1845, ADR-185).

Required when changing claude/scripts/memory-trend.py or the Kernel line in claude/skills/workstreams/SKILL.md.
Run: py -3 claude/scripts/tests/test_memory_trend.py

Builds logs in a temp folder and stubs the PowerShell call, so no live counters are read. Pins: a
growing pool recommends a restart and a flat one does not; the first hour after boot is warm-up,
so its readings never become the baseline; readings from an earlier boot are ignored; a live
reading is never its own baseline; leftover processes need size, age and a start after boot-time
services; old rows are trimmed; a corrupt line is skipped; each Kernel line form; and a failed
reading appends nothing, logs its reason, and turns `status` into `Kernel: unread (...)`.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import json
import math
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["CLAUDE_RECLAIM_SWEEP"] = "off"  # a test must never sweep the real machine
_SCRIPTS = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("memory_trend", _SCRIPTS / "memory-trend.py")
mt = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(mt)
SKILL = _SCRIPTS.parent / "skills" / "workstreams" / "SKILL.md"

BOOT = dt.datetime(2026, 12, 31, 10, 0, 0)


def row(minutes, nonpaged, paged, boot=BOOT, top=None, commit=28000):
    return {"ts": (boot + dt.timedelta(minutes=minutes)).isoformat(), "boot": boot.isoformat(),
            "total_mb": 32683, "free_mb": 5000, "used_pct": 84.7, "nonpaged_mb": nonpaged,
            "paged_mb": paged, "commit_mb": commit, "commit_limit_mb": 66707, "top": top or []}


def series(start_np, start_pp, step_mb, hours):
    """A reading every 15 minutes from boot, pools growing by step_mb per reading after hour 1."""
    out = []
    for i in range(hours * 4 + 1):
        m = i * 15
        grow = max(0, (m - 60) // 15) * step_mb
        out.append(row(m, start_np + grow // 2, start_pp + grow - grow // 2))
    return out


class Analyze(unittest.TestCase):
    def test_growing_pool_recommends_restart(self):
        a = mt.analyze(series(1100, 2600, 30, 24))  # 92 readings past hour 1, +2.7 GB
        self.assertGreaterEqual(a["growth_mb"], a["threshold_mb"])
        self.assertTrue(a["advise"])
        text = mt.report(a, Path("log"))
        self.assertIn("Restart advised", text)
        self.assertIn("PoolMon", text)  # find the driver before restarting
        self.assertIn("shutdown /r /t 0", text)  # how to restart, not Shut down
        self.assertGreater(a["per_day_mb"], 0)

    def test_flat_pool_does_not(self):
        a = mt.analyze(series(1100, 2600, 0, 24))
        self.assertEqual(a["growth_mb"], 0)
        self.assertFalse(a["advise"])
        self.assertIn("Restart not advised", mt.report(a, Path("log")))

    def test_growth_just_under_threshold_does_not(self):
        under = math.floor(mt.restart_growth_mb(32683))  # 1/16 of the fixture's RAM, about 2 GB
        rows = [row(60, 1000, 2000), row(600, 1000, 2000 + under)]
        self.assertFalse(mt.analyze(rows)["advise"])
        rows[-1]["paged_mb"] += 1
        self.assertTrue(mt.analyze(rows)["advise"])

    def test_threshold_scales_with_ram(self):
        rows = [row(60, 1000, 2000), row(600, 1000, 3200)]  # +1.2 GB
        self.assertFalse(mt.analyze(rows)["advise"])  # under 2 GB on 32 GB
        for r in rows:
            r["total_mb"] = 16384
        self.assertTrue(mt.analyze(rows)["advise"])  # over 1 GB on 16 GB

    def test_late_baseline_is_named(self):
        rows = [row(300, 1000, 2000), row(900, 1000, 2100)]  # task first ran 5 hours after boot
        a = mt.analyze(rows)
        self.assertTrue(a["late"])
        self.assertIn("since a late baseline at", mt.status_line(a))
        self.assertIn("baseline is late", mt.report(a, Path("log")))
        self.assertFalse(mt.analyze([row(61, 1000, 2000), row(900, 1000, 2100)])["late"])

    def test_utc_rows_and_older_local_rows_mix(self):
        # Rows are written in UTC; a row from before that change is naive local time.
        utc = BOOT.astimezone(dt.timezone.utc)
        new = row(600, 1000, 2100)
        new["ts"] = (utc + dt.timedelta(minutes=600)).isoformat()
        new["boot"] = utc.isoformat()
        a = mt.analyze([row(60, 1000, 2000), new])
        self.assertEqual(a["growth_mb"], 100)
        self.assertAlmostEqual(a["uptime_days"] * 24, 10.0)

    def test_warmup_readings_are_never_the_baseline(self):
        # Pools rise 2 GB in the first hour after boot: warm-up, not a leak.
        rows = [row(5, 700, 1400), row(30, 1100, 2600), row(59, 1700, 2700)]
        a = mt.analyze(rows)
        self.assertIsNone(a["baseline"])
        self.assertFalse(a["advise"])
        self.assertIn("baseline pending", mt.report(a, Path("log")))
        rows.append(row(60, 1700, 2700))
        self.assertEqual(mt.analyze(rows)["baseline"]["ts"], rows[-1]["ts"])

    def test_earlier_boot_is_ignored(self):
        old = [row(m, 1000, 2000, boot=BOOT - dt.timedelta(days=3)) for m in (60, 3000)]
        old[-1]["paged_mb"] = 9000  # a big leak, but before the restart
        a = mt.analyze(old + [row(70, 1000, 2000), row(400, 1000, 2100)])
        self.assertEqual(a["growth_mb"], 100)
        self.assertFalse(a["advise"])

    def test_live_reading_is_not_its_own_baseline(self):
        a = mt.analyze([], live=row(300, 1000, 2000))
        self.assertIsNone(a["baseline"])
        a = mt.analyze([row(61, 1000, 2000)], live=row(3000, 1000, 4500))
        self.assertTrue(a["advise"])

    def test_leftover_needs_size_age_and_a_start_after_boot_services(self):
        def p(name, mb, start_min):
            return {"name": name, "pid": 1, "private_mb": mb,
                    "start": (BOOT + dt.timedelta(minutes=start_min)).isoformat()}
        now_min = 20 * 60
        top = [p("node", 900, 30),            # leftover: big, 19.5 h old, started after boot
               p("python", 400, 30),          # too small
               p("qemu", 1500, now_min - 60), # too young
               p("MsMpEng", 900, 1),          # boot-time service
               {"name": "System", "pid": 4, "private_mb": 900, "start": None}]
        a = mt.analyze([row(now_min, 1000, 2000, top=top)])
        self.assertEqual([x["name"] for x in a["leftovers"]], ["node"])
        text = mt.report(a, Path("log"))
        self.assertIn("node pid 1: 900 MB", text)
        self.assertIn("ProcessId=<pid>", text)  # how to check one before closing it


class Log(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "LOGS" / "memory-trend.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def test_append_creates_and_appends(self):
        mt.append(self.log, row(60, 1, 2), now=BOOT)
        mt.append(self.log, row(75, 1, 2), now=BOOT)
        self.assertEqual(len(mt.load(self.log)), 2)

    def test_old_rows_are_trimmed(self):
        mt.append(self.log, row(0, 1, 2, boot=BOOT - dt.timedelta(days=40)), now=BOOT)
        mt.append(self.log, row(0, 1, 2, boot=BOOT - dt.timedelta(days=10)), now=BOOT)
        mt.append(self.log, row(0, 1, 2), now=BOOT)
        rows = mt.load(self.log)
        self.assertEqual(len(rows), 2)
        self.assertFalse(self.log.with_suffix(".tmp").exists())

    def test_rows_just_past_retention_wait_for_a_batch_trim(self):
        mt.append(self.log, row(0, 1, 2, boot=BOOT - dt.timedelta(days=30, hours=12)), now=BOOT)
        mt.append(self.log, row(0, 1, 2), now=BOOT)
        self.assertEqual(len(mt.load(self.log)), 2)  # under a day past: no rewrite yet

    def test_a_failed_trim_still_keeps_the_reading(self):
        mt.append(self.log, row(0, 1, 2, boot=BOOT - dt.timedelta(days=40)), now=BOOT)
        with mock.patch.object(mt.os, "replace", side_effect=PermissionError("in use")):
            mt.append(self.log, row(0, 1, 2), now=BOOT)
        self.assertEqual(len(mt.load(self.log)), 2)  # appended; trimmed on a later run

    def test_corrupt_line_is_skipped(self):
        self.log.parent.mkdir(parents=True)
        self.log.write_text("not json\n" + json.dumps(row(60, 1, 2)) + "\n{\"ts\": 1}\n", encoding="utf-8")
        self.assertEqual(len(mt.load(self.log)), 1)

    def test_missing_log_reports_how_to_start(self):
        self.assertIn("register-memory-trend.ps1", mt.report(mt.analyze(mt.load(self.log)), self.log))


class StatusLine(unittest.TestCase):
    def test_forms(self):
        pending = mt.status_line(mt.analyze([], live=row(20, 1100, 2700)))
        self.assertTrue(pending.startswith("Kernel: pool 1.1 GB nonpaged + 2.6 GB paged (baseline pending"))
        self.assertIn("up 0.3 h", pending)
        self.assertIn("restart not advised (advisory, dev-env#1845)", pending)
        flat = mt.status_line(mt.analyze([row(60, 1000, 2000)], live=row(600, 1000, 2100)))
        self.assertIn("(+0.1 GB since the hour-1 baseline)", flat)
        self.assertIn("commit 27.3 GB of 65.1 GB", flat)
        leak = mt.status_line(mt.analyze([row(60, 1000, 2000)], live=row(4320, 1500, 4000)))
        self.assertIn("up 3.0 days", leak)
        self.assertIn("restart advised (pool +2.4 GB; advisory, dev-env#1845)", leak)

    def test_skill_carries_the_kernel_line_and_rule(self):
        text = " ".join(SKILL.read_text(encoding="utf-8").split())
        self.assertIn("memory-trend.py status", text)
        self.assertIn("never holds a start", text)


class Main(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "memory-trend.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def run_main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = mt.main([*argv, "--log", str(self.log)])
        return rc, out.getvalue()

    def test_failed_reading_appends_nothing_and_logs_why(self):
        with mock.patch.object(mt, "read_live", side_effect=RuntimeError("powershell exit 1: denied")):
            rc, _ = self.run_main("sample")
            self.assertEqual(rc, 1)
            self.assertFalse(self.log.exists())
            self.assertIn("denied", (self.log.parent / "memory-trend-errors.log").read_text(encoding="utf-8"))
            rc, out = self.run_main("status")
            self.assertEqual((rc, out.strip()), (0, "Kernel: unread (powershell exit 1: denied)"))

    def test_any_sample_failure_is_logged(self):
        with mock.patch.object(mt, "read_live", return_value=row(70, 1000, 2000)), \
                mock.patch.object(mt, "append", side_effect=PermissionError("disk")):
            self.assertEqual(self.run_main("sample")[0], 1)
        self.assertIn("PermissionError: disk",
                      (self.log.parent / "memory-trend-errors.log").read_text(encoding="utf-8"))

    def test_errors_log_is_capped(self):
        errors = Path(self.tmp.name) / "memory-trend-errors.log"
        errors.write_text("old line\n" * (mt.ERRORS_CAP_BYTES // 9 + 10), encoding="utf-8")
        mt._record_error(errors, "new")
        self.assertLess(errors.stat().st_size, mt.ERRORS_CAP_BYTES)
        self.assertTrue(errors.read_text(encoding="utf-8").rstrip().endswith("new"))

    def test_status_uses_a_short_timeout(self):
        with mock.patch.object(mt, "read_live", return_value=row(70, 1000, 2000)) as live:
            self.run_main("status")
        self.assertEqual(live.call_args.kwargs["timeout"], mt.STATUS_TIMEOUT_SECONDS)

    def test_sample_then_status(self):
        with mock.patch.object(mt, "read_live", return_value=row(70, 1000, 2000)):
            self.assertEqual(self.run_main("sample")[0], 0)
        with mock.patch.object(mt, "read_live", return_value=row(700, 1000, 2600)):
            rc, out = self.run_main("status")
        self.assertIn("+0.6 GB since the hour-1 baseline", out)
        self.assertEqual(len(mt.load(self.log)), 1)  # status writes nothing


class ReadLive(unittest.TestCase):
    def fake(self, stdout="", returncode=0, stderr=""):
        return lambda *a, **k: subprocess.CompletedProcess(a, returncode, stdout, stderr)

    def test_parses_and_adds_time_and_used_percent(self):
        payload = {k: v for k, v in row(0, 1000, 2000).items() if k not in ("ts", "used_pct")}
        s = mt.read_live(run=self.fake(json.dumps(payload)), now=BOOT)
        self.assertEqual(mt._parse_time(s["ts"]), mt._aware(BOOT))
        self.assertEqual(s["used_pct"], 84.7)

    def test_failures_raise_a_short_reason(self):
        with self.assertRaisesRegex(RuntimeError, "exit 1: Access denied"):
            mt.read_live(run=self.fake(returncode=1, stderr="Access denied\nmore"))
        with self.assertRaisesRegex(RuntimeError, "not JSON"):
            mt.read_live(run=self.fake("garbage"))
        with self.assertRaisesRegex(RuntimeError, "lacks a required field"):
            mt.read_live(run=self.fake(json.dumps({"boot": "2026-12-31T10:00:00+00:00"})))
        with self.assertRaisesRegex(RuntimeError, "lacks a required field"):
            mt.read_live(run=self.fake("[1, 2]"))
        if mt.os.name != "nt":
            with self.assertRaisesRegex(RuntimeError, "not Windows"):
                mt.read_live()


if __name__ == "__main__":
    unittest.main(verbosity=2)
