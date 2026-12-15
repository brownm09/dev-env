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
            its checks fail or time out, saving its logs first
            (`_docker_lifecycle.capture_evidence`); delete stale sockets
            whenever no backend is running, so the next start can't hit them.
            Idle stop: stop a session-started engine per `_docker_lifecycle.decide`.
  --start   Wait for a backend that is exiting, or stop one stuck as above, then
            `docker desktop start`, and mark the engine as a session's. If that
            reports success with nothing running, launch Docker Desktop itself.
  --status  Print the current state. Changes nothing, so it's safe from a session.

Registered by register-docker-watchdog.ps1. Actions go to watchdog.log in
`_docker_lifecycle.state_dir()`. Stopping Docker never calls `wsl --shutdown`:
WSL stops its VM by itself, and that command would also kill other distros.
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


def force_stop(cause: str, runner=lifecycle.run, clock=time.monotonic, sleep=time.sleep) -> str:
    """Stop Docker, ending its processes if its own stop fails."""
    lifecycle.log(f"repair: {cause}; {lifecycle.resources()}")
    answer, before = lifecycle.last_answer(), lifecycle.backend_pids(runner)
    # Docker's logs rotate away within hours; this is the last moment they show the
    # stall (dev-env#1542). Best effort: the stop runs whatever happens here.
    try:
        folder, problems = lifecycle.capture_evidence(runner)
    except Exception as exc:  # noqa: BLE001 -- evidence must never cost the stop
        folder, problems = None, [f"{type(exc).__name__}: {exc}"]
    lifecycle.log(f"evidence saved to {folder}" if folder else "evidence not saved")
    for problem in problems:
        lifecycle.log(f"evidence incomplete: {problem}")
    # Saving it has taken 12 to 92 seconds, long enough for Docker to come back.
    after = lifecycle.backend_pids(runner)
    if before is not None and after is not None and after - before:
        lifecycle.log("left alone: a new backend started meanwhile")
        return SPARED
    if lifecycle.engine_up(runner):
        lifecycle.mark_engine_seen()
    if lifecycle.last_answer() != answer:
        lifecycle.log("left alone: the engine answered meanwhile")
        return SPARED
    decided = time.time()
    code, _ = runner(["docker", "desktop", "stop", "--force", "--timeout", "60"], timeout=90)
    lifecycle.log(f"force stop rc={code}" + (" (Docker didn't answer)" if code == lifecycle.RUN_FAILED else ""))
    if code != 0:
        # A hung backend doesn't answer its own stop either: all six stops from 2026-12-12
        # to 2026-12-14 timed out (dev-env#1683). taskkill returns 128 when any one image
        # isn't running, so only the backend being gone counts as success.
        images = (lifecycle.TRAY_IMAGE, lifecycle.BACKEND_IMAGE, lifecycle.BUILD_IMAGE)
        runner(["taskkill", "/F"] + [arg for image in images for arg in ("/IM", image)], timeout=30)
    if not lifecycle.wait_for_exit(runner, clock, sleep):
        lifecycle.log("Docker's backend is still running after the stop; the next check tries again")
        return FAILED
    if code != 0:
        lifecycle.log("ended Docker's processes instead; the backend is gone")
    lifecycle.clear_ownership(before=decided)
    lifecycle.unhealthy_for(time.time(), False)
    repair_sockets(runner)
    return STOPPED


def repair(engine, silent: float, runner=lifecycle.run, clock=time.monotonic, sleep=time.sleep) -> str:
    """Force-stop a backend whose engine has been silent past the limit, unless it
    answers one longer look. `engine` is how the last check went: False or None."""
    if lifecycle.answers_at_last(runner, clock, sleep):
        lifecycle.mark_engine_seen()
        lifecycle.log("the engine answered a slower check; left alone")
        return SPARED
    how = "timed out" if engine is None else "failed"
    return force_stop(f"engine check {how}, no answer for {int(silent // 60)} minutes", runner, clock, sleep)


def tray_alone(seconds: float) -> str:
    return f"Docker Desktop has run with no backend for {int(seconds // 60)} minutes"


def tick(runner=lifecycle.run, now=None, clock=time.monotonic, sleep=time.sleep) -> str:
    now = time.time() if now is None else now
    began = time.time()
    with lifecycle.lifecycle_lock() as held:
        if not held:
            return "locked"  # A start or stop is in progress.
        engine = lifecycle.engine_up(runner)
        if engine is None:
            # Under memory pressure every check can time out, so one timeout proves
            # nothing. A hung engine looks the same, because the API proxy holds the
            # check until it times out; only lasting tells them apart (dev-env#1536,
            # dev-env#1683).
            silent = lifecycle.unanswered_for(now, runner)
            if silent is not None and silent >= lifecycle.WEDGE_SECONDS:
                outcome = repair(engine, silent, runner, clock, sleep)
                return lifecycle.NOTHING if outcome == SPARED else lifecycle.FORCE_STOP
            lifecycle.log("skipped: the engine check didn't answer")
            return lifecycle.UNKNOWN
        if engine:
            lifecycle.mark_engine_seen()
        backend = lifecycle.backend_running(runner)
        tray = lifecycle.tray_running(runner)
        marker = lifecycle.owns_engine(runner) is True if engine else lifecycle.has_marker()
        unhealthy = lifecycle.unhealthy_for(now, not engine and (backend or tray))
        # A process launched after the clock started gets its own limit: on 2026-12-14 a
        # backend 9 minutes old was stopped on the clock of the tray before it.
        if backend and not engine:
            unhealthy = lifecycle.unanswered_for(now, runner) or 0
        elif tray and not engine:
            unhealthy = min(unhealthy, lifecycle.tray_age(now, runner) or 0)
        action = lifecycle.decide(lifecycle.Snapshot(
            marker=marker,
            engine=engine,
            backend=backend,
            tray=tray,
            lease_age=lifecycle.newest_lease_age(now),
            containers=lifecycle.container_count(runner) if engine else 0,
            unhealthy_for=unhealthy,
        ))
        if action == lifecycle.STOP:
            # The checks above can take a minute under load; a session may have run
            # `docker` since the snapshot.
            age = lifecycle.newest_lease_age(now + time.time() - began)
            if age is not None and age < lifecycle.IDLE_SECONDS:
                lifecycle.log("idle stop skipped: a session ran docker during the checks")
                return lifecycle.NOTHING
            decided = time.time()
            code, _ = runner(["docker", "desktop", "stop", "--timeout", "60"], timeout=90)
            lifecycle.log(f"idle stop rc={code}")
            if code == 0:  # Otherwise the marker stays and the next tick retries.
                lifecycle.clear_ownership(before=decided)
                repair_sockets(runner)
        elif action == lifecycle.FORCE_STOP:
            if backend:
                outcome = repair(engine, unhealthy, runner, clock, sleep)
            else:
                outcome = force_stop(tray_alone(unhealthy), runner, clock, sleep)
            if outcome == SPARED:
                return lifecycle.NOTHING
        elif action == lifecycle.HOLD:
            lifecycle.log("holding: containers still running")
        elif action == lifecycle.TIDY:
            # Starts write the marker under this lock, so none is on its way. A recent
            # lease can be a hook whose start task hasn't run yet; it stays.
            if lifecycle.has_marker():
                lifecycle.log("tidy: engine, backend and tray all down; cleared session ownership")
            lifecycle.clear_marker()
            lifecycle.clear_leases(before=now - lifecycle.IDLE_SECONDS)
            repair_sockets(runner)
        return action


def start(runner=lifecycle.run, clock=time.monotonic, sleep=time.sleep) -> int:
    with lifecycle.lifecycle_lock(wait_seconds=START_LOCK_WAIT_SECONDS) as held:
        if not held:
            lifecycle.log(f"start: skipped, the lock was held for {START_LOCK_WAIT_SECONDS} seconds")
            return 1
        engine = lifecycle.engine_up(runner)
        if engine:
            lifecycle.mark_engine_seen()
            return 0
        if lifecycle.backend_running(runner):
            silent = lifecycle.unanswered_for(time.time(), runner)
            if silent is not None and silent >= lifecycle.WEDGE_SECONDS:
                outcome = repair(engine, silent, runner, clock, sleep)
                if outcome != STOPPED:
                    return 0 if outcome == SPARED else 1
            elif not lifecycle.wait_for_exit(runner, clock, sleep):
                # Starting, or not silent for long enough to call stuck: the user's or
                # another session's.
                lifecycle.log("start: left alone, a backend is already running")
                return 0
        if lifecycle.tray_running(runner):
            age = lifecycle.tray_age(time.time(), runner)
            if age is None or age < lifecycle.ORPHAN_TRAY_SECONDS:
                lifecycle.log("start: Docker Desktop is already launching")
                return 0
            # `docker desktop start` would do nothing while the tray runs.
            outcome = force_stop(tray_alone(age), runner, clock, sleep)
            if outcome != STOPPED:
                return 0 if outcome == SPARED else 1
        repair_sockets(runner)
        # Under the lock, so a tick can't clear it while this start runs.
        lifecycle.write_marker()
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
