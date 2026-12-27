---
name: weekly-memory-audit
description: Every Monday, reconcile agent memory against the repos across all projects (read-only on memory) — auto-file deduped promote issues for never-ported durables in the correct repo, report stale/drift findings, and commit a reconciliation report to engineering-journal.
schedule: "0 9 * * 1"
# Monday 09:00 LOCAL time (the scheduled-tasks scheduler evaluates cron in local time, not UTC).
# Weekly, every week — NO parity gate (unlike biweekly-retro, which gates to even ISO weeks).
---

**Load the push tool first ([dev-env#1809](https://github.com/brownm09/dev-env/issues/1809)):** in a scheduled run PushNotification is a deferred tool, so before this run's first push, load it with ToolSearch (query `select:PushNotification`). If it doesn't load, that push has failed: follow the next paragraph with an empty first line.

**When a push can't be delivered ([dev-env#1308](https://github.com/brownm09/dev-env/issues/1308)):** a scheduled run usually has no Remote Control connection, so this applies to every push notification in this run, including one sent just before stopping. Right after each push, use the Write tool to create a new file named `~/.claude/scratch/routine-finding-weekly-memory-audit-<HHMMSS>.txt`. Put the tool's result text on its first line, leaving that line empty if the tool failed or wasn't available, and the push text after it. Then run:

```bash
py -3 ~/.claude/scripts/routine-findings.py save --routine weekly-memory-audit --file ~/.claude/scratch/routine-finding-weekly-memory-audit-<HHMMSS>.txt
```

It saves nothing if the push was handed off. Otherwise the next interactive session shows the finding once. If the command fails for any reason, including a missing script, put its error and the push text in the run's final output.

Reconcile agent memory against the version-controlled instructions across every project. Run
**fully autonomously** — never call `AskUserQuestion`, never wait for input, never prompt for
approval.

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

**Objective:** Every Monday, walk every project's memory store, classify each entry against the
repos, and act in a deliberately **safe** shape: **read-only on memory — never edit or delete a
memory file**. Auto-file a deduped *promote* issue for each never-ported durable (a durable rule
with no current instruction home and no open tracking issue), routed to the **correct repo**.
Report stale/drift findings without auto-actioning them (they need human judgment). Produce a
committed cross-project reconciliation report in the engineering-journal repo, and report
completion via push notification.

This is the audit-time, cross-project, **non-destructive** complement to the single-project,
interactive `/memory-audit` skill (which can delete, human-in-the-loop). It extends the
memory-immortalization family — write-time porting (ADR-038), the write-time advisory hook
(ADR-048) — with a recurring audit-time backstop. The weekly cadence and read-only-on-memory shape
were chosen by the user on 2026-06-30 (see dev-env#439, child of dev-env#363).

---

## Step 0 — Fetch the engineering-journal repo (read-only)

```bash
git -C ~/Git/engineering-journal fetch --prune origin
```

If the fetch fails, push-notify `weekly-memory-audit: git fetch failed — check
~/Git/engineering-journal` and exit cleanly: do not commit, do not open a PR, do not
create an issue. `--prune` drops remote-tracking refs for deleted branches (it touches nothing
else), so Step 5.3 never continues a report branch whose PR already merged.

That path is the **shared canonical checkout**, where concurrent sessions commit journal stubs all
day, usually on `draft/YYYY-MM-DD`. This routine reads no journal content, and only writes its report
through a disposable worktree (Step 5): it never rebases, resets or switches branches there, so it
does not use the sync skill other routines start with. See the
[ADR-082 addendum (2026-11-07)](../../../docs/adr/082-journal-compose-worktree-isolation.md) and
dev-env#657.

The other repos (lifting-logbook, career-playbook, dev-env, …) are **not** synced here — their
instruction homes are verified by reading `origin/main` directly (`git fetch` + `git show
origin/main:<path>` in Step 2), so no working-tree sync is needed for them. The memory stores under
`~/.claude/projects/.../memory/` are machine-local live state, not a repo — nothing to sync.

---

## Step 1 — Enumerate the memory stores in scope

```bash
RUN_DATE=$(date +%Y-%m-%d)
SCRATCH="$HOME/.claude/scratch"
PROJECTS="$HOME/.claude/projects"
mkdir -p "$SCRATCH"
DIRS="$SCRATCH/memaudit_dirs_${RUN_DATE}.txt"
: > "$DIRS"

for memdir in "$PROJECTS"/*/memory/; do
  [ -d "$memdir" ] || continue
  projdir=$(basename "$(dirname "$memdir")")
  # EXCLUDE Claude-managed worktree project dirs — they hold subagent JSON, not durable memory.
  case "$projdir" in *--claude-worktrees-*) continue ;; esac
  # Require at least one memory entry (any .md, including MEMORY.md).
  shopt -s nullglob; mds=("$memdir"*.md); shopt -u nullglob
  [ ${#mds[@]} -gt 0 ] || continue
  echo "${projdir}|${memdir}" >> "$DIRS"
done
```

If `$DIRS` is empty, send a push notification — `weekly-memory-audit: no memory stores found —
nothing to audit` — and exit cleanly with status 0.

**Decode each project dir to its repo + GitHub slug** (used for instruction-home verification and
issue routing). The project dir encodes the working-tree path with separators replaced by `-`. Apply
this decode **once per entry when reading `$DIRS` in Step 2** — it is per-entry pseudocode, not a
sequential post-loop script:

```bash
# projdir e.g. "C--Users-brown-Git-lifting-logbook"
home=$(cd ~ && { pwd -W 2>/dev/null || pwd; })   # "C:/Users/<you>" in Git Bash, "/home/<you>" on Linux
pre="$(printf '%s' "$home" | sed 's#[:/\\.]#-#g')-Git-"   # -> "C--Users-<you>-Git-"
base="${projdir#"$pre"}"                  # -> "lifting-logbook"
wt="$HOME/Git/${base}"                    # working tree (may not exist)
slug=""                                    # GitHub "owner/repo", empty if no remote
if [ -d "$wt" ]; then
  url=$(git -C "$wt" remote get-url origin 2>/dev/null || true)
  if [ -n "$url" ]; then
    slug=$(printf '%s' "$url" | sed -E 's#\.git$##; s#^git@[^:]+:##; s#^https?://[^/]+/##')
  fi
fi
```

Resolve the slug from the **actual git remote**, not the dir name — e.g. the `job-search` working
tree may push to `brownm09/job-search-agent`. A project with no working tree or no remote routes its
findings to **dev-env** (see Step 3).

---

## Step 2 — Classify each project's memory in parallel (read-only)

For each project line in `$DIRS`, spawn **one background subagent** (`Agent` tool,
`subagent_type: Explore`, `run_in_background: true`) in a **single message with all spawns together**
(no synchronous preflight agent). `Explore` cannot Edit/Write, which structurally enforces the
read-only-on-memory guarantee. Give each a self-contained prompt naming that project's exact
`memory/` path and its decoded repo worktree + GitHub slug, and asking it to apply the read-only
classification subset of the `/memory-audit` skill.

For every `*.md` file in the memory dir **except `MEMORY.md`**, the subagent must:

1. Parse the frontmatter: `name`, `description`, and the entry type (accept either a top-level
   `type:` or a nested `metadata.type:` — both spellings exist). Read the body.
2. Detect an **immortalization link** in the body using the same patterns as
   `memory-write-advisory.py`: a GitHub ref `#\d+`, an `ADR-\d+` (case-insensitive), or the
   substrings `CLAUDE.md` or `Documented in repo`.
3. When the body **claims** an instruction home (a `CLAUDE.md`/docs path or "Documented in repo:
   <path>"), verify it on the **current remote**, not the local worktree:
   `git -C <repo-worktree> fetch origin --quiet` then
   `MSYS_NO_PATHCONV=1 git -C <repo-worktree> show origin/main:<claimed-path>` — the claim is real
   only if the path resolves on `origin/main`. (The worktree can be a commit behind; verifying
   against `origin/main` avoids false "gap" flags.) Classify by exit status **and stderr text**
   (ADR-120 Amendment 1): exit 0 → verified; `fatal: path '<claimed-path>' does not exist in
   'origin/main'`, quoting exactly the path asked for → not present; **any other non-zero**
   (`invalid object name`, or that message quoting a different, mangled path) → a **tool error**:
   record instruction-home as "unverified (tool error: <stderr line>)" and assign `unverified`,
   never `drift` or `promote`. `git show` exits 128 for both an absent path and an unresolved
   ref, so only the stderr text separates them. Never pair it with `2>/dev/null`.
4. Assign exactly one **disposition**:
   - **remain** — durable (`user`/`feedback`/`project` encoding a cross-session rule) **and** a
     verified, current instruction home exists. Keep as a recall cache.
   - **promote** — durable, **no** immortalization link, **and** no verified instruction home: a
     *never-ported durable*. This is the forbidden state ADR-038 targets. (If the entry has a link
     to an **open** tracking issue but no instruction home yet, it is **tracked-pending** —
     report-only, do **not** promote; the existing issue is its dedup.)
   - **stale** — the body cites merged/closed/shipped work as still-pending, or is contradicted by
     current code. Report-only.
   - **drift** — the body names a file/function/flag that has moved or no longer exists.
     Report-only.
   - **unverified** — the instruction-home check in item 3 hit a tool error, so it is not known
     whether the claimed home exists. Report-only; the next run re-checks it.
   - **transient** — session-local / fast-changing (open-PR lists, in-flight state). Not durable;
     no action (ADR-048 exempts these).
   - Also flag **index-drift**: the entry is missing from `MEMORY.md`, or its `MEMORY.md` line
     disagrees with the file. Report-only.

The subagent returns a structured findings response with two top-level fields:
- **`scanned`** (bool, required): `true` if the subagent successfully read and classified the memory
  files; `false` if it could not (permission error, empty-dir race, unexpected crash). A missing or
  null `scanned` field is treated as `false`. This field distinguishes a "subagent failure" from a
  legitimate "0 findings" result.
- **`reason`** (string, optional): when `scanned` is `false`, a one-line explanation of the failure
  (e.g., "permission error reading memory dir", "memory dir was empty during scan"). Omit when
  `scanned: true`. The orchestrator falls back to "subagent returned no data" when this field is
  absent and the subagent returned nothing at all.
- **`findings`** (list): one record per memory file with: file name, type, durable? (yes/no),
  instruction-home (path + verified yes/no, or "none"), disposition, a one-line rationale, and
  **for `promote` records additionally**: the rule text (verbatim or tight paraphrase), the suggested
  instruction home (which `CLAUDE.md`/doc it belongs in), and the entry's `name` slug. Must be an
  empty list when `scanned: false`.

If a subagent returns `scanned: false`, or returns nothing at all, **do not abort the whole run** —
record the project name and the `reason` field value (or "subagent returned no data" if the
subagent returned nothing) in a running not-scanned list for Step 5, and continue with a partial
report.

---

## Step 3 — Aggregate and route the promote findings

Collect every subagent's findings. Responses where `scanned` is `false` (or where nothing was
returned) are already tracked in the not-scanned list — exclude them from promote routing. For each
**promote** finding from a successfully-scanned project, determine the target repo:

- **Project-specific durable** (a rule that governs only that project) → that project's own repo
  (its resolved GitHub `slug`), when it has a remote with Issues enabled.
- **Global / cross-cutting durable** (a workflow rule that applies across projects) → **dev-env**
  (`brownm09/dev-env`).
- A project with **no working tree / no remote**, and the **engineering-journal** project
  (no issue tracker by convention) → **dev-env**.

Build a project-qualified dedup slug for each promote finding: `memory-slug = <projdir>/<name>`
(qualified by project dir so two projects' identically-named entries — and global rules from
different projects, which all land in dev-env — never collide).

---

## Step 4 — File the deduped promote issues (one per never-ported durable)

File **one issue per never-ported durable** — not one consolidated issue per repo. Per-rule issues
match ADR-048's immortalization model (each durable gets its own issue that drives it into the
instructions).

**Dedup guard (mandatory — keeps the weekly cadence from re-filing the same gap).** For each target
repo `R`, read its existing open `memory-audit` issues once, then skip any finding whose slug already
appears (no `jq` — parse with `node -e`):

```bash
# R, PROJ, NAME, RULE_TEXT, SUGGESTED_HOME, MEMORY_FILE are model-filled placeholders —
# the agent substitutes values from its Step 2/3 findings context (not shell assignments).
# R is the FULL owner/repo slug (e.g., "merickvaughn/lifting-logbook") from Step 3 routing.
ISSUES="$SCRATCH/memaudit_issues_${R//\//_}.json"
gh issue list --repo "${R}" --label memory-audit --state open --limit 500 \
  --json number,title,body > "$ISSUES" 2>/dev/null
if [ $? -ne 0 ]; then
  echo "WARN: gh issue list failed for ${R} — skipping filing this run to avoid duplicates" >&2
  continue
fi
if ! node -e "JSON.parse(require('fs').readFileSync(process.argv[1],'utf8'))" "$ISSUES" 2>/dev/null; then
  echo "WARN: gh issue list returned non-JSON for ${R} — skipping filing this run to avoid duplicates" >&2
  continue
fi

# returns DUP or NEW for a given slug
node -e '
  const fs=require("fs");
  const issues=JSON.parse(fs.readFileSync(process.argv[1],"utf8"));
  const slug=process.argv[2];
  const hit=issues.some(i=>((i.title||"")+"\n"+(i.body||"")).includes(slug));
  console.log(hit?"DUP":"NEW");
' "$ISSUES" "$slug"
```

For each remaining (NEW) finding, ensure the label exists then file the issue:

Ensure the label exists, and pick a unique body-file path (Bash, so `$$` still supplies the
uniqueness):

```bash
gh label create memory-audit --repo "${R}" --color 5319e7 \
  --description "Never-ported durable surfaced by the weekly-memory-audit routine" 2>/dev/null || true
echo "$SCRATCH/memaudit_body_$$.md"
```

Then **write that file with the Write tool** — never a heredoc or a chain of `printf … >>` appends
(`claude/CLAUDE.md` → Authoring File Content, [ADR-138](../../../docs/adr/138-shell-content-write-guard.md);
`pre-tool-use-shell-content-write-guard.py` blocks the shell form). The body carries a verbatim rule
quotation and backticked paths, which is exactly the content shell quoting mangles. Substitute the
values you already hold — `$MEMORY_FILE`, `$RULE_TEXT`, `$SUGGESTED_HOME`, `$PROJ`, `$NAME` — as you
write it:

```markdown
A durable rule in agent memory has no current instruction home and no open tracking issue. The
weekly-memory-audit routine surfaced it for promotion into the version-controlled instructions
(per ADR-038 / ADR-048): memory is a private cache, not the source of truth.

**Memory file:** `<MEMORY_FILE>`
**Rule (from memory):**
> <RULE_TEXT>

**Suggested instruction home:** <SUGGESTED_HOME>

**To resolve:** port the rule into the suggested instruction file, link this issue from both the
memory body and its `MEMORY.md` pointer (ADR-048), then close.

memory-slug: <PROJ>/<NAME>

_Filed automatically by the `weekly-memory-audit` routine (dev-env
`claude/routines/weekly-memory-audit/`). Parents: dev-env#363, dev-env#439._
```

Then file the issue and clean up:

```bash
gh issue create --repo "${R}" --label memory-audit \
  --title "[memory-audit] Promote durable: ${NAME} (${PROJ})" \
  --body-file "<the path from above>"
rm -f "<the path from above>"
```

Capture every filed issue URL, and keep a running count of **filed** vs **deduped** (skipped) per
repo. If a repo has zero genuinely-new promote findings this run, file nothing for it.

Stale, drift, index-drift, tracked-pending, unverified, and remain dispositions are **never**
auto-actioned — they go to the report only (Step 5).

---

## Step 5 — Write and PR the reconciliation report

The draft is written first and the worktree created only to publish it, so every git failure from
here on leaves a draft to recover.

1. Write both files with the Write tool into the staging folder
   `~/.claude/scratch/memory-audit-${RUN_DATE}/` (`$STAGE` below), never into a worktree,
   and Step 5.4 copies them across (a heredoc is blocked,
   [ADR-138](../../../docs/adr/138-shell-content-write-guard.md)). The staging folder is kept for crash
   recovery, not because Write is refused: the draft exists before the worktree and outlives it, so a
   failed run recovers from it, and step 3 can force-remove a crashed run's worktree because that
   worktree holds nothing. (Write and Edit are refused only in another worktree of the session's own
   repository, and `EnterWorktree` with `path` lifts that, as `/journal-compose` Step 0.6 does:
   [dev-env#1119](https://github.com/brownm09/dev-env/issues/1119).) Clear any
   draft left by a failed run today, as its own Bash call (otherwise the Write tool refuses to
   overwrite a file this session has not read), then check whether the one-time README is missing
   from `origin/main` (a read of the fetched ref; nothing is checked out):

```bash
rm -f ~/.claude/scratch/memory-audit-YYYY-MM-DD/*.md
```

```bash
git -C ~/Git/engineering-journal cat-file -e refs/remotes/origin/main:sessions/meta/memory-audit/README.md   # non-zero -> write it to $STAGE with the Write tool, below
```

If that command exits non-zero, write `${STAGE}/README.md` with this content:

```markdown
# Cross-Project Memory→Repo Reconciliation Audits

Auto-generated by the `weekly-memory-audit` routine (dev-env `claude/routines/weekly-memory-audit/`).
Each `YYYY-MM-DD-audit.md` reconciles every project's agent memory against the version-controlled
instructions. The routine is **read-only on memory** — it never edits or deletes a memory file
(deletion stays human-in-the-loop via the `/memory-audit` skill). It auto-files deduped *promote*
issues (label `memory-audit`) for never-ported durables, routed to the correct repo
(project-specific → that repo; global/cross-cutting → dev-env); stale / drift / index-drift findings
are reported here only. See ADR-069, ADR-038, ADR-048.
```

2. Write the report to `${STAGE}/${RUN_DATE}-audit.md`:
   - A title + the run date + the projects scanned.
   - A one-line summary: `<N> projects, <F> memory files; <G> never-ported durables → <I> issues
     filed (<D> deduped); <S> stale/drift/index-drift/unverified findings (report-only)`.
   - The full **cross-project reconciliation table**, grouped by project:

     ```
     | # | Project | Memory file | Type | Durable? | Instruction home (verified) | Drift | Disposition |
     |---|---|---|---|---|---|---|---|
     ```
   - A **"Promote issues filed"** subsection — each new issue (repo#N + URL) and the deduped/skipped
     slugs.
   - A **"Stale / drift / index-drift / unverified (report-only)"** subsection — each finding with file, what is
     stale/wrong (for `unverified`, the stderr line), and the suggested human fix. These are *not* auto-actioned by design.
   - A **"Projects not scanned (subagent failures)"** subsection — **include only when at least one
     subagent returned `scanned: false` or returned no data at all**. Format:
     ```
     ## Projects not scanned (subagent failures)
     | # | Project | Reason |
     |---|---|---|
     | 1 | lifting-logbook | Subagent returned no data |
     ```
     Omit this section entirely when every subagent returned `scanned: true`. A missing section means
     "no scan failures" — not that failures were silently swallowed.

3. Create the disposable worktree, detached at `origin/main`, the same isolation `/journal-compose`
   uses (ADR-082). A same-day re-run starts from the branch an earlier run pushed, so the push still
   fast-forwards. Drive `$WT` with `git -C` and absolute paths and never `cd` into it, so it can be
   removed. Shell state does not persist between Bash calls, so restate `EJ`, `WT` and `RUN_DATE` at
   the top of any later block that uses them.

```bash
EJ="$HOME/Git/engineering-journal"
RUN_DATE=YYYY-MM-DD
WT="$EJ/.claude/worktrees/memory-audit-${RUN_DATE}"
# Remove what a crashed run left: only this routine names worktrees memory-audit-<date>, and one
# holds nothing, since the draft lives in scratch and the rest comes from origin. A locked worktree
# is left alone, and rm -rf is only for a directory git no longer has registered.
git -C "$EJ" worktree prune
for OLD in "$EJ"/.claude/worktrees/memory-audit-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]; do
  [ -d "$OLD" ] || continue
  if git -C "$EJ" worktree list --porcelain | grep -qxF "worktree $OLD"; then
    git -C "$EJ" worktree remove --force "$OLD" || echo "left $OLD in place (locked or in use)"
  else
    rm -rf "$OLD"
  fi
done
START=refs/remotes/origin/main
if git -C "$EJ" show-ref --verify --quiet "refs/remotes/origin/memory-audit/${RUN_DATE}"; then
  START="refs/remotes/origin/memory-audit/${RUN_DATE}"
fi
git -C "$EJ" worktree add --detach "$WT" "$START"
[ -f "$WT/sessions/meta/README.md" ]
```

   If that block exits non-zero, treat it as a failed git/PR step (below): run step 6, then notify.

4. Commit in the worktree and push a dedicated branch (this repo squash-merges; do **not** commit to
   `main` directly: step 7 merges the PR). `$WT` has its own index, so another session's staged
   files cannot be swept in, and stays detached, so no local branch is created:

```bash
set -e
EJ="$HOME/Git/engineering-journal"
RUN_DATE=YYYY-MM-DD
WT="$EJ/.claude/worktrees/memory-audit-${RUN_DATE}"
STAGE="$HOME/.claude/scratch/memory-audit-${RUN_DATE}"
BRANCH="memory-audit/${RUN_DATE}"
mkdir -p "$WT/sessions/meta/memory-audit"
cp "$STAGE"/*.md "$WT/sessions/meta/memory-audit/"
git -C "$WT" add sessions/meta/memory-audit
git -C "$WT" diff --cached --quiet \
  || git -C "$WT" commit -m "[docs] Weekly memory audit ${RUN_DATE} (cross-project reconciliation)"
git -C "$WT" push origin "HEAD:refs/heads/$BRANCH"
```

5. Open the PR and capture the URL it prints. On a same-day re-run the PR already exists and the push
   above has updated it, so the block prints that PR's URL instead; only a non-zero exit is a failure.

```bash
RUN_DATE=YYYY-MM-DD
gh pr create --repo brownm09/engineering-journal \
  --base main --head "memory-audit/${RUN_DATE}" \
  --title "Weekly memory audit ${RUN_DATE}" \
  --body "Automated cross-project memory→repo reconciliation for ${RUN_DATE}. Read-only on memory (no memory file was edited or deleted). Promote issues filed: <Step 4 urls>. Stale/drift findings are report-only — see the report." \
  || gh pr view "memory-audit/${RUN_DATE}" --repo brownm09/engineering-journal --json url -q .url
```

6. Remove the worktree, whether or not steps 4 and 5 succeeded:

```bash
EJ="$HOME/Git/engineering-journal"
RUN_DATE=YYYY-MM-DD
WT="$EJ/.claude/worktrees/memory-audit-${RUN_DATE}"
git -C "$EJ" worktree remove --force "$WT" || { rm -rf "$WT"; git -C "$EJ" worktree prune; }
```

7. Merge the report PR, if steps 4 and 5 succeeded. Nobody else merges it: unmerged report PRs piled
   up for five months ([dev-env#1708](https://github.com/brownm09/dev-env/issues/1708)). The user
   reviews through the promote issues Step 4 filed; this merge is the exception
   [ADR-031](../../../docs/adr/031-auto-merge-disabled.md)'s 2026-12-22 amendment allows. Write the
   URL step 5 printed in place of `<PR-URL>` in both blocks: the merge gate blocks a merge whose PR
   is a variable, and the branch name alone can match an earlier PR. The branch is deleted over
   REST, only once the PR reads `MERGED`, not with `--delete-branch`, the same split
   `/journal-compose` uses. A same-day re-run with nothing new prints the earlier run's PR, already
   merged: skip the merge block and run only the second, which removes the branch the re-run pushed.

```bash
gh pr merge <PR-URL> --repo brownm09/engineering-journal --squash
```

```bash
set -e
RUN_DATE=YYYY-MM-DD
[ "$(gh pr view <PR-URL> --repo brownm09/engineering-journal --json state -q .state)" = MERGED ]
gh api -X DELETE "repos/brownm09/engineering-journal/git/refs/heads/memory-audit/${RUN_DATE}"
```

If any git/PR step fails, push-notify `weekly-memory-audit: report git/PR step failed — draft at
${STAGE}/${RUN_DATE}-audit.md` and continue to Step 6 (the draft stays in `$STAGE` for recovery). If
only the merge or its check fails, leave the PR and its branch alone and push-notify
`weekly-memory-audit: report PR <url> left open — merge failed: <first error line>`.

---

## Step 6 — Report

Send a push notification summarizing the run:

```
weekly-memory-audit ${RUN_DATE} complete — <N> projects, <F> memory files.
<G> never-ported durables; <I> issues filed (<D> deduped).
<S> stale/drift findings (report-only).
Report PR: <url> (merged | left open: <reason>)
```

End the run's final message with the follow-up scan the Stop hook asks for after a merge, for
example: `Follow-ups considered: the never-ported durables → not tiled, because Step 4 filed them as
issues; stale and drift findings → not tiled, because they are report-only by design.`

Clean up any scratch files this run created, except the `$STAGE` draft if Step 5 failed.

---

## Constraints

- **Read-only on memory.** The routine **never** edits or deletes a memory file or `MEMORY.md`.
  Deletion and in-place fixes stay human-in-the-loop via the interactive `/memory-audit` skill. An
  unattended cron must not mutate the user's memory.
- **Memory stores:** `~/.claude/projects/*/memory/`; exclude `*--claude-worktrees-*`
  project dirs.
- **Engineering-journal repo:** `~/Git/engineering-journal`; report path
  `sessions/meta/memory-audit/YYYY-MM-DD-audit.md`. **Shared checkout: fetch into it and register
  worktrees only.** Commit in `$WT` (ADR-082, dev-env#657).
- **One run at a time, on one machine.** Nothing locks Step 5: a second run the same day would
  remove the first one's worktree, and the routine registered on two machines would race on the
  `memory-audit/<date>` push. Register it on one machine only.
- **Cadence:** weekly Monday 09:00 local trigger — **no parity gate** (runs every week).
- **One promote issue per never-ported durable**, labelled `memory-audit`, deduped by the
  project-qualified `memory-slug`. **Never** call `AskUserQuestion`.
- **Never** commit to `main`; open a PR and merge only that PR, in Step 5.7 (ADR-031's 2026-12-22
  amendment). **Never** `gh pr merge --auto` (ADR-031).
- **Scratch dir:** `~/.claude/scratch/` — all temp files; never `/tmp/`.
- **No `jq`** — use `node -e` for JSON parsing.
- **Platform:** Windows 11, Git Bash syntax.
- **App-open caveat:** scheduled tasks run while the Claude app is open; if it was closed when the
  task was due, the run happens on next launch.

> **Dual-copy registration caveat (dev-env#344).** This file is the **canonical, version-controlled**
> definition (`dev-env/claude/routines/weekly-memory-audit/`, surfaced at
> `~/.claude/routines/weekly-memory-audit/` via the directory junction). The scheduler reads a
> **separate** live copy at `~/.claude/scheduled-tasks/weekly-memory-audit/SKILL.md`, materialized by
> the `create_scheduled_task` MCP tool — the two do **not** auto-sync. Any edit to this routine must
> be applied to **both** copies (update this file in a dev-env PR, then re-register / update the live
> task via the scheduled-tasks MCP). See ADR-069.

---

**Restorable live-copy imperative ([dev-env#703](https://github.com/brownm09/dev-env/issues/703) item 3, [dev-env#767](https://github.com/brownm09/dev-env/issues/767)).**
The execute-now / do-not-greet mitigation ([dev-env#698](https://github.com/brownm09/dev-env/issues/698))
is the **only** effective, model-agnostic guard against an autonomous scheduled run greeting instead of
executing — the frontmatter `model:` pin is confirmed **inert** (dev-env#703 item 2). It lives verbatim
only in the machine-local live copy (`~/.claude/scheduled-tasks/weekly-memory-audit/SKILL.md`, which is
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
