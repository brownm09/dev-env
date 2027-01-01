# ADR-158: Start and Stop Docker Desktop From Outside the Claude App's Process Tree

**Date:** 2026-11-06
**Status:** Accepted
**Amended:** 2026-12-10, 2026-12-11, 2026-12-14, 2027-01-01 (see Amendments below)
**Closes:** [dev-env#1278](https://github.com/brownm09/dev-env/issues/1278)
**Tags:** docker, wsl, memory, hooks, scheduled-task, watchdog, windows, hypervisor, adr-041, adr-079
**Related:** [ADR-041](041-no-terminal-spawn-in-windows-scripts.md), [ADR-079](079-backup-restore-convention.md), [ADR-144](144-gate-calibration-pass-3-dimension.md), [ADR-155](155-record-console-flashes-before-fixing-them.md)

---

## Context

The user asked for Docker Desktop to start when a session needs it and stop when sessions are done, because it holds RAM while idle. [Docker's Resource Saver](https://docs.docker.com/desktop/use-desktop/resource-saver/) doesn't help: it "does not reduce Docker's memory utilization" on WSL. So the engine has to actually stop.

Testing that design found two failures that had already stopped Docker from working.

**1. A backend started from a session crashes on its next start.** Starting Docker from a session produced this dialog: "initializing Inference manager: listening on unix://...\Docker\run\dockerInference: remove ...: The file cannot be accessed by the system." Docker's only offered actions were Quit and "Reset to factory defaults".

Measured 2026-11-06 by creating a new AF_UNIX socket file, closing it, then opening and deleting it:

| # | Socket directory | Inside the Claude app's process tree | Started by Task Scheduler |
|---|---|---|---|
| 1 | `%USERPROFILE%` | Works | Works |
| 2 | `%USERPROFILE%\Documents` | Works | Not run |
| 3 | `%USERPROFILE%\.claude\scratch` | Works | Not run |
| 4 | `%LOCALAPPDATA%\Temp` | Works | Not run |
| 5 | `%USERPROFILE%\AppData`, `Local`, `Roaming`, `Local\Programs`, `Local\Docker`, `Local\Docker\run` | Error 1920 on open and delete | `Local` itself: works |

The dead `dockerInference` file also deleted normally from a process Task Scheduler started. Directories a process in the tree created under `AppData` turned up in `%LOCALAPPDATA%\Packages\Claude_*\LocalCache`, so that view is redirected. The redirection is how [packaged desktop apps treat AppData](https://learn.microsoft.com/en-us/windows/msix/desktop/desktop-to-uwp-behind-the-scenes), and Claude is installed as a package. That its children inherit this, while reporting no package identity, is observed behaviour; which component returns 1920 isn't proven. `fltmc` shows `bindflt` attached to `C:`. [docker/desktop-feedback#625](https://github.com/docker/desktop-feedback/issues/625) and [a Docker forum thread](https://forums.docker.com/t/docker-desktop-4-88-1-fails-to-start-on-windows-af-unix-socket-file-cannot-be-accessed/152314) report the same error with no fix, and neither mentions where Docker was started from, so this may or may not be their cause.

**2. WSL couldn't boot at all.** The System log shows `Hypervisor launch failed; Either SVM not present or not enabled in BIOS` (event 42) on every boot since 2026-11-03 00:09, the boot after an unexpected shutdown. It had already happened once: the two boots at 11:41 and 11:53 on 2026-11-02 failed the same way, the hypervisor then started on the next five, and the twelve boots from 2026-10-30 on had started normally. Both switches to failing followed an unexpected shutdown, but so did most of the 17 logged since 2026-10-30 that changed nothing, so the cause isn't established. `Win32_Processor.VirtualizationFirmwareEnabled` and `Win32_ComputerSystem.HypervisorPresent` both read False, and WSL fails with `HCS_E_HYPERV_NOT_INSTALLED`. Docker gave no sign of this: its backend logged "still waiting for init control API" for over 35 hours, leaving a tray with no engine. In that state `docker desktop start` printed "already running" and exited 0, and a plain `docker desktop stop` failed until `--force` was used.

## Decision

1. **Docker is only ever started from outside the app's tree.** `pre-tool-use-docker-start.py` runs the `ClaudeDockerStart` scheduled task and waits for the engine. It blocks `docker desktop start`/`restart` and launching `Docker Desktop.exe` from a session, naming the way out, including inside a `powershell -Command`, `bash -c` or `cmd /c` string and through a launcher (`Start-Process`, `start`, `saps`, `cmd`, `explorer`, `Invoke-Item`). Each of these recreates failure 1. The start task decides under the lock whether to start, and only it writes the marker, so the hook has no ownership to undo when something fails.
2. **A watchdog runs from Task Scheduler at sign-in and every 5 minutes.** It has to live outside the tree, because only there can it delete the sockets.
   - **Monitor:** once per boot it reads `HypervisorPresent` and shows a Windows notification if it's False. Software can't change a firmware setting, so telling the user is the fix. The session hook also skips starting Docker in that state, since a start would only wedge.
   - **Repair:** it deletes AF_UNIX socket files in Docker's directories whenever no backend runs, checking the reparse tag (`0x80000023`) so nothing else can be deleted. It force-stops a Docker stuck with no engine for 20 minutes.
   - **Idle stop:** see the next point.
3. **Stop rules, set by the user.** A session-started engine stops 15 minutes after the last `docker` command, or after 2 hours if containers are still running, so a long test keeps its database. An engine the user started has no marker and is never stopped. The marker records the backend's process IDs, so a marker left from an engine the user has since quit and relaunched isn't honoured. A failed idle stop retries and never escalates; only the wedge path forces. A stop re-reads the leases just before it runs and clears only ownership older than its decision, so a `docker` command or a start arriving during a stop keeps its claim.
4. **One process lock for starts, stops and ticks.** It is a byte-range lock on an open handle (`msvcrt.locking`), which Windows releases when the process exits however it exits. A lock file judged by age was rejected: a crash, a reboot or Task Scheduler's time limit left it held for up to 10 minutes, and breaking it was check-then-remove, so two processes could both hold it.
5. **Never `wsl --shutdown`.** WSL stops its VM itself ([`vmIdleTimeout`](https://learn.microsoft.com/en-us/windows/wsl/wsl-config)), and that command would also kill other distros.
6. **Projects list test commands that reach Docker without naming it.** lifting-logbook's `npm test` starts Postgres through Testcontainers. `docker_test_commands` and `docker_test_skip` in `.claude/hook-config.json` cover this. A missed command costs one retry: the test reports Docker as unreachable, and the session's next `docker` command starts it.

## Calibration

Per [ADR-144](144-gate-calibration-pass-3-dimension.md).

**Command detector.** It keys on the first word of a top-level command segment, not on the text appearing anywhere, and looks inside a shell's `-Command`/`-c`/`/c` string the same way. Docker's own flags count only before the subcommand. Corpus: 30,940 recorded shell commands from 304 session transcripts, 214 of them mentioning "docker".

| # | Class | Count | Result |
|---|---|---|---|
| 1 | Classified as needing the engine | 66 | The 40 most common of 49 distinct commands were read, and each runs `docker`. A false match costs up to 15 minutes of RAM and blocks nothing. |
| 2 | Classified as a direct start | 10 | Real starts, after a `--help` false positive found here was fixed. |
| 3 | No match | 138 | Greps, log reads, and `docker desktop status`. A separate pattern for real-looking calls found one miss, `(docker info ...)`, now covered. |

Re-run after the PR #1284 review widened the block, on 55,081 commands from 3,980 transcripts, 508 mentioning "docker" (a one-off replay through both detectors, the earlier one at `910648d`):

| # | Class | Count | Result |
|---|---|---|---|
| 4 | Classified as a direct start | 20 (14 distinct) | Every one read: each launches Docker Desktop, through `docker desktop start`/`restart`, `Start-Process`, a quoted or escaped path to the exe, or `powershell -Command "Start-Process ..."`. No false block. |
| 5 | Newly blocked | 5 | Real launches the first detector missed: the exe run from Bash by path, and `Start-Process` inside `powershell -Command`. |
| 6 | No longer read as needing the engine | 3 (2 distinct) | PowerShell string literals such as `"Docker processes:"`, which the first detector read as a `docker` command. Neither needs the engine. |
| 7 | Classified as needing the engine | 120 | Unchanged apart from row 6. |

**Hypervisor check.** Known bad: this machine now, where it reads False and WSL fails. Known good: the first boot after SVM was enabled (2026-11-11), where it read True and Docker started. It only reports and skips a start that would wedge; it blocks no command. An unreadable answer reads as present.

**Constants.** The 15-minute and 2-hour limits are the user's choices, not derived from data. The 20-minute wedge limit is a judgment from two measured starts and one wedge, not a calibrated threshold. On 2026-11-11 the first start after SVM was enabled ran 7.4 minutes with no engine, and the next took 35 seconds; the wedge observed earlier lasted 35 hours. The limit was 10 minutes until that first start showed only 2.6 minutes of margin. A false wedge is costly, because it stops a slow start that would then be just as slow next time, while a real wedge held 10 minutes longer costs only RAM. The hook's 150-second budget is the hook's 180-second timeout less one engine check's 15 seconds and a margin for process start-up. The rest are judgments, not measurements: 60 seconds before a tray with no backend counts as orphaned (superseded on 2026-12-14 by 10 minutes, in the last amendment below; a launch has one for a few seconds, and a wrong call stops only a tray that has no engine), 30 seconds of waiting once Docker has been stuck longer than a start, 60 seconds of trusting a recent engine answer, and 2 minutes of drift allowed in the computed boot time.

**A check that fails reads as the state that destroys nothing.** An engine check that times out is unknown, and the tick acts on nothing: it doesn't stop, tidy, or advance the wedge clock (superseded on 2026-12-14: the last amendment below counts timeouts toward the limit). A `tasklist` that fails or times out reads as the process running, a `docker ps` that fails reads as one container, unreadable backend process IDs read as not the session's engine, and an unanswered hypervisor check isn't cached. On 2026-11-11, with about 1 GB of RAM free, one tick's checks all timed out and read as Docker stopped while it ran. The tick cleared the session's ownership, so that engine was never stopped, and deleted the running backend's sockets. The first fix covered only that path; the review of PR #1284 found that the same timeouts, lasting 20 minutes, read as a wedge and would force-stop a working engine. The engine check is pinned to the `desktop-linux` context, so a user's own `docker context` can't make a working engine read as down. The cost of the safe reading is a skipped start, a held engine or a skipped tick, which the next tick or command corrects.

**Socket deletes.** The watchdog deletes only socket files older than the moment it confirmed no backend was running, so a backend launched during the check keeps its sockets.

## Alternatives Considered

1. **Stop at the end of each turn with a `Stop` hook.** Rejected: nothing fires 15 minutes after a session goes quiet, a crashed session would never release Docker, and a background test would lose its database when the turn ended.
2. **`wsl --shutdown` to free the memory.** Rejected: it kills every distro, and WSL stops by itself.
3. **Rename `Docker\run` aside when the socket is stuck.** Earlier sessions did this twice, leaving `run.stale-*` directories. It clears the current file, and the next backend started from a session recreates the failure.
4. **Repair from a session hook instead of a scheduled task.** Rejected: inside the tree the delete itself fails with 1920.
5. **Turn off Docker's inference settings.** Rejected: reports in [docker/desktop-feedback#625](https://github.com/docker/desktop-feedback/issues/625) say the failure persists, and the same error also hit `docker-secrets-engine\engine.sock`.

## Consequences

- A session's first `docker` command after a stop waits for the engine, up to 150 seconds including the checks, so the hook ends inside its 180-second timeout and its advice reaches the session. Once the watchdog has seen Docker stuck for longer than that, each command waits only 30 seconds.
- A command within a minute of the hook seeing the engine answer skips the check. If the user quits Docker in that minute, that one command fails and the next one starts it.
- Every shell call pays one more `pyw` launch. Check with `hook-timing-report.py`.
- A second machine needs `register-docker-watchdog.ps1` run once; until then the hook reports that it can't start Docker.
- A stack started by hand on a session-started engine is stopped after the 2-hour limit. Named volumes and images survive. The user accepted this.
- If a later app version stops redirecting AppData, the block on direct starts would be needlessly strict, though harmless. Re-run the table above before relaxing it.

## Amendment (2026-12-10): a start that never produces an engine is a wedge even when the check times out

**Closes:** [dev-env#1536](https://github.com/brownm09/dev-env/issues/1536). Diagnosis: [dev-env#1466](https://github.com/brownm09/dev-env/issues/1466#issuecomment-7587625368).

**What went wrong.** On 2026-12-09 at 10:27 a start returned `rc=1`. WSL's VM came up, but Docker's distro never wrote a line to `log\vm\init.log`. The backend then logged `still waiting for init control API` for 14 hours, the same signature as the 35-hour wedge above. The watchdog logged `skipped: the engine check didn't answer` 166 times and never force-stopped it. While a start is pending, Docker's API proxy accepts `docker version` and holds it until the 15-second timeout, so the engine check reads as unknown, not down. Decision 2's wedge clock only ran on "down", so the rule *a check that fails reads as the state that destroys nothing* made the wedge path unreachable in the one state it was built for.

**Decision.** When the engine check times out, the tick force-stops Docker if **the engine hasn't answered once since the running backend started** and that backend is at least `WEDGE_SECONDS` (20 minutes) old. Otherwise it still does nothing.

- The backend's start time comes from `GetProcessTimes` on its process IDs: a Win32 call, not a subprocess, so it still answers under the memory pressure that times out commands. If any backend process can't be read, nothing is stopped.
- "Answered" is the `engine-seen` stamp. The session hook already wrote it, and the tick now writes it whenever its own check succeeds, so an engine with no session traffic still counts as having answered.
- Both readings err towards leaving Docker alone. The age runs from the newest backend process, and any answer since the oldest one counts.

**Why the rule above still holds.** The 2026-11-11 case it protects is an engine that was working and then stopped answering under load. That engine had answered since its start, so a timeout still never stops it. Only an engine that never came up is stopped. That covers neither a running test's database nor a working engine the user started.

**Calibration** (per [ADR-144](144-gate-calibration-pass-3-dimension.md)):

| # | Case | Reference | Result |
|---|---|---|---|
| 1 | Known bad: 2026-12-09, start `rc=1`, no answer for 14 h | `test_a_start_that_never_produced_an_engine_is_force_stopped` | Force stop at 20 minutes instead of 14 hours |
| 2 | Known good: 2026-11-11, first start after SVM was enabled, 7.4 minutes with no engine | `test_a_start_with_no_engine_inside_the_wedge_limit_is_left_alone` | Nothing: 12.6 minutes of margin, the same margin Decision 2's limit already had |
| 3 | Known good: 2026-12-06, start `rc=0`, hours of timeouts with containers running, one answer in between | `test_an_engine_that_answered_since_its_start_is_never_force_stopped_on_a_timeout`, replaced on 2026-12-14 by `test_one_timeout_never_stops_an_engine_that_answered_before` | Nothing (superseded on 2026-12-14: stopped after 20 minutes of silence, unless it answers a last look) |
| 4 | Known good: 2026-11-11 00:45, every check timed out under pressure | `test_checks_that_keep_timing_out_never_force_stop` (`tasklist` also times out) and `test_an_unreadable_backend_start_time_stops_nothing` | Nothing |

The 20-minute limit is Decision 2's, unchanged. The 2026-12-09 backend and VM logs are the only full trace of a start that never finished; on the watchdog log, the shorter stalls after `start rc=-1` on 2026-12-05, 2026-12-07 and 2026-12-08 fit the same pattern, but their Docker logs have rotated away.

**Alternative rejected:** reading `docker desktop status`, which asks the backend rather than the engine. While Docker is starting it returns an HTTP 500 (see Decision 2's engine check), and it is a subprocess, so it times out under the same pressure. It also can't tell a slow start from one that will never finish, which only elapsed time with no answer can.

**What it doesn't fix.** Why the VM's init never ran is still unknown; memory pressure is the leading suspect. After the force stop, the next `docker` command starts Docker through `ClaudeDockerStart` as before, and a start that wedges again is stopped again 20 minutes later rather than holding for hours.

## Amendment (2026-12-11): save Docker's logs before a force stop

**Closes:** [dev-env#1542](https://github.com/brownm09/dev-env/issues/1542).

**Why.** The cause of the stalls is still unknown because Docker's own logs are gone by the time anyone looks. Docker rotates `com.docker.backend.exe.log` at about 1 MB, which its retry noise filled every 32 minutes during the 2026-12-06 stall, so that stall's backend and VM logs had rotated out. The force stop is the one moment the watchdog knows a stall is happening, and the evidence still exists.

**Decision.** Every force stop first saves, into `captures/<YYYYMMDD-HHMMSS>/` under the state directory:

- `com.docker.backend.exe.log` from `%LOCALAPPDATA%\Docker\log\host` and `init.log` from `log\vm`, the current files only;
- `state.txt`: free and total physical memory (`GlobalMemoryStatusEx`, a Win32 call that still answers under memory pressure), the `vmmemWSL` working set from `tasklist`, and `wsl --list --verbose`.

It sits in `force_stop`, so it covers both wedge paths and the orphan-tray stop in `--start`, which is a stall of its own. `watchdog.log` names the folder, and each part that couldn't be read is logged as `evidence incomplete: ...`.

**Bound.** The newest 5 capture folders are kept and older ones deleted, only folders whose name is a capture's timestamp. Docker caps each log near 1 MB, so 5 captures hold about 10 MB. Five is a judgment, not a calibrated count: ANGSTROM-B's watchdog log from 2026-11-06 to 2026-12-11 shows 3 force stops, so five keeps weeks of stalls, while a wedge that repeats every 20 minutes still keeps its first hour and 40 minutes. The stall [dev-env#1536](https://github.com/brownm09/dev-env/issues/1536) fixed made no force stops at all, so the rate may rise now that it does.

**It never costs the stop.** Each part is caught on its own, and `force_stop` catches anything the capture raises, so a missing log, a command that times out or a full disk only shortens the evidence. The commands time out at 15 and 30 seconds, so a capture under memory pressure adds at most about 45 seconds to a tick, well inside the task's 10-minute limit. It reads; it never starts, resets or shuts down Docker or WSL.

**Alternatives rejected.** Copying every rotated log too: on 2026-12-11 the host directory held nine rotated backend logs of about 1 MB each, which would make each capture about five times larger for lines mostly from before the stall. The trade-off is that a stall whose first lines rotated out before the stop keeps only its later retries; if a capture shows that, copying the one rotated file before the current one is the next step. Running `docker desktop diagnose`: it asks the backend that is stuck and takes minutes. Saving on a schedule rather than at the stop: most captures would be of a healthy Docker, and the bound would push out the stalls.

## Amendment (2026-12-14): a session recovers a hung Docker itself, through the start task

**Closes:** [dev-env#1687](https://github.com/brownm09/dev-env/issues/1687).

**What went wrong.** The rule in `claude/CLAUDE.md` told sessions not to start Docker Desktop and stopped there. When the engine on ANGSTROM-B hung twice on 2026-12-14 and the watchdog didn't repair it ([dev-env#1683](https://github.com/brownm09/dev-env/issues/1683)), sessions read that as "wait for the user", and test work stood still for hours. The user then said: "As a rule, can you handle Docker issues yourself henceforth before stopping to ask me?"

**Decision.** The rule goes from "don't start Docker" to "recover it through the task". A session that finds Docker hung or stopped diagnoses it, checks free memory and disk, stops the hung Docker processes, runs `ClaudeDockerStart`, waits for the engine to answer and tells the sessions that were blocked. It asks the user only when that fails. The steps are in [`docs/REFERENCE.md`](../REFERENCE.md#detail-platform-and-environment).

**What doesn't change.** Decision 1: Docker is still only ever started from outside the app's tree. Stopping processes from a session is safe, because failure 1 comes from creating the sockets inside the tree, not from ending a process. "Reset to factory defaults" stays forbidden.

**The tradeoff.** Stopping Docker ends every session's containers. A session says so in one line and goes ahead, since an engine that doesn't answer serves none of them. Images and named volumes survive.

**Alternatives rejected.** Relying on the watchdog alone: it waits 20 minutes before acting, and its own commands can time out under the memory pressure that caused the hang. Asking before ending other sessions' containers: that wait is what cost the hours. Letting a session start Docker directly when recovering: it recreates failure 1.

## Amendment (2026-12-14): time without an answer counts, however the check fails

**Closes:** [dev-env#1683](https://github.com/brownm09/dev-env/issues/1683), [dev-env#1694](https://github.com/brownm09/dev-env/issues/1694).

**What went wrong.** On 2026-12-14 an engine that had worked for hours stopped answering. `docker version` hung on some checks and returned HTTP 500 on others. The watchdog skipped every tick for over four hours, because the 2026-12-10 amendment protects any engine that has answered once since its backend started. More gaps showed up:

- The repair itself didn't work on a hung backend. Both force stops on 2026-12-12 returned `rc=-1`: `docker desktop stop --force` asks the backend, which wasn't answering.
- `ClaudeDockerStart`, run while the killed backend was still exiting, saw a backend and did nothing.
- A new backend inherited an old clock. Docker's window had run alone since 22:37 that night, a session's start brought a backend up at 22:51, and at 23:01 the watchdog force-stopped it, nine minutes into its start.
- At 23:12 a start gave up waiting for the lock, because a tick was busy stopping Docker. The tick only stops, so Docker stayed down.
- At 22:21, 22:26 and 23:17 `docker desktop start` returned 0 and started nothing. Docker's backend log has no line between 22:07 and 22:50. The cause isn't known.

**Decision.**

1. **One clock.** It starts at the first unanswered check, whether that check failed or timed out, and any answer restarts it, including one only a session's hook saw (`engine-seen`). An engine that hasn't answered since its backend started is timed from that start, however its checks fail, so a new backend gets the full limit. At `WEDGE_SECONDS` (20 minutes) Docker is stopped. This reverses the 2026-12-10 amendment's protection for an engine that answered earlier.
2. **A last look.** Before stopping a running backend, the watchdog keeps asking for 60 more seconds, whether the last check failed or timed out. An answer restarts the clock. The look and saving the evidence take minutes, and restarting Docker is what a person does about a hang. So just before the stop it compares Docker's processes and last answer with those the decision was made on. An answer, a new backend, a newly opened window, a backend that has gone while its window stays, or a process list it can't read cancels the stop.
3. **The stop falls back to ending processes.** If Docker's own force stop fails, or leaves Docker running, `taskkill` ends the backend and window processes the decision was made on, with their children, by process ID, leaving out any that have ended since, because Windows reuses the IDs. It looks once more first, so a Docker opened while the stop was running isn't ended. `taskkill` returns 128 when any one of them isn't running, so success means the backend and the window are gone within 60 seconds. If they aren't, ownership, the clock and the first evidence are kept and the next tick tries again. A command's output goes to a file, because `docker desktop`'s plugin held the pipe open after a timeout: the 90-second stop took 142 and 177 seconds on 2026-12-14, close to the tick's 10-minute limit.
4. **`--start` deals with what it finds.** A backend past the limit is stopped and replaced. Otherwise it waits up to 60 seconds for the backend to exit, then starts Docker. A backend still running after that is left alone and the log says so, because it may be starting, or serving other sessions through one slow check. A window with no backend is left alone for its first 10 minutes, since the launch at 22:42 took 9.7 to bring a backend up. An older one is stopped if no backend appears within a minute, and Docker is started again as a session's engine. So if the user is restarting Docker by hand and its backend is away for over a minute while a session wants it, that Docker becomes one the watchdog stops when idle. The tick gives such a window its own 20 minutes, from when it was first seen alone, because restarting Docker can keep the window open while the backend is away.
5. **`--start` isn't dropped, and checks its work.** It waits up to 10 minutes for the lock, the tick task's own limit, and its own task limit goes from 10 to 30 minutes to cover that wait and a repair. **Each machine has to run `register-docker-watchdog.ps1` again for the new limit.** If `docker desktop start` returns 0 and neither a backend nor a window is running, it launches `Docker Desktop.exe` itself. The task runs outside the app's tree, so decision 1 of this ADR holds.
6. **A gap in the ticks restarts the clock.** After more than an hour with no tick the machine probably slept, and nobody was asking the engine, so no silence is counted from before that tick, not even for a backend that never answered. The same goes for a stop that was called off. Ticks under pressure have run up to 45 minutes apart.
7. **The log names the cause,** and a skipped check says how much of the 20 minutes has passed, or why it can't count: `repair: engine check timed out, no answer for 21 minutes; free memory 1148 MB of 32682 MB, free disk 68.0 GB`.

**What still protects a working engine.** If `tasklist` times out too, as in the 2026-11-11 case, or a backend's start time can't be read, nothing is stopped and the clock doesn't start.

**Calibration** (per [ADR-144](144-gate-calibration-pass-3-dimension.md)). The property measured is minutes with no engine answer. The corpus is every run of unanswered checks in ANGSTROM-B's `watchdog.log` from 2026-11-06 to 2026-12-14, 104 in all, measured from the first unanswered check to the last.

| # | Case | Result |
|---|---|---|
| 1 | Known bad: 2026-12-14, 135 and 171 minutes; 2026-12-09, 14 hours | Stopped at 20 minutes |
| 2 | Known good: 71 stalls under 20 minutes | Left alone |
| 3 | Known good: 2026-11-11, a first start with no engine for 7.4 minutes | Left alone, with 12.6 minutes of margin |
| 4 | Known good: 2026-12-14 23:01, a backend nine minutes into its start under an older clock | Left alone, with 11 minutes of margin |
| 5 | Stalls of 20 minutes or more where the engine later answered with no start logged: about 21 of 33, after 20 to 180 minutes | Would have been stopped, unless the last look got an answer |

**The tradeoff is row 5.** Those engines would have come back by themselves, and stopping them ends their containers. The user's sessions get a working engine after about 20 minutes instead of up to 3 hours. The log can't show how many of the 21 the last look would have spared. Named volumes and images survive. The 60-second look and the 60-second wait are judgments, not measurements. The 10 minutes for a window rests on one slow launch, and a window left by a crash blocks a start for that long.

**Alternatives rejected.** A longer limit for an engine that answered before: the stalls that recovered run from 20 to 180 minutes with no gap to put a limit in. Counting checks instead of minutes: ticks ran 5 to 45 minutes apart under pressure. Letting `--start` stop any backend that doesn't answer: one slow check from any session's hook would end every session's containers. Skipping the repair while memory is short: stopping Docker is what frees the WSL VM's memory. For a start that started nothing: running Docker's command again did nothing either, at 22:26, and always launching `Docker Desktop.exe` gives up the normal command's wait for the engine.

## Amendment (2027-01-01): a failed idle stop escalates, and a stop checks WSL

**Closes:** [dev-env#1861](https://github.com/brownm09/dev-env/issues/1861).

**What went wrong.** On ANGSTROM-B, idle stops failed at 2026-12-31 13:27 and 14:11 (`rc=-1`) and at 2027-01-01 04:25 (`rc=1`). Decision 3 said a failed idle stop retries and never escalates. After 04:49 the log went silent for six hours while Docker was up, and `vmmemWSL` held 4.3 GB with the Ubuntu distro Running. The host sat at 84 to 93% memory, which starved the emulator lanes. Three gaps: nothing bounded the retries; a tick that left an idle engine up, or found the lock held, wrote nothing; and no stop checked that Docker's WSL distro had stopped.

**What the log shows.** From 2026-11-06 to 2027-01-01 there were 239 idle stops, 42 with a non-zero `rc`. In 33 of those 42 the next tick found Docker entirely down, so the code rarely meant the stop had failed. When a plain stop was retried on a Docker that stayed up, the second try worked 4 times out of 4 (2026-12-10 15:38, 12-13 22:32, 12-27 22:06, 12-31 11:31). Once, 2026-12-12 12:02 and 12:12, two failed in a row and Docker was down by the next tick.

**Decision.**

1. **An idle stop is judged by Docker's processes.** After `docker desktop stop` the tick waits up to 60 seconds for the backend and window to go. If they've gone, ownership is cleared, whatever the code. If not, a counter in `idle-stop-failures` goes up and the log line says `Docker is still running (failed idle stop N of 2 before a force stop)`.
2. **Escalation.** On a stop tick after `IDLE_STOP_TRIES` (2) such failures, the watchdog saves the evidence and ends Docker the way the wedge repair does: `docker desktop stop --force`, then `taskkill` of the processes the decision was made on. This reverses decision 3's "never escalates". It runs only where a plain idle stop would: `decide()` says stop, which rules out a recent lease, and the leases are read again after the checks. It doesn't run while a container runs, or while Docker's processes can't be read (the kill ends only the processes the decision was made on): then it logs `force stop held` and tries a plain stop again, as the 2-hour hold already allowed. A new start clears the count, so a new engine doesn't inherit it. The wedge repair's "the engine answered meanwhile" check isn't used here, because an idle engine does answer: only the kill step is shared.
3. **WSL after every stop.** After any stop that leaves Docker down (idle, escalated or wedge repair), the watchdog reads `wsl --list --verbose`. If Docker's processes are still gone, it runs `wsl --terminate` on each `docker-desktop*` distro still Running, and logs every distro's state, naming any other distro that keeps WSL's VM up. If a Docker distro is still Running, or the state can't be read, the next tidy tick checks again. Decision 5 holds: never `wsl --shutdown`, and never another distro. Terminating the user's Ubuntu would free the memory, but it isn't Docker's to end.
4. **No silent tick.** A tick that leaves an up, idle engine alone (no session command for 15 minutes) logs why: no session started it, or its backend's process IDs can't be read, so ownership is unknown. The second case is the likely one on 2027-01-01, with memory that high. A tick that finds the lock held logs that too.

**Calibration** (per [ADR-144](144-gate-calibration-pass-3-dimension.md)). The property is consecutive plain idle stops that left Docker running. Corpus: the 42 failed idle stops above.

| # | Case | Result |
|---|---|---|
| 1 | Known good: 33 stops with a non-zero code that had stopped Docker | Not counted as failures, because Docker's processes are gone |
| 2 | Known good: 4 retries that worked on the second plain stop | Never forced |
| 3 | Known good: 2026-12-12, two failures, then Docker went down by itself | Never forced: the next tick tidies rather than stops |
| 4 | Known bad: an idle engine whose stop keeps failing (2027-01-01) | Forced on the third stop tick, at least 10 minutes after the first failure; synthetic in `test_a_failed_idle_stop_escalates_on_the_tick_the_bound_names` |

`IDLE_STOP_TRIES = 2` is a judgment, not a calibrated threshold. It keeps one retry of margin over the worst known-good case, and the log has no run of three failed plain stops on a Docker that stayed up. The 60-second wait is decision 3's existing `EXIT_WAIT_SECONDS`.

**The tradeoffs.** A force stop may end a Docker that was still shutting down slowly. That costs nothing a plain stop wouldn't, since no container runs and no session is using it. Each stop tick can take 60 seconds longer, inside the task's 10-minute limit. A user-started engine left idle now writes a line every tick: about 25 KB a day against the log's 1 MB rotation.

**Alternatives rejected.** `wsl --shutdown` (decision 5). Forcing on the first non-zero code: 33 of 42 had worked. Reusing the wedge repair's `force_stop` unchanged: its answered-meanwhile check would cancel every escalation. Forcing under a running container: the one state where a force stop can lose work.

**What it doesn't fix.** Why `docker desktop stop` fails or times out is still unknown. The watchdog can't release `vmmemWSL` while another distro runs: it names that distro in the log. dev-env#1705, not stopping while a suite that needs Docker waits in the test slot, is still open; it will act through `decide()`, which guards this escalation too.
