#!/usr/bin/env python3
"""Find what is slowing a workstream manager's sessions down, and say what would fix it.

Purpose: read host, emulator, Docker, merge-queue, CI and session data, and report each stall
with its evidence, likely cause and suggested fix; it never acts on one. dev-env#1867, ADR-187.

    pyw -3 throughput-check.py sample        take a reading and log it (ClaudeThroughputCheck, every 10 min)
    py -3 throughput-check.py status         take a reading, log it, print one `Throughput:` line
    py -3 throughput-check.py report         the same reading, one numbered finding per stall
    py -3 throughput-check.py latest         the `Throughput:` line from the newest logged reading,
                                             with no external calls (a manager's report turns)

`status`, `report` and `latest` take `--sessions FILE`, the JSON a manager's `list_sessions`
returned, to find quiet child sessions and to name the session a busy process runs for;
`--repo OWNER/NAME` (repeatable) overrides the repos, which otherwise come from the `Repos:`
lines of the workstream files in `~/.claude/workstreams/`.

The check is read-only by construction: every command goes through `guarded_run`, which refuses
anything outside READ_ONLY_COMMANDS. Each external call has a timeout, and a source that can't be
read prints `<source> unread (<why>)` instead of holding the check up.

The log is one JSON line per reading in ``Documents\\LOGS\\throughput-check.jsonl``, outside
``AppData``, trimmed to RETENTION_DAYS. It keeps process names, CPU, memory and the worktree a
process runs from, never a command line. A reading taken by `sample` is what later readings call
"sustained": a finding that needs a sustained reading fires only when an earlier reading at least
SUSTAIN_MINUTES old agrees.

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
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _winsubp  # noqa: F401,E402  (no console flash from the pyw-run sampler)
import _docker_lifecycle as lifecycle  # noqa: E402  (file-backed runner that survives a hung child)

ISSUE = "dev-env#1867"

# --- Thresholds (ADR-187; known-bad and known-good readings from ANGSTROM-B, 2027-01-01) ---------
# Emulator spin. Known-bad: qemu at about 4 cores each with guest load 10 to 15 (12:00), 11 to 18
# (07:30) and 16 to 21 (07:10) after 5 to 6 hours up. Known-good: after a cold reboot, 0.8 and
# 1.3 cores (21:22) with guest load 1.0 to 2.3. Children already waited for "load under 3 or 4".
EMULATOR_CORES = 2.5
EMULATOR_LOAD5 = 6.0
# Host. Known-bad: CPU 96 to 100% (12:14), memory 98.8% (an uncapped Jest suite). Known-good: CPU
# 45% after the reboot, memory 65% (07:51). 90% memory is the /workstreams hold line (interim,
# dev-env#1794), so the two agree.
HOST_CPU_PCT = 90.0
HOST_MEMORY_PCT = 90.0
# "Sustained": an earlier reading at least this old agrees. The sampler runs every 10 minutes, so
# two consecutive samples qualify and one busy build does not.
SUSTAIN_MINUTES = 8
HISTORY_MINUTES = 30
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
RETENTION_DAYS = 14
TOP_PROCESSES = 5
STALE_LATEST_MINUTES = 25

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
    "mergeQueue(branch:\"main\"){entries(first:50){nodes{position state enqueuedAt "
    "estimatedTimeToMerge pullRequest{number}}}}"
    "pullRequests(states:OPEN,first:50,orderBy:{field:UPDATED_AT,direction:DESC}){nodes{number "
    "timelineItems(last:1,itemTypes:[ADDED_TO_MERGE_QUEUE_EVENT,REMOVED_FROM_MERGE_QUEUE_EVENT]){nodes{"
    "__typename ... on RemovedFromMergeQueueEvent{createdAt reason}"
    " ... on AddedToMergeQueueEvent{createdAt}}}}}}}"
)

# Every command the check may run, whole: None stands for one argument of any value (a serial, a
# repo owner or name). Only `gh run list` may carry further arguments, since no flag of it
# writes. Anything else is refused, so no code path can reboot, kill, stop or approve (ADR-144).
READ_ONLY_COMMANDS = (
    (("powershell", "-NoProfile", "-NonInteractive", "-Command", _PS), True),
    (("adb", "-s", None, "shell", EMULATOR_GUEST_CMD), True),
    (("gh", "api", "graphql", "-f", f"query={_QUEUE_QUERY}", "-f", None, "-f", None), True),
    (("gh", "run", "list"), False),
    (tuple(lifecycle.DOCKER) + ("version", "--format", "{{.Server.Version}}"), True),
)


class RefusedCommand(RuntimeError):
    pass


def allowed(args: list) -> bool:
    for pattern, whole in READ_ONLY_COMMANDS:
        if len(args) < len(pattern) or (whole and len(args) != len(pattern)):
            continue
        if all(p is None or a == p for a, p in zip(args, pattern)):
            return True
    return False


def guarded_run(runner):
    """Wrap a runner so a command outside READ_ONLY_COMMANDS raises instead of running."""

    def run(args, timeout=30):
        if not allowed(list(args)):
            raise RefusedCommand(f"not a read-only command: {args[:3]}")
        return runner(list(args), timeout=timeout)

    return run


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

_WORKTREE = re.compile(
    r"[A-Za-z]:[\\/](?:[^\\/\"\s]+[\\/])*?Git[\\/]"
    r"(?P<repo>[^\\/\"\s]+)"
    r"(?:[\\/]\.claude[\\/]worktrees[\\/](?P<wt>[^\\/\"\s]+)|(?<=-wt)[\\/](?P<wt2>[^\\/\"\s]+))?",
    re.IGNORECASE,
)


def worktree_of(cmd) -> str:
    """The repo or worktree folder a command line runs from, as `repo` or `repo/worktree`."""
    m = _WORKTREE.search(cmd or "")
    if not m:
        return ""
    wt = m.group("wt") or m.group("wt2")
    return f"{m.group('repo')}/{wt}" if wt else m.group("repo")


def _norm(path: str) -> str:
    return (path or "").replace("\\", "/").rstrip("/").lower()


def session_for_worktree(worktree: str, sessions: list) -> str:
    """The session whose folder is this worktree: the same last folder name for a worktree,
    or `Git/<repo>` for a main checkout."""
    if not worktree:
        return ""
    want = _norm(worktree).split("/")[-1] if "/" in worktree else "git/" + _norm(worktree)
    for s in sessions:
        cwd = _norm(s.get("cwd", ""))
        if (cwd.split("/")[-1] == want) if "/" in worktree else cwd.endswith(want):
            return s.get("sessionId", "")
    return ""


def read_host(run) -> dict:
    code, out = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS], timeout=POWERSHELL_TIMEOUT)
    if code == lifecycle.RUN_FAILED:
        return {"unread": f"powershell timed out after {POWERSHELL_TIMEOUT} s"}
    if code != 0:
        return {"unread": f"powershell exit {code}"}
    try:
        raw = json.loads(out)
    except ValueError:
        return {"unread": "powershell output is not JSON"}
    total = raw.get("total_mb") or 0
    procs = {p["pid"]: p for p in raw.get("procs") or [] if isinstance(p, dict) and p.get("pid")}
    perf = [p for p in raw.get("perf") or [] if isinstance(p, dict) and p.get("pid")]

    def describe(p):
        info = procs.get(p["pid"], {})
        return {"name": info.get("name") or "?", "pid": p["pid"], "cores": round(p.get("cpu", 0) / 100, 1),
                "mem_mb": p.get("mem_mb", 0), "worktree": worktree_of(info.get("cmd")),
                "ancestors": _ancestors(p["pid"], procs)}

    top_cpu = [describe(p) for p in sorted(perf, key=lambda p: -p.get("cpu", 0))[:TOP_PROCESSES]]
    top_mem = [describe(p) for p in sorted(perf, key=lambda p: -p.get("mem_mb", 0))[:TOP_PROCESSES]]
    cpu_by_pid = {p["pid"]: p.get("cpu", 0) for p in perf}
    emulators = []
    for p in procs.values():
        if not str(p.get("name", "")).lower().startswith("qemu-system"):
            continue
        cmd = p.get("cmd") or ""
        port = re.search(r"-port\s+(\d+)", cmd)
        avd = re.search(r"-avd\s+(\S+)", cmd)
        emulators.append({"serial": f"emulator-{port.group(1)}" if port else "", "avd": avd.group(1) if avd else "",
                          "pid": p["pid"], "start": p.get("start"),
                          "cores": round(cpu_by_pid.get(p["pid"], 0) / 100, 1)})
    docker_backend = any(str(p.get("name", "")).lower() == lifecycle.BACKEND_IMAGE for p in procs.values())
    return {"cpu_pct": raw.get("cpu_pct"),
            "memory_pct": round(100 - 100 * raw.get("free_mb", 0) / total, 1) if total else None,
            "free_gb": round(raw.get("free_mb", 0) / 1024, 1), "top_cpu": top_cpu, "top_mem": top_mem,
            "emulators": sorted(emulators, key=lambda e: e["serial"]), "docker_backend": docker_backend}


def _ancestors(pid: int, procs: dict) -> list:
    """Parent process ids, nearest first, so a session can be matched later without the command
    lines (which are never logged)."""
    out, cur = [], procs.get(pid, {}).get("ppid")
    while cur and cur not in out and len(out) < 30:
        out.append(cur)
        cur = procs.get(cur, {}).get("ppid")
    return out


def parse_guest(out: str) -> dict:
    lines = out.replace("\r\n", "\n").splitlines()
    guest = {"load1": None, "load5": None, "load15": None, "top": []}
    for line in lines:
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
            if name not in ("top",):
                guest["top"].append({"name": name, "cpu": float(m.group(1))})
    return guest


def read_guests(run, emulators: list) -> dict:
    """Fill each emulator's guest load. After the first adb timeout the rest are skipped: a hung
    adb server hangs every call."""
    adb = "ok"
    for emu in emulators:
        if not emu.get("serial"):
            continue
        if adb != "ok":
            emu["guest"] = None
            continue
        code, out = run(["adb", "-s", emu["serial"], "shell", EMULATOR_GUEST_CMD], timeout=ADB_TIMEOUT)
        if code == lifecycle.RUN_FAILED:
            adb = f"no answer in {ADB_TIMEOUT} s"
            emu["guest"] = None
        elif code != 0:
            emu["guest"] = None
            emu["guest_error"] = f"adb exit {code}"
        else:
            emu["guest"] = parse_guest(out)
    return {"adb": adb}


def read_docker(run, backend_running: bool) -> dict:
    if not backend_running:
        return {"running": False}
    code, out = run(lifecycle.DOCKER + ["version", "--format", "{{.Server.Version}}"], timeout=DOCKER_TIMEOUT)
    answering = None if code == lifecycle.RUN_FAILED else (code == 0 and bool(out.strip()))
    last = lifecycle.last_answer()
    return {"running": True, "answering": answering,
            "last_answer": _dt.datetime.fromtimestamp(last, _dt.timezone.utc).isoformat() if last else None}


def read_repo(run, repo: str) -> dict:
    owner, _, name = repo.partition("/")
    code, out = run(["gh", "api", "graphql", "-f", f"query={_QUEUE_QUERY}", "-f", f"owner={owner}",
                     "-f", f"name={name}"], timeout=GH_TIMEOUT)
    result = {}
    try:
        if code != 0:
            raise ValueError("timed out" if code == lifecycle.RUN_FAILED else f"gh exit {code}")
        data = json.loads(out)["data"]["repository"]
        queue = ((data.get("mergeQueue") or {}).get("entries") or {}).get("nodes") or []
        result["queue"] = [{"pr": (e.get("pullRequest") or {}).get("number"), "position": e.get("position"),
                            "state": e.get("state"), "enqueued": e.get("enqueuedAt"),
                            "eta_s": e.get("estimatedTimeToMerge")} for e in queue]
        queued = {e["pr"] for e in result["queue"]}
        result["dropped"] = []
        for pr in (data.get("pullRequests") or {}).get("nodes") or []:
            events = (pr.get("timelineItems") or {}).get("nodes") or []
            last = events[-1] if events else None
            if last and last.get("__typename") == "RemovedFromMergeQueueEvent" and pr["number"] not in queued:
                result["dropped"].append({"pr": pr["number"], "at": last.get("createdAt"), "reason": last.get("reason")})
    except (ValueError, KeyError, TypeError) as exc:
        result["queue_unread"] = str(exc) or type(exc).__name__
    code, out = run(["gh", "run", "list", "-R", repo, "--limit", "100", "--json",
                     "databaseId,workflowName,status,conclusion,createdAt,updatedAt,event"], timeout=GH_TIMEOUT)
    try:
        if code != 0:
            raise ValueError("timed out" if code == lifecycle.RUN_FAILED else f"gh exit {code}")
        result["runs"] = [r for r in json.loads(out) if isinstance(r, dict)]
    except (ValueError, TypeError) as exc:
        result["runs_unread"] = str(exc) or type(exc).__name__
    return result


def take_reading(run, repos: list, now=None) -> dict:
    run = guarded_run(run)
    reading = {"ts": (now or _now()).isoformat()}
    host = read_host(run)
    reading["host"] = host
    if "unread" not in host:
        reading["adb"] = read_guests(run, host["emulators"])["adb"] if host["emulators"] else "no emulators"
        reading["docker"] = read_docker(run, host["docker_backend"])
    reading["repos"] = {repo: read_repo(run, repo) for repo in repos}
    return reading


# --- Judging ---------------------------------------------------------------------------------------

def _agreeing(history: list, now: _dt.datetime, test) -> bool:
    """True when a reading at least SUSTAIN_MINUTES old (within HISTORY_MINUTES) also passes."""
    for old in history:
        t = _parse(old.get("ts"))
        if t and SUSTAIN_MINUTES <= _minutes(now, t) <= HISTORY_MINUTES and test(old):
            return True
    return False


def _emu_spinning(emu) -> bool:
    """qemu busy on the host, and the guest loaded too; with the guest unread (adb hung), the host
    side alone decides, since a hung adb is when no one can look."""
    if emu.get("cores", 0) < EMULATOR_CORES:
        return False
    guest = emu.get("guest")
    return guest is None or (guest.get("load5") or 0) >= EMULATOR_LOAD5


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


def judge(reading: dict, history: list, sessions=None, now=None) -> dict:
    """Findings and unread sources for one reading. Pure: no I/O."""
    now = now or _parse(reading.get("ts")) or _now()
    findings, unread, summary = [], [], []
    host = reading.get("host") or {}
    if "unread" in host:
        unread.append(f"host unread ({host['unread']})")
    else:
        cpu, mem = host.get("cpu_pct"), host.get("memory_pct")
        summary.append(f"CPU {cpu}%, memory {mem}%")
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
            tops = "; ".join(
                f"{_name_process(p, sessions or [])} {p[unit]}{' cores' if unit == 'cores' else ' MB'}"
                for p in host.get(top_key, [])[:3])
            findings.append({
                "signal": "host", "subject": f"host {label} {value}% for {SUSTAIN_MINUTES}+ m",
                "evidence": f"{label} at or above {limit:g}% in this and an earlier reading; top: {tops}",
                "cause": "the processes above; a session-owned one is named by its worktree or session",
                "fix": "ask the named session to stop or cap it (full suites through test-slot.py, "
                       "turbo --concurrency=1); a leftover from a finished session's worktree may be stopped"})
        for emu in host.get("emulators", []):
            guest = emu.get("guest") or {}
            label = emu.get("serial") or f"qemu pid {emu.get('pid')}"
            up = _minutes(now, _parse(emu.get("start")))
            if not _emu_spinning(emu):
                continue
            serial = emu.get("serial")
            if not _agreeing(history, now, lambda old: any(
                    e.get("serial") == serial and _emu_spinning(e)
                    for e in (old.get("host") or {}).get("emulators", []))):
                summary.append(f"{label} busy in one reading")
                continue
            tops = ", ".join(f"{t['name']} {t['cpu']:g}%" for t in guest.get("top", []))
            load = (f"{guest.get('load1')}/{guest.get('load5')}/{guest.get('load15')}" if guest else "unread")
            findings.append({
                "signal": "emulator",
                "subject": f"{label} spinning ({emu['cores']} cores, guest load {guest.get('load5') if guest else 'unread'})",
                "evidence": f"qemu pid {emu.get('pid')} at {emu['cores']} host cores (limit {EMULATOR_CORES}), guest "
                            f"load {load}, up {_span(up)}; guest top: {tops or 'unread'}",
                "cause": "long-uptime idle spin (system services such as sensors-service.multihal busy with no app "
                         "work), unless the guest top shows the app under test",
                "fix": f"cold-reboot {label} once no child holds its lane (stop it, start with -no-snapshot-load)"})
        adb = reading.get("adb")
        if adb and adb not in ("ok", "no emulators"):
            findings.append({
                "signal": "emulator", "subject": f"adb server not answering ({adb})",
                "evidence": f"adb shell on {host['emulators'][0].get('serial') if host.get('emulators') else '?'} "
                            f"gave no answer in {ADB_TIMEOUT} s",
                "cause": "a hung adb server (lifting-logbook#3266); every lane's adb call waits on it",
                "fix": "adb kill-server, then adb start-server, once no child is mid-step on a lane; "
                       "then tell lane holders to set their port forwards again"})
        emus = [e for e in host.get("emulators", []) if e.get("serial")]
        if emus:
            summary.append("emulators " + ", ".join(f"{e['serial'][-4:]} {e['cores']} cores" for e in emus))
        docker = reading.get("docker") or {}
        if docker.get("running") and docker.get("answering") is not True:
            last = _parse(docker.get("last_answer"))
            since = f", last answered {_local(last)} ({_span(_minutes(now, last))} ago)" if last else ""
            findings.append({
                "signal": "docker", "subject": "Docker engine not answering",
                "evidence": f"Docker Desktop's backend runs but `docker version` "
                            f"{'timed out' if docker.get('answering') is None else 'failed'}{since}",
                "cause": "a hung engine; the Docker watchdog repairs it on its own schedule",
                "fix": "the global CLAUDE.md Docker recovery: docker-watchdog.py --status, free memory and disk, "
                       "stop the hung processes, run the ClaudeDockerStart task, wait for docker info"})
    for repo, data in sorted((reading.get("repos") or {}).items()):
        if "queue_unread" in data:
            unread.append(f"{repo} merge queue unread ({data['queue_unread']})")
        for drop in data.get("dropped", []):
            t = _parse(drop.get("at"))
            if t and _minutes(now, t) <= DROP_WINDOW_HOURS * 60:
                findings.append({
                    "signal": "merge queue", "subject": f"{repo}#{drop['pr']} dropped from the merge queue",
                    "evidence": f"removed {_local(t)} ({_span(_minutes(now, t))} ago), reason {drop.get('reason') or 'not given'}, "
                                "still open and not queued",
                    "cause": "a conflict or failed check in its queue run" if drop.get("reason") else "removed",
                    "fix": "tell the PR's session to merge origin/main, fix the conflict or check, and re-queue"})
        for entry in data.get("queue", []):
            if entry.get("state") == "UNMERGEABLE":
                findings.append({"signal": "merge queue", "subject": f"{repo}#{entry['pr']} unmergeable in the queue",
                                 "evidence": f"position {entry.get('position')}, state UNMERGEABLE",
                                 "cause": "a conflict with an entry ahead of it",
                                 "fix": "tell the PR's session to update its branch and re-queue"})
            if entry.get("position") == 1:
                pr = entry.get("pr")
                held = [old for old in history if any(
                    e.get("pr") == pr and e.get("position") == 1
                    for e in ((old.get("repos") or {}).get(repo) or {}).get("queue", []))]
                first = min((_parse(o.get("ts")) for o in held), default=None)
                if first and _minutes(now, first) >= QUEUE_HEAD_MINUTES:
                    findings.append({"signal": "merge queue", "subject": f"{repo}#{pr} at the queue head {_span(_minutes(now, first))}",
                                     "evidence": f"first seen at position 1 at {_local(first)}, state {entry.get('state')}",
                                     "cause": "a stuck or slow queue run (usual 25 to 30 m an entry)",
                                     "fix": "read the queue run's job step statuses; re-run a runner fault"})
        if "runs_unread" in data:
            unread.append(f"{repo} runs unread ({data['runs_unread']})")
        findings.extend(_judge_runs(repo, data.get("runs", []), now))
    for s in sessions or []:
        if s.get("state") != "working" or s.get("isArchived"):
            continue
        last = _parse(s.get("lastActivityAt"))
        if last and _minutes(now, last) >= QUIET_SESSION_MINUTES:
            findings.append({"signal": "session", "subject": f"{s.get('name') or s.get('title')} quiet {_span(_minutes(now, last))}",
                             "evidence": f"session {s.get('sessionId')} is working with no activity since {_local(last)}",
                             "cause": "a long wait (lane, CPU, test slot, CI) or a hung tool call",
                             "fix": "read its list_events; message it, or report it if it failed"})
    return {"findings": findings, "unread": unread, "summary": summary}


def _judge_runs(repo: str, runs: list, now: _dt.datetime) -> list:
    out, durations = [], {}
    for r in runs:
        if r.get("status") == "completed" and r.get("conclusion") == "success":
            a, b = _parse(r.get("createdAt")), _parse(r.get("updatedAt"))
            if a and b:
                durations.setdefault(r.get("workflowName"), []).append(_minutes(b, a))
    for r in runs:
        started = _parse(r.get("createdAt"))
        if not started:
            continue
        age = _minutes(now, started)
        name = r.get("workflowName")
        if r.get("status") == "waiting" and age >= GATE_MINUTES:
            out.append({"signal": "deploy", "subject": f"{repo} {name} run {r.get('databaseId')} waiting at a gate {_span(age)}",
                        "evidence": f"https://github.com/{repo}/actions/runs/{r.get('databaseId')} waiting since {_local(started)}",
                        "cause": "an environment approval no one has given",
                        "fix": "put it in Waiting on you with the run link, or approve it where the project's rules let the manager"})
        elif r.get("status") in ("in_progress", "queued"):
            past = durations.get(name, [])
            if len(past) < RUN_MIN_SAMPLES:
                continue
            usual = statistics.median(past)
            if age >= max(RUN_FLOOR_MINUTES, RUN_FACTOR * usual):
                out.append({"signal": "ci", "subject": f"{repo} {name} run {r.get('databaseId')} at {_span(age)} (usual {_span(usual)})",
                            "evidence": f"https://github.com/{repo}/actions/runs/{r.get('databaseId')} {r.get('status')} since {_local(started)}",
                            "cause": "a stuck step, a waiting lock or a starved runner",
                            "fix": "read its jobs' step statuses; re-run a runner fault"})
    return out


# --- Output ----------------------------------------------------------------------------------------

def status_line(verdict: dict, prefix: str = "") -> str:
    f = verdict["findings"]
    parts = [f"{len(f)} stall{'s' if len(f) != 1 else ''}: " + "; ".join(x["subject"] for x in f)] if f else ["no stalls"]
    if not f:
        parts += verdict["summary"]
    parts += verdict["unread"]
    tail = "report: py -3 ~/.claude/scripts/throughput-check.py report" if f else ""
    return f"Throughput{prefix}: " + " · ".join(p for p in parts + [tail] if p) + f" (advisory, {ISSUE})"


def report_text(verdict: dict, reading: dict) -> str:
    lines = [status_line(verdict), ""]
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


def load(log: Path) -> list:
    if not log.exists():
        return []
    rows = []
    for line in log.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and _parse(row.get("ts")):
            rows.append(row)
    return rows


def append(log: Path, reading: dict, now: _dt.datetime) -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    rows = [r for r in load(log) if _minutes(now, _parse(r["ts"])) <= RETENTION_DAYS * 1440]
    rows.append(reading)
    tmp = log.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows), encoding="utf-8")
    os.replace(tmp, log)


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


def main(argv=None, runner=None, now=None) -> int:
    ap = argparse.ArgumentParser(description="Report throughput stalls for workstream managers (read-only).")
    ap.add_argument("mode", choices=["sample", "status", "report", "latest"])
    ap.add_argument("--sessions", help="JSON file holding what list_sessions returned")
    ap.add_argument("--repo", action="append", default=None, help="OWNER/NAME; repeatable")
    ap.add_argument("--log", type=Path, default=None)
    ap.add_argument("--workstreams", type=Path, default=Path.home() / ".claude" / "workstreams")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # the status line's separator is U+00B7
    log = args.log or default_log()
    now = now or _now()
    sessions = []
    if args.sessions:
        try:
            data = json.loads(Path(args.sessions).read_text(encoding="utf-8"))
            sessions = data if isinstance(data, list) else data.get("sessions", [])
        except (OSError, ValueError) as exc:
            print(f"sessions unread ({type(exc).__name__})", file=sys.stderr)
    history = load(log)
    if args.mode == "latest":
        if not history:
            print(f"Throughput: no reading logged yet · run `throughput-check.py status` (advisory, {ISSUE})")
            return 0
        reading = history[-1]
        t = _parse(reading["ts"])
        stale = _minutes(now, t) > STALE_LATEST_MINUTES
        verdict = judge(reading, history[:-1], sessions, now=t)
        note = f" (as of {_local(t)}{', stale: is ClaudeThroughputCheck running?' if stale else ''})"
        print(status_line(verdict, prefix=note))
        return 0
    repos = args.repo if args.repo is not None else workstream_repos(args.workstreams)
    reading = take_reading(runner or lifecycle.run, repos, now=now)
    try:
        append(log, reading, now)
    except OSError as exc:
        if args.mode == "sample":
            return 1
        print(f"(reading not logged: {type(exc).__name__})", file=sys.stderr)
    if args.mode == "sample":
        return 0
    verdict = judge(reading, history, sessions, now=now)
    print(status_line(verdict) if args.mode == "status" else report_text(verdict, reading))
    return 0


if __name__ == "__main__":
    sys.exit(main())
