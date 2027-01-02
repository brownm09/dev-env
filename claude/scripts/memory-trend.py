#!/usr/bin/env python3
"""Track memory that only a restart gives back, and say when a restart would pay for itself.

Purpose: log kernel pool, commit and the largest processes over uptime (a scheduled task),
report pool growth and leftover processes, and print the `/workstreams` Kernel line.
dev-env#1845, ADR-185.

    pyw -3 memory-trend.py sample     append one reading (the ClaudeMemoryTrend task, every 10 min)
    py -3 memory-trend.py report      pool growth since boot, leftover processes, restart advice
    py -3 memory-trend.py status      one live `Kernel:` line for /workstreams (logs no reading)

`sample` and `status` first run the reclaim sweep every memory check triggers (dev-env#1881).

The log is one JSON line per reading in ``Documents\\LOGS\\memory-trend.jsonl``, outside
``AppData``; rows older than 30 days are trimmed. Times are stored in UTC. A failed reading
appends nothing and writes its reason to ``memory-trend-errors.log`` beside it (capped). Only
process names, PIDs, private bytes and start times are kept, never command lines; if Documents is
redirected to OneDrive, the log syncs with it.

None of the thresholds below is calibrated yet (see ADR-185 and the issue's design record), so
the advice is advisory: nothing holds work on it.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _winsubp  # noqa: F401,E402  (hides the PowerShell console, decodes its output as UTF-8)
import _reclaim_sweep  # noqa: E402

# Pools still rise fast just after boot (combined 2.2 GB at 7 minutes to 3.8 GB at 16 minutes,
# ANGSTROM-B, 2026-12-31), so the baseline is the first reading after this much uptime.
WARMUP_MINUTES = 60
# A baseline taken this late (the task was off, or no one signed in) is named as late.
LATE_BASELINE_MINUTES = 120
# About the headroom between a fresh boot (~83% used) and the 90% hold line: 1/16 of RAM, which
# is 2 GB on ANGSTROM-B's 32 GB. Scaled to RAM so the advice means the same on another machine.
RESTART_GROWTH_FRACTION = 1 / 16
# Leftover process: at least this large, this old, and started after boot-time services.
LEFTOVER_MB = 500
LEFTOVER_HOURS = 12
BOOT_SERVICE_MINUTES = 10
RETENTION_DAYS = 30
ERRORS_CAP_BYTES = 256 * 1024  # a failure every 10 minutes for weeks stays readable
TOP_N = 10
STATUS_TIMEOUT_SECONDS = 15  # a normal reading takes about 2 seconds
ISSUE = "dev-env#1845"

_PS = (
    "$ErrorActionPreference='Stop';"
    "$o=Get-CimInstance Win32_OperatingSystem;"
    "$m=Get-CimInstance Win32_PerfRawData_PerfOS_Memory;"
    "$i=0;"
    "$top=Get-Process | Sort-Object PrivateMemorySize64 -Descending |"
    " Where-Object { $i++ -lt %d -or $_.PrivateMemorySize64 -ge %dMB } |"
    " ForEach-Object { $s=$null; try { $s=$_.StartTime.ToUniversalTime().ToString('s')+'+00:00' } catch {};"
    " [pscustomobject]@{name=$_.ProcessName; pid=$_.Id;"
    " private_mb=[math]::Round($_.PrivateMemorySize64/1MB); start=$s} };"
    "[pscustomobject]@{boot=$o.LastBootUpTime.ToUniversalTime().ToString('s')+'+00:00';"
    " total_mb=[math]::Round($o.TotalVisibleMemorySize/1KB);"
    " free_mb=[math]::Round($o.FreePhysicalMemory/1KB);"
    " nonpaged_mb=[math]::Round($m.PoolNonpagedBytes/1MB);"
    " paged_mb=[math]::Round($m.PoolPagedBytes/1MB);"
    " commit_mb=[math]::Round($m.CommittedBytes/1MB);"
    " commit_limit_mb=[math]::Round($m.CommitLimit/1MB); top=@($top)} | ConvertTo-Json -Compress -Depth 4"
) % (TOP_N, LEFTOVER_MB)  # the 10 largest, plus every process large enough to be a leftover


def documents_dir() -> Path:
    """The real Documents folder (follows OneDrive redirection)."""
    if os.name == "nt":
        import ctypes

        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    return Path.home() / "Documents"


def default_log() -> Path:
    return documents_dir() / "LOGS" / "memory-trend.jsonl"


REQUIRED = ("boot", "total_mb", "free_mb", "nonpaged_mb", "paged_mb", "commit_mb", "commit_limit_mb")


def _aware(t: _dt.datetime) -> _dt.datetime:
    """Times are kept in UTC so uptime and age survive a daylight-saving change; a naive time
    (from a row written before that) is taken as local."""
    return t if t.tzinfo else t.astimezone()


def _parse_time(text):
    try:
        return _aware(_dt.datetime.fromisoformat(text)) if text else None
    except (TypeError, ValueError):
        return None


def _local(text) -> str:
    return _parse_time(text).astimezone().strftime("%Y-%m-%d %H:%M")


def read_live(run=None, now=None, timeout=60) -> dict:
    """One reading. Raises RuntimeError with a short reason when it can't be taken."""
    if run is None:
        if os.name != "nt":
            raise RuntimeError("not Windows")
        run = subprocess.run
    try:
        proc = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS],
                   capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"powershell: {type(exc).__name__}") from exc
    if proc.returncode != 0:
        first = (proc.stderr or "").strip().splitlines()[:1]
        raise RuntimeError(f"powershell exit {proc.returncode}: {first[0] if first else 'no message'}")
    try:
        sample = json.loads(proc.stdout)
    except ValueError as exc:
        raise RuntimeError("powershell: output is not JSON") from exc
    if not isinstance(sample, dict) or any(sample.get(k) is None for k in REQUIRED):
        raise RuntimeError("powershell: output lacks a required field")
    sample["ts"] = _aware(now or _dt.datetime.now(_dt.timezone.utc)).replace(microsecond=0).isoformat()
    total = sample.get("total_mb") or 0
    sample["used_pct"] = round(100 - 100 * sample.get("free_mb", 0) / total, 1) if total else None
    return sample


def load(log: Path) -> list:
    """Every parseable reading, oldest first. A missing log is empty; a corrupt line is skipped."""
    if not log.exists():
        return []
    rows = []
    for line in log.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (isinstance(row, dict) and all(row.get(k) is not None for k in REQUIRED)
                and _parse_time(row.get("ts")) and _parse_time(row.get("boot"))):
            rows.append(row)
    return rows


def append(log: Path, sample: dict, now=None) -> None:
    """Append one reading. Once a day's worth of rows is past RETENTION_DAYS, rewrite the log
    without them (atomic replace); if the replace fails (a reader holds the file), append instead
    and trim on a later run, so the reading is never lost. Only the scheduled task should call
    this: two runs at once can lose a row to each other's rewrite."""
    log.parent.mkdir(parents=True, exist_ok=True)
    cutoff = _aware(now or _dt.datetime.now(_dt.timezone.utc)) - _dt.timedelta(days=RETENTION_DAYS)
    if _oldest(log) < cutoff - _dt.timedelta(days=1):
        kept = [r for r in load(log) if _parse_time(r["ts"]) >= cutoff] + [sample]
        tmp = log.with_suffix(".tmp")
        try:
            tmp.write_text("".join(json.dumps(r) + "\n" for r in kept), encoding="utf-8")
            os.replace(tmp, log)
            return
        except OSError:
            pass
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(sample) + "\n")


def _oldest(log: Path) -> _dt.datetime:
    """The first row's time, read without parsing the whole log; the far future when unknown."""
    try:
        with log.open(encoding="utf-8") as fh:
            t = _parse_time(json.loads(fh.readline()).get("ts"))
    except (OSError, ValueError, AttributeError):
        t = None
    return t or _dt.datetime.max.replace(tzinfo=_dt.timezone.utc)


def restart_growth_mb(total_mb) -> float:
    return total_mb * RESTART_GROWTH_FRACTION


def _pool(row) -> int:
    return int(row.get("nonpaged_mb", 0)) + int(row.get("paged_mb", 0))


def analyze(rows: list, live=None) -> dict:
    """Pool growth, leftovers and restart advice for the boot of the latest reading."""
    logged = len(rows)  # a live reading can be the latest, never its own baseline
    if live is not None:
        rows = rows + [live]
    if not rows:
        return {"latest": None}
    latest = rows[-1]
    boot = _parse_time(latest["boot"])
    this_boot = [r for r in rows[:logged] if abs((_parse_time(r["boot"]) - boot).total_seconds()) < 120]
    warm = boot + _dt.timedelta(minutes=WARMUP_MINUTES)
    baseline = next((r for r in this_boot if _parse_time(r["ts"]) >= warm), None)
    now = _parse_time(latest["ts"])
    out = {"latest": latest, "boot": boot, "uptime_days": (now - boot).total_seconds() / 86400,
           "baseline": baseline, "late": False, "growth_mb": None, "per_day_mb": None,
           "threshold_mb": restart_growth_mb(latest["total_mb"]), "advise": False}
    if baseline is not None:
        base_ts = _parse_time(baseline["ts"])
        out["late"] = base_ts > boot + _dt.timedelta(minutes=LATE_BASELINE_MINUTES)
        out["growth_mb"] = _pool(latest) - _pool(baseline)
        span = (now - base_ts).total_seconds() / 86400
        if span >= 1 / 24:
            out["per_day_mb"] = out["growth_mb"] / span
        out["advise"] = out["growth_mb"] >= out["threshold_mb"]
    leftovers = []
    for p in latest.get("top") or []:
        start = _parse_time(p.get("start"))
        if (start and p.get("private_mb", 0) >= LEFTOVER_MB
                and start >= boot + _dt.timedelta(minutes=BOOT_SERVICE_MINUTES)
                and now - start >= _dt.timedelta(hours=LEFTOVER_HOURS)):
            leftovers.append(dict(p, age_hours=(now - start).total_seconds() / 3600))
    out["leftovers"] = leftovers
    return out


def _gb(mb) -> str:
    return f"{mb / 1024:.1f} GB"


def _signed_gb(mb) -> str:
    return f"{round(mb / 1024, 1) + 0.0:+.1f} GB"  # + 0.0 turns -0.0 into 0.0


def status_line(a: dict) -> str:
    r = a["latest"]
    parts = [f"Kernel: pool {_gb(r['nonpaged_mb'])} nonpaged + {_gb(r['paged_mb'])} paged"]
    if a["baseline"] is None:
        parts[0] += " (baseline pending, first hour after boot)"
    elif a["late"]:
        parts[0] += (f" ({_signed_gb(a['growth_mb'])} since a late baseline at"
                     f" {_local(a['baseline']['ts'])})")
    else:
        parts[0] += f" ({_signed_gb(a['growth_mb'])} since the hour-1 baseline)"
    parts.append(f"commit {_gb(r['commit_mb'])} of {_gb(r['commit_limit_mb'])}")
    days = a["uptime_days"]
    parts.append(f"up {days * 24:.1f} h" if days < 2 else f"up {days:.1f} days")
    if a["leftovers"]:
        parts.append(f"{len(a['leftovers'])} leftover process(es)")
    if a["advise"]:
        parts.append(f"restart advised (pool {_signed_gb(a['growth_mb'])}; advisory, {ISSUE})")
    else:
        parts.append(f"restart not advised (advisory, {ISSUE})")
    return " · ".join(parts)


def report(a: dict, log: Path) -> str:
    if a["latest"] is None:
        return f"No readings in {log}. Register the task: register-memory-trend.ps1."
    r = a["latest"]
    lines = [
        f"Memory trend ({log}), latest reading {_local(r['ts'])}, boot {_local(r['boot'])}"
        f" ({a['uptime_days']:.1f} days up)",
        f"  Used: {r.get('used_pct')}% of {_gb(r['total_mb'])}",
        f"  Pool: {_gb(r['nonpaged_mb'])} nonpaged + {_gb(r['paged_mb'])} paged",
        f"  Commit: {_gb(r['commit_mb'])} of {_gb(r['commit_limit_mb'])}",
    ]
    if a["baseline"] is None:
        lines.append(f"  Growth: baseline pending (first reading {WARMUP_MINUTES} minutes after boot)")
    else:
        rate = ("too soon to rate" if a["per_day_mb"] is None
                else f"{_signed_gb(a['per_day_mb'])} per day of uptime")
        lines.append(f"  Growth: pool {_signed_gb(a['growth_mb'])} since the baseline at"
                     f" {_local(a['baseline']['ts'])} ({rate})")
        if a["late"]:
            lines.append("  The baseline is late (no reading in the first hours after boot), so"
                         " growth before it isn't counted.")
    if a["leftovers"]:
        lines.append(f"  Leftover processes (>= {LEFTOVER_MB} MB, alive >= {LEFTOVER_HOURS} h,"
                     " started after boot):")
        for p in a["leftovers"]:
            lines.append(f"    {p['name']} pid {p['pid']}: {p['private_mb']} MB, {p['age_hours']:.0f} h old")
        lines.append("  Before closing one, see what it is: powershell -NoProfile -Command"
                     " \"Get-CimInstance Win32_Process -Filter 'ProcessId=<pid>' | Select-Object"
                     " CommandLine,ParentProcessId\". A claude process may be a live session.")
    else:
        lines.append("  Leftover processes: none")
    if a["advise"]:
        lines.append(f"Restart advised: pool grew {_signed_gb(a['growth_mb'])} since the baseline"
                     f" (threshold {_gb(a['threshold_mb'])}, 1/16 of RAM). First find the driver behind it with"
                     " PoolMon (docs/kernel-memory.md, section 3), then restart between work:"
                     " Start > Power > Restart, or shutdown /r /t 0. Use Restart, not Shut down:"
                     " with Fast Startup on, Shut down keeps the kernel session. Advisory only;"
                     " nothing holds work on it.")
    else:
        lines.append(f"Restart not advised (threshold: pool growth of {_gb(a['threshold_mb'])},"
                     " 1/16 of RAM, since the baseline). Advisory only.")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("mode", choices=("sample", "report", "status"))
    ap.add_argument("--log", type=Path, default=None, help="log file (default Documents\\LOGS\\memory-trend.jsonl)")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # the status line's separator is U+00B7
    log = args.log or default_log()
    if args.mode == "report":
        print(report(analyze(load(log)), log))
        return 0
    _reclaim_sweep.trigger(f"memory-trend.py {args.mode}")  # never raises
    if args.mode == "status":
        try:
            # A short timeout: a hung CIM query must not stall every manager report.
            print(status_line(analyze(load(log), live=read_live(timeout=STATUS_TIMEOUT_SECONDS))))
        except Exception as exc:  # the report goes on without this line (SKILL.md Step 4)
            print(f"Kernel: unread ({exc})")
        return 0
    try:  # under pyw.exe nothing else would record why a reading failed
        append(log, read_live())
        return 0
    except Exception as exc:
        _record_error(log.parent / "memory-trend-errors.log", f"{type(exc).__name__}: {exc}")
        return 1


def _record_error(path: Path, message: str) -> None:
    """Append one line, keeping the file under ERRORS_CAP_BYTES by dropping its older half."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > ERRORS_CAP_BYTES:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
            path.write_text("".join(lines[len(lines) // 2:]), encoding="utf-8")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{_dt.datetime.now().isoformat(timespec='seconds')} {message}\n")
    except OSError:
        pass  # nowhere left to report to


if __name__ == "__main__":
    sys.exit(main())
