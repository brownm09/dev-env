# ADR-170: Design and UI/UX PRs Wait for the User's Sign-Off Before Merge

**Date:** 2026-12-06
**Status:** Accepted
**Closes:** [dev-env#1459](https://github.com/brownm09/dev-env/issues/1459)
**Tags:** review, merge-gate, sign-off, ux, design, notifications, workflow, claude-md
**Related:** [ADR-028](028-all-findings-merge-gate.md), [ADR-039](039-merge-gate-findings-enforcement.md), [ADR-144](144-gate-calibration-pass-3-dimension.md), [ADR-164](164-notify-while-an-install-waits-on-a-dialog.md)

---

## Context

A session opens a PR, runs `/review` on it, disposes of the findings, and merges it itself. For most
changes no human reads the review or approves the tradeoffs. That is fine for a typo. It is not fine
for a change to how parts of the system fit together, or to what a person or a session sees and does,
because those carry tradeoffs (simplicity against flexibility, strictness against false blocks,
security against usability) that are the user's to accept.

On 2026-12-06 the user asked whether UI/UX and the other design principles are considered by
default, and how to make sure the engineer signing off understands them and how they interact
([dev-env#1458](https://github.com/brownm09/dev-env/issues/1458)). Code-review research points the
same way: in Bacchelli and Bird's study of review at Microsoft, understanding the change, not finding
defects, was what reviewers most needed and what tools least supported
([ICSE 2013](https://www.microsoft.com/en-us/research/publication/expectations-outcomes-and-challenges-of-modern-code-review/)).
As an interim fix for in-session merges, the user decided:

| # | Decision | Choice |
|---|---|---|
| 1 | Which PRs wait | Architecture/design and UI/UX changes |
| 2 | How the sign-off is requested | The full review printed in chat, a Windows notification, and an approve/hold dialog; at the first sign-off the user asked for the design decisions up front and the review folded away (Decision item 3) |
| 3 | Explain-back | Built, but off |
| 4 | No one to answer | Merge, then flag the PR for sign-off after the fact |
| 5 | Where to approve until the queue in [dev-env#1462](https://github.com/brownm09/dev-env/issues/1462) exists | Both the session dialog and a checkbox on the PR page, as one record |

## Decision

1. **Every PR classifies itself** in a `## Design sign-off` body section: `Required: yes — <reason>`
   or `Required: no — <reason>` (global `claude/CLAUDE.md` → Git Workflow).
2. **`/review` writes a Design decisions section** for a `yes` PR: the 2-3 qualities the change is
   mainly about, and one entry per decision made in solving the problems the linked issue raises
   (the problem, the decision, the alternatives rejected, what it improves and costs, why that's
   acceptable, what would make it wrong). It reports a missing classification, or a `no` the diff
   contradicts, as a non-blocking finding.
3. **`/signoff <PR-URL>` is the last step before merge.** It posts one readout comment on the PR for
   the head commit, so the PR alone holds what the user needs: an `- [ ] **Approve merge**` box, what
   the PR does, the Design decisions as their own level-2 section, a review-at-a-glance summary, and
   the full review, findings disposition and tests folded into `<details>`, marked
   `<!-- design-signoff-readout: sha=<head> -->`. The user asked for this layout at their first
   sign-off (PR #1463, 2026-12-06): the decisions and their tradeoffs are what they approve, and the
   review is evidence they open when they need it. In chat it prints everything above the fold and
   links the readout for the rest, since the chat may not fold `<details>` (Amendment 6 narrows
   this to the title, what the PR does and the design decisions). It starts
   `signoff-notify.py` (a Windows notification that opens the Claude app through `claude:`, with a
   Read on GitHub button, repeated about every 2 minutes while there was keyboard or mouse input
   since the last, per ADR-164), and asks Approve merge / Request changes / Hold.
4. **One record, two places to make it.** The approval is the readout's box, ticked. The user ticks
   it on the PR page, or answers Approve merge in the dialog and `/signoff` ticks it. The queue in
   dev-env#1462 will tick the same box, so nothing downstream changes when it arrives.
5. **Explain-back** (one sentence per design decision in the user's words before the dialog) is in the skill
   behind `explain_back` in `claude/skills/signoff/config.json`, default `false`. It informs and
   never blocks.
6. **Unattended** means a scheduled routine or a headless `claude -p` run, a positive signal, not a
   tool that looks missing: a subagent hands the readout back to its parent. Only then does
   `/signoff` add the `signoff-pending` label and a
   `<!-- design-signoff: sha=<head> outcome=pending -->` marker, notify once, and let the merge go
   ahead. If that merge fails, it removes the label, so the record can't pass a later merge. The user
   approves later by ticking the box; the next `/signoff` run removes the label.
7. **The merge gate, `pre-merge-findings-gate.py`, runs the check** (`_signoff_gate.decide`) on the
   PR it already reads for the findings check, Bash and PowerShell. It blocks a `Required: yes` PR
   unless the head commit's readout has its box ticked, or a pending marker for the head commit plus
   the label exists. It covers the REST merge fallback (`gh api -X PUT .../pulls/<N>/merge`), follows
   a top-level `cd <repo>` before the merge, and retries a failed GraphQL read over REST. It fails
   open when the PR can't be read or the check errors (with a message), and treats a missing or
   unparseable section as `no`, so a failed extraction never holds up a merge. It blocks, with the
   fix, in two cases where it can't run the check: a merge that names no repo after a `cd` it can't
   follow (name the PR by URL), and a token GitHub refuses `GET /user` (no comment can be shown to
   be the user's).
8. **Only the user's own record counts.** The gate reads comments with `viewerDidAuthor` (the
   account `gh` runs as) and nobody else's, so on a public repo a stranger's comment can't approve.
   Ticking the box edits the user's own comment, so it keeps counting. Code fences are removed, and
   the gate reads HTML comments two ways (a left-to-right scan with code spans, and a plain cut of
   every `<!-- ... -->`), leaning the safe way where they differ: a `Required: yes` in any reading,
   or in the body as written, counts, and the box counts only when both readings show it (an
   unclosed fence hides the rest). A quoted review or an example can't approve, hidden text can't
   turn the check off, and the box must be the exact line `/signoff` writes, naming the head
   commit. A yes that only hidden text carries blocks with a message to fix the body, since
   `/signoff` would read the section as `no`.

## Alternatives considered

1. **GitHub's own approving review.** Rejected: the user's account opens these PRs, and GitHub
   doesn't let an author approve their own PR.
2. **Sign-off on every PR.** Rejected by the user: routine fixes, docs and journal chores would all
   block on their availability.
3. **No human sign-off, only a briefing to read later.** Rejected by the user: nobody would confirm
   understanding before the merge.
4. **Leave unattended PRs open until someone signs off.** Rejected by the user in favour of merging,
   then flagging, so routines keep moving.
5. **Explain-back on from the start.** Deferred by the user: built now, switched on later.
6. **Block on the `/review` classification check.** Rejected: whether a diff "changes the design" is
   a model's judgement with no calibration corpus, so under ADR-144 it may report but not block. The
   gate blocks only on structure it can parse.
7. **Environment approvals** (a GitHub Actions job waiting on an environment with the user as
   required reviewer, approved from the PR's checks or the ADR-163 notifier). Rejected: outside
   GitHub Enterprise, required reviewers work on public repositories only
   ([Deployments and environments](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments)),
   so the private repos would have no way to approve.
8. **A notification that opens the PR.** Rejected after the user pointed out that the dialog waits in
   the Claude session, not on GitHub. Clicking now opens Claude; GitHub is the second button.
9. **A separate `pre-merge-signoff-gate.py` hook.** Built first, then folded into the findings gate
   after PR #1463's review: every shell call starts each wired hook as its own process, at 0.5-4.3 s
   a start on this machine (dev-env#851), and on a merge it repeated the findings gate's PR read.
   Folding it in also gave it that gate's REST and `cd` handling without a second copy.
10. **Count any collaborator's comment** (`authorAssociation` of owner, member or collaborator).
    Rejected: the approval is the user's, and the viewer is the user's own account.

## Consequences

- The gate proves the sign-off record exists for this commit, not that a human made it. Claude runs
  `gh` with the user's token, so it could tick the box itself; only its instructions stop it, and
  GitHub's comment edit history shows when the box changed. It removes the silent autopilot merge, as
  ADR-039's findings gate does; it is not a proof of review.
- A commit after the sign-off needs a new readout, since the readout names the head SHA. (Changed
  by Amendment 3: only a substantial change does.)
- The `claude:` link opens the app, not the session waiting for the answer; no session link is known.
  (Changed by Amendment 3: it opens the session.)
- Calibration (ADR-144): the gate's inputs are structures this workflow writes, covered by known-good
  and known-bad fixtures in `test_signoff_gate.py` (including each bypass PR #1463's review found:
  a stranger's comment, a box in a fence or HTML comment, look-alike lines, an old readout's box, a
  fenced example section), and a dry run over the last 30 merged dev-env PRs blocked none (none
  carries the section yet).
- "The viewer" is whichever account `gh` runs as. A session running as Switchyard's worker account
  would count that account's comments, not the user's.
- The findings markers the same gate reads predate this and still count any commenter's;
  [dev-env#1464](https://github.com/brownm09/dev-env/issues/1464) applies the same author filter.
- The notification is Windows-only; elsewhere `signoff-notify.py` prints a line and exits 0.
- Working through several sign-offs across projects is still one session at a time; a queue for it is
  [dev-env#1462](https://github.com/brownm09/dev-env/issues/1462) (Amendment 1).

## Amendment 1 (2026-12-06): the sign-off queue

[dev-env#1462](https://github.com/brownm09/dev-env/issues/1462) adds `signoff-queue.py`, a local web
page that lists every PR awaiting sign-off across `brownm09/*` and `merickvaughn/lifting-logbook`
(open `Required: yes` PRs without an approval, and `signoff-pending` PRs) and shows each readout as
GitHub renders it, with Approve merge, Request changes and Hold. It writes only the records `/signoff`
writes: Approve re-reads the PR and the readout and writes nothing if a new commit was pushed, the
readout changed since the page showed it, or the box was unticked on GitHub. Otherwise it ticks the
box unless it is already ticked, then removes the `signoff-pending` label if the PR still carries
it, then checks the result with this gate's own `_signoff_gate` reading; Request changes posts the user's words; Hold writes
nothing. Each approval is a click on the page, so it is the user's, not Claude's, and it approves
the readout the page showed.

Chosen over a terminal interface (long readouts don't fit one screen as raw Markdown), an Artifact
page (it would need the user's GitHub token in a published page) and a desktop-app mod (tied to the
app's mod interface, which this repo's tests can't exercise); the comparison is the design record on
the issue. The page holds the user's `gh` token, so it listens on 127.0.0.1 only, behind a per-run
secret in every URL, refuses a foreign `Host` or `Origin`, runs no JavaScript, and sends
`Referrer-Policy: same-origin` (`no-referrer` would make the page's own form posts carry
`Origin: null`). On the phone the user still ticks the box on GitHub, which is the same record.

## Amendment 2 (2026-12-07): the queue beside the chat, as a desktop-app mod

[dev-env#1477](https://github.com/brownm09/dev-env/issues/1477) puts the queue where the user works:
`claude/mods/signoff-queue/`, a Claude Code mod (a hooks module the app loads). Every local session
shows a row above the prompt counting the PRs waiting, and `/signoff-queue` or the row's button
opens a pane with one PR per screen, its readout and the same three answers. The mod holds no queue
or approval logic. It draws what `signoff-queue.py --json` prints and runs the script's
`--approve` and `--request-changes` modes, which re-read the PR and call the page's own `approve`
and `request_changes`, so the page, the mod and this gate read and write an approval one way.
Approve hands back the head commit and a fingerprint of the readout the pane showed, and writes
nothing when either changed.

This revisits Amendment 1's rejection of a mod. That rejection rested on the repo's tests not
exercising one; `claude plugin test` now runs the mod's tests against the engine, locally (CI has no
`claude`, so the wrapper self-skips there, and the write path stays covered by the Python suite).
Chosen over a VS Code extension, which reaches the editor but not the app where the sessions run,
and needs an npm toolchain and an Electron test harness the repo doesn't have; Claude Code's own
VS Code panel draws the mod anyway. The comparison is the design record on the issue.

Consequences:

- The mod has no network listener, so the page's cross-site guards have nothing to guard there.
- The new command-line approve path is the mod's backend. A session could run it with the user's
  token, as it could already run `gh api`; that is the limit this ADR records, unchanged. The rule
  stands: a box is ticked only on the user's own answer.
- The mod API is early access. If an app update breaks the mod, the page still works.
- Sessions share one queue build through the mod store and rebuild it unasked at most every 10
  minutes, since each build spends 6 of GitHub's 30 searches a minute.
- The pane draws its own copy of the queue, which changes only when it opens, on Refresh, or
  after the user's own answer. A background read updates the row above the prompt, never the PR
  under the user's finger: an approval always carries the head commit and the readout
  fingerprint of what was drawn, and the script refuses it if either has changed.

## Amendment 3 (2026-12-07): an approval carries forward; the notification opens the session

The user reported two problems with the flow as built.

**A new commit meant a whole second sign-off**
([dev-env#1494](https://github.com/brownm09/dev-env/issues/1494)). A fix for a review finding put
the full readout to the user again, as if they had never seen the PR. The user decided that only a
substantial change comes back to them, and that "substantial" means a design change: the commits
since their approval add, drop or change a design decision in the readout, or change what a person
or session sees or does. Review fixes, a rewording that keeps the meaning, tests, docs and rebases
carry the approval forward. `/signoff` judges this from the change since the approved commit (Step
1b) and, when unsure or unable to read the change, treats it as substantial. A carried approval is a
comment on the PR saying what changed, ending in
`<!-- design-signoff-carried: sha=<head> from=<approved commit> -->`; the user can read it and ask
for a full sign-off. A substantial change gets a new readout that opens with what changed since the
approval, before the repeated detail. The gate and the queue accept the marker only when the `from`
commit's readout, written by the user's account, has its box ticked, so the marker alone approves
nothing.

Rejected, in the dialog that settled it: carrying forward only commits that fix a `/review` finding
(stricter, but an unrelated one-line tweak would still cost the user a full sign-off), and a diff-size
threshold (mechanical, but size isn't significance, and the number would be uncalibrated, ADR-144).
Asking every time with only the delta shown was not offered: the user asked not to be asked.

Consequences:

- The judgement is Claude's, as the classification under `## Design sign-off` already is; the gate
  checks that the approval being carried exists, not that the change was small. The comment makes the
  judgement visible, and the user can overrule it.
- Fixtures in `test_signoff_gate.py` cover the marker: allowed only with the user's ticked `from`
  readout; blocked alone, from an unticked or a stranger's readout, from a stranger, for another
  commit, or quoted in a fence or backticks.

**The notification opened the app, not the session that asked**
([dev-env#1492](https://github.com/brownm09/dev-env/issues/1492)). The desktop app also handles
`claude://code/continue?session=<id>`, which opens one session by the `local_` id the app gives each
desktop session in `CLAUDE_CODE_HOST_SESSION_ID`. `signoff-notify.py` uses it for the click and for
Open Claude, and falls back to `claude:` when the variable holds no such id (a CLI or cloud session).
The link is undocumented, found in the app's URL handler (version 18.19841.1); if an update drops it,
the click opens the app as before.

## Amendment 4 (2026-12-09): screenshots for a change to a running UI

While signing off on
[merickvaughn/lifting-logbook#1927](https://github.com/merickvaughn/lifting-logbook/pull/1927), a
new History tab in four themes, the user asked that sign-offs for UI changes include screenshots, as
a global rule ([dev-env#1525](https://github.com/brownm09/dev-env/issues/1525)). The readout
described the screens; the user had to run the branch to see them.

**Decision.** When a sign-off PR changes what a person sees in a browser or app window, `/signoff`
Step 2b captures each changed screen at the head commit, in every theme and colour mode, plus a
phone-width view for a web page used on phones, from the same no-writes UI the usability test uses.
(Widened by [ADR-173](173-usability-evidence.md)'s 2026-12-10 amendment: every theme at each screen
size tested, and a native app from the Android emulator.)
The session sends the files with `SendUserFile` before asking, and the readout gets a
`## Screenshots` section embedding them. Output read as text (hook messages, command output, skill
instructions) is quoted, as before. A carried-forward approval keeps the earlier screenshots, since
nothing on screen changed; a substantial change gets a new readout and new screenshots.

**Where the images live.** GitHub's API can't attach an image to a comment, so the readout needs a
URL. The user chose an orphan `signoff-assets` branch in the PR's own repo, never merged, with one
folder per PR and commit (`pr-<N>/<sha7>/`), embedded by blob URLs pinned to the assets commit.
They render inline for anyone who can read the repo, and a later push can't change what was
approved. Rejected in the same dialog:

- **Session only** (send them, list local paths in the readout): adds nothing to the repo, but the
  PR's record has no pictures, and an approval ticked on GitHub happens without seeing them.
- **Release assets** (a draft release per repo): nothing in git history, but release-asset images
  don't render inline in comments on a private repo, so the readout would carry links, not pictures.

**Consequences.**

- Binary files grow the repo's object store on a branch nobody merges, about 1-2 MB a UI sign-off
  (#1927's 13 screenshots, 1.6 MB). A plain `git clone` and every `git fetch origin` a session runs
  download them all; only `git clone --single-branch` skips them. If that cost grows noticeable, add
  the negative refspec `^refs/heads/signoff-assets` to `remote.origin.fetch` on the machines that
  fetch, or delete the branch and let GitHub collect the garbage, at the cost of the old readouts'
  images.
- Verified on a public repo (lifting-logbook, 2026-12-09): the blob URL with `?raw=true` returns
  `200 image/png` and the rendered comment has one `<img` per file. On a private repo GitHub serves
  the same URL only to signed-in readers of the repo, which is the user; not yet tried there.
- `/review` Step 2h reports a non-blocking finding when the readout for a UI change has no
  Screenshots section. Like the usability-evidence checks, it is a model's judgement of whether a
  diff changes a screen, uncalibrated (ADR-144), so it never blocks.
- **GIFs for motion or a sequence** (added the same day, [dev-env#1527](https://github.com/brownm09/dev-env/issues/1527)):
  the user asked whether UI work could also get GIFs or short videos. A still can't show a
  transition, a timer, a drag or a multi-step flow, so for those designs Step 2b records a short
  Playwright video of one theme and converts it to a GIF (ffmpeg, two-pass palette, about 10 fps,
  under 2 MB), stored and embedded like the stills. Rejected: a GIF for every UI change (larger and
  slower to review, with little gain for a static screen); embedding the `.webm` or `.mp4` (GitHub
  plays video inline only when uploaded through its web editor, which the API can't do, so it would
  be a link); and Claude in Chrome's GIF recorder as the default (it drives the user's real browser,
  not the branch's mock data, so it isn't repeatable). Example:
  [the chest-entry GIF on #1927](https://github.com/merickvaughn/lifting-logbook/pull/1927#issuecomment-7559104658),
  7 s, 0.9 MB.
- First instance: [the screenshots on #1927](https://github.com/merickvaughn/lifting-logbook/pull/1927#issuecomment-7558684012),
  at assets commit `f693251`.

## Amendment 5 (2026-12-09): every evidence picture is kept, not only the readout's

Asked whether images and GIFs reach the PR or ticket as proof of success as a rule, the user learned
that only a sign-off readout's did, and asked for the rest: "Might as well keep the evidence if we're
going to collect it" ([dev-env#1532](https://github.com/brownm09/dev-env/issues/1532)).

**Decision.** Any screenshot or GIF a session takes to show a change works (for an acceptance
criterion, a manual check, a usability test) goes to the same `signoff-assets` branch by Step 2b's
steps, and is embedded in the Evidence cell of the criterion it proves, or the PR's Testing section.
The post-merge `Verified by` comment copies the row to the issue, image included. A readout reuses
pictures already stored for its head commit. It keeps pictures that were taken; it doesn't require
taking more.

**Rejected:** a separate `evidence-assets` branch (a second store and set of steps); GitHub's web
upload (the API can't create `user-attachments` URLs); and a `/review` finding for a mentioned but
unembedded picture (an uncalibrated mention detector, ADR-144). Nothing enforces the rule.

**Consequences.** The branch name now says less than it holds. It grows on PRs without a sign-off
too, which the fetch-cost note above already covers. An `<img>` tag in an Evidence cell has no `|`,
so the table parsers (Switchyard's, `deferred-followup-sweep.py`) read rows as before.

## Amendment 6 (2026-12-20): only the readout's first part in chat, wherever it is raised

**Context.** Decision item 3 had the session print everything above the fold in chat: the design
decisions, the full usability evidence with its tables, and the screenshots section. In the
lifting-logbook PR #2162 session on 2026-12-12 the user asked for the readout in the session every
time, but only its first section, what was designed and the tradeoffs, with a link to the rest
([dev-env#1649](https://github.com/brownm09/dev-env/issues/1649)). Sign-offs raised in child
sessions also reached the user through a manager as "a sign-off is waiting" and a link.

**Decision.** `/signoff` Step 5 always prints the readout's title, *What changed since you
approved* when present, *What this PR does* and *Design decisions*, then one line linking the
readout. The usability evidence, its tables, the screenshots section and the review stay on GitHub;
screenshots are still sent with `SendUserFile`. A descendant session prints the excerpt in its own
chat and puts it first in its report to the session that started it; a subagent returns it to its
parent; any session relaying a sign-off, a `/workstreams` manager included, prints it from the
readout comment. The readout itself and the signoff-queue pane are unchanged.

**Rejected:** keeping the full above-the-fold print (the user's complaint); a summary in the
session's own words (a paraphrase can drop a tradeoff, the thing being approved); only a link
(the user asked for the excerpt in the session every time).

**Consequences.** The user reads the usability evidence on the PR, not in chat, so a problem it
reports is one click further away. The global sign-off rule names the excerpt, so it applies in
sessions that never load `/signoff`.

## Amendment 7 (2026-12-22): the queue lists Claude sessions waiting on the user

[dev-env#1655](https://github.com/brownm09/dev-env/issues/1655), under
[dev-env#1650](https://github.com/brownm09/dev-env/issues/1650): a sign-off is one kind of wait on the
user, and a session stopped on an `AskUserQuestion` dialog is another. The queue (`--json`, `--list`,
the page and the mod) now lists each such desktop session with its `#local_<id>` link and its
questions and options verbatim. It answers nothing: the user answers in the session.

**Decision.** A new hook, `waiting-session-record.py`, writes
`~/.claude/scratch/waiting-sessions/<session id>.json` on `PreToolUse(AskUserQuestion)` (the app's
`CLAUDE_CODE_HOST_SESSION_ID`, the folder, the time, the questions) and removes it on
`PostToolUse` or `PostToolUseFailure` (`AskUserQuestion`), or the session's next `UserPromptSubmit`.
The queue joins the records with `claude agents --json`: a record is listed only while its session
shows as `waiting` (an open dialog reads `waiting`, "input needed"), so a record a clear missed
drops out once the session moves on.

**Rejected:** the mod's app API (a mod sees only its own session, and the page runs outside the
app); `claude agents --json` alone (no question and no `local_` id); a `Notification` hook (its
payload has no question); the app's session store on disk (undocumented internals); recording
permission prompts too (no question to copy). The comparison is the design record on the issue.

**Consequences.** Only `AskUserQuestion` waits appear, not permission prompts or a question asked in
prose. A terminal or headless session writes no record: it has no session link. The record holds
the question text in the scratch folder for as long as the dialog is open; writing prunes records
older than a week. The desktop mod draws the link as text to paste, because its `Link` refuses a
non-URL href.

## Amendment 8 (2027-01-01): an Approve merge button on the sign-off notification

[dev-env#1863](https://github.com/brownm09/dev-env/issues/1863). The owner's rule, typed
2027-01-01 in the dev-env workstream manager: "signoff notification should have an approve button
like deploy notifications." Until now the notification only opened the session or the readout, and
approving meant answering there.

**Decision.** `signoff-notify.py` stays the one entry point (dev-env#1854). When its watcher
starts (not `--once`, not `--coordinator`) it reads the PR once. If the PR is open and the readout for
its head commit has an unticked box, it records the head commit, the readout's fingerprint and a
one-time nonce in `~/.claude/signoff-notify/state/` (one file per PR), and the notification carries **Approve
merge** and **Review** buttons, in the deploy notification's order
([ADR-163](163-production-deploy-approval-notifications.md)). Approve merge opens
`signoff-approve:<owner>/<repo>/<N>/<head>/<nonce>`, a URL scheme that
`register-deploy-approval-notifier.ps1` now registers beside `deploy-approve:`. Its handler,
`signoff-notify.py --approve`, ticks the box only when the nonce and head match the record, the PR is
still open at that commit, the box is unticked and the readout is unchanged. It ticks through
`signoff-queue.py`'s guarded tick (Amendment 1), which re-reads the head and the readout just before
it writes. Anything else writes nothing and shows "Merge not approved" with the reason. An approval
spends the nonce and stops the watcher, as answering the dialog's `--stop` does. The merge gate is
unchanged: the box ticked this way is the same box.

On the phone, where the deploy notifier's `ntfy` block is set up
([dev-env#1511](https://github.com/brownm09/dev-env/issues/1511)), the first notification is pushed
with the same two buttons. Approve merge publishes `signoff-approve <path>` to the shared reply topic,
and the watcher reads it about every 30 seconds while it runs, through the same checks. Each notifier
matches only its own message prefix.

**Rejected:** a scheduled task polling sign-offs like the deploy notifier's `--tick` (a second poller
and install, for waits the watcher already covers); a separate register script for the scheme (the
machine-installs manifest requires every register script to own a task); a fresh `gh` edit in the
handler (it would duplicate the queue's guarded tick, which the gate and queue already trust); a
button without a nonce (any web page could open the link). The design record is on the issue.

**Consequences.** Request changes and Hold still go through the session. The session's dialog stays
open after a button approval; its Step 6 re-reads the box and finds it ticked. A phone tap works only
while the watcher runs (30 minutes, or until the dialog is answered). The scheme reaches a machine only
when `register-deploy-approval-notifier.ps1` is run there, from outside the Claude app. As before
(Decision, Limit), a process running as the user could tick the box; the button adds no authority
that `gh` doesn't already have.

## Amendment 9 (2027-01-02): the pane reads waiting sessions on their own, and has no desktop hotkeys

[dev-env#1821](https://github.com/brownm09/dev-env/issues/1821). In the first live check of Amendment
7 the mod's pane never offered the waiting sessions, its hotkeys did nothing in the desktop app, and
its rows broke into columns. The sessions came only with a full build, which reads every PR from
GitHub first and which another session's build can hold back for 3 minutes, so a dialog could open
and close unseen.

**Decision.** `signoff-queue.py --sessions` prints only the waiting sessions and reads nothing from
GitHub. The pane runs it when it opens and on Refresh, beside the build and never waiting for it, and
draws whichever list was read later, that one or the build's own. Each list carries `readAt`, when the
script read it: a build reads the sessions last, minutes after it began, so the time a read was
started, or its result arrived, would pick the older list. A failed read keeps the list and marks it
"(may be wrong)", and while a read runs the count says "checking", since a bare 0 told a usability
tester that nothing waited. The row that counts them is always drawn, even at 0: one that appeared
when the read ended would push Approve merge down from under the pointer. `--json` still carries the sessions, for
the row above the prompt and for sessions running the older mod. In the desktop app the pane's buttons
carry no hotkeys. They didn't register there, and if they did, `a` would approve a merge beside a
question dialog that labels its own options A, B and C. Other surfaces keep them. An answer pressed
while the queue is being read still writes nothing, and now says so: a usability tester's first Hold
was lost without a word.

**Rejected:** rebuilding more often (each build spends 8 of GitHub's 30 searches a minute, for files
already on this machine); writing the separate read into the shared build (any write there makes a
build in progress elsewhere drop its result); reading the sessions on the one-minute timer (a process
a minute, in the background, for a count); trying harder to get the keyboard focus (the pane already
asks for it, and whether the app grants it isn't the mod's to decide).

**Consequences.** The pane always spends one row on a count that is usually 0. A dialog that opens while the pane is already up still needs a Refresh, since the
pane never changes under the user's finger (Amendment 2). The row above the prompt can lag by a build
(10 minutes) in sessions whose pane wasn't opened.

## References

- Bacchelli, A. and Bird, C., [Expectations, Outcomes, and Challenges of Modern Code Review](https://www.microsoft.com/en-us/research/publication/expectations-outcomes-and-challenges-of-modern-code-review/), ICSE 2013 (read from a search summary only).
- GitHub Docs, [About pull request reviews](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/reviewing-changes-in-pull-requests/about-pull-request-reviews) (pull request authors cannot approve their own pull requests; not loaded this session).
- Claude Code documentation, [Plugins](https://code.claude.com/docs/en/plugins) and [Plugin marketplaces](https://code.claude.com/docs/en/plugin-marketplaces) (relative plugin paths from the marketplace root; the mod API itself is declared in the `plugin-authoring` skill's types for the build in use, 2.1.334).
- Visual Studio Code, [Webview API](https://code.visualstudio.com/api/extension-guides/webview) and [Testing Extensions](https://code.visualstudio.com/api/working-with-extensions/testing-extension) (not loaded this session).
- GitHub Docs, [Rate limits for the REST API: search](https://docs.github.com/en/rest/search/search#rate-limit) (30 requests a minute when authenticated).
- Microsoft Learn, [GetLastInputInfo function (winuser.h)](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getlastinputinfo).
