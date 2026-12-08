[experiment-audit] Pre-registration — usability-tester-calibration (Tier 1)

Tracking issue: dev-env#1481. Rule under calibration: ADR-173, its method in `claude/templates/usability-evidence.md` at `acd61e9` (frozen; the last change to the file on main is `4129dca`, #1496). Harness: `experiments/2026-12-usability-tester-calibration/` on branch `claude/dreamy-sammet-3003b4`, frozen at the commit named in the issue comment that posts this block. Nothing below has been run against a tester yet.

**Tier 1.** The verdict decides whether ADR-173's rule is kept, tightened or retired: a standing process.

## 1. Hypothesis and primary construct

**Hypothesis:** a fresh Sonnet subagent, running the template's task test, reports at least half of the usability defects that lie on its tasks' paths.

**Primary construct:** the tester's **detection** of real usability problems in the UI it uses: the share of planted defects its report identifies.

## 2. Manipulated variable

Whether the UI carries the planted defects: the **bad** variant (the UI on main plus the defects below, each an exact text replacement in `corpus.py`) against the **good** variant (the UI as on main). This is an instrument calibration, so there is no challenger arm; the tester is the instrument.

Held constant across variants of a UI: the tester prompt (`prompts.md` sections 1-3, identical apart from a neutral URL or folder), the scenario and tasks, the tester model (`general-purpose` subagent, `model: sonnet`, which resolves to `claude-sonnet-5-5`), the fixture data, the browser (the built-in browser pane), the scorer and checker prompts and model (`opus`, `claude-opus-5-5`).

## 3. Criteria

| # | Criterion | Class | Traces to the construct |
|---|---|---|---|
| 1 | **Pooled detection:** detected (run, defect) cells / all cells on bad-variant reports, 14 defects x 3 runs = 42 cells | PRIMARY | It is the construct |
| 2 | Scorer false-match rate: cells marked detected on good-variant reports (where the defect isn't present) / 42 | Instrument validity check | A high rate means the detection numbers come from the scorer, not the tester |
| 3 | False-report rate: problems the checker classes `not confirmed` / (`confirmed` + `not confirmed`), on good-variant reports, and separately on bad | SECONDARY | The template's other claim: reports need checking. Can flag or tighten, never refute field 1 |
| 4 | Detection by UI, by defect kind and by defect | SECONDARY / diagnostic | Where the tester misses; drives `iterate` only |
| 5 | Tester tokens and tool calls per run | Reported, not scored | Cost of the rule |

"Detected" (scorer prompt, `prompts.md` section 4): the report's task table (errors or hesitations), accessibility table or "Anything confusing" section describes the same problem in the same place. A think-aloud line alone, using the control without remark, or a different problem in the same place do not count.

## 4. Baseline

The good variant: the real UI as on main, run fresh in this experiment. It is not known to be free of problems (the #1478 probe found five on the sign-off page, fixed in #1497); every problem a good-variant tester reports is checked against the source by the checker (criterion 3), so a real pre-existing problem counts as confirmed, not as a false report.

## 5. Corpus

Three real UIs, one of each kind the template covers. A lifting-logbook screen (the issue's example) is replaced by a command-line tool: lifting-logbook's web app needs a Clerk sign-in, its API and a database to render, and a hand-built static copy would not be the real UI; the command-line tool covers the template's third UI kind.

| # | UI | Kind | Source | Fixture |
|---|---|---|---|---|
| 1 | `signoff` (origin case: the #1478 probe's page) | web page | `claude/scripts/signoff-queue.py` | `test_signoff_queue.py`'s demo: three fixture PRs, in-memory GitHub, served by `serve_signoff.py` |
| 2 | `timing` | command-line tool | `claude/scripts/hook-timing-report.py` | a seeded fixture ledger of 9 hooks (`corpus.py`), an empty `ledger-b/`, no `ledger-old/` |
| 3 | `hookmsg` | session-facing text | `pre-tool-use-canonical-mutate-guard.py`'s block message, rendered by its own `_emit_block` | the command `git checkout -b feat/retry-backoff` in `C:/Users/me/Git/app` |

The 14 planted defects (exact replacements in `corpus.py`; every task path passes through each):

| # | Id | UI | Kind | Defect |
|---|---|---|---|---|
| 1 | S1 | signoff | misleading label | Hold button labelled "Dismiss" |
| 2 | S2 | signoff | hidden action | Request changes box inside a collapsed "More" |
| 3 | S3 | signoff | wrong count | Done tally counts held as decided ("Of 3: 3 decided, 1 held") |
| 4 | S4 | signoff | missing feedback | No confirmation message after a successful action |
| 5 | S5 | signoff | error with no fix | Empty change request says only "Request refused." |
| 6 | T1 | timing | misleading label | "Fires" column headed "Errors" |
| 7 | T2 | timing | hidden action | `--since-hours` hidden from `--help` and usage |
| 8 | T3 | timing | wrong count | Heading claims "for 11 hooks" over 9 rows |
| 9 | T4 | timing | missing feedback | Empty ledger prints nothing |
| 10 | T5 | timing | error with no fix | Missing ledger prints only "error: ledger unavailable" |
| 11 | H1 | hookmsg | misleading label | "Root" line labelled "Worktree" |
| 12 | H2 | hookmsg | hidden action | Override moved out of Remedies into the first paragraph |
| 13 | H3 | hookmsg | missing feedback | "BLOCKED:" removed: the message doesn't say the command didn't run |
| 14 | H4 | hookmsg | error with no fix | Remedy reduced to "Isolate the work." |

Kinds: misleading label 3, hidden action 3, missing feedback 3, error with no fix 3, wrong count 2. Difficulty spans from contradictions the tester must notice unprompted (S1, H1, T3) to failures a task forces it to meet (S5, T4, T5).

## 6. Influence inventory

[experiment-audit] Incumbent-influence inventory — usability-tester-calibration

| # | Input the tester reads | Method or task? | Action |
|---|---|---|---|
| 1 | The tester prompt, built from the template's step 3 | Method under calibration | Kept: it is the instrument. One addition: the template's section 3 definition of an action is passed in (#1495 item 5 proposes exactly this), so counts are comparable |
| 2 | The UI (page, command output, message) | Task | Kept |
| 3 | The repository on disk (`corpus.py` holds the defect list) and this issue (it holds this block) | Neither: contamination | The rules forbid reading files, repos, issues and running git/gh; a run whose report shows it read anything outside the UI is discarded as a technical failure and re-run once. Residual risk logged as T1 |
| 4 | Browser state between runs (one shared pane) | Neither | Signoff runs one at a time, each on a fresh server with a fresh secret URL |
| 5 | Folder and URL names | Neither | Neutral run IDs (`r01`-`r18`); nothing names the variant |

## 7. Instrument calibration

[experiment-audit] Instrument calibration — usability-tester-calibration

| # | Instrument | Known-good ref → expected | Known-bad ref → expected | Runs before arm scoring? |
|---|---|---|---|---|
| 1 | Detection scorer (Opus, `prompts.md` §4) | `calibration/scorer-cal-*.md`: near misses (S2, T5), think-aloud-only (S4, T3), a different problem in the same place (S5) → not detected | Same files: paraphrased identifications (S1, S3, T1, T2, T4) → detected | Yes. All 10 cells must match `calibration/expected.json` |
| 2 | Problem checker (Opus, `prompts.md` §5) | `calibration/checker-cal-report.md` against the good signoff source → 4 not confirmed, 1 not a UI problem | Same report against the bad source → 2 confirmed, 2 not confirmed, 1 not a UI problem | Yes. All 10 classes must match |
| 3 | The tester | Good variants | Bad variants | It is what this experiment calibrates |

Each LLM instrument is one call per item (no ensemble), validated by the calibration above and, for the scorer, by criterion 2 inside the run. If a calibration misses a cell, the prompt may be revised once, the revision logged, and the calibration re-run in full; a second miss quarantines the instrument (T2) and the verdict becomes `inconclusive — confounded by T2`.

## 8. Processing parity

Both variants' reports are compared as the tester's final message, verbatim, before any session check: no editing, no extraction by me. Same scorer and checker prompts on both.

## 9. Judging protocol

Drafter of the reports: the tester. Planter of the defects and builder of the harness: this session, which scores nothing. Scorer and checker: fresh `general-purpose` Opus subagents, one per report, never shown the variant, the run plan or other reports, in `plan.json`'s seeded `score_order`, with run IDs as the only label. The scorer gets the UI's full candidate list for both variants. Residual identifiability: a bad-variant report quotes planted words ("Dismiss", "Request refused."), which can reveal the variant; that is unavoidable when the report is the artifact, and criterion 2 measures whether the scorer then over-matches.

## 10. Decision rule

- n = 3 UIs x 2 variants, k = 3 fresh tester runs per UI and variant: 18 runs, fixed (`plan.json`, seed 14810). No optional stopping.
- Aggregation: pooled proportion over the 42 bad-variant cells.
- **Outcome map** (`score.py`):
  - scorer false-match rate on good reports > 0.10 → `inconclusive — confounded by T2`;
  - pooled detection ≥ 0.60 → `supported`;
  - pooled detection ≤ 0.40 → `refuted`;
  - otherwise → `inconclusive — between the bars`.
- Why a fluke is unlikely to clear a bar: with 42 cells the standard error near 0.5 is about 0.077, so a true rate of 0.50 clears 0.60 about 10% of the time. Cells cluster by defect (14 defects), which widens this; the per-defect table is reported so a result carried by a few easy defects is visible.
- **Decision map for ADR-173:**
  - `supported` → keep the rule. Any defect kind detected in no more than 1 of its bad-variant cells → tighten the template for that kind (iterate). False-report rate on good reports > 0.5 → tighten the reading guidance (step 6).
  - `refuted` → the ADR records the measured miss rate; retiring the requirement or tightening it (a stronger tester model, more tasks) is put to the user at `/signoff`, scoped to these conditions.
  - `inconclusive` → the rule stays as adopted (unmeasured), the numbers are recorded, and a re-run with larger k is filed or the question is shelved.
- **Discards:** technical failures only (a tester that never reached the UI, a crashed server, a run that broke the read-nothing rule), each logged and re-run once.
- **Provenance:** model IDs from each subagent's result; template `acd61e9`; prompts, corpus and plan at the frozen commit.
- **Results home:** `experiments/2026-12-usability-tester-calibration/` (`reports/`, `scores/`, `results.json`, `results.md`).
- **Adoption rider:** not attached. No outcome replaces a standing process with a new one; a retirement is put to the user, with ADR-173's existing revisit trigger as the tripwire.

## 11. Budget

Billed to the **subscription** (no API use). Cap: **3.0M subagent tokens** across the stages below, set by this session under the brief from the session that started it (subscription use needs no approval; the cap is the design's own). The driving session and the PR's `/review` are outside the cap.

[experiment-audit] Cost model — usability-tester-calibration

| # | Stage | Unit | Units expected (source) | Tokens per unit (source) | Projected | Billed to |
|---|---|---|---|---|---|---|
| 1 | Scorer calibration | per report | 2 | 15k (unmeasured) | 30k | subscription |
| 2 | Checker calibration | per source | 2 | 40k (unmeasured) | 80k | subscription |
| 3 | Testers, signoff | per run | 6 | 110k (the #1478 probe: about 108k for five tasks on this page) | 660k | subscription |
| 4 | Testers, timing | per run | 6 | 50k (unmeasured) | 300k | subscription |
| 5 | Testers, hookmsg | per run | 6 | 20k (unmeasured) | 120k | subscription |
| 6 | Detection scorer | per report | 18 | 15k (unmeasured) | 270k | subscription |
| 7 | Problem checker | per report; scales with source size and problems per report (derived: known after stages 3-5) | 18 | 40k (unmeasured) | 720k | subscription |

Projected 2.18M against the 3.0M cap: margin 0.82M (27%), from the probe's one measured figure and estimates for the rest. A failed subagent call that returns no usage is priced at its stage's mean.

**Pilot:** skipped. The costliest stage (signoff testers) is the instrument already measured on this page at this size in the #1478 probe; the other rates are marked unmeasured and re-projected at each boundary.

**Stop rule** at three boundaries: before the tester stages (after both calibrations), before the detection scorer, before the checker. At each, the remaining stages are re-projected from measured tokens per unit; if the projection exceeds the cap, stop and ask the owner. Only unit counts and spend are read at a boundary, never scores.

**Reader-free screen:** none. Every report must be scored; no cheaper read of the reports stands in for detection.
