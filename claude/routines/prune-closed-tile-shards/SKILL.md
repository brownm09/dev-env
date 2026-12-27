---
name: prune-closed-tile-shards
description: Every week, check every engineering-journal tile shard against its own GitHub issue and delete the shards whose issue is confirmed closed, through a throwaway journal worktree and a merged PR (dev-env#973).
schedule: "0 22 * * 0"
# 22:00 LOCAL time on Sundays (the scheduler evaluates cron in local time). Outside the 04:00-07:00
# block (prune-stale-worktrees, reconcile-project-board, dev-env#698/#703) and after the daily
# 21:00 retro-chain-backstop, so the two never read the tile store at the same moment.
---

**Load the push tool first ([dev-env#1809](https://github.com/brownm09/dev-env/issues/1809)):** in a scheduled run PushNotification is a deferred tool, so before this run's first push, load it with ToolSearch (query `select:PushNotification`). If it doesn't load, that push has failed: follow the next paragraph with an empty first line.

**When a push can't be delivered ([dev-env#1308](https://github.com/brownm09/dev-env/issues/1308)):** a scheduled run usually has no Remote Control connection, so this applies to every push notification in this run, including one sent just before stopping. Right after each push, use the Write tool to create a new file named `~/.claude/scratch/routine-finding-prune-closed-tile-shards-<HHMMSS>.txt`. Put the tool's result text on its first line, leaving that line empty if the tool failed or wasn't available, and the push text after it. Then run:

```bash
py -3 ~/.claude/scripts/routine-findings.py save --routine prune-closed-tile-shards --file ~/.claude/scratch/routine-finding-prune-closed-tile-shards-<HHMMSS>.txt
```

It saves nothing if the push was handed off. Otherwise the next interactive session shows the finding once. If the command fails for any reason, including a missing script, put its error and the push text in the run's final output.

Delete the tile shards whose paired issue is closed. Run **fully autonomously**: never call
`AskUserQuestion`, never wait for input, never prompt for approval.

> **Autonomous-run guard (do not strip when regenerating the live copy).** This is an unattended
> scheduled run with no human present. Your **first output must be a tool call** (begin with Step 1).
> The live copy carries the same imperative at the top and bottom of its prompt; see the
> **Restorable live-copy imperative** at the bottom of this file and
> [`retro-chain-backstop`](../retro-chain-backstop/SKILL.md), which explains why.

**Routine host check: run this before any step below ([dev-env#1110](https://github.com/brownm09/dev-env/issues/1110), [ADR-178](../../../docs/adr/178-two-machine-operation.md)).** This routine changes state other machines share, so it runs only on the routine host:

```bash
py -3 ~/.claude/scripts/routine-host-check.py
```

If it exits non-zero, stop: make its message this run's result (Python's "can't open file" means dev-env isn't synced on this machine; say that) and do nothing else. Never write `machine.json` yourself: choosing the host is the user's step. On exit 0, continue.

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

**One run at a time, on one machine.** Step 1 takes a lock directory in scratch; a second run
that finds it (a manual "run now" overlapping the scheduled one) stops at once without touching
anything. Each run has its own id, worktree and branch, so a re-run on the same day never collides
with an earlier one.

## Step 1 — Lock, close stale PRs, and a throwaway worktree of origin/main

```bash
set -e
EJ="$HOME/Git/engineering-journal"
LOCK="$HOME/.claude/scratch/tile-prune.lock"
if ! mkdir "$LOCK"; then
  # A lock older than 3 hours is a crashed run's: take it over.
  if [ -n "$(find "$LOCK" -maxdepth 0 -mmin -180)" ]; then echo "LOCKED by another run"; exit 3; fi
  rm -rf "$LOCK"
  mkdir "$LOCK" || { echo "LOCKED by another run"; exit 3; }
fi
RUN_ID=$(date +%Y-%m-%d-%H%M%S)
echo "RUN_ID=$RUN_ID"
WT="$EJ/.claude/worktrees/tile-prune-${RUN_ID}"
# This run holds the lock, so any other tile-prune worktree is a crashed run's leftover.
git -C "$EJ" worktree prune
for OLD in "$EJ"/.claude/worktrees/tile-prune-*; do
  [ -d "$OLD" ] || continue
  if git -C "$EJ" worktree list --porcelain | grep -qxF "worktree $OLD"; then
    git -C "$EJ" worktree remove --force "$OLD" || echo "left $OLD in place (locked or in use)"
  else
    rm -rf "$OLD"
  fi
done
# A PR an earlier run couldn't merge is superseded: this run recomputes the deletions from main.
STALE="$HOME/.claude/scratch/tile-prune-stale-${RUN_ID}.txt"
gh pr list --repo brownm09/engineering-journal --state open --json number,headRefName \
  --jq '.[] | select(.headRefName | startswith("tile-prune/")) | .number' > "$STALE"
while read -r OLD_PR; do
  if gh pr close "$OLD_PR" --repo brownm09/engineering-journal --delete-branch \
       --comment "Superseded by prune-closed-tile-shards run ${RUN_ID}."; then
    echo "CLOSED_STALE_PR=$OLD_PR"
  else
    echo "STALE_PR_CLOSE_FAILED=$OLD_PR"
  fi
done < "$STALE"
git -C "$EJ" fetch origin main
git -C "$EJ" worktree add --detach "$WT" refs/remotes/origin/main
[ -d "$WT/sessions" ]
```

Note the `RUN_ID=` value it prints: every later block starts with `RUN_ID=<that value>`, written
literally, never recomputed (a run can cross midnight). If it printed `LOCKED by another run`,
push-notify `prune-closed-tile-shards: another run holds the lock, skipped` and stop **without**
Step 4, which would release the other run's lock. Any other non-zero exit: push-notify
`prune-closed-tile-shards: could not create the worktree`, run Step 4, and stop.

## Step 2 — Sweep

The script looks shards up eight at a time: 93 seconds for 672 shards on 2026-12-10. Run this call in
the foreground with the Bash tool's longest timeout (`timeout: 600000`, 10 minutes):

```bash
RUN_ID=YYYY-MM-DD-HHMMSS
WT="$HOME/Git/engineering-journal/.claude/worktrees/tile-prune-${RUN_ID}"
OUT="$HOME/.claude/scratch/tile-prune-${RUN_ID}.txt"
py -3 ~/.claude/scripts/prune-closed-tile-shards.py --journal "$WT" --apply > "$OUT" 2>&1
RC=$?
tail -2 "$OUT"
exit $RC
```

Its last two lines are `REASONS ...` and `SUMMARY pruned=N open=N unverified=N total=N applied=yes
aborted=no`. Exit 3 means the first lookups all failed (GitHub or auth down) and nothing was
deleted. Any non-zero exit, or no `SUMMARY` line, is a failure: push-notify it with the output's
last lines, run Step 4, and stop. With `pruned=0`, skip to Step 4.

## Step 3 — Commit, push and open the PR

```bash
set -e
RUN_ID=YYYY-MM-DD-HHMMSS
WT="$HOME/Git/engineering-journal/.claude/worktrees/tile-prune-${RUN_ID}"
BRANCH="tile-prune/${RUN_ID}"
git -C "$WT" add -A -- sessions
git -C "$WT" diff --cached --quiet && { echo "nothing staged"; exit 0; }
git -C "$WT" diff --cached --name-status -- sessions | grep -v '^D' && { echo "a non-deletion was staged"; exit 1; }
N=$(git -C "$WT" diff --cached --name-only -- sessions | wc -l)
git -C "$WT" commit -m "journal: prune ${N} tile shard(s) whose issue is closed (${RUN_ID})"
git -C "$WT" push origin "HEAD:refs/heads/${BRANCH}"
gh pr create --repo brownm09/engineering-journal --base main --head "$BRANCH" \
  --title "Prune ${N} closed tile shard(s), ${RUN_ID}" \
  --body "Weekly prune-closed-tile-shards run (dev-env#973). Each deleted shard's issue answered CLOSED from its own endpoint. Shards kept unverified are listed in the run's output."
```

The `grep -v '^D'` guard stops the run if anything but a deletion was staged: the script only
deletes, so anything else means the worktree is not what this routine made. Note the PR number at
the end of the URL `gh pr create` prints. `nothing staged` means skip to Step 4. Any non-zero exit:
push-notify it (with the branch name, if the push already happened and the PR create failed), run
Step 4, and stop.

## Step 3b — Merge

A separate call, with the PR number and run id written literally: the merge gate
(`pre-merge-findings-gate.py`) refuses a `gh pr merge` whose target is a shell variable.

```bash
gh pr merge 1234 --repo brownm09/engineering-journal --squash &&
  gh api -X DELETE "repos/brownm09/engineering-journal/git/refs/heads/tile-prune/YYYY-MM-DD-HHMMSS"
```

If a hook or GitHub refuses the merge, leave the PR open and say so in the push: the next run
closes it and recomputes the deletions from `main`.

## Step 4 — Remove the worktree and the lock, then report

Always run this, whatever happened above, except after `LOCKED by another run`:

```bash
RUN_ID=YYYY-MM-DD-HHMMSS
EJ="$HOME/Git/engineering-journal"
WT="$EJ/.claude/worktrees/tile-prune-${RUN_ID}"
git -C "$EJ" worktree remove --force "$WT" || { rm -rf "$WT"; git -C "$EJ" worktree prune; }
rm -rf "$HOME/.claude/scratch/tile-prune.lock"
```

Push-notify one line: `prune-closed-tile-shards: pruned N, open N, unverified N of N` plus the PR
URL when there was one, any `CLOSED_STALE_PR` or `STALE_PR_CLOSE_FAILED` numbers from Step 1, and, when `unverified` is above
0, the `REASONS` line (counts per reason, so a long-standing failure can't hide a new one). The
`UNVERIFIED` lines themselves are in `~/.claude/scratch/tile-prune-<RUN_ID>.txt`.

---

**Live copy.** The scheduled task's prompt reads this file at run time
(`~/Git/dev-env/claude/routines/prune-closed-tile-shards/SKILL.md`) and follows it when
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
