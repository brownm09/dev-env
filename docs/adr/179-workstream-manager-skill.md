# ADR-179: A Workstream Manager Skill Keeps Its State in One File and Queues Starts the App Refuses

**Date:** 2026-12-12
**Status:** Accepted
**Closes:** [dev-env#1638](https://github.com/brownm09/dev-env/issues/1638), [dev-env#1640](https://github.com/brownm09/dev-env/issues/1640)
**Tags:** skills, sessions, manager, tiles, compaction, claude-md, terminal
**Related:** [ADR-046](046-post-merge-followup-tiles.md), [ADR-091](091-journal-stop-check-archive-reminder-blocking.md), [ADR-109](109-tile-gate-deferral-question-trigger.md), [ADR-159](159-instruction-files-hold-rules-not-stories.md)

---

## Context

Two long-running manager sessions (2026-12-08 to 2026-12-12) drove workstreams through child
sessions. The user asked for status about 20 times and got a different shape each time, asked "is
#N in any workstream?" 5 times with nothing on disk to answer from, and watched one manager compact
53 times and rebuild its picture from each summary. The managers also asked "should I start X: yes,
or not now?" about 12 times; every answer was yes. Analysis: engineering-journal
`sessions/dev-env/reports/2026-12-12-manager-session-prompt-analysis.md`.

Part of the asking is the desktop app: it refuses `start_session` in a turn another session's
message or an automated event began (except a side-session event that continues the user's own
turn), and 194 of 311 turns in one manager were such turns. The global *Don't ask* tile rule forbids
turning a known follow-up into a scheduling question, but said nothing about a start the app
refuses, so the managers fell back to proposing a card and asking.

The global `CLAUDE.md` is near its size ceiling, and dev-env#1637 asks that new behaviour go into
skills or edits of existing lines rather than new rules.

## Decision

1. **A `/workstreams` skill** (`claude/skills/workstreams/SKILL.md`) carries the manager protocol.
2. **One file per manager is the state:** `~/.claude/workstreams/<slug>.md`, machine-local, with
   fixed sections (Streams, Queue, Not started, Log). Every issue is written `<repo>#<N>`, so one
   grep over the directory answers "is #N in any workstream?" for every repo and every manager. The
   manager writes it before replying, after each child report, start and merge, and before an
   expected compaction, and reads it first after one. The manager is its only writer; children
   report a fixed row line.
3. **One status shape:** a numbered table of the open streams, then a Waiting on you list with a
   link per item, then Not started.
4. **A refused start is queued, not asked about.** The *Don't ask* line in the global `CLAUDE.md`
   gains one sentence: work the user asked to start that the app refuses in an event turn is queued
   and started with the rest of the queue at the user's next turn. The skill holds the procedure,
   and the queue holds each brief so it survives compaction.
5. **One sweep** (`/workstreams sweep [--dry-run]`) starts what's ready in the session family,
   routes what waits on the user, and offers to archive descendants that meet the six archive
   criteria, asking once for the whole list unless the user's own words already asked.

## Alternatives rejected

| # | Alternative | Why it lost |
|---|---|---|
| 1 | A new global `CLAUDE.md` rule section for managers | Loads in every session though few are managers; the file is at its size ceiling and dev-env#1637 caps new rules |
| 2 | Keep the file in the app's shared notes folder (`side-session-notes/local_<id>`) | The top session isn't told its own folder's path, the folder lives under the app's AppData and goes with an uninstall, and a second manager can't find the first one's file for a cross-stream lookup |
| 3 | Keep the state in engineering-journal | A commit per child report on a branch every session shares; churn and races for state that only matters while the manager runs |
| 4 | Keep it in agent memory | Memory is a private cache scoped to a project and loaded as background; it isn't the shape a grep or a fresh session reads |
| 5 | Let children update their own rows | Several writers to one file race; one writer with a fixed report line doesn't |
| 6 | Propose a card for a refused start and ask "yes, or not now?" | The observed behaviour: about 12 questions, all answered yes |
| 7 | Propose a card for a refused start without asking | The card is a second copy of the queued start, and once out of view it is easy to miss; the queue survives compaction and runs on the next turn without a click |
| 8 | A script for the issue lookup and the sweep | The lookup is one grep; the sweep reads app state only the session's tools can reach, so a script would only wrap the instructions |

## Consequences

- A manager's state survives compaction as well as its last file write; a write skipped before a
  compaction loses at most the change since.
- The file is per machine, like the manager. A manager moved to the other machine starts a new file
  from `list_sessions` and the PRs.
- The queue rule depends on the app's present refusal behaviour. If the app starts allowing starts
  in event turns, the queue stays empty and the rule is inert.
- Whether real managers follow it is checked against a transcript after merge
  (dev-env#1640's third criterion), not by a hook: no gate is introduced.

## Amendment 1 (2026-12-22): coordinated sessions hand over to the coordinator

**Closes:** [dev-env#1730](https://github.com/brownm09/dev-env/issues/1730)

On 2026-12-22 a lifting-logbook child session that ran out of context proposed a "continue in a
fresh session" card and asked the owner where to continue, and the manager relayed it as "starting
it takes your click" in an event turn instead of queuing the start under decision 4.

**Decision.** A session a coordinator started never leaves the user a hand-off or follow-up card
and never asks whether to continue in a fresh session. It writes a hand-over note in the group's
shared notes folder and messages the coordinator, which starts the continuation, queuing it under
decision 4 when the app refuses (an event turn, or over Remote Control) and starting it at the
user's next message. The `/workstreams` brief (Step 5) carries the rule to every child, and the
global `CLAUDE.md` hand-off bullet states it. This narrows [ADR-113](113-cross-session-handoff-tiles.md)
for coordinated sessions only; a session nobody coordinates still hands off with a tile.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Keep ADR-113's card for coordinated children too | The card puts a click on the owner for work the coordinator can start, the manual step a coordinator exists to remove |
| 2 | The child starts its own continuation session | A child's start lands outside the coordinator's file and family bookkeeping, and the app refuses it in the event turns children mostly run in |
| 3 | A new ADR | The rule extends decision 4's queue to a new source of starts; it is reversible together with it |

**Consequences.** The coordinator's Queue gains hand-overs as a source of items. Whether children
follow it is checked against a transcript, not a hook: no gate is introduced.

## Amendment 2 (2026-12-23): a manager hands over to a successor through `/workstreams handover`

**Closes:** [dev-env#1735](https://github.com/brownm09/dev-env/issues/1735)

On 2026-12-23 the lifting-logbook manager handed the role to a new session by hand. It wrote the
workstream and briefs files, started the successor and detached and pinned it, archive-checked 22
children, chased missing stubs, and sent loose follow-ups in several messages. Every successor
hand-over improvised that sequence. The owner set the rule "nest the unarchivable child sessions
under the new session when creating a successor" and asked for the procedure as a skill, designed
and approved before it was built. The design and the owner's three decisions are on the issue.

Three platform facts shaped it. (1) No session tool re-nests a session: `detach_session` only moves
a session the caller started to top level, and "Nest under" is a sidebar action only the user can
take. (2) A child's turn-end notes go to the session that started it. (3) A successor started by
another session can't start sessions in its first turn; the user's first message to it releases
them.

**Decision.** A new `handover` mode, Step 7 of the skill:

1. **Trigger:** only when the owner asks, or when the config check finds a commit on dev-env's
   `origin/main` since the manager's recorded `Config` sha that touches the skill, `/housekeeping`,
   the global `CLAUDE.md` or this ADR. A running session keeps the rules it loaded, so such a
   merge is otherwise invisible to it. This is the owner's choice over a context threshold.
2. **Carry-over:** the old manager freezes the file and briefs, copies open questions verbatim,
   files every loose follow-up as an issue with a row, and writes a hand-over note for what has no
   column (scheduled tasks, background watches, children mid-task). It starts the successor, then
   detaches and pins it, rewrites ids, and points any scheduled task that names it at the
   successor.
3. **Unarchivable children are re-homed by continuation**, the owner's choice. A child that still
   has work finishes its current step, pushes, writes a hand-over note and stops. The successor
   starts its continuation, which nests under the successor by construction. A child with only
   bookkeeping left stays put, and the successor's sweep over `--descendants-of <Previous manager>`
   archives it later, then the old manager itself.
4. **Journal and report:** the old manager records the hand-over in its own stub. It tells the
   owner to send the successor any message, which releases its queued starts, and then only
   forwards stray reports.
5. **Daily archive sweep**, added to the issue by the owner mid-design. A new routine,
   `workstreams-archive-sweep`, runs at 04:15 local (the owner's 4 am, clear of
   `prune-stale-worktrees` at 04:00) on every machine, because workstream files and
   sessions are machine-local. The owner decided three points:
   - **Scope:** each manager's descendants, and its previous manager's.
   - **Agreement:** a standing request in the workstream file, quoted and dated in the owner's own
     words and naming the owner's message it came from. The run traces that message with
     `list_events` before it relies on the line, because a model writes the file. Without one, or
     when the trace fails, the sweep only checks, asks for stubs and reports.
   - **Report:** a sweep file plus a message to the manager, which shows the result in its next
     status report.

   An unattended run archives only a session whose every criterion is confirmed, and never one
   that is pinned, busy, or the current manager. It asks sessions missing a post-merge stub to
   write it (at most three times), and archives them on a later run. It runs in auto mode, not
   bypass: both let `archive_session` through without an approval nobody is there to give, but
   auto keeps the safety classifier on a run that reads text other sessions wrote.
6. **Archive audit log**, the owner's further ask so a mistake can be traced back. Every path that
   archives (the routine, `/workstreams` sweep and handover, `/housekeeping`) logs through
   `housekeeping.py audit` to `~/.claude/workstreams/archive-audit.jsonl`: one line per session,
   with its criteria and evidence, the agreement, the action and the result. A `will-archive` line
   is written before any archive call, and the result line after it. An archive without an
   agreement or a confirmed criterion is logged with a warning, never refused: the log is a
   record, not a gate. `unarchive_session` undoes an archive found there.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Detach each child and ask the owner to "Nest under" the successor | One manual drag per child at every hand-over, the intervention a coordinator exists to remove; and it is unverified whether a user's nesting re-routes turn-end notes |
| 2 | Detach and re-point only | No nesting at all, against the owner's rule, and the sidebar loses the family |
| 3 | A separate `/successor` skill | It would duplicate or point into the file, briefs, sweep and queue this skill already owns |
| 4 | Hand over on a context threshold (about 350k tokens) | The owner chose to keep timing in their hands, plus the config-change trigger |
| 5 | Sweep every open session, or only pinned ones | All sessions needs an agreement covering sessions no manager owns; pinned-only misses managers' children |
| 6 | One global archive approval in `claude/CLAUDE.md`, or no unattended archiving | The first is broader than any request the owner made; the second keeps a manual step every day |
| 7 | The audit log refuses an archive lacking an agreement or a confirmed criterion | An uncalibrated check may report but not block; refusing to log would lose the very record a mistake needs |
| 8 | Save the routine in bypass mode | It gives an unattended run that reads other sessions' text unscreened shell and file tools; auto mode lets `archive_session` through too |

**Consequences.** Each hand-over costs one extra session per child that still has work
(subscription tokens to read a note). The old children's rows stay under the old manager until
their PRs merge. The config check costs one non-interactive `git fetch` a day, and a `claude/CLAUDE.md` commit
triggers a hand-over only when it changes the coordinating, archive or journal rules. When the app
gains a way to re-parent a session, step 3 can move the child itself instead. Whether managers
follow the step is checked against a transcript, not a hook: no gate is introduced.

## Amendment 3 (2026-12-23): handed-off work, unpushed commits, and stubs at a hand-over

**Context.** Under archive criterion 1, a session whose open PR a successor took over waited for
that PR to merge, days after its own work ended: lifting-logbook's macrocycle slot part 2 and its
PR #2795. Separately, archiving deletes a clean worktree, and a branch committed but never pushed
looks clean; the retroactive macrocycle session's #2790 branch existed only in its worktree until
2026-12-23. The owner asked for both to be handled, and for a hand-over to make each handed-over
session journal what it handed off
([dev-env#1735](https://github.com/brownm09/dev-env/issues/1735#issuecomment-7982034162); the
owner's decisions, [comment](https://github.com/brownm09/dev-env/issues/1735#issuecomment-7982512803)).

**Decision.**

1. **A PR held by a named successor meets criterion 1** when all three hold: the successor holds
   it (a commit on its branch after the hand-over, or its transcript naming it); a `handed-off`
   line in the archive audit log names the PR and the successor; and the old session's own stub
   gained a line naming the PR after the hand-over. `housekeeping.py sessions` checks the last two
   and leaves criterion 1 `null` for the transcript to settle the first. The global `CLAUDE.md`
   criterion says so.
2. **Commits on no remote block archiving.** `housekeeping.py sessions` reports an `unpushed`
   blocker for the session's worktree: its HEAD and every branch it had checked out, read from
   that worktree's HEAD reflog. A branch is safe when its commits are on a remote or a merged PR's
   head contains its tip, since a squash merge leaves the branch's own commits on no remote. A
   main checkout, which archiving never deletes, is not checked.
3. **A hand-over makes each re-homed child write or update its stub** with what it hands off and
   to whom, and the old manager logs a `handed-off` line for it.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Keep waiting for the successor's PR to merge | The cost the owner asked to remove |
| 2 | Count the audit line and stub alone | Both are written by the same hand-over; the successor's own action is the independent signal |
| 3 | Push unpushed branches automatically before archiving | An unattended push of branches nobody reviewed |
| 4 | Check every local branch in the repo | Other sessions' branches would block this one |
| 5 | Check only the worktree's current branch | A branch the session switched away from would be lost |

**Consequences.** The `unpushed` check runs a few `git` commands per session and, for a branch
with commits on no remote, one REST call for its PRs. A session with a scratch branch it never
meant to keep is held until someone deletes the branch on purpose. The check is a blocker, not a
gate over unknown inputs: it reports a fact about commits, calibrated by tests on a local-only
commit, a pushed one, a squash-merged one and a branch left in the reflog.

**Changes from the second review (2026-12-23,
https://github.com/brownm09/dev-env/pull/1737#issuecomment-7983539199).**

- *The config check no longer starts a hand-over.* A relevant dev-env change puts "Hand-over due"
  in the status report, and the hand-over runs once the owner agrees. Starting the successor
  with `initiation: "user_asked"` on a trigger the owner never typed would label it the owner's
  request. Rejected: starting it as the session's own initiative (a successor nobody asked for,
  holding the workstream file).
- *A successor-held PR needs signals from two other sessions.* The successor or a continuation
  must name the PR as its work, and the stub line must be the handing-off session's own. A
  commit on the PR's branch no longer counts, because the child commits just before it hands off.
  The script matches the PR's full URL, repo included.
- *The `unpushed` check fetches and prunes first, and reads only branches the worktree acted on.*
  A stale remote-tracking ref no longer passes for a remote copy, and a branch the worktree only
  passed through (`refs/heads` is shared with every worktree) no longer blocks it. A main checkout
  checks its current branch. A PR closed without merging is left to a person rather than met.
- *More than one previous manager.* The file's `Previous manager:` line is a list, so a second
  hand-over before the first old tree is archived doesn't drop it from every sweep.
- *The audit log's lock is an operating-system lock,* released when its holder dies, so no stale
  lock is ever taken over; readers include the rotated files.

**Changes from the third review (2026-12-23).**

- *A previous manager must be confirmed by its hand-over record.* The `Previous manager:` line is
  written by sessions, so the nightly routine accepts an id only when its own `handed-off` audit
  line names the next manager as successor, and traces a standing request only to the manager or
  a confirmed previous manager. A stray id would otherwise put an unrelated tree under an
  agreement the owner gave elsewhere. Rejected: trusting the file, which the first two reviews did.
- *The fetch is bounded.* All fetches in one run share a 75-second budget, the process tree is
  killed at a timeout, SSH runs in batch mode, `FETCH_HEAD` is left alone, and a clone fetched in
  the last ten minutes is not fetched again. A clone left unfetched is "could not confirm", which
  blocks the archive rather than passing it.
- *Commits on a detached HEAD the worktree left count as unpushed,* and a folder that is not a git
  repository has nothing to lose.

## Amendment 4 (2026-12-23): pause and resume, and every start the app refuses

**Context.** The owner, 2026-12-23: governed work "should start right away until I ask for a
pause", with the pause as an action of the skill
([dev-env#1736](https://github.com/brownm09/dev-env/issues/1736)). The same day the
lifting-logbook manager, a successor started by its predecessor and already detached to top
level, had five starts refused while the owner was on Remote Control: "this session was started
by another session or forked from one, so it can't start sessions that way"
([dev-env#1739](https://github.com/brownm09/dev-env/issues/1739)). The owner gave the manager
standing permission to start every continuation and queued row when ready, and asked that each
"waiting on you" item link its session first and be asked through `AskUserQuestion`.

**Decision.**

1. **`pause` and `resume` actions.** A pause sets `held` on the named streams (or all not done),
   keeps their Waiting on text behind a `paused by you <date>; was: ` prefix and their queued
   items in the Queue (the start check skips a held stream), logs the owner's words, and tells
   each running child to stop at the owner's stop point or the next clean one. Only `resume` or the owner's words
   restart a paused stream; a resume starts every ready item in the same turn.
2. **Step 6 names four refusal cases** (event turn; Remote Control with a session-started
   manager; 5 sessions working; 10 starts per owner message), records the reason in the Queue,
   and releases the queue at the owner's next typed message, from the desktop app in the Remote
   Control case. A start over the per-message limit becomes a card at once, its Queue row removed;
   a card for another repo has a brief that creates a worktree there, since a card can't carry a
   folder. Over Remote Control the manager says one line and offers no card. The global *Don't
   ask* rule no longer says a refused start is never a card; it points to Step 6's cases.
3. **Step 4's Waiting on you** leads each entry with the session link
   ([dev-env#1697](https://github.com/brownm09/dev-env/issues/1697)) and puts each decision
   through `AskUserQuestion`, one per call.
4. **The hand-over keeps starting the successor as a session the old manager starts.** No tool
   makes a successor that can start sessions over Remote Control; Step 7 says so and points to
   the Step 6 fallback.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | A new `paused` state beside `held` | A second word for the same rule; every reader of State would need it |
| 2 | Stop-point flags on `pause` | Configurability nobody asked for; the owner's words say it |
| 3 | Detach the successor so it can start over Remote Control | Observed: a detached successor is still refused |
| 4 | Start the successor as a card the owner clicks | Unverified, and cards aren't shown over Remote Control, where the problem occurs |
| 5 | Retry refused starts each turn | Every event turn is refused the same way |

**Consequences.** Over Remote Control a successor's children still wait for a desktop message;
the manager now says so in one line instead of queueing silently. Each decision costs the owner
one dialog rather than one line in a list.

## Amendment 5 (2026-12-23): draining a manager

**Context.** The owner told the lifting-logbook manager: "Finish the work (child sessions)
currently in-progress here, then handover to a new session (once all in-progress changes to
/workstreams have completed). Don't allow any new work to be started in this session unless I
explicitly override", and asked for the skill to say so
([dev-env#1744](https://github.com/brownm09/dev-env/issues/1744)). Amendment 4's `pause` stops
children at the next clean point, and Amendment 2's hand-over moves work at once; neither lets
children finish while nothing new starts, nor waits for the skill itself to settle.

**Decision.**

1. **A `drain` action** (Step 6, *Drain*), recorded as a `Draining:` header line quoting the
   owner's words, so it survives compaction. While it is on, no start check, sweep, resume or
   hand-over note starts a session or proposes a card; ready items queue with `draining` for the
   successor. Only a message the owner typed naming what to start overrides it, and the owner's
   words end it.
2. **Running children are told to finish their current item** through merge and post-merge,
   report, and stop, taking nothing new even where their brief says to carry on.
3. **The hand-over waits for in-flight `/workstreams` changes**, checked live at each refresh,
   report and owner turn: open dev-env PRs touching `claude/skills/workstreams/`, and running
   dev-env workstream rows on `/workstreams` issues. A PR no session is working on is put to the
   owner once (wait, or hand over without it). The canonical checkout must be at `origin/main`
   before Step 7 runs, so the successor loads the final skill.
4. **A finished drain is Step 7's third trigger**, its request standing as the agreement. The
   drain ends with the old manager: it removes the `Draining:` line before freezing the file, so
   the successor starts the queued work as usual.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | `pause all`, then `handover` | Pause stops children mid-item; the hand-over then re-homes half-done work |
| 2 | A `handover --drain` flag | The drain lasts many turns and must survive compaction; a flag on a one-shot action has nowhere to live |
| 3 | Wait on every open PR touching the skill | Stale PRs (dev-env#1706, dev-env#1670) would block the hand-over indefinitely |
| 4 | Freeze the in-flight list when the drain starts | Misses a skill PR opened during the drain, so the successor could load a superseded skill |

**Consequences.** A draining manager can sit idle for hours while children finish; the status
report says what it waits on. Each stale skill PR costs the owner one dialog.

## Amendment 6 (2026-12-23): the manager runs the user's step

**Context.** Amendment 4's status report puts each decision to the owner through
`AskUserQuestion`. The owner then found the manager giving them commands it could have run
itself, and once putting a command inside a question
([dev-env#1731](https://github.com/brownm09/dev-env/issues/1731) and its comment). The global
*User-Actionable References* rule already says to check whether this machine can run a step
before handing it to the user. The skill hadn't applied it to its own waits.

**Decision.**

1. **A question offers choices, never a command.** After the answer, the manager runs the step
   itself (a `switchyard answer`, a resume, a `gh` command such as a deploy approval) and reports
   the result. An answer to a child's question still goes to the child.
2. **Keystrokes only the owner may type go through the Terminal panel.** The manager starts the
   command there (`run_in_terminal`), links the tab, says what to type, and reads the result with
   `read_terminal`. The secret never enters the conversation.
3. **A Switchyard entry keeps its filled-in commands** (the global rule on what a Switchyard wait
   shows), says that the manager runs the one picked, and leads with its run's PR URL.
4. **The sweep routes the same way** (Step 6, sub-step 3), so a sweep and a status report never
   differ in what they ask.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Keep handing the owner commands to copy | Costs the owner a step the signed-in machine can take, and breaks the global rule |
| 2 | Put the command in the option label | The owner ruled it out: a question is for choosing, and a long command hides the choice |
| 3 | Ask for a secret in chat | It would stay in the transcript and the journal |
| 4 | Drop the commands from Switchyard entries | The global rule says a Switchyard wait shows its filled-in command, which lets the owner check what will run |

**Consequences.** The manager makes one more tool call per answer, and a secret costs a second
round trip (the owner says it's done). A step the machine can't take, such as a page in another
account or a phone, still goes to the owner with its link and steps.

## Amendment 7 (2026-12-23): when the hand-over doesn't finish cleanly

**Context.** The usability tests of Amendment 2's hand-over (PR
[#1737](https://github.com/brownm09/dev-env/pull/1737)) found five ways it stalls or makes the
owner write again ([dev-env#1738](https://github.com/brownm09/dev-env/issues/1738)):
1. the old manager never sends "Hand-over done"
2. the owner writes to the successor early
3. a child's note arrives after the owner's message
4. the owner keeps writing to the old manager
5. a child never answers

**Decision.** Step 7 gains *When the hand-over doesn't finish cleanly*, with one rule per case.
None uses a timer: each is settled at the owner's turn, a child's report or a status refresh.
1. At each owner message until the hand-over is done, the successor checks the old manager. If it has stopped, the successor judges which steps are done, takes the header, tells it to stop writing, finishes the old manager's undone steps 4 to 7, and logs that it took over.
2. While the old manager still runs, the successor writes nothing and answers with a read-only report from the file, under one line saying one more owner message is needed after "Hand-over done".
3. A late child's continuation starts at the owner's message with a brief to wait. The successor forwards the note's path when it arrives, since messages work in event turns.
4. The old manager acts on nothing, and points the owner to the successor with their message quoted. A manager that finds another session in the file's `Manager:` line, or gets the successor's take-over message, stops and writes nothing. Children accept a re-home message from the session that line names. An old manager waiting on the owner (`needs_input`) has its open question copied into the successor's reply, so the owner answers it there.
5. A silent child gets one more message at a later refresh, asking it to push what it has. After that, the owner chooses "Take its branch over" or "Wait for it". Taking it over stops a child still working, so two sessions never push to one branch, and commits and pushes anything left in its worktree, so nothing is lost; the continuation writes the child's journal entry.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | A time-out on "Hand-over done" | Needs a timer or polling |
| 2 | Ask the owner whether to take over a stopped hand-over | Their message to the successor is the go-ahead |
| 3 | The successor takes over while the old manager still writes | Two writers of one file |
| 4 | Keep a late child's row queued until the owner's next message | The stall the issue reports |
| 5 | The old manager forwards the owner's message for the successor to act on | Another session's message is information, not the owner's instruction |
| 6 | Re-ask a silent child at every refresh | Never resolves |

**Consequences.** A successor can finish another session's hand-over steps; the audit log and
Log line record that it did. A late child costs one idle session until its note arrives.

## Amendment 8 (2026-12-26): a repeated title carries a part number or date

[dev-env#1756](https://github.com/brownm09/dev-env/issues/1756). Successor managers and stream
continuations reused their predecessor's title, so the sidebar showed several sessions with one
name. The owner, 2026-12-23: "As a rule, if you're going to use the same name for successor
sessions, provide a date or other identifier in the name so I know which one is the newest."

**Decision.** A start whose title would repeat an earlier session's adds a part number and the
local date and time (Step 6), such as `Grouping, part 3 (2026-12-23 14:40)`. The successor
manager is titled `<Slug> workstream coordinator (<YYYY-MM-DD HH:MM>)` (Step 7), and a
continuation started before its note arrives is `<stream>, part <n> (<YYYY-MM-DD HH:MM>)`, not
`<stream> (continued)`. The global `CLAUDE.md` hand-off bullet states the rule for every session.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Rely on the retired manager's `(retired)` suffix | Says which is old, not which of several new ones is newest |
| 2 | A hook that checks titles | No tool call says a title repeats an earlier one; the rule is cheap to follow |
| 3 | A part number alone | Coordinators have no part number, and a date shows age at a glance |

**Consequences.** Titles grow by about 18 characters.

## Amendment 9 (2026-12-27): a standing approval to start, and a card for each refused start

[dev-env#1757](https://github.com/brownm09/dev-env/issues/1757). Refused starts waited in the
Queue for the owner's next typed message, and the owner kept typing "start the queued ones" to
release them. The owner, 2026-12-23: "Can you store my approval for starting queued sessions? I
don't mind starting the session with a message, but I shouldn't have to continue prompting you to
start queued work." Asked how to handle a refused start, they chose "Cards too".

**Decision.** This reverses alternative 7 of the original decision.

1. The owner's approval to start queued work is recorded once, as a standing request, and the
   start check runs at every turn the app allows: the owner's typed turns of any content and the
   side-session-event turns that continue them.
2. Every refused start also gets a card (`own_initiative`, the item's full brief). In cases 1 to 3
   the item stays queued with `card <task_id>` in its Queued cell; case 4 keeps Amendment 4's rule
   (the card replaces the Queue row). Before the manager starts a carded item itself, it calls
   `dismiss_task`; if the card was started or isn't withdrawn, the item is skipped, and a start
   refused after the dismissal gets a new card. A pause or a drop dismisses the card too. Only
   the proposing session can dismiss a card, so a manager handing over (Step 7, step 1)
   dismisses every Queue card first.
3. The global *Don't ask* line says a refused start gets a card and starts at the next allowed
   turn without the owner asking again.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Keep alternative 7's reasoning: no card, since it is a second copy | The second copy is now made safe by `dismiss_task` before every self-start, and the owner chose cards |
| 2 | Make cards opt-in per manager | One owner, who chose them; an option nobody else would set is configurability nobody asked for |
| 3 | A new `Card` column in the Queue | A format change for every reader of the file, older files included; the Queued cell already holds the refusal's details |

**Consequences.** Each refused item costs one card and, at its start, one `dismiss_task` call.
Cards proposed over Remote Control aren't shown there; they appear when the owner is back at the
desktop app.

## Amendment 10 (2026-12-27): priority, and a skill change reaches every manager at once

[dev-env#1811](https://github.com/brownm09/dev-env/issues/1811). The owner, 2026-12-27: "Can I set
relative and global priority of workstreams (for when resource constraints come into play)? ... I
would like to reserve a priority 0 for anything I want or need done immediately. Of the current
work, any changes to workstream managers should be priority 0 and automatically propagated to all
unarchived workstream managers. I would like mobile work to be the next highest priority. The only
priority that can be shared is 0." Later the same day: priority 0 starts even above the memory
hold line ([dev-env#1794](https://github.com/brownm09/dev-env/issues/1794)), which holds priority 1
and below. Asked how mobile work is identified, they chose a stream label.

**Decision.**

1. Every stream has a Priority cell; a Queue row inherits its stream's or sets its own. Lower
   starts first. 0 is shared and first in, first out by Queued time; every other value is unique
   among streams that are not done. Changes to workstream managers are 0; a stream labelled
   `mobile` (`1 mobile`) takes the lowest numbers after 0.
2. Each manager has a global priority in a machine-wide registry,
   `~/.claude/workstreams/managers.json`, with the same rule. Across managers, 0 items go first
   in arrival order, then by manager priority, then by item priority.
3. Priority matters only when resources are short: memory above the hold line, the app's
   5-working or 10-per-message limits. Above the hold line only priority 0 starts. Before starting
   a priority 1+ item then, a manager yields to an earlier-ranked row of another open manager that
   is waiting for a resource, and messages that manager once. It yields for one of its own allowed
   turns at most, since the other row may wait on an owner message to its own manager.
4. `claude/scripts/workstream-priority.py` checks a file (refusing a duplicate non-zero
   priority), orders a Queue or every manager's, registers a manager and lists the managers to
   notify.
5. A merged manager change (one path list in Step 7: the skill, housekeeping, the priority script,
   this ADR, and coordinating rules in `claude/CLAUDE.md`) is sent to every open registered manager by the merging session
   (dev-env's `CLAUDE.md`), and the manager reloads it in place, from `origin/main`, with no
   question and no hand-over. The daily config check stays as the backstop, now reloading instead
   of asking for a hand-over. This reverses Amendment 2's config-check trigger: a hand-over now
   runs only when the owner asks or a drain ends.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Mobile work as a list of repos | lifting-logbook holds both web and mobile streams, so a repo can't tell them apart; the owner chose the stream label |
| 2 | Mobile work as a GitHub issue label | Needs the label in every repo and a `gh` read at each start; the manager already knows what each stream is |
| 3 | One global ranking of every stream across managers, no manager priority | The owner asked for both global and relative priority; one list would make every manager renumber when another adds a stream |
| 4 | Keep the config check's hand-over and make it automatic | A successor's starts wait for an owner message typed in the desktop app (case 2), so an automatic hand-over stalls queued work; rereading the changed files gets the new rules without that |
| 5 | A hook on `gh pr merge` that prints the reload instruction | A new wired hook and its tests for something one rule line in dev-env's `CLAUDE.md` covers; the config check backs it up |

**Consequences.** Each manager keeps a Priority column and a registry entry, written at its next
write after this lands. A reload adds the new skill text to a manager's context rather than
starting it fresh, so a manager long past several reloads may still prefer a hand-over, which the
owner can ask for.

## Amendment 11 (2026-12-27): mobile work is priority 0

[dev-env#1818](https://github.com/brownm09/dev-env/issues/1818). Hours after Amendment 10, the owner
told the lifting-logbook-lg manager "Mobile work is P0", and that manager began labelling its mobile
streams `0 mobile`. Asked by the dev-env-high manager whether this holds for every manager, the
owner answered on 2026-12-27: "Yes, mobile is 0".

**Decision.** This replaces the mobile half of Amendment 10's decision 1. Mobile work, a stream
labelled `mobile`, is priority 0 (`0 mobile`) for every manager: it shares 0 with changes to
workstream managers, first in, first out by Queued time, and like every 0 item it starts even above
the memory hold line. `workstream-priority.py check` no longer ranks mobile streams against the
rest; it refuses a `mobile` label on any priority other than 0, so a file still holding `1 mobile`
is fixed at its next write. A manager's registry priority no longer favours mostly-mobile managers:
their mobile items are 0 already.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Keep mobile at the lowest numbers after 0 | The owner's rule is mobile at 0, and lifting-logbook-lg already runs that way |
| 2 | Accept a non-zero `mobile` label silently | A file still at `1 mobile` would start its mobile work behind every 0 item, against the owner's rule, with nothing to say so |

**Consequences.** Mobile work now competes with manager changes for first place in arrival order,
and starts while memory is above the hold line, so a manager with many mobile streams can start
more sessions under memory pressure than before.

## Amendment 12 (2026-12-27): the archive check runs itself after every slot-count of merges

[dev-env#1775](https://github.com/brownm09/dev-env/issues/1775). On 2026-12-23 the owner, finding
more than 20 finished children in one manager's family, asked for housekeeping "every five sessions
that complete instead of waiting for the overnight job"; dev-env#1802 then added the
`Archive check:` header line, counting finished children, and offered the check once five had
finished. On 2026-12-26 the owner changed the trigger, in the lifting-logbook-lg manager: cleanup
"after every N merges from this manager, where N is the number of slots (parallel work that can be
completed at a time)".

**Decision.** The header line counts PRs the manager's family has merged since the last check
(`· merged since: <N>`), each counted once, in the write of the Log line that records the merge. The
check is due once the count reaches the slot count, the app's limit of sessions working at once
(5). When due, the manager runs the sweep's steps 4 and 5 itself in that turn, without being asked;
step 5 still asks the owner before archiving anything, and clears each archived session's disk
assets. The nightly `workstreams-archive-sweep` routine stays as the backstop. A file in the older
`finished since` form is rewritten at its next write, counting the Log's merge lines since its check.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Keep counting finished children, five to a check | The owner replaced it with the merge count on 2026-12-26 |
| 2 | Keep offering the check as a question when due | The owner asked for the check to run without waiting to be asked; only archiving needs their answer |
| 3 | A per-manager slot setting in the workstream file | No manager runs below the app's limit, and nobody asked for the setting |

**Consequences.** A busy manager pays the check's cost (`housekeeping.py` fetches every clone, up to
five minutes) about once per five merges, and the owner gets one archive question at that cadence
instead of none until they ask.

## Amendment 13 (2026-12-27): priority never overrides a resource limit

[dev-env#1823](https://github.com/brownm09/dev-env/issues/1823). Amendment 10 (dev-env#1811) let
priority 0 start above the memory hold line, and Amendment 11 carried that to mobile work. On
2026-12-27 the owner reversed it, first through the two-emulator memory rules relayed by the
lifting-logbook-lg manager (rule 3: "Priority 0 no longer passes this hold"), then directly to the
dev-env-high manager: "Priority queue adjustment: as a rule, P0 should not exceed memory or other
computing resource constraints."

**Decision.** This supersedes the hold half of Amendment 10's decision 3 ("Above the hold line only
priority 0 starts") and Amendment 11's "like every 0 item it starts even above the memory hold
line". Priority only orders starts. No item, priority 0 included, starts past a resource limit:
memory above the hold line, the machine-wide test slot, the app's working-session limit, or any
other limit the owner sets (disk has no threshold yet). Above the hold line every ready item is
queued with `memory hold`, a run of starts re-reads memory before each one, and Step 4's Host line
ends `· starts held` with no exception. An item that has yielded once still waits on a resource
limit. Ordering, the cross-manager yield and 0's first-in, first-out rule are unchanged.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Keep the exception for changes to workstream managers only | The owner's rule is "as a rule", with no carve-out |
| 2 | A second, higher hold line for priority 0 | Nobody asked for it, and dev-env#1794 is still settling the one line |

**Consequences.** Work the owner wants at once waits while memory is high, as every other item
does, and starts first once the Host line drops under the hold line. Two emulators plus several
sessions can no longer push the host past the line through priority 0 starts.

## Amendment 14 (2026-12-28): priority 0 runs the cross-manager yield check too

[dev-env#1826](https://github.com/brownm09/dev-env/issues/1826). A fresh-agent usability test of
PR #1825 found that Amendment 10's decision 3 ran the cross-manager check (`order --all`) only
before a priority 1+ start, while the skill also said priority 0 yields to "an earlier 0 waiting for
the same slot". No step let a 0 item see another manager's 0, and "same slot" was never defined.

**Decision.** While resources are short, the yield check runs before every start, priority 0
included. `order` already ranks every 0 row first by Queued time across managers, so a 0 item can
only find an earlier 0 ahead of it, and it yields to one only when that row waits for a resource
(`memory hold` or `5 working` in its Queued cell), the same test every priority uses. "Same slot"
is dropped. The same change states three things the skill had left to examples: a refusal is
recorded in the Queued cell exactly as the refusal table spells it, the hold line in force is
written as a number (90% memory, interim, replaced by the change that settles dev-env#1794), and
the Host line's three endings are set by the memory reading alone, never by an app refusal. An
unread memory figure (`· starts unknown`) holds starts as `· starts held` does, since a limit that
can't be read can't be shown to be clear (fail-safe default). The yield check runs only while
memory is at or under the line: above it nothing starts, so a yield message would ask the other
manager to start past the hold.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Drop the "earlier 0" exception | It breaks first in, first out for 0 across managers, which Amendment 10 set |
| 2 | Keep "same slot" and define it per resource | The general rule already requires a resource wait, so a second definition adds nothing |
| 3 | Let an app refusal end the Host line `starts held` | The Host line reports the host; app limits lift per start and are already recorded per row |

**Consequences.** A priority 0 start while resources are short costs one `list_sessions` save and
one `order --all` run. `workstream-priority.py` is unchanged: it already ranks 0 by arrival and
reads the same two marks.

## Amendment 15 (2026-12-29): starts one at a time while short, "short" without a prediction, and ties

[dev-env#1828](https://github.com/brownm09/dev-env/issues/1828). The fresh-agent usability test for
dev-env#1826 found Step 4 and Step 6 text, older than Amendment 14, that left a manager guessing.

**Decision.**
1. `order <file>` sets a manager's start order; `order --all` is only the yield check.
2. While resources are short, sub-step 4 applies the hold first, runs the yield check once, then
   starts one item per message of the manager's, reading memory before each start, then
   `dismiss_task` on its card, then the start. Outside a shortage, independent starts still go in
   one message.
3. Resources are short when memory is above the hold line or unread, or while a row of this
   manager's Queue holds an app refusal (`5 working`, `10 per message`). "More items are ready than
   the app will take" is dropped, since only the app's refusal can tell.
4. Rows that tie in `order --all` keep its printed order, this manager's own rows first (the
   script's stable sort over its own file, then the others), so an item never yields to a tie.
   Registered means an entry in `managers.json`; open means the `Manager:` session is in the saved
   `list_sessions` result and not archived, as the script filters.
5. A re-refused item keeps its first Queued time, and `memory hold` rows get a chat line.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Keep all starts in one message while short | No memory reading between starts, so a batch can carry the host past the line |
| 2 | Count ready items against the app's limit to predict "short" | The limit isn't readable before a start; the refusal already records it |
| 3 | Change `workstream-priority.py` to break ties by manager priority | A code change for a case the current order already settles; documenting it closes the gap |

**Consequences.** A short turn costs one message per start. Two tied priority 0 items of two
managers can both start; the memory read before each start still holds the line.
`workstream-priority.py` is unchanged.

## Amendment 16 (2026-12-29): a yield survives a hold, a stopped stream's Next is queued, and `5 working` is retried

[dev-env#1831](https://github.com/brownm09/dev-env/issues/1831). The usability test for Amendment
15 found four older gaps in Step 6.

**Decision.**
1. `memory hold` keeps a `yields to <slug>, told <time>` note after it
   (`2026-12-28 09:00, memory hold, yields to dev-env-high, told 2026-12-28 10:05`). A row still
   holding the note has used its one turn of yielding and starts without the yield check. The row
   waits for memory, so other managers yield to it as to any `memory hold` row. A start refused
   again keeps the note too. A Queue row holding `memory hold` also makes resources short, so rows
   released from a hold start one per message with memory read before each, rather than in one
   batch that could carry the host past the line.
2. Before ordering, a stopped stream's Next is added to the Queue as a row (its full brief, its
   stream's priority, the time now), so `order` ranks it and the yield check sees it.
3. An item whose card the app refused is named in a chat line without "click its card", and a
   case 4 item, which has only its card, in a line saying to click it.
4. A `5 working` row is tried at every turn the app allows, the side-session-event turns that
   continue the owner's included, without counting working sessions first.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Record a yield in the Log instead of the Queued cell | The manager would have to search the Log at every start; the cell is already read |
| 2 | Teach `order` to read stream Next cells | A script change and a second format to parse, for what a Queue row already carries |
| 3 | Count `working` sessions in `list_sessions` before trying a `5 working` row | A prediction: the list may be cut at its limit and the app's count can differ; the refusal is the signal |

**Consequences.** A `5 working` row can be refused, and re-carded, at several turns in a row.
`workstream-priority.py` is unchanged; a test pins that a cell holding both notes still waits for a
resource and keeps its first Queued time.

## Amendment 17 (2026-12-29): "every turn" is bounded by the hold, and five Step 6 wordings

[dev-env#1833](https://github.com/brownm09/dev-env/issues/1833). The usability test for Amendment
16 found six older gaps in Step 6.

**Decision.**
1. The standing permission and sub-step 4 start ready items "within the hold and yield rules" of
   *Priority when resources are short*, so "every ready item at every turn" no longer reads as an
   unconditional start.
2. Sub-step 4 counts side-session-event turns only for work in this project, as refusal-table row 1
   already says; a start in another folder on such a turn goes through this session's folder with
   a `git worktree add` brief, like the Remote Control case, and is queued only if that start is
   refused too.
3. Sub-step 3 says one chat line per wording that applies, each naming only its own titles, so a
   turn with mixed refusals is not forced into one line.
4. A first refusal records the time now; a row already queued keeps its first time.
5. A click on a case 2 card shows when `dismiss_task` at sub-step 4 reports the card started, or
   `list_sessions` lists a session with its title; the clicked session's first report begins that
   turn even when the owner types nothing.
6. The `5 working` line promises a retry at the next message, not a start, with a card-less form
   for an item whose card was refused.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Move *Priority when resources are short* above sub-step 4 | A large reorder of text other sections cite; a pointer closes the gap |
| 2 | Bar starts in other projects on side-session-event turns | The worktree brief already makes them possible in this folder; refusing would strand the work |
| 3 | Poll `list_sessions` between turns to see card clicks | Polling is what the app forbids; the next allowed turn reads it anyway |

**Consequences.** Text only; `workstream-priority.py` and its tests are unchanged. A turn can now
print up to four refusal lines.

## Amendment 18 (2026-12-31): one start per message only for memory, and the dismiss rule stated once

[dev-env#1836](https://github.com/brownm09/dev-env/issues/1836). The usability test for Amendment
17 found ten older gaps in Step 6. Nine are wording; one changes a decision.

**Decision.**
1. A shortage of app limits alone (a Queue row holding `5 working` or `10 per message`) still runs
   the start order and the cross-manager yield check, but no longer starts items one per message.
   Starting one per message exists to read memory between starts (Amendment 15, alternative 1;
   Amendment 16, decision 1), so it now applies only while a row of a stream that is not `held`
   holds `memory hold`; a paused stream's row, which the start check skips, no longer makes
   resources short. This refines Amendment 15's decision 2.
2. Sub-step 4 holds the one statement of the dismiss rule (call `dismiss_task` before starting an
   item or before holding, yielding, pausing, dropping or handing it over), with the reason "Not
   withdrawn" means started: the app withdraws only a card nobody has answered. Every other place
   refers to it.
3. Step 6's opening names the exception to "always try the call": a hold of the manager's own
   (memory, a yield, a pause, a drain) tries nothing.
4. Refusal-table row 1 states the allowed turns positively; the desk-ping count includes case 2
   items whose card was refused; the yield rules are separate bullets; the sweep separates the
   manager's own cards from a child's; the no-workstream-file paragraph sits with the refusal
   sub-steps it uses; Drain's in-flight check is a list with its commands in code blocks.
5. In the sweep, a child's card whose work the manager starts is dismissed by the child, asked by
   `SendMessage` (a dismissal is not a start, so the child's event turn allows it), not by the
   owner, who can't call `dismiss_task`. If the child reports the card already started, the
   manager stops its own duplicate and tells the owner.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Keep one start per message for any shortage and only explain it | Nothing is read between starts that are short only of app slots, so the slowdown buys nothing |
| 2 | Drop app refusals from "short" altogether | The yield check would then not run while session slots are scarce, letting a lower-priority manager take them |

**Consequences.** A turn short only of app slots starts its items in one message again, after
the yield check. `workstream-priority.py` and its tests are unchanged.

## Amendment 19 (2026-12-31): a standing archive request may cite the owner's `AskUserQuestion` answer, verified by script

[dev-env#1847](https://github.com/brownm09/dev-env/issues/1847). Amendment 2 let the nightly sweep
archive only under a standing request naming a message the owner typed, traced with `list_events`.
On 2026-12-30 the owner gave that request by answering the lifting-logbook-lg manager's
`AskUserQuestion`. An answer has no typed message, so the 2026-12-31 sweep kept 8 sessions that met
all six criteria. Checking that case showed a second gap: `list_events` shows no event ids,
timestamps or tool results, so it could not trace even a typed message; that sweep read the
transcript with a one-off script.

**Decision.**
1. A standing request has two forms: `<date> (owner message <uuid>)` for a typed message and
   `<date> (owner answer <uuid>)` for the owner's answer to the manager's own `AskUserQuestion`.
2. `housekeeping.py verify-request` traces both, and the sweep uses only it. It finds the session's
   transcript through the app's own session record (`cliSessionId`) and accepts the event only when
   all of these hold: it is a `user` event of that session, not a subagent's, dated `<date>` in local
   time; and either the app recorded it as typed by a person (`origin.kind` `human`, not a hook or
   meta message) and some text remains once the blocks the app inserts into a person's turn
   (`<system-reminder>`, `<ci-monitor-event>`, `<side-sessions-event>`,
   `<cross-session-message>`, which quote hooks and other sessions) are cut out, or it is the one,
   non-error `tool_result` of an `AskUserQuestion` call made by the same session in the same
   transcript, carrying answers and recorded as a person's (`permissionDecision` `accept` from
   `user_temporary`, as on all 311 answered results in 300 recent transcripts). It prints the
   remaining text, or each question with its answer and any notes.
3. It fails closed: no record, no transcript, a file that can't be opened, an event not found, or
   found twice with different content is "not verified", and the sweep archives nothing for that
   manager. A damaged line is skipped, so it hides only the event on it.
4. The sweep judges an answer by its question and answer together: a "yes" counts only when the
   question asked for archiving on future runs without asking.
5. `verify-request --find '<words>'` lists the session's own verified events holding those words
   (case and spacing ignored, the app's inserted blocks excluded), so a manager records the uuid
   without reading its transcript; a relayed or quoted request is never returned.
6. **Residual trust.** The transcript and the app record are files the user's own account can
   write, so anything running as the user could forge an event. The check stops a session from
   counting words it was sent or quoted, which is the threat here; it is not proof against code
   already running as the user, which could archive sessions directly anyway.
   [dev-env#1851](https://github.com/brownm09/dev-env/issues/1851) tracks moving to a source the
   app attests, should it offer one.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | Trace through `list_events`, as Amendment 2 and the first request for this fix said | It shows no event ids, timestamps or tool results, so the check could not run; a script reading the same session's transcript checks the same thing, mechanically |
| 2 | Accept any `tool_result` the owner answered, or the line's own claim that it was an answer | A Bash or peer tool's output can hold the same words; only the session's own `AskUserQuestion` call is something the owner alone answers |
| 3 | Leave typed messages to the model's judgement and script only answers | The typed check had the same `list_events` gap; one script gives both kinds the same fail-closed rule |
| 4 | Find the transcript by the session's folder | A canonical folder holds every session ever run there; the app's record names this session's own file |

**Consequences.** `housekeeping.py` gains `verify-request` and tests for each refusal. A transcript
the app compacted keeps its events, so an old answer still verifies; one the app deleted does not,
and the owner repeats the request. The lifting-logbook-lg line of 2026-12-30 verifies as
`owner answer c86ad515-89ed-4606-8d5c-ac77e0f0e964` once the manager rewrites it.

## Amendment 20 (2027-01-01): every reply to a typed message opens with the status report

[dev-env#1853](https://github.com/brownm09/dev-env/issues/1853). On 2026-12-31 the owner typed in
the lifting-logbook-lg manager: "For any typed message, prepend your response with the result of
`/workstreams status`, as a global rule in workstream managers." Until then a manager answered
only what a message asked, and the owner asked for status separately to see where every stream
stood.

**Decision.**
1. While the file's `Manager:` line names the session, every reply to a message the owner typed
   opens with the whole Step 4 report, refresh included, then answers the message (Step 4,
   *Status first*). A message that only asks for status gets one report.
2. Turns another session's message or an automated event began (a child's report, a
   side-session event, a CI event, a scheduled trigger) are not typed messages and keep their
   short replies.
3. Order: the refresh applies whatever the message asks that changes the file (a pause, a drop, a
   new item), so the report shows it; then the report; then the answer; then, last, the report's
   dialogs and any the answer needs, so no dialog cuts the answer off. A due archive check runs
   after the answer, its question among those dialogs; the owner's answer to a dialog is not a new
   typed message. An entry the owner answered "Hold" or "Not now" stays a list line until its
   state changes or they ask for status, so the rule doesn't repeat a question at every message.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | A one-line status instead of the full report | The owner asked for the result of `/workstreams status`; the fixed shape is Step 4's point |
| 2 | Apply the rule to event turns too | Most manager turns are event turns (194 of 311 in one manager, Context); a full report on each would flood the conversation |
| 3 | A hook that injects the report | A hook can't run the session tools the refresh needs |

**Consequences.** Each typed reply costs one refresh (`list_sessions`, PR states, host and kernel
reads) in subscription tokens. `test_workstreams_status_first.py` pins the rule.

## Amendment 21 (2027-01-01): the sign-off notification comes from the manager, after its dialog

[dev-env#1854](https://github.com/brownm09/dev-env/issues/1854). On 2026-12-31 the owner typed in
the lifting-logbook-lg manager: "About the signoff notification; don't trigger the windows
notification until after the prompt has been displayed in the manager--global rule." Until then a
child's `/signoff` showed its Windows notification as soon as it posted the readout. The owner
answers sign-offs in the manager, which relays them later, one at a time; the notification came
first and sent the owner to a manager with nothing to show yet, or to the child, where answering
goes around the manager's relay.

**Decision.**
1. A coordinated session (a `/workstreams` manager started it, or its brief names the session that
   relays its questions) runs `signoff-notify.py` with `--coordinator <id>`: the script shows
   nothing, and prints and logs the skip (`/signoff` Step 5.2). A session with no coordinator is
   unchanged.
2. The manager shows the notification for each sign-off it puts to the user: in the same message as
   that sign-off's `AskUserQuestion`, just before it, it starts `signoff-notify.py --delay 10` in the
   background, so the first notification comes once the dialog is on screen, and clicking it opens
   the manager; after the answer it runs `--stop` (Step 4, *Sign-off notification*). A `--stop`
   inside the delay ends the notifier with nothing shown.
3. `signoff-notify.py` stays the one entry point for whoever shows the notification, so the
   buttons dev-env#1863 adds land once, in `toast_for`.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | The rule in skill prose only | Nothing a test can fail on when a coordinated run would still notify |
| 2 | The manager starts the notifier after `AskUserQuestion` returns | The dialog waits for the answer, so the notification would come after it |
| 3 | The script finds the coordinator itself, from the environment | The app sets no variable naming the session that started this one; the session knows from its brief |
| 4 | A separate notifier for the manager | Two entry points for dev-env#1863 to extend |

**Consequences.** The 10-second delay is a fixed guess, not a signal that the dialog is drawn: no
such signal exists. The dialog appears well within it, and the reminder repeats every 2 minutes
while the owner is at the computer. `test_signoff_notify.py` pins both flags.

## Amendment 22 (2027-01-02): the status table is grouped by state

[dev-env#1869](https://github.com/brownm09/dev-env/issues/1869). On 2027-01-01 the owner typed in
the lifting-logbook-lg manager: "Can you update the /workstreams status skill to group work items
by status? (send to dev-env manager)". Until then Step 4 printed one table in file order, so with
ten or more streams the owner read every row to find the ones waiting on them. Since Amendment 20
the report opens every reply to a typed message, which makes it the text the owner reads most.

**Decision.**
1. The Step 4 table is one table per state group, each under a bold `**Streams: <group>**` line,
   with the same columns. The groups, in order: waiting on you, running, waiting on CI, queued or
   held, blocked. A group with no rows is left out. Rows keep file order and their permanent
   numbers within a group, so the numbers skip and are never renumbered.
2. Step 4 names the group of every Step 1 State in a mapping table. `done` is in no group: done
   streams stay out of the table, as before, on the `Done: rows …` line.
3. The issue proposed "waiting on CI or a test slot" and a "done or idle" group. Neither is a
   State: a child's test-slot wait shows nowhere in the report, and there is no idle State. The
   owner confirms or changes the order at sign-off.
4. `test_workstreams_status_groups.py` fails when a State maps to no group or to two, or when the
   rendered example loses its order or its skipping numbers.

**Alternatives rejected.**

| # | Alternative | Why it lost |
|---|---|---|
| 1 | One table sorted by group, with a Group column | No break between groups: the owner still reads row by row |
| 2 | One table with a separator row per group | Markdown has no spanning cell; a separator renders as empty cells and needs a `#` of its own |
| 3 | Renumbering rows within each group | Breaks the permanent numbers the owner rules on by position |
| 4 | Done streams collapsed into a group in the table | The `Done: rows …` line already lists them; two places would drift |

**Consequences.** The header row repeats once per group, up to five times; a report rarely shows
more than three groups. A manager that hasn't reloaded prints the flat table, with the same rows
and numbers, until its Step 7 reload.

