---
name: biweekly-retro
description: Every other Sunday, synthesize a retrospective from the trailing 4 weeks of engineering-journal entries across all projects (global readout + per-repo sections + tracked ratio) — and emit a committed report plus deduped action-item issues routed to the correct repo for each finding.
schedule: "0 9 * * 0"
# Sunday 09:00 LOCAL time (the scheduled-tasks scheduler evaluates cron in local time, not UTC).
# Weekly trigger; the ISO-week parity gate in Step 0.5 makes the effective cadence biweekly
# (runs only on EVEN ISO week numbers → every other Sunday).
---

**Load the push tool first ([dev-env#1809](https://github.com/brownm09/dev-env/issues/1809)):** in a scheduled run PushNotification is a deferred tool, so before this run's first push, load it with ToolSearch (query `select:PushNotification`). If it doesn't load, that push has failed: follow the next paragraph with an empty first line.

**When a push can't be delivered ([dev-env#1308](https://github.com/brownm09/dev-env/issues/1308)):** a scheduled run usually has no Remote Control connection, so this applies to every push notification in this run, including one sent just before stopping. Right after each push, use the Write tool to create a new file named `~/.claude/scratch/routine-finding-biweekly-retro-<HHMMSS>.txt`. Put the tool's result text on its first line, leaving that line empty if the tool failed or wasn't available, and the push text after it. Then run:

```bash
py -3 ~/.claude/scripts/routine-findings.py save --routine biweekly-retro --file ~/.claude/scratch/routine-finding-biweekly-retro-<HHMMSS>.txt
```

It saves nothing if the push was handed off. Otherwise the next interactive session shows the finding once. If the command fails for any reason, including a missing script, put its error and the push text in the run's final output.

Synthesize a biweekly engineering retrospective from the engineering-journal. Run **fully
autonomously** — never call `AskUserQuestion`, never wait for input, never prompt for approval.

> **Autonomous-run guard (do not strip when regenerating the live copy).** This is an unattended
> scheduled run with no human present. Do **not** open with a greeting, a question, or any "how can I
> help" / "what would you like to work on" reply — your **first output must be a tool call** (begin with
> the first step below). The live scheduled-task copy must carry this same imperative at the very top
> *and* bottom of its prompt, because the greeting-instead-of-execute failure it guards against happens
> *before* any canonical read-through step is reached. Rationale and incident history: the
> [`prune-stale-worktrees` reliability caveat](../prune-stale-worktrees/SKILL.md),
> [dev-env#698](https://github.com/brownm09/dev-env/issues/698), and
> [dev-env#703](https://github.com/brownm09/dev-env/issues/703) (which confirmed the frontmatter `model:`
> pin is **inert** — the scheduler ignores it — making this imperative the sole effective, model-agnostic
> mitigation). See the **Restorable live-copy imperative** at the bottom of this file.

**Routine host check: run this before any step below ([dev-env#1110](https://github.com/brownm09/dev-env/issues/1110), [ADR-178](../../../docs/adr/178-two-machine-operation.md)).** This routine changes state other machines share, so it runs only on the routine host:

```bash
py -3 ~/.claude/scripts/routine-host-check.py
```

If it exits non-zero, stop: make its message this run's result (Python's "can't open file" means dev-env isn't synced on this machine; say that) and do nothing else. Never write `machine.json` yourself: choosing the host is the user's step. On exit 0, continue.

**Objective:** Every other Sunday, read the trailing 4 weeks of composed daily journal entries
across all projects, synthesize a retrospective (what went well, where to push back, recommended
improvements, with a tracked process-to-product ratio), and produce durable artifacts: a committed
markdown report in the engineering-journal repo, and deduped action-item issues filed in the
**correct repo** for each finding (cross-cutting → dev-env). Report completion via push notification.

This automates the manual retrospective exercise; the cadence and 4-week window were chosen by the
user on 2026-06-09 (see dev-env#343).

---

## Step 0 — Fetch the engineering-journal repo (read-only)

```bash
git -C ~/Git/engineering-journal fetch --prune origin
```

If the fetch fails, push-notify `biweekly-retro: git fetch failed — check
~/Git/engineering-journal` and exit cleanly: do not commit, do not open a PR, do not
create an issue. `--prune` drops remote-tracking refs for deleted branches (it touches nothing
else), so Step 5.3 never continues a report branch whose PR already merged.

That path is the **shared canonical checkout**, where concurrent sessions commit journal stubs all
day, usually on `draft/YYYY-MM-DD`. This routine only fetches into it and registers one disposable
worktree (Step 1): it never rebases, resets or switches branches there, so it does not use the sync
skill other routines start with. See the
[ADR-082 addendum (2026-11-07)](../../../docs/adr/082-journal-compose-worktree-isolation.md) and
dev-env#657.

---

## Step 0.5 — Biweekly parity gate

```bash
RUN_DATE=$(date +%Y-%m-%d)
ISO_WEEK=$(date +%V)        # zero-padded ISO 8601 week number, Monday-based
WEEK_NUM=$((10#$ISO_WEEK))  # force base-10 (avoid octal interpretation of e.g. "08")
```

If `WEEK_NUM` is **odd**, this is an off week. Send a push notification —
`biweekly-retro: off week (ISO week ${WEEK_NUM}), skipping` — and **exit cleanly with status 0**.
Do nothing else.

If `WEEK_NUM` is **even**, proceed. (Even-week anchor → every-other-Sunday cadence. Known minor
caveat: at a year boundary an ISO 52→1 or 53→1 transition can put two same-parity weeks adjacent,
nudging one cycle by a week. This is acceptable for a retrospective.)

---

## Step 1 — Define the analysis window and create the disposable worktree

```bash
EJ="$HOME/Git/engineering-journal"
SCRATCH="$HOME/.claude/scratch"
RUN_DATE=YYYY-MM-DD
WT="$EJ/.claude/worktrees/retro-${RUN_DATE}"
WINDOW_START=$(date -d "${RUN_DATE} -28 days" +%Y-%m-%d)   # trailing 4 weeks, inclusive
mkdir -p "$SCRATCH"
# Remove what a crashed run left: only this routine names worktrees retro-<date>, and one holds
# nothing, since Step 5's draft lives in scratch and the rest comes from origin. A locked worktree
# is left alone, and rm -rf is only for a directory git no longer has registered.
git -C "$EJ" worktree prune
for OLD in "$EJ"/.claude/worktrees/retro-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]; do
  [ -d "$OLD" ] || continue
  if git -C "$EJ" worktree list --porcelain | grep -qxF "worktree $OLD"; then
    git -C "$EJ" worktree remove --force "$OLD" || echo "left $OLD in place (locked or in use)"
  else
    rm -rf "$OLD"
  fi
done
git -C "$EJ" worktree add --detach "$WT" refs/remotes/origin/main
[ -f "$WT/sessions/meta/README.md" ]
```

If that block exits non-zero, push-notify `biweekly-retro: could not create the worktree at ${WT}`,
remove the worktree if it was created (Step 5.5's command), and exit cleanly.

**One run at a time, on one machine.** Nothing locks this: a second run the same day (a manual
"run now" during the scheduled one) would remove the first one's worktree, and the same routine
registered on two machines would race on the `retro/<date>` push. Register it on one machine only.

`$WT` is detached at `origin/main`, the same isolation `/journal-compose` uses (ADR-082). **Read every
journal from `$WT`, never from `$EJ/sessions/`**: the shared checkout's files depend on whichever
branch another session left it on. Drive `$WT` with `git -C` and absolute paths and never `cd` into
it, so it can be removed. Shell state does not persist between Bash calls, so restate `EJ`, `WT` and
`RUN_DATE` at the top of any later block that uses them.

**Any exit after this step removes the worktree first** (Step 5.5 has the command).

The window is `[WINDOW_START, RUN_DATE]`. Composed journals are named `YYYY-MM-DD-<slug>.md` where
the leading 10 characters are the calendar date — compare that prefix against the window.

---

## Step 2 — Discover the journals in scope

Enumerate every project directory under `${WT}/sessions/` (each subdirectory is a project, e.g.
`lifting-logbook`, `career-playbook`, `dev-env`, `meta`). For each project:

1. Read its `README.md` index first to orient (token efficiency — do not blind-glob large dirs).
2. Collect composed journal files whose leading `YYYY-MM-DD` falls within the window:

```bash
EJ="$HOME/Git/engineering-journal"
RUN_DATE=YYYY-MM-DD
WT="$EJ/.claude/worktrees/retro-${RUN_DATE}"
WINDOW_START=$(date -d "${RUN_DATE} -28 days" +%Y-%m-%d)
for proj in "$WT"/sessions/*/; do
  name=$(basename "$proj")
  for f in "$proj"/20??-??-??-*.md; do
    [ -e "$f" ] || continue
    d=$(basename "$f" | cut -c1-10)
    if [[ "$d" > "$WINDOW_START" || "$d" == "$WINDOW_START" ]] && [[ ! "$d" > "$RUN_DATE" ]]; then
      echo "$name|$f"
    fi
  done
done
```

Exclude `README.md`, `*.stub.md`, and `*.manifest.jsonl` (the glob above already excludes them).

Build a per-project list of in-window journal paths. If **no** journals fall in the window across
all projects, send a push notification — `biweekly-retro: no journal activity in the trailing 4
weeks (${WINDOW_START}..${RUN_DATE}) — nothing to analyze`, remove the worktree, and exit cleanly
with status 0.

---

## Step 3 — Analyze each project in parallel

For each project that has in-window journals, spawn **one background subagent** (`Agent` tool,
`subagent_type: Explore`, `run_in_background: true`) in a **single message with all spawns together**
(no synchronous preflight agent). Give each a self-contained prompt naming the exact journal file
paths for that project and asking for a structured digest:

- Major work streams / features / fixes (with dates and PR numbers).
- Recurring themes and repeated problems.
- Incidents / recoveries (red main, reverts, repeated root-cause fixes).
- Rough feature-vs-process/infrastructure/firefighting balance.
- Signals of process friction or self-inflicted complexity.

If a subagent fails or returns nothing for a project, **do not abort the whole run** — note the gap
and continue with a partial report.

---

## Step 3.5 — Report deferred criteria whose follow-up closed undone

`/review` can't see a follow-up that closes after the PR merged, so this run looks for them
([ADR-153](../../../docs/adr/153-acceptance-criteria-filing-and-verification.md), dev-env#1292):

The window starts at the previous retro's date rather than `WINDOW_START`, so each closure is read
once and a skipped run loses nothing. Set it in this same block, because shell state doesn't carry
over from earlier steps. It reads `origin/main`, which holds the previous retro because each run merges
its own report PR (Step 5.6, [dev-env#1708](https://github.com/brownm09/dev-env/issues/1708)). Only a
run whose merge failed leaves its retro off `main`, and its Step 7 notice says so: this run then starts
from the retro before it, and may list a closure that one already listed. The same applies to §3's
trend baseline in Step 4.

```bash
PREVIOUS_RETRO=$(git -C ~/Git/engineering-journal ls-tree --name-only origin/main sessions/meta/retro/ | sed 's#.*/##' | grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2}-retro\.md$' | sort | tail -1 | cut -c1-10)
CLOSED_SINCE=${PREVIOUS_RETRO:-$(date -d "28 days ago" +%Y-%m-%d)}
py -3 ~/.claude/scripts/deferred-followup-sweep.py --closed-since "$CLOSED_SINCE" \
  --repo brownm09/dev-env --repo brownm09/career-playbook --repo merickvaughn/lifting-logbook \
  --repo brownm09/switchyard --repo brownm09/win11-init-tools --repo brownm09/cover-letter-runtime \
  --repo brownm09/tech-leadership-reference
```

Add each reported line to the §2 action-item checklist of the deferring PR's repo, creating that
repo's §2 subsection if it was otherwise silent: "Read this follow-up. Reopen it if the work is still
wanted, or say on the issue why it was dropped." Put the summary line in §1, since "not judged" counts
closures nobody has checked. If it prints `WARNING: no deferral was found`, note in §1 that the sweep
checked nothing, and don't file that line as an action item. If the script exits non-zero, keep the
lines it printed, name the repos in its `TOOL ERROR` lines as a gap in §1, and continue, as with a
failed subagent above. Don't reopen or comment on anything from this routine.

---

## Step 4 — Synthesize the retrospective (v2 structure)

Merge the per-project digests into one retrospective with **three parts**, each point anchored to
concrete dates / PR numbers / ADRs. This is the canonical structure — match it exactly:

**§1 — Global readout (patterns across repos).** The cross-cutting story: patterns that recur in
*multiple* repos (not per-project). Name strengths to keep and systemic problems. End with a
**Global action items** checklist — these route to dev-env in Step 6.

**§2 — Per-repo sections.** One subsection per repo *with activity in the window* (skip silent
repos, unless Step 3.5 reported a line for one). Each: a 2–4 line recap (work streams, friction, incidents) **and its own action-item
checklist** — these route to that repo in Step 6.

**§3 — Process-to-product ratio (tracked metric).** Estimate the share of effort on
process/tooling/automation vs. user-facing product. State the method (PR counts, themes) so runs are
comparable, and **show the trend** vs. the previous retro (read the prior `*-retro.md` file's §3,
under `$WT/sessions/meta/retro/`, to get the last value). A high ratio is fine if deliberate; a
drifting one is the warning.

Tag each action item with the window(s) that surfaced it. Be specific and opinionated — the value is
in the meta-observations, not an exhaustive log.

---

## Step 5 — Write and PR the committed report

Write both files with the Write tool into the staging folder
`~/.claude/scratch/retro-${RUN_DATE}/` (`$STAGE` below), never into `$WT`, and Step
5.3 copies them across (a heredoc is blocked, [ADR-138](../../../docs/adr/138-shell-content-write-guard.md)).
The staging folder is kept for crash recovery, not because Write is refused: the draft outlives the
worktree, so a failed run recovers from it, and Step 1 can force-remove a crashed run's worktree
because that worktree holds nothing. (Write and Edit are refused only in another worktree of the
session's own repository, and `EnterWorktree` with `path` lifts that, as `/journal-compose` Step 0.6
does: [dev-env#1119](https://github.com/brownm09/dev-env/issues/1119).)

1. Clear any draft left by a failed run today, as its own Bash call (otherwise the Write tool refuses
   to overwrite a file this session has not read), then check whether the one-time README is missing:

```bash
rm -f ~/.claude/scratch/retro-YYYY-MM-DD/*.md
```

```bash
ls ~/Git/engineering-journal/.claude/worktrees/retro-YYYY-MM-DD/sessions/meta/retro/README.md   # absent -> write it to $STAGE with the Write tool, below
```

If that `ls` reports the file is missing, write `${STAGE}/README.md` with this content:

```markdown
# Biweekly Retrospectives

Auto-generated by the `biweekly-retro` routine (dev-env `claude/routines/biweekly-retro/`).
Each `YYYY-MM-DD-retro.md` reflects on the trailing 4 weeks of engineering-journal activity:
§1 global cross-repo readout (+ global action items) → §2 per-repo sections (each with action
items) → §3 process-to-product ratio tracked over time. The routine files action-item issues in
the **correct repo** for each finding (cross-cutting → dev-env).
```

2. Write the report to `${STAGE}/${RUN_DATE}-retro.md` in the **§1/§2/§3 structure from Step 4**
   (short title + the window it covers at the top).

3. Commit in the worktree and push a dedicated branch (this repo squash-merges; do **not** commit to
   `main` directly: step 6 merges the PR). `$WT` has its own index, so another session's staged
   files cannot be swept in, and stays detached, so no local branch is created:

```bash
set -e
EJ="$HOME/Git/engineering-journal"
RUN_DATE=YYYY-MM-DD
WT="$EJ/.claude/worktrees/retro-${RUN_DATE}"
STAGE="$HOME/.claude/scratch/retro-${RUN_DATE}"
BRANCH="retro/${RUN_DATE}"
# A same-day re-run continues the branch an earlier run pushed, so the push still fast-forwards.
if git -C "$EJ" show-ref --verify --quiet "refs/remotes/origin/$BRANCH"; then
  git -C "$WT" checkout --detach "refs/remotes/origin/$BRANCH"
fi
mkdir -p "$WT/sessions/meta/retro"
cp "$STAGE"/*.md "$WT/sessions/meta/retro/"
git -C "$WT" add sessions/meta/retro
git -C "$WT" diff --cached --quiet || git -C "$WT" commit -m "[docs] Biweekly retro ${RUN_DATE} (trailing 4 weeks)"
git -C "$WT" push origin "HEAD:refs/heads/$BRANCH"
```

4. Open the PR and capture the URL it prints. On a same-day re-run the PR already exists and the push
   above has updated it, so the block prints that PR's URL instead; only a non-zero exit is a failure.

```bash
RUN_DATE=YYYY-MM-DD
WINDOW_START=$(date -d "${RUN_DATE} -28 days" +%Y-%m-%d)
gh pr create --repo brownm09/engineering-journal \
  --base main --head "retro/${RUN_DATE}" \
  --title "Biweekly retro ${RUN_DATE}" \
  --body "Automated biweekly retrospective covering ${WINDOW_START}..${RUN_DATE}. Companion issue with the action checklist: <filled in Step 6>." \
  || gh pr view "retro/${RUN_DATE}" --repo brownm09/engineering-journal --json url -q .url
```

5. Remove the worktree, whether or not steps 3 and 4 succeeded:

```bash
EJ="$HOME/Git/engineering-journal"
RUN_DATE=YYYY-MM-DD
WT="$EJ/.claude/worktrees/retro-${RUN_DATE}"
git -C "$EJ" worktree remove --force "$WT" || { rm -rf "$WT"; git -C "$EJ" worktree prune; }
```

6. Merge the report PR, if steps 3 and 4 succeeded. Nobody else merges it: unmerged report PRs piled
   up for five months, and every retro meanwhile took Step 3.5's window and §3's trend from July
   ([dev-env#1708](https://github.com/brownm09/dev-env/issues/1708)). The user reviews through the
   filed issues and the retro email `email-digest.yml` sends on the branch push; this merge is the
   exception [ADR-031](../../../docs/adr/031-auto-merge-disabled.md)'s 2026-12-22 amendment allows.
   Write the URL step 4 printed in place of `<PR-URL>` in both blocks: the merge gate blocks a merge
   whose PR is a variable, and the branch name alone can match an earlier PR. The branch is deleted
   over REST, only once the PR reads `MERGED`, not with `--delete-branch`, the same split
   `/journal-compose` uses. A same-day re-run with nothing new prints the earlier run's PR, already
   merged: skip the merge block and run only the second, which removes the branch the re-run pushed.

```bash
gh pr merge <PR-URL> --repo brownm09/engineering-journal --squash
```

```bash
set -e
RUN_DATE=YYYY-MM-DD
[ "$(gh pr view <PR-URL> --repo brownm09/engineering-journal --json state -q .state)" = MERGED ]
gh api -X DELETE "repos/brownm09/engineering-journal/git/refs/heads/retro/${RUN_DATE}"
```

If any git/PR step fails, push-notify `biweekly-retro: report git/PR step failed — draft at
${STAGE}/${RUN_DATE}-retro.md` and continue to Step 6 if possible (the draft stays in `$STAGE` for
recovery). If only the merge or its check fails, leave the PR and its branch alone and push-notify
`biweekly-retro: report PR <url> left open — merge failed: <first error line>`; the next run then reads
the retro before this one (Step 3.5).

---

## Step 6 — File action-item issues in the correct repo (deduped)

File the action items **in the repo they belong to**, not all in one place. For each repo's §2
checklist, file one consolidated issue **in that repo**; the §1 global checklist goes to dev-env.

**Routing rule (where a finding's issue is filed):**
- **A per-repo §2 finding** → that repo's own tracker, when the repo has a GitHub remote with Issues
  enabled (lifting-logbook, career-playbook, dev-env, tech-leadership-reference, win11-init-tools,
  brownm09, job-search-agent, gas-lifting-logbook, switchyard, cover-letter-runtime all qualify).
- **§1 global / cross-cutting findings** → **dev-env**.
- **engineering-journal / meta** findings → **dev-env** (engineering-journal declares no issue
  tracker by convention).
- **research-notes** (and any repo with no GitHub remote) → **dev-env**.

**Dedup guard (mandatory — keeps the biweekly cadence from re-filing the same items).** Before
filing in a repo, read its existing open `retro-action` issues and skip any finding already covered:

```bash
# existing open retro-action issue bodies for repo $R (empty if none / label absent)
gh issue list --repo "brownm09/${R}" --label retro-action --state open \
  --json number,title,body --jq '.[] | "#\(.number) \(.title)\n\(.body)"' 2>/dev/null
```

Only file findings **not** already represented there. Also skip findings already tracked by a
non-retro issue when the digest names that issue number (link it instead of re-filing). If a repo
has zero genuinely-new findings this run, **file nothing** for it.

**For each repo with new findings**, write the issue body with the **Write tool** to
`~/.claude/scratch/biweekly-retro-issue-body-<repo>-YYYY-MM-DD.md` (the real repo name
and run date, written out: the Write tool expands no shell variables). Never author it in the shell
through a heredoc: finding text with a `$` or backtick would be expanded or mangled (global
`claude/CLAUDE.md` → *Authoring File Content*; dev-env#1551). The body:

```markdown
Findings from the YYYY-MM-DD biweekly retrospective (window <WINDOW_START>..YYYY-MM-DD).
Report: <engineering-journal report PR URL from Step 5>

## Action items
- [ ] <finding> — windows: <Wx> — <1-line why>
- [ ] ...

_Generated by the `biweekly-retro` routine._
```

Then ensure the label exists and file the consolidated issue from that file:

```bash
RUN_DATE=YYYY-MM-DD
BODY_FILE="$HOME/.claude/scratch/biweekly-retro-issue-body-${R}-${RUN_DATE}.md"
gh label create retro-action --repo "brownm09/${R}" --color 5319e7 \
  --description "Action item surfaced by a biweekly-retro run" 2>/dev/null || true
gh issue create --repo "brownm09/${R}" --label retro-action \
  --title "Biweekly retro ${RUN_DATE} — action items" \
  --body-file "$BODY_FILE"
```

The dev-env issue (global + meta + no-remote findings) follows the same shape with
`title "Biweekly retro ${RUN_DATE} — global / cross-cutting action items"`. Capture every issue URL.
Adding dev-env issues to the project board is left to the user (the routine runs without the
`project` gh scope).

---

## Step 6.5 — Chain refill (dev-env#967)

Read `~/.claude/skills/retro-chain-refill/SKILL.md` and execute its Behavior section end-to-end
with these parameters:

- `seeded_by` = `biweekly-retro ${RUN_DATE}`
- `repos` = (omit — use the standard six-repo table in that skill)

This step is both the seeding step this routine has never had (dev-env#967 item 0 — without it, a
repo whose current chain has already died gets no successor until the next `retro-chain-backstop`
daily run, up to 24h later) and inherently conditional (item 2 — a repo the skill's own script
classifies `ALIVE` is recorded and left alone, never double-seeded). The same shared classification
that makes `retro-chain-backstop` idempotent makes this insertion idempotent too, for free, because
both callers act on the identical `retro-chain-status.py` decision table rather than each re-deriving
their own liveness check — see [ADR-131](../../../docs/adr/131-retro-chain-idempotent-refill.md).
Running this immediately after Step 6 (rather than before it) is deliberate: Step 6 may itself just
have filed a fresh `retro-action` queue issue for a repo that previously had none, and the
chain-refill classification should see that issue if this run is what created it.

Fold this step's returned per-repo summary into Step 7's push notification below rather than sending
a second, separate notification.

---

## Step 7 — Report

Send a push notification summarizing the run:

```
biweekly-retro ${RUN_DATE} complete — <N> projects, <K> journals analyzed.
Process:product ≈ <ratio>. Top items: <2–3 headline improvements>.
Report PR: <url> (merged | left open: <reason>)   Issues filed: <repo#N, repo#N, ...>
Chain refill (dev-env#967): <A> alive, <R> refilled, <M> ambiguous — see Step 6.5 summary.
```

End the run's final message with the follow-up scan the Stop hook asks for after a merge, for
example: `Follow-ups considered: the action items → not tiled, because Step 6 filed them as issues.`

Clean up any scratch files this run created, except the `$STAGE` draft if Step 5 failed.

---

## Constraints

- **Engineering-journal repo:** `~/Git/engineering-journal`; sessions root `sessions/`,
  one subdirectory per project. **Shared checkout: fetch into it and register worktrees only.** Read
  and commit in `$WT` (ADR-082, dev-env#657, dev-env#346).
- **Window:** trailing 28 days, inclusive of `RUN_DATE`.
- **Cadence:** weekly Sunday trigger, even-ISO-week parity gate → biweekly.
- **Never** commit to `main`; open a PR and merge only that PR, in Step 5.6 (ADR-031's 2026-12-22
  amendment). **Never** `gh pr merge --auto` (ADR-031). **Never** call `AskUserQuestion`.
- **Scratch dir:** `~/.claude/scratch/` — all temp files; never `/tmp/`.
- **No `jq`** — use `node -e` if JSON parsing is needed.
- **Platform:** Windows 11, Git Bash syntax.
- This routine reads many journals and writes a reasoned synthesis — favor careful, opinionated
  analysis over breadth. The scheduler chooses the model; do the synthesis thoroughly regardless.
- **App-open caveat:** scheduled tasks run while the Claude app is open; if it was closed when the
  task was due, the run happens on next launch.

---

> **Dual-copy registration caveat.** This file is the **canonical, version-controlled** definition
> (`dev-env/claude/routines/biweekly-retro/`, surfaced at `~/.claude/routines/biweekly-retro/` via
> the directory junction). The scheduler reads a **separate** live copy at
> `~/.claude/scheduled-tasks/biweekly-retro/SKILL.md`, materialized by the `create_scheduled_task`
> MCP tool — the two do **not** auto-sync. Per the convention
> [ADR-003's amendment](../../../docs/adr/003-config-in-version-control.md) establishes (already
> applied to `weekly-memory-audit`/`prune-stale-worktrees`/`reclaim-worktree-disk`, and — as of the
> Step 6.5 addition above — needed here too, so that change actually takes effect live), the live
> copy reads this canonical file at run time and defers to it when present, falling back to an
> embedded copy only when it is missing or unreadable. In this routine's own step numbering, that
> canonical read-through runs immediately after Step 0's fetch and before Step 0.5's biweekly parity
> gate — **not** as a literal "Step 0.5" heading, since that number is already taken by the parity
> gate in this file; the live copy's self-reference is a run-time behavior of the live prompt, not a
> renumbered step in this canonical document. This routine carried **no** dual-copy caveat at all
> before this PR — the first time either convention (dual-copy documentation, or the self-referencing
> read-through) has been applied here; see the
> [2026-07-06 amendment](../../../docs/adr/003-config-in-version-control.md)'s note that a full
> sweep of `nightly-research`/`reconcile-project-board` for the same gap remained pending (still
> pending after this PR — out of scope here). See dev-env#344.

---

**Restorable live-copy imperative ([dev-env#703](https://github.com/brownm09/dev-env/issues/703) item 3, [dev-env#767](https://github.com/brownm09/dev-env/issues/767)).**
The execute-now / do-not-greet mitigation ([dev-env#698](https://github.com/brownm09/dev-env/issues/698))
is the **only** effective, model-agnostic guard against an autonomous scheduled run greeting instead of
executing — the frontmatter `model:` pin is confirmed **inert** (dev-env#703 item 2). It lives verbatim
only in the machine-local live copy (`~/.claude/scheduled-tasks/biweekly-retro/SKILL.md`, which is
**not** version-controlled), so the exact deployed strings are captured here — a machine rebuild, or a
live-copy regeneration from this canonical file, restores the hardened guard **deterministically**
rather than reconstructing it from memory. When (re)creating the live copy, paste the **top** block as
its first line (immediately after the YAML frontmatter) and the **bottom** block as its last line; keep
both verbatim, including the ASCII `--` in the top block and the em dash in the bottom block.

_Top — first line of the live prompt:_

```text
EXECUTE NOW -- DO NOT GREET. This is an autonomous scheduled run; no human is present. Do NOT reply with a greeting, a question, or any variant of "how can I help" / "what would you like to work on" -- a concrete task is defined below and your FIRST output MUST be a tool call (begin with the first step below). If you catch yourself about to acknowledge, greet, or ask what to do, stop and begin executing the first step instead.
```

_Bottom — last line of the live prompt:_

```text
REMINDER: Begin immediately. Your first action is a tool call for the first step below — not a text reply. Do not greet or ask what to work on.
```
