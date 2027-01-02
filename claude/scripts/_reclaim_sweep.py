#!/usr/bin/env python3
"""Give back the memory that finished Claude sessions still hold.

Purpose: find development processes left behind by archived sessions and stop them, and report
what only the owner can release. Every memory check calls it (global CLAUDE.md, Platform &
Environment). dev-env#1881, ADR-188.

    py -3 _reclaim_sweep.py --dry-run          list every candidate and what would happen; stop nothing
    py -3 _reclaim_sweep.py [--caller NAME]    sweep, then print one `Reclaim:` line

Another script calls ``trigger(caller)``, which never raises.

**What counts as finished.** A process inherits ``CLAUDE_CODE_HOST_SESSION_ID`` from the session
that started it. It is finished when that session's own app record says it is archived (the owner
agreed to that) and no live session has the same id. A folder or a dead parent is never proof:
sessions reuse each other's worktrees, and a live session's detached jobs have dead parents too.

**What is stopped.** Only programs in STOPPABLE, only when every guard in ``_guard`` passes for the
whole process family. Anything whose record, command line or connections can't be read is kept, and so
is a process whose owner can't be read, unless it descends from an archived session's process: then
it is part of that family. A process of a session that ended without being archived is reported, never
stopped.

**Process id reuse.** ``stop`` opens a handle, compares the creation time with the one listed and
stops through that handle. Windows can't reuse an id while a handle to it is open.

An environment block holds tokens, so only OWNER_VARS are kept from one, and no command line is
printed or logged. The offsets in ``_Native`` are not documented by Microsoft; if they ever change,
no owner is readable, nothing is stopped and the line says so.

Settings: ``{"mode": "stop" | "report" | "off"}`` in ``~/.claude/reclaim-sweep/config.json``, or the
CLAUDE_RECLAIM_SWEEP environment variable, which wins (tests set it to ``off``). Each sweep appends
one line to ``Documents\\LOGS\\reclaim-sweep.jsonl``. Windows only: elsewhere it does nothing.
"""
from __future__ import annotations

import argparse
import ctypes
import datetime as _dt
import itertools
import json
import os
import re
import sys
import time
from ctypes import wintypes
from pathlib import Path

MODE_ENV = "CLAUDE_RECLAIM_SWEEP"
MODES = ("stop", "report", "off")
STATE_DIR = Path.home() / ".claude" / "reclaim-sweep"
SESSIONS_DIR = Path.home() / ".claude" / "sessions"
# One status report reads memory three times within seconds; the second and third reuse the sweep.
REPEAT_SECONDS = 120
# An open session counts as idle after this long with no activity. It only decides what the line
# mentions, never what is stopped.
IDLE_HOURS = 2
EXIT_WAIT_MS = 3000  # for all the stopped processes together: callers run under a task time limit
LOG_CAP_BYTES = 2 * 1024 * 1024

OWNER_VARS = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_HOST_SESSION_ID")

# Programs a session runs as tools. Anything else in a family keeps the whole family: emulators,
# adb, Docker, java (a Gradle daemon serves every build), claude itself, and any desktop app a
# session opened for the owner.
SHELLS = {"bash.exe", "sh.exe", "cmd.exe", "powershell.exe", "pwsh.exe"}
STOPPABLE = SHELLS | {
    "node.exe", "esbuild.exe", "python.exe", "pythonw.exe", "py.exe", "pyw.exe", "git.exe", "gh.exe",
    "sleep.exe", "tail.exe", "timeout.exe", "nohup.exe", "chrome-headless-shell.exe",
}
IGNORED = {"conhost.exe"}  # a console's host: it exits with its program

# Helpers that serve the machine, whichever session started them (awake-blocker.py, for one), and
# Switchyard, whose runs outlive the session that launched them. test-slot.py and run-hook-tests.py
# only wrap one session's test run.
_SHARED = re.compile(r"(?:^|[\\/\s\"'])(?:\.claude|claude)[\\/](?:scripts|hooks)[\\/]"
                     r"(?!test-slot\.py|run-hook-tests\.py|tests[\\/])"
                     r"|[\\/]\.claude[\\/]hook-launch\.py|switchyard", re.IGNORECASE)
_ARGUMENT = re.compile(r'(?:"[^"]*"|[^\s"])+')
_SCRIPT = re.compile(r"([\w.-]+\.(?:py|pyw|js|mjs|cjs|ts|sh|ps1|cmd|bat))(?=[\"'\s]|$)", re.IGNORECASE)


# --- Reading Windows ------------------------------------------------------------------------------

class _Native:
    """Every Windows call the sweep makes. Opening a process to read it asks for no more than
    query and read rights; only ``stop`` asks for the right to end one."""

    QUERY_READ = 0x0410  # PROCESS_QUERY_INFORMATION | PROCESS_VM_READ
    QUERY_LIMITED = 0x1000
    TERMINATE_WAIT = 0x0001 | 0x00100000 | 0x1000  # TERMINATE | SYNCHRONIZE | QUERY_LIMITED

    def __init__(self):
        self.k = k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.nt = ctypes.WinDLL("ntdll")
        self.ip = ctypes.WinDLL("iphlpapi")
        self.u = ctypes.WinDLL("user32")
        k.OpenProcess.argtypes, k.OpenProcess.restype = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD), wintypes.HANDLE
        k.CloseHandle.argtypes = (wintypes.HANDLE,)
        k.ReadProcessMemory.argtypes = (wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                        ctypes.POINTER(ctypes.c_size_t))
        k.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
        k.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
        k.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        k.K32GetProcessMemoryInfo.argtypes = (wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD)
        k.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
        k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k.Process32FirstW.argtypes = k.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
        k.ProcessIdToSessionId.argtypes = (wintypes.DWORD, ctypes.c_void_p)
        self.nt.NtQueryInformationProcess.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                      wintypes.ULONG, ctypes.c_void_p)

    def created(self, handle):
        """Creation time in 100 ns ticks since 1601, or None."""
        times = [wintypes.FILETIME() for _ in range(4)]
        if not self.k.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime

    def _read(self, handle, address, size):
        buf, got = ctypes.create_string_buffer(size), ctypes.c_size_t()
        if not address or not self.k.ReadProcessMemory(handle, address, buf, size, ctypes.byref(got)):
            return b""
        return buf.raw[:got.value]

    def _pointer(self, handle, address):
        return int.from_bytes(self._read(handle, address, 8), "little")

    def _string(self, handle, address):
        """A UNICODE_STRING at `address`."""
        size = int.from_bytes(self._read(handle, address, 2), "little")
        return self._read(handle, self._pointer(handle, address + 8), size).decode("utf-16-le", "replace") if size else ""

    def _private_mb(self, handle):
        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                (n, ctypes.c_size_t) for n in ("peak_ws", "ws", "qpp", "qp", "qpnp", "qnp", "pagefile",
                                               "peak_pagefile", "private")]
        c = Counters()
        c.cb = ctypes.sizeof(c)
        return round(c.private / 2**20) if self.k.K32GetProcessMemoryInfo(handle, ctypes.byref(c), c.cb) else 0

    def _details(self, pid):
        """Creation time, memory, folder, command line and owner variables of one process. Missing
        values stay empty, and an empty owner keeps the process."""
        out = {"created": None, "mb": 0, "cwd": "", "cmd": "", "owner": {}}
        handle = self.k.OpenProcess(self.QUERY_READ, False, pid)
        if not handle:
            handle = self.k.OpenProcess(self.QUERY_LIMITED, False, pid)
            if handle:
                out["created"] = self.created(handle)
                self.k.CloseHandle(handle)
            return out
        try:
            out["created"], out["mb"] = self.created(handle), self._private_mb(handle)
            basic = (ctypes.c_void_p * 6)()  # PROCESS_BASIC_INFORMATION; [1] is the PEB address
            if self.nt.NtQueryInformationProcess(handle, 0, basic, ctypes.sizeof(basic), None) or not basic[1]:
                return out
            params = self._pointer(handle, basic[1] + 0x20)
            if not params:
                return out
            out["cwd"], out["cmd"] = self._string(handle, params + 0x38), self._string(handle, params + 0x70)
            size = min(self._pointer(handle, params + 0x3F0), 2**20)
            block = self._read(handle, self._pointer(handle, params + 0x80), size) if size else b""
            for entry in block.decode("utf-16-le", "replace").split("\0"):
                name, _, value = entry.partition("=")
                if name in OWNER_VARS:
                    out["owner"][name] = value
            return out
        finally:
            self.k.CloseHandle(handle)

    def processes(self):
        class Entry(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                        ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                        ("ppid", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                        ("name", wintypes.WCHAR * 260)]
        snap = self.k.CreateToolhelp32Snapshot(0x2, 0)
        if snap in (None, wintypes.HANDLE(-1).value):
            raise OSError("no process snapshot")
        out, entry, mine = {}, Entry(), self._desktop(os.getpid())
        entry.size = ctypes.sizeof(Entry)
        try:
            more = self.k.Process32FirstW(snap, ctypes.byref(entry))
            while more:
                if entry.pid > 4:
                    out[entry.pid] = {"pid": entry.pid, "ppid": entry.ppid, "name": entry.name,
                                      "elsewhere": self._desktop(entry.pid) != mine, **self._details(entry.pid)}
                more = self.k.Process32NextW(snap, ctypes.byref(entry))
        finally:
            self.k.CloseHandle(snap)
        return out

    def connections(self):
        """(listening {(port, pid)}, established [(local, remote, pid)]) over TCP 4 and 6."""
        listening, established = set(), []
        for family, width, fields in ((2, 24, (4, 8, 12, 16, 20)), (23, 56, (0, 20, 24, 44, 52))):
            size = wintypes.DWORD(0)
            self.ip.GetExtendedTcpTable(None, ctypes.byref(size), False, family, 5, 0)
            for _ in range(5):  # the table can grow between the two calls
                buf = ctypes.create_string_buffer(size.value + 4096)
                size = wintypes.DWORD(len(buf))
                code = self.ip.GetExtendedTcpTable(buf, ctypes.byref(size), False, family, 5, 0)
                if code != 122:  # ERROR_INSUFFICIENT_BUFFER
                    break
            if code:
                raise OSError(f"TCP table unread ({code})")
            raw = buf.raw
            for i in range(int.from_bytes(raw[:4], "little")):
                row = raw[4 + i * width: 4 + (i + 1) * width]
                la, lp, ra, rp, pid_at = fields
                span = 4 if family == 2 else 16
                local = (row[la:la + span], int.from_bytes(row[lp:lp + 2], "big"))
                remote = (row[ra:ra + span], int.from_bytes(row[rp:rp + 2], "big"))
                pid = int.from_bytes(row[pid_at:pid_at + 4], "little")
                state = int.from_bytes(row[0:4] if family == 2 else row[48:52], "little")
                if state == 2:
                    listening.add((local[1], pid))
                elif state == 5:
                    established.append((local, remote, pid))
        return listening, established

    def _desktop(self, pid):
        """The number of the Windows sign-in session a process runs in, or None."""
        number = wintypes.DWORD()
        return number.value if self.k.ProcessIdToSessionId(pid, ctypes.byref(number)) else None

    def sees_desktop(self):
        """False in an SSH shell or a service: both run in session 0, which has no desktop."""
        return bool(self._desktop(os.getpid()))

    def windows(self):
        """Process ids that own a visible window, or run in a terminal: Windows Terminal owns the
        visible window, and the program in it owns only a hidden PseudoConsoleWindow."""
        pids = set()

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(hwnd, _):
            kind = ctypes.create_unicode_buffer(64)
            self.u.GetClassNameW(hwnd, kind, 64)
            if self.u.IsWindowVisible(hwnd) or kind.value == "PseudoConsoleWindow":
                pid = wintypes.DWORD()
                self.u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                pids.add(pid.value)
            return True

        if not self.u.EnumWindows(each, 0):
            raise OSError("windows unread")
        return pids

    def stop(self, procs):
        """End each of `procs` that is still the process that was listed, then wait for them all
        against one deadline. Returns what happened to each, in order."""
        results, handles = [], {}
        try:
            for i, proc in enumerate(procs):
                handle = self.k.OpenProcess(self.TERMINATE_WAIT, False, proc["pid"])
                if not handle:  # ERROR_INVALID_PARAMETER: no process has this id
                    results.append("already gone" if ctypes.get_last_error() == 87 else "not permitted")
                    continue
                handles[i] = handle
                if self.created(handle) != proc["created"]:
                    results.append("process id reused")
                elif self.k.TerminateProcess(handle, 1):
                    results.append("still exiting when the sweep ended")
                else:  # an exited process can't be ended again, though a handle keeps its id
                    results.append("already gone" if self.k.WaitForSingleObject(handle, 0) == 0 else "not permitted")
            deadline = time.monotonic() + EXIT_WAIT_MS / 1000
            for i, handle in handles.items():
                left = max(0, int((deadline - time.monotonic()) * 1000))
                if results[i].startswith("still exiting") and self.k.WaitForSingleObject(handle, left) == 0:
                    results[i] = "stopped"
            return results
        finally:
            for handle in handles.values():
                self.k.CloseHandle(handle)


def read_memory():
    """(free MB, total MB)."""
    import _docker_lifecycle

    memory = _docker_lifecycle.free_memory_mb()
    if not memory:
        raise OSError("memory unread")
    return memory


# --- Reading sessions -----------------------------------------------------------------------------

def read_live(procs, root=None):
    """Sessions whose own process is running, from the registry Claude Code keeps. Raises when a
    running session's entry can't be read: a live session no one can see must stop the sweep."""
    live = []
    files = list((root or SESSIONS_DIR).glob("*.json"))
    if not files:
        raise OSError("no session registry")
    for path in files:
        proc = procs.get(int(path.stem)) if path.stem.isdigit() else None
        if not proc:
            continue
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            started = int(entry["procStart"])
        except FileNotFoundError:  # the session exited during the sweep
            continue
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # A process younger than the entry only reuses the id of the session that wrote it.
            if proc["created"] and proc["created"] / 1e7 - 11644473600 > path.stat().st_mtime:
                continue
            raise OSError(f"session entry {path.name} unread") from exc
        if proc["created"] is None or proc["created"] == started:
            live.append(dict(entry, pid=proc["pid"]))
    return live


def read_record(host_id, root=None):
    """The app's record of one session, or None. Read by name: reading all 2,358 took 35 s."""
    if not re.fullmatch(r"local_[0-9a-f-]{36}", host_id or ""):
        return None
    root = root or Path(os.environ.get("LOCALAPPDATA", "")) / "Claude-Data"
    for path in root.glob(f"*/claude-code-sessions/*/*/{host_id}.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return record if isinstance(record, dict) else None
    return None


# --- Judging --------------------------------------------------------------------------------------

def checkout_of(path):
    """The git checkout a folder is in, or "". Only a checkout says whose work a process is part
    of: every py.exe runs from the Windows folder and every shell starts in the home folder."""
    if not path:
        return ""
    p = Path(path)
    for folder in (p, *p.parents):
        if (folder / ".git").exists():
            return os.path.normcase(str(folder))
    return ""


def _host(proc):
    return proc["owner"].get("CLAUDE_CODE_HOST_SESSION_ID", "")


def _owner_id(proc):
    return _host(proc) or proc["owner"].get("CLAUDE_CODE_SESSION_ID", "")


def _parent(proc, procs):
    """The live parent, unless its id was reused by a younger process."""
    p = procs.get(proc["ppid"])
    return p if p and p["created"] and proc["created"] and p["created"] <= proc["created"] else None


def family(proc, procs):
    """The processes that stand or fall together: up through parents with the same owner, then every
    descendant of the topmost, whoever owns it."""
    top, seen = proc, {proc["pid"]}
    while (up := _parent(top, procs)) and up["pid"] not in seen and _owner_id(up) == _owner_id(top):
        top = up
        seen.add(up["pid"])
    members, queue = [], [top]
    children = {}
    for p in procs.values():
        q = _parent(p, procs)
        if q:
            children.setdefault(q["pid"], []).append(p)
    got = set()
    while queue:
        p = queue.pop(0)
        if p["pid"] not in got:
            got.add(p["pid"])
            members.append(p)  # parents first, so a shell loop can't start its next command
            queue.extend(children.get(p["pid"], []))
    return members


def _outside_connection(members, connections):
    """True when something outside the family is connected to a port the family listens on."""
    listening, established = connections
    pids = {p["pid"] for p in members}
    ports = {port for port, pid in listening if pid in pids}
    ends = {(local, remote): pid for local, remote, pid in established}
    return any(pid in pids and local[1] in ports and ends.get((remote, local)) not in pids
               for local, remote, pid in established)


def _runs_a_command(proc):
    """True when a shell was started to run one command or script, so nobody is typing in it. Any
    form not recognised counts as somebody's shell."""
    name, args = proc["name"].lower(), iter([a.replace('"', "").lower() for a in _ARGUMENT.findall(proc["cmd"])[1:]])
    for arg in args:
        if name == "cmd.exe":
            if not arg.startswith("/") or arg.startswith("/k"):
                return False
            if arg.startswith("/c"):
                return True
        elif name in ("bash.exe", "sh.exe"):
            if not arg.startswith(("-", "+")):
                return True  # a script
            if arg.startswith("--"):
                if arg not in ("--login", "--norc", "--noprofile"):
                    return False
            elif set(arg) & set("iso"):  # interactive, commands from stdin, an option with a value
                return False
            elif "c" in arg:
                return True
        else:  # PowerShell takes any unambiguous start of an option's name
            def is_one_of(*options):
                return len(arg) > 2 and any(o.startswith(arg) for o in options)
            if arg in ("-c", "-f", "-e", "-ec") or is_one_of("-command", "-file", "-encodedcommand"):
                return next(args, "-") != "-"  # "-" reads commands from whoever types
            if arg == "-ep" or is_one_of("-executionpolicy", "-windowstyle", "-inputformat", "-outputformat"):
                next(args, None)
            elif arg == "-no" or not is_one_of("-noprofile", "-nologo", "-noninteractive"):
                return False
    return False


def _guard(members, owner, parent, is_live, live_folders, connections, windows):
    """Why this family must be kept, or "" when it may be stopped. `parent` is the process that
    started the family, when it is still running."""
    own = [p for p in members if p["name"].lower() not in IGNORED]
    if parent and parent["name"].lower() != "claude.exe":
        # A shell would go on to its next command; a terminal is one the owner may be looking at.
        return "the program that started it is running and isn't known to be this session's"
    if any(p["pid"] == os.getpid() for p in own):
        return "it is running this sweep"
    if any(is_live(p) for p in own):
        return "an open session's process is in the same family"
    for p in own:
        name = p["name"].lower()
        if name not in STOPPABLE:
            return f"{p['name']} is not a program the sweep stops"
        if p["owner"] and _host(p) != owner:
            return "another session's process is in the same family"
        if not p["cmd"]:
            return f"the command line of {p['name']} can't be read"
        if _SHARED.search(p["cmd"]) or _SHARED.search(p["cwd"] + "\\"):
            return "a helper that outlives its session"
        if p["pid"] in windows:
            return "it has a window open"
        if p.get("elsewhere"):
            return "it runs on another desktop, whose windows can't be seen"
        if name in SHELLS and not _runs_a_command(p):
            return "an interactive shell"
        if checkout_of(p["cwd"]) in live_folders:
            return "an open session works in its folder"
    if _outside_connection(own, connections):
        return "something is connected to it"
    return ""


def judge(procs, live, record_of, connections, windows, now):
    """Sort every session-owned process into stop, kept and ended, and count the rest. Pure apart
    from `record_of`, which reads one session's app record."""
    live_ids = {e.get("hostSessionId") for e in live} | {e.get("sessionId") for e in live}
    live_ids.discard(None)
    live_pids = {e.get("pid") for e in live}

    def is_live(p):
        return p["pid"] in live_pids or any(v in live_ids for v in p["owner"].values())

    live_folders = {checkout_of(e.get("cwd")) for e in live}
    live_folders |= {checkout_of(p["cwd"]) for p in procs.values() if p["owner"] and is_live(p)}
    live_folders.discard("")
    groups, records, done = {"stop": [], "kept": [], "ended": []}, {}, set()
    for proc in sorted(procs.values(), key=lambda p: p["created"] or 0):
        if not proc["owner"] or proc["pid"] in done or is_live(proc) or proc["name"].lower() in IGNORED:
            continue
        members = family(proc, procs)
        done |= {p["pid"] for p in members}
        owner = _host(proc)
        if owner not in records:
            records[owner] = record_of(owner)
        record = records[owner]
        archived = bool(record) and record.get("isArchived") is True
        item = {"members": members, "session": _owner_id(proc),
                "title": (record or {}).get("title") or ""}
        if not archived:
            item["why"] = ("its session ended but isn't archived" if record else
                           "its session's app record can't be read" if owner else "its terminal session ended")
            groups["ended"].append(item)
            continue
        item["why"] = _guard(members, owner, _parent(members[0], procs), is_live, live_folders, connections, windows)
        groups["kept" if item["why"] else "stop"].append(item)
    idle = [e for e in live if e.get("status") == "idle"
            and now * 1000 - (e.get("updatedAt") or now * 1000) >= IDLE_HOURS * 3600_000]
    idle_hosts = {e.get("hostSessionId") for e in idle} - {None}
    groups["idle"] = {"sessions": len(idle),
                      "mb": sum(p["mb"] for p in procs.values() if _host(p) in idle_hosts)}
    unowned = [p for p in procs.values() if not p["owner"] and p["name"].lower() in STOPPABLE and p["pid"] not in done]
    groups["unowned"] = {"processes": len(unowned), "mb": sum(p["mb"] for p in unowned)}
    groups["live"] = {"sessions": len(live), "processes": sum(1 for p in procs.values() if p["owner"] and is_live(p))}
    return groups


# --- Sweeping -------------------------------------------------------------------------------------

def _mb(members):
    return sum(p["mb"] for p in members)


def label(proc):
    """A name for a process that gives away nothing from its command line but a script's file name."""
    found = _SCRIPT.search(proc["cmd"].partition(" ")[2])
    return proc["name"] + (f" ({found.group(1)})" if found else "")


def scan(native, now=None, sessions_dir=None, app_root=None):
    if not native.sees_desktop():
        raise OSError("this shell can't see the desktop, so it can't tell what has a window open")
    procs = native.processes()
    groups = judge(procs, read_live(procs, sessions_dir), lambda h: read_record(h, app_root),
                   native.connections(), native.windows(), now or time.time())
    if groups["live"]["sessions"] and not groups["live"]["processes"]:
        raise OSError("couldn't read which session started each process")
    return groups


def stop_all(native, items, sessions_dir=None, app_root=None):
    """Stop each family, after reading its session's record once more: the owner may have opened it
    again since the scan. Returns one row per process."""
    rows, going = [], []
    for item in items:
        record = read_record(item["session"], app_root)
        still = bool(record) and record.get("isArchived") is True
        for p in item["members"]:
            if p["name"].lower() in IGNORED:
                continue
            rows.append({"name": label(p), "pid": p["pid"], "mb": p["mb"], "session": item["session"],
                         "why": "its session is archived", "result": "its session was opened again"})
            if still:
                going.append((rows[-1], p))
    for (row, _), result in zip(going, native.stop([p for _, p in going])):
        row["result"] = result
    return rows


def mode(env=None, state=None):
    raw = (env if env is not None else os.environ).get(MODE_ENV)
    if raw is None:
        try:
            raw = json.loads(((state or STATE_DIR) / "config.json").read_text(encoding="utf-8")).get("mode")
        except FileNotFoundError:
            return "stop"
        except (OSError, ValueError, AttributeError):
            return "report"  # someone meant to change the mode: stop nothing until it reads
    return raw if raw in MODES else "report"


def default_log():
    buf = ctypes.create_unicode_buffer(260)
    ok = ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value
    return (Path(buf.value) if ok else Path.home() / "Documents") / "LOGS" / "reclaim-sweep.jsonl"


def append(log, row):
    log.parent.mkdir(parents=True, exist_ok=True)
    if log.exists() and log.stat().st_size > LOG_CAP_BYTES:
        try:  # several sessions write here, so a full log is renamed, never rewritten
            os.rename(log, log.with_name(f"{log.stem}.{time.time_ns()}{log.suffix}"))
        except OSError:
            pass  # another session has it open: the next sweep renames it
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def history(log):
    """Logged sweeps, newest first, each parsed only when asked for."""
    for path in (log, *sorted(log.parent.glob(f"{log.stem}.*{log.suffix}"), reverse=True)[:1]):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for text in reversed(lines):
            try:
                row = json.loads(text)
            except ValueError:
                continue
            if isinstance(row, dict) and isinstance(row.get("ts"), (int, float)):
                yield row


def sweep(caller, log, run_mode, now, native=None, memory=read_memory, **roots):
    """One sweep: scan, stop what may be stopped, log. Returns (row, groups)."""
    native = native or _Native()
    groups = scan(native, now, **roots)
    free, total = memory()
    rows = stop_all(native, groups["stop"], **roots) if run_mode == "stop" else []
    try:
        after = memory()[0] if rows else free
    except OSError:  # the stops happened, so they must still be logged
        after = None

    def used(mb):
        return None if mb is None else round(100 - 100 * mb / total, 1)

    row = {"ts": now, "caller": caller, "mode": run_mode, "stopped": rows,
           "gave_back_mb": sum(r["mb"] for r in rows if r["result"] == "stopped"),
           "used_pct_before": used(free), "used_pct_after": used(after),
           "would_stop_mb": 0 if rows else sum(_mb(i["members"]) for i in groups["stop"]),
           "kept": [{"session": i["session"], "mb": _mb(i["members"]), "why": i["why"]} for i in groups["kept"]],
           "ended": [{"session": i["session"], "mb": _mb(i["members"]), "why": i["why"]} for i in groups["ended"]],
           "idle": groups["idle"]}
    try:
        append(log, row)
    except OSError as exc:  # the stops happened, so the line must still say so
        _record_error(log, f"{caller}: sweep not logged: {exc}; {json.dumps(row)}")
    return row, groups


def _size(mb):
    return f"{mb / 1024:.1f} GB" if mb >= 1000 else f"{mb} MB"


def _at(ts):
    return _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def status_line(rows):
    """The `Reclaim:` line for the newest sweep in `rows` (newest first)."""
    rows = iter(rows)
    row = next(rows)
    done = [r for r in row["stopped"] if r["result"] == "stopped"]
    if done:
        sessions = len({r["session"] for r in done})
        parts = [f"gave back {_size(row['gave_back_mb'])} from {len(done)} process{'es' if len(done) != 1 else ''} of "
                 f"{sessions} archived session{'s' if sessions != 1 else ''}"]
    elif row.get("would_stop_mb"):
        parts = [f"{_size(row['would_stop_mb'])} could be given back, but stopping is turned off (by the file "
                 f"{STATE_DIR / 'config.json'} or the environment variable {MODE_ENV}: remove whichever is set to turn it on)"]
    else:
        earlier = next((r for r in itertools.islice(rows, 500) if r.get("gave_back_mb")), None)
        parts = ["gave back nothing this time" + (f" (last: {_size(earlier['gave_back_mb'])} at {_at(earlier['ts'])})" if earlier else "")]
    failed = [r["result"] for r in row["stopped"] if r["result"] not in ("stopped", "already gone")]
    if failed:
        parts.append(f"{len(failed)} process{'es' if len(failed) != 1 else ''} not stopped ({', '.join(sorted(set(failed)))}; see Documents\\LOGS\\reclaim-sweep.jsonl)")
    kept, ended = (sum(i["mb"] for i in row.get(k, [])) for k in ("kept", "ended"))
    if kept:
        parts.append(f"{_size(kept)} of archived sessions left running, as something may be using it")
    if ended:
        parts.append(f"{_size(ended)} left running by ended sessions not known to be archived")
    idle = row.get("idle") or {}
    if idle.get("sessions"):
        n = idle["sessions"]
        parts.append(f"{n} open session{'s' if n != 1 else ''} idle {IDLE_HOURS}+ h hold{'s' if n == 1 else ''} "
                     f"{_size(idle['mb'])} (archiving needs your yes: /housekeeping sessions --all)")
    if kept or ended:
        parts.append("to list what was left running: py -3 ~/.claude/scripts/_reclaim_sweep.py --dry-run")
    return f"Reclaim (swept {_dt.datetime.fromtimestamp(row['ts']).strftime('%H:%M')}): " + " · ".join(parts)


def dry_run_text(groups):
    """Every candidate with its memory, owner and the reason, then the totals of what isn't one."""
    out = []
    for key, title in (("stop", "Would stop, as its session is archived"),
                       ("kept", "Kept, though its session is archived"),
                       ("ended", "Kept, for the reason shown")):
        n = len(groups[key])
        out.append(f"{title}: {n} group{'s' if n != 1 else ''} of processes" if n else f"{title}: none")
        for item in groups[key]:
            who = f"{item['title'] or 'untitled'} ({item['session'] or 'no id'})"
            out.append(f"  {_size(_mb(item['members']))} · {who}" + (f" · {item['why']}" if item["why"] else ""))
            out += [f"      {label(p)} pid {p['pid']}: {p['mb']} MB" for p in item["members"]]
    out += [f"Open sessions: {groups['live']['sessions']}, with {groups['live']['processes']} processes, never touched; "
            f"{groups['idle']['sessions']} idle {IDLE_HOURS}+ h hold {_size(groups['idle']['mb'])} (archiving needs your yes: /housekeeping sessions --all)",
            f"No owner readable, and in no group above: {groups['unowned']['processes']} development processes, "
            f"{_size(groups['unowned']['mb'])}, never touched"]
    return "\n".join(out)


def _record_error(log, why):
    path = log.with_name("reclaim-sweep-errors.log")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > LOG_CAP_BYTES:
            path.write_text("", encoding="utf-8")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{_dt.datetime.now().isoformat(timespec='seconds')} {why}\n")
    except OSError:
        pass  # nowhere left to report to


def trigger(caller, log=None, now=None, **kw):
    """Sweep on behalf of a memory check and return the `Reclaim:` line. Never raises: a fault here
    must not cost the check its reading."""
    if os.name != "nt":
        return "Reclaim: not run (Windows only)"
    try:
        run_mode = mode()
        if run_mode == "off":
            return "Reclaim: off"
        now, log = now or time.time(), log or default_log()
        past = history(log)
        newest = [row for row in (next(past, None),) if row]
        if newest and 0 <= now - newest[0]["ts"] < REPEAT_SECONDS:
            return status_line(itertools.chain(newest, past))
        row, _ = sweep(caller, log, run_mode, now, **kw)
        return status_line(itertools.chain([row], newest, past))
    except Exception as exc:  # noqa: BLE001 -- see the docstring
        why = str(exc) if type(exc) is OSError else f"{type(exc).__name__}: {exc}"
        try:
            _record_error(log or default_log(), f"{caller}: {why}")
        except Exception:  # noqa: BLE001
            pass
        return f"Reclaim: not swept ({why}); the memory reading still counts"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Give back the memory that finished Claude sessions still hold.")
    ap.add_argument("--dry-run", action="store_true", help="list every candidate and stop nothing")
    ap.add_argument("--caller", default="by hand", help="what asked for the sweep, for the log")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # the line's separator is U+00B7
    if not args.dry_run:
        print(trigger(args.caller))
        return 0
    if os.name != "nt":
        print("Reclaim: not run (Windows only)")
        return 0
    try:
        print(dry_run_text(scan(_Native())))
    except OSError as exc:
        print(f"Reclaim: not scanned ({exc})")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
