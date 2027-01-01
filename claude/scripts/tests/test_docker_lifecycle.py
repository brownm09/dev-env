#!/usr/bin/env python3
"""Tests for _docker_lifecycle.py, pre-tool-use-docker-start.py,
docker-watchdog.py and register-docker-watchdog.ps1 (dev-env#1278, ADR-158).

Required when changing `_docker_lifecycle.py`, `pre-tool-use-docker-start.py`,
`docker-watchdog.py` or `register-docker-watchdog.ps1`.
Run: py -3 claude/scripts/tests/test_docker_lifecycle.py

Nothing here touches real Docker: a FakeDocker answers every command, records
what it was asked to run, and charges each call its timeout on a fake clock.
`DOCKER_LIFECYCLE_DIR_OVERRIDE` keeps state in a temp directory and
`HOOK_HEARTBEAT_DIR_OVERRIDE` keeps the heartbeat out of the real ledger. It pins
which commands need the engine, the direct-start block (nested shells and
launchers included), starting only through the scheduled task within the hook's
timeout, every stop-decision state, a Docker that comes back during a repair, checks that time out across many ticks,
ownership races, the process lock, ending Docker's processes when its own stop fails,
the start task's wait for an exiting backend and its launch of Docker Desktop when
Docker's own start did nothing, the evidence saved before a force stop
(from a fake Docker log directory), the once-per-boot hypervisor check, deleting
only old AF_UNIX sockets, and the registration script's task settings, and (dev-env#1861) the force stop after
repeated idle stops that leave Docker running, held while a container runs, ending
Docker's own WSL distro after any stop, and the log line for every tick that leaves
an idle engine up.

Scope gap: the failure this exists for only reproduces on a real machine, inside the
Claude app's process tree, and CI has no Docker Desktop. When changing how Docker is
started or stopped, also check by hand: with the engine down, a session's `docker ps`
succeeds; `py -3 claude/scripts/docker-watchdog.py --status` shows it as started by a
session; after 15 to 20 minutes idle it has stopped and `wsl --list --running` lists
no `docker-desktop`; and a later start shows no Inference manager error.

Exit 0 = all pass.
"""
import importlib.util
import json
import os
import re
import signal
from _throwaway_repo import _rmtree  # clears read-only git files (dev-env#1749)
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

_TMP = tempfile.mkdtemp(prefix="docker_lifecycle_")
os.environ["DOCKER_LIFECYCLE_DIR_OVERRIDE"] = os.path.join(_TMP, "state")
# A force stop copies Docker's logs from here, and repair deletes sockets under it.
os.environ["LOCALAPPDATA"] = os.path.join(_TMP, "localappdata")
os.environ["HOOK_HEARTBEAT_DIR_OVERRIDE"] = os.path.join(_TMP, "heartbeat")

import _docker_lifecycle as lifecycle  # noqa: E402


def _load(filename):
    spec = importlib.util.spec_from_file_location(filename.replace("-", "_")[:-3], SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hook = _load("pre-tool-use-docker-start.py")
watchdog = _load("docker-watchdog.py")
EXE = "C:\\Program Files\\Docker\\Docker\\Docker Desktop.exe"
CLI = "C:\\Program Files\\Docker\\Docker\\resources\\bin\\docker.exe"
# The fakes' process IDs may belong to real processes here, so no test reads one by
# accident: every process is a minute old unless a test says otherwise.
_real_process_created = lifecycle.process_created
lifecycle.process_created = lambda _pid: time.time() - 60


def _no_real_launch():
    """No test may open the real Docker Desktop, even when the code under test is broken:
    on 2026-12-15 a mutation run did, from inside the Claude app."""
    raise AssertionError("launched the real Docker Desktop")


lifecycle.launch_desktop = _no_real_launch


def _reset_state():
    _rmtree(lifecycle.state_dir(), ignore_errors=True)


class FakeDocker:
    """Answers the commands the lifecycle code runs, records them, and advances
    `elapsed` by each call's timeout, the worst case for a real call."""

    def __init__(self, engine=False, backend=False, tray=False, containers=0,
                 hypervisor=True, stop_rc=0, task_rc=0, up_after_polls=None, failing=(),
                 backend_pid=4242, on=None, answers_within=None, kill_works=True, start_works=True,
                 stop_works=True, distro=None, ubuntu=False, terminate_works=True):
        self.distro = distro  # docker-desktop Running; None: whenever the backend runs.
        self.ubuntu = ubuntu
        self.terminate_works = terminate_works
        self.failing = failing  # Command prefixes that time out.
        self.answers_within = answers_within  # `docker version` times out below this timeout.
        self.kill_works = kill_works
        self.start_works = start_works
        self.stop_works = stop_works  # False: the stop returns stop_rc and stops nothing.
        self.tray_pid = 5151
        self.engine = engine
        self.backend = backend
        self.tray = tray
        self.containers = containers
        self.hypervisor = hypervisor
        self.stop_rc = stop_rc
        self.task_rc = task_rc
        self.up_after_polls = up_after_polls
        self.backend_pid = backend_pid
        self.on = on or {}  # Command prefix -> callable run just before answering.
        self.calls = []
        self.elapsed = 0.0
        self.charge = None  # Seconds per call; None: its timeout.

    def ran(self, *words):
        return any(all(w in call for w in words) for call in self.calls)

    def clock(self):
        return self.elapsed

    def sleep(self, seconds):
        self.elapsed += seconds

    def __call__(self, args, timeout=30):
        self.calls.append(list(args))
        self.elapsed += timeout if self.charge is None else self.charge
        joined = " ".join(args).replace("docker --context desktop-linux ", "docker ")
        for prefix, action in self.on.items():
            if joined.startswith(prefix):
                action()
        if any(joined.startswith(prefix) for prefix in self.failing):
            return lifecycle.RUN_FAILED, ""
        if joined.startswith("docker version"):
            if self.answers_within is not None and timeout < self.answers_within:
                return lifecycle.RUN_FAILED, ""
            if self.up_after_polls is not None:
                self.up_after_polls -= 1
                if self.up_after_polls <= 0:
                    self.engine = self.backend = True
            return (0, "29.4.3\n") if self.engine else (1, "")
        if joined.startswith("docker ps"):
            return 0, "abc\n" * self.containers
        if joined.startswith("wsl --list --verbose"):
            # Docker's distro runs with its backend unless a test pins it.
            distro = self.backend if self.distro is None else self.distro
            return 0, ("  NAME              STATE           VERSION\n"
                       f"* docker-desktop    {'Running' if distro else 'Stopped'}         2\n"
                       f"  Ubuntu            {'Running' if self.ubuntu else 'Stopped'}         2\n")
        if joined.startswith("wsl --terminate docker-desktop"):
            if self.terminate_works:
                self.distro = False
            return 0, ""
        if joined.startswith("tasklist"):
            image = joined.split("IMAGENAME eq ")[1].split(" /FO")[0]
            if image == "vmmemWSL":
                return 0, '"vmmemWSL","70268","Services","0","1,699,172 K"\n'
            if image == lifecycle.BACKEND_IMAGE:
                up, pid = self.backend, self.backend_pid
            else:
                up, pid = self.tray, self.tray_pid
            return 0, (f'"{image}","{pid}","Console","1","10,000 K"\n' if up
                       else "INFO: No tasks are running which match the specified criteria.\n")
        if args[0] == "powershell":
            return 0, "True\n" if self.hypervisor else "False\n"
        if args[0] == "schtasks":
            return self.task_rc, ""
        if joined.startswith("docker desktop stop"):
            if self.stop_rc == 0 and self.stop_works:
                self.engine = self.backend = self.tray = False
            return self.stop_rc, ""
        if joined.startswith("docker desktop start"):
            self.engine = self.backend = self.start_works
            return 0, ""
        if args[0] == "taskkill":
            if self.kill_works and {str(self.backend_pid), str(self.tray_pid)} & set(args):
                self.engine = self.backend = self.tray = False
            return 128, ""  # What it returns when any one of them isn't running.
        raise AssertionError(f"unexpected command: {joined}")


def _with_process_created(test):
    def wrapped():
        original = lifecycle.process_created
        try:
            test()
        finally:
            lifecycle.process_created = original
    wrapped.__name__ = test.__name__
    return wrapped


def _eq(actual, expected, label):
    assert actual == expected, f"{label}: expected {expected!r}, got {actual!r}"


def _write_unhealthy_since(seconds_ago):
    os.makedirs(lifecycle.state_dir(), exist_ok=True)
    with open(os.path.join(lifecycle.state_dir(), "unhealthy-since"), "w", encoding="utf-8") as handle:
        handle.write(str(time.time() - seconds_ago))


def _lease_exists(name="s1"):
    return os.path.exists(os.path.join(lifecycle.state_dir(), "leases", name))


# --- Command classification -------------------------------------------------


def test_commands_that_need_the_engine():
    for command in (
        "docker ps",
        "docker compose -f docker-compose.test.yml up -d",
        "docker-compose up",
        "docker.exe ps",
        "cd apps/api && docker compose up -d",
        "git status; docker ps",
        "$x = 1; if ($?) { docker ps }",
        "FOO=1 docker ps",
        "& docker ps",
        "docker info >/dev/null 2>&1 && echo up || echo down",
        "cd x && (docker info --format '{{.ServerVersion}}' || echo down)",
        "docker rm -f ll-revcheck >/dev/null && echo removed",
        "echo hi | docker login --help; docker images",
        # Flags after the subcommand belong to it, not to `docker`.
        "docker run -v data:/data postgres",
        "docker compose down -v",
        "docker run -h host alpine",
        "docker exec c node --version",
        "docker run --rm node:20 node -v",
        "docker --context desktop-linux ps",
        f'& "{CLI}" ps',
        "/c/Program\\ Files/Docker/Docker/resources/bin/docker.exe ps",
        'powershell -NoProfile -Command "docker ps"',
        "bash -lc 'docker compose up -d'",
    ):
        _eq(hook.classify(command), hook.NEEDS_ENGINE, command)


def test_mentions_and_other_commands_start_nothing():
    for command in (
        "git status",
        "git grep docker",
        "grep -rn 'docker ps' .",
        'echo "docker ps"',
        "git commit -m 'docker compose up'",
        'git commit -m "powershell -Command docker desktop start"',
        "gh issue view 1278 --json title",
        "cat <<'EOF'\ndocker ps\nEOF",
        f'Test-Path "{EXE}"',
        f'grep -n "Docker Desktop.exe" notes.md',
        f'Get-Item "{EXE}"',
        'echo "bash -c docker ps"',
        "ls docker",
        "ls /usr/bin/docker",
        "dockerfile-lint Dockerfile",
        'powershell -NoProfile -Command "Get-Date"',
    ):
        _eq(hook.classify(command), None, command)


def test_subcommands_that_do_not_need_the_engine():
    for command in (
        "docker", "docker --version", "docker -v", "docker --help", "docker help",
        "docker context ls", "docker desktop status", "docker desktop stop --force",
        "docker desktop --help", "docker desktop logs",
        "docker desktop start --help", "docker compose --help", "docker ps -h",
        "docker --context default --version",
    ):
        _eq(hook.classify(command), None, command)


def test_direct_starts_are_recognised():
    for command in (
        "docker desktop start",
        "docker desktop start --timeout 180",
        "docker desktop restart",
        "docker ps; docker desktop start",
        "docker --context default desktop start",
        f'"{CLI}" desktop start',
        f'& "{EXE}"',
        f'Start-Process "{EXE}"',
        f'Start-Process -WindowStyle Hidden "{EXE}"',
        f'start "{EXE}"',
        f'saps "{EXE}"',
        f'cmd //c start "" "{EXE}"',
        "/c/Program\\ Files/Docker/Docker/Docker\\ Desktop.exe &",
        '"/c/Program Files/Docker/Docker/Docker Desktop.exe" &',
        'powershell -NoProfile -Command "docker desktop start"',
        "pwsh -c 'docker desktop restart'",
        'bash -c "docker desktop start"',
        'powershell -Command "docker ps; docker desktop start"',
    ):
        _eq(hook.classify(command), hook.DIRECT_START, command)


def _repo_with_config(config):
    repo = tempfile.mkdtemp(dir=_TMP)
    os.makedirs(os.path.join(repo, ".claude"))
    with open(os.path.join(repo, ".claude", "hook-config.json"), "w", encoding="utf-8") as handle:
        if isinstance(config, str):
            handle.write(config)
        else:
            json.dump(config, handle)
    return repo


def test_project_test_commands_reach_docker_without_naming_it():
    repo = _repo_with_config({
        "docker_test_commands": [r"^npm test\b(?!.*-w @x/web)", "(unbalanced"],
        "docker_test_skip": "SKIP_DB",
    })
    subdir = os.path.join(repo, "apps", "api")
    os.makedirs(subdir)
    for cwd in (repo, subdir):
        _eq(hook.classify("npm test", cwd), hook.NEEDS_ENGINE, "named test command")
        _eq(hook.classify("FOO=1 npm test -w @x/api", cwd), hook.NEEDS_ENGINE, "env prefix")
        _eq(hook.classify("cd apps/api && npm test", cwd), hook.NEEDS_ENGINE, "after cd")
    _eq(hook.classify("npm test -w @x/web", repo), None, "workspace without Docker")
    _eq(hook.classify("SKIP_DB=1 npm test", repo), None, "skip marker")
    _eq(hook.classify("export SKIP_DB=1; npm test", repo), None, "skip marker earlier")
    _eq(hook.classify("git status", repo), None, "other command")
    _eq(hook.classify("SKIP_DB=1 docker ps", repo), hook.NEEDS_ENGINE, "a real docker command still counts")
    _eq(hook.classify("npm test", tempfile.mkdtemp(dir=_TMP)), None, "project without the key")


def test_broken_project_config_is_ignored():
    repo = _repo_with_config("{not json")
    _eq(hook.classify("npm test", repo), None, "broken config")
    _eq(hook.classify("docker ps", repo), hook.NEEDS_ENGINE, "docker still detected")


def test_project_config_of_the_wrong_type_is_ignored():
    # A string would be iterated a character at a time, and "^" matches every command.
    repo = _repo_with_config({"docker_test_commands": "^npm test", "docker_test_skip": ["SKIP_DB"]})
    _eq(hook.classify("git status", repo), None, "string pattern list")
    _eq(hook.classify("npm test", repo), None, "string pattern list, its own command")
    _eq(hook.classify("docker desktop start", repo), hook.DIRECT_START, "the block survives a bad skip")
    for config in ("[1, 2]", '"text"', '{"docker_test_commands": [3, "^npm test"]}'):
        repo = _repo_with_config(config)
        expected = hook.NEEDS_ENGINE if "npm test" in config else None
        _eq(hook.classify("npm test", repo), expected, config)


def _run_hook(command, tool="Bash", python_args=()):
    payload = {"tool_name": tool, "tool_input": {"command": command}, "session_id": "s1"}
    return subprocess.run(
        [sys.executable, *python_args, str(SCRIPTS / "pre-tool-use-docker-start.py")],
        input=json.dumps(payload).encode("utf-8"), capture_output=True, check=False,
    )


def test_hook_blocks_a_direct_start_with_a_way_out():
    for tool, command in (("Bash", "docker desktop start"), ("PowerShell", "docker desktop start"),
                          ("Bash", 'powershell -Command "docker desktop start"'),
                          ("PowerShell", f'Start-Process "{EXE}"')):
        proc = _run_hook(command, tool)
        _eq(proc.returncode, 2, f"{tool}: {command}")
        message = proc.stderr.decode("utf-8")
        assert "ADR-158" in message and "--status" in message, message


def test_hook_ignores_an_unrelated_command():
    proc = _run_hook("git status")
    _eq((proc.returncode, proc.stdout, proc.stderr), (0, b"", b""), "unrelated command")


def test_a_non_matching_command_runs_no_subprocess():
    # Run the real hook in a fresh interpreter and list every module it imported:
    # with no subprocess module loaded, nothing on this path could start a process.
    for command in ("git status", "git grep docker", "npm test"):
        proc = _run_hook(command, python_args=("-X", "importtime"))
        _eq((proc.returncode, proc.stdout), (0, b""), command)
        imported = {line.rsplit("|", 1)[-1].strip() for line in proc.stderr.decode("utf-8").splitlines()
                    if line.startswith("import time:")}
        assert "_hookio" in imported, "the import trace is empty, so it proves nothing"
        for module in ("subprocess", "_winsubp", "_docker_lifecycle"):
            assert module not in imported, f"{command}: imported {module}"


# --- Starting ---------------------------------------------------------------


def _ensure(fake):
    return hook.ensure_engine("s1", runner=fake, clock=fake.clock, sleep=fake.sleep)


def test_engine_already_up_is_left_alone_and_stays_user_owned():
    _reset_state()
    fake = FakeDocker(engine=True, backend=True)
    _eq(_ensure(fake), (False, ""), "result")
    assert not fake.ran("schtasks"), "must not start a running engine"
    assert not lifecycle.has_marker(), "a running engine with no marker is the user's"
    assert _lease_exists(), "the command still counts as this session's use"


def test_an_engine_seen_a_moment_ago_is_not_probed_again():
    _reset_state()
    _ensure(FakeDocker(engine=True, backend=True))
    fake = FakeDocker(engine=True, backend=True)
    _eq(_ensure(fake), (False, ""), "result")
    _eq(fake.calls, [], "calls")
    stamp = time.time() - lifecycle.ENGINE_SEEN_SECONDS - 1
    os.utime(os.path.join(lifecycle.state_dir(), "engine-seen"), (stamp, stamp))
    _ensure(fake)
    assert fake.ran("docker", "version"), "probes again once the stamp is old"


def test_start_goes_through_the_scheduled_task_never_directly():
    _reset_state()
    fake = FakeDocker(up_after_polls=3)
    _eq(_ensure(fake), (True, ""), "result")
    assert fake.ran("schtasks", "/Run", lifecycle.START_TASK), fake.calls
    assert not fake.ran("docker", "desktop", "start"), "a session must never start Docker directly"
    assert not lifecycle.has_marker(), "the start task writes the marker, under the lock"


def test_a_start_that_cleared_the_lease_gets_it_back():
    # The start task's orphan-tray path force-stops first, which clears every lease.
    _reset_state()
    fake = FakeDocker(up_after_polls=3, on={"schtasks": lambda: lifecycle.clear_leases()})
    _eq(_ensure(fake), (True, ""), "result")
    assert _lease_exists(), "with no lease, the next tick would stop the engine"


def test_hypervisor_off_reports_the_fix_and_starts_nothing():
    for backend in (False, True):  # A leftover backend must not hide the advice.
        _reset_state()
        fake = FakeDocker(hypervisor=False, backend=backend)
        started, problem = _ensure(fake)
        _eq(started, False, "started")
        assert "SVM" in problem, problem
        assert not fake.ran("schtasks"), "starting would only wedge Docker"


def test_the_watchdog_s_hypervisor_answer_is_reused():
    _reset_state()
    boot = lifecycle.boot_time(time.time())
    os.makedirs(lifecycle.state_dir(), exist_ok=True)
    with open(os.path.join(lifecycle.state_dir(), "health.json"), "w", encoding="utf-8") as handle:
        json.dump({"boot": boot, "hypervisor": False}, handle)
    fake = FakeDocker(hypervisor=True)
    started, problem = _ensure(fake)
    assert "SVM" in problem, problem
    assert not fake.ran("powershell"), "the cached answer for this boot is enough"


def test_a_failed_task_run_clears_nobody_s_ownership():
    _reset_state()
    lifecycle.write_marker()
    lifecycle.touch_lease("other")
    fake = FakeDocker(task_rc=1)
    started, problem = _ensure(fake)
    _eq(started, False, "started")
    assert "register-docker-watchdog.ps1" in problem, problem
    assert lifecycle.has_marker() and _lease_exists("other"), "another session's ownership survives"


def test_a_task_run_that_times_out_still_waits():
    _reset_state()
    fake = FakeDocker(up_after_polls=3, failing=("schtasks",))
    _eq(_ensure(fake), (True, ""), "the task may have launched")


def test_a_start_that_never_answers_ends_inside_the_hook_timeout():
    _reset_state()
    fake = FakeDocker()
    started, problem = _ensure(fake)
    _eq(started, False, "started")
    assert "--status" in problem, problem
    assert fake.elapsed <= 165, f"took {fake.elapsed}s of the hook's 180 with every call at its timeout"


def test_a_stuck_docker_gets_a_short_wait():
    _reset_state()
    _write_unhealthy_since(hook.START_BUDGET_SECONDS + 60)
    fake = FakeDocker(backend=True)
    started, problem = _ensure(fake)
    _eq(started, False, "started")
    assert fake.elapsed <= 15 + 30 + 15 + hook.SHORT_WAIT_SECONDS + 15, fake.elapsed


def test_a_user_start_in_progress_is_not_claimed():
    _reset_state()
    fake = FakeDocker(backend=True, up_after_polls=3)
    _eq(_ensure(fake), (True, ""), "result")
    assert not lifecycle.has_marker(), "the user started this one"
    _reset_state()
    fake = FakeDocker(backend=True)
    _eq(_start(fake), 0, "the start task sees it starting")
    assert not fake.ran("docker", "desktop", "start") and not lifecycle.has_marker(), fake.calls


def _start(fake):
    return watchdog.start(runner=fake, clock=fake.clock, sleep=fake.sleep)


def _tick(fake, now=None):
    return watchdog.tick(runner=fake, now=now, clock=fake.clock, sleep=fake.sleep)


# --- Decision table ---------------------------------------------------------


def _state(**changes):
    base = dict(marker=True, engine=True, backend=True, tray=True,
                lease_age=0.0, containers=0, unhealthy_for=0.0)
    base.update(changes)
    return lifecycle.Snapshot(**base)


def test_decide_every_state():
    idle = lifecycle.IDLE_SECONDS
    hold = lifecycle.CONTAINER_HOLD_SECONDS
    wedge = lifecycle.WEDGE_SECONDS
    for changes, expected, label in (
        ({"marker": False, "lease_age": None}, lifecycle.NOTHING, "user-started engine"),
        ({"marker": False, "lease_age": hold * 2}, lifecycle.NOTHING, "user-started, old lease"),
        ({"lease_age": idle - 1}, lifecycle.NOTHING, "recent docker command"),
        ({"lease_age": idle - 1, "containers": 1}, lifecycle.NOTHING, "recent, with containers"),
        ({"lease_age": idle}, lifecycle.STOP, "idle, no containers"),
        ({"lease_age": None}, lifecycle.STOP, "marker but no lease"),
        ({"lease_age": idle, "containers": 1}, lifecycle.HOLD, "idle, containers running"),
        ({"lease_age": hold - 1, "containers": 1}, lifecycle.HOLD, "just inside the hold"),
        ({"lease_age": hold, "containers": 1}, lifecycle.STOP, "hold expired"),
        ({"engine": False}, lifecycle.WAIT, "backend up, engine not yet"),
        ({"engine": False, "unhealthy_for": wedge - 1}, lifecycle.WAIT, "not stuck yet"),
        ({"engine": False, "unhealthy_for": wedge}, lifecycle.FORCE_STOP, "stuck starting"),
        ({"engine": False, "backend": False, "unhealthy_for": wedge}, lifecycle.FORCE_STOP, "orphan tray"),
        ({"engine": False, "marker": False, "unhealthy_for": wedge}, lifecycle.FORCE_STOP, "user start, stuck"),
        ({"engine": False, "backend": False, "tray": False}, lifecycle.TIDY, "all stopped"),
    ):
        _eq(lifecycle.decide(_state(**changes)), expected, label)


def test_two_sessions_hold_the_engine_until_the_newer_lease_ages_out():
    _reset_state()
    now = time.time()
    lifecycle.touch_lease("older", now - lifecycle.IDLE_SECONDS * 3)
    lifecycle.touch_lease("newer", now - 60)
    age = lifecycle.newest_lease_age(now)
    assert 59 <= age <= 61, age
    _eq(lifecycle.decide(_state(lease_age=age)), lifecycle.NOTHING, "newer lease holds it")
    lifecycle.touch_lease("newer", now - lifecycle.IDLE_SECONDS - 1)
    age = lifecycle.newest_lease_age(now)
    _eq(lifecycle.decide(_state(lease_age=age)), lifecycle.STOP, "both aged out")


def test_the_marker_s_own_time_counts_when_no_lease_is_left():
    _reset_state()
    lifecycle.write_marker()
    written = os.path.getmtime(os.path.join(lifecycle.state_dir(), "started-by-session"))
    age = lifecycle.newest_lease_age(written + 60)
    assert abs(age - 60) < 1e-3, age


def test_lease_names_cannot_escape_the_state_directory():
    _reset_state()
    lifecycle.touch_lease("../../evil")
    assert os.path.exists(os.path.join(lifecycle.state_dir(), "leases", "______evil")), "sanitized"


# --- Watchdog tick ----------------------------------------------------------


def _session_started(lease_age, now, pids=(4242,)):
    lifecycle.write_marker(pids)
    stamp = now - lease_age
    os.utime(os.path.join(lifecycle.state_dir(), "started-by-session"), (stamp, stamp))
    lifecycle.touch_lease("s1", stamp)


def test_tick_stops_an_idle_session_engine_and_tidies():
    _reset_state()
    now = time.time()
    _session_started(lifecycle.IDLE_SECONDS + 1, now)
    fake = FakeDocker(engine=True, backend=True, tray=True)
    _eq(_tick(fake, now=now), lifecycle.STOP, "action")
    assert fake.ran("docker", "desktop", "stop"), fake.calls
    assert not fake.ran("--force"), "a healthy engine gets a clean stop"
    assert fake.ran("wsl", "--list"), "the WSL distros are checked after the stop (dev-env#1861)"
    assert not fake.ran("wsl", "--shutdown") and not fake.ran("wsl", "--terminate"), fake.calls
    assert not lifecycle.has_marker(), "ownership cleared"
    assert "after the stop: WSL docker-desktop Stopped" in _watchdog_log(), _watchdog_log()


def test_tick_failed_stop_keeps_the_marker_and_retries():
    _reset_state()
    now = time.time()
    _session_started(lifecycle.IDLE_SECONDS + 1, now)
    fake = FakeDocker(engine=True, backend=True, stop_rc=1)
    _eq(_tick(fake, now=now), lifecycle.STOP, "action")
    assert lifecycle.has_marker(), "kept for the next tick"
    assert not fake.ran("--force"), "one failed idle stop doesn't escalate"
    assert "Docker is still running (failed idle stop 1 of 2" in _watchdog_log(), _watchdog_log()


def _idle_stop_ticks(fake, now, ticks):
    """The actions and whether each tick forced a stop."""
    results = []
    for _ in range(ticks):
        before = len(fake.calls)
        action = _tick(fake, now=now)
        results.append((action, any("--force" in call for call in fake.calls[before:])))
    return results


def test_a_failed_idle_stop_escalates_on_the_tick_the_bound_names():
    # 2027-01-01 on ANGSTROM-B: the stop failed and Docker's VM kept 4.3 GB (dev-env#1861).
    for label, failure in (("rc=1", dict(stop_rc=1)), ("no answer", dict(failing=("docker desktop stop",)))):
        _reset_state()
        now = time.time()
        _session_started(lifecycle.IDLE_SECONDS + 1, now)
        fake = FakeDocker(engine=True, backend=True, tray=True, distro=True, ubuntu=True, **failure)
        plain = [(lifecycle.STOP, False)] * lifecycle.IDLE_STOP_TRIES
        _eq(_idle_stop_ticks(fake, now, lifecycle.IDLE_STOP_TRIES), plain, f"{label}: plain stops first")
        _eq(_idle_stop_ticks(fake, now, 1), [(lifecycle.FORCE_STOP, True)], f"{label}: then forced")
        assert not fake.backend and not fake.tray, f"{label}: Docker ended"
        assert fake.ran("wsl", "--terminate", "docker-desktop"), f"{label}: its distro ended"
        assert not fake.ran("wsl", "--terminate", "Ubuntu") and not fake.ran("wsl", "--shutdown"), fake.calls
        assert not lifecycle.has_marker(), f"{label}: ownership cleared"
        _eq(lifecycle.idle_stop_failures(), 0, f"{label}: count cleared")
        log = _watchdog_log()
        assert "repair: 2 idle stops in a row left Docker running" in log, log
        assert "terminated docker-desktop rc=0" in log and "Ubuntu still running keeps WSL's VM" in log, log
        assert not lifecycle.wsl_check_pending(), f"{label}: nothing left to check"


def test_escalation_needs_readable_processes():
    # Owning the engine proves only the backend's IDs were read; the window's can time out.
    _reset_state()
    now = time.time()
    _session_started(lifecycle.IDLE_SECONDS + 1, now)
    for _ in range(lifecycle.IDLE_STOP_TRIES):
        lifecycle.record_idle_stop_failure()
    fake = FakeDocker(engine=True, backend=True, tray=True, stop_rc=1, kill_works=False,
                      failing=(f"tasklist /FI IMAGENAME eq {lifecycle.TRAY_IMAGE}",))
    _eq(_tick(fake, now=now), lifecycle.STOP, "a plain stop instead")
    assert not fake.ran("--force"), fake.calls
    assert "force stop held: Docker's processes can't be read" in _watchdog_log(), _watchdog_log()


def test_a_new_start_forgets_earlier_failed_stops():
    _reset_state()
    for _ in range(lifecycle.IDLE_STOP_TRIES):
        lifecycle.record_idle_stop_failure()
    _eq(_start(FakeDocker()), 0, "started")
    _eq(lifecycle.idle_stop_failures(), 0, "a new engine starts with no failed stops")


def test_a_stop_that_reports_failure_but_ends_docker_is_a_stop():
    # 33 of the 42 non-zero idle stops up to 2027-01-01 had in fact stopped Docker.
    _reset_state()
    now = time.time()
    _session_started(lifecycle.IDLE_SECONDS + 1, now)
    fake = FakeDocker(engine=True, backend=True, tray=True, stop_rc=1)
    fake.on = {"docker desktop stop": lambda: setattr(fake, "backend", False) or setattr(fake, "tray", False)}
    _eq(_tick(fake, now=now), lifecycle.STOP, "action")
    assert not lifecycle.has_marker(), "ownership cleared"
    _eq(lifecycle.idle_stop_failures(), 0, "not counted as a failure")
    assert "idle stop rc=1; Docker is down" in _watchdog_log(), _watchdog_log()


def test_escalation_never_runs_under_a_recent_lease():
    _reset_state()
    now = time.time()
    _session_started(lifecycle.IDLE_SECONDS - 60, now)
    for _ in range(lifecycle.IDLE_STOP_TRIES + 1):
        lifecycle.record_idle_stop_failure()
    fake = FakeDocker(engine=True, backend=True, tray=True, stop_rc=1)
    _eq(_tick(fake, now=now), lifecycle.NOTHING, "action")
    assert not fake.ran("docker", "desktop", "stop"), fake.calls


def test_escalation_is_held_while_a_container_runs():
    _reset_state()
    now = time.time()
    _session_started(lifecycle.CONTAINER_HOLD_SECONDS + 1, now)
    for _ in range(lifecycle.IDLE_STOP_TRIES):
        lifecycle.record_idle_stop_failure()
    fake = FakeDocker(engine=True, backend=True, tray=True, containers=1, stop_rc=1)
    _eq(_tick(fake, now=now), lifecycle.STOP, "a plain stop, as after the 2-hour hold before")
    assert fake.ran("docker", "desktop", "stop") and not fake.ran("--force"), fake.calls
    assert not fake.ran("taskkill"), fake.calls
    assert "force stop held: 1 containers running" in _watchdog_log(), _watchdog_log()


def test_a_docker_distro_left_running_after_a_stop_is_ended_or_checked_again():
    _reset_state()
    now = time.time()
    _session_started(lifecycle.IDLE_SECONDS + 1, now)
    fake = FakeDocker(engine=True, backend=True, tray=True, distro=True, terminate_works=False)
    _eq(_tick(fake, now=now), lifecycle.STOP, "action")
    assert fake.ran("wsl", "--terminate", "docker-desktop"), fake.calls
    assert "docker-desktop Running" in _watchdog_log() and "the next tidy tick checks again" in _watchdog_log()
    assert lifecycle.wsl_check_pending(), "the next tidy checks again"
    fake.terminate_works = True
    fake.calls = []
    _eq(_tick(fake, now=now + 300), lifecycle.TIDY, "everything else is down")
    assert fake.ran("wsl", "--terminate", "docker-desktop"), "retried"
    assert not lifecycle.wsl_check_pending(), "settled"
    fake.calls = []
    _tick(fake, now=now + 600)
    assert not fake.ran("wsl"), "a tidy with nothing pending reads no WSL state"


def test_the_wsl_check_never_ends_a_distro_while_docker_runs_or_is_unreadable():
    _reset_state()
    fake = FakeDocker(backend=True, distro=True)
    assert watchdog.settle_wsl(fake), "a Docker running again owns its distro"
    assert not fake.ran("wsl", "--terminate"), fake.calls
    fake = FakeDocker(distro=True, failing=("tasklist",))
    assert not watchdog.settle_wsl(fake)
    assert not fake.ran("wsl", "--terminate"), fake.calls
    assert lifecycle.wsl_check_pending(), "checked again later"


def test_an_idle_engine_left_up_says_why():
    # On 2027-01-01 six hours of ticks left an idle engine up and wrote nothing.
    _reset_state()
    now = time.time()
    _eq(_tick(FakeDocker(engine=True, backend=True, tray=True), now=now), lifecycle.NOTHING, "user's")
    assert "left alone: the engine is up and no session has run docker, and no session started it" \
        in _watchdog_log(), _watchdog_log()
    _reset_state()
    _session_started(lifecycle.IDLE_SECONDS + 1, now)
    fake = FakeDocker(engine=True, backend=True, failing=("tasklist",))
    _eq(_tick(fake, now=now), lifecycle.NOTHING, "ownership unknown")
    assert "process IDs can't be read, so whether a session started it is unknown" in _watchdog_log(), \
        _watchdog_log()
    _reset_state()
    lifecycle.touch_lease("s1", now - 60)
    _tick(FakeDocker(engine=True, backend=True, tray=True), now=now)
    assert not os.path.exists(os.path.join(lifecycle.state_dir(), "watchdog.log")), "in use: nothing to say"


def test_tick_never_stops_a_user_started_engine():
    _reset_state()
    fake = FakeDocker(engine=True, backend=True)
    _eq(_tick(fake, now=time.time()), lifecycle.NOTHING, "action")
    assert not fake.ran("docker", "desktop", "stop"), fake.calls


def test_a_marker_from_an_earlier_engine_is_not_honoured():
    # The user quit a session's Docker and started it again by hand before a tick.
    _reset_state()
    now = time.time()
    _session_started(lifecycle.IDLE_SECONDS + 1, now, pids=(111,))
    fake = FakeDocker(engine=True, backend=True, backend_pid=4242)
    _eq(_tick(fake, now=now), lifecycle.NOTHING, "action")
    assert not fake.ran("docker", "desktop", "stop"), fake.calls
    assert not lifecycle.has_marker(), "the stale marker is dropped"


def test_an_unbound_marker_binds_to_the_first_engine_it_sees():
    _reset_state()
    now = time.time()
    _session_started(60, now, pids=())
    _tick(FakeDocker(engine=True, backend=True, backend_pid=4242), now=now)
    _eq(lifecycle.marker_pids(), [4242], "bound")
    age = lifecycle.newest_lease_age(now)
    assert age >= 59, f"binding mustn't reset the marker's time: {age}"


def test_unreadable_backend_ids_stop_nothing():
    _reset_state()
    now = time.time()
    _session_started(lifecycle.IDLE_SECONDS + 1, now)
    fake = FakeDocker(engine=True, backend=True, failing=("tasklist",))
    _eq(_tick(fake, now=now), lifecycle.NOTHING, "action")
    assert not fake.ran("docker", "desktop", "stop"), fake.calls
    assert lifecycle.has_marker(), "kept: the next tick can read them"


def test_tick_holds_for_a_running_container():
    _reset_state()
    now = time.time()
    _session_started(lifecycle.IDLE_SECONDS + 1, now)
    fake = FakeDocker(engine=True, backend=True, containers=1)
    _eq(_tick(fake, now=now), lifecycle.HOLD, "action")
    assert not fake.ran("docker", "desktop", "stop"), fake.calls
    _session_started(lifecycle.CONTAINER_HOLD_SECONDS + 1, now)
    fake = FakeDocker(engine=True, backend=True, containers=1)
    _eq(_tick(fake, now=now), lifecycle.STOP, "after 2 hours")


def test_a_docker_command_during_the_checks_cancels_the_stop():
    _reset_state()
    now = time.time()
    _session_started(lifecycle.IDLE_SECONDS + 1, now)
    fake = FakeDocker(engine=True, backend=True, on={"docker ps": lambda: lifecycle.touch_lease("s2")})
    _eq(_tick(fake, now=now), lifecycle.NOTHING, "action")
    assert not fake.ran("docker", "desktop", "stop"), fake.calls


def test_a_lease_written_during_the_stop_survives_it():
    _reset_state()
    now = time.time()
    _session_started(lifecycle.IDLE_SECONDS + 1, now)
    fake = FakeDocker(engine=True, backend=True,
                      on={"docker desktop stop": lambda: lifecycle.touch_lease("s2", time.time() + 1)})
    _eq(_tick(fake, now=now), lifecycle.STOP, "action")
    assert _lease_exists("s2") and not _lease_exists("s1"), "only the leases it decided on go"


@_with_process_created
def test_tick_times_a_wedge_across_ticks_then_force_stops():
    _reset_state()
    now = time.time()
    _backend_started(1, now)
    fake = FakeDocker(tray=True)
    _eq(_tick(fake, now=now), lifecycle.WAIT, "first sighting")
    _eq(_tick(fake, now=now + 300), lifecycle.WAIT, "five minutes on")
    assert not fake.ran("docker", "desktop", "stop"), "not yet"
    _eq(_tick(fake, now=now + lifecycle.WEDGE_SECONDS), lifecycle.FORCE_STOP, "wedge limit on")
    assert fake.ran("docker", "desktop", "stop", "--force"), fake.calls
    _assert_repair_line("Docker Desktop has run with no backend for 20 minutes")


@_with_process_created
def test_a_relaunched_window_does_not_inherit_the_clock():
    _reset_state()
    now = time.time()
    _backend_started(1, now)
    _tick(FakeDocker(tray=True), now=now)
    lifecycle.process_created = lambda _pid: now + 15 * 60
    _eq(_ticks(FakeDocker(tray=True), now, (21,)), [lifecycle.WAIT], "the new window is 6 minutes old")


def test_tick_recovery_resets_the_wedge_clock():
    _reset_state()
    now = time.time()
    _tick(FakeDocker(tray=True), now=now)
    _tick(FakeDocker(engine=True, backend=True), now=now + 60)
    _eq(_tick(FakeDocker(tray=True), now=now + lifecycle.WEDGE_SECONDS),
        lifecycle.WAIT, "a new sighting starts a new clock")


def test_tidy_drops_the_marker_and_keeps_a_fresh_lease():
    _reset_state()
    now = time.time()
    lifecycle.write_marker()
    lifecycle.touch_lease("s1", now - 5)  # A hook whose start task hasn't run yet.
    lifecycle.touch_lease("old", now - lifecycle.IDLE_SECONDS - 5)
    _eq(_tick(FakeDocker(), now=now), lifecycle.TIDY, "action")
    assert not lifecycle.has_marker(), "no start is under way: starts hold the lock"
    assert _lease_exists("s1") and not _lease_exists("old"), "fresh lease kept, old one gone"


def test_tick_destroys_nothing_when_its_checks_time_out():
    # 2026-11-11 00:45: under memory pressure every check timed out, so a running,
    # session-started Docker read as stopped. The tick cleared its marker, so it was
    # never stopped, and deleted the live backend's sockets.
    _reset_state()
    now = time.time()
    _session_started(13 * 60, now)
    original = lifecycle.clean_stale_sockets

    def fail(*_args, **_kwargs):
        raise AssertionError("cleaned sockets on checks that timed out")

    lifecycle.clean_stale_sockets = fail
    try:
        fake = FakeDocker(engine=True, backend=True, tray=True,
                          failing=("docker version", "tasklist", "docker ps"))
        action = _tick(fake, now=now)
    finally:
        lifecycle.clean_stale_sockets = original
    _eq(action, lifecycle.UNKNOWN, "action")
    assert lifecycle.has_marker(), "the session's ownership was cleared"


def test_checks_that_keep_timing_out_never_force_stop():
    # The same pressure lasting past the wedge limit must not read as a wedge.
    _reset_state()
    now = time.time()
    fake = FakeDocker(engine=True, backend=True, tray=True, containers=1,
                      failing=("docker version", "tasklist"))
    for minute in range(0, lifecycle.WEDGE_SECONDS // 60 + 15, 5):
        _eq(_tick(fake, now=now + minute * 60), lifecycle.UNKNOWN, f"minute {minute}")
    assert not fake.ran("docker", "desktop", "stop"), fake.calls
    assert not os.path.exists(os.path.join(lifecycle.state_dir(), "unhealthy-since")), "clock started"


def _backend_started(minutes_ago, now, engine_seen_minutes_ago=None):
    """Make the fake backend's process creation time `minutes_ago`, and record the
    last engine answer `engine_seen_minutes_ago` (None: never)."""
    lifecycle.process_created = lambda _pid: now - minutes_ago * 60
    if engine_seen_minutes_ago is not None:
        lifecycle.mark_engine_seen()
        stamp = now - engine_seen_minutes_ago * 60
        os.utime(os.path.join(lifecycle.state_dir(), "engine-seen"), (stamp, stamp))


@_with_process_created
def test_a_start_that_never_produced_an_engine_is_force_stopped():
    # 2026-12-09 10:27: the start returned rc=1, the backend waited 14 hours for the VM's
    # init control API, and every engine check timed out, so the tick skipped 166 times.
    _reset_state()
    now = time.time()
    _backend_started(lifecycle.WEDGE_SECONDS // 60 + 1, now, engine_seen_minutes_ago=3 * 60)
    fake = FakeDocker(backend=True, tray=True, failing=("docker version",))
    _eq(_tick(fake, now=now), lifecycle.FORCE_STOP, "action")
    assert fake.ran("docker", "desktop", "stop", "--force"), fake.calls


@_with_process_created
def test_a_start_with_no_engine_inside_the_wedge_limit_is_left_alone():
    # 2026-11-11: the first start after SVM was enabled ran 7.4 minutes with no engine.
    _reset_state()
    now = time.time()
    _backend_started(8, now)
    fake = FakeDocker(backend=True, tray=True, failing=("docker version",))
    _eq(_tick(fake, now=now), lifecycle.UNKNOWN, "action")
    assert not fake.ran("docker", "desktop", "stop"), fake.calls


@_with_process_created
def test_one_timeout_never_stops_an_engine_that_answered_before():
    # However old the last answer is: the machine may have slept, or no tick ran. The
    # clock starts at the first unanswered check, not at the last answer.
    _reset_state()
    now = time.time()
    _backend_started(3 * 60, now, engine_seen_minutes_ago=60)
    fake = FakeDocker(backend=True, tray=True, containers=1, failing=("docker version",))
    _eq(_tick(fake, now=now), lifecycle.UNKNOWN, "action")
    assert not fake.ran("docker", "desktop", "stop"), fake.calls


def _ticks(fake, now, minutes):
    return [_tick(fake, now=now + minute * 60)
            for minute in minutes]


@_with_process_created
def test_timeouts_after_an_answer_count_toward_the_wedge_limit():
    # 2026-12-14: an engine that had worked for hours stopped answering, and the tick
    # skipped for over four hours because it had answered once since its start.
    _reset_state()
    _fake_docker_logs()
    now = time.time()
    _backend_started(5 * 60, now, engine_seen_minutes_ago=5)
    fake = FakeDocker(backend=True, tray=True, containers=1, failing=("docker version",))
    _eq(_ticks(fake, now, (0, 5, 19)), [lifecycle.UNKNOWN] * 3, "inside the limit")
    assert not fake.ran("docker", "desktop", "stop"), fake.calls
    _eq(_ticks(fake, now, (21,)), [lifecycle.FORCE_STOP], "past the limit")
    _assert_evidence_before_stop(fake)
    _assert_repair_line("engine check timed out, no answer for 21 minutes")


def _assert_repair_line(cause):
    line = next((ln for ln in _watchdog_log().splitlines() if " repair: " in ln), "")
    assert re.search(re.escape(f" repair: {cause}; free memory ") + r"\d+ MB of \d+ MB, free disk \d+\.\d GB$",
                     line), f"repair line: {line!r}"


@_with_process_created
def test_failures_and_timeouts_share_one_clock():
    # On 2026-12-14 `docker version` returned HTTP 500 on some checks and hung on others.
    _reset_state()
    now = time.time()
    _backend_started(5 * 60, now, engine_seen_minutes_ago=5)
    hung = FakeDocker(backend=True, tray=True, failing=("docker version",))
    _eq(_ticks(hung, now, (0,)), [lifecycle.UNKNOWN], "timed out first")
    failing = FakeDocker(backend=True, tray=True)
    _eq(_ticks(failing, now, (10, 21)), [lifecycle.WAIT, lifecycle.FORCE_STOP], "then failed")
    _assert_repair_line("engine check failed, no answer for 21 minutes")


@_with_process_created
def test_an_answer_to_a_session_restarts_the_clock():
    # The hook saw the engine answer between two ticks, so the silence isn't unbroken.
    _reset_state()
    now = time.time()
    _backend_started(5 * 60, now, engine_seen_minutes_ago=5)
    fake = FakeDocker(backend=True, tray=True, failing=("docker version",))
    _ticks(fake, now, (0,))
    stamp = now + 10 * 60
    os.utime(os.path.join(lifecycle.state_dir(), "engine-seen"), (stamp, stamp))
    _eq(_ticks(fake, now, (15, 30)), [lifecycle.UNKNOWN] * 2, "15 minutes since the new first timeout")
    _eq(_ticks(fake, now, (36,)), [lifecycle.FORCE_STOP], "21 minutes")


@_with_process_created
def test_a_backend_restarted_during_the_silence_gets_its_own_limit():
    _reset_state()
    now = time.time()
    _backend_started(5 * 60, now, engine_seen_minutes_ago=5)
    fake = FakeDocker(backend=True, tray=True, failing=("docker version",))
    _ticks(fake, now, (0,))
    lifecycle.process_created = lambda _pid: now + 15 * 60
    _eq(_ticks(fake, now, (25,)), [lifecycle.UNKNOWN], "the new backend is 10 minutes old")


@_with_process_created
def test_a_start_does_not_inherit_the_clock_of_the_tray_before_it():
    # 2026-12-14 23:01: a tray had run alone since 22:37, a backend started at 22:51, and
    # the tick stopped it 9 minutes into its start.
    _reset_state()
    now = time.time()
    _eq(_tick(FakeDocker(tray=True), now=now), lifecycle.WAIT, "tray alone")
    lifecycle.process_created = lambda _pid: now + 14 * 60
    fake = FakeDocker(backend=True, tray=True)
    _eq(_ticks(fake, now, (23, 33)), [lifecycle.WAIT] * 2, "the backend is 9, then 19 minutes old")
    assert not fake.ran("docker", "desktop", "stop"), fake.calls
    _eq(_ticks(fake, now, (35,)), [lifecycle.FORCE_STOP], "21 minutes old")


@_with_process_created
def test_a_slow_engine_that_answers_the_last_check_is_not_stopped():
    _reset_state()
    now = time.time()
    _backend_started(5 * 60, now, engine_seen_minutes_ago=5)
    fake = FakeDocker(engine=True, backend=True, tray=True, containers=1, answers_within=30)
    _eq(_ticks(fake, now, (0, 21)), [lifecycle.UNKNOWN, lifecycle.NOTHING], "actions")
    assert "answered a slower check" in _watchdog_log(), _watchdog_log()
    # That answer restarts the clock. It was stamped with the real time, not minute 21.
    stamp = now + 21 * 60
    os.utime(os.path.join(lifecycle.state_dir(), "engine-seen"), (stamp, stamp))
    fake.failing = ("docker version",)
    _eq(_ticks(fake, now, (25, 40)), [lifecycle.UNKNOWN] * 2, "silent again, but not for long enough")
    assert not fake.ran("docker", "desktop", "stop"), fake.calls


@_with_process_created
def test_the_last_look_s_answer_is_recorded():
    _reset_state()
    now = time.time()
    _backend_started(5 * 60, now, engine_seen_minutes_ago=60)
    _write_unhealthy_since(lifecycle.WEDGE_SECONDS + 60)
    _tick(FakeDocker(engine=True, backend=True, tray=True, answers_within=30), now=now)
    _eq(lifecycle.unhealthy_age(time.time()), 0, "the clock")


@_with_process_created
def test_one_failed_check_gets_a_longer_look():
    # A failed check can come back at once, so the last look has to ask again.
    _reset_state()
    now = time.time()
    _backend_started(5 * 60, now, engine_seen_minutes_ago=60)
    _write_unhealthy_since(lifecycle.WEDGE_SECONDS + 60)
    fake = FakeDocker(backend=True, tray=True, up_after_polls=6)
    fake.charge = 1
    _eq(_tick(fake, now=now), lifecycle.NOTHING, "action")
    assert not fake.ran("docker", "desktop", "stop"), fake.calls


@_with_process_created
def test_time_asleep_does_not_count_as_silence():
    # One missed check, then 8 hours of sleep: nobody asked the engine in between.
    _reset_state()
    now = time.time()
    _backend_started(5 * 60, now, engine_seen_minutes_ago=5)
    for failing, seen in ((("docker version",), 5), ((), 5), (("docker version",), None), ((), None)):
        fake = FakeDocker(backend=True, tray=True, failing=failing)
        _reset_state()
        # One that never answered is 5 minutes into its start.
        _backend_started(5 * 60 if seen else 5, now, engine_seen_minutes_ago=seen)
        _ticks(fake, now, (0,))
        _eq(_ticks(fake, now, (8 * 60,)), [lifecycle.UNKNOWN], "the first check after it")
        _ticks(fake, now, (8 * 60 + 5, 8 * 60 + 19))
        assert not fake.ran("docker", "desktop", "stop"), "a new 20 minutes"
        _eq(_ticks(fake, now, (8 * 60 + 26,)), [lifecycle.FORCE_STOP], "still silent 21 minutes later")


@_with_process_created
def test_a_start_after_a_sleep_stops_nothing():
    _reset_state()
    now = time.time()
    _backend_started(10 * 60, now, engine_seen_minutes_ago=8 * 60 + 5)
    _write_unhealthy_since(8 * 60 * 60)
    lifecycle.lapsed(now - 8 * 60 * 60, record=True)
    fake = FakeDocker(backend=True, tray=True)
    _eq(_start(fake), 0, "rc")
    assert not fake.ran("docker", "desktop"), fake.calls


@_with_process_created
def test_docker_coming_back_during_the_repair_is_not_stopped():
    # Restarting a hung Docker is what a person does, and a repair takes minutes.
    def answers(_fake):
        lifecycle.mark_engine_seen()  # A session's hook got an answer.

    def new_backend(fake):
        fake.backend_pid = 99

    def new_window(fake):  # Its backend isn't up yet.
        fake.backend, fake.tray_pid = False, 77

    def unreadable(fake):
        fake.failing = ("docker version", "tasklist")

    def restarting(fake):  # From the same window.
        fake.backend = False

    for comes_back in (answers, new_backend, new_window, unreadable, restarting):
        for moment in ("last look", "evidence"):
            _reset_state()
            now = time.time()
            _backend_started(5 * 60, now, engine_seen_minutes_ago=60)
            _write_unhealthy_since(lifecycle.WEDGE_SECONDS + 60)
            fake = FakeDocker(backend=True, tray=True, failing=("docker version",))
            checks = []

            def during_the_look():
                checks.append(1)
                if len(checks) == 2:
                    comes_back(fake)

            fake.on = ({"docker version": during_the_look} if moment == "last look"
                       else {"wsl --list": lambda: comes_back(fake)})
            label = f"{comes_back.__name__} during the {moment}"
            _eq(_tick(fake, now=now), lifecycle.NOTHING, label)
            assert not fake.ran("docker", "desktop", "stop"), label
            assert "left alone: " in _watchdog_log(), _watchdog_log()


def test_a_stop_decided_on_unreadable_processes_does_not_go_ahead():
    _reset_state()
    fake = FakeDocker(backend=True, tray=True, failing=("tasklist",))
    before = lifecycle.docker_state(fake)
    fake.failing = ()
    _eq(watchdog.force_stop("test", before, fake, fake.clock, fake.sleep), watchdog.SPARED, "outcome")


def test_a_stop_that_reports_success_but_stops_nothing_falls_back_to_the_kill():
    _reset_state()
    fake = FakeDocker(backend=True, tray=True, stop_works=False)
    _eq(watchdog.force_stop("test", lifecycle.docker_state(fake), fake, fake.clock, fake.sleep),
        watchdog.STOPPED, "outcome")
    assert fake.ran("taskkill"), fake.calls


@_with_process_created
def test_a_start_just_after_a_sleep_s_first_tick_stops_nothing():
    _reset_state()
    now = time.time()
    _backend_started(8 * 60 + 5, now)
    lifecycle.lapsed(now - 8 * 60 * 60, record=True)
    fake = FakeDocker(backend=True, tray=True)
    _eq(_tick(fake, now=now), lifecycle.UNKNOWN, "the tick")
    _eq(_start(fake), 0, "rc")
    assert not fake.ran("docker", "desktop"), fake.calls


def test_a_docker_opened_while_the_stop_ran_is_not_killed():
    for stop_rc in (0, lifecycle.RUN_FAILED):
        _reset_state()
        fake = FakeDocker(backend=True, tray=True, stop_rc=stop_rc, stop_works=False)
        before = lifecycle.docker_state(fake)

        def reopened():
            fake.backend_pid, fake.tray_pid = 99, 77

        fake.on = {"docker desktop stop": reopened}
        _eq(watchdog.force_stop("test", before, fake, fake.clock, fake.sleep), watchdog.SPARED, f"rc={stop_rc}")
        assert fake.backend, "the new Docker was ended"


def test_a_lone_window_opened_again_during_the_repair_is_not_stopped():
    for moment in ("wsl --list", "docker desktop stop"):
        _reset_state()
        fake = FakeDocker(tray=True, stop_works=False)
        before = lifecycle.docker_state(fake)
        fake.on = {moment: lambda: setattr(fake, "tray_pid", 77)}
        _eq(watchdog.force_stop("test", before, fake, fake.clock, fake.sleep), watchdog.SPARED, moment)
        assert "opened again meanwhile" in _watchdog_log(), _watchdog_log()


@_with_process_created
def test_a_window_whose_backend_is_restarting_gets_its_own_limit():
    for failing in ((), ("docker version",)):
        _reset_state()
        now = time.time()
        _backend_started(5 * 60, now, engine_seen_minutes_ago=5)
        fake = FakeDocker(backend=True, tray=True, failing=failing)
        _ticks(fake, now, (0, 19))
        fake.backend = False
        _ticks(fake, now, (21, 40))
        assert not fake.ran("docker", "desktop", "stop"), "alone for 19 minutes"
        _eq(_ticks(fake, now, (42,)), [lifecycle.FORCE_STOP], "alone for 21 minutes")
        _assert_repair_line("Docker Desktop has run with no backend for 21 minutes")


@_with_process_created
def test_start_gives_a_window_a_minute_from_when_its_backend_went():
    _reset_state()
    _backend_started(5 * 60, time.time(), engine_seen_minutes_ago=5)
    fake = FakeDocker(backend=True, tray=True)
    fake.charge = 0
    real_sleep = fake.sleep

    def sleep(seconds):
        real_sleep(seconds)
        fake.backend = not 55 < fake.elapsed < 90  # Away for 35 seconds.

    _eq(watchdog.start(runner=fake, clock=fake.clock, sleep=sleep), 0, "rc")
    assert not fake.ran("docker", "desktop"), fake.calls


@_with_process_created
def test_a_new_backend_s_own_stall_gets_its_own_evidence():
    _reset_state()
    _fake_docker_logs()
    now = time.time()
    _backend_started(5 * 60, now, engine_seen_minutes_ago=60)
    _write_unhealthy_since(lifecycle.WEDGE_SECONDS + 60)
    fake = FakeDocker(backend=True, tray=True, failing=("docker version",))

    def replaced():
        fake.backend_pid = 99
        lifecycle.process_created = lambda _pid: now

    fake.on = {"wsl --list": replaced}
    _eq(_ticks(fake, now, (0, 5, 26)), [lifecycle.NOTHING, lifecycle.UNKNOWN, lifecycle.FORCE_STOP], "actions")
    assert "evidence already saved" not in _watchdog_log(), _watchdog_log()


@_with_process_created
def test_a_clock_moved_back_before_the_backend_s_start_still_counts():
    for seen in (None, 5):
        _reset_state()
        now = time.time()
        _backend_started(-3 * 60, now, engine_seen_minutes_ago=seen and -3 * 60)
        fake = FakeDocker(backend=True, tray=True, failing=("docker version",))
        _eq(_ticks(fake, now, (0, 21)), [lifecycle.UNKNOWN, lifecycle.FORCE_STOP], "actions")


def test_the_kill_leaves_out_processes_that_have_ended():
    # Windows may have given their IDs to something else.
    for failing in ((), ("tasklist",)):
        _reset_state()
        fake = FakeDocker(backend=True, tray=True, stop_rc=1)
        before = lifecycle.docker_state(fake)
        original = lifecycle.process_created

        def backend_gone():
            fake.backend, fake.failing = False, failing
            # Read again, its ID belongs to a process that started after the stop.
            lifecycle.process_created = lambda pid: time.time() + (5 if pid == 4242 else -60)

        fake.on = {"docker desktop stop": backend_gone}
        try:
            watchdog.force_stop("test", before, fake, fake.clock, fake.sleep)
        finally:
            lifecycle.process_created = original
        _eq([call for call in fake.calls if "/T" in call], [["taskkill", "/F", "/T", "/PID", "5151"]], f"{failing}")


@_with_process_created
def test_an_unreadable_backend_does_not_restart_the_window_s_clock():
    _reset_state()
    now = time.time()
    _backend_started(5 * 60, now)
    fake = FakeDocker(tray=True)
    unreadable = FakeDocker(tray=True, failing=(f"tasklist /FI IMAGENAME eq {lifecycle.BACKEND_IMAGE}",))
    _ticks(fake, now, (0, 5))
    _ticks(unreadable, now, (10,))
    _eq(_ticks(fake, now, (15, 21)), [lifecycle.WAIT, lifecycle.FORCE_STOP], "actions")


@_with_process_created
def test_a_called_off_stop_gives_a_silent_backend_a_new_limit():
    _reset_state()
    now = time.time()
    _backend_started(25, now)  # It never answered.
    fake = FakeDocker(backend=True, tray=True, failing=("docker version",))
    fake.on = {"wsl --list": lambda: setattr(fake, "tray_pid", 77)}
    _eq(_ticks(fake, now, (0, 5, 19)), [lifecycle.NOTHING] + [lifecycle.UNKNOWN] * 2, "actions")


@_with_process_created
def test_a_window_opened_before_a_sleep_is_still_launching():
    for ticked in (False, True):
        _reset_state()
        _backend_started(8 * 60 + 2, time.time())
        lifecycle.lapsed(time.time() - 8 * 60 * 60, record=True)
        fake = FakeDocker(tray=True)
        if ticked:
            _tick(fake)
        _eq(_start(fake), 0, "rc")
        assert not fake.ran("docker", "desktop"), fake.calls


def test_a_window_that_survives_the_stop_is_a_failed_stop():
    _reset_state()
    _write_unhealthy_since(lifecycle.WEDGE_SECONDS + 5)
    fake = FakeDocker(tray=True, stop_rc=1, kill_works=False)
    _eq(watchdog.force_stop("test", lifecycle.docker_state(fake), fake, fake.clock, fake.sleep),
        watchdog.FAILED, "outcome")
    assert "still running after the stop and taskkill (rc=" in _watchdog_log(), _watchdog_log()
    assert lifecycle.unhealthy_age(time.time()) >= lifecycle.WEDGE_SECONDS, "the next tick retries at once"


@_with_process_created
def test_a_repair_tried_again_keeps_the_first_evidence():
    _reset_state()
    _fake_docker_logs()
    now = time.time()
    _backend_started(5 * 60, now, engine_seen_minutes_ago=60)
    _write_unhealthy_since(lifecycle.WEDGE_SECONDS + 60)
    fake = FakeDocker(backend=True, tray=True, failing=("docker version",), stop_rc=1, kill_works=False)
    _ticks(fake, now, (0, 5, 10))
    _eq(_watchdog_log().count("evidence saved to"), 1, "captures")
    _eq(_watchdog_log().count("evidence already saved for this stall"), 2, "repeats")


@_with_process_created
def test_the_skip_line_says_whether_the_silence_counts():
    _reset_state()
    now = time.time()
    _backend_started(12, now)
    hung = FakeDocker(backend=True, tray=True, failing=("docker version",))
    _tick(hung, now=now)
    lifecycle.process_created = lambda _pid: None
    _tick(hung, now=now)
    _tick(FakeDocker(backend=True, tray=True), now=now)
    _tick(FakeDocker(failing=("docker version",)), now=now)
    text = _watchdog_log()
    for needle in ("didn't answer; silent for 12 of the 20 minutes before a repair",
                   "didn't answer; Docker's processes can't be read, so the silence can't be counted",
                   "check failed; Docker's processes can't be read", "didn't answer; Docker isn't running"):
        assert needle in text, f"watchdog.log lacks {needle!r}:\n{text}"


@_with_process_created
def test_a_backend_newer_than_a_stamp_from_the_future_gets_its_own_limit():
    _reset_state()
    now = time.time()
    _backend_started(6, now, engine_seen_minutes_ago=-60)
    _write_unhealthy_since(lifecycle.WEDGE_SECONDS + 60)
    fake = FakeDocker(backend=True, tray=True, failing=("docker version",))
    _eq(_tick(fake, now=now), lifecycle.UNKNOWN, "6 minutes old")


def test_a_timed_out_command_does_not_wait_for_its_children():
    # `docker desktop stop` runs a plugin that can outlive it with the output open: the
    # 90-second stop took 142 and 177 seconds on 2026-12-14.
    pid_file = os.path.join(_TMP, "timed_out_child.pid")
    child = f"import os, time; open({pid_file!r}, 'w').write(str(os.getpid())); time.sleep(12)"
    parent = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {child!r}]).wait()"
    began = time.monotonic()
    _eq(lifecycle.run([sys.executable, "-c", parent], timeout=2), (lifecycle.RUN_FAILED, ""), "result")
    assert time.monotonic() - began < 9, f"took {time.monotonic() - began:.1f}s"
    # The child still holds run()'s output file open, which keeps it in TEMP: stop it (dev-env#1781).
    pid, deadline = "", time.monotonic() + 10
    while not pid and time.monotonic() < deadline:
        if os.path.exists(pid_file):
            with open(pid_file, encoding="utf-8") as f:
                pid = f.read()
        time.sleep(0.1)
    assert pid, "the timed-out command's child never wrote its PID, so it can't be stopped"
    os.kill(int(pid), signal.SIGTERM)
    _eq(lifecycle.run([sys.executable, "-c", "print('a'); print('b')"])[1], "a\nb\n", "output still read")


@_with_process_created
def test_timeouts_then_failures_on_a_silent_backend_share_its_age():
    # It never answered, so it is timed from its start however its checks go.
    _reset_state()
    now = time.time()
    _backend_started(0, now)
    _ticks(FakeDocker(backend=True, tray=True, failing=("docker version",)), now, (5, 19))
    assert lifecycle.unhealthy_age(now + 19 * 60) > hook.START_BUDGET_SECONDS, "a session's hook waits less"
    _eq(_ticks(FakeDocker(backend=True, tray=True), now, (21,)), [lifecycle.FORCE_STOP], "21 minutes old")


@_with_process_created
def test_an_answer_stamped_in_the_future_does_not_hold_the_clock():
    # The clock moved back 3 hours after the last answer.
    _reset_state()
    now = time.time()
    _backend_started(5 * 60, now, engine_seen_minutes_ago=-3 * 60)
    fake = FakeDocker(backend=True, tray=True, failing=("docker version",))
    _eq(_ticks(fake, now, (0, 21)), [lifecycle.UNKNOWN, lifecycle.FORCE_STOP], "actions")


def test_a_force_stop_that_fails_ends_docker_s_processes():
    # 2026-12-12: both force stops timed out, so the repair changed nothing.
    _reset_state()
    lifecycle.write_marker([4242])
    stamp = time.time() - 60
    os.utime(os.path.join(lifecycle.state_dir(), "started-by-session"), (stamp, stamp))
    fake = FakeDocker(backend=True, tray=True, stop_rc=lifecycle.RUN_FAILED)
    _eq(watchdog.force_stop("test", lifecycle.docker_state(fake), fake, fake.clock, fake.sleep), watchdog.STOPPED, "outcome")
    _eq([call for call in fake.calls if call[0] == "taskkill"],
        [["taskkill", "/F", "/IM", "docker-desktop.exe"], ["taskkill", "/F", "/T", "/PID", "4242", "/PID", "5151"]],
        "the hung stop command, then the processes the decision was made on")
    assert not lifecycle.has_marker(), "ownership cleared"
    assert "nothing of Docker is running" in _watchdog_log(), _watchdog_log()


def test_a_clean_force_stop_kills_nothing():
    _reset_state()
    fake = FakeDocker(backend=True, tray=True)
    _eq(watchdog.force_stop("test", lifecycle.docker_state(fake), fake, fake.clock, fake.sleep), watchdog.STOPPED, "outcome")
    assert not fake.ran("taskkill"), fake.calls


def test_a_backend_that_survives_the_kill_keeps_its_state():
    _reset_state()
    lifecycle.write_marker([4242])
    _write_unhealthy_since(lifecycle.WEDGE_SECONDS + 5)
    fake = FakeDocker(backend=True, tray=True, stop_rc=1, kill_works=False)
    _eq(watchdog.force_stop("test", lifecycle.docker_state(fake), fake, fake.clock, fake.sleep), watchdog.FAILED, "outcome")
    assert lifecycle.has_marker(), "kept for the next tick"
    assert lifecycle.unhealthy_age(time.time()) >= lifecycle.WEDGE_SECONDS, "the next tick retries at once"


@_with_process_created
def test_an_unreadable_backend_start_time_stops_nothing():
    _reset_state()
    now = time.time()
    lifecycle.process_created = lambda _pid: None
    fake = FakeDocker(backend=True, tray=True, failing=("docker version",))
    _eq(_tick(fake, now=now), lifecycle.UNKNOWN, "action")
    assert not fake.ran("docker", "desktop", "stop"), fake.calls


# --- Evidence saved before a force stop (dev-env#1542) -----------------------


def _fake_docker_logs():
    """Docker's current host and VM logs, plus a rotated one that isn't copied."""
    root = os.path.join(os.environ["LOCALAPPDATA"], "Docker", "log")
    _rmtree(root, ignore_errors=True)
    for sub, name, text in (("host", "com.docker.backend.exe.log", "still waiting for init control API\n"),
                            ("host", "com.docker.backend.exe.log.20261209-102700.000", "rotated\n"),
                            ("vm", "init.log", "vm init\n")):
        os.makedirs(os.path.join(root, sub), exist_ok=True)
        with open(os.path.join(root, sub, name), "w", encoding="utf-8") as handle:
            handle.write(text)
    return root


def _captures():
    root = os.path.join(lifecycle.state_dir(), "captures")
    return sorted(os.listdir(root)) if os.path.isdir(root) else []


def _watchdog_log():
    with open(os.path.join(lifecycle.state_dir(), "watchdog.log"), encoding="utf-8") as handle:
        return handle.read()


def _assert_evidence_before_stop(fake):
    folders = _captures()
    _eq(len(folders), 1, "one capture folder")
    folder = os.path.join(lifecycle.state_dir(), "captures", folders[0])
    _eq(sorted(os.listdir(folder)), ["com.docker.backend.exe.log", "init.log", "state.txt"], "captured files")
    with open(os.path.join(folder, "com.docker.backend.exe.log"), encoding="utf-8") as handle:
        _eq(handle.read(), "still waiting for init control API\n", "host log copied")
    with open(os.path.join(folder, "state.txt"), encoding="utf-8") as handle:
        state = handle.read()
    for needle in ("free memory: ", " MB of ", "vmmemWSL working set: 1,699,172 K", "docker-desktop    Running"):
        assert needle in state, f"state.txt lacks {needle!r}:\n{state}"
    stop = next(i for i, call in enumerate(fake.calls) if "--force" in call)
    wsl = next(i for i, call in enumerate(fake.calls) if call[0] == "wsl")
    assert wsl < stop, "evidence is taken before the stop"
    assert f"evidence saved to {folder}" in _watchdog_log(), "watchdog.log names the folder"


@_with_process_created
def test_a_wedge_on_timed_out_checks_saves_docker_s_logs_before_the_force_stop():
    _reset_state()
    _fake_docker_logs()
    now = time.time()
    _backend_started(lifecycle.WEDGE_SECONDS // 60 + 1, now)
    fake = FakeDocker(backend=True, tray=True, failing=("docker version",))
    _eq(_tick(fake, now=now), lifecycle.FORCE_STOP, "action")
    _assert_evidence_before_stop(fake)


@_with_process_created
def test_a_wedge_the_decision_finds_saves_docker_s_logs_before_the_force_stop():
    _reset_state()
    _fake_docker_logs()
    _backend_started(5 * 60, time.time())
    _write_unhealthy_since(lifecycle.WEDGE_SECONDS + 5)
    fake = FakeDocker(backend=True, tray=True)
    _eq(_tick(fake), lifecycle.FORCE_STOP, "action")
    _assert_evidence_before_stop(fake)


def test_only_the_newest_captures_are_kept():
    _reset_state()
    _fake_docker_logs()
    root = os.path.join(lifecycle.state_dir(), "captures")
    older = [f"2026120{day}-120000" for day in range(1, 8)]
    for name in older + ["not-a-capture"]:
        os.makedirs(os.path.join(root, name))
    folder, problems = lifecycle.capture_evidence(FakeDocker(), now=time.mktime((2026, 12, 11, 9, 0, 0, 0, 0, -1)))
    _eq(problems, [], "problems")
    _eq(os.path.basename(folder), "20261211-090000", "folder name")
    kept = older[-(lifecycle.CAPTURE_KEEP - 1):] + ["20261211-090000", "not-a-capture"]
    _eq(_captures(), sorted(kept), "newest kept, a foreign folder untouched")


@_with_process_created
def test_a_capture_that_fails_never_stops_the_force_stop():
    _reset_state()
    _backend_started(5 * 60, time.time())
    _rmtree(os.path.join(os.environ["LOCALAPPDATA"], "Docker", "log"), ignore_errors=True)
    _write_unhealthy_since(lifecycle.WEDGE_SECONDS + 5)
    fake = FakeDocker(backend=True, tray=True, failing=("wsl", "tasklist /FI IMAGENAME eq vmmemWSL"))
    _eq(_tick(fake), lifecycle.FORCE_STOP, "action")
    assert fake.ran("docker", "desktop", "stop", "--force"), fake.calls
    text = _watchdog_log()
    for needle in ("evidence saved to", "evidence incomplete: host/com.docker.backend.exe.log",
                   "evidence incomplete: vm/init.log", "evidence incomplete: wsl --list --verbose rc=-1",
                   "evidence incomplete: tasklist vmmemWSL rc=-1"):
        assert needle in text, f"watchdog.log lacks {needle!r}:\n{text}"


def test_a_capture_that_raises_never_stops_the_force_stop():
    _reset_state()
    original = lifecycle.capture_evidence

    def broken(*_args, **_kwargs):
        raise RuntimeError("disk gone")

    lifecycle.capture_evidence = broken
    try:
        fake = FakeDocker(backend=True, tray=True)
        watchdog.force_stop("test", lifecycle.docker_state(fake), fake, fake.clock, fake.sleep)
    finally:
        lifecycle.capture_evidence = original
    assert fake.ran("docker", "desktop", "stop", "--force"), fake.calls
    text = _watchdog_log()
    assert "evidence not saved" in text and "RuntimeError: disk gone" in text, text


def test_the_tick_records_an_engine_answer():
    _reset_state()
    now = time.time()
    _tick(FakeDocker(engine=True, backend=True, tray=True), now=now)
    assert lifecycle.engine_seen_recently(time.time()), "the tick's answer wasn't recorded"


def test_an_answer_stamped_this_instant_counts_as_recent():
    # dev-env#1618: on Python 3.12 the stamp can read 2.4e-7 s after a later time.time().
    # Every `now` here is read from the stamp itself, so no wall-clock time matters.
    _reset_state()
    lifecycle.mark_engine_seen()
    stamp = os.path.getmtime(os.path.join(lifecycle.state_dir(), "engine-seen"))
    for now, expected, label in (
        (stamp - 2.4e-7, True, "a rounding step before the stamp"),
        (stamp, True, "the stamp's own instant"),
        (stamp + lifecycle.ENGINE_SEEN_SECONDS - 1, True, "inside the window"),
        (stamp + lifecycle.ENGINE_SEEN_SECONDS, False, "the window has passed"),
        (stamp - 5, False, "a clock moved back"),
    ):
        _eq(lifecycle.engine_seen_recently(now), expected, label)


def test_process_created_reads_this_process():
    created = _real_process_created(os.getpid())
    assert created is not None and 0 <= time.time() - created < 3600, created
    _eq(_real_process_created(0), None, "an unreadable process")


def test_tick_holds_when_docker_ps_times_out():
    _reset_state()
    now = time.time()
    _session_started(lifecycle.IDLE_SECONDS + 60, now)
    fake = FakeDocker(engine=True, backend=True, tray=True, containers=1, failing=("docker ps",))
    _eq(_tick(fake, now=now), lifecycle.HOLD, "a failed count isn't zero containers")
    assert not fake.ran("docker", "desktop", "stop"), "stopped with containers unknown"


def test_tick_skips_when_a_start_holds_the_lock():
    _reset_state()
    with lifecycle.lifecycle_lock() as held:
        assert held
        fake = FakeDocker(tray=True)
        _eq(_tick(fake, now=time.time()), "locked", "action")
        _eq(fake.calls, [], "calls")
    assert "holds the lock" in _watchdog_log(), "a skipped tick says so (dev-env#1861)"


_HOLDER = """
import os, sys, time
sys.path.insert(0, {scripts!r})
import _docker_lifecycle as lifecycle
with lifecycle.lifecycle_lock() as held:
    print("held" if held else "busy", flush=True)
    time.sleep(60)
"""


def test_a_lock_dies_with_its_process():
    # A crash, a reboot or Task Scheduler's time limit can't leave it held.
    _reset_state()
    holder = subprocess.Popen([sys.executable, "-c", _HOLDER.format(scripts=str(SCRIPTS))],
                              stdout=subprocess.PIPE, text=True)
    try:
        _eq(holder.stdout.readline().strip(), "held", "the other process took it")
        with lifecycle.lifecycle_lock() as held:
            assert not held, "two processes held the lock at once"
        holder.kill()
        holder.wait(timeout=30)
        with lifecycle.lifecycle_lock() as held:
            assert held, "a killed holder's lock wasn't released"
    finally:
        holder.kill()
        holder.stdout.close()


# --- Watchdog start and hypervisor check ------------------------------------


@_with_process_created
def test_start_force_stops_an_orphan_tray_and_marks_the_new_engine():
    _reset_state()
    _backend_started(lifecycle.ORPHAN_TRAY_SECONDS // 60 + 1, time.time())
    fake = FakeDocker(tray=True, backend_pid=777)
    _eq(_start(fake), 0, "rc")
    assert fake.ran("--force"), fake.calls
    assert fake.ran("docker", "desktop", "start"), fake.calls
    _eq(lifecycle.marker_pids(), [777], "marked as this start's engine")


@_with_process_created
def test_start_leaves_a_tray_that_is_just_launching():
    # 2026-12-14 22:42: a launch took 9.7 minutes to bring its backend up. A clock left
    # from the Docker before it says nothing about this one.
    _reset_state()
    _backend_started(9.7, time.time())
    _write_unhealthy_since(lifecycle.WEDGE_SECONDS)
    fake = FakeDocker(tray=True)
    _eq(_start(fake), 0, "rc")
    assert not fake.ran("docker", "desktop"), "a user's launch in its first seconds"
    assert not lifecycle.has_marker(), "not claimed"


@_with_process_created
def test_start_replaces_a_backend_stuck_past_the_limit():
    for failing in (("docker version",), ()):  # The check times out, or fails.
        _reset_state()
        _backend_started(5 * 60, time.time(), engine_seen_minutes_ago=60)
        _write_unhealthy_since(lifecycle.WEDGE_SECONDS + 60)
        fake = FakeDocker(backend=True, tray=True, failing=failing, stop_rc=lifecycle.RUN_FAILED)
        _eq(_start(fake), 0, "rc")
        kill = next(i for i, call in enumerate(fake.calls) if call[0] == "taskkill")
        begin = next(i for i, call in enumerate(fake.calls) if call[:3] == ["docker", "desktop", "start"])
        assert kill < begin, fake.calls
        _eq(lifecycle.marker_pids(), [4242], "the new engine is a session's")


@_with_process_created
def test_start_waits_for_a_backend_that_is_exiting():
    # 2026-12-14: the hung processes had been killed, the old backend was still going
    # away, and the start task did nothing. The tray may outlast it.
    for tray in (False, True):
        _reset_state()
        _backend_started(5 * 60, time.time(), engine_seen_minutes_ago=5)
        fake = FakeDocker(backend=True, tray=tray)
        real_sleep = fake.sleep

        def sleep(seconds):
            real_sleep(seconds)
            fake.backend = False

        _eq(watchdog.start(runner=fake, clock=fake.clock, sleep=sleep), 0, "rc")
        assert fake.ran("docker", "desktop", "start"), fake.calls
        _eq(fake.ran("docker", "desktop", "stop"), tray, "only a leftover tray is stopped")


@_with_process_created
def test_start_waits_for_docker_to_bring_its_backend_back():
    # Docker has been open for 10 hours and its backend just died.
    _reset_state()
    _backend_started(10 * 60, time.time())
    fake = FakeDocker(tray=True)
    real_sleep = fake.sleep

    def sleep(seconds):
        real_sleep(seconds)
        fake.backend = True

    _eq(watchdog.start(runner=fake, clock=fake.clock, sleep=sleep), 0, "rc")
    assert not fake.ran("docker", "desktop"), fake.calls


@_with_process_created
def test_start_leaves_a_docker_the_user_is_relaunching():
    # The old backend is going away and the new window is already open.
    _reset_state()
    _backend_started(5 * 60, time.time(), engine_seen_minutes_ago=5)
    fake = FakeDocker(backend=True)
    real_sleep = fake.sleep

    def sleep(seconds):
        real_sleep(seconds)
        fake.backend, fake.tray = False, True
        lifecycle.process_created = lambda _pid: time.time() - 2

    _eq(watchdog.start(runner=fake, clock=fake.clock, sleep=sleep), 0, "rc")
    assert not fake.ran("docker", "desktop"), fake.calls
    assert not lifecycle.has_marker(), "not claimed"


@_with_process_created
def test_a_window_slow_to_close_is_not_stopped_twice():
    _reset_state()
    _backend_started(5 * 60, time.time(), engine_seen_minutes_ago=60)
    _write_unhealthy_since(lifecycle.WEDGE_SECONDS + 60)
    fake = FakeDocker(backend=True, tray=True, failing=("docker version",), stop_rc=1, kill_works=False)
    killed_at = []
    fake.on = {"taskkill": lambda: (killed_at.append(fake.elapsed), setattr(fake, "backend", False))}
    real_sleep = fake.sleep

    def sleep(seconds):
        real_sleep(seconds)
        if killed_at and fake.elapsed > killed_at[0] + 20:
            fake.tray = False

    _eq(watchdog.start(runner=fake, clock=fake.clock, sleep=sleep), 0, "rc")
    _eq(_watchdog_log().count(" repair: "), 1, "repairs")


@_with_process_created
def test_start_leaves_an_engine_that_answers_at_last():
    _reset_state()
    _backend_started(5 * 60, time.time(), engine_seen_minutes_ago=60)
    _write_unhealthy_since(lifecycle.WEDGE_SECONDS + 60)
    fake = FakeDocker(engine=True, backend=True, tray=True, answers_within=30)
    _eq(_start(fake), 0, "rc")
    assert not fake.ran("docker", "desktop"), fake.calls
    assert "already running" not in _watchdog_log(), "it waited for a working engine to exit"


def test_an_answer_to_the_start_restarts_the_clock():
    _reset_state()
    _write_unhealthy_since(lifecycle.WEDGE_SECONDS + 60)
    _eq(_start(FakeDocker(engine=True, backend=True)), 0, "rc")
    _eq(lifecycle.unhealthy_age(time.time()), 0, "the clock")


def _start_with_launch(fake, launch_works=True):
    """Run a start with the direct launch replaced; returns (rc, times launched)."""
    original, launches = lifecycle.launch_desktop, []

    def launch():
        launches.append(1)
        return launch_works

    lifecycle.launch_desktop = launch
    try:
        return _start(fake), len(launches)
    finally:
        lifecycle.launch_desktop = original


def test_a_start_that_started_nothing_launches_docker_desktop():
    # 2026-12-14 22:21, 22:26 and 23:17: rc=0, and no Docker process (dev-env#1694).
    for launch_works, rc, line in ((True, 0, "launched Docker Desktop directly"),
                                   (False, 1, "Docker Desktop couldn't be launched")):
        _reset_state()
        _eq(_start_with_launch(FakeDocker(start_works=False), launch_works), (rc, 1), "rc, launches")
        assert f"start: nothing is running after rc=0; {line}" in _watchdog_log(), _watchdog_log()


def test_a_start_that_worked_or_cannot_be_checked_launches_nothing_more():
    _reset_state()
    _eq(_start_with_launch(FakeDocker()), (0, 0), "the backend came up")
    _reset_state()
    fake = FakeDocker(start_works=False)
    fake.on = {"docker desktop start": lambda: setattr(fake, "failing", ("tasklist",))}
    _eq(_start_with_launch(fake), (0, 0), "tasklist gave no answer")


def _hung(**changes):
    return FakeDocker(backend=True, tray=True, failing=("docker version", "wsl"),
                      stop_rc=lifecycle.RUN_FAILED, **changes)


@_with_process_created
def test_a_start_outlasts_the_longest_repair_inside_its_task_limit():
    # 2026-12-14 23:12: a start gave up on the lock while a tick was stopping Docker.
    def stuck():
        _reset_state()
        _backend_started(5 * 60, time.time(), engine_seen_minutes_ago=60)
        _write_unhealthy_since(lifecycle.WEDGE_SECONDS + 60)

    text = (SCRIPTS / "register-docker-watchdog.ps1").read_text(encoding="utf-8")
    limits = {name: int(minutes) * 60 for name, minutes in re.findall(
        r"\$(\w+)Settings = .*-ExecutionTimeLimit \(New-TimeSpan -Minutes (\d+)\)", text)}
    _eq(sorted(limits), ["start", "tick"], "limits found")
    stuck()
    tick = _hung(kill_works=False)
    _eq(_tick(tick), lifecycle.FORCE_STOP, "action")
    hypervisor = 60  # The once-per-boot check and its notification run before the tick.
    assert tick.elapsed + hypervisor < limits["tick"], f"a tick can take {tick.elapsed + hypervisor}s"
    assert watchdog.START_LOCK_WAIT_SECONDS >= limits["tick"], "a start gives up before the tick can end"
    stuck()
    start = _hung()
    _eq(_start(start), 0, "rc")
    total = watchdog.START_LOCK_WAIT_SECONDS + start.elapsed
    assert total < limits["start"], f"a start can take {total}s"


@_with_process_created
def test_start_gives_up_when_the_stuck_backend_survives():
    _reset_state()
    _backend_started(5 * 60, time.time(), engine_seen_minutes_ago=60)
    _write_unhealthy_since(lifecycle.WEDGE_SECONDS + 60)
    fake = FakeDocker(backend=True, stop_rc=1, kill_works=False)
    _eq(_start(fake), 1, "rc")
    assert not fake.ran("docker", "desktop", "start"), fake.calls


def test_start_does_nothing_when_up_or_starting():
    for fake in (FakeDocker(engine=True, backend=True), FakeDocker(backend=True)):
        _reset_state()
        _eq(_start(fake), 0, "rc")
        assert not fake.ran("docker", "desktop", "stop"), fake.calls
        assert not fake.ran("docker", "desktop", "start"), fake.calls
        assert not lifecycle.has_marker(), "not claimed"


def test_start_without_the_lock_does_nothing():
    _reset_state()
    original = watchdog.START_LOCK_WAIT_SECONDS
    watchdog.START_LOCK_WAIT_SECONDS = 0
    try:
        with lifecycle.lifecycle_lock():
            fake = FakeDocker()
            _eq(_start(fake), 1, "rc")
    finally:
        watchdog.START_LOCK_WAIT_SECONDS = original
    _eq(fake.calls, [], "calls")


def test_hypervisor_notifies_once_per_boot():
    _reset_state()
    notes = []
    fake = FakeDocker(hypervisor=False)
    note = lambda title, body, runner: notes.append(title)  # noqa: E731
    watchdog.check_hypervisor_once_per_boot(1000, runner=fake, notifier=note)
    watchdog.check_hypervisor_once_per_boot(1000, runner=fake, notifier=note)
    watchdog.check_hypervisor_once_per_boot(1000 + 61, runner=fake, notifier=note)
    _eq(len(notes), 1, "same boot, clock adjusted across a minute")
    watchdog.check_hypervisor_once_per_boot(5000, runner=fake, notifier=note)
    _eq(len(notes), 2, "new boot")


def test_hypervisor_present_stays_quiet_and_unknown_is_asked_again():
    _reset_state()
    notes = []
    watchdog.check_hypervisor_once_per_boot(
        1000, runner=FakeDocker(), notifier=lambda *a: notes.append(a))
    _eq(notes, [], "no notification")
    _reset_state()
    unknown = FakeDocker(failing=("powershell",))
    watchdog.check_hypervisor_once_per_boot(1000, runner=unknown, notifier=lambda *a: notes.append(a))
    _eq(lifecycle.cached_hypervisor(1000), None, "an unknown isn't cached for the boot")
    fake = FakeDocker(hypervisor=False)
    watchdog.check_hypervisor_once_per_boot(1000, runner=fake, notifier=lambda *a: notes.append(a))
    _eq(len(notes), 1, "asked again on the next tick")
    _eq(lifecycle.hypervisor_present(lambda *_a, **_k: (1, "")), None, "unreadable")


def test_a_failing_hypervisor_step_still_runs_the_tick():
    ran = []
    originals = watchdog.check_hypervisor_once_per_boot, watchdog.tick

    def broken(_boot):
        raise OSError("disk full")

    watchdog.check_hypervisor_once_per_boot = broken
    watchdog.tick = lambda **_k: ran.append(True)
    try:
        _eq(watchdog.main(["docker-watchdog.py", "--tick"]), 0, "rc")
    finally:
        watchdog.check_hypervisor_once_per_boot, watchdog.tick = originals
    _eq(ran, [True], "tick ran")


# --- Stale sockets ----------------------------------------------------------


def test_clean_removes_only_old_af_unix_sockets():
    root = tempfile.mkdtemp(dir=_TMP)
    for name in ("dockerInference", "ordinary.txt", "stuck.sock", "fresh.sock"):
        open(os.path.join(root, name), "w", encoding="utf-8").close()
    confirmed = time.time()

    def fake_lstat(path):
        if path.endswith("stuck.sock"):
            raise OSError(1920, "The file cannot be accessed by the system")
        tag = 0 if path.endswith("ordinary.txt") else lifecycle.IO_REPARSE_TAG_AF_UNIX
        made = confirmed + 1 if path.endswith("fresh.sock") else confirmed - 3600
        return types.SimpleNamespace(st_reparse_tag=tag, st_mtime=made)

    removed, failed = lifecycle.clean_stale_sockets(confirmed, [root, os.path.join(root, "absent")],
                                                    lstat=fake_lstat)
    _eq([os.path.basename(p) for p in removed], ["dockerInference"], "removed")
    _eq(len(failed), 1, "failed")
    assert "stuck.sock" in failed[0], failed
    assert os.path.exists(os.path.join(root, "ordinary.txt")), "other files stay"
    assert os.path.exists(os.path.join(root, "fresh.sock")), "a backend launched since owns it"


def test_repair_leaves_sockets_alone_while_the_backend_runs():
    original = lifecycle.clean_stale_sockets

    def fail(*_args, **_kwargs):
        raise AssertionError("cleaned while the backend was running")

    lifecycle.clean_stale_sockets = fail
    try:
        watchdog.repair_sockets(runner=FakeDocker(backend=True))
    finally:
        lifecycle.clean_stale_sockets = original


def test_socket_dirs_include_the_redirected_view():
    local = tempfile.mkdtemp(dir=_TMP)
    cache = os.path.join(local, "Packages", "Claude_abc", "LocalCache", "Local")
    os.makedirs(cache)
    original = os.environ.get("LOCALAPPDATA")
    os.environ["LOCALAPPDATA"] = local
    try:
        dirs = lifecycle.socket_dirs()
    finally:
        os.environ["LOCALAPPDATA"] = original or ""
    assert os.path.join(local, "Docker", "run") in dirs, dirs
    assert os.path.join(cache, "docker-secrets-engine") in dirs, dirs


# --- Registration script ----------------------------------------------------


def test_register_script_parses_and_keeps_its_task_settings():
    path = SCRIPTS / "register-docker-watchdog.ps1"
    parse = (
        "$e = $null; $null = [System.Management.Automation.Language.Parser]::ParseFile("
        f"'{path}', [ref]$null, [ref]$e); $e.Count"
    )
    proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", parse],
                          capture_output=True, text=True, check=False, timeout=120)
    _eq((proc.returncode, proc.stdout.strip()), (0, "0"), f"parse errors: {proc.stderr}")
    text = path.read_text(encoding="utf-8")
    for needle in ("-RunLevel Limited", "-LogonType Interactive", 
                   "-AtLogOn", "-RepetitionInterval (New-TimeSpan -Minutes 5)", "pyw.exe", "--tick",
                   "--start", "Export-ScheduledTask"):
        assert needle in text, f"missing {needle}"
    for setting in (r"Hidden\s*=\s*\$true", r"MultipleInstances\s*=\s*'IgnoreNew'"):
        assert re.search(setting, text), f"missing {setting}"
    for banned in ("-Verb RunAs", "-NoExit", "Start-Process"):
        assert banned not in text, f"ADR-041: {banned}"


def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    assert tests, "no tests collected"
    failed = 0
    start = time.time()
    for name, func in tests:
        try:
            func()
            print(f"PASS {name}")
        except Exception as exc:  # noqa: BLE001 -- report and keep going
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    _rmtree(_TMP, ignore_errors=True)
    print(f"Tests: {len(tests) - failed} passed, 0 skipped, {failed} failed ({time.time() - start:.1f}s)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
