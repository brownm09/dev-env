---
name: workstreams
description: Run a long-lived manager session that drives several workstreams through child sessions. Keeps one workstream file on disk (each stream's issues, session, state and queue) that survives compaction and answers "is #N in any workstream?", reports status in one fixed shape (a numbered table, then Waiting on you, then Not started), queues starts the app refuses in event turns and runs them at the user's next turn without asking, and sweeps the session family (start what's ready, route what waits on the user, offer to archive what's finished). Pauses and resumes streams on the user's word, and drains a manager (finish what's running, start nothing, then hand over) on the user's word. Orders starts by priority when resources are short (0 shared and first in, first out, every other value unique, across streams and managers), and reloads a merged change to the skill at once. Hands the manager role to a successor session when the user asks, re-homing unfinished children under it as continuations. Invoke as /workstreams [init <slug> | status | find <#N> | sweep [--dry-run] | pause [<row>... | all] | resume [<row>... | all] | drain | handover].
argument-hint: "[init <slug> | status | find <#N> | sweep [--dry-run] | pause [<row>... | all] | resume [<row>... | all] | drain | handover]"
allowed-tools: Bash Read Write Edit Grep Glob AskUserQuestion ToolSearch SendMessage mcp__ccd_session_mgmt__send_message mcp__ccd_session__start_session mcp__ccd_session__dismiss_task mcp__ccd_session_mgmt__list_sessions mcp__ccd_session_mgmt__get_session mcp__ccd_session_mgmt__list_events mcp__ccd_session_mgmt__archive_session mcp__ccd_session_mgmt__detach_session mcp__ccd_sidebar__set_pinned mcp__ccd_session_mgmt__set_session_title mcp__ccd_session_mgmt__stop_session mcp__ccd_session_mgmt__set_session_model mcp__scheduled-tasks__list_scheduled_tasks mcp__scheduled-tasks__update_scheduled_task mcp__terminal__run_in_terminal mcp__terminal__read_terminal SendUserFile
---

A manager session starts child sessions, one per workstream, and stays with the user while they
run. Without a shared protocol it rebuilds its picture after every compaction, reports status in a
new shape each time, and asks before starting work the user already asked for
([dev-env#1638](https://github.com/brownm09/dev-env/issues/1638),
[dev-env#1640](https://github.com/brownm09/dev-env/issues/1640), [ADR-179](../../../docs/adr/179-workstream-manager-skill.md)).
This skill fixes all three: **the file is the state, the report has one shape, and a requested
start is never a question.**

| # | Argument | What it does |
|---|---|---|
| 1 | `init <slug>` | Creates the workstream file (Step 1) from what the user asked for |
| 2 | `status` (or none) | Prints the status report from the file (Step 4) |
| 3 | `find <#N>` | Answers "is #N in any workstream?" from the files alone (Step 3) |
| 4 | `sweep [--dry-run]` | Starts what's ready, routes what waits on the user, offers to archive (Step 6) |
| 5 | `handover` | Hands the manager role to a successor session (Step 7) |
| 6 | `pause [<row>... \| all]` | Holds the named streams, or every stream, and tells their running children where to stop (Step 6, *Pause and resume*) |
| 7 | `resume [<row>... \| all]` | Lifts the hold and starts every ready item of those streams at once (Step 6, *Pause and resume*) |
| 8 | `drain` | Starts nothing new, lets each running child finish its current item through merge and post-merge, waits until no `/workstreams` change is in flight, then hands over (Step 6, *Drain*) |

Once a session has run `init`, it follows Steps 2, 5 and 6 while the file's `Manager` is this
session, invoked or not, opens every reply to a message the owner typed with the Step 4 report
(Step 4, *Status first*), and follows Step 7 when its trigger fires. Once Step 7 finishes (its step 8),
those duties end: it only passes reports on to the successor. A manager that finds another
session named in the file's `Manager:` line, or gets a successor's "Taking over the hand-over"
message, stops at once and writes nothing (Step 7, *When the hand-over doesn't finish cleanly*).
The session tools (`start_session`, `list_sessions`,
`get_session`, `list_events`, `dismiss_task`, `archive_session`, `detach_session`, `SendMessage`,
and for Step 7 `set_pinned`, `set_session_title`, `stop_session`, `list_scheduled_tasks`,
`update_scheduled_task`; for a user's step
`run_in_terminal`, `read_terminal`) are usually deferred: load them once with `ToolSearch` (`select:` and the names, in
one call).

## Step 1 — The workstream file

**Location:** `~/.claude/workstreams/<slug>.md`,
one file per manager, `<slug>` a short name such as `lifting-logbook`. It is machine-local: a
manager runs on one machine, and the file is never committed (it holds session ids). Create the
directory if it is missing. Put the path in every child's brief, so a fresh session, or this one
after a compaction, finds it without a transcript.

**Format.** Exactly these sections, in this order. Write every issue and PR as `<repo>#<N>` (the
repo's short name: `lifting-logbook#1785`, `dev-env#1491`), never a bare `#N`, so one grep answers
for every repo. Write session ids in full. Row numbers are permanent: a new stream is appended, a
finished one keeps its number with state `done`.

```markdown
# Workstreams: lifting-logbook

Manager: local_00000000-0000-0000-0000-000000000001 · Previous manager: none · Folder: ~/Git/lifting-logbook · Updated: 2026-12-12 15:40
Config: dev-env 598e694 · checked 2026-12-23
Archive check: 2026-12-12 09:00 · merged since: 5
Repos: lifting-logbook = merickvaughn/lifting-logbook
Standing requests (the user's words, dated):
- 2026-12-11 (owner message 00000000-0000-0000-0000-0000000000aa): "Start anything that's ready to be started and route me to any approvals."

## Streams

| # | Priority | Stream | State | Session | Open PR | Waiting on | Next | Issues |
|---|---|---|---|---|---|---|---|---|
| 1 | 3 | Dark mode, web | done | dark-mode-web (local_00000000-0000-0000-0000-000000000002) | none | nothing | none | lifting-logbook#1801 lifting-logbook#1803 |
| 2 | 2 | Grouping | waiting on you | grouping (local_00000000-0000-0000-0000-000000000003) | lifting-logbook#1847 | your sign-off: https://github.com/merickvaughn/lifting-logbook/pull/1847#issuecomment-1 | lifting-logbook#1745 | lifting-logbook#1744 lifting-logbook#1745 lifting-logbook#1746 lifting-logbook#1736 lifting-logbook#1847 |
| 3 | 0 mobile | Body measurements | running | body-meas (local_00000000-0000-0000-0000-000000000004) | none | nothing | lifting-logbook#1866 | lifting-logbook#1853 lifting-logbook#1864 lifting-logbook#1865 lifting-logbook#1866 lifting-logbook#1867 |
| 4 | 1 | Sleep import | waiting on you | sleep-import (local_00000000-0000-0000-0000-000000000005) | none | your deploy approval: https://github.com/merickvaughn/lifting-logbook/actions/runs/1 | none | lifting-logbook#1878 lifting-logbook#1880 |

## Queue

| # | Priority | Stream row | Title | Brief | After | Queued |
|---|---|---|---|---|---|---|
| 1 |  | 3 | Body measurements, part 2 | lifting-logbook#1866: build the measurement chart … (full brief, or the path of a file holding it) | PR lifting-logbook#1865 merged | 2026-12-12 15:31, event turn, start refused; card task_00000001 |

## Not started

| # | Stream | Issues | Why it waits | Brief |
|---|---|---|---|---|
| 1 | Diet and training phases | lifting-logbook#1560 lifting-logbook#1562 lifting-logbook#1563 | row 3 touches the same screens | none yet |

## Log

- 2026-12-12 15:40 row 2: PR lifting-logbook#1847 green; waiting on your sign-off.
- 2026-12-12 15:31 queued row 3 part 2 (start refused in an event turn).
```

**State** is one of `running`, `waiting on you`, `waiting on CI`, `queued`, `held`, `blocked`,
`done`; a stream with a session at work is `running` even when its next part is queued, and one
whose session has stopped with its next item in the Queue is `queued`. A continuation started to
wait for a child's hand-over note (Step 7, case 3) counts as at work: the stream is `running`.
`held` means the user
paused it (Step 6, *Pause and resume*), whether or not its child is still reaching its stop point,
and its Waiting on cell starts `paused by you <date>; was: `, followed by what it read before. **Session** is the stream's
latest session, at work or stopped; when its next item starts in a new session, replace the cell
and log the old id. Mark a session briefed to carry on to the stream's next item itself with
`carries on` after its id, so a later reader knows its merge doesn't end it (Step 5). **Waiting on** names who and what, with a link when the user must act. **Next** is the
first item the stream has not started, or `none`. **Issues** lists every issue and PR the stream
covers, finished ones included. **After** is the condition a queued start waits for, or `none`: write it as a PR and its
state (`PR lifting-logbook#1865 merged`), checked with `gh pr view <N> --repo <owner>/<name> --json
state`, or as a session and its state, checked with `list_sessions`, or, for a continuation, as
`hand-over note from <session id>`, met when that session's message with the note's path arrives.
The Queue and Not started rows hold the whole brief, or a path to a file holding it, because after
a compaction nothing else will: the full `start_session` prompt, Step 5's lines included, so a
queued start runs without another read. **Repos** maps each short repo name to its `owner/name`,
for `gh` calls. **Priority** (the owner, 2026-12-27,
[dev-env#1811](https://github.com/brownm09/dev-env/issues/1811)) decides who starts first when
resources are short (Step 6, *Priority when resources are short*). Lower starts first. **0 is
reserved** for what the owner wants done at once: it is the only value that can be shared, and
items at 0 start first in, first out, by the time in their Queued cell. **Every other value is
unique** among the streams that are not `done` (a done stream frees its number). Two rules set
0, and both share it first in, first out: a stream or item that changes workstream managers (this
skill, its scripts, ADR-179, or the rules on coordinating sessions), and **mobile work**, a stream
whose work is the Android or iOS app, labelled `0 mobile` in its Priority cell (the owner,
2026-12-27, [dev-env#1818](https://github.com/brownm09/dev-env/issues/1818)). The manager sets the rest from the owner's
order, else the file's row order, and asks only when the owner names a priority that is taken (a
listable choice: which stream moves). A Queue row's Priority is blank, meaning its stream's, or
its own value, unique like a stream's. Run `py -3 ~/.claude/scripts/workstream-priority.py check
<file>` after changing any priority; it names every duplicate and a `mobile` label on a priority
other than 0, and a file it refuses is fixed before the next start. **The manager's own priority**,
across managers, is in the machine-wide registry `~/.claude/workstreams/managers.json`, with the
same rule (only 0 shared). A manager registers at `init`, and an older one at its next write:
`py -3 ~/.claude/scripts/workstream-priority.py register <slug> <priority>`, which refuses a
non-zero value another manager holds (an entry whose file is gone holds nothing). The owner's order
sets it; without one, the manager takes the lowest free number above the registry's highest. A
manager whose streams are mostly mobile work needs no lower number for them: its mobile items are
already 0, which starts ahead of every manager's priority. A hand-over keeps the slug, so
the successor keeps the entry; a manager whose role ends with no successor runs `unregister <slug>`
before it is archived. **Config** is the short sha of the dev-env commit this manager loaded its skill
and rules from: the canonical checkout's `HEAD`, which `~/.claude` links to
(`git -C ~/Git/dev-env rev-parse --short HEAD`), written when it starts, followed by
`· checked <YYYY-MM-DD>` for Step 7's daily config check. A file with no `Config` line gets one
at its next write, and the check skips that time. **Archive check** is when the manager last
checked its family for sessions to archive (the sweep's step 4, or `/housekeeping` on the family),
then `· merged since: <N>`, the number of PRs this manager's family (it and its descendants) has
merged since then. A merge counts once, in the same write as the Log line that records it, a line
that names the PR as `<repo>#<N>` and says it merged: that Log line is the record that it was
counted, so a merge already in the Log is never added again. Set the time and reset the count to 0
when that check runs. A file without the line, or with the older `· finished since: <N>` form, gets
the current one at its next write (a status refresh included): the time it already had, else `none`
(shown as "since no recorded check"), and the count of the Log's merge lines newer than that time
(every one, for `none`) ([dev-env#1802](https://github.com/brownm09/dev-env/issues/1802); the
count is the one [dev-env#1775](https://github.com/brownm09/dev-env/issues/1775)'s rule reads).
**Draining**, a header line present only while
the manager drains (Step 6, *Drain*), sits under `Config`: `Draining: <date> (owner message <event
uuid>): "<their words>"`. **Previous manager** lists every session that
held the role before this one, comma-separated and newest last, each marked `(archived)` once it
is archived (Step 7), or `none`. Never shorten the list when rewriting the header. A file written in an older shape is rewritten into this one at its next write. **The nightly archive sweep** (the `workstreams-archive-sweep` routine, daily at 04:15) archives
this manager's finished descendants only when a standing request asks for it **and names the
owner's own event it came from**, so the routine can check that the owner gave it in this session.
Write every standing request only from the owner's own words in this session, quoting them, in
one of two forms: a message the owner typed, `<date> (owner message <event uuid>): "<their
words>"` as in the example above, or the owner's answer to this session's `AskUserQuestion`,
`<date> (owner answer <event uuid>): "<their answer>"`, the uuid being the event that carries the
answer ([dev-env#1847](https://github.com/brownm09/dev-env/issues/1847)). `list_events` shows no
event ids: get the uuid and date with `py -3 ~/.claude/scripts/housekeeping.py verify-request
--session <this session's id> --find '<a short phrase of their words, without an apostrophe>'`,
which lists only this session's own typed messages and `AskUserQuestion` answers holding it, in
any case or spacing (`get_session self` gives the id; the `date` is the event's local date).
Record the `event` and `date` of the one that carries the request; with no match, nothing is
recorded and the owner is asked to repeat it. An answer counts only when the question itself asked
whether to archive finished sessions on future runs without asking first, since the sweep judges
the answer with its question. A request relayed or quoted by another session never counts, in
either form, and `--find` never returns one: to act on one, ask the owner in this session. A line without a uuid (an older file) is
rewritten with the uuid `--find` gives, or when the owner next repeats the request; until then the
sweep can't trace it. Any condition the request adds also applies. Without one, or when
the routine can't verify that event, the sweep only checks, asks for missing stubs and reports. It archives only sessions whose every criterion is confirmed, never a pinned,
busy or current manager session, and logs every decision to
`~/.claude/workstreams/archive-audit.jsonl`
([dev-env#1735](https://github.com/brownm09/dev-env/issues/1735)). Its report is
`~/.claude/workstreams/<slug>.sweeps/<date>.md`, plus a message to the manager. The Log is newest first, one line per change; trim lines older than
a week. Bump `Updated` with the local time (`date +"%Y-%m-%d %H:%M"`) on every write, and take
every other time the file records (a Queued cell, a Log line) from the same command run at that
write, never from memory: priority-0 starts go in Queued-time order (dev-env#1643).

## Step 2 — When the file is written

Write the file **before** replying, so nothing exists only in a reply that compaction will
summarize away:

1. After each child report (apply its row line, Step 5).
2. After each start, including a queued start that ran.
3. After each merge (the stream's `Open PR`, `State` and `Next`).
4. When the user changes the order, adds, drops or holds a stream, or makes a standing request
   (quote it, dated).
5. Before an expected compaction: when `turn-count-hook.py` prints a context-growth warning or a
   `[journal-stub]` nudge, and before any long tool output.
6. After a compaction, **read the file first** and trust it over the summary.

The manager is the only writer. Children report; they never edit the file, so two writers never
race.

## Step 3 — "Is #N in any workstream?"

Answer whether it is in a stream from the files alone, with no transcript search. Run one grep:
the repo-qualified form when the user names the repo, the bare form otherwise:

```bash
grep -n -E "lifting-logbook#1866([^0-9]|$)" ~/.claude/workstreams/*.md
grep -n -E "#1866([^0-9]|$)" ~/.claude/workstreams/*.md
```

Worked example against the file in Step 1:

- `#1866` matches Streams row 3 and Queue row 1: "Yes: row 3, Body measurements, running; its
  part 2 is queued to start."
- `#186` matches nothing, though `#1866` is in the file: the `([^0-9]|$)` boundary stops a prefix
  match. Answer "No, it is in no workstream."
- `#1562` matches Not started row 1: "Not started yet: Diet and training phases, waiting on row 3."
- A bare `#N` matching more than one repo: list each match with its repo, and ask nothing.
- A match only in the Log means the issue was in a stream once: say which stream and why it left,
  and check the issue's own state (`gh issue view <N> --repo <owner>/<repo> --json state`, the
  owner from the file's Repos line).
- A match in another manager's file names that manager.

A "no" is just the answer; add the issue to a stream only if the user asks.

## Step 4 — The status report

**Status first: every reply to a message the owner typed opens with this report, then answers
the message** (the owner, 2026-12-31, "For any typed message, prepend your response with the
result of `/workstreams status`";
[dev-env#1853](https://github.com/brownm09/dev-env/issues/1853)). It holds while the file's
`Manager:` line names this session, whatever the message asks, even "?", and the report is the
whole one below, refresh included. A turn that another session's message or an automated event
began (a child's report, a `<side-sessions-event>`, a CI event, a scheduled trigger) is not a
typed message and keeps its short reply, and neither is the owner's answer to a dialog, which
continues the same turn. The order: the refresh applies whatever the message
asks that changes the file (a pause, a drop, a new item), so the report shows it; then the
whole report, its lines above the table and items 1 to 4; then the answer to the message,
saying what was done; then, last, the
report's dialogs (item 2) and any the answer needs, so no dialog cuts the answer off. A due
archive check (the Archive check line below) runs after the answer, and its question is one of
those last dialogs. An entry the owner answered "Hold" or "Not now" in this session stays a list
line, not a dialog, until its state changes or the owner asks for status, so a typed message
never repeats a question they just put off. A message that only asks for status gets one report,
not two.

Every status answer ("Status?", "Workstream progress?") has this shape. First refresh: run
`list_sessions {"linked": true}`, check each open PR's state, read each wait the manager acts
on itself (item 2, step a: an escalation, a deployment), apply any change to the file
(Step 2), then build the report from the file, never from memory. If any part of the refresh
can't run, say which above the table ("PR states as of <Updated>:"). If this turn started queued items (Step 6), they are already
running and show so. When the nightly archive sweep has messaged a summary since the last
report, add its Log line and print "Archived overnight: …" and "Kept: …" (with each reason, from
its report file) after the lists below. After a hand-over, the children still nested under the
previous manager aren't in this session's linked list: read each row's session with `get_session`
by the id in the file. A "Queued to start at your next message" line goes above the table. The refresh also runs Step 7's config check; if it finds a change, it
reloads the changed files at once (Step 7, *Propagating a change to every manager*) and puts
"Reloaded: <commit lines>" above the table. While
the file has a `Draining:` line, the refresh also runs the drain check (Step 6, *Drain*) and puts
its line above the table.

Six more lines go above the table, after any of those, on every report
([dev-env#1802](https://github.com/brownm09/dev-env/issues/1802), the Reclaim line dev-env#1881,
the Kernel line dev-env#1845, the Throughput line dev-env#1867,
the last dev-env#1811):

- **Host:** memory in use (percent, and GB free of the total), free disk on the drive holding
  `~` (where `~/.claude` and the repos live), the hold line in force, and whether starts are held:
  `Host: memory 81.7% used (5.8 GB free of 31.9 GB) · C: 54 GB free · hold line 90% memory (interim,
  dev-env#1794) · starts not held`. **The hold line in force is 90% memory**, an interim figure
  until [dev-env#1794](https://github.com/brownm09/dev-env/issues/1794) settles the threshold; the
  change that settles it replaces this number and the examples here, so use the number written
  here and never look the issue up. The line ends one of three ways, and only the memory reading
  decides which, judged on the one-decimal figure printed (90.0% is at the line, 90.1% above it):
  `· starts held` when memory is above the hold line (Step 6, *Priority when resources are
  short*), `· starts not held` when it is at or under it, and `· starts unknown` when memory is
  unread (below), which holds starts as `· starts held` does until a later read succeeds. An app
  refusal (`5 working`, `10 per message`) never changes the ending: it is not a host reading, and
  it shows in the refused row's Queued cell instead. A child's wait for the test slot happens
  inside that child and shows nowhere here. Run the next bullet's sweep first, though its
  line prints second, so the reading already counts what it gave back. Then read
  memory with one command and disk with another. On Windows, memory:
  `powershell -NoProfile -Command '$o=Get-CimInstance Win32_OperatingSystem; "{0:N1}% used, {1:N1} GB free of {2:N1} GB" -f (100-100*$o.FreePhysicalMemory/$o.TotalVisibleMemorySize), ($o.FreePhysicalMemory/1MB), ($o.TotalVisibleMemorySize/1MB)'`;
  disk: `powershell -NoProfile -Command '$d=Get-PSDrive ($HOME.Substring(0,1)); "{0}: {1:N0} GB free" -f $d.Name, ($d.Free/1GB)'`.
  Elsewhere (a cloud session), memory: `free -b`, whose `Mem:` row gives used percent as
  `100*(1-available/total)`, rounded to one decimal, and GB free of the total as `available` and
  `total` divided by 1024³ (the Windows command's GB); disk: `df -Pk ~`,
  whose `Available` column is free KB. When a command fails, replace only the figure it reads
  with `<memory or disk> unread (<what failed>)` and print the rest as usual; when memory is
  unread, end with `· starts unknown`, since the hold can't be judged:
  `Host: memory unread (Get-CimInstance: access denied) · C: 54 GB free · hold line 90% memory
  (interim, dev-env#1794) · starts unknown`. Disk unread leaves the ending to memory:
  `Host: memory 81.7% used (5.8 GB free of 31.9 GB) · disk unread (Get-PSDrive: drive not found) ·
  hold line 90% memory (interim, dev-env#1794) · starts not held`. Go on with the report: an
  unread figure never blocks it.
- **Reclaim** (on the line under Host): what the sweep before this memory reading gave back
  ([dev-env#1881](https://github.com/brownm09/dev-env/issues/1881),
  [ADR-188](../../../docs/adr/188-memory-checks-sweep-finished-work.md)). Print what
  `py -3 ~/.claude/scripts/_reclaim_sweep.py --caller workstreams` prints, unchanged:
  `Reclaim (swept 10:05): gave back nothing this time (last: 1.5 GB at 2027-01-02 09:10)`. It stops
  development processes left by archived sessions, and only reports what a session that isn't
  archived holds: archiving is the owner's, so an idle session it counts is a candidate for the archive
  check, never one to archive for its memory. A sweep under 2 minutes old is reused. `not swept
  (<why>)` or `off` never holds a start, and the memory reading still counts; `not swept` at two reports in a row: read
  `reclaim-sweep-errors.log` in `Documents\LOGS`.
- **Kernel** (on the line under Reclaim): memory a restart gives back, so chronic loss shows before
  it throttles starts ([dev-env#1845](https://github.com/brownm09/dev-env/issues/1845),
  [ADR-185](../../../docs/adr/185-track-kernel-memory-and-advise-restarts.md)). Print what
  `py -3 ~/.claude/scripts/memory-trend.py status` prints, unchanged: kernel pool, growth since
  the hour-1 baseline, commit, uptime, any leftover processes, and whether a restart is advised:
  `Kernel: pool 1.0 GB nonpaged + 2.6 GB paged (+0.3 GB since the hour-1 baseline) · commit 28.0 GB
  of 65.1 GB · up 21.0 h · restart not advised (advisory, dev-env#1845)`. When it says `restart
  advised` or names leftover processes, add one line to *Waiting on you* with the
  `memory-trend.py report` command. Its thresholds are uncalibrated, so the line never holds a
  start: only the Host line's memory reading does.
- **Throughput** (on the line under Kernel): stalls that slow the children down, each with a cause
  and a fix ([dev-env#1867](https://github.com/brownm09/dev-env/issues/1867),
  [ADR-187](../../../docs/adr/187-throughput-watchdog.md)). Write what `list_sessions {"linked":
  true}` returned to a scratch file and print what
  `py -3 ~/.claude/scripts/throughput-check.py status --sessions <that file>` prints, unchanged:
  `Throughput: no stalls seen · CPU 45%, memory 81.2% · emulators 5554 1.3 cores, 5556 0.8 cores
  (advisory, dev-env#1867)`. It reads host CPU and memory, the emulators and adb, Docker, the
  merge queues and CI and Deploy runs of the file's repos, and the sessions; the
  `ClaudeThroughputCheck` task logs a reading every 10 minutes, so a host, emulator or Docker stall
  counts only once two readings 8 or more minutes apart agree. A reading under 5 minutes old is
  reused, shown as `Throughput (as of 14:04): …`. A line that opens `STALE:` means the task has
  logged nothing for 25 minutes: run the register command it names, then `status` for a live
  reading, even on a report turn. A source it couldn't read shows as `<source> unread (<why>)`, and
  `host not read, so stalls unknown` means no verdict at all; when the host stays unread at two
  refreshes in a row, read `throughput-check-errors.log` beside the log and check the host
  yourself (`Get-Counter '\Processor(_Total)\% Processor Time'` and free memory). A repo's merge
  queue or runs unread twice in a row: check `gh auth status` and the GraphQL rate limit, and read
  that repo's queue and runs by hand until it reads again. On a turn a child's report began, run
  `throughput-check.py latest` instead (no external calls) and act on any stall the last report
  didn't show. *Advisory* means the line never holds a start; each stall still gets its action.
  **The manager acts on each stall**, by `py -3 ~/.claude/scripts/throughput-check.py report`
  (`throughput-check.py report --latest` on a report turn), saying in the Log what it did. Work
  through them in this order, since the first ones free the most for the rest: emulator and adb,
  host, Docker, merge queue and CI, quiet sessions, then Deploy gates.
  - **An emulator spinning:** if no child holds its lane, cold-reboot it (stop it, start it with
    `-no-snapshot-load`; boot commands in win11-init-tools
    [`apps/AndroidEmulator/README.md`](https://github.com/brownm09/win11-init-tools/blob/main/apps/AndroidEmulator/README.md));
    if one does, tell that child and reboot it when the lane is released.
  - **adb not answering:** when no child is mid-step on a lane, `adb kill-server`, then
    `adb start-server`, and tell each lane holder to set its port forwards again.
  - **Host CPU or memory:** ask the named session what the process is, and to stop or cap it if
    its work can spare it (a full suite through `test-slot.py`, `--concurrency=1`). Stop a process
    yourself only when it runs from a finished or archived session's worktree.
  - **A quiet session:** read its `list_events`; message it, or list it under *Waiting on you* if it
    failed.
  - **A merge-queue drop or unmergeable entry:** if GitHub's reason says it was removed by hand,
    ask the owner before re-queueing. Otherwise tell the PR's session (the family session whose
    `prNumber` in `list_sessions` matches) to merge `origin/main`, fix
    the conflict or check, and re-queue; with no session, do it yourself. **A stuck head or a long
    CI run:** read the run's job step statuses and re-run a runner fault.
  - **A Deploy run at a gate:** a *Waiting on you* entry with its run link, unless the project's
    rules let the manager approve it. A run marked `(superseded)` has a newer run of the same
    workflow: never approve it and give it no *Waiting on you* entry; the newer run gets its own
    finding once it waits.
  - **Docker not answering:** the global `CLAUDE.md` Docker recovery.
  A stall the fix can't clear, or one that needs the owner, goes under *Waiting on you*. Like the
  Kernel line, it never holds a start.
- **Archive check:** the count from the file's `Archive check:` line (Step 1), after the refresh
  has added each family PR that a report, or `gh pr view <N> --json state` for a family session's
  `prNumber` in `list_sessions`, shows `MERGED` and the Log doesn't yet record as merged (writing
  that Log line in the same write), but never one merged
  before the Log's oldest line, since the week-long Log trim may have removed the line that
  counted it, and
  whether a check is due: `Archive check: 3 PRs merged since 2026-12-12 09:00 · not due`. It
  is due once the count reaches the manager's slot count, the number of child sessions that can
  work at once (the app's limit of 5, Step 6's refused-start table row 3): the owner's 2026-12-26
  rule, which replaced their 2026-12-23 "every five finished children"
  ([dev-env#1775](https://github.com/brownm09/dev-env/issues/1775)). The line then ends `· due`,
  and **the manager runs the check without being asked**, in the same turn, once the report is
  printed: the sweep's steps 4 and 5 (Step 6), whose step 5 asks before archiving anything and
  then clears what each archived session left on disk. *Waiting on you* lists it as "Archive
  check: <N> PRs merged since <time>, running now (asked below)". The status report itself never
  runs `housekeeping.py`: outside a due check, the full check runs only when the user asks for it
  (`sweep`, `/housekeeping`). The nightly `workstreams-archive-sweep` routine (Step 1) stays as
  the backstop for a manager that misses a due check.
- **Priority:** this manager's global priority from `py -3 ~/.claude/scripts/workstream-priority.py
  managers` and the managers ahead of it, then, only while starts are held, the start order of the
  Queue: `Priority: this manager 2 (ahead: lifting-logbook-lg 1) · Queue order: 0 row 8, 1 row 3`. An
  unregistered manager says `Priority: not registered (registering at this write)` and registers
  (Step 1); a file `check` refuses says what it refused, and the manager fixes it in this write.

1. **The streams, grouped by state**, one row per stream that is not `done`, keeping file row
   numbers: `# | Priority | Stream | State | Open PR | Waiting on | Next`. Each group is its own
   table under a bold label line, `**Streams: <group>**`, and the groups come in this order
   (the owner, 2027-01-01, "group work items by status";
   [dev-env#1869](https://github.com/brownm09/dev-env/issues/1869)). A group with no rows is
   left out. Within a group, rows keep file order and their permanent numbers, so the numbers
   skip: never renumber them.

   | # | Group | States |
   |---|---|---|
   | 1 | waiting on you | `waiting on you` |
   | 2 | running | `running` |
   | 3 | waiting on CI | `waiting on CI` |
   | 4 | queued or held | `queued`, `held` |
   | 5 | blocked | `blocked` |
   | 6 | none: not in the table | `done` (the `Done: rows …` line, item 4) |

   A child's wait for the test slot shows nowhere (Host line above), so no group holds it.
   Wherever this skill says "the table", it means these group tables together, and a line
   "above the table" goes above the first group, never between groups.
   Link each stream to its session as `[Stream](#<session id>)` (the full id, which starts with
   `local_`) and each PR by its full URL. A wait on CI goes in the table only.
2. **Waiting on you**: a numbered list, one entry per thing only the user can do (a sign-off, a
   deploy approval, a decision, a session in `needs_input` or `failed`, a Switchyard approval or
   escalation), each leading with where the user acts (dev-env#1697, dev-env#1739):
   - **Session first.** When a session holds the wait, its link `[Stream](#local_<full id>)` comes
     first, before any PR, issue or readout URL. Only when no session holds it, or that session is
     archived, does the PR or readout URL lead.
   - **A deploy** links its run directly (`https://github.com/<owner>/<repo>/actions/runs/<id>`),
     with no session link. When several deploys are queued, link the one blocking the rest and name
     the others as behind it.
   - **A Switchyard escalation** gives its `switchyard answer` command with the ids filled in, one
     command per option the user can pick, led by its run's PR URL (else the escalation and run
     ids). Copy every `switchyard` command's form (answer, status, resume) from the escalation or
     `switchyard --help`; never compose one from memory. The entry says "asked below; I run the one you pick" ("not asked:
     dry run" under `sweep --dry-run`), so the user doesn't run one too.

   A pending question is copied verbatim with its options (read it
   with `get_session`, or the child's last report), so the user can decide from the report and
   answer in the session (global *User-Actionable References*; dev-env#1650). A sign-off also
   carries the readout's excerpt, its title, **What this PR does** and **Design decisions**, read
   from the readout comment, and its screenshots are sent with `SendUserFile` (`/signoff` Step 4,
   *Relaying a sign-off*; dev-env#1649). Write "Nothing." when empty.

   **After the whole report (items 3 and 4 too, and the answer to a typed message, *Status
   first*), put each entry to the user through
   `AskUserQuestion`, one decision per call**, sending the next only after the answer (global
   *Asking the User*; the owner, 2026-12-23, dev-env#1739). The list above is the index; the
   dialog is where the user decides. Each question stands on its own: it opens with the same lead
   link as its list entry (the session, else the PR or readout URL; a deploy, its run; a
   Switchyard escalation, its run's PR URL), says what is being decided, and offers the real
   options, each with a description of what it does, marking one "(Recommended)" only where the
   asker named one. Right before each dialog, a line of chat repeats every link it names, so it
   can be clicked; the list entry may be screens above (global *Asking the User*, dev-env#1792):

   - a child's question: its own options and descriptions, copied; where the child gave none,
     the manager writes each, starting "(manager's note)";
   - a Switchyard escalation: its own options, such as retry and abandon, saying when one leads
     to a step the user must type (a resume that asks for their token), where the escalation or
     the help says so;
   - a sign-off: Approve merge, Request changes, Hold, as `/signoff` asks;
   - a deploy approval: Approve, Reject, Not now, naming the environment and the `gh` account it
     runs as;
   - another step this machine can run: "Run it", "Not now";
   - a step only the user can take on another page: "Done", "Not now".

   A step that needs the user's typing is not a choice and gets no dialog. An answer to a child's
   question goes back to that child with `SendMessage`, quoting the question and the option
   chosen; write the file after each answer, with the row's new state. Ask only what is still
   open, checked again just before each dialog: an entry the user has already answered in the
   child's session (`get_session` no longer shows it `needs_input`, or the readout's Approve merge
   box is ticked) is dropped, not asked twice. An entry with nothing to choose, such as a failed
   session to look at, stays a list line only.

   **Sign-off notification: after the dialog, never before** (the owner, 2026-12-31: "don't
   trigger the windows notification until after the prompt has been displayed in the manager";
   dev-env#1854). A coordinated child shows none (`/signoff` Step 5.2), so the manager does, for
   each sign-off it puts to the user. In the same message as that sign-off's `AskUserQuestion`,
   and just before it, start in the background (`run_in_background: true`)
   `py -3 ~/.claude/scripts/signoff-notify.py --url "<READOUT_URL>" --title "<owner/repo>#<N>: <title>" --delay 10`:
   the first notification comes once the dialog is on screen, and clicking it opens the manager.
   After the answer, whatever it is, run `signoff-notify.py --stop "<READOUT_URL>"`, which also
   ends a notifier still inside its delay with nothing shown. Another entry's dialog gets no
   notification from this.

   **Run the user's step yourself wherever this machine can** (global *User-Actionable
   References*; dev-env#1731). A question offers choices, never a command: no command goes inside
   an `AskUserQuestion` question or option. A child's own question is never acted on by the
   manager: its answer goes back to the child, which acts. Any other wait runs in this order,
   steps c to f right after its own answer, before the next dialog:

   - a. **Read** its state in the refresh, before the list is built: an escalation with the
      `switchyard` status command (run `switchyard --help` first for the forms, and if
      `switchyard` is missing or signed out, list the entry with its PR URL and say so), a
      deployment with `gh api repos/<owner>/<repo>/actions/runs/<id>/pending_deployments` (the
      environment, its id and whether this account may approve), and the account with
      `gh api user --jq .login`.
   - b. **Ask**, as above.
   - c. **Re-read** just before acting. If it was answered elsewhere, approved or expired, skip the
      step and say so.
   - d. **Act** in the manager's folder unless the escalation or `switchyard --help` names another:
      the `switchyard answer`, or a deploy approval, a `POST` to the path in step a with
      `-F "environment_ids[]=<id>" -f state=approved` (or `state=rejected`) and
      `-f comment="<state> by <login> via /workstreams"` (`-F`, since the ids are integers).
   - e. **Read back** (the escalation answered, no deployment still pending) and report it.
   - f. **Tell the stream's session**, if it has one, what was done, with `SendMessage`, and write
      the row's new state.
   - g. **A step that follows** (a resume after "retry") runs only after the read-back shows the
      first step took, and only when Switchyard asks for it (its status or the escalation says
      so). When it needs a secret or other keystrokes only the user may type, start it in the
      user's Terminal panel (`run_in_terminal`, same folder), link the tab it returns as
      `[<its title>](#terminal/<tab id>)`, say in prose what to type there, such as the token at a
      hidden prompt, and go on with the remaining dialogs. Read the result with `read_terminal`
      when they say it's done or at their next turn, then repeat e and f.

   After the last dialog, one closing message says what ran, what was read back, and what still
   waits, a terminal tab among it with its link until read. Only a step the machine can't run (a
   page in another account, a phone) goes to the user, with its link and steps.
3. **Not started**: a numbered list (its own numbering, 1..N) of the Queue and the Not started
   table, with why each waits.
4. Only then, one line each when they apply: "Started: …" (queued items started this turn),
   "Held: …", "Done: rows …".

The Log is not part of the report. Rendered example from the Step 1 file:

```markdown
Host: memory 81.7% used (5.8 GB free of 31.9 GB) · C: 54 GB free · hold line 90% memory (interim, dev-env#1794) · starts not held
Reclaim (swept 10:05): gave back 1.5 GB from 9 processes of 2 archived sessions · 3 open sessions idle 2+ h hold 900 MB (archiving needs your yes: /housekeeping sessions --all)
Kernel: pool 1.0 GB nonpaged + 2.6 GB paged (+0.3 GB since the hour-1 baseline) · commit 28.0 GB of 65.1 GB · up 21.0 h · restart not advised (advisory, dev-env#1845)
Throughput: no stalls seen · CPU 45%, memory 81.7% · emulators 5554 1.3 cores, 5556 0.8 cores (advisory, dev-env#1867)
Archive check: 5 PRs merged since 2026-12-12 09:00 · due
Priority: this manager 1 (none ahead)

**Streams: waiting on you**

| # | Priority | Stream | State | Open PR | Waiting on | Next |
|---|---|---|---|---|---|---|
| 2 | 2 | [Grouping](#local_00000000-0000-0000-0000-000000000003) | waiting on you | https://github.com/merickvaughn/lifting-logbook/pull/1847 | your sign-off | lifting-logbook#1745 |
| 4 | 1 | [Sleep import](#local_00000000-0000-0000-0000-000000000005) | waiting on you | none | your deploy approval | none |

**Streams: running**

| # | Priority | Stream | State | Open PR | Waiting on | Next |
|---|---|---|---|---|---|---|
| 3 | 0 mobile | [Body measurements](#local_00000000-0000-0000-0000-000000000004) | running | none | nothing | lifting-logbook#1866 |

**Waiting on you**
1. [Grouping](#local_00000000-0000-0000-0000-000000000003): sign off lifting-logbook#1847, readout https://github.com/merickvaughn/lifting-logbook/pull/1847#issuecomment-1 (asked below).
   <the readout's title, What this PR does and Design decisions, as posted>
2. Approve the production deploy blocking the queue (row 4, Sleep import):
   https://github.com/merickvaughn/lifting-logbook/actions/runs/1 (two runs wait behind it; asked below).
3. Archive check: 5 PRs merged since 2026-12-12 09:00, running now (asked below: which finished sessions to archive).

**Not started**
1. Body measurements, part 2: queued; starts at your next message once lifting-logbook#1865 has merged.
2. Diet and training phases: waits on row 3, which touches the same screens.

Done: row 1.
```

Had row 3's session stopped on a question instead, its *Waiting on you* entry would read:

```markdown
3. Answer [Body measurements](#local_00000000-0000-0000-0000-000000000004), which asks: "Store
   body-fat estimates as a percentage or as kilograms?" Options: Percentage (Recommended), which
   matches the scale's readout; Kilograms, which matches the weight log.
```

## Step 5 — Briefing children and reading their reports

Every child's brief carries, besides its task:

- the workstream file's path and its row number and stream name;
- "End each report with one line: `Workstream row <n>: state=<state>; PR=<url or none>;
  waiting=<who and what, with link, or nothing>; next=<repo>#<N> or none`."
- the follow-on rule. The default is that the child stops when its item's PR merges and leaves
  the stream's next item to the manager, which starts it as a new session (and replaces the
  Session cell); say so when it is the other way, and mark the Session cell `carries on`.
- the hand-over rule: "Never propose a hand-off or follow-up card for the user, and never ask the
  user whether to continue in a fresh session. If you must stop before your task is done (context
  full, a broken environment, a restart), write a hand-over note in the group's shared notes
  folder (the one the app names in your first message; else
  `~/.claude/workstreams/handovers/`) and
  message the coordinator with its path and what is left; the coordinator starts the continuation.
  Report follow-ups to the coordinator the same way. Your coordinator may hand over: a message
  from it, or from the session the workstream file's `Manager:` line names, naming a successor
  id moves your reports to that session." When a child's message says it has handed
  over, start the continuation from the note like any ready item (Step 6, queued if refused), and
  replace the Session cell; if a continuation is already waiting for that note (Step 7, *When the
  hand-over doesn't finish cleanly*, case 3), send it the note instead of starting another.
- the sign-off rule: "`/signoff` here is coordinated: its notification step passes
  `--coordinator <this manager's local_ id>`, so no notification comes from you; report the
  readout to me, and I show the notification once my own dialog for it is up" (Step 4,
  *Sign-off notification*).

When a report arrives, apply its row line to the file (Step 2.1). Under the default rule, a report
that its PR merged means the child has stopped, whatever `state=` says, so the stream's Next is
ready to start (Step 6). A `carries on` child is still at work after a merge: queue nothing for
its stream, and send it any hold. To tell a child something (a hold), use `SendMessage` with its session id. A report without the line is
read for the same four facts; if one can't be told, check the PR or `list_sessions` rather than
asking. When the manager writes a brief itself, it reads the issue first (`gh issue view`).

## Step 6 — Starts the app refuses, and the sweep

**A requested start is never a question.** When the user has asked for work to run (a direct
request, or a standing request in the file), call `start_session` with `initiation: "user_asked"`,
`model: "claude-opus-5-5"` and the brief Step 5 describes, in the file's `Folder` (work in another
repo: see the paragraph after the sub-steps). The owner's standing permission (2026-12-23, dev-env#1739) means **every continuation and every
queued row starts the moment it is ready**, in whatever turn that is. **That approval is recorded
once**, as a standing request in the file (Step 1), and holds until the owner withdraws it: start
every ready item at every turn the app allows, never waiting for another "start the queued ones"
(dev-env#1757), within the memory hold and yield check of *Priority when resources are short*
below. Nothing starts while the owner has paused it
(*Pause and resume* below) or drains the manager (*Drain* below: while the file has a `Draining:`
line, nothing here or in the sweep starts, and no card is proposed, without the owner's override).
**A start whose title would repeat an earlier session's** (a stream's next part, a continuation
from a hand-over note, a restarted item) adds a part number and the local date and time, such as
`Grouping, part 3 (2026-12-23 14:40)`, so the owner can tell which is newest (dev-env#1756). A session can't always tell whether the app will allow a start, so
always try the call; the refusal is the signal. The one exception is a hold of this manager's own:
under a memory hold or a yield (*Priority when resources are short* below), a pause or a drain, no call is
tried, and the item waits in the Queue as that section says. The app refuses in these cases:

| # | Case | Refusal reason to record | What releases it |
|---|---|---|---|
| 1 | Any turn but these two: the owner's typed turn (work in any project), and a side-session-event turn that continues one (the app begins it with a `<side-sessions-event>` message right after the owner's turn, or after another such turn; work in this project only). A turn another session's message (a child's report included) or any other automated event began is refused | `event turn` | the owner's next typed message, or a click on its card (sub-step 2) |
| 2 | The owner is on Remote Control and this manager was started by another session or forked from one (every successor is: Step 7). The app says: "The user is working over Remote Control, and this session was started by another session or forked from one, so it can't start sessions that way." | `Remote Control, session-started manager` | the owner's next message typed **in the desktop app**, or a click on its card there (sub-step 2) |
| 3 | The app's limit of 5 sessions working at once | `5 working` | the next turn the app allows (sub-step 4), once fewer than 5 are working, or a click on its card (sub-step 2) |
| 4 | The app's limit of 10 starts per owner message | `10 per message` | a card, made at once (sub-step 2) |

When it refuses:

1. Put the item in the Queue with its full brief, or update its row if it is already there, with
   the reason in the Queued cell after the time (the time now on a first refusal; a row already
   queued keeps its first time), spelled exactly as the table's "Refusal reason to
   record" column gives it (`2026-12-23 15:31, Remote Control, session-started manager`;
   `2026-12-23 15:31, 5 working`; `2026-12-23 15:31, 10 per message`), and write the file.
   `workstream-priority.py` reads `5 working` in that cell as a wait for a resource, so don't
   reword it. Don't retry a refused item in the same turn, since the app
   refuses it the same way; still try each other ready item.
2. **Propose a card for each refused item** (`start_session`, `initiation: "own_initiative"`, the
   item's full brief), so the owner can release it with one click (dev-env#1757). **Cases 1 to
   3:** the item stays queued; append `card <task_id>` to its Queued cell
   (`2026-12-28 10:05, 5 working, card task_ab12cd34`) and write the file. An
   item whose cell already names a card gets no second one. Only the session that proposed a card
   can dismiss it, so before a hand-over (Step 7, step 1) the manager applies sub-step 4's dismiss
   rule to every Queue card, and a successor finds none to dismiss. **Case 4:** remove its Queue row
   instead, with a Log line naming the card's `task_id`. If the app refuses the card itself (any
   case), keep the row with its refusal reason and no `card` note
   (`2026-12-28 10:05, 10 per message`), for the next message. A `memory hold` row is not an app
   refusal and gets no card (*Priority when resources are short* below). A card can't carry a folder: it opens in this
   manager's project, so a card for work in another repo has a brief that first runs
   `git worktree add --no-track <path> -b <branch> origin/<default branch>` against that repo's clone (named
   by its path) and works only there.
3. Say, with no question, one line for each wording below that applies this turn, each naming
   only its own titles: "Queued to start at your next message, or click its card: <titles>." A
   `5 working` item is only retried then, and starts once fewer than 5 sessions are working, so its
   line promises a retry: "Queued to retry at your next message (it starts once fewer than 5
   sessions are working), or click its card: <titles>." In case 2 say instead "Type any message
   here from the desktop app, or click its card there, to start: <titles>." (Remote Control can't
   release them, and doesn't show cards). An item whose card the app refused has no card to click,
   so its line drops ", or click its card": "Queued to start at your next message: <titles>."
   (`5 working`: "Queued to retry at your next message (it starts once fewer than 5 sessions are
   working): <titles>."; case 2: "Type any message here from the desktop app to start:
   <titles>."). A case 4 item has no Queue row, only its card: "Click its
   card to start: <titles>." This is
   the one case where work does wait on the owner: the app, not the session, holds it. **In case 2,
   also ping every channel** (dev-env#1808): run `py -3 ~/.claude/scripts/desk-ping.py start --key
   workstreams-<manager session id> --reason "<n> starts wait on a message typed in the desktop app"
   --all-channels` (the id as `list_sessions` gives it, `local_` prefix included; `<n>` counts every
   Queue item now waiting on case 2, an item whose card the app refused included, since it waits on
   the same desktop message) and send one `PushNotification`. A later refusal reruns `start` with
   the same key and an updated count, with no second push. Run `desk-ping.py stop --key
   workstreams-<manager session id>` at the first turn where no Queue item waits on case 2 any more
   (the owner's desktop message at sub-step 4, or their clicks on every such card, which show when
   `dismiss_task` at sub-step 4 reports each card started, or `list_sessions` shows a session
   with its title; a clicked card's session reports to this manager when its turn ends, which
   begins such a turn even if the owner types nothing), and before a
   hand-over (Step 7, step 1), so the ping never outlives the wait.
4. **At every turn the app allows** (the owner's typed turns, whatever they ask, even "?", and the
   side-session-event turns that continue them, for work in this project only: a start in another
   folder goes as the paragraph after these sub-steps says), read the owner's message first, if
   there is one, for a pause, drop or change of a queued item (sub-step 5). Then check each Queue
   item's After
   condition (`list_sessions`, or the PR's state) and start, within the hold and yield rules
   below, every ready item whose stream is not `held`, together with the Next of every stream
   whose session has stopped (the sweep's step 2).
   A stopped stream's Next is not a Queue row, so `order` can't rank it and the yield check can't
   see it: before ordering, add it to the Queue as a row with its full brief (Step 1), its
   Priority blank (its stream's) and the time now in its Queued cell. A row queued for
   `5 working` is tried at every such turn like any other, without counting working sessions
   first: only the app's answer shows whether fewer than 5 are working (the refusal is the
   signal, above).
   **The dismiss rule: call `dismiss_task` on an item's card before starting it, or before
   anything else that must keep a click from starting it** (a hold, a yield, a pause, a drop, a
   hand-over). This is the one statement of the rule; every other place in Step 6 that dismisses
   one of this manager's own cards applies it. A card a child proposed is the sweep's case (step
   2): only the child can dismiss it. If the result says the card was started or is being
   started, or is "Not withdrawn", the owner's click has it: the app withdraws only a card nobody
   has answered, so "Not withdrawn" means the owner already answered it and its session runs (or
   is starting). Log that, remove the row and don't start it. Otherwise drop its `card` note and
   go on.
   Then one `start_session` each with its brief as the prompt, in priority order: the order
   `workstream-priority.py order <file>` prints sets this manager's start order (`order --all` is
   only the yield check below). While resources are not short, independent starts go in one
   message of this manager's. While they are short (*Priority when resources are short* below),
   apply that section first: memory above the hold line or unread starts nothing; otherwise run
   its yield check once. Then, if memory is part of the shortage (a row of this manager's Queue,
   in a stream that is not `held`, holds `memory hold`), start the items one `start_session` per
   message of this manager's, reading memory again before each (stopping once it is above the
   line or unread); a shortage of app limits alone (`5 working`, `10 per message`) still starts
   independent items in one message, since reading memory between them would change nothing.
   Remove them from the Queue, write the file, then answer what the owner wrote. A start refused
   again stays queued with its new reason, keeping its first Queued time and any `yields to`
   note, and gets a new card
   (sub-steps 1 and 2), since the old one was dismissed.
5. A pause, drop or change in the owner's message: a pause runs *Pause and resume* below; an item
   the message drops or changes is removed or rewritten, after the dismiss rule (sub-step 4) on
   its card.

A start in another folder can also be refused over Remote Control, and on a side-session-event
turn the app allows only work in this project (table row 1): start it in this session's own
folder (the file's `Folder`) with a brief that runs `git worktree add` for the other repo, and
queue it as above only if the app refuses that start too. Work nobody asked for is still a card
(`own_initiative`), not a queued start.

**A session with no workstream file.** The global *Don't ask* rule sends every session here, not
only managers. Such a session keeps its queue in the "Queued to start at your next message" line
(repeat it in each later reply until the user's next turn), proposes each item's card as
sub-step 2 does, and starts those items at the user's next turn the same way, applying sub-step
4's dismiss rule to each card first.

**Priority when resources are short** (the owner, 2026-12-27,
[dev-env#1811](https://github.com/brownm09/dev-env/issues/1811)). Resources are short when memory is
above the hold line or unread (Step 4's Host line ends `· starts held` or `· starts unknown`), or
while a row of this manager's Queue holds an app refusal for `5 working` or `10 per message`,
or `memory hold`, in its Queued cell (a row of a `held` stream, which the start check skips,
doesn't count). A `memory hold` row means: start one per message, reading
memory before each. Every memory reading in this step runs the sweep first, as Step 4's Reclaim
line does. An app refusal means: the start order and the yield check below decide which
item gets the scarce slots, then independent items start together in one message (sub-step 4).
Nothing
here needs a prediction: an app limit counts only once the app has refused a start (the refusal
is the signal, above). Then:

- **Start order.** Ready items start in the order `py -3 ~/.claude/scripts/workstream-priority.py
  order <file>` prints: priority 0 first, first in, first out by Queued time; then by priority,
  lowest first, and arrival. A stopped stream's Next, queued at sub-step 4, ranks at its
  stream's priority, after the rows already queued there.
  `order` prints a `warning:` line for a priority it can't read, which ranks that row last: fix
  the cell in this write.
- **Priority orders starts; it never overrides a resource limit** (the owner, 2026-12-27,
  [dev-env#1823](https://github.com/brownm09/dev-env/issues/1823): "Priority queue adjustment: as a
  rule, P0 should not exceed memory or other computing resource constraints."). The memory hold
  line, the machine-wide test slot (a child's test runs wait for it inside that child; the
  manager doesn't check it before a start) and the app's working-session limit hold every item
  alike, priority 0 included, as would any other limit the owner sets (disk has none yet). Above
  the hold line, or while memory is unread, every ready item goes to, or stays in, the Queue with
  `memory hold` after the time in its Queued cell, replacing any earlier reason and any `card`
  note, keeping the first Queued time and keeping a `yields to` note after it, so the yield limit
  below survives the hold (`2026-12-28 09:00, memory hold`;
  `2026-12-28 09:00, memory hold, yields to dev-env-high, told 2026-12-28 10:05`), and no card, since a
  click would start it past the hold: a row that already has one applies sub-step 4's dismiss
  rule first. They start, in the order above, at the
  first allowed turn whose Host line reads memory at or under the line, reading memory again
  before each start and stopping once it is above or unread; the items not started keep, or get,
  `memory hold`. `workstream-priority.py` reads `memory hold` as a wait for a resource, so don't
  reword it. Say in one line, with no question: "Held for memory (<percent> used, hold line 90%):
  <titles>. They start, in priority order, at the first allowed turn with memory at or under the
  line." Titles go in that order. Once said, the line is not repeated until the set of held
  titles changes.
- **Yield across managers.** Once per turn, before the first start while resources are short
  and memory is at or under the hold line (above it nothing starts, so there is nothing to yield),
  save `list_sessions` (`include_archived` true) to a scratch file and run `order <file> --all
  --list-file <it>`, then check each item about to start, priority 0 included. It merges the
  Queues of every registered manager that is open, by 0 first, then manager priority (an
  unregistered manager last), then the item's. A manager is registered when it has an entry in
  `~/.claude/workstreams/managers.json` (Step 1, **The manager's own priority**), and open when
  the session its file's `Manager:` line names is in the saved list and not archived. Then:
  - **When to yield.** If a row of another manager that waits for a resource (its Queued cell
    holds `memory hold` or `5 working`) comes before this item, don't start it: queue it (adding a
    row if it has none) with `yields to <slug>, told <time>` in place of its reason and any `card`
    note, after sub-step 4's dismiss rule on its card, keeping its Queued time
    (`2026-12-28 09:00, yields to dev-env-high, told 2026-12-28 10:05`; `<slug>` is that manager's
    workstream file name without `.md`). Send that manager one `SendMessage` (its `Manager:`
    session id), once for that pair of rows and never again on a later turn: "Resources are short
    and your queue row <n> ranks ahead of mine (`workstream-priority.py order --all`): start it at
    your next allowed turn." `order --all` prints both: `<slug> queue row <n>`.
  - **What is not a resource wait.** Other managers never yield to a `yields to` note, nor to
    `10 per message`, which limits only this manager's own message.
  - **Ties.** Rows that tie (two priority 0 rows with the same Queued time, say) keep the order
    `order --all` prints, this manager's own rows first, so an item never yields to a tie.
  - **Priority 0.** `order` ranks every priority 0 row first, oldest Queued time first, across all
    managers, so a priority 0 item yields only to an earlier priority 0 row of another manager
    whose Queued cell holds `memory hold` or `5 working`, never to a row of priority 1 or more.
  - **One turn at most.** An item yields for one of this manager's allowed turns at most: at the
    next one it starts without the yield check, whatever the other row's state, unless a resource
    limit holds it, since that row may wait on an owner message to its own manager. The `yields
    to` note goes when the item starts.
  - **`memory hold` with a yield.** A row whose cell holds both `memory hold` and a `yields to`
    note waits for memory, so other managers yield to it as to any `memory hold` row. Once memory
    allows, it has had its turn of yielding and starts without the check.

**Pause and resume** (`/workstreams pause …` and `resume …`, or the owner's own words: "pause the
grouping work", "hold everything", "carry on"). **Only `resume`, or the owner's own words,
restarts a paused stream; every stream not paused starts its ready work at once, with no
question.** A pause names rows, or `all` (every stream not `done` at that moment; a stream added
later runs unless paused too); a resume names rows, or `all` (every `held` stream).

- **Pause:** in the file, set each named stream's State to `held` and put `paused by you <date>;
  was: ` before its Waiting on cell, keeping the old text (a stream already held keeps its row as
  it is). Its Queue items stay in the Queue, where the start check skips a held stream's items;
  apply sub-step 4's dismiss rule to each one's card, so a click can't start held work (a card
  already started is that item's running session now: log it).
  Add a Log line quoting the owner's words, dated, with the message's event uuid as for a
  standing request. Write the file first (Step 2). Then send one `SendMessage` to each running
  child of those streams, meaning its session in `list_sessions` is `working` or it carries on:
  "The owner paused this stream: <their words>. Stop at <the stop point>, push your branch,
  report with your row line, and wait for a resume message; start nothing new and open no new
  PR." The stop point is the owner's if they gave one ("stop now": commit what you have and stop
  at once); otherwise the next clean point, up to the next commit. An open PR stays open, and a
  decision it waits on (a sign-off) stays under Waiting on you: a pause stops new work, not the
  owner's own answers. Log each child told. Reply in one line: "Paused: <rows>; told: <child
  links, or none>." A told child that hasn't reported by the next status report is listed under
  Waiting on you.
- **Resume:** for each named stream, drop the `paused by you <date>; was: ` prefix to restore its
  Waiting on cell, set its State from its session and Queue (Step 1; a child still waiting for a
  resume is `running`), log the owner's words, and write the file. Send "Resumed: carry on." to
  each child the pause told to stop (the Log names them), except one that has since reported its
  PR merged: under Step 5's default rule it has stopped, and its stream's Next starts with the
  rest. Then, in the same turn, start every
  ready item of those streams (sub-step 4's check), with the refusal rules above; reply with
  "Resumed: <rows>", then "Started: …" and any "Queued to start …" line.

**Drain** (`/workstreams drain`, or the owner's own words: "finish what's running here, then hand
over", "start nothing new"). The manager winds down: **start nothing, let each running child
finish its current item, wait until no `/workstreams` change is in flight, then hand over (Step
7).** The owner asked for it on 2026-12-23 (dev-env#1744).

1. **Record it.** Write the header's `Draining:` line (Step 1) from a message the owner typed in
   this session, quoting it with its event uuid as for a standing request, add a Log line, and
   write the file. The drain outranks the standing requests to start work until it ends.
2. **Start nothing.** While draining, the start check (sub-step 4), the sweep's step 2, a resume
   and a child's hand-over note start no session and propose no card. A ready item goes to, or
   stays in, the Queue with `draining` in its Queued cell; a stream whose child stopped keeps its
   Next for the successor. A child that must stop mid-item (context full, a broken environment)
   writes its hand-over note as its brief says; its continuation is queued with After `hand-over
   note from <id>`, for the successor to start. **Only the owner's override starts work:** a
   message the owner typed in this session that names what to start ("start row 3 anyway").
   Start exactly that, log their words, and stay draining. A `resume` lifts a hold but starts
   nothing without such an override. Ending the drain ("stop draining", "carry on as before")
   removes the `Draining:` line, logs the words, and runs the start check at once.
3. **Tell each running child**, meaning its session in `list_sessions` is `working`, it carries
   on, or it waits on CI or the owner with its PR open, with one `SendMessage`: "The owner is
   winding this manager down: <their words>. Finish the item you are on through merge and
   post-merge (stub, board, issue verification), then send your report with your row line, which
   hands your stream back to me, and stop. Take nothing new from the queue, start no session and propose no card, even where your
   brief says to carry on. If you must stop before the item is done, write your hand-over note
   and message me its path, as your brief says." Drop `carries on` from its Session cell and log
   each child told. A `held` stream's child stays held: its work goes to the successor. The
   owner's open decisions (a sign-off) stay under Waiting on you and are still asked: a drain
   stops new work, not the owner's answers.
4. **Check for in-flight `/workstreams` changes** at every status refresh, every child report and
   the owner's every turn, never on a timer. (A running manager reloads such a change in place,
   but the drain still waits, so the successor starts from the final text rather than a reload of
   it.) A change is in flight while either holds:
   - **An open dev-env PR touches `claude/skills/workstreams/`.** List the open PRs and keep those
     with a file path under that folder:
     ```bash
     gh pr list --repo brownm09/dev-env --state open --limit 100 --json number,title,updatedAt,files
     ```
   - **A dev-env workstream row is at work on a `/workstreams` issue.** A row of another dev-env
     workstream file is `running`, `waiting on you` or `waiting on CI` on an issue with
     `/workstreams` in its title. Find the files, then the issues:
     ```bash
     grep -l "brownm09/dev-env" ~/.claude/workstreams/*.md
     gh issue list --repo brownm09/dev-env --state open --limit 200 --search "workstreams in:title" --json number,title
     ```
     The search also matches titles without the slash: keep only those containing `/workstreams`.

   For each such PR that no session is at work on (no `working` session in `list_sessions` has it
   as `prNumber`, and no running row in those files names it), ask the owner once, through
   `AskUserQuestion`: "Wait for it" or "Hand over without it", with its URL and last update; log
   the answer and leave out each one they let go. When `gh` or the read fails, don't hand over:
   say so and check again next time.
5. **Hand over** once every child told in sub-step 3 has reported its merge or its hand-over
   note, and sub-step 4 finds nothing in flight. First confirm the canonical checkout has the
   final skill: `GIT_TERMINAL_PROMPT=0 timeout 60 git -C ~/Git/dev-env -c
   credential.interactive=never fetch -q origin main`, then
   `git -C ~/Git/dev-env rev-parse HEAD origin/main` print the same sha
   (`dev-env-sync.py` fast-forwards it at the owner's next prompt; until then, wait for that
   prompt). Then remove the `Draining:` line, log "drain done; handing over", and run Step 7 with
   the drain request as its trigger and its agreement: no further question. The drain ends with
   this manager: the successor reads no `Draining:` line, so it starts every Queue row,
   `draining` ones included, like any other (Step 7's successor step 3).

While draining, the status report puts one line above the table: "Draining since <date>: starting
nothing; hand-over waits on <each child still finishing, linked, and each in-flight PR's URL>",
or "Draining: ready to hand over" once sub-step 5 can run.

**The sweep** (`/workstreams sweep`, or when the user asks to "start what's ready", "route me to
approvals" or "archive what's done"). With `--dry-run`, do steps 1 to 4 and list what would be
started and archived, acting on nothing.

1. **Read the family:** `list_sessions {"linked": true}` and the workstream file. Note each
   session's `state`, `prNumber` and `startedBy`.
2. **Start what's ready:** every Queue item whose After condition holds, every stream whose session
   is finished and whose Next is not blocked or held, and every unstarted card in the family that the
   user's request covers. This manager's own cards go through sub-step 4: the dismiss rule, then
   the start. A card another session of the family proposed (a child's) is different: only that
   session can dismiss it, and asking it to start the work would begin an event turn there (table
   row 1), which the app refuses. So start that card's work here from its brief
   (its tile shard `sessions/<project>/tiles/<issue>.json` in engineering-journal, or its issue),
   then send the session that proposed it one `SendMessage` asking it to call `dismiss_task` on
   the card, named by its title and issue, and report the result (a dismissal is not a start, so
   its event turn allows it). If it reports the card started, being started or "Not withdrawn",
   the work runs twice: stop the session you started and tell the owner. Until it confirms, list
   the card under Waiting on you as "don't start: already running as [session]", so a click can't
   start the work twice. Write the file.
3. **Route what waits on the user:** every session in `needs_input` or `failed`, every PR waiting
   on their sign-off or a deploy approval, every Switchyard approval or escalation, every decision
   a child asked for, each with its link. Print this, the status report's Waiting on you list,
   first; then, as there, each listable decision goes to the user through `AskUserQuestion`, one
   at a time, and the manager runs the chosen step itself (Step 4, item 2). Sub-step 6's report
   lists only what is still open. With `--dry-run`, list them only.
4. **Find what can be archived:** check each descendant against the six archive criteria the way
   `/housekeeping` Step 1 does (`claude/skills/housekeeping/SKILL.md`: its script, then the
   transcript, and its audit record format in Step 1.7), with `list_sessions {"limit":
   500}` (the full list: a previous manager's sessions aren't in this session's linked list),
   saved to a scratch file, as the list for `py -3
   ~/.claude/scripts/housekeeping.py sessions --list-file <file>
   --descendants-of <this session's id>`, which checks only this session's descendants (add
   `--pr-repo <id>=<owner/name>` for each descendant whose PR you know is in another repo than its folder). For each
   previous manager on the file's line that is neither this session nor marked `(archived)` (the
   successor's case, Step 7's successor step 4), run it again with `--session <it>
   --descendants-of <it> --exclude-subtree <this session's id>`, adding an `--exclude-subtree` for
   each other manager on the line, which checks it and its tree in one run. Run each
   `housekeeping.py sessions` call with a Bash `timeout` of 300000: it fetches every clone first. Name each unmet
   criterion for the others. The top session is never offered. A descendant that hasn't written or updated its stub
   since its last merge is asked to, without asking the user first (global `CLAUDE.md`; not on
   `--dry-run`), and the request is logged when sent, as `/housekeeping` Step 1.4 says. Fill in
   each descendant's journal evidence (its own stub's path, its commit time and the last merge time)
   the way `/housekeeping` Step 1.5's Journal column does; a descendant whose journal isn't
   confirmed is not eligible ([dev-env#1750](https://github.com/brownm09/dev-env/issues/1750)).
5. **Archive with the user's agreement:** if the user's own words in this session asked to archive
   finished descendants, that is the agreement: quote them and archive the eligible ones, and the
   report names each one's journal evidence. Otherwise show the step 4 results as a table in
   `/housekeeping` Step 1.5's shape, Journal column included, then ask once, one multi-select
   `AskUserQuestion` listing the eligible sessions, not one question each, with each option's stub
   path and times in its description, as `/housekeeping` Step 1.6 does.
   Log before and after archiving exactly as `/housekeeping` Step 1.7 does, with `source` `sweep`
   (or `handover` in Step 7), so every archive is in the audit log
   `~/.claude/workstreams/archive-audit.jsonl`. Then clear what each archived session left on
   disk, as `/housekeeping` Step 1.8 says (the agreement to archive covers it), and list
   each deleted asset with its size and each kept one with its reason
   ([dev-env#1793](https://github.com/brownm09/dev-env/issues/1793)). Without `--dry-run`, once step 4 has run, set the
   file's `Archive check:` line to now with `merged since: 0` (Step 1).
6. **Report** in the Step 4 shape, followed by "Started: …", "Archived: …" and "Disk: deleted …
   (<total> MB), kept …" lines.

## Step 7 — Handing the manager role to a successor

A manager's context fills, and a running session keeps the skill and rules it loaded at start. On
2026-12-23 the lifting-logbook manager handed over by hand, in several messages, and its children
stayed nested under it ([dev-env#1735](https://github.com/brownm09/dev-env/issues/1735), ADR-179
Amendment 2). This step does the same every time, and **every unfinished child's work ends up
nested under the successor.**

**When.** Only these two triggers; never on a context threshold of its own:

- the user asks for a successor (or for `/workstreams handover`);
- a drain is done (Step 6, *Drain*, sub-step 5): its request is the user's agreement.

**Propagating a change to every manager.** A change to workstream managers is priority 0 and
reaches every unarchived manager without waiting for the owner (the owner, 2026-12-27,
[dev-env#1811](https://github.com/brownm09/dev-env/issues/1811)). **A manager change** is a commit
touching any of `claude/skills/workstreams`, `claude/skills/housekeeping`,
`claude/scripts/housekeeping.py`, `claude/scripts/workstream-priority.py` or
`docs/adr/179-workstream-manager-skill.md`, or one touching `claude/CLAUDE.md` whose diff changes the
rules on coordinating sessions, tiles and hand-overs, archiving, or the journal. It reaches every
manager two ways:

- **At the merge.** The session that merges a dev-env PR holding a manager change (dev-env's
  `CLAUDE.md` says so) saves `list_sessions` (`include_archived` true) to a scratch file, runs
  `py -3 ~/.claude/scripts/workstream-priority.py managers --list-file <file>`, and sends each
  manager it lists, including one marked "not in the list", with `SendMessage`: "dev-env <short
  sha> holds a manager change (<PR URL>). Reload now (Step 7, *Propagating a change*)." A `skip`
  line (archived, or no file) is reported, not messaged.
- **At the config check**, the backstop for a merge nobody announced. At the first status refresh
  (Step 4) or sweep of each day (when today is later than the `Config` line's `checked` date), run
  `GIT_TERMINAL_PROMPT=0 timeout 60 git -C ~/Git/dev-env -c credential.interactive=never fetch -q origin main`,
  then
  `git -C ~/Git/dev-env log --oneline <Config sha>..origin/main -- claude/skills/workstreams claude/skills/housekeeping claude/scripts/housekeeping.py claude/scripts/workstream-priority.py claude/CLAUDE.md docs/adr/179-workstream-manager-skill.md`,
  and write today's date as `checked`. A commit to any path but `claude/CLAUDE.md` is a change to
  reload. A commit that touches only `claude/CLAUDE.md` is one only when its diff
  (`git -C ~/Git/dev-env show <sha> -- claude/CLAUDE.md`) changes the rules on
  coordinating sessions, tiles and hand-overs, archiving, or the journal; note any other in the
  Log and don't reload for it. A missing `Config` line, or a fetch that fails or times out, finds
  nothing: skip the `git log`, leave `checked` as it is, say so above the table, and check again
  at the next refresh.

**Reloading** (on the merge message, or a change the config check finds), in whatever turn it
arrives, with no question and no hand-over: fetch as above, then read each changed file as
`origin/main` holds it (`git -C ~/Git/dev-env show origin/main:<path>`; the canonical checkout
`~/.claude` links to may not have fast-forwarded yet), and follow the new text from then on. Write
the `Config` line with `origin/main`'s short sha and `· checked <today> (reloaded)`, and a Log
line naming the commits. A rule the new text adds that needs the file (a column, a registry entry)
is applied in the same write. Scripts still run from the canonical checkout until
`git -C ~/Git/dev-env rev-parse HEAD` equals `origin/main` (`dev-env-sync.py` fast-forwards it at
the owner's next prompt): a command the new text names that fails against the older script is
noted above the next table and run again once the two match. The owner can still ask for a
hand-over.

**The old manager's steps**, in order. Each writes the file before going on (Step 2).

1. **Freeze the state.** Refresh first (Step 4's refresh, without its config check), then write the file and every brief
   file its Queue and Not started rows point to: every stream's row, the Queue and Not started with
   full briefs, standing requests quoted and dated. The hand-over note (step 2) copies each open
   question to the user verbatim, with its options and where it was asked. A follow-up that lives only in the Log or in a message gets an issue (global
   *Check for an existing issue* first) and a Not started row; nothing is handed over only in a
   message. Call `dismiss_task` on every card a Queue row names and drop its `card` note (Step 6,
   sub-step 2); a card already started is that item's running session: log it and remove the row.
   Stop this manager's desk ping (`desk-ping.py stop --key workstreams-<manager session id>`, Step 6
   sub-step 3); a successor that is refused the same way starts its own.
2. **Write the hand-over note** in the group's shared notes folder (the one the app named in this
   session's first message, if any; else
   `~/.claude/workstreams/handovers/`, never the workstreams folder itself, which the
   nightly sweep reads) as `<slug>-manager-handover-<YYYY-MM-DD-HHMM>.md`, holding
   what the file has no column for. That covers each scheduled task working for this manager
   (`list_scheduled_tasks`: its name and what it does), each background deploy or CI watch still
   running (its command and run URL), each child still mid-task with its branch, replies still
   expected, and the owner's hand-over request quoted and dated (step 6's audit record and a
   successor that takes over, case 1, both need it).
3. **Start the successor:** `start_session` with `initiation: "user_asked"`, `context: "fresh"`,
   `model: "claude-opus-5-5"` (confirm it with `get_session` after the start, and switch it with
   `set_session_model` if not), in the file's `Folder`, titled
   `<Slug> workstream coordinator (<YYYY-MM-DD HH:MM>)` with the local date and time of the start,
   so the newest of several coordinators is clear (dev-env#1756); then retitle this session
   `<Slug> workstream coordinator (handing over)` (`set_session_title`).
   Its brief, in full: "You are the `<slug>` workstream manager, taking over from
   `<this session's id>`. Load the `/workstreams` skill for the file
   `~/.claude/workstreams/<slug>.md` (open it with the Read tool; don't invoke it,
   which would run a status report) and
   follow its Step 7 successor steps, not a status report. Read the file, the brief files its
   rows name and the hand-over note `<path>` first, then wait, writing no file and starting
   nothing (a short reply
   is fine; a child's note that arrives meanwhile waits too), until `<this session's id>` messages
   you that the hand-over is done; then take the successor's first steps. Your first reply says
   the hand-over is still running in `<this session's id>`, and that your starts need one more
   message from the owner once it reports done, or if it stops without reporting. If the owner
   writes to you before then, follow Step 7, *When the hand-over doesn't finish cleanly*."
   `<Slug>` is the slug with its first letter capitalised. Put the file's path and the note's
   path in `background`. If the app refuses
   the start (an event turn, or over Remote Control), queue it as Step 6 does, say "Queued to start
   at your next message: successor manager.", and finish steps 4 to 8 when it has started.
4. **Make the successor the manager.** `detach_session` it, so archiving this session leaves it
   alone. Detaching doesn't let it start sessions over Remote Control: the app goes by how a
   session was started, and the lifting-logbook successor, detached, was still refused
   (dev-env#1739). No tool makes a successor that can; its starts over Remote Control wait for the
   owner's first message typed in the desktop app (Step 6, case 2). Pin it and unpin this
   session (`set_pinned`), and retitle this session `<Slug> workstream coordinator (retired)`
   (`set_session_title`), so the two differ. In the file's header line, keeping its other
   fields, write `Manager: <successor id>` and add this session's id to the end of
   `Previous manager:` (a comma-separated list, `none` replaced) and put the successor's id
   in place of this session's throughout the brief files. Update every scheduled task whose
   prompt names this session's id to name the successor's (`update_scheduled_task`). This session
   still writes the file through step 7; the successor first writes it after the "Hand-over done" message.
   Always, whatever steps 5 and 6 find, the step 6 record holds a `handed-off` line for this
   session itself, whose items are `manager: <slug>` and its Queue items: the nightly sweep
   accepts a previous manager only when this line names its successor. A hand-over made before
   this line existed is repaired once, with the owner's agreement, by logging that line alone
   (`run` `handover-repair-<YYYY-MM-DD>-<slug>`).
5. **Classify the children:** run the sweep's steps 4 and 5 (Step 6) over this session's
   descendants. Archive the ready ones with the user's agreement (the sweep's step 5: asking to hand
   over is not agreement to archive), and ask the ready-but-unjournaled ones to write their stub,
   logged when sent, like the sweep's (a child with work gets its stub request inside step 6's
   message, not separately). Each child that isn't ready falls in one of two groups:
   - **It still has work** (a PR open, a pushed or unpushed branch with no PR, a queued item it
     carries on to, an unstarted card, or still running): it is re-homed in step 6.
   - **Only bookkeeping is left** (its stub, a deploy of a merged PR): it stays where it is, is
     sent, with the stub request if it needs one, "Your coordinator is now `<successor id>`: send
     your reports there.", and the successor's sweep archives it once it
     is ready (successor step 4). Its stream's Next, unless already started, goes in the Queue
     for the successor (After `none`); this session starts nothing new.
6. **Re-home children with work.** The tools can't move a session under another one
   (`detach_session` only moves a session to top level; "Nest under" is the user's sidebar
   action), so the **work** moves: the successor starts a continuation of each, which nests under
   it. Send each such child, with `SendMessage`: "Your coordinator is now `<successor id>`. Finish
   the step you are on (up to its next commit; a test still running is
   waited for, and a failure is not fixed: commit what you have and write the failure in the
   note), then push your branch. Don't open a new PR, though the global rule says to after a
   push: the continuation takes over your branch and any PR you have open. Write or update your journal stub with what you hand off
   (each PR, branch and queued item) and to whom (`<successor id>`), and record any merge in it.
   Write a hand-over note in the shared notes folder as `<stream>-handover-<YYYY-MM-DD-HHMM>.md` (the
   stream name in lower case, spaces as hyphens),
   message `<successor id>` with its path, and stop." (`SendMessage` and `send_message` reach a
   session the same way.) Write a Log line for each child as it is sent, so a successor that takes
   over knows who was messaged. Log a `handed-off` line for each such child,
   and this session's own line (step 4), with `housekeeping.py audit`: one record, `run`
   `handover-<YYYY-MM-DD-HHMM>-<slug>`, `source` `handover`, `agreement` the owner's hand-over request
   (or the drain request) quoted and dated, holding these lines and the `kept` lines of step 5 (with no child left holding work, the record
   still holds this session's own line) (its stub requests were logged when
   sent, and any archive in step 5 has its own records, as Step 1.7 says). Each `handed-off` line has `successor` the successor's id
   and `items` each PR's full URL, branch (`branch: <name>`) and queued item (`queue: <title>`)
   it hands off (`/housekeeping` Step 1.7). That line, the child's stub line and the successor
   taking the PR over let the child be archived before the PR merges (archive criterion 1). Set
   the stream's Session cell to `<old name> (<id>), handing over to the successor` and its State
   to `queued`, and add a Queue
   row for its continuation: brief `the hand-over note from <id>` (the successor writes the full
   brief, Step 5's lines included, from the note before starting it), After `hand-over note from
   <id>`. The successor starts it at the owner's first message, whether or not the note has
   arrived (*When the hand-over doesn't finish cleanly*, case 3). Children answer the successor,
   not this session, so don't wait for them: a child that doesn't answer stays listed in the note
   under step 2, and the successor follows it up (case 5).
   Only once this step's record is logged and its note written, clear what the children archived
   in step 5 left on disk, as `/housekeeping` Step 1.8 says: it keeps any branch or worktree a
   hand-over note or `handed-off` line names, so it must run after they exist.
7. **Journal.** Update this session's stub with the hand-over: the successor's id, the reason
   (the user's words, or the config change), what was archived, and what was re-homed and what
   stays. Commit and push it as the global workflow says. Then message the successor: "Hand-over
   done; the file is yours."
8. **Report and go quiet.** One message to the user: the successor as
   `[<Slug> workstream coordinator](#<successor id>)` (the full `local_…` id); **"Send any message to the successor from the desktop app to
   release its queued starts"** (a session started by another session can't start sessions until
   the user writes to it, and never over Remote Control: Step 6, case 2); then "Archived: …", "Handing over: …" and "Stays: …" lines, each "none" when empty. Afterwards
   this session only passes any report that reaches it on to the successor, with
   `SendMessage`, and starts nothing; a message from the owner gets case 4's reply.

**The successor's first steps**, in the turn the old manager's "Hand-over done" message begins
(until then it only reads; the file then already holds the continuation rows):

1. Read the file, the brief files its rows name and the hand-over note. Write the `Config` line with the
   canonical checkout's `HEAD` (the commit this session loaded) and today's date as `checked`.
2. Restart each background watch from the note in this session (`run_in_background`).
3. For each continuation row whose hand-over note has arrived, write its full brief from the note
   (Step 5's lines included; read the issue first). Then try every queued start whose After
   condition holds (Step 6, sub-step 4). The app refuses starts in this turn, because another
   session's prompt began it, so expect the "Queued to start at your next message" line (in
   case 1's take-over below the turn is the owner's, so these starts, and case 3's, go ahead).
   The user's first message to this session typed in the desktop app releases them; over Remote
   Control they
   stay queued (Step 6, case 2). At that message, a continuation whose note hasn't arrived starts
   too, with the waiting brief of case 3 below.
4. From now on, each sweep also checks the previous manager's descendants, leaving out this
   session's own tree, and the previous manager itself (the sweep's step 4 gives the commands). Once
   every descendant of the previous manager is ready, offer the previous manager itself for
   archiving in the same multi-select, if its own check is ready too. When it is archived, mark its id `(archived)` on the `Previous manager:` line:
   the nightly sweep still traces standing requests through it, but no longer checks its tree.
5. Report in the Step 4 shape.

**When the hand-over doesn't finish cleanly** (dev-env#1738). No timers: each case is settled at
the owner's turn, a child's report or a status refresh.

1. **The old manager never sends "Hand-over done"** (it crashed, compacted or was stopped part-way).
   At each owner message until the hand-over is done, the successor reads the old manager with
   `get_session`. `working` or `needs_input` means it is still running: case 2. Any other state
   means it stopped, and the successor takes over:
   - First it judges which of steps 4 to 7 are done: step 4 from the header (`Manager:` still the
     old id means not done), the pins and the brief files; steps 5 and 6 from the audit log (the
     `handed-off` lines) and the Log lines the old manager wrote as it messaged each child; step 7
     from the old manager's stub (the journal's `sessions/<project>/` stubs that name its id).
     Then it writes `Manager: <successor id>` in the file's header (old id appended to `Previous
     manager:`), so the old manager, if it wakes, sees it is no
     longer the manager, and messages it "Taking over the hand-over at step <n>; write nothing
     more to the file and stop." An old manager that gets this message stops at once and writes
     nothing.
   - It does the undone steps itself, with these substitutions: in step 4 it retitles the old
     manager `<Slug> workstream coordinator (retired)`, detaches itself (if `detach_session`
     refuses, it says so in its report), pins itself and unpins the old manager; in step 5 it
     runs `housekeeping.py sessions … --session <old id> --descendants-of <old id>
     --exclude-subtree <successor id>`; in step 7 it writes or updates its own stub and sends no
     "Hand-over done".
   - It writes the old manager's own `handed-off` line if missing, logs "took over the hand-over
     at step <n>", and goes on with its first steps in the same turn. Unlike their step 3, this is
     the owner's turn, so its starts go ahead (over Remote Control they stay queued, Step 6 case
     2). Its report opens with step 8's "Archived", "Handing over" and "Stays" lines.
2. **The owner writes to the successor while the hand-over still runs.** The successor writes
   nothing, starts nothing, asks nothing and skips the config check. It answers with the Step 4
   report built from the file as it stands (no live PR or child-session reads, only case 1's read
   of the old manager; the table says "as of <Updated>", and Waiting on you entries say "asked
   once the hand-over finishes"), under one line: the hand-over is still running in
   `[<old title>](#<old id>)`; send any message once that session reports done, or if it stops
   without reporting, and the successor then starts what's queued (case 1 if it stopped). If
   the old manager is `needs_input`, the line also copies its open question and says to answer
   it there first.
3. **A child's hand-over note hasn't arrived by the owner's message.** The successor starts the
   continuation anyway, with the brief "Continue `<stream>` (row <n> of
   `~/.claude/workstreams/<slug>.md`) from `<child id>`, whose hand-over note hasn't
   arrived. Write nothing and start nothing until `<successor id>` sends you the path of your
   brief file (and of the note, if there is one); then follow the brief." Title it
   `<stream>, part <n> (<YYYY-MM-DD HH:MM>)` (Step 6). Its Session cell reads
   `<name> (<id>), waiting for the note from <child id>`. When the note arrives (an event turn,
   where messages work and starts don't), the successor writes the full brief to
   `<stream>-brief-<YYYY-MM-DD-HHMM>.md` in the folder holding the hand-over note (step 2; never the workstreams folder itself), sends the continuation both
   paths with `SendMessage`, and drops the "waiting" from the cell. No second owner message is
   needed.
4. **The owner writes to the old manager after the hand-over** (its file's header names another
   session as `Manager`). It acts on nothing. It replies in one line: the manager is now
   `[<Slug> workstream coordinator](#<successor id>)`, the owner's message quoted back to paste
   there, and that any open answer will be asked again by the successor.
5. **A child doesn't answer the re-home message.** At each status refresh in a later turn than
   the message was sent, the successor checks each child the manager's hand-over note names that
   hasn't sent its own note, and records the count in its Waiting on cell (`no note; refresh
   <n>`), so a compaction doesn't lose it.
   - At the first such refresh, whatever its state, send the re-home message once more, adding
     "If you can't finish, push what you have now and push nothing after: the branch may be taken
     over.", and log it.
   - At the next refresh with still no note, or once the child failed, stopped or was archived,
     put it under Waiting on you and ask through `AskUserQuestion`, "Take its branch over" or
     "Wait for it" (asked again at each later refresh until a note comes).
   - On "Take its branch over": stop the child with `stop_session` if it is still `working`, so
     two sessions never push to one branch. Read its worktree (`get_session` gives its folder):
     `git -C <folder> status --short` and `git -C <folder> log @{u}..`. Commit tracked changes
     only (`git add -u`) as a work-in-progress commit and push. If a rebase or merge is in
     progress, the folder is a canonical checkout, there is no upstream, or the push fails, do
     none of this: put it to the owner with what you found. Then write the brief
     file from the child's branch, PR and stub (`sessions/<project>/` in the journal, the
     stream's repo), telling the continuation to write the child's journal entry too (the child
     can't), and send its path to the waiting continuation (case 3), or start one if there is
     none. A note that arrives after this is forwarded to the continuation as information.
   - The child gets at most two messages in all: step 6's re-home message (which is also its
     stub request) and this re-send. A child taken over gets no stub request from later sweeps,
     which would wake it; the continuation's stub records its work. It stays unarchived, listed
     with archive criterion 5 unmet, until the owner resumes it to write its own stub.
