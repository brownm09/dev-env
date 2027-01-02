# Kernel memory, leftover processes and when to restart

The owner-facing guidance behind [ADR-185](adr/185-track-kernel-memory-and-advise-restarts.md) and
[dev-env#1845](https://github.com/brownm09/dev-env/issues/1845). The tracker is
`claude/scripts/memory-trend.py`; run `py -3 ~/.claude/scripts/memory-trend.py report` for the
current boot. Measurements are from ANGSTROM-B (32 GB) on 2026-12-31. Text marked *inference* is
reasoning, not a claim a cited page makes.

Terms used in the tracker's output:
- **Pool**: memory the Windows kernel and drivers allocate for themselves (section 1).
- **Commit**: memory promised to all processes, in RAM or the page file, out of the commit limit.
- **Hour-1 baseline**: the first reading at least an hour after boot; growth is measured from it.
- **Hold line**: the memory level (90% used) above which `/workstreams` managers start no new
  sessions. The fewer gigabytes lost to pool and leftovers, the more often managers can start work.

## 1. Is kernel memory only released by a restart?

No, not in general. Windows has two kernel pools: nonpaged pool, which stays in physical memory,
and paged pool, which can be paged out ([Memory pools](https://learn.microsoft.com/en-us/windows/win32/memory/memory-pools)).
Pool in normal use is freed as the objects in it go away: closing processes, handles and files
returns the pool charged for them. Only pool **leaked** by a driver or the kernel stays allocated
until a restart ([Russinovich, *Pushing the Limits of Windows: Paged and Nonpaged Pool*](https://learn.microsoft.com/en-us/archive/blogs/markrussinovich/pushing-the-limits-of-windows-paged-and-nonpaged-pool)).

So pool that rises during heavy work and falls afterwards is not a leak. Microsoft's test for a
leak is the `Pool Nonpaged Bytes` and `Pool Paged Bytes` counters rising steadily over several
hours, sampled every 600 seconds ([Determining whether a leak exists](https://learn.microsoft.com/en-us/windows-hardware/drivers/debugger/determining-whether-a-leak-exists)),
which is what the `ClaudeMemoryTrend` task records. The first hour after boot is warm-up: on
2026-12-31 the pools went from 2.2 GB at 7 minutes to 3.8 GB at 16 minutes combined.

## 2. Other ways to release memory without a restart

| # | Way | What it frees | Source |
|---|---|---|---|
| 1 | Close what holds the memory: leftover `node`, `python` or `claude` processes, extra Android emulators | Their private memory, and the pool charged for their handles | `py -3 ~/.claude/scripts/_reclaim_sweep.py` stops what archived sessions left running ([ADR-188](adr/188-memory-checks-sweep-finished-work.md)); `memory-trend.py report` lists other leftovers; pool charging: Russinovich, above |
| 2 | `wsl --shutdown` | The WSL 2 virtual machine (`vmmem`), which Docker Desktop also runs in. It stops every WSL distribution and every running container, so run it only when no session is using Docker or WSL | [WSL configuration](https://learn.microsoft.com/en-us/windows/wsl/wsl-config) |
| 3 | Cap WSL in `%UserProfile%\.wslconfig`: `[wsl2] memory=8GB`, and `[experimental] autoMemoryReclaim=dropCache` | Stops the VM growing to its default of half of RAM. Takes effect after the next `wsl --shutdown` | [WSL configuration](https://learn.microsoft.com/en-us/windows/wsl/wsl-config); [Docker WSL best practices](https://docs.docker.com/desktop/features/wsl/best-practices/) |
| 4 | Restart or disable the device whose driver holds the pool: `pnputil /restart-device <instance ID>` (elevated); `pnputil /enum-devices /drivers` lists each device's instance ID with its driver files, so match the driver section 3 found | *Inference:* that driver's pool, if it frees it on removal; leaked blocks may stay | [PnPUtil command syntax](https://learn.microsoft.com/en-us/windows-hardware/drivers/devtest/pnputil-command-syntax) |
| 5 | Update or remove the leaking driver | The leak itself, for good | Find it first: section 3 |

RAMMap's *Empty* commands ([RAMMap](https://learn.microsoft.com/en-us/sysinternals/downloads/rammap))
trim process working sets and the standby cache. *Inference:* neither touches pool, and standby
cache is memory Windows hands out first anyway, so they don't raise what a manager can start.

## 3. Finding a leaking driver

When `memory-trend.py report` says `Restart advised`, find the owner before restarting, so the
restart is the last one it causes:

1. Install the [Windows Driver Kit](https://learn.microsoft.com/en-us/windows-hardware/drivers/download-the-wdk);
   PoolMon is in its `Tools\Other` folder ([PoolMon](https://learn.microsoft.com/en-us/windows-hardware/drivers/devtest/poolmon)).
2. The tracker's log has already shown growth over hours; PoolMon now names its source. Run
   `poolmon` in an elevated terminal (no Microsoft page says whether it needs elevation, so run it
   elevated), press `P` for the pool type and `B` to sort by bytes, and copy the top rows into a
   text file. Do it again 30 minutes later and compare the two
   ([Using PoolMon to find a kernel-mode memory leak](https://learn.microsoft.com/en-us/windows-hardware/drivers/debugger/using-poolmon-to-find-a-kernel-mode-memory-leak)).
3. The tag whose bytes keep rising is the leak. Find its driver with
   `findstr /s /m <tag> C:\Windows\System32\drivers\*.sys`, then update or remove that driver.

## 4. When, and how often, to restart

- **Restart when the report says `Restart advised`**: pool has grown 1/16 of RAM or more (2 GB on
  32 GB) since an hour after boot. On 32 GB that is about the room between a fresh boot (about 83% used) and the 90%
  hold line, so a restart then wins back most of the room managers start work in. The figure is
  not yet calibrated (ADR-185), so treat it as a prompt to look, not a rule.
- **Until the log shows a trend, also restart about once a week**, at a quiet time, whichever
  comes first. *Heuristic:* the log will replace this once it has a few boots in it; if pool stays
  flat across a week, restarts buy nothing and can be rarer.
- **How:** Start → Power → Restart, or `shutdown /r /t 0`. **Use Restart, not Shut down.** With Fast Startup on, Shut down hibernates the kernel session
  and its drivers instead of closing them, so leaked pool survives; Restart does a full boot
  ([Fast Startup](https://learn.microsoft.com/en-us/troubleshoot/windows-client/setup-upgrade-and-drivers/fast-startup-causes-system-hibernation-shutdown-fail),
  a Windows 10 page).
- Restart between work, not during it: the `/workstreams` drain stops new starts first.

## 5. What to turn off

Largest consumers on 2026-12-31 at 10:52 (private memory, all processes of each name):

| # | Process | Memory | What to do |
|---|---|---|---|
| 1 | `claude` (30 processes) | 6.6 GB | Archive finished sessions (`/housekeeping`); each open session keeps its processes. |
| 2 | `node` (17) | 5.5 GB | Most is test runs and `npm ci`; a `node` alive for hours after its session is a leftover (the report names it). Before closing a leftover, check what it is with the command the report prints (its command line and parent process); a `claude` process may be a live session, so archive its session instead of killing it. |
| 3 | `qemu-system-x86_64-headless` (3) | 5.2 GB | Android emulators. Keep at most one running and shut it down after a check (win11-init-tools `apps/AndroidEmulator/README.md`). |
| 4 | `python` (7) | 2.6 GB | Mostly a Whisper speech-to-text transcription job; run it when managers are idle. |
| 5 | `MsMpEng` (Defender) | 0.9 GB | Leave on. Microsoft's performance mode only applies on a Dev Drive and does not address Defender's memory use ([performance mode](https://learn.microsoft.com/en-us/defender-endpoint/microsoft-defender-endpoint-antivirus-performance-mode)), and every exclusion is a protection gap ([exclusions](https://learn.microsoft.com/en-us/defender-endpoint/microsoft-defender-antivirus-exclusions-overview)). |

Apps that start at sign-in, each worth turning off in Settings → Apps → Startup if you don't need
it all day: Steam, Discord, Spotify, Teams, JDownloader 2, Ollama, Box, Logi Download Assistant.
Each is small alone (about 100 to 150 MB), but together they are roughly 1 GB.

Services: Microsoft's only published list ([Guidance on disabling system services on Windows
Server](https://learn.microsoft.com/en-us/windows-server/security/windows-services/security-guidelines-for-disabling-system-services-in-windows-server))
is security guidance for Windows Server 2016, not memory guidance for Windows 11. From it:

| # | Service | State here | Advice |
|---|---|---|---|
| 1 | Print Spooler (`Spooler`) | running | Safe to disable if you never print; printing stops. |
| 2 | Xbox services (`XblAuthManager`, `XblGameSave`) | stopped, manual | Already off. |
| 3 | SysMain, Connected User Experiences and Telemetry (`DiagTrack`) | running | Microsoft gives no guidance and recommends keeping the default; leave them. |
| 4 | Windows Search (`WSearch`) | running | Keep it, but exclude `~/Git` and `node_modules` from indexing (Settings → Privacy & security → Searching Windows); Microsoft notes trouble above 400,000 indexed items ([Windows Search performance](https://learn.microsoft.com/en-us/troubleshoot/windows-client/shell-experience/windows-search-performance-issues)). |

*Inference:* none of these services is known to grow kernel pool, so they save little; the large
wins are the first four rows of the process table.
