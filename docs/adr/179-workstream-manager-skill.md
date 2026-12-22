# ADR-179: A Workstream Manager Skill Keeps Its State in One File and Queues Starts the App Refuses

**Date:** 2026-12-12
**Status:** Accepted
**Closes:** [dev-env#1638](https://github.com/brownm09/dev-env/issues/1638), [dev-env#1640](https://github.com/brownm09/dev-env/issues/1640)
**Tags:** skills, sessions, manager, tiles, compaction, claude-md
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
