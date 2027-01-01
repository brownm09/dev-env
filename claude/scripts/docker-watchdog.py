#!/usr/bin/env python3
"""Keeps Docker Desktop startable and stops it when sessions are done. See
ADR-158 and dev-env#1278.

Purpose: scheduled-task payload that checks the hypervisor, repairs a stuck
Docker Desktop, and stops a session-started engine when sessions are done.

Task Scheduler runs this at sign-in and every 5 minutes (--tick), and on demand
to start Docker (--start). It has to run from there: only a process outside the
Claude app's tree can delete Docker's stale socket files.

  --tick    Monitor: once per boot, check the hypervisor and notify if it's off.
            Repair: stop a Docker that hasn't answered for WEDGE_SECONDS, whether
            its checks fail or time out, unless it comes back while its logs
            are saved
            (`_docker_lifecycle.capture_evidence`); delete stale sockets
            whenever no backend is running, so the next start can't hit them.
            Idle stop: stop a session-started engine per `_docker_lifecycle.decide`,
            forcing it after IDLE_STOP_TRIES plain stops that left it running, unless
            a container runs. A tick that leaves an idle engine up logs why.
  --start   Wait for a backend that is exiting, or stop one stuck as above, then
            `docker desktop start`, and mark the engine as a session's. If that
            reports success with nothing running, launch Docker Desktop itself.
  --status  Print the current state. Changes nothing, so it's safe from a session.

Registered by register-docker-watchdog.ps1. Actions go to watchdog.log in
`_docker_lifecycle.state_dir()`. Stopping Docker never calls `wsl --shutdown`,
which would also kill other distros: after a stop it terminates only Docker's own
distros, if they outlived it, and logs every distro's state (dev-env#1861).
"""
import json
import os
import sys
import time

import _docker_lifecycle as lifecycle

# The tick task's own time limit, so a start requested during a repair runs after it and
# isn't dropped. The start task's limit (register-docker-watchdog.ps1) covers this wait too.
START_LOCK_WAIT_SECONDS = 10 * 60

# What came of a stop: Docker is down, it wouldn't go, or it had come back by itself.
STOPPED, FAILED, SPARED = "stopped", "failed", "spared"

_TOAST_SCRIPT = r"""
$null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$text = $xml.GetElementsByTagName('text')
$null = $text.Item(0).AppendChild($xml.CreateTextNode($env:DOCKER_WATCHDOG_TITLE))
$null = $text.Item(1).AppendChild($xml.CreateTextNode($env:DOCKER_WATCHDOG_BODY))
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show($toast)
"""


def notify(title: str, body: str, runner=lifecycle.run) -> None:
    os.environ["DOCKER_WATCHDOG_TITLE"] = title
    os.environ["DOCKER_WATCHDOG_BODY"] = body
    code, _ = runner(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", _TOAST_SCRIPT], timeout=30
    )
    lifecycle.log(f"notify rc={code}: {title}")


def check_hypervisor_once_per_boot(boot: float, runner=lifecycle.run, notifier=notify) -> None:
    if lifecycle.cached_hypervisor(boot) is not None:
        return
    present = lifecycle.hypervisor_present(runner)
    if present is None:
        # Not cached, so the next tick asks again rather than going quiet all boot.
        lifecycle.log("hypervisor check didn't answer; retrying next tick")
        return
    os.makedirs(lifecycle.state_dir(), exist_ok=True)
    with open(os.path.join(lifecycle.state_dir(), "health.json"), "w", encoding="utf-8") as handle:
        json.dump({"boot": boot, "hypervisor": present}, handle)
    lifecycle.log(f"hypervisor present={present}")
    if not present:
        notifier("Docker and WSL can't start", lifecycle.HYPERVISOR_FIX, runner)


def repair_sockets(runner=lifecycle.run) -> None:
    confirmed = time.time()  # Before the check, so a backend launched during it keeps its sockets.
    if lifecycle.backend_running(runner):
        return
    removed, failed = lifecycle.clean_stale_sockets(older_than=confirmed)
    for path in removed:
        lifecycle.log(f"removed stale socket {path}")
    for line in failed:
        lifecycle.log(f"could not remove stale socket {line}")


def settle_wsl(runner=lifecycle.run) -> bool:
    """After a stop, end any of Docker's WSL distros that outlived it, and log every
    distro's state: a running one keeps WSL's VM, and its memory, up (dev-env#1861).
    Never `wsl --shutdown`, and never another distro. Returns whether Docker's are all
    stopped; if not, or unknown, the next tidy tick checks again."""
    distros = lifecycle.wsl_distros(runner)
    state = lifecycle.docker_state(runner)
    if state.backends or state.windows:
        lifecycle.set_wsl_check_pending(False)
        lifecycle.log("after the stop: Docker is running again; its WSL distro is left alone")
        return True
    if distros is None or None in (state.backends, state.windows):
        lifecycle.set_wsl_check_pending(True)
        lifecycle.log("after the stop: WSL's distros or Docker's processes can't be read; "
                      "the next tidy tick checks again")
        return False
    ours = [name for name in distros if name.lower().startswith(lifecycle.DOCKER_DISTRO_PREFIX)]
    terminated = []
    for name in ours:
        if distros[name].lower() == "running":
            code, _ = runner(["wsl", "--terminate", name], timeout=30)
            terminated.append(f"{name} rc={code}")
    if terminated:
        distros = lifecycle.wsl_distros(runner) or {name: "unknown" for name in distros}
    still = [name for name in ours if distros.get(name, "unknown").lower() != "stopped"]
    others = [name for name, how in distros.items() if name not in ours and how.lower() == "running"]
    line = "after the stop: WSL " + (", ".join(f"{name} {how}" for name, how in distros.items()) or "has no distros")
    if terminated:
        line += "; terminated " + ", ".join(terminated)
    if others:
        line += f"; {', '.join(others)} still running keeps WSL's VM (vmmemWSL) up"
    if still:
        line += "; the next tidy tick checks again"
    lifecycle.log(line)
    lifecycle.set_wsl_check_pending(bool(still))
    return not still


def save_evidence(runner=lifecycle.run) -> None:
    # Docker's logs rotate away within hours; this is the last moment they show the
    # stall (dev-env#1542). Best effort: the stop runs whatever happens here.
    if lifecycle.evidence_saved():
        lifecycle.log("evidence already saved for this stall")
    else:
        try:
            folder, problems = lifecycle.capture_evidence(runner)
        except Exception as exc:  # noqa: BLE001 -- evidence must never cost the stop
            folder, problems = None, [f"{type(exc).__name__}: {exc}"]
        lifecycle.log(f"evidence saved to {folder}" if folder else "evidence not saved")
        for problem in problems:
            lifecycle.log(f"evidence incomplete: {problem}")


def force_stop(cause: str, before: lifecycle.DockerState, runner=lifecycle.run, clock=time.monotonic,
               sleep=time.sleep) -> str:
    """Stop Docker, ending its processes if its own stop doesn't. `before` is what ran
    when the stop was decided: a Docker that has come back since is left alone."""
    lifecycle.log(f"repair: {cause}; {lifecycle.resources()}")
    save_evidence(runner)
    # The last look and the evidence can take minutes, long enough for Docker to recover
    # or for someone to start it again.
    if lifecycle.engine_up(runner):
        lifecycle.mark_engine_seen()
    after = lifecycle.docker_state(runner)
    reason = lifecycle.came_back(before, after)
    if not reason and before.backends and not after.backends and after.windows:
        reason = "the backend has gone and may be restarting"
    if reason:
        return spare(reason, after)
    return end_docker(before, runner, clock, sleep)


def end_docker(before: lifecycle.DockerState, runner=lifecycle.run, clock=time.monotonic,
               sleep=time.sleep) -> str:
    """Docker's own force stop, falling back to ending the processes in `before`, then
    the WSL check. Shared by the wedge repair and an idle stop that keeps failing."""
    decided = time.time()
    code, _ = runner(["docker", "desktop", "stop", "--force", "--timeout", "60"], timeout=90)
    lifecycle.log(f"force stop rc={code}" + (" (Docker didn't answer)" if code == lifecycle.RUN_FAILED else ""))
    if code != 0 or not lifecycle.wait_for_exit(runner, clock, sleep):
        # A hung backend doesn't answer its own stop either: all six stops from 2026-12-12
        # to 2026-12-14 timed out (dev-env#1683). taskkill returns 128 when any one process
        # isn't running, so only all of them being gone counts as success.
        # The stop and the wait took up to 150 seconds, so look once more whether Docker was
        # opened again, and end only the processes the decision was made on.
        runner(["taskkill", "/F", "/IM", lifecycle.CLI_IMAGE], timeout=30)  # The stop itself, still running.
        after = lifecycle.docker_state(runner)
        reason = lifecycle.came_back(before, after)
        if reason and reason != lifecycle.UNREADABLE:
            return spare(reason, after)
        # Windows reuses process IDs, so leave out any that ended, or started after the stop.
        created = {pid: lifecycle.process_created(pid) for pid in before.backends | before.windows}
        pids = [arg for pid in sorted(created) if created[pid] is not None and created[pid] <= decided
                for arg in ("/PID", str(pid))]
        killed = "not run"
        if pids:
            killed, _ = runner(["taskkill", "/F", "/T"] + pids, timeout=30)
        if not lifecycle.wait_for_exit(runner, clock, sleep):
            lifecycle.log(f"Docker is still running after the stop and taskkill (rc={killed}); "
                          "the next check tries again")
            return FAILED
        lifecycle.log("ended Docker's processes instead; nothing of Docker is running")
    lifecycle.clear_ownership(before=decided)
    lifecycle.clear_idle_stop_failures()
    lifecycle.unhealthy_for(time.time(), False)
    repair_sockets(runner)
    settle_wsl(runner)
    return STOPPED


def spare(reason: str, after: lifecycle.DockerState) -> str:
    """Leave Docker alone. Unless its processes couldn't be read, it changed, so what
    happens next is a new stall with its own 20 minutes and evidence."""
    lifecycle.log(f"left alone: {reason}")
    if reason != lifecycle.UNREADABLE:
        lifecycle.unhealthy_for(time.time(), False)
        lifecycle.forget_window()
        lifecycle.count_from(time.time())
    return SPARED


def repair(engine, silent: float, before: lifecycle.DockerState, runner=lifecycle.run, clock=time.monotonic,
           sleep=time.sleep) -> str:
    """Force-stop a backend whose engine has been silent past the limit, unless it
    answers one longer look. `engine` is how the last check went: False or None."""
    if lifecycle.answers_at_last(runner, clock, sleep):
        lifecycle.mark_engine_seen()
        lifecycle.log("the engine answered a slower check; left alone")
        return SPARED
    how = "timed out" if engine is None else "failed"
    return force_stop(f"engine check {how}, no answer for {int(silent // 60)} minutes", before, runner, clock, sleep)


def silence(how: str, silent, state: lifecycle.DockerState) -> str:
    """The log line for an unanswered check that leads to no repair, saying whether the
    silence is being counted: hours of one uninformative line hid dev-env#1683."""
    if silent is not None:
        what = "silent" if state.backends else "Docker Desktop open with no backend"
        return f"{how}; {what} for {int(silent // 60)} of the {lifecycle.WEDGE_SECONDS // 60} minutes before a repair"
    if state.backends == set() and state.windows == set():
        return f"{how}; Docker isn't running"
    return f"{how}; Docker's processes can't be read, so the silence can't be counted"


def stop_stuck(engine, silent: float, state: lifecycle.DockerState, runner, clock, sleep) -> str:
    """The tick's repair of a Docker past the limit; returns the tick's action."""
    if state.backends:
        outcome = repair(engine, silent, state, runner, clock, sleep)
    else:
        outcome = force_stop(f"Docker Desktop has run with no backend for {int(silent // 60)} minutes",
                             state, runner, clock, sleep)
    return lifecycle.NOTHING if outcome == SPARED else lifecycle.FORCE_STOP


def launching(windows) -> bool:
    """Whether a window with no backend may still be starting one."""
    now = time.time()
    age = lifecycle.window_age(now, windows)
    return age is None or lifecycle.lapsed(now) or age < lifecycle.ORPHAN_TRAY_SECONDS


def tick(runner=lifecycle.run, now=None, clock=time.monotonic, sleep=time.sleep) -> str:
    now = time.time() if now is None else now
    began = time.time()
    with lifecycle.lifecycle_lock() as held:
        if not held:
            # A start or stop is in progress. Said, because a silent log hid dev-env#1861.
            lifecycle.log("skipped: a start, a stop or another tick holds the lock")
            return "locked"
        engine = lifecycle.engine_up(runner)
        lapsed = lifecycle.lapsed(now, record=True)
        if engine:
            lifecycle.mark_engine_seen()
        state = lifecycle.docker_state(runner)
        backend = state.backends is None or bool(state.backends)
        tray = state.windows is None or bool(state.windows)
        silent = None
        if engine or state.backends or not tray or lapsed:  # An unreadable backend isn't a backend.
            lifecycle.forget_window()
        if engine or not (backend or tray):
            lifecycle.unhealthy_for(now, False)
        elif lapsed:
            # Nobody asked while the machine slept, so a silence that spans it says
            # nothing. Start counting again at the next tick.
            lifecycle.unhealthy_for(now, False)
            lifecycle.log("skipped: the first check in over an hour got no answer; the clock starts again")
            return lifecycle.UNKNOWN
        elif backend:
            # A process launched after the clock started gets its own limit: on 2026-12-14 a
            # backend 9 minutes old was stopped on the clock of the window before it.
            silent = lifecycle.unanswered_for(now, state.backends)
        else:
            lifecycle.unhealthy_for(now, True)  # The session hook reads it to wait less.
            silent = lifecycle.window_alone_for(now, state.windows)
        if engine is None:
            # Under memory pressure every check can time out, so one timeout proves
            # nothing. A hung engine looks the same, because the API proxy holds the
            # check until it times out; only lasting tells them apart (dev-env#1536,
            # dev-env#1683).
            if silent is not None and silent >= lifecycle.WEDGE_SECONDS:
                return stop_stuck(engine, silent, state, runner, clock, sleep)
            lifecycle.log(silence("skipped: the engine check didn't answer", silent, state))
            return lifecycle.UNKNOWN
        if not engine and (backend or tray) and silent is None:
            lifecycle.log(silence("the engine check failed", silent, state))
        owned = lifecycle.owns_engine(runner) if engine else None
        marker = owned is True if engine else lifecycle.has_marker()
        lease_age = lifecycle.newest_lease_age(now)
        containers = lifecycle.container_count(runner) if engine else 0
        action = lifecycle.decide(lifecycle.Snapshot(
            marker=marker,
            engine=engine,
            backend=backend,
            tray=tray,
            lease_age=lease_age,
            containers=containers,
            unhealthy_for=silent or 0,
        ))
        if action == lifecycle.NOTHING and engine and (lease_age is None or lease_age >= lifecycle.IDLE_SECONDS):
            lifecycle.log(left_alone(owned, lease_age))
        if action == lifecycle.STOP:
            # The checks above can take a minute under load; a session may have run
            # `docker` since the snapshot.
            age = lifecycle.newest_lease_age(now + time.time() - began)
            if age is not None and age < lifecycle.IDLE_SECONDS:
                lifecycle.log("idle stop skipped: a session ran docker during the checks")
                return lifecycle.NOTHING
            return idle_stop(state, containers, runner, clock, sleep)
        elif action == lifecycle.FORCE_STOP:
            return stop_stuck(engine, silent, state, runner, clock, sleep)
        elif action == lifecycle.HOLD:
            lifecycle.log("holding: containers still running")
        elif action == lifecycle.TIDY:
            # Starts write the marker under this lock, so none is on its way. A recent
            # lease can be a hook whose start task hasn't run yet; it stays.
            if lifecycle.has_marker():
                lifecycle.log("tidy: engine, backend and tray all down; cleared session ownership")
            lifecycle.clear_marker()
            lifecycle.clear_leases(before=now - lifecycle.IDLE_SECONDS)
            lifecycle.clear_idle_stop_failures()
            repair_sockets(runner)
            if lifecycle.wsl_check_pending():
                settle_wsl(runner)
        return action


def left_alone(owned, lease_age) -> str:
    """Why a tick leaves an idle engine up. On 2027-01-01 six hours of such ticks wrote
    nothing while the WSL VM held 4.3 GB (dev-env#1861)."""
    last = "no session has run docker" if lease_age is None else \
        f"the last docker command was {int(lease_age // 60)} minutes ago"
    if owned is None:
        return (f"left alone: the engine is up and {last}, but its backend's process IDs "
                "can't be read, so whether a session started it is unknown")
    return f"left alone: the engine is up and {last}, and no session started it (no ownership marker)"


def idle_stop(state: lifecycle.DockerState, containers: int, runner, clock, sleep) -> str:
    """Stop an idle session engine. A stop that leaves Docker running is counted, and after
    IDLE_STOP_TRIES of them in a row the next one is forced, unless a container runs."""
    failures = lifecycle.idle_stop_failures()
    if failures >= lifecycle.IDLE_STOP_TRIES:
        # The kill ends only the processes the decision was made on, so it needs them all.
        if None in (state.backends, state.windows):
            lifecycle.log("force stop held: Docker's processes can't be read; trying a plain stop again")
        elif not containers:
            lifecycle.log(f"repair: {failures} idle stops in a row left Docker running; {lifecycle.resources()}")
            save_evidence(runner)
            outcome = end_docker(state, runner, clock, sleep)
            return lifecycle.NOTHING if outcome == SPARED else lifecycle.FORCE_STOP
        else:
            lifecycle.log(f"force stop held: {containers} containers running; trying a plain stop again")
    decided = time.time()
    code, _ = runner(["docker", "desktop", "stop", "--timeout", "60"], timeout=90)
    # Judged by Docker's processes, not the exit code: 33 of the 42 stops with a non-zero
    # code up to 2027-01-01 had stopped Docker (dev-env#1861).
    if lifecycle.wait_for_exit(runner, clock, sleep):
        lifecycle.log(f"idle stop rc={code}; Docker is down")
        lifecycle.clear_ownership(before=decided)
        lifecycle.clear_idle_stop_failures()
        repair_sockets(runner)
        settle_wsl(runner)
    else:  # The marker stays, and the next tick tries again.
        count = lifecycle.record_idle_stop_failure()
        lifecycle.log(f"idle stop rc={code}; Docker is still running "
                      f"(failed idle stop {count} of {lifecycle.IDLE_STOP_TRIES} before a force stop)")
    return lifecycle.STOP


def start(runner=lifecycle.run, clock=time.monotonic, sleep=time.sleep) -> int:
    with lifecycle.lifecycle_lock(wait_seconds=START_LOCK_WAIT_SECONDS) as held:
        if not held:
            lifecycle.log(f"start: skipped, the lock was held for {START_LOCK_WAIT_SECONDS} seconds")
            return 1
        engine = lifecycle.engine_up(runner)
        if engine:
            lifecycle.mark_engine_seen()
            return 0
        state = lifecycle.docker_state(runner)
        silent = None if lifecycle.lapsed(time.time()) else lifecycle.unanswered_for(time.time(), state.backends)
        if silent is not None and silent >= lifecycle.WEDGE_SECONDS:
            outcome = repair(engine, silent, state, runner, clock, sleep)
            if outcome != STOPPED:
                return 0 if outcome == SPARED else 1
        elif state.backends == set() and state.windows != set() and launching(state.windows):
            lifecycle.log("start: Docker Desktop is already launching")
            return 0
        elif not lifecycle.wait_for_exit(runner, clock, sleep):
            had_backend, state = state.backends != set(), lifecycle.docker_state(runner)
            if had_backend and state.backends == set() and state.windows != set():
                # It may have gone only now, so give the window a whole minute alone.
                lifecycle.wait_for_exit(runner, clock, sleep)
                state = lifecycle.docker_state(runner)
            if state.backends != set():
                # Starting, or not silent for long enough to call stuck: the user's or
                # another session's.
                lifecycle.log("start: left alone, a backend is already running")
                return 0
            if state.windows != set():
                if launching(state.windows):
                    lifecycle.log("start: Docker Desktop is already launching")
                    return 0
                # `docker desktop start` would do nothing while the window is open.
                outcome = force_stop("Docker Desktop is open with no backend", state, runner, clock, sleep)
                if outcome != STOPPED:
                    return 0 if outcome == SPARED else 1
        repair_sockets(runner)
        # Under the lock, so a tick can't clear it while this start runs. A new engine
        # doesn't inherit the last one's failed stops (dev-env#1861).
        lifecycle.write_marker()
        lifecycle.clear_idle_stop_failures()
        code, _ = runner(
            ["docker", "desktop", "start", "--timeout", str(lifecycle.START_TIMEOUT_SECONDS)],
            timeout=lifecycle.START_TIMEOUT_SECONDS + 15,
        )
        lifecycle.log(f"start rc={code}")
        if code == 0 and not lifecycle.backend_running(runner) and not lifecycle.tray_running(runner):
            # Seen three times on 2026-12-14: Docker's command reported success and started
            # nothing, and running it again did the same (dev-env#1694).
            launched = lifecycle.launch_desktop()
            lifecycle.log("start: nothing is running after rc=0; " + (
                "launched Docker Desktop directly" if launched else "Docker Desktop couldn't be launched"))
            return 0 if launched else 1
        if code == 0:
            pids = lifecycle.backend_pids(runner)
            if pids:
                lifecycle.write_marker(pids)
        return code


def status(runner=lifecycle.run) -> int:
    now = time.time()
    age = lifecycle.newest_lease_age(now)
    present = lifecycle.hypervisor_present(runner)
    print("hypervisor present:", "unknown" if present is None else present)
    engine = lifecycle.engine_up(runner)
    print("engine answering:  ", "unknown" if engine is None else engine)
    print("backend running:   ", lifecycle.backend_running(runner))
    print("tray running:      ", lifecycle.tray_running(runner))
    print("started by session:", lifecycle.has_marker())
    print("last docker command:", "none" if age is None else f"{int(age)} seconds ago")
    print("log:", os.path.join(lifecycle.state_dir(), "watchdog.log"))
    return 0


def main(argv: list) -> int:
    mode = argv[1] if len(argv) > 1 else "--status"
    if mode == "--tick":
        now = time.time()
        try:
            check_hypervisor_once_per_boot(lifecycle.boot_time(now))
        except Exception as exc:  # noqa: BLE001 -- the monitor must never cost the tick its stop or repair
            lifecycle.log(f"hypervisor check failed: {type(exc).__name__}: {exc}")
        tick(now=now)
        return 0
    if mode == "--start":
        return start()
    if mode == "--status":
        return status()
    print("usage: docker-watchdog.py --tick | --start | --status", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except Exception as exc:  # noqa: BLE001 -- no console to report to, so it goes to the log
        lifecycle.log(f"crashed: {type(exc).__name__}: {exc}")
        sys.exit(1)
