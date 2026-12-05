# Calibrating `/review` Step 2e item 7 (failures without a tracking issue)

Tracking issue: [dev-env#1448](https://github.com/brownm09/dev-env/issues/1448). Rule under test: `claude/skills/review/SKILL.md` Step 2e item 7 as merged in `b6a64f7` ([#1449](https://github.com/brownm09/dev-env/pull/1449)), copied verbatim to [`item7-at-b6a64f7.md`](item7-at-b6a64f7.md). Design: [ADR-168 §6](../../docs/adr/168-tests-baseline-json-gate.md), under [ADR-144](../../docs/adr/144-gate-calibration-pass-3-dimension.md).

## Question

Can item 7's finding block a merge? Under ADR-144 that needs the check's hit rate on known-good bodies (it should stay quiet) and on known-bad bodies (it should fire), measured on real PR bodies.

## Corpus

1. **Search.** `gh pr list --search "failed in:body" --state merged --limit 1000` in `brownm09/dev-env` (377 bodies), `merickvaughn/lifting-logbook` (464) and `brownm09/career-playbook` (425), fetched 2026-12-05.
2. **Filter** (`filter.py`). Keep a body when any `Tests:` line shows a non-zero `N failed`: **85 bodies** (dev-env 41, lifting-logbook 38, career-playbook 6), merged 2026-05 to 2026-12.
3. **Issue states** (`refs.py`). Every `#N`, `owner/repo#N`, `/issues/N` and `/pull/N` reference resolved with `gh api repos/<repo>/issues/<N>` (345 references, 2 returned 404). A reference counts as open for a PR when `closed_at` is empty or later than the PR's `mergedAt`, because the review runs just before merge.
4. **Labels.** Three Sonnet agents, one per third of the corpus, read each body against ADR-167 only. They never saw item 7 or the script. They assigned exactly one label:

   | # | Label | Meaning | Count |
   |---|---|---|---|
   | 1 | `good-cited` | Every real failure is attributed to an issue open at merge | 41 |
   | 2 | `good-fixed` | The failures were fixed in the PR, and the final run is clean | 6 |
   | 3 | `good-not-a-run` | The failed count is not a failure of this PR, such as a red check of a new test against pre-fix code | 12 |
   | 4 | `bad-uncited` | At least one real failure is explained only in prose ("pre-existing", "flaky", "host contention") | 15 |
   | 5 | `bad-closed` | Failures are attributed only to an issue already closed at merge, or to a PR | 11 |

   Known-good means rows 1 to 3 (59 bodies), where the check should not fire. Known-bad means rows 4 and 5 (26 bodies), where it should.

## Instruments

- **Primary: item 7 as `/review` runs it.** Three Opus agents, one per third, were given `item7-at-b6a64f7.md` and told to apply it exactly as written, using the same issue states. They never saw the labels. Each recorded `fire`, `pass` or `n/a`, plus the clause that decided it. This is the real instrument: `/review` is an LLM reading that text.
- **Secondary: a literal regex reading** (`rule.py`, `run_rule.py`). It is reproducible, and it shows what the text says when read mechanically.

## Results

| # | Instrument | Known-good fired (false positives) | Known-bad fired (hits) |
|---|---|---|---|
| 1 | Item 7, applied by `/review`'s model | **14 / 59 (24%)**, and 14 / 41 (34%) of `good-cited` | **19 / 26 (73%)** |
| 2 | Literal regex reading | 22 / 59 (37%) | 16 / 26 (62%) |

Per-body results: [`corpus.md`](corpus.md), and [`results.json`](results.json) with the labeler's and the applier's one-line evidence. career-playbook is private, so its rows give the PR link and results but no text quoted from the body.

### Why the primary instrument errs

Each error traces to a clause of the text, not to the model misreading it:

1. **13 of the 14 false positives are the closed-reference clause.** "For each remaining reference ... a closed issue doesn't track a failure" covers every reference left in the body, so a failure line citing an open issue still fires when the body mentions any closed issue or merged PR elsewhere: background links, "Related", prior fixes. Examples: dev-env#1235, #1374, #1302; lifting-logbook#1419, #1567.
2. **The 14th false positive is the one-per-bullet clause** (lifting-logbook#1390). The citation sits on the paragraph above the bullets that name the failing tests, and the clause doesn't let it carry down.
3. **All 7 misses are the skip clause.** A final `Tests:` line showing `0 failed` skips the check even when that run is a different workspace or suite (lifting-logbook#1048, dev-env#1362), or a lone rerun of a flaky test that fixed nothing (dev-env#1333, #1316, #1312, #794; lifting-logbook#1604).
4. **The appliers disagreed on Jest-order summaries** (`Tests: 1 failed, 2483 passed, 2484 total`). One of the three counted only item 5's `N passed, N skipped, N failed` form, so lifting-logbook#1519 and #1451 came out `n/a`. Both were known-good, so this didn't change the rates, but on a known-bad body the same reading would miss.

### Sensitivity

Four known-bad labels are arguable as `good-fixed`, because a later green run exists: dev-env#1312, #1333, #1316 and lifting-logbook#1604. Relabeling them raises the hit rate to 19/22 (86%) and leaves the false-positive rate at 14/59. The decision below holds either way.

## Decision

**Item 7 stays non-blocking.** A gate that fires on a quarter of compliant PRs, and on a third of those that cite their failures properly, would block good work far more often than ADR-144 tolerates. Its threshold has no margin to report, because the worst known-good case fires. The errors all come from three clauses, so the fix is to reword them, not to drop the check. That rewording, and a re-measurement on PRs merged after this corpus, is [dev-env#1450](https://github.com/brownm09/dev-env/issues/1450). This corpus served as design data, so the new wording must be scored on held-out bodies.

## Limitations

- Each body has one labeler, with no second coder. The labelers' flagged judgment calls are listed in their evidence strings.
- Labeler and applier are both models. They were given separate prompts and never saw each other's output, but they share model biases.
- The corpus covers three repos whose PR bodies share one template, so rates elsewhere may differ.

## Reproducing

The raw bodies aren't committed, because career-playbook is private. To rebuild them, set `CAL_DATA` to a scratch directory and fetch the three lists there as `<owner>_<repo>.json` with `--json number,url,body,mergedAt`. Then run `filter.py`, `refs.py` and `chunks.py`. Labels (`labels{0,1,2}.json`) and applications (`apply{0,1,2}.json`) come from the exact agent prompts in [`prompts.md`](prompts.md), which also records the one re-prompt. After that, run `run_rule.py`, then `score.py -v` (printing each miss), then `make_corpus.py`.
