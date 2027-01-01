#!/usr/bin/env python3
"""Shared logic for starting Docker Desktop on demand and stopping it when
sessions are done. Used by pre-tool-use-docker-start.py and docker-watchdog.py.
See ADR-158 and dev-env#1278.

Purpose: Docker Desktop start/stop state (marker and leases, engine checks,
stale-socket repair, and the stop decision), shared by the Docker hook and watchdog.

Why Docker is never started from a session: a process in the Claude desktop
app's tree sees %LOCALAPPDATA% through the app's redirected view. In that view
an AF_UNIX socket file can be created but not opened or deleted (error 1920,
"The file cannot be accessed by the system"). Docker's backend deletes its old
socket at startup, so a backend started from a session crashes on the next
start. The same file deletes normally from a process Task Scheduler started.
Measured 2026-11-06 (ADR-158); the redirection mechanism itself isn't proven.

A check that fails reads as the state that destroys nothing (ADR-158): a tasklist
that fails reads as running, and a container count that fails reads as one. An engine
check that times out is "unknown" and stops nothing by itself, but time without an
answer counts toward WEDGE_SECONDS however the check fails (dev-env#1683).

State lives in `_hookutil.SCRATCH/docker-lifecycle/`:
  started-by-session   Marker: a session started this engine, so it may be
                       stopped. Holds the backend's process IDs once known, so a
                       marker left from an earlier engine isn't honoured. Absent
                       means the user started it: never stopped.
  leases/<session>     One per session. Its mtime is that session's last
                       `docker` command.
  engine-seen          Its mtime is the last time the engine answered the hook or the
                       watchdog.
  last-tick            Its mtime is the last tick, to notice a machine that slept.
  count-since          Its mtime is the first tick after such a gap, or the last stop
                       that was called off. No silence is counted from before it.
  window-since         When Docker's window was first seen with no backend.
  unhealthy-since      When the current run of unanswered checks began. One check
                       without an answer writes it; any answer ends the run.
  health.json          Hypervisor result for the current boot.
  watchdog.log         What the watchdog did.
  captures/<stamp>/    Docker's logs and memory and WSL state, saved before each
                       force stop; the newest CAPTURE_KEEP are kept.
  lock                 Held across a start, a stop, or a tick.

Test-only override: DOCKER_LIFECYCLE_DIR_OVERRIDE replaces the state directory.
"""
import contextlib
import csv
import ctypes
from ctypes import wintypes
import glob
import json
import msvcrt
import os
import re
import shutil
import subprocess
import tempfile
import time
from typing import Callable, NamedTuple, Optional

import _winsubp  # noqa: F401 -- no console window for any child, UTF-8 decoding
import _hookutil

IDLE_SECONDS = 15 * 60  # The user's choice (2026-11-06), not derived from data.
CONTAINER_HOLD_SECONDS = 2 * 60 * 60  # Also the user's choice.
# A start's normal time isn't bounded by `--timeout 150`: the first start after SVM was
# turned on ran 7.4 minutes with no engine (2026-11-11), and a later one 35 seconds.
WEDGE_SECONDS = 20 * 60
START_TIMEOUT_SECONDS = 150
# A tray with no backend is a launch under way, or what a crashed one left. With the CPU at
# 100%, a launch took 9.7 minutes to bring its backend up (2026-12-14 22:42).
ORPHAN_TRAY_SECONDS = 10 * 60
# The last look before stopping a backend, so an engine that is only slow isn't stopped,
# and how long to wait for a stopped Docker to exit. Both judgments (dev-env#1683).
CONFIRM_SECONDS = 60
EXIT_WAIT_SECONDS = 60
EXIT_POLL_SECONDS = 3
ENGINE_SEEN_SECONDS = 60
# Ticks come every 5 minutes, and up to 45 apart under pressure (2026-12). A longer gap
# means the machine slept or the task was off, and nobody was asking the engine.
LAPSE_SECONDS = 60 * 60
SAME_BOOT_SECONDS = 120
LOG_MAX_BYTES = 1_000_000
# Plain idle stops that may leave Docker running before the next one is forced. On
# ANGSTROM-B from 2026-11-06 to 2027-01-01, every retried plain stop worked on its second
# try, or Docker went down by itself after two (dev-env#1861): a judgment with one retry
# of margin, not a calibrated threshold.
IDLE_STOP_TRIES = 2
DOCKER_DISTRO_PREFIX = "docker-desktop"  # docker-desktop, and docker-desktop-data on older installs.

START_TASK = "ClaudeDockerStart"
REGISTER_HINT = (
    "powershell -ExecutionPolicy Bypass -File "
    "C:/Users/brown/.claude/scripts/register-docker-watchdog.ps1"
)
# Pinned, so the engine check doesn't follow the user's current `docker context`.
DOCKER = ["docker", "--context", "desktop-linux"]
BACKEND_IMAGE = "com.docker.backend.exe"
TRAY_IMAGE = "Docker Desktop.exe"
CLI_IMAGE = "docker-desktop.exe"  # What `docker desktop` runs.

IO_REPARSE_TAG_AF_UNIX = 0x80000023
DIR_OVERRIDE_ENV = "DOCKER_LIFECYCLE_DIR_OVERRIDE"
RUN_FAILED = -1  # Timed out or couldn't launch: the answer is unknown.

Runner = Callable[..., "tuple[int, str]"]


def state_dir() -> str:
    return os.environ.get(DIR_OVERRIDE_ENV) or os.path.join(_hookutil.SCRATCH, "docker-lifecycle")


def _path(*parts: str) -> str:
    return os.path.join(state_dir(), *parts)


def run(args: list, timeout: float = 30) -> "tuple[int, str]":
    """Run a command. A timeout or a failure to launch returns RUN_FAILED, so a
    caller can tell "no answer" from a real non-zero exit. Output goes to a file, not a
    pipe: after a timeout `subprocess.run` waits for a pipe to close, and the plugin that
    `docker desktop` starts can hold it open long after `docker` itself was killed."""
    try:
        with tempfile.TemporaryFile() as out:
            proc = subprocess.run(args, stdout=out, stderr=subprocess.DEVNULL, timeout=timeout, check=False)
            out.seek(0)
            return proc.returncode, out.read().decode("utf-8", "replace").replace("\r\n", "\n")
    except (OSError, subprocess.SubprocessError):
        return RUN_FAILED, ""


def _mtime(path: str) -> Optional[float]:
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


# --- Marker and leases ------------------------------------------------------


def has_marker() -> bool:
    return os.path.exists(_path("started-by-session"))


def write_marker(pids=()) -> None:
    """Write the marker. Binding process IDs to an existing marker keeps its time,
    which counts as a `docker` command in `newest_lease_age`."""
    path = _path("started-by-session")
    previous = _mtime(path) if pids else None
    os.makedirs(state_dir(), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"pids": sorted(pids)}, handle)
    if previous is not None:
        os.utime(path, (previous, previous))


def marker_pids() -> Optional[list]:
    """None with no marker; [] when it isn't bound to a backend yet."""
    try:
        with open(_path("started-by-session"), encoding="utf-8") as handle:
            pids = json.load(handle).get("pids")
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError):
        return []
    return [p for p in pids if isinstance(p, int)] if isinstance(pids, list) else []


def touch_lease(session_id: str, now: Optional[float] = None) -> None:
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", session_id or "unknown")
    path = _path("leases", safe)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8"):
        pass
    stamp = time.time() if now is None else now
    os.utime(path, (stamp, stamp))


def newest_lease_age(now: float) -> Optional[float]:
    """Seconds since any session's last `docker` command, or since a session's start
    task wrote the marker; None with neither."""
    paths = glob.glob(_path("leases", "*")) + [_path("started-by-session")]
    stamps = [stamp for stamp in map(_mtime, paths) if stamp is not None]
    return now - max(stamps) if stamps else None


def clear_marker() -> None:
    with contextlib.suppress(OSError):
        os.remove(_path("started-by-session"))


def clear_leases(before: Optional[float] = None) -> None:
    for path in glob.glob(_path("leases", "*")):
        stamp = _mtime(path)
        if stamp is not None and (before is None or stamp < before):
            with contextlib.suppress(OSError):
                os.remove(path)


def clear_ownership(before: Optional[float] = None) -> None:
    """Forget a session's engine. With `before`, a lease or marker written since
    then belongs to a newer command or start and stays."""
    clear_leases(before)
    stamp = _mtime(_path("started-by-session"))
    if stamp is not None and (before is None or stamp < before):
        clear_marker()


def idle_stop_failures() -> int:
    """Plain idle stops in a row that left Docker running."""
    with contextlib.suppress(OSError, ValueError):
        with open(_path("idle-stop-failures"), encoding="utf-8") as handle:
            return int(handle.read().strip() or 0)
    return 0


def record_idle_stop_failure() -> int:
    count = idle_stop_failures() + 1
    os.makedirs(state_dir(), exist_ok=True)
    with open(_path("idle-stop-failures"), "w", encoding="utf-8") as handle:
        handle.write(str(count))
    return count


def clear_idle_stop_failures() -> None:
    with contextlib.suppress(OSError):
        os.remove(_path("idle-stop-failures"))


def wsl_check_pending() -> bool:
    """Whether a stop left Docker's WSL distro running, or its state unread."""
    return os.path.exists(_path("wsl-check-pending"))


def set_wsl_check_pending(pending: bool) -> None:
    if pending:
        os.makedirs(state_dir(), exist_ok=True)
        with open(_path("wsl-check-pending"), "w", encoding="utf-8"):
            pass
    else:
        with contextlib.suppress(OSError):
            os.remove(_path("wsl-check-pending"))


def mark_engine_seen() -> None:
    os.makedirs(state_dir(), exist_ok=True)
    with open(_path("engine-seen"), "w", encoding="utf-8"):
        pass


def last_answer() -> Optional[float]:
    """When the engine last answered the watchdog or a session's hook. Compare two reads
    to see an answer in between: after a clock change the time itself proves nothing."""
    return _mtime(_path("engine-seen"))


def engine_seen_recently(now: float) -> bool:
    stamp = last_answer()
    # On Python 3.12 a stamp written this instant can read a fraction of a microsecond
    # after a later time.time(): the two round it differently (dev-env#1618). A stamp
    # more than a second ahead means the clock moved back, and doesn't count.
    return stamp is not None and -1 < now - stamp < ENGINE_SEEN_SECONDS


def process_created(pid: int) -> Optional[float]:
    """When a process started, in epoch seconds; None if it can't be read. A Win32
    call, not a subprocess, so it still answers when memory pressure times out every
    command."""
    kernel32 = ctypes.WinDLL("kernel32")  # Its own instance: the prototypes below don't leak.
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        return ticks / 10_000_000 - 11_644_473_600  # 100 ns ticks since 1601 to the epoch
    finally:
        kernel32.CloseHandle(handle)


def count_from(now: float) -> None:
    os.makedirs(state_dir(), exist_ok=True)
    with open(_path("count-since"), "w", encoding="utf-8"):
        pass
    os.utime(_path("count-since"), (now, now))


def _counted(now: float, seconds: float) -> float:
    """`seconds`, without any time before `count-since`."""
    since = _mtime(_path("count-since"))
    return min(seconds, now - since) if since is not None and since <= now else seconds


def unanswered_for(now: float, pids: Optional[set]) -> Optional[float]:
    """Call after a check without an answer: it starts the `unhealthy-since` clock if
    it isn't running. Returns the seconds the running backend, whose processes are
    `pids`, has gone without an engine answer, or None when that isn't known for certain:
    no backend, or a process that can't be read. Counted from the newest backend process,
    or, if the engine has answered since the oldest one started, from the first
    unanswered check after that answer, whichever is later, and never from before
    `count-since`."""
    if not pids:
        return None
    created = [process_created(pid) for pid in pids]
    if any(stamp is None for stamp in created):
        return None
    silent = unhealthy_for(now, True)
    age = now - max(created)
    if age < 0:  # The clock moved back, so the process's start says nothing.
        age = silent
    age = _counted(now, age)
    seen = last_answer()
    if seen is not None and seen >= min(created):
        return min(silent, age)
    return age


def window_age(now: float, pids: Optional[set]) -> Optional[float]:
    """Seconds since Docker's window process started, without any time before
    `count-since`; None when it can't be read. The oldest process, because the window
    keeps starting helpers under the same name."""
    created = [process_created(pid) for pid in pids or ()]
    if not created or any(stamp is None for stamp in created):
        return None
    return _counted(now, now - min(created))


def lapsed(now: float, record: bool = False) -> bool:
    """Whether no tick has run for LAPSE_SECONDS, so a silence that spans the gap proves
    nothing. `record` stamps this moment as a tick, and as the end of such a gap."""
    previous = _mtime(_path("last-tick"))
    gap = previous is not None and now - previous > LAPSE_SECONDS
    if record:
        os.makedirs(state_dir(), exist_ok=True)
        with open(_path("last-tick"), "w", encoding="utf-8"):
            pass
        os.utime(_path("last-tick"), (now, now))
        if gap:
            count_from(now)
    return gap


# --- Engine and process checks ----------------------------------------------


def engine_up(runner: Runner = run, timeout: float = 15) -> Optional[bool]:
    """True when the engine answers, False when it refuses, None when the check
    timed out. While Docker is starting, the same call fails with an HTTP 500, so
    `docker desktop status` isn't used here."""
    code, out = runner(DOCKER + ["version", "--format", "{{.Server.Version}}"], timeout=timeout)
    if code == RUN_FAILED:
        return None
    return code == 0 and bool(out.strip())


def _pids(image: str, runner: Runner) -> Optional[set]:
    """Process IDs running `image`; None when tasklist fails."""
    code, out = runner(["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"], timeout=15)
    if code != 0 or not out.strip():
        return None
    pids = set()
    for row in csv.reader(out.splitlines()):
        if len(row) >= 2 and row[0].lower() == image.lower() and row[1].isdigit():
            pids.add(int(row[1]))
    return pids


def _image_running(image: str, runner: Runner) -> bool:
    """A tasklist that fails or times out reads as running: "not running" leads to
    deleting sockets and clearing a session's ownership, which an unknown state must
    never do. Under memory pressure on 2026-11-11 every check timed out at once."""
    pids = _pids(image, runner)
    return pids is None or bool(pids)


def backend_running(runner: Runner = run) -> bool:
    return _image_running(BACKEND_IMAGE, runner)


UNREADABLE = "Docker's processes can't be read"


class DockerState(NamedTuple):
    """What runs, and when the engine last answered. None for processes that can't be read."""
    backends: Optional[set]
    windows: Optional[set]
    answer: Optional[float]


def docker_state(runner: Runner = run) -> DockerState:
    return DockerState(_pids(BACKEND_IMAGE, runner), _pids(TRAY_IMAGE, runner), last_answer())


def came_back(before: DockerState, after: DockerState) -> str:
    """Why a stop decided on `before` must not go ahead now, or "". A state that can't be
    read is a reason too."""
    if after.answer != before.answer:
        return "the engine answered meanwhile"
    if None in (before.backends, before.windows, after.backends, after.windows):
        return UNREADABLE
    if after.backends - before.backends:
        return "a new backend started meanwhile"
    # The window starts and ends helpers under its own name; a relaunch shares none.
    if after.windows and not after.windows & before.windows:
        return "Docker Desktop was opened again meanwhile"
    return ""


def wait_for_exit(runner: Runner = run, clock=time.monotonic, sleep=time.sleep) -> bool:
    """Whether Docker's backend and window both go within EXIT_WAIT_SECONDS."""
    deadline = clock() + EXIT_WAIT_SECONDS
    while backend_running(runner) or tray_running(runner):
        if clock() >= deadline:
            return False
        sleep(EXIT_POLL_SECONDS)
    return True


def answers_at_last(runner: Runner = run, clock=time.monotonic, sleep=time.sleep) -> bool:
    """Whether the engine answers within CONFIRM_SECONDS. Keeps asking, because a check
    that fails can come back at once while one that hangs uses all the time."""
    deadline = clock() + CONFIRM_SECONDS
    while clock() < deadline:
        if engine_up(runner, timeout=max(1, deadline - clock())):
            return True
        sleep(EXIT_POLL_SECONDS)
    return False


def launch_desktop() -> bool:
    """Open Docker Desktop itself. Only the start task may call this: a launch from the
    Claude app's process tree is what ADR-158 forbids."""
    try:
        os.startfile(os.path.join(
            os.environ.get("ProgramFiles", r"C:\Program Files"), "Docker", "Docker", TRAY_IMAGE))
    except OSError:
        return False
    return True


def backend_pids(runner: Runner = run) -> Optional[set]:
    return _pids(BACKEND_IMAGE, runner)


def tray_running(runner: Runner = run) -> bool:
    return _image_running(TRAY_IMAGE, runner)


def wsl_distros(runner: Runner = run) -> Optional[dict]:
    """Each WSL distro's state by name, from `wsl --list --verbose`; None when it
    can't be read. Listing never starts WSL's VM."""
    os.environ["WSL_UTF8"] = "1"  # Otherwise wsl.exe writes UTF-16.
    code, out = runner(["wsl", "--list", "--verbose"], timeout=30)
    if code != 0:
        return None
    distros = {}
    for line in out.replace("\x00", "").splitlines():
        words = line.strip().lstrip("*").split()
        if len(words) >= 3 and words[0] != "NAME":
            distros[words[0]] = words[1]
    return distros


def container_count(runner: Runner = run) -> int:
    """A count that fails reads as one container, so an unknown holds the engine
    rather than stopping it under a running container."""
    code, out = runner(DOCKER + ["ps", "-q"], timeout=30)
    return len(out.split()) if code == 0 else 1


def owns_engine(runner: Runner = run) -> Optional[bool]:
    """Whether the marker belongs to the backend running now. None when the backend's
    process IDs can't be read. A marker naming other processes is from an engine
    that has since gone, so the running one is the user's: the marker is dropped."""
    bound = marker_pids()
    if bound is None:
        return False
    current = backend_pids(runner)
    if not current:
        return None
    if not bound:
        write_marker(current)  # First sighting of the engine this start launched.
        return True
    if set(bound) & current:
        return True
    log(f"marker named backend {sorted(bound)}, now {sorted(current)}: this engine is the user's")
    clear_marker()
    return False


def hypervisor_present(runner: Runner = run) -> Optional[bool]:
    """False means WSL 2 can't boot (Wsl/.../HCS_E_HYPERV_NOT_INSTALLED). None when
    the check didn't answer; callers treat that as present, so a broken check never
    blocks a start."""
    code, out = runner(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         "(Get-CimInstance Win32_ComputerSystem).HypervisorPresent"],
        timeout=30,
    )
    answer = out.strip().lower()
    if code != 0 or answer not in ("true", "false"):
        return None
    return answer == "true"


HYPERVISOR_FIX = (
    "The Windows hypervisor isn't running, so WSL 2 and Docker can't start. The usual cause "
    "is virtualization being off in the BIOS (AMD: SVM Mode; ASUS: Advanced > CPU "
    "Configuration > SVM Mode > Enabled). Check the System event log for "
    "Microsoft-Windows-Hyper-V-Hypervisor event 42. Software can't change this setting."
)


def boot_time(now: float) -> float:
    uptime = ctypes.windll.kernel32.GetTickCount64
    uptime.restype = ctypes.c_ulonglong
    return now - uptime() / 1000


def same_boot(a: float, b: float) -> bool:
    """Clock adjustments move the computed boot time a little between ticks."""
    return abs(a - b) <= SAME_BOOT_SECONDS


def read_health() -> dict:
    with contextlib.suppress(OSError, ValueError):
        with open(_path("health.json"), encoding="utf-8") as handle:
            data = json.load(handle)
            if isinstance(data, dict):
                return data
    return {}


def cached_hypervisor(boot: float) -> Optional[bool]:
    """The watchdog's answer for this boot, or None if it hasn't checked yet."""
    data = read_health()
    stored = data.get("boot")
    if isinstance(stored, (int, float)) and same_boot(stored, boot) and isinstance(data.get("hypervisor"), bool):
        return data["hypervisor"]
    return None


# --- Unhealthy clock --------------------------------------------------------


def unhealthy_age(now: float) -> float:
    """Seconds since the watchdog first saw Docker stuck; 0 if it isn't, or if the
    engine has answered since, to the watchdog or to a session's hook."""
    with contextlib.suppress(OSError, ValueError):
        with open(_path("unhealthy-since"), encoding="utf-8") as handle:
            since = float(handle.read())
        seen = last_answer()
        # A stamp from the future means the clock moved back, and doesn't count.
        answered = seen is not None and since < seen <= max(now, time.time()) + 1
        return 0 if answered else now - since
    return 0


def window_alone_for(now: float, windows: Optional[set]) -> Optional[float]:
    """Call when a window runs with no backend. Seconds since that was first seen, or
    since the window opened if that is later; None when its processes can't be read. The
    backend's own clock isn't used: a restart keeps the window while the backend is away."""
    age = window_age(now, windows)
    if age is None:
        return None
    since = None
    with contextlib.suppress(OSError, ValueError):
        with open(_path("window-since"), encoding="utf-8") as handle:
            since = float(handle.read())
    if since is None or since > now:
        since = now
        os.makedirs(state_dir(), exist_ok=True)
        with open(_path("window-since"), "w", encoding="utf-8") as handle:
            handle.write(str(now))
    return now - since if age < 0 else min(now - since, age)


def forget_window() -> None:
    with contextlib.suppress(OSError):
        os.remove(_path("window-since"))


def unhealthy_for(now: float, unhealthy: bool) -> float:
    """Start, read or reset the unhealthy clock."""
    path = _path("unhealthy-since")
    if not unhealthy:
        with contextlib.suppress(OSError):
            os.remove(path)
        return 0
    age = unhealthy_age(now)
    if age > 0:
        return age
    os.makedirs(state_dir(), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(str(now))
    return 0


# --- Stale socket repair ----------------------------------------------------


def socket_dirs() -> list:
    """Directories Docker keeps AF_UNIX sockets in, in the real location and in
    the view a session-started Docker wrote through."""
    local = os.environ.get("LOCALAPPDATA", "")
    if not local:
        return []
    dirs = [os.path.join(local, "Docker", "run"), os.path.join(local, "docker-secrets-engine")]
    for cache in glob.glob(os.path.join(local, "Packages", "Claude_*", "LocalCache", "Local")):
        dirs += [os.path.join(cache, "Docker", "run"), os.path.join(cache, "docker-secrets-engine")]
    return dirs


def clean_stale_sockets(older_than: float, dirs: Optional[list] = None, lstat=os.lstat) -> "tuple[list, list]":
    """Delete AF_UNIX socket files older than `older_than`, and nothing else. The
    caller confirmed at that time that no backend was running; a newer socket
    belongs to a backend launched since. Returns (removed, failed)."""
    removed, failed = [], []
    for directory in socket_dirs() if dirs is None else dirs:
        try:
            names = os.listdir(directory)
        except OSError:
            continue
        for name in names:
            path = os.path.join(directory, name)
            try:
                info = lstat(path)
                if getattr(info, "st_reparse_tag", 0) != IO_REPARSE_TAG_AF_UNIX:
                    continue
                if info.st_mtime >= older_than:
                    continue
                os.unlink(path)
                removed.append(path)
            except OSError as exc:
                failed.append(f"{path}: {exc}")
    return removed, failed


# --- Decision ---------------------------------------------------------------


class Snapshot(NamedTuple):
    marker: bool
    engine: bool
    backend: bool
    tray: bool
    lease_age: Optional[float]
    containers: int
    unhealthy_for: float


NOTHING = "nothing"
HOLD = "hold"
STOP = "stop"
FORCE_STOP = "force-stop"
WAIT = "wait-unhealthy"
TIDY = "tidy"
UNKNOWN = "unknown"


def decide(state: Snapshot) -> str:
    """What one watchdog tick should do. Pure, so every state is testable. The
    tick never calls this when the engine check didn't answer."""
    if state.engine:
        if not state.marker:
            return NOTHING  # The user started it.
        if state.lease_age is not None and state.lease_age < IDLE_SECONDS:
            return NOTHING
        if state.containers and state.lease_age is not None and state.lease_age < CONTAINER_HOLD_SECONDS:
            return HOLD
        return STOP
    if state.backend or state.tray:
        # A backend with no engine, or a tray with no backend. Both can be a
        # normal start for a moment; neither recovers once it has lasted.
        return FORCE_STOP if state.unhealthy_for >= WEDGE_SECONDS else WAIT
    return TIDY


# --- Evidence capture -------------------------------------------------------

# Docker rotates each log at about 1 MB, so a capture is about 2 MB and the newest
# CAPTURE_KEEP of them about 10 MB (dev-env#1542).
CAPTURE_KEEP = 5
DOCKER_LOGS = (("host", "com.docker.backend.exe.log"), ("vm", "init.log"))
_CAPTURE_NAME = re.compile(r"^\d{8}-\d{6}$")


def docker_log_dir() -> str:
    return os.path.join(os.environ.get("LOCALAPPDATA", ""), "Docker", "log")


def free_memory_mb() -> Optional["tuple[int, int]"]:
    """(free, total) physical memory in MB, or None. A Win32 call, so it answers
    when memory pressure times out every command."""

    class MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD)] + [
            (name, ctypes.c_ulonglong) for name in (
                "ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile",
                "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual")]

    status = MemoryStatus()
    status.dwLength = ctypes.sizeof(MemoryStatus)
    if not ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return status.ullAvailPhys // 2**20, status.ullTotalPhys // 2**20


def resources() -> str:
    """Free memory and disk for a log line. No subprocess, so it answers under load."""
    memory = disk = None
    with contextlib.suppress(OSError, AttributeError):
        memory = free_memory_mb()
    with contextlib.suppress(OSError):
        disk = shutil.disk_usage(os.path.expanduser("~")).free
    return (
        "free memory " + (f"{memory[0]} MB of {memory[1]} MB" if memory else "unknown")
        + ", free disk " + (f"{disk / 2**30:.1f} GB" if disk is not None else "unknown")
    )


def _capture_facts(runner: Runner) -> "tuple[str, list]":
    """The text file's body, and what couldn't be read."""
    lines, failed = [], []
    try:
        memory = free_memory_mb()
    except (OSError, AttributeError) as exc:
        memory = None
        failed.append(f"free memory: {exc}")
    lines.append("free memory: " + (f"{memory[0]} MB of {memory[1]} MB" if memory else "unknown"))
    code, out = runner(["tasklist", "/FI", "IMAGENAME eq vmmemWSL", "/FO", "CSV", "/NH"], timeout=15)
    rows = [row for row in csv.reader(out.splitlines()) if len(row) >= 5 and row[0].lower() == "vmmemwsl"]
    if code != 0:
        failed.append(f"tasklist vmmemWSL rc={code}")
    lines.append("vmmemWSL working set: " + (", ".join(row[4] for row in rows) if rows else "not running or unknown"))
    os.environ["WSL_UTF8"] = "1"  # Otherwise wsl.exe writes UTF-16.
    code, out = runner(["wsl", "--list", "--verbose"], timeout=30)
    if code != 0:
        failed.append(f"wsl --list --verbose rc={code}")
    lines += [f"wsl --list --verbose (rc={code}):", out.replace("\x00", "").rstrip()]
    return "\n".join(lines) + "\n", failed


def evidence_saved() -> bool:
    """Whether this stall's evidence is already saved. A stop that fails is tried again
    on every tick, and new captures would push out the one showing how the stall began."""
    with contextlib.suppress(OSError, ValueError):
        with open(_path("unhealthy-since"), encoding="utf-8") as handle:
            since = float(handle.read())
        root = _path("captures")
        return any(os.path.getmtime(os.path.join(root, name)) > since
                   for name in os.listdir(root) if _CAPTURE_NAME.match(name))
    return False


def capture_evidence(runner: Runner = run, now: Optional[float] = None) -> "tuple[Optional[str], list]":
    """Copy Docker's current host and VM logs and a note of memory and WSL state into
    captures/<timestamp>/, then keep only the newest CAPTURE_KEEP captures. Returns
    (folder, problems); folder is None when nothing could be written. Never raises:
    a force stop must not wait on its evidence (dev-env#1542)."""
    problems = []
    try:
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() if now is None else now))
        folder = _path("captures", stamp)
        os.makedirs(folder, exist_ok=True)
    except OSError as exc:
        return None, [f"capture folder: {exc}"]
    source = docker_log_dir()
    for sub, name in DOCKER_LOGS:
        try:
            shutil.copyfile(os.path.join(source, sub, name), os.path.join(folder, name))
        except OSError as exc:
            problems.append(f"{sub}/{name}: {exc}")
    try:
        body, failed = _capture_facts(runner)
        problems += failed
        with open(os.path.join(folder, "state.txt"), "w", encoding="utf-8") as handle:
            handle.write(body)
    except Exception as exc:  # noqa: BLE001 -- the evidence is best effort, the stop isn't
        problems.append(f"state.txt: {type(exc).__name__}: {exc}")
    problems += prune_captures()
    return folder, problems


def prune_captures() -> list:
    """Delete all but the newest CAPTURE_KEEP capture folders. Only names a capture
    writes are touched. Returns what couldn't be deleted."""
    root = _path("captures")
    try:
        names = sorted(name for name in os.listdir(root) if _CAPTURE_NAME.match(name))
    except OSError:
        return []
    failed = []
    for name in names[:-CAPTURE_KEEP]:
        try:
            shutil.rmtree(os.path.join(root, name))
        except OSError as exc:
            failed.append(f"prune {name}: {exc}")
    return failed


# --- Lock and log -----------------------------------------------------------


@contextlib.contextmanager
def lifecycle_lock(wait_seconds: float = 0):
    """Yield True when the lock was taken. A byte-range lock on an open handle:
    Windows releases it when the process exits, however it exits, so a crash,
    a reboot or Task Scheduler's time limit can't leave a stale lock behind."""
    os.makedirs(state_dir(), exist_ok=True)
    handle = os.open(_path("lock"), os.O_CREAT | os.O_RDWR)
    deadline = time.monotonic() + wait_seconds
    held = False
    try:
        while True:
            try:
                msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
                held = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(1)
        yield held
    finally:
        if held:
            with contextlib.suppress(OSError):
                msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)
        os.close(handle)


def log(message: str) -> None:
    """Best effort: a logging failure never changes what the watchdog does."""
    with contextlib.suppress(OSError):
        os.makedirs(state_dir(), exist_ok=True)
        path = _path("watchdog.log")
        if os.path.exists(path) and os.path.getsize(path) > LOG_MAX_BYTES:
            os.replace(path, path + ".1")
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {message}\n")
