---
name: signoff
description: Put a design or UI/UX PR to the user for sign-off before merge. Posts one readout comment on the PR (review, tradeoffs, disposition, tests) with an Approve merge checkbox, prints it in chat, shows a Windows notification, and asks Approve merge / Request changes / Hold. The user approves in the session or by ticking the box on GitHub; pre-merge-signoff-gate.py checks the box. When no one can answer, records a pending sign-off and labels the PR signoff-pending. Invoke as /signoff <PR-URL>.
argument-hint: "<PR-URL>"
allowed-tools: Bash Read Write AskUserQuestion
---

The user signs off on every PR whose body says `Required: yes` under `## Design sign-off`
(architecture/design or UI/UX changes; global `claude/CLAUDE.md` → Git Workflow, ADR-170).
`pre-merge-signoff-gate.py` blocks `gh pr merge` on such a PR until the readout comment for its head
commit has its **Approve merge** box ticked. The user ticks it on GitHub, or picks Approve merge in
this skill's dialog and the skill ticks it, so both leave the same record. You run `gh` with the
user's token and could tick the box yourself: never tick it without the user's own answer.

## Step 1 — Read the PR

```bash
gh pr view "<PR_URL>" --json number,title,url,state,body,headRefOid,labels,comments
```

Store **HEAD** = `headRefOid` (the full SHA), **STATE**, **LABELS**, and the `## Design sign-off`
section's `Required:` line. If it says `no`, or the section is missing, tell the user the PR doesn't
need sign-off and stop, unless they asked for it anyway.

If a comment already carries `<!-- design-signoff-readout: sha=<HEAD> -->` with its Approve merge box
ticked, the user has signed off on this commit (on GitHub, or earlier): remove the
`signoff-pending` label if the PR carries it, say so, and stop.

## Step 2 — Make sure the review is current

Find the last comment carrying `<!-- review-findings:`. If there is none, or the head commit is
newer than it (the staleness test in `/review` Step 2), run `/review <PR_URL>` first. Its comment
must have a **For the approver** section; if an older review lacks one, write it now from the PR
body, the linked issue and the diff, in the form `/review` Step 8 gives.

## Step 3 — Post the readout

One comment, so the PR alone holds everything the user needs. Write it with the Write tool to a
file in `C:/Users/brown/.claude/scratch/`, then `gh pr comment "<PR_URL>" --body-file <path>`:

```
## Sign-off readout for `<HEAD first 7>`

- [ ] **Approve merge** for `<HEAD first 7>`

Tick the box to approve on GitHub, or answer in the Claude session. Request changes: reply below.
A new commit needs a new readout.

<!-- design-signoff-readout: sha=<HEAD> -->

<the review comment's body, verbatim, minus its trailing marker lines>

### Findings disposition
<the PR body's "Review findings disposition" section, verbatim, or "No findings.">

### Tests
<the PR body's `Tests: N passed, N skipped, N failed` line>
```

The gate counts any ticked line starting `- [x] **Approve merge**` in a comment carrying the readout
marker for the head commit, so keep that box the only such line. Store **READOUT_URL**, the new comment's URL (`gh pr comment` prints it).

## Step 4 — Attended or unattended

If `AskUserQuestion` isn't available (a scheduled routine, a background or headless session), go to
Step 7. Otherwise continue.

## Step 5 — Put it to the user

1. **Print the readout in chat, in full,** as posted. Don't summarize it: the point is that the user
   reads it.
2. **Notify.** Start the reminder in the background (`run_in_background: true`). Clicking it opens
   the Claude app; its Read on GitHub button opens the readout.

   ```bash
   py -3 ~/.claude/scripts/signoff-notify.py --url "<READOUT_URL>" --title "<owner/repo>#<N>: <title>"
   ```

3. **Explain-back, only if turned on.** Read `~/.claude/skills/signoff/config.json`. If
   `explain_back` is `true`, ask in prose for one sentence per tradeoff in the For the approver
   section, in the user's own words, and wait for the reply. Compare it with the tradeoffs. Where it
   misses or contradicts one, say which and explain it again, then go on. This informs the user and
   never blocks. If the file is missing or the flag is `false`, skip this.
4. **Ask** with `AskUserQuestion`, single-select. The question names the PR URL and the head SHA's
   first 7 characters, and says they can also tick the box on GitHub. Options, in this order:
   - **Approve merge**: the tradeoffs are acceptable.
   - **Request changes**: you'll say what to change.
   - **Hold**: leave it open, decide later.
5. **Stop the reminder**, whatever the answer:

   ```bash
   py -3 ~/.claude/scripts/signoff-notify.py --stop "<READOUT_URL>"
   ```

## Step 6 — Record the answer

- **Approve merge:** tick the box in the readout. Read the comment's body by its id (from
  READOUT_URL's `#issuecomment-<id>`), replace `- [ ] **Approve merge**` with `- [x] **Approve merge**`,
  and write it back. Do the replacement with the Write and Read tools on a scratch file, not a
  shell one-liner:

  ```bash
  gh api repos/<owner>/<repo>/issues/comments/<id> --jq .body > C:/Users/brown/.claude/scratch/readout_<id>.md
  # Edit the file: tick the Approve merge box only.
  gh api -X PATCH repos/<owner>/<repo>/issues/comments/<id> -F body=@C:/Users/brown/.claude/scratch/readout_<id>.md --jq .html_url
  ```

  Re-read the comment and confirm the box is ticked. If the PR carries `signoff-pending` (an
  after-the-fact sign-off), also run `gh pr edit "<PR_URL>" --remove-label signoff-pending`.
- **Request changes:** post the user's words as a reply. If the PR is open, make the changes, re-run
  `/review`, then this skill for the new head commit. If it already merged, file a follow-up issue
  with their words and link it from the reply; revert only if the user says so.
- **Hold:** record nothing. Tell the user the PR stays open, the merge gate will block it, and they
  can approve later by ticking the box on GitHub.

If the user ticked the box on GitHub while the dialog was open, their dialog answer still applies;
re-read the comment before writing so you don't untick or double-tick it.

## Step 7 — Unattended: merge, then flag

The user chose this for sessions with no one to answer (dev-env#1459).

1. Make sure the label exists, then add it:

   ```bash
   gh label create signoff-pending --repo <owner/repo> --color FBCA04 --description "Merged without the user's design sign-off; tick Approve merge in the readout" 2>&1 | grep -v "already exists" || true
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

After the fact, the user approves by ticking the readout's box on GitHub; the next `/signoff` run on
the PR (or the queue in dev-env#1462) sees the tick and removes the label. To find PRs still waiting:
`gh search prs --owner brownm09 --label signoff-pending --state merged` (and `--owner merickvaughn`).
