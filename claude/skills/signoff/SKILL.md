---
name: signoff
description: Put a design or UI/UX PR to the user for sign-off before merge. Posts one readout comment on the PR (design decisions and their tradeoffs first, then the usability evidence, then the review, disposition and tests folded away) with an Approve merge checkbox, prints its title, what the PR does and the design decisions in chat with a link to the rest, shows a Windows notification, and asks Approve merge / Request changes / Hold. The user approves in the session or by ticking the box on GitHub; the merge gate (pre-merge-findings-gate.py) checks the box. Only a scheduled routine or headless run, with no one to answer, records a pending sign-off and labels the PR signoff-pending. After an approval, a later commit that changes no design decision, no format other tools read and nothing a person sees carries the approval forward with a comment saying what changed; a substantial change is put to the user again, opening with what changed. Invoke as /signoff <PR-URL>.
argument-hint: "<PR-URL>"
allowed-tools: Bash Read Write AskUserQuestion
---

The user signs off on every PR whose body says `Required: yes` under `## Design sign-off`
(architecture/design or UI/UX changes; global `claude/CLAUDE.md` → Git Workflow, ADR-170). The merge
gate, `pre-merge-findings-gate.py` (through `_signoff_gate.py`), blocks the merge of such a PR until
the readout comment for its head commit has its **Approve merge** box ticked. The user ticks it on
GitHub, or picks Approve merge in this skill's dialog and the skill ticks it, so both leave the same
record. You run `gh` with the user's token and could tick the box yourself: never tick it without the
user's own answer.

The gate counts only comments the user's own account wrote (`viewerDidAuthor`), so a stranger's
comment on a public repo can't approve. It ignores anything inside a code fence or an HTML comment,
and it counts only the exact box line this skill writes, naming the head commit.

An approval covers later commits that change no design decision, no format other tools read and
nothing a person sees: Step 1b carries it forward with a comment saying what changed, and asks
nothing (the user's decision, dev-env#1494). Only a substantial change is put to the user again,
and that readout opens with what changed since their approval.

## Step 1 — Read the PR

```bash
gh pr view "<PR_URL>" --json number,title,url,state,body,headRefOid,labels,comments
```

Store **HEAD** = `headRefOid` (the full SHA), **HEAD7** = its first 7 characters, **STATE**,
**LABELS**, and the `## Design sign-off` section's `Required:` line. If it says `no`, or the section is
missing, tell the user the PR doesn't need sign-off and stop, unless they asked for it anyway.

Look only at comments with `viewerDidAuthor: true`. First, a
`<!-- design-signoff: sha=<HEAD> outcome=pending -->` marker while **STATE** is `OPEN` means an
earlier unattended run flagged the PR but its merge didn't happen. If this session is attended
(Step 4), remove the label (`gh pr edit "<PR_URL>" --remove-label signoff-pending`) so the gate
blocks again: the user answers now. Then take the first of these that matches:

- A comment carrying `<!-- design-signoff-readout: sha=<HEAD> -->` with the line
  ``- [x] **Approve merge** for `<HEAD7>` `` as its first box line (outside any code fence): the user has signed off on this
  commit. Remove the `signoff-pending` label if the PR carries it, say so, and stop.
- A `<!-- design-signoff-carried: sha=<HEAD> from=<sha> -->` marker whose `from` readout is ticked:
  an earlier run already carried the approval to this commit. Do the same as for a ticked readout,
  unless the user asked to see the whole readout again (a reply on that comment, or in the
  session): then store APPROVED and the rest from that `from` readout, as in the last bullet, and
  go to Step 1b, taking its **Substantial** branch whatever the change (a DELTA bullet whose change
  fits none of the kinds is led by **No design change**).
- A comment carrying `<!-- design-signoff-readout: sha=<HEAD> -->` whose first box line is not
  ticked: this commit is already before the user. Don't carry an approval forward or post another
  readout; store that comment's URL as **READOUT_URL** and go to Step 4.
- Otherwise, the newest readout for another commit whose first box line is ticked: the user approved
  an earlier commit. Store **APPROVED** (its marker's full SHA), **APPROVED7** (its first 7
  characters), **APPROVED_URL** (that comment's URL) and **CHANGE_URL**
  (`https://github.com/<owner>/<repo>/compare/<APPROVED7>...<HEAD7>`), and go to Step 1b. With none,
  go to Step 2.

## Step 1b — Earlier approval: carry it forward, or say what changed

Read what changed since the approval:

```bash
gh api "repos/<owner>/<repo>/compare/<APPROVED>...<HEAD>" --jq '{status, files: [.files[] | "\(.status) \(.filename) +\(.additions) -\(.deletions)"], commits: [.commits[].commit.message | split("\n")[0]]}'
gh api "repos/<owner>/<repo>/compare/<APPROVED>...<HEAD>" -H "Accept: application/vnd.github.diff"
```

`status` is `ahead` when the branch only gained commits. Any other status means a rebase or force
push, and the three-dot diff can then include other merged work: read `gh pr diff "<PR_URL>"` instead
and set it against the approved readout's **What this PR does** and **Design decisions**. If neither
read works, the change is substantial.

The change is **substantial** when it adds, drops or changes any entry in the approved readout's
Design decisions (a choice, an alternative now taken, a side of a tradeoff), adds or changes an
interface, file format or output something else parses, adds a hook, skill or routine, or adds,
removes or changes the meaning of anything a person or session sees or does (a screen, control,
message, prompt or step). Fixes for review findings, a rewording that keeps the meaning, tests,
docs and a rebase are not, unless they also do one of those things: then the change is substantial.
When unsure, it is substantial.

- **Not substantial:** post this comment (written with the Write tool, as in Step 3), remove the
  `signoff-pending` label if the PR carries it, print the comment in chat, and stop. No dialog and no
  notification: the gate accepts the marker because APPROVED's readout is ticked.

  ```
  ## Sign-off carried forward to `<HEAD7>`

  Your approval of `<APPROVED7>` carries forward to `<HEAD7>`, the PR's latest commit: Claude judged
  that the commits since then change no design decision, no format other tools read, and nothing a
  person sees.
  [Your earlier approval](<APPROVED_URL>) · [The full change, to check](<CHANGE_URL>)

  **What changed:**
  <2-4 bullets in plain words, one per commit or group of commits, each saying why it leaves the
  design alone>

  This PR merges right after this comment, without waiting for you, so it may already be merged
  when you read this. If you disagree, tell the Claude session that posted this (its chat shows
  this comment too): that session files a follow-up issue, or reverts the change on `main` if you
  ask.

  <!-- design-signoff-carried: sha=<HEAD> from=<APPROVED> -->
  ```

- **Substantial:** store **DELTA**, 2-5 bullets, each led by its kind in bold (**Design decision**, which
  includes a new hook, skill or routine; **Format other tools read**; or **What you see**), then what it was in
  `<APPROVED7>` ("none" for something new) and what it is now. When the change couldn't be read, DELTA is one bullet saying so,
  with the errors, and that the whole readout needs reading again. Go to Step 2; Step 3 puts DELTA
  first in the readout.

## Step 2 — Make sure the review is current

Find the last comment carrying `<!-- review-findings:`. If there is none, or the head commit is
newer than it (the staleness test in `/review` Step 2), run `/review <PR_URL>` first. Its comment
must have a **Design decisions** section; if an older review lacks one, write it now from the PR
body, the linked issue and the diff, in the form `/review` Step 8 gives.

## Step 2b — Screenshots, for a change to a running UI

When the PR changes what a person sees in a browser or an app window (a page, a dialog, a desktop
panel), the user approves from pictures, not from a description (dev-env#1525). Skip this step when
nothing on screen changed (architecture only, or output read as text: a hook message, a command's
output, a skill's instructions, which the usability evidence already quotes).

Pictures already committed to `signoff-assets` under `pr-<N>/<HEAD7>/` as evidence for this commit
(CLAUDE.md, *Keep every screenshot or GIF*) are reused: embed them and capture only the screens,
themes or GIF still missing.

1. **Capture each changed screen at HEAD**, in every theme and colour mode the UI offers (a light
   and dark pair at least, where it has both), at each screen size the usability test used
   (`~/.claude/templates/usability-evidence.md` section 2 step 1, dev-env#1575): desktop at 1280 px
   wide, and, for a web page that can be used on a phone, phone at 375 by 812 in every theme too
   (Playwright: `viewport: { width: 375, height: 812 }, isMobile: true, hasTouch: true` on the
   context). A native mobile app is captured on the Android emulator in light and dark
   (`adb shell cmd uimode night yes|no`, wait 3 seconds, `adb exec-out screencap -p`; win11-init-tools
   `apps/AndroidEmulator/README.md`). Use the UI where
   nothing real is written, as the usability test does (`~/.claude/templates/usability-evidence.md`
   section 2 step 1): the project's e2e mock or fixture data, a demo mode. A temporary Playwright
   spec that sets the theme the way the project's own e2e specs do and calls `screenshot()` works
   for a web app, and its config starts the servers itself; delete it afterwards, never commit it.
   Put the state the design is about on screen: the open menu, the error, the filled form. Name
   each file `<n>-<screen>-<theme>.png`, where `<n>` numbers the screen (1 for the first changed
   screen, 2 for the next), the phone views `<n>-<screen>-phone-<theme>.png`, and a native app's
   `<n>-<screen>-android-<theme>.png`.

   **Add a GIF when the design is about motion or a sequence** (a transition, a timer, a drag, a
   multi-step flow), which a still can't show; other UI changes get stills only (dev-env#1527).
   Record one theme, the one the app opens in, against the stills' mock data: give the Playwright
   context `recordVideo: { dir, size: { width: 800, height: 600 } }`, pace the steps with short
   waits so each is visible, and close the context to save the `.webm`, which Playwright names
   itself; rename it `rec.webm`. Convert it with ffmpeg's two-pass palette, keeping it to about
   5-10 seconds, 10 fps and under 2 MB. Name the GIF like a still, with `<n>` continuing the
   screens' numbers and `<flow>` a short slug of what it shows (`5-chest-flat-entry-dark.gif`):

   ```bash
   ffmpeg -i rec.webm -vf "fps=10,scale=800:-1:flags=lanczos,palettegen" pal.png
   ffmpeg -i rec.webm -i pal.png -lavfi "fps=10,scale=800:-1:flags=lanczos[x];[x][1:v]paletteuse" <n>-<flow>-<theme>.gif
   ```

   Over 2 MB (`ls -l`): cut the clip to the steps that matter (`-ss <start> -t <seconds>` before
   each `-i rec.webm`) and convert again; if still over, lower `scale` to 640, then `fps` to 8, in
   both commands, converting after each. If it still won't fit, use it and give its size in the
   GIF's heading.

   Embed the GIF, not the video: GitHub plays a video inline only when it was uploaded through its
   web editor, which the API can't do, so a committed `.webm` would show as a link.
2. **Commit them to the repo's `signoff-assets` branch**, an orphan branch that is never merged,
   under `pr-<N>/<HEAD7>/`. Work in a separate worktree, never the canonical checkout. If the fetch
   finds the branch, check it out detached, so no local branch is left to collide with the next
   sign-off; if it reports no such ref, create it (`--orphan` needs git 2.42 or later), and add a
   `README.md` saying what the branch holds and that it is never merged:

   ```bash
   git -C <repo> fetch origin signoff-assets
   git -C <repo> worktree add --detach <path> origin/signoff-assets   # branch found
   git -C <repo> worktree add --orphan -b signoff-assets <path>       # no such ref
   ```

   `git add` and commit with a pathspec of the new folder (and the README, when you created the
   branch), push with `git -C <path> push origin HEAD:refs/heads/signoff-assets` (rejected because
   another sign-off pushed first: `git -C <path> pull --rebase origin signoff-assets`, which works
   detached, then push again), and once a push succeeds store **ASSETS_SHA**, the commit you pushed
   (`git -C <path> rev-parse HEAD`; a rebase changes it, so read it after that push). Then remove
   the worktree, and the local branch if you created one, so nothing is left behind (dev-env#1754):
   `git -C <repo> worktree remove <path>`, then `git -C <repo> branch -D signoff-assets` only in
   the orphan case. If no push succeeded, remove neither. The nightly prune removes any that a
   failed run leaves. Embed each image as
   `<img src="https://github.com/<owner>/<repo>/blob/<ASSETS_SHA>/pr-<N>/<HEAD7>/<file>?raw=true" width="240" alt="<screen>, <theme> theme">`,
   pinned to the commit so a later push can't change what was approved. Keep quotation marks out
   of `alt` text: one ends the attribute and drops the image. After posting (the comment id ends
   the URL `gh pr comment` prints), check that the rendered HTML has one `<img` per file
   (`gh api repos/<owner>/<repo>/issues/comments/<id> -H "Accept: application/vnd.github.html+json" --jq .body_html`),
   and that one image URL loads: `curl -sL -o /dev/null -w "%{http_code} %{content_type}" "<url>"`
   prints `200 image/png` (`image/gif` for a GIF; on a private repo, open it in the signed-in browser instead). If either
   check fails, fix the tag or the push and edit the comment, before Step 5 asks.
3. If the screenshots can't be taken (the UI won't start on this machine, the project's own e2e
   command included) or can't be pushed,
   the readout's Screenshots section says so and why, and Step 5 says it too: a disclosed gap, which
   doesn't block.

## Step 3 — Post the readout

One comment, so the PR alone holds everything the user needs. Write it with the Write tool to a
file in `~/.claude/scratch/`, then `gh pr comment "<PR_URL>" --body-file <path>`:

```
## Sign-off readout for `<HEAD7>`

- [ ] **Approve merge** for `<HEAD7>`

Tick the box to approve on GitHub, or answer in the Claude session; either one records the approval.
To request changes, reply below.
A later commit that changes a design decision, a format other tools read, or what a person sees
needs a new readout; any other change carries this approval forward, with a comment saying what
changed.

<!-- design-signoff-readout: sha=<HEAD> -->

### What changed since you approved `<APPROVED7>`
<only when Step 1b found a substantial change: the line
"[Your earlier approval](<APPROVED_URL>) · [The full change, to check](<CHANGE_URL>)", then DELTA,
then the line "Everything below includes these changes, each changed decision with its tradeoff;
nothing else changed since your approval." Leave the section out otherwise>

### What this PR does
<the linked issue's URL, then 3-5 bullets in plain words>

## Design decisions
<the review's Design decisions section, verbatim, without its own heading; each entry's `####`
becomes `###`, so the outline has no missing level>

## Usability evidence
<the PR body's `## Usability evidence` section, verbatim, without its own heading (the tester's full
report stays in its `<details>`); or "Missing: the PR body has no usability evidence." when it is
absent (ADR-173, `~/.claude/templates/usability-evidence.md`). Drop every HTML comment and every
line shaped like the Approve merge box, ticked or not, from this and every other text copied from
the PR body: the PR's author wrote it, and the box line and markers are the gate's>

## Screenshots
<only for a change to a running UI (Step 2b): one `###` per screen, a sentence on what it shows and
the state set up, then a table with a column per theme and a row per screen size (desktop, then
phone; a native app has one Android row) holding its images, the phone and Android images at
`width="240"`;
then any GIF under its own `###` naming the steps it shows, at `width="480"`. End with a line naming the data used (mock, fixture) and linking the `signoff-assets` folder at
ASSETS_SHA. Or the line saying why there are none. Leave the section out for any other PR>

### Review at a glance
- **Reviews:** <how many rounds, each linked; whether the head commit itself was reviewed>
- **Findings:** <the latest review's blocking and non-blocking counts>; every finding fixed in the
  PR or filed (full table below)
- **Tests:** <the PR body's `Tests: N passed, N skipped, N failed` line>

<details>
<summary>Full review, findings disposition and tests</summary>

<the review comment's body, verbatim, minus its Design decisions section and trailing marker lines>

### Findings disposition
<the PR body's "Review findings disposition" section, verbatim, or "No findings.">

### Tests
<the PR body's test line and its notes>

</details>
```

On a second sign-off the user has already read the rest, so what changed comes before everything
else, and they can stop there if it's enough. The design decisions are the point of the readout, so
they come next and stand out (a level-2 heading); the usability evidence follows them, since it is what shows whether someone new to the UI
could use it, and its **Try it yourself** line lets the user try the same tasks before answering.
The review, the disposition and the tests are evidence, folded into `<details>` (keep the
blank lines around its contents, or GitHub won't render the Markdown inside). Keep the box line
exactly as above, and above everything quoted: the gate doesn't count a box with a `<!--` (even a
backticked one) before it. GitHub caps a comment at 65,536 characters: if the file is longer than
about 60,000, replace each tester's full report with a link to the PR body, then, if still too long,
the verbatim review with its Summary and findings, plus a link to the full review comment, then the
rest of the usability evidence with its task tables and a link to the PR body's section. Store **READOUT_URL**, the new comment's URL
(`gh pr comment` prints it). If posting fails, stop and report it: without a readout the gate can't
be satisfied.

## Step 4 — Attended or unattended

**Unattended** means this session was started by a scheduled task (a routine) or a headless
`claude -p` run, and its prompt says so. Only then go to Step 7.

Everything else is attended, and continues to Step 5. In particular:

- If `AskUserQuestion` is listed only as a deferred tool, load it (`ToolSearch` with
  `select:AskUserQuestion`) before deciding it isn't there.
- A subagent never takes Step 7. Return the chat excerpt (Step 5.1) and READOUT_URL to the parent
  and say the sign-off is waiting; the parent asks the user.
- **Relaying a sign-off.** A session that tells the user about a sign-off raised elsewhere, by a
  subagent, a child or deeper descendant session, or a `/workstreams` manager's stream, prints the
  same excerpt as Step 5.1 in its own chat, read from the readout comment at READOUT_URL
  (`gh api repos/<owner>/<repo>/issues/comments/<id>`), and sends the screenshots with
  `SendUserFile`, downloading each image the readout's Screenshots section links into the scratch
  directory first; if it can't, it says the readout link carries them. "A sign-off is waiting" with
  only a link is a missed step. A coordinator that puts the sign-off to the user also shows its
  notification, after its dialog is on screen, never before (`/workstreams` Step 4, *Sign-off
  notification*).

## Step 5 — Put it to the user

1. **Print the readout's first part in chat, always.** This is not optional: a readout posted only
   on GitHub is a missed step. Print, as posted and without summarizing, the readout's title,
   **What changed since you approved** when present, **What this PR does** and **Design
   decisions** (every decision with its tradeoff), then one line linking READOUT_URL for the rest.
   Leave out the Approve merge box, which does nothing in chat.
   Don't print the usability evidence, its tables, the Screenshots section or the review: the user
   opens the readout for those (their words, 2026-12-12, dev-env#1649). A session another session
   started (a child or deeper descendant) prints the excerpt in its own chat too, and puts it at
   the start of its report to the session that started it, so a relay cut short still carries the
   link. Then send the screenshot files with
   `SendUserFile` (`display: "render"`), every theme and screen size of each changed screen and
   any GIF, so the user sees them
   where they answer; where that tool doesn't exist, the readout link carries them.
2. **Notify.** Start the reminder in the background (`run_in_background: true`). Clicking it, or its
   Open Claude button, opens this session (it reads `CLAUDE_CODE_HOST_SESSION_ID`; outside the
   desktop app, just the app); its Read on GitHub button opens the readout. Each repeat replaces the
   last.

   **Approve merge button** (the owner's rule, 2027-01-01: "signoff notification should have an
   approve button like deploy notifications"; dev-env#1863, ADR-170 Amendment 8). While the PR is
   open and the readout's box is unticked, the notification carries **Approve merge** and **Review**
   (the readout) instead of Read on GitHub, and so does the phone push where ntfy is set up.
   Approve merge ticks the readout's box for HEAD, exactly as this skill's Step 6 does, after
   checking a one-time nonce, the head commit, that the PR is still open, that the box is still
   unticked and that the readout hasn't changed. Otherwise it writes nothing and a second
   notification says why. Request changes and Hold still go through the dialog. A box ticked this
   way is the same record as one ticked on GitHub, and the merge gate takes it with no extra step.
   To check the button on a machine: `py -3 ~/.claude/scripts/signoff-notify.py --test-toast --url
   "<READOUT_URL>"`, press Approve merge, and see "Merge not approved". The button needs the
   `signoff-approve:` URL scheme, which `register-deploy-approval-notifier.ps1` registers.

   ```bash
   py -3 ~/.claude/scripts/signoff-notify.py --url "<READOUT_URL>" --title "<owner/repo>#<N>: <title>"
   ```

   **Coordinated, no notification here.** A session with a coordinator (a `/workstreams` manager
   started it, or its brief names the session that relays its questions) adds
   `--coordinator <that session's local_ id>`: the script then shows nothing and logs the skip. The
   owner answers sign-offs in the coordinator, which shows the notification only once its own
   dialog for this sign-off is on screen (`/workstreams` Step 4; the owner, 2026-12-31,
   dev-env#1854). The report to the coordinator (step 1) is how it learns of the sign-off. A session
   with no coordinator notifies as above.

3. **Explain-back, only if turned on.** Read `~/.claude/skills/signoff/config.json`. If
   `explain_back` is `true`, ask in prose for one sentence per entry in the Design decisions
   section, in the user's own words, and wait for the reply. Compare it with the entries. Where it
   misses or contradicts one, say which and explain it again, then go on. This informs the user and
   never blocks. If the file is missing or the flag is `false`, skip this.
4. **Ask** with `AskUserQuestion`, single-select. The question names the PR URL and HEAD7, and says
   they can also tick the box on GitHub. Options, in this order:
   - **Approve merge**: the tradeoffs are acceptable.
   - **Request changes**: you'll say what to change.
   - **Hold**: leave it open, decide later.
5. **Stop the reminder**, whatever the answer. This also clears the notification:

   ```bash
   py -3 ~/.claude/scripts/signoff-notify.py --stop "<READOUT_URL>"
   ```

## Step 6 — Record the answer

- **Approve merge:** tick the box in the readout. Read the comment's body by its id (from
  READOUT_URL's `#issuecomment-<id>`), replace the line ``- [ ] **Approve merge** for `<HEAD7>` ``
  with ``- [x] **Approve merge** for `<HEAD7>` ``, and write it back. Do the replacement with the
  Write and Read tools on a scratch file, not a shell one-liner:

  ```bash
  gh api repos/<owner>/<repo>/issues/comments/<id> --jq .body > ~/.claude/scratch/readout_<id>.md
  # Edit the file: tick the Approve merge box only.
  gh api -X PATCH repos/<owner>/<repo>/issues/comments/<id> -F body=@$HOME/.claude/scratch/readout_<id>.md --jq .html_url
  ```

  Re-read the comment and confirm the box is ticked. If the PR carries `signoff-pending` (an
  after-the-fact sign-off), also run `gh pr edit "<PR_URL>" --remove-label signoff-pending`.
- **Request changes:** post the user's words as a reply. If the PR is open, make the changes, re-run
  `/review`, then this skill for the new head commit. If it already merged, file a follow-up issue
  with their words and link it from the reply; revert only if the user says so.
- **Hold:** record nothing. Tell the user the PR stays open, the merge gate will block it, and they
  can approve later by ticking the box on GitHub.

If the user ticked the box on GitHub, or with the notification's Approve merge button, while the
dialog was open, their dialog answer still applies; re-read the comment before writing so you don't
untick or double-tick it.

## Step 7 — Unattended: merge, then flag

The user chose this for sessions with no one to answer (dev-env#1459). Step 4 decides when it
applies.

1. Make sure the label exists, then add it (`--force` makes the create idempotent):

   ```bash
   gh label create signoff-pending --repo <owner/repo> --color FBCA04 --description "Merged without the user's design sign-off; tick Approve merge in the readout" --force
   gh pr edit "<PR_URL>" --add-label signoff-pending
   ```

2. Post a comment, written with the Write tool as in Step 3:

   ```
   Design sign-off: pending. No one could answer in this session, so this PR merges now and waits
   for the user's sign-off: tick Approve merge in the readout above, or run `/signoff <PR_URL>`.

   <!-- design-signoff: sha=<HEAD> outcome=pending -->
   ```

3. Notify once: `py -3 ~/.claude/scripts/signoff-notify.py --url "<READOUT_URL>" --title "Merged, awaiting sign-off: <title>" --once`.
4. Continue with the merge. The gate accepts a `pending` marker only together with the label.
5. **If the merge doesn't happen** (a required check pending, branch protection, an error), remove
   the label at once, `gh pr edit "<PR_URL>" --remove-label signoff-pending`, so a later merge of the
   same commit can't pass on this record, and reply on the PR that the pending sign-off was withdrawn.

After the fact, the user approves by ticking the readout's box on GitHub, or through the sign-off
queue; the next `/signoff` run on the PR (or the queue) sees the tick and removes the label.

**Several waiting at once.** When the user wants to work through every PR awaiting sign-off, across
repos, point them to the queue rather than running this skill per PR:
`py -3 ~/.claude/scripts/signoff-queue.py` (`--list` to print it). It shows each readout and records
Approve merge / Request changes / Hold exactly as Step 6 does. It can only approve a PR that already
has a readout for its head commit, so post readouts with this skill first.
