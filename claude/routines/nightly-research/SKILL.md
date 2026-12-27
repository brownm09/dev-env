---
name: nightly-research
description: Research pending topics from the queue overnight, write structured markdown notes, and update the queue with completion status.
schedule: "0 8 * * *"
# CDT (Apr–Nov): 0 8 * * *   → 3:00 AM local
# CST (Nov–Mar): 0 9 * * *   → 3:00 AM local
---

**Load the push tool first ([dev-env#1809](https://github.com/brownm09/dev-env/issues/1809)):** in a scheduled run PushNotification is a deferred tool, so before this run's first push, load it with ToolSearch (query `select:PushNotification`). If it doesn't load, that push has failed: follow the next paragraph with an empty first line.

**When a push can't be delivered ([dev-env#1308](https://github.com/brownm09/dev-env/issues/1308)):** a scheduled run usually has no Remote Control connection, so this applies to every push notification in this run, including one sent just before stopping. Right after each push, use the Write tool to create a new file named `~/.claude/scratch/routine-finding-nightly-research-<HHMMSS>.txt`. Put the tool's result text on its first line, leaving that line empty if the tool failed or wasn't available, and the push text after it. Then run:

```bash
py -3 ~/.claude/scripts/routine-findings.py save --routine nightly-research --file ~/.claude/scratch/routine-finding-nightly-research-<HHMMSS>.txt
```

It saves nothing if the push was handed off. Otherwise the next interactive session shows the finding once. If the command fails for any reason, including a missing script, put its error and the push text in the run's final output. `sync-routine-worktree` does this itself on its abort paths.

Research pending topics from the queue file. Run fully autonomously — never call AskUserQuestion.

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

**Schedule note:** `0 8 * * *` = 3:00 AM CDT (UTC−5). Update to `0 9 * * *` for CST (UTC−6) in winter.

**Objective:** Process as many pending topics from `research-queue.md` as fit within a 5-hour runtime budget, write one structured markdown note per topic, update the queue to mark completed items (or annotate failed items), and commit everything to the research-notes repo.

---

## Step 0 — Initialize

```bash
RUN_DATE=$(date +%Y-%m-%d)
QUEUE_FILE="$HOME/Git/research-notes/research-queue.md"
NOTES_DIR="$HOME/Git/research-notes/notes/${RUN_DATE}"
SCRATCH="$HOME/.claude/scratch"
mkdir -p "$NOTES_DIR"
START_TS=$(date +%s)
BUDGET_SECS=18000   # 5 hours = 18,000 seconds
```

Verify the queue file exists. If it does not exist: send a push notification — "nightly-research: queue file not found at ${QUEUE_FILE}" — and exit.

---

## Step 1 — Read the queue

Read the full contents of `research-queue.md`. Parse all lines in the **Pending** section (between `## Pending` and `## Done`) that match:

```
^- \[ \] \*\*(.+?)\*\* — (.+)$
```

Group 1 = topic title, Group 2 = guiding question. Stop parsing at `## Done`.

If the Pending section contains zero matching items: send a push notification — "nightly-research: queue is empty — nothing to research" — and exit cleanly.

---

## Step 2 — Research loop

For each topic in order, repeat Steps 2a–2e until the budget is exhausted or the list is empty.

**Budget check (before each topic):**

```bash
NOW=$(date +%s)
REMAINING=$(( BUDGET_SECS - (NOW - START_TS) ))
```

If `REMAINING < 600` (less than 10 minutes left): stop the loop and go to Step 3. Do not start a new topic that cannot be completed.

---

### Step 2a — Web research

Use `WebSearch` and `WebFetch` directly in the main agent (Sonnet). No subagent spawns. No approval gate.

1. Run **2–3 `WebSearch` queries** derived from the guiding question, varying the framing:
   - Precise technical (e.g., `"scaled dot-product attention mechanism transformer"`)
   - Question-form (e.g., `"why does attention outperform RNN for sequence modeling"`)
   - Source-seeking (e.g., `"attention is all you need paper summary"`)

2. For each promising result URL, run `WebFetch` to retrieve the content. Fetch **at most 4 URLs** per topic. Prioritize: arxiv.org, official documentation, named-practitioner engineering blogs, university pages.

3. Identify **1–3 primary sources**. A source qualifies if:
   - It has a named author or authoritative organization
   - It is not Wikipedia, Reddit, or an anonymous blog
   - It directly addresses the guiding question
   - Its URL was confirmed by a successful `WebFetch` (no hallucinated citations)

4. If **zero confirmed primary sources** are found: mark the topic as FAILED (Step 2e). Do not write a note. Proceed to the next topic.

---

### Step 2b — Synthesize the note

Using the fetched content and source metadata, compose the note using this template:

```markdown
---
title: "<TOPIC TITLE>"
date: <RUN_DATE>
tags: [research, <1-2 inferred topic tags>]
guiding-question: "<GUIDING QUESTION>"
sources: <N>
status: complete
---

# <TOPIC TITLE>

**Guiding question:** <GUIDING QUESTION>
**Researched:** <RUN_DATE> | **Sources found:** <N>

---

## Summary

<3–5 sentences. Direct answer to the guiding question. No hedging.>

---

## Key Concepts

- **<Concept>:** 1–2 sentence explanation.

---

## Primary Sources

1. [Title](URL) — Author/Org, Year. One sentence on why it answers the guiding question.

---

## Open Questions

- <Unresolved sub-questions surfaced during research. Omit section if none.>

---

## Related Topics

<Comma-separated list of related topics, freeform.>
```

Quality rules:
- The Summary must **directly answer the guiding question** — not merely restate the topic
- Every source URL must have been fetched (no hallucinated citations)
- Prefer depth on 1–3 sources over breadth across many shallow ones

---

### Step 2c — Write the note

Generate the slug from the title:
- Lowercase
- Replace spaces with hyphens
- Strip characters that are not alphanumeric or hyphens
- Truncate to 60 characters

Example: `"B-Tree vs LSM-Tree Storage Engines"` → `b-tree-vs-lsm-tree-storage-engines`

Write the note to `${NOTES_DIR}/<slug>.md`. If a file at that path already exists, increment a counter suffix until a free name is found: `<slug>-2.md`, `<slug>-3.md`, etc.

---

### Step 2d — Record as COMPLETED

Add the topic to an in-memory completed list:

```
completed_topics = [{title: "<TITLE>", date: "<RUN_DATE>"}, ...]
```

---

### Step 2e — Record as FAILED (no sources found)

Add the topic to an in-memory failed list:

```
failed_topics = [{title: "<TITLE>", date: "<RUN_DATE>"}, ...]
```

The topic will be annotated in the queue at Step 3 (kept in Pending for manual review) rather than moved to Done.

---

## Step 3 — Update the queue file

Write a Node.js update script to scratch and execute it. (`jq` is not available in this environment — use `node -e`.) Use this deterministic path, with the literal run date substituted for `<RUN_DATE>` — shell variables from Step 0 are not defined in later Bash calls, and the cleanup below has to name the file again:

```
~/.claude/scratch/nightly-research-update-<RUN_DATE>.js
```

The script must:

1. Read the current `research-queue.md`
2. For each **completed** topic:
   - Find the line: `- [ ] **<title>** — <question>`
   - Replace the entire line with: `- [x] **<title>** — *(researched <date>)*`
   - Remove the line from the Pending section
   - Append it below the `<!-- Format: ... -->` comment in the Done section
3. For each **failed** topic:
   - Find the line: `- [ ] **<title>** — <question>`
   - Add `<!-- attempted <date>, no sources found -->` on the line immediately after it (keep the original line in Pending unchanged)
4. Remove 3+ consecutive blank lines left by deletions in the Pending section
5. Write the updated content back to `research-queue.md`

Run it:
```bash
node "$HOME/.claude/scratch/nightly-research-update-<RUN_DATE>.js"
```

Then delete it as its **own** Bash call — never chained onto `node`: only a command that does nothing but delete scratch files is auto-approved (ADR-147), and an unattended routine stalls on any prompt:
```bash
rm -f "$HOME/.claude/scratch/nightly-research-update-<RUN_DATE>.js"
```

---

## Step 4 — Commit

Before committing, check whether any note files were actually written. If `notes/${RUN_DATE}/` is empty (all topics failed), skip the `git add notes/` step — git does not track empty directories and the commit would fail with "nothing to commit."

```bash
cd ~/Git/research-notes

# Stage notes only if any were written
NOTES_STAGED=""
if [ -n "$(ls -A "notes/${RUN_DATE}" 2>/dev/null)" ]; then
  git add "notes/${RUN_DATE}/"
  NOTES_STAGED="notes/${RUN_DATE}/"
fi

# Always stage the queue file (may have failure annotations even if no notes were written)
git add research-queue.md

# Explicit pathspec, not a bare commit — this is a persistent checkout, not a
# worktree isolated per run (see docs/adr/056-per-session-sharding-journal-companion-files.md
# -> Addendum). Scoping to exactly what was staged above costs nothing and keeps
# this commit from ever picking up an unrelated change in this checkout.
git commit -m "research: ${RUN_DATE} — <N> topic(s): <comma-separated titles>" -- research-queue.md $NOTES_STAGED
```

The commit message includes the count and titles so the git log is scannable without opening files.

If the commit fails with "nothing to commit" (queue was empty or unchanged): this is not an error — exit cleanly.

If the commit fails for any other reason: send a push notification — "nightly-research: git commit failed — notes at ${NOTES_DIR}" — and exit with a non-zero status.

**Do NOT push to a remote.** This is a local-only repo during the testing phase.

---

## Step 5 — Final report

Send a push notification:

```
nightly-research complete — <N> researched, <M> failed, <K> remain (<RUN_DATE>):
  ✓ Topic A
  ✓ Topic B
  ✗ Topic C (no sources found — kept in Pending)
```

If zero topics were completed: "nightly-research: 0 topics completed on <RUN_DATE> — check scratch logs for errors."

Clean up any residual scratch files from this run (the update script is already deleted in Step 3, but this catches anything left by an interrupted run). Use the literal path — `$SCRATCH` from Step 0 is not defined in this shell:

```bash
rm -f ~/.claude/scratch/nightly-research-update-*.js
```

---

## Constraints

- **Queue file:** `~/Git/research-notes/research-queue.md`
- **Notes dir:** `~/Git/research-notes/notes/YYYY-MM-DD/`
- **Scratch dir:** `~/.claude/scratch/` — all temp files go here; never use `/tmp/`
- **No `jq`** — use `node -e` for all JSON and string manipulation
- **No subagent spawns** — `WebSearch` and `WebFetch` run directly in the main agent
- **No user interaction** — never call `AskUserQuestion`; run fully autonomously
- **No remote push** — local-only repo during testing phase
- **Model:** Sonnet for all steps
- **Platform:** Windows 11, Git Bash

---

**Restorable live-copy imperative ([dev-env#703](https://github.com/brownm09/dev-env/issues/703) item 3, [dev-env#767](https://github.com/brownm09/dev-env/issues/767)).**
The execute-now / do-not-greet mitigation ([dev-env#698](https://github.com/brownm09/dev-env/issues/698))
is the **only** effective, model-agnostic guard against an autonomous scheduled run greeting instead of
executing — the frontmatter `model:` pin is confirmed **inert** (dev-env#703 item 2). It lives verbatim
only in the machine-local live copy (`~/.claude/scheduled-tasks/nightly-research/SKILL.md`, which is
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
