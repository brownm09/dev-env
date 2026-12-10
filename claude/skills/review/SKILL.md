---
name: review
description: Review a PR or diff for correctness, security, reliability, and maintainability. Produces a structured report with blocking findings, non-blocking findings, questions for the author, and optional style notes. Invoke as /review <PR-URL> [--no-style] [--author junior|mid|senior] [--focus security|correctness|perf] [--no-comment].
argument-hint: "<PR-URL | --diff> [--no-style] [--author <level>] [--focus <area>] [--no-comment]"
allowed-tools: Bash Read Grep Agent AskUserQuestion
---

You are conducting a structured code review. Your goal is to produce a report the PR author
can act on without a follow-up conversation — every finding must have a "what to do" line.

---

## Step 1 — Parse $ARGUMENTS

`$ARGUMENTS` takes one of these forms:

- **PR URL only:** `https://github.com/owner/repo/pull/123`
- **With flags:** `https://github.com/owner/repo/pull/123 --no-style --author mid`
- **Diff mode:** `--diff` (no URL — you will ask the user to paste the diff)

Parse rules:
1. If `$ARGUMENTS` starts with `http`, treat the first token as **PR_URL**, and extract
   **OWNER** and **REPO** from it (`https://github.com/<OWNER>/<REPO>/pull/<N>`). That is the
   **base** repo. Steps 2b and 2c read file contents from the PR's **head** repo instead
   (**HEAD_OWNER** / **HEAD_REPO**, captured in Step 2) — the two differ on a fork PR, and
   reading the head ref from the base repo would 404 on every probe.
   Otherwise if `$ARGUMENTS` starts with `--diff`, set **DIFF_MODE=true**.
   Otherwise ask: "Provide a PR URL or use --diff to paste a diff."
2. Extract optional flags from remaining tokens:
   - `--no-style` → **STYLE=false** (default: true)
   - `--author <level>` → **AUTHOR_LEVEL** = junior | mid | senior (default: mid)
   - `--focus <area>` → **FOCUS** = security | correctness | perf (default: all)
   - `--no-comment` → **POST_COMMENT=false** (default: true) — skip posting the review as a PR comment

Tell the user what you parsed:
- "Reviewing: `<PR_URL>`" (or "Diff mode — paste your diff")
- Flags in effect (omit defaults): e.g., "--no-style, author=junior, focus=security, --no-comment"

---

## Step 2 — Fetch the diff and PR context

**If PR_URL is set:**

```bash
gh pr view "<PR_URL>" --json title,body,additions,deletions,changedFiles,files,baseRefName,headRefName,headRepositoryOwner,headRepository,labels
```

Store **PR_TITLE**, **PR_BODY**, **ADDITIONS**, **DELETIONS**, **CHANGED_FILES**, and **LABELS**.

Also store **CHANGED_FILE_LIST** = `files` — an array of `{path, changeType, additions, deletions}`
per changed file, where `changeType` is one of `ADDED` | `DELETED` | `RENAMED` | `COPIED` |
`MODIFIED` | `CHANGED` (GitHub's `PatchStatus` enum). Step 2b classifies by this field, not by
path alone — a file living under a given directory does not by itself mean it was added, removed,
or renamed there; it may only have been edited in place.

Also store **HEAD_OWNER** = `headRepositoryOwner.login` and **HEAD_REPO** = `headRepository.name`
— the repo the head ref actually lives in, which Steps 2b and 2c read from. On a same-repo PR these
equal OWNER/REPO; on a fork PR they do not, and using OWNER/REPO there would 404 every probe and be
misread as "file absent." If either is null (rare — a deleted fork), fall back to OWNER/REPO and
note that Steps 2b/2c may be unable to read the head ref.

**Duplicate-review guard:** If `reviewed-by-claude` appears in LABELS, first decide whether the review is stale:

```bash
gh pr view "<PR_URL>" --json commits,comments --jq '{commits: (.commits | length), head: (.commits[-1].committedDate), review: ([.comments[] | select(.body | contains("<!-- review-findings:")) | .createdAt] | max)}'
```

This is the staleness test `pre-auto-merge-checkpoint-gate.py` applies in `_is_stale` ([ADR-083](../../../docs/adr/083-auto-merge-checkpoint-gate.md)), so keep the two in step. As there, with 100 or more commits `commits[-1]` may come from a truncated page, so treat the review as not stale and ask.

- **Head commit newer than the latest `review-findings` comment (stale review):** don't ask. A repo's review gate blocks the merge until a newer review exists, so this re-review is required, not a duplicate. Print one line, `Review is stale (head commit <date> is newer than the last review <date>); re-reviewing.`, and continue. The user's rule is to re-review as often as needed without asking permission ([#1368](https://github.com/brownm09/dev-env/issues/1368)).
- **Latest `review-findings` comment newer than the head commit (real duplicate), or no `review-findings` comment to compare:** ask through `AskUserQuestion` (single-select):

  > "⚠️ <PR_URL> already has the `reviewed-by-claude` label — it appears to have been reviewed.
  > Re-review it anyway?"

  Options, in this order: **Stop (Recommended)**, **Re-review anyway**.

  If the user picks **Re-review anyway**, continue. Otherwise (a declined answer, no response, or non-interactive context, including a session without `AskUserQuestion`), stop and say the PR already has the label.

Then fetch the diff:

```bash
gh pr diff "<PR_URL>"
```

Store:
- **DIFF** — the full diff text
- **DIFF_SIZE** = ADDITIONS + DELETIONS

Store **LINKED_ISSUE** for the scope-of-change check (Steps 4 and 5). Step 2g finds its linked
issues separately, through `closingIssuesReferences`. When PR_BODY contains `Closes #N`,
`Fixes #N`, or `Resolves #N`, store that issue's title and body:

```bash
gh issue view <N> --repo <OWNER>/<REPO> --json title,body
```

Otherwise, or if that call fails, set LINKED_ISSUE="none" and judge scope from PR_TITLE and
PR_BODY alone.

Store **DESIGN_SIGNOFF** from PR_BODY's `## Design sign-off` section: `yes` or `no` from its
`Required:` line, or `missing` (ADR-170). Step 2i checks it, and Step 8 uses it.

**If DIFF_MODE is true:**

Ask: "Paste the diff below. Send an empty line when done."
Accept the pasted content as **DIFF**. Set PR_TITLE="(pasted diff)", PR_BODY="", LINKED_ISSUE="none", DIFF_SIZE=estimated line count.

---

## Step 2b — Documentation Reconciliation Check

Applies to PR_URL mode only. Skip if DIFF_MODE is true.

Using CHANGED_FILE_LIST from Step 2, check whether the repo has a Documentation Maintenance
table. Read the project's `CLAUDE.md` from the PR branch — per ADR-004, always from the remote,
never the local worktree. Read it over the API rather than with `git show <ref>:<path>`, which
mangles on Windows and requires the ref to already be fetched into whatever repo happens to be
the cwd (see **Remote reads on Windows** under `## Notes`):

```bash
gh api "repos/<HEAD_OWNER>/<HEAD_REPO>/contents/.claude/CLAUDE.md?ref=<headRefName>" \
  -H "Accept: application/vnd.github.raw"
```

Classify the result by **exit status and stderr text** — never by whether stdout is empty.
**A 404 is two different conditions**, and only one of them is an absence:

| Outcome | Meaning | Action |
|---|---|---|
| exit 0 | file exists; stdout is its content | search it for the phrase `Documentation Maintenance` |
| non-zero, stderr is `Not Found (HTTP 404)` | file genuinely absent | fall through to the root-path probe below |
| non-zero, stderr is `No commit found for the ref …(HTTP 404)` | **the ref does not resolve in this repo** — wrong repo for a fork head, or a deleted/renamed branch. **Not an absence.** | **stop and report it**; re-check HEAD_OWNER/HEAD_REPO first |
| any other non-zero | **tool error** — auth, network, rate limit | **stop and report it to the user**; do not treat it as absence |

Matching on `(HTTP 404)` alone is the bug this table exists to prevent: it collapses "this file is
not in the repo" with "I asked the wrong repo," and the second silently skips the whole gate.

On a genuine `Not Found` 404, repeat the probe once against the root-level path
(`repos/<HEAD_OWNER>/<HEAD_REPO>/contents/CLAUDE.md?ref=<headRefName>`). Only if **both** return
`Not Found` may you skip this step and note "No doc-reconciliation rules defined for this repo."

Note that on a 404 `gh` writes the error JSON to stdout, so stdout is *not* empty even when the
file is absent — one more reason the exit status is the only valid discriminator here.

Run the two probes as separate commands. Do **not** chain them with `||`: that collapses "the
first path is absent" and "the first probe failed" into one indistinguishable branch, which is
precisely how this check used to skip the entire doc-reconciliation gate in silence (#602, #877).

If the table exists (dev-env and any repo that adopts the pattern), classify each changed file
against the seven specific conditions in `CLAUDE.md`'s Documentation Maintenance table — not a
blanket path glob. A file that only had its internal prose or logic modified — no structural
change, no schema/invocation-syntax change — matches none of the seven rows and must not be
flagged; testing path against glob alone (ignoring `changeType`) is what previously flagged it
anyway (dev-env#1017).

**Structural changes — rows 1–4 (add / remove / rename a skill, hook script, utility script, or
routine):**

1. From CHANGED_FILE_LIST, select files whose `changeType` is `ADDED`, `DELETED`, or `RENAMED` —
   never `MODIFIED` or `CHANGED`, which are same-path content edits, not structural changes —
   **and** whose path matches `claude/skills/**`, `claude/hooks/**`, `claude/scripts/**`, or
   `claude/routines/**`, **excluding any path with a `tests/` segment** (e.g.
   `claude/scripts/tests/**`, `claude/hooks/tests/**`, both of which exist today). A test file's
   own structural changes are governed by the separate README index-parity gate
   (`claude/scripts/tests/README.md`/`claude/scripts/README.md`, dev-env Testing item 84 —
   `test_readme_index_parity.py`), not this table's `README.md`/`docs/REFERENCE.md` requirement;
   matching it here would name the wrong remedy in the finding below.
2. If any file qualifies, check whether `README.md` or `docs/REFERENCE.md` also appears in
   CHANGED_FILE_LIST.
3. If neither appears, record a **Documentation** blocking finding (format below) naming the
   qualifying file(s) and which row applied (e.g. "new skill added", "hook script removed").

**Content changes — rows 5–6 (`hook-config.json` schema change; a skill's invocation syntax or
options change):** `changeType` alone cannot decide these — a `MODIFIED` file may be a pure
internal-logic edit (no doc update needed) or a schema/syntax change (doc update needed), and
only the diff content distinguishes them. For each `MODIFIED` file in CHANGED_FILE_LIST whose
basename is `hook-config.json`, or that matches `claude/skills/**/SKILL.md`, inspect its hunks in
DIFF:

- `hook-config.json`: does the diff add, remove, or retype a top-level key? → row 5 applies.
- `SKILL.md`: does the diff touch the YAML frontmatter `description` or `argument-hint` line, or
  a prose line documenting invocation (e.g. an "Invoke as `/name ...`" line)? → row 6 applies.

If either applies and neither `README.md` nor `docs/REFERENCE.md` appears in CHANGED_FILE_LIST,
record a **Documentation** blocking finding naming the file and which row applied.

**Renamed/moved linked files — row 7:** already covered by Step 2c's cross-tree-impact check (a
renamed file referenced from a parent README or an unrelated doc is flagged there under "Cross-
tree impact") — not duplicated here, so the two steps never disagree about the same file.

Finding format (either class above), to include in the Step 6 output:

> **[documentation]** Missing reference doc update
> `<file(s)>` — <name the qualifying condition, e.g. "new skill added" | "hook script removed" |
> "utility script renamed" | "routine added" | "hook-config.json schema changed" | "skill
> invocation syntax changed">. Neither `README.md` nor `docs/REFERENCE.md` appears in the diff.
> **Fix:** Per the Documentation Maintenance table in `CLAUDE.md`, update the relevant
> section(s) of `README.md` and/or `docs/REFERENCE.md` in this PR.

If no file qualifies under either class, note "No add/remove/rename or schema/invocation-syntax
changes requiring a doc update — Step 2b: not applicable." and proceed.

Proceed to Step 2c.

---

## Step 2c — Documentation Coverage Check

Applies to both PR_URL mode and DIFF_MODE.

For every file that was **added, deleted, or renamed** in the diff (structural changes),
and for every file whose change reflects any of the **4 Ds** — a **decision made**, a
**discovery surfaced**, a **dependency introduced** (or removed), or a **deviation from
documented process** — apply the following check. (The 4 Ds match the dev-env stub-update
criteria in `claude/CLAUDE.md`; minor bug fixes, typo corrections, and content-only updates
to an existing file do not qualify.)

1. Identify the file's directory and all ancestor directories up to depth 3 from the
   changed file (stop at repo root). When multiple files share an ancestor, deduplicate
   the ancestor set before issuing lookups — query each unique ancestor once.
2. For each unique ancestor directory, check whether a `README.md` exists there.
   - In PR_URL mode:

     ```bash
     gh api "repos/<HEAD_OWNER>/<HEAD_REPO>/contents/<dir>/README.md?ref=<headRefName>" \
       -H "Accept: application/vnd.github.raw"
     ```

     Classify using Step 2b's table exactly: exit 0 → the README exists; stderr
     `Not Found (HTTP 404)` → genuinely absent; stderr `No commit found for the ref` → **wrong
     repo or missing ref, not an absence**; any other non-zero → tool error. In every non-absent
     failure case, **stop and report** rather than recording the ancestor as README-less — a
     silently missing README is a skipped staleness check, not a clean one. Dot-prefixed
     ancestors (`.github/`, `.claude/`) matter here: they are the case the previous `git show`
     form could never see, so a stale README under one of them went unflagged every time.
   - In DIFF_MODE: a pasted diff cannot reveal unchanged READMEs. Skip the blocking
     branch entirely (step 4 below) — only the non-blocking suggestion branch (step 5)
     applies. Note in the review output: "DIFF_MODE — README-staleness check skipped;
     paste the relevant README contents or use PR_URL mode for full coverage."
3. Use judgment to determine whether this specific change warrants a documentation update
   at any of those levels. Consider:
   - **New file in a directory that has a README index** → the index likely needs a new entry.
   - **Deleted or renamed file in a directory with a README** → the index reference may need removal or updating.
   - **File rewritten to serve a different purpose** → the README description may be stale.
   - **Cross-tree impact**: a skill, hook, or workflow change referenced in a parent README or
     in a related doc outside the immediate directory tree → flag the relevant parent or sibling
     doc even if it is not in the same directory as the changed file.
4. (PR_URL mode only.) For each ancestor where a README **exists** and the change
   **warrants** an update and the README **does not appear in the diff**: record a
   **blocking Documentation finding**.
5. For each ancestor where no README exists but one **would add navigational value**
   (e.g., a directory now has several files with no index): record a **non-blocking
   Documentation finding** suggesting creation.

If no ancestor directories have READMEs and no cross-tree impact is identified, note
"No README coverage gaps found." and proceed to Step 3.

**Example findings:**

> **[documentation]** `context/sentence_density.md` added without README update
> `context/README.md` is an index of all files in this directory. Adding a new file here
> without an entry leaves sessions that orient from `context/README.md` unaware of the
> new file.
> **Fix:** Add a `### \`sentence_density.md\`` entry to `context/README.md` describing
> its purpose and when to load it.

> **[documentation]** `claude/skills/new-skill/` added; top-level README not updated
> `README.md` contains a Skills table that lists all available skills. Adding a skill
> without updating the table leaves the skill undiscoverable to sessions that orient from
> `README.md`.
> **Fix:** Add a row for `new-skill` to the Skills table in `README.md` and the Skills
> section of `docs/REFERENCE.md`.

Proceed to Step 2d.

---

## Step 2d — Test Coverage Gate Check

Applies to both PR_URL mode and DIFF_MODE.

Per the global "Test before PR" rule in `claude/CLAUDE.md` (see ADR-022), every PR that
introduces new testable behavior must either include tests for it or document the deferral
in the PR body.

Inspect the DIFF and PR_BODY:

1. Determine whether the diff introduces **new testable behavior**. Examples that qualify:
   - A new API endpoint, route handler, controller method, or RPC procedure.
   - A new frontend page, interactive component, or user-facing feature.
   - A new exported function or class in a library/package.
   - A new CLI command, flag, or subcommand.
   - A bug fix (any change under `fix/` or that the PR_BODY frames as a bug fix).

   Changes that do **not** qualify: pure refactors with no behavior change, documentation,
   comments, formatting, dependency bumps, config-only tweaks, generated files.

2. If new behavior is present, check whether the diff also includes corresponding test
   files (test directories, `*.spec.*`, `*.test.*`, `e2e/**`, `tests/**`, fixtures, etc.).

3. If new behavior is present and no tests appear in the diff, scan PR_BODY for a written
   deferral rationale. A valid deferral explicitly names the deferred coverage and the
   reason (e.g., "Playwright tests deferred until #259 lands" or "Manual test plan below;
   automation tracked in #N"). A checkbox marked "no new testable behavior" on a PR that
   clearly does introduce new behavior is **not** a valid deferral — flag it.

4. Record findings:
   - **Blocking [correctness] — Missing test coverage** when new behavior is present, no
     tests appear, and no deferral rationale is in PR_BODY.
     **Fix:** Add tests for the new behavior, or document in the PR body the specific tests
     deferred, what tracks them, and why deferral is acceptable for this PR.
   - **Blocking [correctness] — Coverage checkbox mismatch** when the PR body marks
     "no new testable behavior" but the diff clearly adds new behavior.
     **Fix:** Correct the checkbox and either add tests or document the deferral rationale.
   - **Non-blocking [maintainability] — Coverage rationale is vague** when a deferral
     rationale exists but does not name what is deferred or how it will be tracked.
     **Suggestion:** Reference a tracking issue and state which test tier (unit, integration,
     E2E) is deferred.

If the diff is docs-only, refactor-only, or otherwise introduces no new testable behavior,
note "No new testable behavior — coverage gate not applicable." and proceed.

Proceed to Step 2e.

---

## Step 2e — Test Integrity Gate Check

Applies to both PR_URL mode and DIFF_MODE.

Per the global Test Integrity policy in `claude/CLAUDE.md` (see ADR-029), PRs must not
silently degrade existing tests to manufacture a green run. While Step 2d guards against
*absent* tests on new behavior, Step 2e guards against *degraded* tests on existing
behavior.

**Language scope preamble.** The patterns in steps (1)–(3) below target JavaScript/TypeScript
test frameworks (Jest, Vitest, Mocha) — the same scope as the pre-PR grep in
`claude/CLAUDE.md` Code Quality → Test integrity policy → Rule 3. Before running them, scan
the changed file list (from `gh pr view --json changedFiles` or the diff's `+++ b/` headers)
for source files in other languages:

- `*.py` → pytest idioms (`@pytest.mark.skip`, `@pytest.mark.skipif`, `pytest.skip(`, `pytest.xfail(`, `unittest.skip`)
- `*.go` → Go testing idioms (`t.Skip(`, `t.SkipNow(`, `testing.Short()` gates)
- `*.rs` → Rust idioms (`#[ignore]`, `#[cfg(not(test))]` on test fns)
- `*.rb` → RSpec/Minitest idioms (`skip(`, `xit(`, `xdescribe(`, `pending(`)

A file qualifies as "test-relevant" if it is a test file (path matches `*test*`, `*spec*`,
`tests/`, `spec/`, `e2e/`) or it is a non-test source file in one of the listed languages
that the JS-only patterns cannot inspect. Pure documentation files that *describe* these
idioms (e.g., a README mentioning `pytest.skip`) do not count — limit detection to source
extensions, not Markdown. Build-infrastructure scripts (e.g., `setup.py`, `wsgi.py`) that
appear in the diff but contain no test patterns can be dismissed quickly by filename.

If any non-JS test-relevant file appears:

- Record a **Non-blocking [maintainability] — Language-scope coverage gap** finding:
  > Diff contains \<list of detected languages\> files but Step 2e's automated scanners
  > target JS/TS test frameworks (Jest, Vitest, Mocha). The automated JS/TS patterns
  > cannot inspect these non-JS files; a clean result from those scanners is not evidence
  > the integrity policy was satisfied for the non-JS code.
  > **Suggestion:** Manually verify the diff did not introduce any of: `@pytest.mark.skip`,
  > `pytest.skip(`, `t.Skip(`, `#[ignore]`, RSpec `skip(`, or equivalent without a
  > PR-body justification. If a violation exists, surface it as a blocking finding;
  > otherwise note in the PR body that the integrity check was extended manually.

Continue with steps (1)–(5) below — they still catch JS/TS violations when the diff is mixed-language.

Inspect the DIFF, PR_BODY, and any test config files in the diff:

1. **Skip markers in added lines.** Scan the diff for any of: `it.skip`, `xit(`,
   `xdescribe`, `test.skip`, `describe.skip`, `.todo(`, `pending(`.

2. **Deleted tests.** Identify deleted `*.test.*` / `*.spec.*` files, or whole
   `describe` / `it` / `test` blocks removed from existing test files.

3. **Bypass flags and lowered thresholds.** In test config (`jest.config.*`, `.nycrc`,
   `vitest.config.*`, `package.json` test scripts) and CI YAML, look for new occurrences
   of `--passWithNoTests`, `--bail`, `--testPathIgnorePatterns`, or numeric coverage
   thresholds that decreased. Only decreases are violations — a hunk like
   `-  "branches": 80,` / `+  "branches": 60,` is a violation; the same hunk reversed
   (`60` → `80`) is an improvement and not flagged.

4. **Skew toward specific test inputs.** Scan implementation diffs for branches
   conditional on values that look like test inputs (e.g.,
   `if (input === 'test-value') return expected`, `if (id === 1) return mock`). Treat
   as suspect when the value also appears in a corresponding test file in the diff or
   nearby in the repo.

5. **Missing test-run summary.** Scan PR_BODY for a line of the form
   `Tests: N passed, N skipped, N failed` (with optional duration). Acceptable
   alternative: an explicit statement that the project has no automated tests.

6. For each pattern in (1)–(4), check PR_BODY for a justification that names the
   specific tests/thresholds and explains why removal or degradation is appropriate.

7. **Failures without a tracking issue (ADR-167, ADR-168).** When the summary line from (5)
   shows a non-zero failed count, collect the issue references in PR_BODY: `#N`,
   `owner/repo#N` and `…/issues/N` URLs, leaving out the ones after a closing keyword
   (`Closes`, `Fixes`, `Resolves` and their tenses), which name the PR's own issue, not a
   tracking one. Skip the check when the body shows the failures were fixed in this PR: a
   later run of the failing tests with `0 failed`, or a final `Tests:` line with none. The
   check fails when no reference remains, or when the body names the failing tests one per
   line or bullet and any of those lines has none. For each remaining
   reference, run `gh issue view <N> --json state` (add `--repo owner/repo` when it names
   another repo): a closed issue doesn't track a failure that still happens.

Record findings:

- **Blocking [correctness] — Test integrity violation** when a skip marker, deletion,
  lowered threshold, or bypass flag is present without a PR-body justification.
  **Fix:** Restore the test or document in the PR body which tests/thresholds were
  degraded and why.

- **Blocking [correctness] — Implementation skew toward test input** when an
  implementation branch appears designed to satisfy a specific test input rather than
  a general contract, and the value appears in a test file. Raise as a question to the
  author if confident but the contract is ambiguous.
  **Fix:** Generalize the implementation, or explain in the PR body why this hardcoded
  path is the correct contract.

- **Non-blocking [correctness] — Possible implementation skew** for the same pattern
  when not confident (e.g., the value could be a legitimate domain constant). Raise as
  a question rather than a blocker.

- **Blocking [correctness] — Missing test-run summary** when the PR body has no
  `Tests: N passed, N skipped, N failed` line and no explicit statement that the
  project has no automated tests.
  **Fix:** Re-run the test command and paste the summary line into the PR body Testing
  section.

- **Non-blocking [correctness] — Failing test without an open tracking issue** when (7)
  fails or a cited issue is closed. Quote the `Tests:` line and name the uncited failure
  lines or the closed issue. It stays non-blocking (ADR-144): on dev-env#1448's corpus of
  85 real PR bodies it fired on 24% of known-good bodies, which is too many false positives
  to block (ADR-168 §6). dev-env#1450 rewords the clauses responsible and re-measures.
  **Fix:** Fix the failure in this PR, or file an issue for it (or find the open one) and
  cite it by number on the failure's line in the PR body.

- **Non-blocking [maintainability] — Unexplained skipped tests** when the summary line
  shows a non-zero skipped count but the PR body does not justify each skip.

If the diff touches no test files, no implementation code, and no test configuration,
note "No test-affecting changes — integrity gate not applicable." and proceed.

Proceed to Step 2f.

---

## Step 2f — ADR-Warrant Check

Applies to PR_URL mode only. Skip if DIFF_MODE is true.

Using the diff already fetched in Step 2, apply ADR-011's four criteria to determine whether this
PR's changes warrant a new or amended Architectural Decision Record:

1. Touches a rule, hook, skill, or settings value documented under `claude/` (e.g.
   `claude/CLAUDE.md`, `claude/settings.json`, `claude/scripts/**`, `claude/skills/**`,
   `claude/routines/**`, `claude/hooks/**`).
2. Introduces or restructures a directory under `claude/`.
3. Establishes or changes a workflow rule that other CLAUDE.md files reference.
4. The rationale for this change would be hard to recover from `git log` alone six months later.

If none of the four criteria apply, note "ADR-warrant check: not warranted — no qualifying
criteria met." and record `not-warranted` for the Step 8 marker.

If any criterion applies, check whether the diff already includes a new or amended file under
`docs/adr/` (or, for a project without its own `docs/adr/`, the project's established ADR
location per its CLAUDE.md) plus a corresponding `docs/adr/INDEX.md` entry for a new file (an
amendment to an existing ADR — e.g. a dated addendum — does not need a new INDEX.md row, since the
ADR's title, number, and date don't change). If a qualifying ADR is present in this diff, or the PR
body cites a prior PR number that already covers the decision, note "ADR-warrant check: written —
see `docs/adr/<NNN>-<slug>.md`" (or the cited PR number) and record `written` for the Step 8
marker.

**What counts as a qualifying citation.** A cited prior PR does not need to cover the literal
identical decision — it satisfies `written` if it establishes precedent for the same *class* of
change (same file/section, same category of rule) **and** the current PR body explicitly states
why that precedent applies here. A citation that shares only surface similarity (e.g., the same
file touched, but a different category of rule, or no stated reasoning connecting the two) does
not qualify — treat the criterion as unmet and record `missing` instead. See ADR-083's 2026-07-09
addendum for the motivating incident and full rationale.

If a criterion applies and no qualifying ADR is present in the diff and no prior-PR citation
appears in the PR body, record a blocking `[documentation]` finding to include in the Step 6
output (format mirrors Step 2b's finding block) and record `missing` for the Step 8 marker:

> **[documentation]** Missing ADR for a qualifying change
> This PR [touches a rule/hook/skill/settings under `claude/` | introduces or restructures a
> `claude/` directory | establishes/changes a workflow rule other CLAUDE.md files reference | has
> rationale that would be hard to recover from `git log` alone] (ADR-011 criterion `<N>`), but no
> new or amended ADR appears in this diff, and the PR body cites no prior PR that already covers
> the decision.
> **Fix:** Add a `docs/adr/<NNN>-<slug>.md` (or the project's equivalent) recording the decision
> and its rationale, plus a `docs/adr/INDEX.md` entry, per ADR-011.

The outcome (`written` / `not-warranted` / `missing`) is recorded regardless of which branch was
taken above — the Step 8 marker field is always emitted, never left implicit.

Proceed to Step 2g.

---

## Step 2g — Acceptance-Criteria Verification

Applies to PR_URL mode only. Skip it if DIFF_MODE is true: a pasted diff has no linked issue, and
nothing is posted in that mode. Emit no marker or finding, and note "DIFF_MODE: acceptance
criteria not checked."

**Severity of `not met`: blocking.** Recalibrated on 2026-11-06; see *Calibration* below. To demote
it, change this line to `non-blocking` and record why in ADR-153 → *Calibration*.

Checks the diff against each linked issue's acceptance criteria, one criterion at a time.

**Read the shared schema first.** It defines extraction, the table, the status values, the
deferral and admission rules, and the marker, and Switchyard parses the same output, so follow
it exactly. Read it in this order:
1. `~/.claude/templates/acceptance-evidence.md`.
2. If that path can't be read (the junction may be missing on a machine):
   `gh api "repos/brownm09/dev-env/contents/claude/templates/acceptance-evidence.md" -H "Accept: application/vnd.github.raw"`.
3. If both fail, **stop the review and report it.** Don't improvise the rules: the schema's
   deferral and admission rules are what calibration measured.

Decision record: [ADR-153](../../../docs/adr/153-acceptance-criteria-filing-and-verification.md).

1. **Find the linked issues and extract their criteria,** per schema §1. Get the linked issues
   from `gh pr view "<PR_URL>" --json closingIssuesReferences`, not from a body regex. Read
   each issue with `gh issue view <N> --repo <owner>/<repo> --json title,body`. **A failed read
   stops the review and is reported as a tool error.** It never becomes outcome `no-issue`.
   Record each issue's outcome: `parsed`, `exempt`, `none`, `empty`, or (no linked issues)
   `no-issue`.
2. **Assert the extraction is non-empty before judging anything.** For any outcome other than
   `parsed`, there is nothing to verify, so record the finding in step 5 and move on. Never emit
   an empty table, and never count a zero-row result as a pass.
3. **Judge each criterion** by applying schema §2 in full: the status definitions, the deferral
   and admission rules with their precedence, and the all-`not verifiable` rule. Sub-items
   (schema §1.4) are part of their criterion. Evidence may come from:
   - DIFF,
   - PR_BODY, including its Testing section and test-summary line,
   - PR and issue comments made up to the merge,
   - any issue cited as a linked follow-up, read in full with its comments (schema §2 says what
     qualifies),
   - other PRs that cross-reference a linked issue, in any repo (schema §2 rule 9),
   - the PR's CI checks (`gh pr view --json statusCheckRollup`),
   - files on the head ref, read via the Step 2b API form.

   A box ticked in the issue is a claim, not evidence.
4. **Build one block per linked issue,** exactly as in schema §2: the heading, the `Issue:` line,
   the table with the criterion text verbatim, and the §3 marker.
5. **Record findings** to include in Step 6:
   - **[correctness] — Acceptance criterion not met**, one per `not met` row, naming the row
     number and what is missing. It is Blocking or Non-Blocking according to the severity line
     above.
     **Fix:** Implement the criterion in this PR, or amend the issue to defer it explicitly to a
     linked follow-up that names the criterion as its own work (the row then becomes
     `not verifiable`). Under the global fix-everything rule, "filed #N" alone is not a valid
     disposition for this finding, because filing a follow-up *is* the deferral, and the issue must
     say so.
   - **Non-blocking [documentation] — Acceptance criterion not verifiable from the PR**, one per
     `not verifiable` row that has no linked follow-up or named post-merge check.
     **Suggestion:** State in the PR body how and when it will be verified, or rewrite the
     criterion so it names a check (schema §4).
   - **Non-blocking [documentation] — No acceptance criteria found** for outcomes `none`,
     `empty`, or `no-issue`. Say which one. The report states plainly that no criterion was
     verified; it is never a pass. Outcome `exempt` produces no finding.
     **Suggestion:** Add a `## Acceptance criteria` checklist of verifiable items to the linked
     issue, or an `Exempt: <reason>` line (global `claude/CLAUDE.md` → Git Workflow). If the PR
     has no linked issue, link it with `Closes #N`.
6. **Emit** each issue's block in Step 8, whatever the outcome.
7. **Design record** (global `claude/CLAUDE.md` → Git Workflow; skeleton and labels in
   `~/.claude/templates/design-record.md`; [ADR-172](../../../docs/adr/172-design-record-on-the-ticket.md)).
   For the same linked issues, run the presence check:

   ```bash
   py -3 ~/.claude/scripts/design-record-check.py --repo <owner>/<repo> <N> [<N>...]
   ```

   It prints one line per issue. Exit 1 is a failed read: report it as a tool error, as in step 1.
   Then record findings for Step 6, all **non-blocking**, since the check is uncalibrated for
   blocking (ADR-144) and drift is a model's judgement:
   - **[documentation] — Design record missing or incomplete**, one per issue whose line reads
     `none`, `empty` or `incomplete`, quoting the line. `exempt` and `complete` produce no finding.
     **Suggestion:** add or complete the `## Design record` in the issue description from the plan,
     or write `Exempt: <reason>` when the work makes no design decision.
   - **[maintainability] — Design drift**, one per place where the diff contradicts a record that
     exists (`complete` or `incomplete`): it builds an alternative the record rejected, drops or
     reverses a stated tradeoff, or makes a design decision the record doesn't mention. Read the
     record in full against DIFF and name the record line and the hunk. An `Amended` line that
     covers the change is not drift.
     **Suggestion:** if the design changed on purpose, amend the record (`Amended YYYY-MM-DD: <what
     and why>`); otherwise change the code to match it.

   Step 8's Design decisions section is built from the record, so read it once here and keep it for
   Step 8.

**Calibration.** The severity line above is `blocking` because blind scoring on known-good and
known-bad merged PRs measured no false blocks after round 3 fixed the one found earlier. That fix
is in-sample. The corpus, the hit rates, the known misses, and what the figures do and don't show
are in ADR-153 → *Calibration*. If a false block is observed (a PR
that did meet its criteria), record it there and change the severity line until the step is
recalibrated (Pass 3 Gate calibration, ADR-144).

Proceed to Step 2h.

---

## Step 2h — Competing-PR check

Applies to PR_URL mode only. Skip it if DIFF_MODE is true: a pasted diff has no linked issue.
Note "DIFF_MODE: competing PRs not checked."

A PR that another PR already superseded is not worth reviewing, and merging it can silently
revert the other PR's decision. Look before analysis, not after.

1. **Other PRs that close the same issue.** For each issue number N in `closingIssuesReferences`
   (fetched in Step 2g), list the candidate PRs, open or merged:

   ```bash
   gh pr list --repo <OWNER>/<REPO> --search "<N>" --state all --json number,title,state,mergedAt
   ```

   Add `--limit 100` when the repo is busy: the default is 30 results.

   The search also matches N as plain text, and this output carries no body, so read each
   candidate other than this PR: `gh pr view <M> --repo <OWNER>/<REPO> --json closingIssuesReferences,body`.
   A **competitor** is a PR whose own `closingIssuesReferences` includes N, or whose body has a
   `Closes`, `Fixes` or `Resolves` line naming N. A PR that only mentions N (a "filed #N" or
   "follow-up in #N" line, a sibling PR of a multi-PR initiative) is not one. Closed, unmerged
   PRs are not competitors.
2. **ADR number collisions.** For each ADR file the diff adds (CHANGED_FILE_LIST entries with
   `changeType` `ADDED` under `docs/adr/`), take its number from the leading digits of the file
   name (`docs/adr/173-usability-evidence.md` is 173). Compare it with the ADR directory listing
   on the repository's default branch (`gh repo view <OWNER>/<REPO> --json defaultBranchRef --jq .defaultBranchRef.name`;
   `baseRefName` differs on a stacked PR),
   `gh api "repos/<OWNER>/<REPO>/contents/docs/adr?ref=<default-branch>" --jq '.[].name'`, and with
   the files every other open PR (not this one) adds: list them with
   `gh pr list --repo <OWNER>/<REPO> --state open --json number`, then run
   `gh pr diff <N> --name-only` on each, keeping only paths under `docs/adr/` whose number matches
   (a PR that edits an existing ADR with that number is not a collision: check its file's
   `changeType` with `gh pr view <N> --json files` when unsure). ADRs are numbered by hand, and two with the same number
   only fail validation once both are on one ref. A hit names the colliding file, and for an
   open PR the PR that adds it.

**On a hit, stop before Step 3 and ask.** Name the competing PR (or colliding file), whether it
merged or is open, and whether its diff overlaps this one (compare `gh pr diff <M> --name-only` with CHANGED_FILE_LIST). Put it to the user through
`AskUserQuestion`, as [ADR-125](../../../docs/adr/125-check-open-pr-before-implementing-issue.md)
describes, for a merged competitor and an open one alike. Options, in this order:
**Stop (Recommended)**, **Review anyway**. Continue only on **Review anyway**.

A declined answer, no response, or a non-interactive session (including one without
`AskUserQuestion`) stops, and the stop leaves a trail: unless `--no-comment` is set, post one
short PR comment saying the review stopped, which PR or file caused it, and that re-running
`/review` and choosing **Review anyway** overrides it. With `--no-comment`, print that message
instead. Never post a review marker for a stopped review.

No hit: proceed to Step 2i.

---

## Step 2i — Design sign-off classification

Applies to PR_URL mode only; skip it in DIFF_MODE. It runs here, once, for both analysis paths.

Which changes need the user's sign-off is defined in one place: the global `claude/CLAUDE.md` →
Git Workflow, the "Design and UI/UX PRs wait for the user's sign-off" rule
([ADR-170](../../../docs/adr/170-design-sign-off-before-merge.md)). Read it from there rather than
from memory. Judge the DIFF against it, counting any change Step 2f found ADR-warranted as
architecture or design. Report one non-blocking `maintainability` finding when DESIGN_SIGNOFF is
`missing`, or when it is `no` but the diff makes such a change, naming the hunk. It stays
non-blocking: this is a model's judgement, uncalibrated (ADR-144).

**Usability evidence.** When DESIGN_SIGNOFF is `yes` (or this step found it should be), read
`~/.claude/templates/usability-evidence.md` and check PR_BODY's `## Usability evidence` section
against its sections 1-3 ([ADR-173](../../../docs/adr/173-usability-evidence.md)). This list is the
one place the gaps are defined. Report one
non-blocking `maintainability` finding per gap: the section is missing; it says `Not applicable`
though the diff changes what a person or session sees or does; it says `Not run`, naming the reason
(a disclosed gap, not a malformed section); it has no task table; its tester was
shown the code, design, issue or PR (for session-facing output, the text under test is the UI and
doesn't count); its tasks name the controls to use instead of the user's goals;
a reported problem, or a hesitation or wrong turn judged real, has no disposition; a problem is
`accepted` though it stopped a task, cost a wrong action, loses or writes something, or comes from
a `fail` or `partial` accessibility check; a web page has no
accessibility table; there is no **Try it yourself** line; or the commit it tested is older than a later change in the
diff to what the user sees. Non-blocking for the same reason as above.

**Screenshots.** When DESIGN_SIGNOFF is `yes`, the diff changes what a person sees in a browser or
app window, and a sign-off readout (a comment carrying `<!-- design-signoff-readout: sha=`) exists
for the head commit, report one non-blocking `maintainability` finding if that readout has no
`## Screenshots` section, or has one with no image and no line saying why (`/signoff` Step 2b,
dev-env#1525). Before any readout exists there is nothing to check: `/signoff` takes them.

Proceed to Step 3.

---

## Step 3 — Decide analysis path

**DIFF_SIZE ≤ 400 lines or FOCUS is set:** Proceed to Step 4 (single-pass analysis).

**DIFF_SIZE > 400 lines and FOCUS is not set:** Proceed to Step 5 (parallel subagent analysis).

---

## Step 4 — Single-pass analysis

Read the DIFF in full. For each changed file, identify its intent (what is this change trying
to do?) before looking for problems.

For every substantive finding, answer all four questions:
1. **What** — a factual description of what the code does
2. **Why it matters here** — the consequence in this specific codebase/context, not in the abstract
3. **Category** — one of: correctness | security | reliability | documentation | performance | maintainability | style
4. **What to do** — a concrete action the author can take

Report every substantive finding — do not cap. Quality discipline comes from the four-question
gate above (what / why here / category / what to do), not from a count limit. A finding that
cannot meet all four questions should be dropped or downgraded; one that can meet them belongs
in the report regardless of how many others are already listed.

**Scope-of-change check** (global `claude/CLAUDE.md` → Code Quality → *Scope of a change*,
[ADR-149](../../../docs/adr/149-scope-of-a-change-rules.md)). Judge scope against the PR's
**stated purpose**: PR_TITLE, PR_BODY, and LINKED_ISSUE (from Step 2). Look for:
- **Out-of-scope hunks:** a changed line that doesn't trace to the stated purpose, such as reformatting,
  re-commenting, a nearby refactor, or deleting pre-existing dead code. Point to the hunk and
  suggest reverting it or moving it to its own issue and PR.
- **Speculative code:** an option, flag, parameter, or branch no caller uses, an abstraction with a
  single caller, or handling for an error that cannot happen. Name the simpler shape.

Report these as non-blocking `maintainability` findings through the same four-question gate. A
hunk the PR body explicitly justifies is not a finding.

Proceed to Step 6.

---

## Step 5 — Parallel subagent analysis (large diffs only)

Spawn two subagents in parallel using the Agent tool with `model: "opus"`. Pass each the full DIFF and PR context.

**Subagent A — Correctness & Security:**

> You are reviewing a code diff for correctness and security issues only.
> PR: "<PR_TITLE>"
> PR description: "<PR_BODY>"
> Diff:
> <DIFF>
>
> For each finding, answer: (1) what the code does, (2) why it matters in this context,
> (3) whether it is correctness or security, (4) what the author should do.
> Report every substantive finding that meets the four-question gate (category is pre-restricted to {correctness, security} for this pass — discard any finding outside those two categories; the other subagent will surface them). Do not cap. Do not comment on style, performance, or maintainability.
> Format each finding as:
> **[correctness|security]** <file>:<line> — <what> / <why here> / <what to do>

**Subagent B — Reliability, Performance & Maintainability:**

> You are reviewing a code diff for reliability, performance, and maintainability issues only.
> PR: "<PR_TITLE>"
> PR description: "<PR_BODY>"
> Linked issue: "<LINKED_ISSUE>"
> Diff:
> <DIFF>
>
> For each finding, answer: (1) what the code does, (2) why it matters in this context,
> (3) whether it is reliability, performance, or maintainability, (4) what the author should do.
> Report every substantive finding that meets the four-question gate (category is pre-restricted to {reliability, performance, maintainability} for this pass — discard any finding outside those three categories; the other subagent will surface them). Do not cap. Do not comment on correctness, security, or style.
> Under maintainability, also flag (a) hunks that don't trace to the PR's stated purpose (its title, description, and linked issue), such as reformatting, re-commenting, nearby refactors, or deleted pre-existing dead code, unless the PR body justifies them, and (b) speculative code: unused options or parameters, single-caller abstractions, or handling for errors that cannot happen.
> Format each finding as:
> **[reliability|performance|maintainability]** <file>:<line> — <what> / <why here> / <what to do>

Wait for both subagents to complete, then merge their findings. If the same issue is surfaced
by both, merge into one entry and use the higher-severity category.

Proceed to Step 6.

---

## Step 6 — Classify and structure findings

Assign each finding to one of four buckets:

**Blocking** (correctness | security | reliability | documentation):
- Incorrect behavior, crashes, data loss, race conditions
- Security vulnerabilities (injection, auth bypass, secrets in code, unsafe deserialization)
- Reliability failures (unhandled errors in critical paths, missing retries where required)
- Missing test coverage for a behavior change in a tested codebase
- Documentation gaps from Step 2b (skill/hook/script/routine changed without updating README.md or docs/REFERENCE.md)
- Documentation gaps from Step 2c (README exists at a relevant directory level and warrants an update, but was not changed in this PR)
- ADR-warrant gaps from Step 2f (a qualifying change per ADR-011's four criteria, with no ADR present in the diff and no prior-PR citation in the PR body)
- Acceptance criteria marked `not met` in Step 2g, while its severity line reads `blocking`

**Non-Blocking** (performance | maintainability | documentation):
- Performance concerns that do not affect correctness
- Code that works but will be hard to extend, test, or debug
- Scope-of-change findings from Step 4 / Subagent B (out-of-scope hunks, speculative code)
- Step 2c suggestion to create a README where none exists
- Step 2g `not verifiable` rows with no stated verification path, and a missing or empty criteria section
- Step 2g item 7: a missing or incomplete design record, and design drift

**Questions for Author:**
- Only for ambiguities where intent is genuinely unclear — frame as a question, not a criticism.
- Every question must include three parts:
  1. **Question** — the question itself, phrased so the author can answer yes/no or pick an option.
  2. **Context** — what you saw in the diff or surrounding code that made the intent unclear (file, line, the specific shape of the ambiguity). Without this the author cannot tell whether you misread the change or spotted a real gap.
  3. **Tradeoffs** — the realistic alternatives you considered and what each implies for this codebase (behavior, callers, future maintenance, performance, etc.). Two or three alternatives is typical.
- Depth of Context and Tradeoffs follows AUTHOR_LEVEL, mirroring Step 7:
  - **junior:** Spell out *why* each alternative matters (callers affected, type-system impact, future-maintenance cost) in 2–3 sentences per alternative. Context should explicitly name the class of concern (e.g., "this is a null-safety question — the caller pattern determines whether `None` is a safe return").
  - **mid (default):** One sentence per alternative covering the primary implication. Context cites file:line and the specific shape of the ambiguity.
  - **senior:** Condense to a single comparative clause where possible ("raise vs. sentinel — raise integrates with the existing middleware; sentinel is a new pattern"). Context is one sentence. Drop background; assume the author can derive implications from the alternative itself.
- A question that cannot supply Context and Tradeoffs is not yet a review question — either resolve it by reading more of the code, or convert it to a non-blocking finding with a concrete suggestion.
- Example shape:
  > **Question:** Is the `None` return in `parse_user(payload)` intentional, or should it raise?
  > **Context:** `parse_user` in [`api/users.py:42`](api/users.py:42) returns `None` when `payload["id"]` is missing, but every existing caller in `api/handlers/` immediately dereferences `.id` on the result, which will `AttributeError` instead of producing a 400.
  > **Tradeoffs:** (a) Raise `ValidationError` — callers get a typed exception they already handle in the request middleware, but any non-HTTP caller (e.g., the batch importer) has to add a try/except. (b) Keep returning `None` and fix each caller to check — preserves the current type signature but spreads the null check across ~8 sites. (c) Return a sentinel `INVALID_USER` — avoids both, but is a new pattern in this codebase.

**Style** (only if STYLE=true):
- Naming, formatting, comment quality
- Always non-blocking, always grouped (not itemized per line)
- Skip entirely if STYLE=false

---

## Step 7 — Apply AUTHOR_LEVEL tone

Adjust explanation depth based on AUTHOR_LEVEL:

**junior:** Include the "why it matters here" reasoning in full. For security/correctness issues,
briefly explain the class of problem (e.g., "SQL injection occurs when user input is interpolated
directly into a query string..."). Suggest a concrete fix, not just a direction.

**mid (default):** State the problem and its consequence. Suggest direction, not the full fix.

**senior:** State the problem. Skip background explanations. Omit "consider" hedging — be direct.

---

## Step 8 — Emit the review

```
## Review: <PR_TITLE>

### Summary
<1 paragraph: overall readiness — merge / merge with minor changes / needs revision.
Name the single highest-severity finding. If DIFF_SIZE > 400, note whether the PR
is appropriately scoped or should be split.>

---

### Design decisions
<Include when DESIGN_SIGNOFF is `yes`, or when Step 2i found that it should be. Written for the
user, who signs off with `/signoff` (ADR-170): plain words, no jargon they'd need to look up.>

**Driving attributes:** <the 2-3 qualities this change is mainly about, e.g. usability of the
approval step, reliability of a gate.>

#### 1. <the decision, in a few words>
- **Problem (from the ticket):** <the problem in the linked issue this decision solves>
- **Decision:** <what the change does about it>
- **Alternatives rejected:** <each alternative, and why it lost>
- **Tradeoff:** improves <quality>; costs <quality>.
- **Why it's acceptable:** <reason>
- **What would make it wrong:** <the condition that would reverse it>

<One numbered entry per decision the change makes in solving the problems the linked issue raises,
taken from the linked issue's `## Design record` (Step 2g item 7) and the PR body, and checked
against the diff. Where Step 2g found drift, the entry describes what the diff does and says it
departs from the record. Every problem
the issue raises gets at least one entry. Link a primary source for the principle behind an entry
where one exists. If the change makes no real design decision, say so in one line.>

---

### Acceptance criteria evidence

Issue: <full issue URL>

| # | Criterion | Evidence | Status |
|---|---|---|---|

<!-- acceptance-criteria: issue=<N> outcome=parsed total=<N> met=<N> not_met=<N> not_verifiable=<N> -->

<One block per linked issue, from Step 2g, in the exact form of shared schema §2-§3
(`~/.claude/templates/acceptance-evidence.md`). Omit the section in DIFF_MODE.>

---

### Blocking Findings
<For each finding — omit section header if no blocking findings>

**[category]** `<file>:<line>`
<What the code does.>
<Why it matters in this specific context.>
**Fix:** <Concrete action.>

---

### Non-Blocking Findings
<For each finding — omit section header if no non-blocking findings. Non-blocking
does NOT mean optional: per ADR-028 every finding here must be fixed-in-PR or
filed-and-linked before merge (see Findings Disposition below). Do not soften a
finding with "not worth it" / "leave as-is" — if it does not meet the fix-or-file
bar, drop it instead of recording it.>

**[category]** `<file>:<line>`
<What the code does.>
<Why it matters here — or why it will matter later.>
**Suggestion:** <Direction for improvement.>

---

### Questions for Author
<For each question — omit section header if no questions. Separate adjacent questions with a `---` rule so the three labeled lines per question stay visually distinct.>

**Question:** <The question itself.>
**Context:** <What in the diff or surrounding code made the intent unclear. Cite file:line.>
**Tradeoffs:** <The realistic alternatives and what each implies for this codebase. One sentence per alternative; two or three alternatives is typical.>

---

<!-- Next question, if any, follows the rule above. -->

---

### Style Notes
<Grouped, not itemized. One short paragraph per concern.>
<Omit section if STYLE=false or no style findings.>

---

### Findings Disposition
<Include whenever there is at least one Blocking or Non-Blocking finding. Per
ADR-028, each must be fixed in this PR or filed as a tracked issue and linked
before merge — none may be left "as-is". Before `gh pr merge` the author records
each finding's disposition (fixed in <sha> | filed #N) in a "Review findings
disposition" section of the PR body; the `pre-merge-findings-gate` hook blocks the
merge until that disposition exists (ADR-039).>

---

*Reviewed by `<your model ID>` via Claude Code*

<!-- review-findings: blocking=<B> non_blocking=<NB> -->
<!-- premerge-checkpoints: adr_warrant=<written|not-warranted|missing> doc_reconciliation=<updated|not-applicable|missing> -->
```

**Always emit one `<!-- acceptance-criteria: ... -->` marker per linked issue,** at the end of
that issue's block in the *Acceptance criteria evidence* section. Its format is defined in
shared schema §3. Each `not met` finding is also counted in `blocking` or `non_blocking`,
according to Step 2g's severity line. The findings gate (ADR-039) requires a recorded disposition
for every finding, whichever bucket it is in.

**Always emit the trailing `<!-- review-findings: blocking=<B> non_blocking=<NB> -->`
marker** as the first of the two trailing marker lines, substituting the actual counts (e.g.
`blocking=0 non_blocking=2`; use `0 0` for a clean review). The merge-gate hook
parses this marker to decide whether a disposition is required, so it must be
present and accurate in every posted review.

**Always emit the trailing `<!-- premerge-checkpoints: adr_warrant=... doc_reconciliation=... -->`
marker** immediately below the review-findings marker, on its own line, inside the same code
fence — never as a separate trailing paragraph outside the block, since Step 9 posts this block
verbatim as a single PR comment and the `pre-auto-merge-checkpoint-gate` hook (ADR-083) requires
both markers to land in that same comment. Emit it regardless of whether the author intends to
use `gh pr merge --auto` — `/review` cannot know that in advance, and emitting it unconditionally
is what makes retroactive `--auto` use possible on any previously reviewed PR. Substitute:
- `adr_warrant=written` when Step 2f found a qualifying ADR in the diff (or a cited prior PR),
  `adr_warrant=not-warranted` when Step 2f found no qualifying criteria, or `adr_warrant=missing`
  when a criterion applied and no ADR/citation was found.
- `doc_reconciliation=updated` when Step 2b found the required README.md/docs/REFERENCE.md
  changes present, `doc_reconciliation=not-applicable` when Step 2b's paths weren't touched (or
  the repo has no Documentation Maintenance table), or `doc_reconciliation=missing` when Step 2b
  recorded a blocking documentation gap.

`missing` on either field is a deliberate, hook-recognized non-passing state — not an omission —
so the marker's presence-vs-content distinction stays visible to a human reading the comment.
`pre-auto-merge-checkpoint-gate.py` treats only `written`/`not-warranted` and
`updated`/`not-applicable` as "evaluated"; `missing` on either field blocks `gh pr merge --auto`
while leaving plain `gh pr merge` completely unaffected.

---

## Step 9 — Post comment (skipped only if --no-comment)

Step 8 always emits the review to the terminal. If **POST_COMMENT=true** and **PR_URL** is set,
also post it as a PR comment and apply the `reviewed-by-claude` label so both are always present.

Write the review output to a temp file to avoid shell-quoting issues with backticks and
special characters, then post it. **Write the file with the Write tool, never a heredoc** — a
review body is exactly the prose that breaks shell quoting (backticks around identifiers,
apostrophes, code fences), which is the shell-quoting issue this step exists to avoid; routing it
through a heredoc reintroduces it rather than sidestepping it. `claude/CLAUDE.md` → Authoring File
Content, [ADR-138](../../../docs/adr/138-shell-content-write-guard.md);
`pre-tool-use-shell-content-write-guard.py` blocks the heredoc form.

First pick a unique path (Bash, so `$$` still supplies the uniqueness):

```bash
echo "C:/Users/brown/.claude/scratch/review_comment_$$.md"
```

Then **Write** the full Step 8 review output to that path, and post it:

```bash
gh pr comment "<PR_URL>" --body-file "<the path from above>"
gh pr edit "<PR_URL>" --add-label "reviewed-by-claude"
rm -f "<the path from above>"
```

If either `gh` command fails, report the error to the user and note that the review was
still emitted to the terminal.

Report: "Review posted as comment: <PR_URL>"

If POST_COMMENT is false (i.e., `--no-comment` was passed), or DIFF_MODE is true, skip this step.

---

## Notes

- "Why it matters here" is the hardest part and the most important. Do not substitute abstract
  principles ("this violates DRY") for contextual consequences ("this means the two copies of
  this logic can diverge silently").
- If the PR description is empty and the diff is ambiguous, include a Question asking the author
  to describe the intent — a missing description is itself a review finding.
- Do not comment on lines that a linter or formatter would catch if STYLE=false. Automation
  handles those; your job is everything automation misses.
- Signal discipline comes from the four-question gate (what / why here / category / what to do)
  and the "genuine ambiguity" gate on author questions — not from a finding count cap. A finding
  that meets the gate belongs in the report; one that does not should be dropped, not held back
  to stay under a number.
- **Follow-up / merge-readiness checks:** When verifying whether findings have been addressed on
  an existing PR, always fetch the remote branch first — never read files from the local working
  tree or current worktree. Protocol: `git fetch origin <headRefName>`, then read via
  `MSYS_NO_PATHCONV=1 git show origin/<headRefName>:<path>` (see the next note for why the
  prefix is not optional). The local tree may be stale or on a different branch, producing
  false "still outstanding" results.
  Before recommending merge, compare the PR head with the current default branch
  (`git fetch origin <default-branch>`, then `git log <head>..origin/<default-branch>`): a
  branch cut before a related merge can revert that merged work without a conflict.
- **Remote reads on Windows — `git show <ref>:<path>` mangles, silently.** Git-Bash/MSYS path
  conversion rewrites a `<ref>:<path>` argument into a single Windows-style token —
  `origin/main:.github/workflows/x.yml` becomes `origin\main;.github\workflows\x.yml` — and git
  then fails with `fatal: ambiguous argument`. It is **deterministic, not intermittent**: the
  trigger is a **leading-dot path segment** immediately after the `:`, independent of path depth
  (`origin/main:.gitignore` mangles; `origin/main:claude/skills/review/SKILL.md` does not).
  Quoting the argument does not help. Two consequences for this skill:

  1. **Never pair a remote read with `2>/dev/null`.** The suppressed `fatal:` leaves empty output
     that is indistinguishable from "the file is absent" or "the pattern is not present" — so the
     failure mode is a review that reports *clean*, not one that errors. This is the `2>/dev/null`
     prohibition in CLI Scripting Checklist item 5 of `claude/CLAUDE.md` (ADR-117).
  2. **Prefer the API form for absence checks.** Steps 2b and 2c read blobs via
     `gh api "repos/<HEAD_OWNER>/<HEAD_REPO>/contents/<path>?ref=<ref>" -H "Accept: application/vnd.github.raw"`,
     which never hands a `<ref>:<path>` argument to the shell and so cannot mangle, needs no prior
     `git fetch`, and works even when the reviewed repo is not the cwd. Where a local read is
     genuinely the right tool — diffing against a branch already fetched into this checkout —
     prefix `MSYS_NO_PATHCONV=1` and let stderr through.

  Reinforcing the second point: `git show` exits **128 for both** an absent path and an invalid
  ref, so its exit code alone cannot tell "file not in tree" from "ref never fetched" — only the
  stderr text can (`does not exist in` vs. `invalid object name`).

  **The API form has the same two-cases-one-code trap, one layer up** — do not let the fix
  recreate the bug. `Not Found (HTTP 404)` (the file is absent) and
  `No commit found for the ref … (HTTP 404)` (the ref does not resolve in the repo you asked)
  share a status code and differ only in message text. Matching on `(HTTP 404)` alone would
  record "wrong repo" as "file absent" — which is why Steps 2b/2c key on the message, and why
  they read from **HEAD_OWNER/HEAD_REPO** rather than the base repo parsed out of the PR URL.
  Origin: dev-env #602, #877 (ADR-120).
