---
name: housekeeping
description: Find which Claude Code sessions are ready to archive under the six archive criteria (pinned sessions first, or all with --all), and which folders under ~/Git can be deleted without losing work. Prints a numbered table for each, then asks one multi-select before archiving or deleting anything. Invoke as /housekeeping [sessions [--all] | folders] [--dry-run].
argument-hint: "[sessions [--all] | folders] [--dry-run]"
allowed-tools: Bash Read Write Grep AskUserQuestion ToolSearch SendMessage mcp__ccd_session_mgmt__list_sessions mcp__ccd_session_mgmt__get_session mcp__ccd_session_mgmt__list_events mcp__ccd_session_mgmt__send_message mcp__ccd_session_mgmt__archive_session mcp__ccd_sidebar__set_pinned
---

Checking sessions against the archive criteria, and clearing leftover folders out of ~/Git, were
both done by hand each time ([dev-env#1714](https://github.com/brownm09/dev-env/issues/1714)).
This skill does both the same way every time: **a script settles what it can, the transcript
settles the rest, and nothing is archived or deleted until the user ticks it.**

| # | Argument | What it does |
|---|---|---|
| 1 | `sessions` (or none) | Checks pinned sessions against the six archive criteria (Step 1) |
| 2 | `sessions --all` | The same for every open session |
| 3 | `folders` | Sorts every entry of `C:/Users/brown/Git` into keep or delete (Step 2) |
| 4 | `--dry-run` | With either mode: report only, ask nothing, change nothing |

With no argument, run `sessions`, then `folders`. The session tools are usually deferred: load
them once with `ToolSearch` (`select:` and the names in `allowed-tools`, in one call). The script
is `C:/Users/brown/.claude/scripts/housekeeping.py`; its docstring has the details. Scratch files
go in `C:/Users/brown/.claude/scratch/`, named with this session's worktree name or the tag
`housekeeping`.

## Step 1 — Sessions

The six criteria are in the global `CLAUDE.md` (*Session Summaries & Tile Tracking*): (1) every
PR merged, (2) deployed where the project deploys, (3) every follow-up has an issue, (4) every
follow-up card started or handed off, (5) its own stub updated after its last merge, (6) every
child session meets the same six. `/workstreams sweep` Step 4 uses this same check for one
manager's family.

1. **List:** `list_sessions` with `limit: 500`. The result is usually too big to return inline;
   it is saved to a file, whose path the tool prints. Copy that file to the scratch directory.
2. **Script:** first `git -C C:/Users/brown/Git/engineering-journal fetch --tags origin`, so
   composed stubs are reachable, then
   `py -3 C:/Users/brown/.claude/scripts/housekeeping.py sessions --list-file <copy> [--all]`.
   For each session it returns `criteria` (`busy`, `1_prs_merged`, `5_journaled`, `6_children`
   met or not with a reason; `2_deployed`, `3_followups_filed`, `4_cards_started` as
   `needs-transcript`) and a `verdict`: `not-ready` (a criterion it checked failed) or
   `check-transcript`. A met `5_journaled` lists candidate `stubs`: stubs added or changed after
   the merge that name the PR, not yet known to be this session's.
3. **Transcript, for each `check-transcript` session only:** `list_events` on the session,
   newest first, enough to cover its last PR and its closing summary. How to check each criterion
   is in `docs/REFERENCE.md#detail-session-archive`; follow it. Settle:
   - **1, again:** a `gh pr create` URL the script did not list (sessions often push a branch other
     than their worktree's). Look it up; an open one fails criterion 1. Name any PR closed without
     merging in the table: its work never landed.
   - **2:** the project's deploy pipeline (lifting-logbook's `Deploy` workflow, as the detail
     section shows) ran `deploy-production` successfully for a commit containing the merge. No
     pipeline: met, and say so.
   - **3 and 4:** each follow-up the session named has an issue URL, and each card it proposed was
     started (`list_sessions` shows the session) or handed off. A follow-up with no issue, or a
     card nobody started: unmet.
   - **5, again:** one of the candidate stubs is this session's: its own `Write` of that
     `.stub.md` after the merge. Someone else's stub doesn't count.
   Anything you cannot settle from the events is **unmet**, with "could not confirm" as the
   reason. Never mark a criterion met on a guess.
4. **Ask for missing stubs:** a session failing only criterion 5 is asked with `send_message` to
   update its stub after its last merge (global rule; no user approval needed). Skip on `--dry-run`.
5. **Report:** one numbered table, ready sessions first:

   | # | Session | Repo / PRs | Unmet criteria | Verdict |
   |---|---|---|---|---|
   | 1 | [title](#local_<id>) | lifting-logbook #2212 (merged) | none | ready |
   | 2 | [title](#local_<id>) | dev-env #1700 (open) | 1: #1700 open | not ready |

   Every unmet criterion names what is missing, so the user can act on the row alone.
6. **Ask once:** a multi-select `AskUserQuestion` listing the ready sessions (four options per
   question at most, so split into consecutive questions in the same call). If the user's own
   words in this session already asked to archive ready sessions, quote them and skip the ask.
7. **Archive** only the ticked sessions with `archive_session`, and say which. The app refuses to
   archive a pinned session, so unpin each ticked pinned session first (`ccd_sidebar` `set_pinned`
   with `pinned: false`); the user's tick covers that. Report any side sessions the app archived
   with it and any worktree it kept. Skip on `--dry-run`.

## Step 2 — Folders

1. **Script:** `py -3 C:/Users/brown/.claude/scripts/housekeeping.py folders --sizes --list-file <copy>`
   (the session list from Step 1, so a folder a live session uses is never offered). Each row
   has a `category`, whether it is `offer`ed for deletion, a reason and, for offered rows,
   `bytes`. It takes a few minutes: run it in the background.
   - Never offered: `canonical` (a repo's main clone), `tool-clone` (named in a Switchyard config),
     `in-use`, a dirty `worktree`, an `extra-clone` with unpushed commits or stashes,
     `broken-worktree` and `unknown` (check those by hand).
   - Offered: `empty`, a `.log` `stray-file`, a `stale-copy` (a repo's files with no `.git`), a
     clean `worktree` whose commits are on a remote branch or whose PR merged, a clean `extra-clone`.
2. **Report:** one numbered table, offered rows first, with sizes in MB and the total. A
   `stale-copy` row says its edits can't be checked and gives its newest file's date: say so.
3. **Ask once:** deletion can't be undone, so the multi-select lists each offered path with its
   size, grouped by category when there are many (one option per category is fine: "all 18
   lifting-logbook copies, 9.4 GB"). Never infer approval from an earlier message.
4. **Delete** only what was ticked:
   `py -3 C:/Users/brown/.claude/scripts/housekeeping.py delete --list-file <copy> <path> ...`.
   It checks each path again and refuses anything not offered; a worktree goes through
   `git worktree remove`. Report each path's result, and any refusal with its reason. Skip on
   `--dry-run`.

## Notes

- **Cost:** subscription tokens. The script makes one or two REST `gh` calls per session with a
  repo; Step 1.3 reads events only for sessions that passed the script.
- A session can be restored with `unarchive_session`; a deleted folder cannot be restored.
