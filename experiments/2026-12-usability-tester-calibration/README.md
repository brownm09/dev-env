# Calibrating the fresh-agent usability tester (ADR-173)

Tracking issue: [dev-env#1481](https://github.com/brownm09/dev-env/issues/1481). Rule under calibration: [ADR-173](../../docs/adr/173-usability-evidence.md), whose method is `claude/templates/usability-evidence.md` at `acd61e9`. Pre-registration: [`preregistration.md`](preregistration.md), posted to the issue before any run ([comment](https://github.com/brownm09/dev-env/issues/1481#issuecomment-7500766337)). Results and verdict: [`results.md`](results.md).

## Question

The template has a fresh subagent use a finished UI and report what confused it. Before this run nobody knew how many real problems that tester misses, or how often its reports are false. This experiment plants known usability defects in real UIs and counts how many the tester reports.

## Files

| # | File | What it is |
|---|---|---|
| 1 | `corpus.py` | The three UIs and the 14 planted defects, each an exact text replacement on the real source; builds either variant into a folder |
| 2 | `serve_signoff.py` | Serves one variant of the sign-off queue page over its test file's demo fixture |
| 3 | `prompts.md` | The tester, scorer and checker prompts, frozen with the pre-registration |
| 4 | `render.py` | Fills the prompts' placeholders (added after the freeze; it changes no prompt's own text, though the `{source}` text it fills in differs in wording, see `results.md` deviation 6) |
| 5 | `plan.py`, `plan.json` | The seeded run plan: 18 runs, neutral IDs, run and scoring order |
| 6 | `calibration/` | Scorer and checker calibration fixtures, `expected.json` written before any call, and `results.json` |
| 7 | `reports/` | Each tester's final message, verbatim, copied from its transcript by script |
| 8 | `scores/` | The scorer's and checker's JSON per report |
| 9 | `score.py`, `results.json` | The pre-registered outcome computation and its output |
| 10 | `runs.json` | Per run: subagent, tokens, tool calls, time, and its tool-call audit |
| 11 | `stage-boundaries.md` | The stop-rule checks between stages |
| 12 | `collect/` | The scripts that copied each subagent's final message from its transcript (`extract.py`, `savejson.py`) and built `runs.json` (`build_runs.py`), with the token ledgers they read; added after the freeze, see `results.md` Gate 1 |
| 13 | `results.md` | Per-defect and per-run results, worst case, spend, and the `/experiment-audit verdict` gates |

## Result

Supported: the tester reported 41 of 42 defects planted on its tasks' paths (0.976, bar 0.60), and about one in eight problems it raised was false. ADR-173's rule is kept; see [`results.md`](results.md).

## Instruments

Two instruments score the reports, and both were calibrated before any real report was scored. The detection scorer decides which planted defects a report identified; the problem checker classes each problem a report raises as confirmed, not confirmed, or not a UI problem. Their known-good and known-bad fixtures are in `calibration/`, with `expected.json` written before any call and the outcome in `calibration/results.json`. The calibration design is [`preregistration.md`](preregistration.md) section 7.

## Reproduce

A rerun writes `reports/`, `scores/`, `runs.json`, `results.json` and the ledgers, so do it in a fresh worktree, never in this folder on `main`. The runs used the harness frozen at `8ebd637` (whose parent, `acd61e9`, holds the template under test). `render.py` and the `collect/` scripts came later. Take them from `main`, but not the ledgers, which hold this run's subagent IDs:

```bash
git worktree add <path> 8ebd637
cd <path>/experiments/2026-12-usability-tester-calibration
git checkout origin/main -- render.py collect/_transcript.py collect/extract.py collect/savejson.py collect/build_runs.py
```

Run everything below from that folder.

1. **Build and serve each variant**, one run at a time, for each tester run, in `plan.json`'s `run_order`. `plan.json` gives each run's UI and variant.

   ```bash
   py -3 corpus.py <folder> <signoff|timing|hookmsg> <good|bad>
   py -3 serve_signoff.py <folder>      # signoff only; prints the page's URL
   ```

2. **Render the tester prompt.** The second argument is the URL for signoff, `<folder>` for timing, and the folder holding `message.txt` for hookmsg.

   ```bash
   py -3 render.py tester <ui> <url-or-folder> <prompt.txt>
   ```

   Give `<prompt.txt>`, verbatim, to a fresh `general-purpose` subagent on Sonnet in a Claude Code session. Then save its final message to `reports/`. `<subagents-dir>` is that session's `subagents` folder under `~/.claude/projects/`.

   ```bash
   py -3 collect/extract.py <run> <subagents-dir>/agent-<id>.jsonl reports
   ```

3. **Score and check each report** in `plan.json`'s `score_order`. Each gets a fresh subagent on Opus, given the rendered prompt verbatim.

   ```bash
   py -3 render.py scorer <ui> reports/<run>.md <scorer.txt>
   py -3 render.py checker <ui> <folder> reports/<run>.md <checker.txt>
   py -3 collect/savejson.py <run> detect <subagents-dir>/agent-<id>.jsonl scores
   py -3 collect/savejson.py <run> check <subagents-dir>/agent-<id>.jsonl scores
   ```

4. **Record each subagent's tokens** in two ledgers. Each subagent reports its own tokens. `collect/ledger-testers.txt` starts with the header `run agent tokens tool_uses duration_ms`, and `collect/ledger-scoring.txt` starts with `run kind agent tokens`. Then build `runs.json` and compute the outcome:

   ```bash
   py -3 collect/build_runs.py <subagents-dir>
   py -3 score.py
   ```

Before step 1, calibrate the scorer and checker on `calibration/` as `preregistration.md` section 7 describes, and stop at each stage boundary as section 11 describes.
