---
name: housekeeping
description: Find which Claude Code sessions are ready to archive under the six archive criteria (pinned sessions first, or all with --all), and which folders under ~/Git can be deleted without losing work. Prints a numbered table for each, then asks one multi-select before archiving or deleting anything; archiving also deletes what each archived session left on disk that is safe to delete. Invoke as /housekeeping [sessions [--all] | folders] [--dry-run].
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
| 3 | `folders` | Sorts every entry of `~/Git` into keep or delete (Step 2) |
| 4 | `--dry-run` | With either mode: report only, ask nothing, change nothing |

With no argument, run `sessions`, then `folders`. The session tools are usually deferred: load
them once with `ToolSearch` (`select:` and the names in `allowed-tools`, in one call). The script
is `~/.claude/scripts/housekeeping.py`; its docstring has the details. Scratch files
go in `~/.claude/scratch/`, named with this session's worktree name or the tag
`housekeeping`.

## Step 1 — Sessions

The six criteria are in the global `CLAUDE.md` (*Session Summaries & Tile Tracking*): (1) every
PR merged or held by a named successor, (2) deployed where the project deploys, (3) every follow-up has an issue, (4) every
follow-up card started or handed off, (5) its own stub updated after its last merge, (6) every
child session meets the same six. Besides them, **a session with commits on no remote is never
archived**: archiving deletes a clean worktree. `/workstreams sweep` Step 4 uses this same check
for one manager's family.

1. **List:** `list_sessions` with `limit: 500`. The result is usually too big to return inline;
   it is saved to a file, whose path the tool prints. Copy that file to the scratch directory. If
   it holds exactly 500 sessions, the list was cut off: run it again with a higher `limit`.
2. **Script:** first `git -C ~/Git/engineering-journal fetch --tags origin`, so
   composed stubs are reachable, then
   `py -3 ~/.claude/scripts/housekeeping.py sessions --list-file <copy> [--all]`, with
   a Bash `timeout` of 300000: it fetches each clone first, within a 75-second budget.
   For each session it returns `criteria` and a `verdict`. Each criterion's `met` is `true` (the
   script checked and it passed), `false` (it failed, with the reason) or `null`
   ("needs-transcript": the script couldn't check it). `2_deployed`, `3_followups_filed` and
   `4_cards_started` are always `null`; so is `6_children` whenever a child needs its own
   transcript check, with the child ids in `children`. The verdict is `not-ready` (a checked
   criterion failed) or `check-transcript`. A met `5_journaled` lists candidate `stubs`: stubs
   with a line naming the PR added after the merge, not yet known to be this session's.
   `unpushed` is `false` while the session's worktree has commits on no remote and in no merged
   PR, naming each branch; the fix is to push it or delete it on purpose, never to archive. A
   branch pushed under another name (a local `rebase-1706` whose tip is the head of merged PR
   #1706) is found by commit and counts as merged. In a worktree the app reused, an earlier
   session's commits are listed in `unpushed.inherited` and don't block: those inherited commits
   were made before the app's reuse checkout (`checkout: moving from … to <sha>^{commit}` in the
   worktree's HEAD reflog). Archiving doesn't lose them: a branch outlives its worktree, and the
   asset check that runs after an archive (step 8 below) keeps a worktree whose commits are on no
   branch
   ([dev-env#1827](https://github.com/brownm09/dev-env/issues/1827)). An
   open PR the audit log shows `handed-off` to a successor, with a later stub line naming it,
   leaves `1_prs_merged` `null` with the PR and successor in `handed_off`.
3. **Transcript, for each `check-transcript` session only:** `list_events` on the session. It
   returns the most recent messages last, 40 by default: raise `limit`, or page back with
   `before_uuid`, until you reach its last `gh pr create` and its closing summary. How to check
   each criterion is in `docs/REFERENCE.md#detail-session-archive`; follow it. Settle every
   `null` criterion:
   - **busy:** with no state reported, the session's last event shows whether it is still working.
   - **1, again:** a `gh pr create` URL the script did not list (sessions often push a branch other
     than their worktree's). Look it up; an open one fails criterion 1. When 1 or 5 says "run again
     with --pr-repo" (its listed PR isn't from its branch, so its repo is unknown), take the repo
     from the transcript's `gh pr create` URL (a dev-env worktree may open a switchyard PR) and run
     the script again for that session with `--session <id> --pr-repo <id>=<owner/name>`, which
     reads criteria 1 and 5 from that repo and its journal project. Name any PR closed without
     merging in the table: its work never landed, so it stays unmet unless the transcript shows the
     work was dropped on purpose. When the script couldn't look PRs up at all
     (no repo, no branch), the transcript's `gh pr create` URLs are the whole check. For each
     `handed_off` PR, confirm two things, each from a session other than the one handing off:
     the events of the successor, or of a continuation it started, name the PR as its work (the
     child's own last commit proves nothing, since it commits just before handing off); and the
     stub line the script found is the handing-off session's own `Write` or `Edit`, as in 5,
     again. Otherwise it is open and fails criterion 1.
   - **unpushed:** a `could not confirm: …` result (a failed fetch, a git or PR lookup error) stays
     unmet; the transcript can't settle it. Never substitute a check of every local branch, which
     other sessions' branches would fail.
   - **2:** the project's deploy pipeline (lifting-logbook's `Deploy` workflow, as the detail
     section shows) ran `deploy-production` successfully for a commit containing the merge. No
     pipeline: met, and say so.
   - **3 and 4:** each follow-up the session named has an issue URL, and each card it proposed was
     started (`list_sessions` shows the session) or handed off (a queued item counts when a
     `handed-off` audit line names it and it sits in a manager's Queue or Not started). A follow-up with no issue, or a
     card nobody started: unmet.
   - **5, again:** one of the candidate stubs is this session's: its own `Write` or `Edit` of that
     `.stub.md` after the merge, recording the merge. Someone else's stub doesn't count, nor does
     a later edit about something else. A candidate named `<date>-<slug>.md` (no `.stub.md`) is a
     composed day, which holds the day's stubs after composing: it counts when the session's own
     stub, written after the merge, recorded the merge and was composed into it.
   - **6:** for a session whose `6_children` lists `children`, run the script again with
     `--descendants-of <its id>` (same list file) for each child's own script checks, then give
     each child this same transcript check. The parent meets 6 only when every child is ready.
   Anything you cannot settle from the events is **unmet**, with "could not confirm" as the
   reason. Never mark a criterion met on a guess. Reaching the session's closing summary settles
   what it says: a summary that names no follow-ups and proposes no cards meets 3 and 4. Events
   that never reach a closing summary settle nothing.
4. **Ask for missing stubs:** a session failing only criterion 5 is asked with `send_message` to
   update its stub after its last merge (global rule; no user approval needed). Log each request
   right away as a record of `stub-requested` entries (step 7's format), whether or not anything is
   archived later, so the nightly routine's limit of three requests counts it. Skip on `--dry-run`.
5. **Report:** one numbered table, ready sessions first:

   | # | Session | Repo / PRs | Journal | Unmet criteria | Verdict |
   |---|---|---|---|---|---|
   | 1 | [title](#local_<id>) | lifting-logbook #2212 (merged 12-20 14:05) | `sessions/lifting-logbook/2026-12-20_131500.stub.md`, committed 12-20 14:22, after the merge | none | ready |
   | 2 | [title](#local_<id>) | dev-env #1700 (open) | not confirmed: stub predates the merge, stub requested | 1: #1700 open; 5 | not ready |

   Every unmet criterion names what is missing, so the user can act on the row alone. **The
   Journal column is the evidence for criterion 5** (global `CLAUDE.md`, the archive ask rule;
   [dev-env#1750](https://github.com/brownm09/dev-env/issues/1750)): the stub path that step 3's
   *5, again* confirmed is the session's own, its commit time from `git -C
   ~/Git/engineering-journal log --all -1 --diff-filter=AM --format=%cI -- <stub path>`, and the
   last PR's merge time. Compare the two with their offsets: GitHub gives the merge time in UTC
   (`Z`), `git` the commit time in local time. For a composed day, name the day file and the stub
   composed into it. A session with nothing merged says "nothing merged", which counts as
   confirmed. Anything else says "not confirmed" and why.
6. **Ask once:** a multi-select `AskUserQuestion` listing the ready sessions (four options per
   question at most, so split into consecutive questions in the same call). Offer only sessions
   whose Journal cell is confirmed, and put each option's stub path and times in its description,
   since the dialog may hide the table. If the user's own words in this session already asked to
   archive ready sessions, quote them and skip the ask; the step 7 report then still names each
   archived session's journal evidence.
7. **Log, then archive** only the ticked sessions (or, when step 6 quoted the user's words, the
   ready ones) with `archive_session`, and say which, each with its Journal cell. Every
   archive is traceable in the audit log `~/.claude/workstreams/archive-audit.jsonl`
   ([dev-env#1735](https://github.com/brownm09/dev-env/issues/1735)). **This is the one definition
   of the audit record**; `/workstreams` and the nightly `workstreams-archive-sweep` routine use it
   with their own `source` and `run` name: `housekeeping-<YYYY-MM-DD-HHMM>`,
   `sweep-<YYYY-MM-DD-HHMM>-<slug>` (`/workstreams sweep`), `handover-<YYYY-MM-DD-HHMM>-<slug>`
   (`/workstreams handover`) and `nightly-<YYYY-MM-DD>-<slug>` (the routine):
   - **Plan record**, written to a scratch file before the first call: `{"run":
     "<run name>", "source": "housekeeping", "actor": "<this session's id>",
     "agreement": "<the user's tick, or their quoted words, with the date>", "sessions": [...]}`.
     Give each checked session an entry with `sessionId`, `title`, `action` (`will-archive` for a
     ticked one, `kept` for the rest; step 4's requests are already logged), `criteria` (each criterion's
     `met`, `why` and the evidence you settled it on: PR URL, stub path, Deploy run URL, or the
     closing summary's event uuid), and `detail` (why it was kept).
   - **Hand-over record** (`/workstreams` Step 7): one entry per session handing work to a
     successor, `action` `handed-off`, with `sessionId`, `title`, `successor` (the successor's id)
     and `items`, a list naming each PR by its full URL, each branch with no PR as
     `branch: <name>`, each queued item as `queue: <title>` and, on the old manager's own entry,
     `manager: <slug>`. It needs no `criteria`.
   - **Results record**, written after the calls: the **same** `run`, `source`, `actor` and
     `agreement`, and one entry per call with `action` `archived` or `archive-refused` and the
     call's result text as `detail`. Add an `archived` entry for each side session the result says
     the app archived with it, with `detail` naming the session it went with.
   - Log each with `py -3 ~/.claude/scripts/housekeeping.py audit --record-file <file>`.
     A non-zero exit on the plan record means archive nothing; on the results record, say so to
     the user with the error. The app refuses to
   archive a pinned session, so unpin each ticked pinned session first (`ccd_sidebar` `set_pinned`
   with `pinned: false`); the user's tick covers that. Report any side sessions the app archived
   with it and any worktree it kept. Skip on `--dry-run`.
8. **Clear what each archived session left on disk**
   ([dev-env#1793](https://github.com/brownm09/dev-env/issues/1793)). The agreement to archive
   covers this; no second ask. `/workstreams` (sweep and hand-over) and the nightly
   `workstreams-archive-sweep` routine run this same step after their archives.
   - **List, after the archives:** two fresh `list_sessions` results with `limit: 2000`, each
     copied to scratch as in step 1: one as is (the open sessions, which the script protects;
     step 1's copy is stale, since it still shows these sessions open) and one with
     `include_archived: true` (only to look the archived sessions up; it may be cut short by its
     limit, which is why it never decides what is open). Run the script from this session's own
     folder: it also protects its cwd, since `list_sessions` leaves the caller out.
   - **What it checks:** each session's worktree, worktrees tied to it (its folder, a worktree in
     its own clone on its branch, or an absolute path in a `git worktree add` in its own
     transcript, such as `~/Git/switchyard-wt-<N>` or a `signoff-assets` worktree, with their
     `node_modules`), the local branches of both, and its scratch files `<worktree>_*`. Each row
     is `delete`, `keep` with its reason, or `gone`. Kept: anything an open session works in or
     names in a `git worktree add`; the session's own folder when a transcript entry or a HEAD
     reflog entry that moves HEAD is newer than its last activity, and any other tied worktree
     touched inside the 24-hour idle window; anything a hand-over note, workstream or briefs file,
     or handed-off audit line names; a link; a worktree with uncommitted work, or commits only its
     HEAD or reflog hold that are on no remote, in no merged PR and not on `origin/main` by diff;
     the default branch; a branch another worktree has checked out; a branch whose reflog holds
     commits reset or amended away that nothing else has; a branch with commits on no remote whose
     changes aren't on `origin/main` by diff. A session still open is refused.
   - **Delete:** `py -3 ~/.claude/scripts/housekeeping.py delete --list-file <open copy>
     --archived-file <archived copy> --assets-of <id> ...` for each session step 7 archived (and
     each side session archived with it), with a Bash `timeout` of 600000. It assesses again,
     checks and measures each worktree once more just before removing it, and deletes only
     `delete` rows: worktrees with `git worktree remove` (never `--force`), then branches with
     `git branch -D`, then scratch files. These run inside the script, not as Bash commands: they
     move no checkout's HEAD, which is what the canonical guard prevents (ADR-091 Amendment 14).
     Never delete a `keep` row another way. Each result is also written to stderr as it happens:
     if the command times out, read those lines, then `git worktree list` in each clone, and report
     what was and wasn't removed. A failed removal names the step to finish by hand; pass it on.
   - **Report** one numbered table per run from the delete command's output,
     `# | Session | Asset | Size | Result`: each deleted asset with its size in MB and the total
     (`delete_bytes`), and each kept one with its reason, so the owner can act on it by hand. On
     `--dry-run`, run `housekeeping.py assets --sizes` with the same two lists and `--session <id>
     ...` instead, and report what it would delete.

## Step 2 — Folders

1. **Script:** `py -3 ~/.claude/scripts/housekeeping.py folders --sizes --list-file <copy>`.
   `--list-file` is required: it is the session list, so a folder any open session works in is
   never offered. Make it fresh with Step 1.1 here, after any archiving in Step 1: an archived
   session's folders can then go, and every still-open session's folders stay protected. Each row has a `category`, whether it is `offer`ed for deletion, a
   reason and, for offered rows, `bytes`. It takes a few minutes: run it in the background.
   - Never offered: `canonical` (a repo's main clone), `tool-clone` (named in a Switchyard config),
     `link` (a junction or symlink: deleting it could reach its target), `in-use` (an open session's
     folder is in it, a transcript was written for it in the last hour, or an open session's
     transcript has a `git worktree add` naming it), a `worktree` or `extra-clone` with recent
     activity (its HEAD reflog or any file changed in the last 24 hours, whoever made it: a session
     working on another repo makes its worktree outside its own folder), a `worktree` or
     `extra-clone` with anything to lose (uncommitted or unpushed work, stashes, worktrees of its
     own, or ignored files no build recreates, such as a `.env`; the reason names them),
     `broken-worktree` and `unknown` (check those by hand).
   - Offered: `empty`, a `.log` `stray-file`, a `stale-copy` (a repo's files with no `.git`), a
     `worktree` with nothing to lose whose commits are on a remote branch or whose PR merged, and
     an `extra-clone` with nothing to lose after a fresh `git fetch`.
2. **Report:** one numbered table, offered rows first, with sizes in MB and the total. A
   `stale-copy` row says its edits can't be checked and gives its newest file's date: say so.
3. **Ask once:** deletion can't be undone, so the multi-select lists each offered path with its
   size, grouped by category when there are many (one option per category is fine: "all 18
   lifting-logbook copies, 9.4 GB"). Never infer approval from an earlier message.
4. **Delete** only what was ticked:
   `py -3 ~/.claude/scripts/housekeeping.py delete --list-file <copy> <path> ...`.
   It checks each path again and refuses anything not offered; a worktree goes through
   `git worktree remove`. Report each path's result, and any refusal with its reason. Skip on
   `--dry-run`.
5. **A folder that wasn't offered is never deleted another way,** even when the user asks for it
   by name: no `rm`, no `rmtree`, no `git worktree remove --force`. Tell them the row's reason and
   what would make it offered (commit and push, move the `.env` somewhere kept, close the session
   using it). For a `link`, say where it points (`cmd /c dir <parent>` shows a junction's
   target) and that removing it is theirs to do by hand: `rmdir` on the link removes only the
   link, while deleting its contents deletes the target's files.

## Notes

- **Cost:** subscription tokens. The script makes one or two REST `gh` calls per session with a
  repo; Step 1.3 reads events only for sessions that passed the script.
- A session can be restored with `unarchive_session`; a deleted folder cannot be restored.
