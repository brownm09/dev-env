#!/usr/bin/env python3
"""Find what is slowing a workstream manager's sessions down, and say what would fix it.

Purpose: read host, emulator, Docker, merge-queue, CI and session data, and report each stall
with its evidence, likely cause and suggested fix; it never acts on one. dev-env#1867, ADR-187.
A live reading first runs the reclaim sweep every memory check triggers, which is a separate
module with its own rules (dev-env#1881, ADR-188).

    pyw -3 throughput-check.py sample           take a reading and log it (ClaudeThroughputCheck, every 10 min)
    py -3 throughput-check.py status            one `Throughput:` line: from the logged reading if it
                                                is under FRESH_MINUTES old, else from a live one
    py -3 throughput-check.py report [--latest] one numbered finding per stall, from a live reading
                                                (or, with --latest, from the logged one)
    py -3 throughput-check.py latest            the `Throughput:` line from the logged reading, with
                                                no external calls (a manager's report turns)

`status`, `report` and `latest` take `--sessions FILE`, the JSON a manager's `list_sessions`
returned, to find quiet child sessions and to name the session a busy process runs for;
`--repo OWNER/NAME` (repeatable) overrides the repos, which otherwise come from the `Repos:`
lines of the workstream files in `~/.claude/workstreams/`.

The check is read-only by construction: every command goes through `guarded_run`, which refuses anything
outside READ_ONLY_COMMANDS, matched argument by argument. That bounds which commands run, not
their side effects, so adb is called only while its server already listens (an adb client with
no server starts one). Each call has a timeout and the whole reading a deadline; a source that
can't be read prints `<source> unread (<why>)` instead of holding the check up.

Only `sample` writes the log: one JSON line per reading in ``Documents\\LOGS\\throughput-check.jsonl``,
outside ``AppData``, appended and trimmed to RETENTION_DAYS once a day. It keeps process names,
CPU, memory and the worktree a process runs from, never a command line, and for CI only the
active runs and each workflow's usual duration. A host, emulator or Docker finding fires only when
a logged reading SUSTAIN_MINUTES to HISTORY_MINUTES older agrees. A failed sample writes its reason
to ``throughput-check-errors.log`` beside the log (capped).

The thresholds below come from the readings of 2027-01-01 named beside each. One day's readings
are a first calibration, not a settled one (ADR-144), so the check only reports: the manager
decides and acts under the rules in the `/workstreams` skill, Step 4.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import shutil
import socket
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _winsubp  # noqa: F401,E402  (no console flash from the pyw-run sampler)
import _docker_lifecycle as lifecycle  # noqa: E402  (file-backed runner that survives a hung child)
import _reclaim_sweep  # noqa: E402

ISSUE = "dev-env#1867"

# --- Thresholds (ADR-187; known-bad and known-good readings from ANGSTROM-B, 2027-01-01) ---------
# Emulator spin. Known-bad: qemu at about 4 cores each with guest load 10 to 15 (12:00), 11 to 18
# (07:30) and 16 to 21 (07:10) after 5 to 6 hours up. Known-good: after a cold reboot, 0.8 and
# 1.3 cores (21:22) with guest load 1.0 to 2.3. Children already waited for "load under 3 or 4".
EMULATOR_CORES = 2.5
EMULATOR_LOAD5 = 6.0
# Every known-bad spin came hours after boot; a cold boot itself runs several cores for minutes.
EMULATOR_MIN_UPTIME_MINUTES = 30
# Host. Known-bad: CPU 96 to 100% (12:14), memory 98.8% (an uncapped Jest suite). Known-good: CPU
# 45% after the reboot, memory 65% (07:51). 90% memory is the /workstreams hold line (interim,
# dev-env#1794), so the two agree.
HOST_CPU_PCT = 90.0
HOST_MEMORY_PCT = 90.0
# "Sustained": a logged reading this many minutes older agrees. The sampler runs every 10
# minutes, so two consecutive samples qualify and one busy build does not.
SUSTAIN_MINUTES = 8
HISTORY_MINUTES = 30
# The queue head counts as held while readings no more than this far apart keep it there.
QUEUE_GAP_MINUTES = 25
# A working session with no activity this long. Working sessions showed activity within seconds
# (21:20); no known-bad reading yet, so this one is reasoned, not measured.
QUIET_SESSION_MINUTES = 20
# Merge queue: an entry takes 25 to 30 minutes at build concurrency 1 (09:23), so the same pull
# request at the head for this long is stuck. Known-bad drops: lifting-logbook#3546 (12:14).
QUEUE_HEAD_MINUTES = 60
DROP_WINDOW_HOURS = 24
# CI: a run still going after this many times the median of the workflow's recent runs.
RUN_FACTOR = 2.0
RUN_FLOOR_MINUTES = 30
RUN_MIN_SAMPLES = 5
# A Deploy run waiting at an environment gate. Known-bad: run 53189539437 waited 1 h 40 m (21:22).
GATE_MINUTES = 30
# Timeouts, seconds. adb hung for good at 21:22 (lifting-logbook#3266); a live answer takes < 2 s.
ADB_TIMEOUT = 10
POWERSHELL_TIMEOUT = 45
GH_TIMEOUT = 20
DOCKER_TIMEOUT = 15
# The whole reading stops starting calls after this, inside the task's 4-minute limit.
DEADLINE_SECONDS = 180
ADB_PORT = 5037
RETENTION_DAYS = 14
TOP_PROCESSES = 5
MAX_ANCESTORS = 10
FRESH_MINUTES = 5
STALE_LATEST_MINUTES = 25
ERRORS_CAP_BYTES = 256 * 1024

EMULATOR_GUEST_CMD = "cat /proc/loadavg; top -b -n 1 -m 5 -o %CPU,ARGS"

_PS = (
    "$ErrorActionPreference='Stop';"
    "$o=Get-CimInstance Win32_OperatingSystem;"
    "$c=(Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter \"Name='_Total'\").PercentProcessorTime;"
    "$perf=@(Get-CimInstance Win32_PerfFormattedData_PerfProc_Process |"
    " Where-Object { $_.Name -ne '_Total' -and $_.Name -ne 'Idle' } |"
    " ForEach-Object { [pscustomobject]@{pid=[int]$_.IDProcess; cpu=[int]$_.PercentProcessorTime;"
    " mem_mb=[math]::Round($_.WorkingSetPrivate/1MB)} });"
    "$procs=@(Get-CimInstance Win32_Process | ForEach-Object { $s=$null;"
    " try { $s=$_.CreationDate.ToUniversalTime().ToString('s')+'+00:00' } catch {};"
    " [pscustomobject]@{pid=[int]$_.ProcessId; ppid=[int]$_.ParentProcessId; name=$_.Name;"
    " cmd=$_.CommandLine; start=$s} });"
    "[pscustomobject]@{cpu_pct=$c; total_mb=[math]::Round($o.TotalVisibleMemorySize/1KB);"
    " free_mb=[math]::Round($o.FreePhysicalMemory/1KB); perf=$perf; procs=$procs}"
    " | ConvertTo-Json -Compress -Depth 4"
)

_QUEUE_QUERY = (
    "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){"
    "mergeQueue(branch:\"main\"){entries(first:50){nodes{position state pullRequest{number}}}}"
    "pullRequests(states:OPEN,first:50,orderBy:{field:UPDATED_AT,direction:DESC}){nodes{number "
    "timelineItems(last:1,itemTypes:[ADDED_TO_MERGE_QUEUE_EVENT,REMOVED_FROM_MERGE_QUEUE_EVENT]){nodes{"
    "__typename ... on RemovedFromMergeQueueEvent{createdAt reason}"
    " ... on AddedToMergeQueueEvent{createdAt}}}}}}}"
)
_RUN_FIELDS = "databaseId,workflowName,status,conclusion,createdAt,startedAt,updatedAt"

_NAME = re.compile(r"[\w.-]+")
_OWNER_ARG = re.compile(r"owner=[\w.-]+")
_NAME_ARG = re.compile(r"name=[\w.-]+")
_REPO_ARG = re.compile(r"[\w.-]+/[\w.-]+")
_SERIAL = re.compile(r"emulator-\d+")

# Every command the check may run, whole. A slot is a fixed string or a compiled pattern the
# argument must match in full; the first slot matches the program's file name without extension,
# so a full path to adb.exe is the same program. Anything else is refused, so no code path can
# reboot, kill, stop, approve or send a mutation (ADR-144).
READ_ONLY_COMMANDS = (
    ("powershell", "-NoProfile", "-NonInteractive", "-Command", _PS),
    ("adb", "-s", _SERIAL, "shell", EMULATOR_GUEST_CMD),
    ("gh", "api", "graphql", "-f", f"query={_QUEUE_QUERY}", "-f", _OWNER_ARG, "-f", _NAME_ARG),
    ("gh", "run", "list", "-R", _REPO_ARG, "--limit", "100", "--json", _RUN_FIELDS),
    tuple(lifecycle.DOCKER) + ("version", "--format", "{{.Server.Version}}"),
)


class RefusedCommand(RuntimeError):
    pass


def _program(arg: str) -> str:
    return Path(str(arg)).stem.lower()


def allowed(args: list) -> bool:
    for pattern in READ_ONLY_COMMANDS:
        if len(args) != len(pattern) or _program(args[0]) != pattern[0]:
            continue
        if all(p.fullmatch(str(a)) if isinstance(p, re.Pattern) else a == p
               for a, p in zip(args[1:], pattern[1:])):
            return True
    return False


class Budget:
    """One deadline for the whole reading: each call gets at most what is left of it."""

    def __init__(self, seconds: float, clock=time.monotonic):
        self.clock, self.end = clock, clock() + seconds

    def left(self) -> float:
        return self.end - self.clock()


def guarded_run(runner, budget=None):
    """Wrap a runner so a command outside READ_ONLY_COMMANDS raises instead of running, and no
    call outlives the reading's deadline."""

    def run(args, timeout=30):
        args = list(args)
        if not allowed(args):
            raise RefusedCommand(f"not a read-only command: {args[:3]}")
        if budget is not None:
            left = budget.left()
            if left < 3:
                return BUDGET, ""
            timeout = min(timeout, left)
        return runner(args, timeout=timeout)

    return run


BUDGET = -2  # a call not started because the reading's deadline had passed


def _failed(code: int, what: str, timeout: float) -> str:
    if code == BUDGET:
        return "out of time for this reading"
    if code == lifecycle.RUN_FAILED:
        return f"{what} timed out after {timeout:g} s"
    return f"{what} exit {code}"


# --- Time helpers ----------------------------------------------------------------------------------

def _now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0)


def _parse(text):
    if not text:
        return None
    try:
        t = _dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=_dt.timezone.utc)


def _minutes(later: _dt.datetime, earlier) -> float:
    return (later - earlier).total_seconds() / 60 if earlier else 0.0


def _span(minutes: float) -> str:
    minutes = int(round(minutes))
    if minutes < 60:
        return f"{minutes} m"
    return f"{minutes // 60} h {minutes % 60} m"


def _local(t: _dt.datetime) -> str:
    return t.astimezone().strftime("%H:%M")


# --- Reading ---------------------------------------------------------------------------------------

GIT_ROOT = Path.home() / "Git"


def _norm(path) -> str:
    return str(path or "").replace("\\", "/").rstrip("/").lower()


def worktree_of(cmd, git_root=None) -> str:
    """The checkout a command line runs from, relative to ~/Git: `repo`,
    `repo/.claude/worktrees/<name>` or `repo-wt/<name>`. Only paths under the user's own Git
    folder count, so Git for Windows' `C:\\Program Files\\Git\\bin` is not a checkout."""
    root = _norm(git_root or GIT_ROOT) + "/"
    text = _norm(cmd)
    i = text.find(root)
    if i < 0:
        return ""
    parts = re.split(r"[/\"\s]", text[i + len(root):])
    if not parts or not parts[0]:
        return ""
    if len(parts) >= 4 and parts[1] == ".claude" and parts[2] == "worktrees" and parts[3]:
        return "/".join(parts[:4])
    if parts[0].endswith("-wt") and len(parts) >= 2 and parts[1]:
        return "/".join(parts[:2])
    return parts[0]


def session_for_worktree(worktree: str, sessions: list) -> str:
    """The session whose folder is exactly this checkout."""
    if not worktree:
        return ""
    want = "/git/" + _norm(worktree)
    for s in sessions:
        if _norm(s.get("cwd", "")).endswith(want):
            return s.get("sessionId", "")
    return ""


def _ancestors(pid: int, procs: dict) -> list:
    """Parent process ids, nearest first, so a session can be matched without the command
    lines (which are never logged)."""
    out, cur = [], procs.get(pid, {}).get("ppid")
    while cur and cur not in out and len(out) < MAX_ANCESTORS:
        out.append(cur)
        cur = procs.get(cur, {}).get("ppid")
    return out


def read_host(run) -> dict:
    code, out = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS], timeout=POWERSHELL_TIMEOUT)
    if code != 0:
        return {"unread": _failed(code, "powershell", POWERSHELL_TIMEOUT)}
    raw = json.loads(out)
    if not isinstance(raw, dict) or not isinstance(raw.get("total_mb"), (int, float)) \
            or not isinstance(raw.get("free_mb"), (int, float)):
        return {"unread": "powershell output lacks memory figures"}
    total = raw["total_mb"]
    procs = {p["pid"]: p for p in raw.get("procs") or [] if isinstance(p, dict) and p.get("pid")}
    perf = [p for p in raw.get("perf") or [] if isinstance(p, dict) and p.get("pid")]

    def describe(p):
        info = procs.get(p["pid"], {})
        return {"name": info.get("name") or "?", "pid": p["pid"], "cores": round((p.get("cpu") or 0) / 100, 1),
                "mem_mb": p.get("mem_mb") or 0, "worktree": worktree_of(info.get("cmd")),
                "ancestors": _ancestors(p["pid"], procs)}

    top_cpu = [describe(p) for p in sorted(perf, key=lambda p: -(p.get("cpu") or 0))[:TOP_PROCESSES]]
    top_mem = [describe(p) for p in sorted(perf, key=lambda p: -(p.get("mem_mb") or 0))[:TOP_PROCESSES]]
    cpu_by_pid = {p["pid"]: p.get("cpu") or 0 for p in perf}
    emulators = []
    for p in procs.values():
        if not str(p.get("name", "")).lower().startswith("qemu-system"):
            continue
        port = re.search(r"-port\s+(\d+)", p.get("cmd") or "")
        emulators.append({"serial": f"emulator-{port.group(1)}" if port else "", "pid": p["pid"],
                          "start": p.get("start"), "cores": round(cpu_by_pid.get(p["pid"], 0) / 100, 1)})
    names = {str(p.get("name", "")).lower() for p in procs.values()}
    return {"cpu_pct": raw.get("cpu_pct"),
            "memory_pct": round(100 - 100 * raw["free_mb"] / total, 1) if total else None,
            "top_cpu": top_cpu, "top_mem": top_mem,
            "emulators": sorted(emulators, key=lambda e: (e["serial"], e["pid"])),
            "docker_backend": lifecycle.BACKEND_IMAGE.lower() in names,
            "adb_process": "adb.exe" in names or "adb" in names}


def parse_guest(out: str) -> dict:
    guest = {"load1": None, "load5": None, "load15": None, "top": []}
    for line in out.replace("\r\n", "\n").splitlines():
        parts = line.split()
        if len(parts) >= 3 and guest["load1"] is None:
            try:
                guest["load1"], guest["load5"], guest["load15"] = (float(x) for x in parts[:3])
                continue
            except ValueError:
                pass
        m = re.match(r"^\s*(\d+(?:\.\d+)?)\s+(\S.*)$", line)
        if m and guest["load1"] is not None and len(guest["top"]) < 3:
            name = m.group(2).split()[0].rsplit("/", 1)[-1]
            if name != "top":
                guest["top"].append({"name": name, "cpu": float(m.group(1))})
    return guest


def find_adb():
    """The SDK's adb, the one the emulator lanes use, else the one on PATH."""
    for root in (os.environ.get("ANDROID_SDK_ROOT"), os.environ.get("ANDROID_HOME"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk")):
        if root:
            exe = os.path.join(root, "platform-tools", "adb.exe" if os.name == "nt" else "adb")
            if os.path.isfile(exe):
                return exe
    return shutil.which("adb")


def adb_server_listening(port: int = ADB_PORT) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            return True
    except OSError:
        return False


def read_guests(run, emulators: list, adb=None, listening=None) -> dict:
    """Fill each emulator's guest load. adb is asked only while its server listens (a client with
    no server starts one); after one timeout the rest are skipped, since a hung server hangs every
    call. Returns {"state": ok | hung | not found | no server, "serial": the one that hung}."""
    adb = adb if adb is not None else find_adb()
    if not adb:
        return {"state": "not found"}
    if not (listening if listening is not None else adb_server_listening()):
        return {"state": "no server"}
    for emu in emulators:
        if not emu.get("serial"):
            continue
        code, out = run([adb, "-s", emu["serial"], "shell", EMULATOR_GUEST_CMD], timeout=ADB_TIMEOUT)
        if code == lifecycle.RUN_FAILED:
            return {"state": "hung", "serial": emu["serial"]}
        if code == BUDGET:
            return {"state": "out of time"}
        if code == 0:
            emu["guest"] = parse_guest(out)
        else:
            emu["guest_error"] = f"adb exit {code}"
    return {"state": "ok"}


def read_docker(run, backend_running: bool) -> dict:
    if not backend_running:
        return {"running": False}
    if not shutil.which(lifecycle.DOCKER[0]):
        return {"running": True, "unread": "docker not found"}
    code, out = run(lifecycle.DOCKER + ["version", "--format", "{{.Server.Version}}"], timeout=DOCKER_TIMEOUT)
    if code == BUDGET:
        return {"running": True, "unread": "out of time for this reading"}
    last = lifecycle.last_answer()
    return {"running": True, "answering": None if code == lifecycle.RUN_FAILED else (code == 0 and bool(out.strip())),
            "last_answer": _dt.datetime.fromtimestamp(last, _dt.timezone.utc).isoformat() if last else None}


def summarize_runs(runs: list) -> dict:
    """Only what the judge needs: each workflow's usual successful duration, the active runs, and
    the newest run of each workflow that wasn't cancelled (to tell a superseded gate wait)."""
    durations, active, newest = {}, [], {}
    for r in runs:
        if not isinstance(r, dict):
            continue
        name = r.get("workflowName")
        if r.get("status") == "completed" and r.get("conclusion") == "success":
            a, b = _parse(r.get("startedAt") or r.get("createdAt")), _parse(r.get("updatedAt"))
            if a and b:
                durations.setdefault(name, []).append(_minutes(b, a))
        if r.get("status") in ("in_progress", "queued", "waiting"):
            active.append({k: r.get(k) for k in ("databaseId", "workflowName", "status", "createdAt",
                                                  "startedAt", "updatedAt")})
        if r.get("conclusion") != "cancelled":
            created = r.get("createdAt") or ""
            if created > newest.get(name, ""):
                newest[name] = created
    usual = {k: round(statistics.median(v), 1) for k, v in durations.items() if len(v) >= RUN_MIN_SAMPLES}
    return {"usual": usual, "active": active, "newest": newest}


def read_repo(run, repo: str) -> dict:
    owner, _, name = repo.partition("/")
    result = {}
    if not (_NAME.fullmatch(owner) and _NAME.fullmatch(name)):
        return {"queue_unread": "not an owner/name", "runs_unread": "not an owner/name"}
    if not shutil.which("gh"):
        return {"queue_unread": "gh not found", "runs_unread": "gh not found"}
    code, out = run(["gh", "api", "graphql", "-f", f"query={_QUEUE_QUERY}", "-f", f"owner={owner}",
                     "-f", f"name={name}"], timeout=GH_TIMEOUT)
    try:
        if code != 0:
            raise ValueError(_failed(code, "gh", GH_TIMEOUT))
        data = json.loads(out)["data"]["repository"]
        queue = ((data.get("mergeQueue") or {}).get("entries") or {}).get("nodes") or []
        result["queue"] = [{"pr": (e.get("pullRequest") or {}).get("number"), "position": e.get("position"),
                            "state": e.get("state")} for e in queue]
        queued = {e["pr"] for e in result["queue"]}
        result["dropped"] = []
        for pr in (data.get("pullRequests") or {}).get("nodes") or []:
            events = (pr.get("timelineItems") or {}).get("nodes") or []
            last = events[-1] if events else None
            if last and last.get("__typename") == "RemovedFromMergeQueueEvent" and pr["number"] not in queued:
                result["dropped"].append({"pr": pr["number"], "at": last.get("createdAt"), "reason": last.get("reason")})
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        result["queue_unread"] = str(exc) or type(exc).__name__
    code, out = run(["gh", "run", "list", "-R", repo, "--limit", "100", "--json", _RUN_FIELDS], timeout=GH_TIMEOUT)
    try:
        if code != 0:
            raise ValueError(_failed(code, "gh", GH_TIMEOUT))
        runs = json.loads(out)
        if not isinstance(runs, list):
            raise ValueError("gh run list output is not a list")
        result["runs"] = summarize_runs(runs)
    except (ValueError, TypeError, AttributeError) as exc:
        result["runs_unread"] = str(exc) or type(exc).__name__
    return result


def _source(fn, *args, fallback):
    """Run one source reader; any surprise becomes `unread`, never a crash of the whole reading."""
    try:
        return fn(*args)
    except RefusedCommand:
        raise
    except Exception as exc:  # noqa: BLE001 -- one bad source must not cost the others
        return fallback(f"{type(exc).__name__}")


def take_reading(run, repos: list, now=None, budget=None, adb=None, adb_listening=None) -> dict:
    run = guarded_run(run, budget or Budget(DEADLINE_SECONDS))
    reading = {"ts": (now or _now()).isoformat()}
    host = _source(read_host, run, fallback=lambda why: {"unread": why})
    reading["host"] = host
    if "unread" not in host:
        if host["emulators"]:
            adb_state = _source(lambda: read_guests(run, host["emulators"], adb, adb_listening),
                                fallback=lambda why: {"state": f"unread ({why})"})
            reading["adb"] = adb_state
        reading["docker"] = _source(read_docker, run, host["docker_backend"],
                                    fallback=lambda why: {"running": True, "unread": why})
    reading["repos"] = {repo: _source(read_repo, run, repo,
                                      fallback=lambda why: {"queue_unread": why, "runs_unread": why})
                        for repo in repos}
    return reading


# --- Judging ---------------------------------------------------------------------------------------

def _agreeing(history: list, now: _dt.datetime, test) -> bool:
    """True when a reading SUSTAIN_MINUTES to HISTORY_MINUTES older also passes."""
    for old in history:
        t = _parse(old.get("ts"))
        if t and SUSTAIN_MINUTES <= _minutes(now, t) <= HISTORY_MINUTES and test(old):
            return True
    return False


def _emu_key(emu) -> str:
    return emu.get("serial") or f"pid {emu.get('pid')}"


def _emu_spinning(emu, adb_hung: bool, now) -> bool:
    """qemu busy on the host, up long enough not to be booting, and the guest loaded too; only
    when adb hung (no one can look) does the host side decide alone."""
    if (emu.get("cores") or 0) < EMULATOR_CORES:
        return False
    if _minutes(now, _parse(emu.get("start"))) < EMULATOR_MIN_UPTIME_MINUTES:
        return False
    guest = emu.get("guest")
    if guest is None:
        return adb_hung
    return (guest.get("load5") or 0) >= EMULATOR_LOAD5


def _adb_hung(reading) -> bool:
    return (reading.get("adb") or {}).get("state") == "hung"


def _name_process(p: dict, sessions: list) -> str:
    sid = ""
    if sessions:
        by_pid = {s.get("pid"): s.get("sessionId", "") for s in sessions if s.get("pid")}
        for a in [p.get("pid")] + list(p.get("ancestors") or []):
            if a in by_pid:
                sid = by_pid[a]
                break
        sid = sid or session_for_worktree(p.get("worktree", ""), sessions)
    where = f" in {p['worktree']}" if p.get("worktree") else ""
    who = f" (session {sid})" if sid else ""
    return f"{p['name']} pid {p['pid']}{where}{who}"


def _judge_host(host, history, now, sessions, findings, summary):
    summary.append(f"CPU {host.get('cpu_pct')}%, memory {host.get('memory_pct')}%")
    for key, label, limit, top_key, unit in (
        ("cpu_pct", "CPU", HOST_CPU_PCT, "top_cpu", "cores"),
        ("memory_pct", "memory", HOST_MEMORY_PCT, "top_mem", "mem_mb"),
    ):
        value = host.get(key)
        if value is None or value < limit:
            continue
        if not _agreeing(history, now, lambda old, k=key: ((old.get("host") or {}).get(k) or 0) >= limit):
            summary.append(f"{label} high in one reading")
            continue
        tops = "; ".join(f"{_name_process(p, sessions)} {p[unit]}{' cores' if unit == 'cores' else ' MB'}"
                         for p in host.get(top_key, [])[:3])
        findings.append({
            "signal": "host", "subject": f"host {label} {value}% for {SUSTAIN_MINUTES}+ m",
            "evidence": f"{label} at or above {limit:g}% in this and an earlier reading; top: {tops}",
            "cause": "the processes above; a session-owned one is named by its checkout or session",
            "fix": "ask the named session what the process is and to stop or cap it if its work can "
                   "spare it (a full suite: through test-slot.py, turbo --concurrency=1); a leftover from "
                   "a finished session's checkout may be stopped"})


def _judge_emulators(reading, host, history, now, findings, summary):
    hung = _adb_hung(reading)
    for emu in host.get("emulators", []):
        if not _emu_spinning(emu, hung, now):
            continue
        key = _emu_key(emu)
        if not _agreeing(history, now, lambda old: any(
                _emu_key(e) == key and _emu_spinning(e, _adb_hung(old), _parse(old.get("ts")))
                for e in (old.get("host") or {}).get("emulators", []))):
            summary.append(f"{key} busy in one reading")
            continue
        guest = emu.get("guest")
        tops = ", ".join(f"{t['name']} {t['cpu']:g}%" for t in (guest or {}).get("top", []))
        load = f"{guest.get('load1')}/{guest.get('load5')}/{guest.get('load15')}" if guest else "unread (adb hung)"
        findings.append({
            "signal": "emulator",
            "subject": f"{key} spinning ({emu['cores']} cores, guest load {guest.get('load5') if guest else 'unread'})",
            "evidence": f"qemu pid {emu.get('pid')} at {emu['cores']} host cores (limit {EMULATOR_CORES}) in this and "
                        f"an earlier reading, guest load {load}, up {_span(_minutes(now, _parse(emu.get('start'))))}; "
                        f"guest top: {tops or 'unread'}",
            "cause": "long-uptime idle spin (system services such as sensors-service.multihal busy with no app "
                     "work), unless the guest top shows the app under test",
            "fix": f"cold-reboot {key} once no child holds its lane (stop it, start with -no-snapshot-load)"})
    emus = [e for e in host.get("emulators", []) if e.get("serial")]
    if emus:
        summary.append("emulators " + ", ".join(f"{e['serial'][-4:]} {e['cores']} cores" for e in emus))


def _judge_adb(reading, unread, findings):
    adb = reading.get("adb") or {}
    state = adb.get("state")
    if state == "hung":
        findings.append({
            "signal": "emulator", "subject": f"adb server not answering (no answer in {ADB_TIMEOUT} s)",
            "evidence": f"adb shell on {adb.get('serial')} gave no answer in {ADB_TIMEOUT} s; the server listens on "
                        f"port {ADB_PORT}",
            "cause": "a hung adb server (lifting-logbook#3266); every lane's adb call waits on it",
            "fix": "adb kill-server, then adb start-server, once no child is mid-step on a lane; "
                   "then tell lane holders to set their port forwards again"})
    elif state and state != "ok":
        unread.append(f"adb unread ({state})")


def _judge_docker(reading, history, now, unread, findings):
    docker = reading.get("docker") or {}
    if docker.get("unread"):
        unread.append(f"Docker unread ({docker['unread']})")
        return
    if not docker.get("running") or docker.get("answering") is True:
        return

    def silent(old):
        d = old.get("docker") or {}
        return d.get("running") and d.get("answering") is not True and not d.get("unread")

    if not _agreeing(history, now, silent):
        return  # a starting engine is silent for a while too
    last = _parse(docker.get("last_answer"))
    since = f", last answered {_local(last)} ({_span(_minutes(now, last))} ago)" if last else ""
    findings.append({
        "signal": "docker", "subject": "Docker engine not answering",
        "evidence": f"Docker Desktop's backend runs but `docker version` "
                    f"{'timed out' if docker.get('answering') is None else 'failed'} in this and an earlier reading{since}",
        "cause": "a hung engine; the Docker watchdog repairs it on its own schedule",
        "fix": "the global CLAUDE.md Docker recovery: docker-watchdog.py --status, free memory and disk, "
               "stop the hung processes, run the ClaudeDockerStart task, wait for docker info"})


def _head_since(repo, pr, history, now):
    """When the unbroken run of readings with this PR at the queue head began, or None."""
    first, later = None, now
    for old in sorted(history, key=lambda o: o.get("ts", ""), reverse=True):
        t = _parse(old.get("ts"))
        if not t or t >= now:
            continue
        queue = ((old.get("repos") or {}).get(repo) or {}).get("queue")
        if queue is None:
            continue  # this reading didn't read the queue: neither breaks nor extends the run
        if _minutes(later, t) > QUEUE_GAP_MINUTES:
            break
        if not any(e.get("pr") == pr and e.get("position") == 1 for e in queue):
            break
        first, later = t, t
    return first


def _judge_queue(repo, data, history, now, findings):
    for drop in data.get("dropped", []):
        t = _parse(drop.get("at"))
        if not t or _minutes(now, t) > DROP_WINDOW_HOURS * 60:
            continue
        reason = drop.get("reason") or "not given"
        findings.append({
            "signal": "merge queue", "subject": f"{repo}#{drop['pr']} dropped from the merge queue",
            "evidence": f"removed {_local(t)} ({_span(_minutes(now, t))} ago), reason: {reason}; still open and not queued",
            "cause": f"GitHub's reason: {reason}",
            "fix": "if it was removed by hand, ask before re-queueing; otherwise tell the PR's session to merge "
                   "origin/main, fix the conflict or check, and re-queue"})
    for entry in data.get("queue", []):
        if entry.get("state") == "UNMERGEABLE":
            findings.append({"signal": "merge queue", "subject": f"{repo}#{entry['pr']} unmergeable in the queue",
                             "evidence": f"position {entry.get('position')}, state UNMERGEABLE",
                             "cause": "a conflict with an entry ahead of it",
                             "fix": "tell the PR's session to update its branch and re-queue"})
        if entry.get("position") == 1:
            first = _head_since(repo, entry.get("pr"), history, now)
            if first and _minutes(now, first) >= QUEUE_HEAD_MINUTES:
                findings.append({"signal": "merge queue",
                                 "subject": f"{repo}#{entry['pr']} at the queue head {_span(_minutes(now, first))}",
                                 "evidence": f"at position 1 in every reading since {_local(first)}, state {entry.get('state')}",
                                 "cause": "a stuck or slow queue run (usual 25 to 30 m an entry)",
                                 "fix": "read the queue run's job step statuses; re-run a runner fault"})


def _judge_runs(repo: str, runs: dict, now: _dt.datetime) -> list:
    out = []
    usual, newest = runs.get("usual", {}), runs.get("newest", {})
    for r in runs.get("active", []):
        name, rid = r.get("workflowName"), r.get("databaseId")
        url = f"https://github.com/{repo}/actions/runs/{rid}"
        if r.get("status") == "waiting":
            since = _parse(r.get("updatedAt")) or _parse(r.get("createdAt"))
            if not since or _minutes(now, since) < GATE_MINUTES:
                continue
            superseded = (newest.get(name) or "") > (r.get("createdAt") or "")
            out.append({
                "signal": "deploy",
                "subject": f"{repo} {name} run {rid} waiting at a gate {_span(_minutes(now, since))}"
                           + (" (superseded)" if superseded else ""),
                "evidence": f"{url} waiting since about {_local(since)}"
                            + ("; a newer run of this workflow exists" if superseded else ""),
                "cause": "an environment approval no one has given",
                "fix": "don't approve or list this run: a newer run of the workflow replaces it, so handle "
                       "that one (it gets its own finding once it waits)" if superseded else
                       "put it in Waiting on you with the run link, or approve it where the project's rules let the manager"})
        elif name in usual:
            started = _parse(r.get("startedAt")) or _parse(r.get("createdAt"))
            age = _minutes(now, started) if started else 0
            if started and age >= max(RUN_FLOOR_MINUTES, RUN_FACTOR * usual[name]):
                out.append({"signal": "ci", "subject": f"{repo} {name} run {rid} at {_span(age)} (usual {_span(usual[name])})",
                            "evidence": f"{url} {r.get('status')} since {_local(started)}",
                            "cause": "a stuck step, a waiting lock or a starved runner",
                            "fix": "read its jobs' step statuses; re-run a runner fault"})
    return out


def _judge_sessions(sessions, now, findings):
    for s in sessions or []:
        if s.get("state") != "working" or s.get("isArchived"):
            continue
        last = _parse(s.get("lastActivityAt"))
        if last and _minutes(now, last) >= QUIET_SESSION_MINUTES:
            findings.append({"signal": "session", "subject": f"{s.get('name') or s.get('title')} quiet {_span(_minutes(now, last))}",
                             "evidence": f"session {s.get('sessionId')} shows as working, but its last activity "
                                         f"was at {_local(last)}",
                             "cause": "a long wait (lane, CPU, test slot, CI) or a hung tool call",
                             "fix": "read its list_events; message it, or report it if it failed"})


SIGNAL_ORDER = ("emulator", "host", "docker", "merge queue", "ci", "session", "deploy")


def judge(reading: dict, history: list, sessions=None, now=None, sessions_now=None) -> dict:
    """Findings and unread sources for one reading, judged at `now` (the reading's time); session
    quietness is judged at `sessions_now`, the real time, since the session list is current. Pure."""
    now = now or _parse(reading.get("ts")) or _now()
    findings, unread, summary = [], [], []
    host = reading.get("host") or {}
    if "unread" in host:
        unread.append(f"host unread ({host['unread']})")
    else:
        _judge_host(host, history, now, sessions or [], findings, summary)
        _judge_emulators(reading, host, history, now, findings, summary)
        _judge_adb(reading, unread, findings)
        _judge_docker(reading, history, now, unread, findings)
    for repo, data in sorted((reading.get("repos") or {}).items()):
        if "queue_unread" in data:
            unread.append(f"{repo} merge queue unread ({data['queue_unread']})")
        _judge_queue(repo, data, history, now, findings)
        if "runs_unread" in data:
            unread.append(f"{repo} runs unread ({data['runs_unread']})")
        findings.extend(_judge_runs(repo, data.get("runs") or {}, now))
    _judge_sessions(sessions, sessions_now or now, findings)
    findings.sort(key=lambda f: SIGNAL_ORDER.index(f["signal"]))  # the order the skill works them in
    return {"findings": findings, "unread": unread, "summary": summary, "host_read": "unread" not in host}


# --- Output ----------------------------------------------------------------------------------------

def status_line(verdict: dict, prefix: str = "") -> str:
    f = verdict["findings"]
    if f:
        head = f"{len(f)} stall{'s' if len(f) != 1 else ''}: " + "; ".join(x["subject"] for x in f)
    elif verdict["unread"] and not verdict.get("host_read", True):
        head = "host not read, so stalls unknown"
    else:
        head = "no stalls seen" + (" in that reading" if verdict.get("stale") else "")
    parts = ([verdict["stale"]] if verdict.get("stale") else []) + [head] + \
        ([] if f else verdict["summary"]) + verdict["unread"]
    if f:
        parts.append("report: py -3 ~/.claude/scripts/throughput-check.py report")
    return f"Throughput{prefix}: " + " · ".join(parts) + f" (advisory, {ISSUE})"


def report_text(verdict: dict, reading: dict, prefix: str = "") -> str:
    lines = [status_line(verdict, prefix), ""]
    for i, f in enumerate(verdict["findings"], 1):
        lines += [f"{i}. {f['subject']} [{f['signal']}]", f"   Evidence: {f['evidence']}",
                  f"   Likely cause: {f['cause']}", f"   Suggested fix (the manager's to make): {f['fix']}"]
    if not verdict["findings"]:
        lines.append("No stalls found.")
    host = reading.get("host") or {}
    if host.get("top_cpu"):
        lines += ["", "Top CPU: " + "; ".join(f"{p['name']} {p['cores']} cores" + (f" ({p['worktree']})" if p["worktree"] else "")
                                              for p in host["top_cpu"])]
    lines.append("The check changes nothing; thresholds and their sources: ADR-187.")
    return "\n".join(lines)


# --- Log -------------------------------------------------------------------------------------------

def documents_dir() -> Path:
    if os.name == "nt":
        import ctypes

        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    return Path.home() / "Documents"


def default_log() -> Path:
    return documents_dir() / "LOGS" / "throughput-check.jsonl"


def load(log: Path, since=None) -> list:
    """Parseable readings, oldest first; with `since`, only those at or after it."""
    if not log.exists():
        return []
    rows = []
    with open(log, encoding="utf-8") as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            t = _parse(row.get("ts")) if isinstance(row, dict) else None
            if t and (since is None or t >= since):
                rows.append(row)
    return rows


def append(log: Path, reading: dict, now: _dt.datetime) -> None:
    """Append one line; once the oldest line is a day past retention, rewrite without the old ones
    through a temp file of this process's own, so a reader holding the log never loses a reading."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(reading, separators=(",", ":")) + "\n")
    with open(log, encoding="utf-8") as fh:
        first = _parse((json.loads(fh.readline() or "{}") or {}).get("ts"))
    if first and _minutes(now, first) > (RETENTION_DAYS + 1) * 1440:
        cutoff = now - _dt.timedelta(days=RETENTION_DAYS)
        tmp = log.with_name(f"{log.name}.{os.getpid()}.tmp")
        tmp.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in load(log, cutoff)), encoding="utf-8")
        try:
            os.replace(tmp, log)
        except OSError:
            tmp.unlink(missing_ok=True)  # a reader has it open: trim next time


def record_error(log: Path, why: str, now: _dt.datetime) -> None:
    path = log.with_name("throughput-check-errors.log")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > ERRORS_CAP_BYTES:
            path.write_text("", encoding="utf-8")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{now.isoformat()} {why}\n")
    except OSError:
        pass


def workstream_repos(root: Path) -> list:
    repos = set()
    for path in sorted(root.glob("*.md")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            if line.startswith("Repos:"):
                repos.update(re.findall(r"=\s*([\w.-]+/[\w.-]+)", line))
    return sorted(repos)


REGISTER = "powershell -ExecutionPolicy Bypass -File ~/.claude/scripts/register-throughput-check.ps1"


def _stale_note(t: _dt.datetime, now: _dt.datetime) -> str:
    """Leads the line when the logged reading is too old to trust, so it is read before the rest."""
    if _minutes(now, t) <= STALE_LATEST_MINUTES:
        return ""
    return (f"STALE: the last reading is {_span(_minutes(now, t))} old, so current stalls are unknown; "
            f"register the sampler again ({REGISTER}) and run `throughput-check.py status --sessions <list_sessions file>` for a live reading")


def main(argv=None, runner=None, now=None, **reading_kw) -> int:
    ap = argparse.ArgumentParser(description="Report throughput stalls for workstream managers (read-only).")
    ap.add_argument("mode", choices=["sample", "status", "report", "latest"])
    ap.add_argument("--latest", action="store_true", help="report: use the logged reading, no external calls")
    ap.add_argument("--sessions", help="JSON file holding what list_sessions returned")
    ap.add_argument("--repo", action="append", default=None, help="OWNER/NAME; repeatable")
    ap.add_argument("--log", type=Path, default=None)
    ap.add_argument("--workstreams", type=Path, default=Path.home() / ".claude" / "workstreams")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # the status line's separator is U+00B7
    log = args.log or default_log()
    now = now or _now()
    repos = args.repo if args.repo is not None else workstream_repos(args.workstreams)
    if args.mode == "sample":
        _reclaim_sweep.trigger("throughput-check.py sample")  # never raises
        try:
            append(log, take_reading(runner or lifecycle.run, repos, now=now, **reading_kw), now)
        except Exception as exc:  # noqa: BLE001 -- pyw has no console: the reason goes to the errors log
            record_error(log, f"sample failed: {type(exc).__name__}: {exc}", now)
            return 1
        return 0
    sessions = []
    if args.sessions:
        try:
            data = json.loads(Path(args.sessions).read_text(encoding="utf-8"))
            sessions = data if isinstance(data, list) else data.get("sessions", [])
        except (OSError, ValueError, AttributeError) as exc:
            print(f"sessions unread ({type(exc).__name__})", file=sys.stderr)
    window = max(HISTORY_MINUTES, QUEUE_HEAD_MINUTES * 3)
    history = load(log, now - _dt.timedelta(minutes=window + STALE_LATEST_MINUTES))
    logged = history[-1] if history else None
    logged_t = _parse(logged["ts"]) if logged else None
    use_logged = args.mode == "latest" or (args.mode == "report" and args.latest) or \
        (args.mode == "status" and logged_t is not None and _minutes(now, logged_t) <= FRESH_MINUTES)
    if use_logged:
        if not logged:
            print(f"Throughput: STALE: no reading logged in the last {_span(window + STALE_LATEST_MINUTES)}, so "
                  f"stalls are unknown; register the sampler ({REGISTER}) and run `throughput-check.py status --sessions <list_sessions file>` "
                  f"for a live reading (advisory, {ISSUE})")
            return 0
        reading, prefix, history = logged, f" (as of {_local(logged_t)})", history[:-1]
    else:
        _reclaim_sweep.trigger(f"throughput-check.py {args.mode}")
        reading, prefix = take_reading(runner or lifecycle.run, repos, now=now, **reading_kw), ""
    verdict = judge(reading, history, sessions, now=_parse(reading["ts"]), sessions_now=now)
    if use_logged:
        verdict["stale"] = _stale_note(logged_t, now)
    print(report_text(verdict, reading, prefix) if args.mode == "report" else status_line(verdict, prefix))
    return 0


if __name__ == "__main__":
    sys.exit(main())
