---
name: prune-closed-tile-shards
description: Every week, check every engineering-journal tile shard against its own GitHub issue and delete the shards whose issue is confirmed closed, through a throwaway journal worktree and a merged PR (dev-env#973).
schedule: "0 22 * * 0"
# 22:00 LOCAL time on Sundays (the scheduler evaluates cron in local time). Outside the 04:00-07:00
# block (prune-stale-worktrees, reconcile-project-board, dev-env#698/#703) and after the daily
# 21:00 retro-chain-backstop, so the two never read the tile store at the same moment.
---

**When a push can't be delivered ([dev-env#1308](https://github.com/brownm09/dev-env/issues/1308)):** a scheduled run usually has no Remote Control connection, so this applies to every push notification in this run, including one sent just before stopping. Right after each push, use the Write tool to create a new file named `C:/Users/brown/.claude/scratch/routine-finding-prune-closed-tile-shards-<HHMMSS>.txt`. Put the tool's result text on its first line, leaving that line empty if the tool failed or wasn't available, and the push text after it. Then run:

```bash
py -3 ~/.claude/scripts/routine-findings.py save --routine prune-closed-tile-shards --file C:/Users/brown/.claude/scratch/routine-finding-prune-closed-tile-shards-<HHMMSS>.txt
```

It saves nothing if the push was handed off. Otherwise the next interactive session shows the finding once. If the command fails for any reason, including a missing script, put its error and the push text in the run's final output.

Delete the tile shards whose paired issue is closed. Run **fully autonomously**: never call
`AskUserQuestion`, never wait for input, never prompt for approval.

> **Autonomous-run guard (do not strip when regenerating the live copy).** This is an unattended
> scheduled run with no human present. Your **first output must be a tool call** (begin with Step 1).
> The live copy carries the same imperative at the top and bottom of its prompt; see the
> **Restorable live-copy imperative** at the bottom of this file and
> [`retro-chain-backstop`](../retro-chain-backstop/SKILL.md), which explains why.

**Why:** the session-start hook `reconcile-pending-tiles.py` prunes closed tiles, but its batched
read reaches only each repo's newest ~200 issue/PR numbers, so a shard for an older issue that
closed stays forever: 68 of 673 on 2026-12-10. `prune-closed-tile-shards.py` asks each shard's own
issue endpoint, so no window applies. Age never removes a shard; a confirmed-closed issue is the
only signal (the user's decision on [dev-env#973](https://github.com/brownm09/dev-env/issues/973),
[ADR-118](../../../docs/adr/118-tile-persistence-shards.md) Amendment 8).

**Never touch the shared engineering-journal checkout** ([ADR-082 addendum](../../../docs/adr/082-journal-compose-worktree-isolation.md)):
other sessions commit to it. Everything below runs in a detached worktree of `origin/main`, and the
deletions reach `main` through a PR. A shard deleted on `main` stays deleted when a draft branch is
composed later, since the compose replay only applies the draft's own changes.

## Step 1 — A throwaway worktree of origin/main

```bash
set -e
EJ="C:/Users/brown/Git/engineering-journal"
RUN_DATE=$(date +%Y-%m-%d)
WT="$EJ/.claude/worktrees/tile-prune-${RUN_DATE}"
git -C "$EJ" worktree prune
for OLD in "$EJ"/.claude/worktrees/tile-prune-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]; do
  [ -d "$OLD" ] || continue
  if git -C "$EJ" worktree list --porcelain | grep -qxF "worktree $OLD"; then
    git -C "$EJ" worktree remove --force "$OLD" || echo "left $OLD in place (locked or in use)"
  else
    rm -rf "$OLD"
  fi
done
git -C "$EJ" fetch origin main
git -C "$EJ" worktree add --detach "$WT" refs/remotes/origin/main
[ -d "$WT/sessions" ]
```

If this exits non-zero, push-notify `prune-closed-tile-shards: could not create the worktree at
${WT}`, run Step 4, and stop.

## Step 2 — Sweep

About 0.6 seconds per shard (7 minutes for 673), so give the call a 20-minute timeout:

```bash
EJ="C:/Users/brown/Git/engineering-journal"
RUN_DATE=$(date +%Y-%m-%d)
WT="$EJ/.claude/worktrees/tile-prune-${RUN_DATE}"
py -3 ~/.claude/scripts/prune-closed-tile-shards.py --journal "$WT" --apply \
  > "C:/Users/brown/.claude/scratch/tile-prune-${RUN_DATE}.txt"
tail -1 "C:/Users/brown/.claude/scratch/tile-prune-${RUN_DATE}.txt"
```

The last line is `SUMMARY pruned=N open=N unverified=N total=N applied=yes`. A non-zero exit, or no
`SUMMARY` line, is a failure: push-notify it with the output's last lines, run Step 4, and stop.
With `pruned=0`, skip to Step 4.

## Step 3 — Commit, PR, merge

```bash
set -e
EJ="C:/Users/brown/Git/engineering-journal"
RUN_DATE=$(date +%Y-%m-%d)
WT="$EJ/.claude/worktrees/tile-prune-${RUN_DATE}"
BRANCH="tile-prune/${RUN_DATE}"
git -C "$WT" add -A -- sessions
git -C "$WT" diff --cached --quiet && { echo "nothing staged"; exit 0; }
git -C "$WT" diff --cached --name-status -- sessions | grep -v '^D' && { echo "a non-deletion was staged"; exit 1; }
N=$(git -C "$WT" diff --cached --name-only -- sessions | wc -l)
git -C "$WT" commit -m "journal: prune ${N} tile shard(s) whose issue is closed (${RUN_DATE})"
git -C "$WT" push origin "HEAD:refs/heads/${BRANCH}"
gh pr create --repo brownm09/engineering-journal --base main --head "$BRANCH" \
  --title "Prune ${N} closed tile shard(s), ${RUN_DATE}" \
  --body "Weekly prune-closed-tile-shards run (dev-env#973). Each deleted shard's issue answered CLOSED from its own endpoint. Shards kept unverified are listed in the run's output." \
  || gh pr view "$BRANCH" --repo brownm09/engineering-journal --json url -q .url
gh pr merge "$BRANCH" --repo brownm09/engineering-journal --squash
gh api -X DELETE "repos/brownm09/engineering-journal/git/refs/heads/${BRANCH}"
```

The `grep -v '^D'` guard stops the run if anything but a deletion was staged: the script only
deletes, so anything else means the worktree is not what this routine made. If the merge fails, leave
the PR open and say so in the push.

## Step 4 — Remove the worktree, then report

Always run this, whatever happened above:

```bash
EJ="C:/Users/brown/Git/engineering-journal"
RUN_DATE=$(date +%Y-%m-%d)
WT="$EJ/.claude/worktrees/tile-prune-${RUN_DATE}"
git -C "$EJ" worktree remove --force "$WT" || { rm -rf "$WT"; git -C "$EJ" worktree prune; }
```

Push-notify one line: `prune-closed-tile-shards: pruned N, open N, unverified N of N` plus the PR
URL when there was one. When `unverified` is above 0, add the first five `UNVERIFIED` lines from
the output file: those shards need a look (a bad `url`, or a lookup that failed this week).

---

**Live copy.** The scheduled task's prompt reads this file at run time
(`C:/Users/brown/Git/dev-env/claude/routines/prune-closed-tile-shards/SKILL.md`) and follows it when
present, falling back to an embedded copy only when it can't be read (dev-env#344).

**Restorable live-copy imperative.** Paste the **top** block as the live prompt's first line and the
**bottom** block as its last, verbatim.

_Top — first line of the live prompt:_

```text
EXECUTE NOW -- DO NOT GREET. This is an autonomous scheduled run; no human is present. Do NOT reply with a greeting, a question, or any variant of "how can I help" / "what would you like to work on" -- a concrete task is defined below and your FIRST output MUST be a tool call (begin with the first step below). If you catch yourself about to acknowledge, greet, or ask what to do, stop and begin executing the first step instead.
```

_Bottom — last line of the live prompt:_

```text
REMINDER: Begin immediately. Your first action is a tool call for the first step below — not a text reply. Do not greet or ask what to work on.
```
