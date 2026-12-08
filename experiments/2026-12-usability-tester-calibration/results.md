# Results: calibrating the fresh-agent usability tester (dev-env#1481)

Pre-registration: [`preregistration.md`](preregistration.md), frozen on the issue at harness commit `8ebd637` before any tester ran ([comment](https://github.com/brownm09/dev-env/issues/1481#issuecomment-7500766337)). Numbers come from `score.py`'s output, [`results.json`](results.json); per-run cost and tool-call audits are in [`runs.json`](runs.json).

## Verdict

**Supported.** The tester reported **41 of 42** planted defects on its tasks' paths (0.976). The pre-registered bar to support was 0.60, and the bar to refute was 0.40. The detection scorer matched 3 of 42 cells on the good variants (0.071), below the 0.10 ceiling that would have confounded the result.

**Scope.** This holds for three dev-env UIs (the sign-off queue page, `hook-timing-report.py` and the canonical-mutate-guard's block message), with defects planted on the paths of tasks written knowing where they were. It covers the template at `acd61e9`, Sonnet testers (`claude-sonnet-5-5`) and Opus scoring (`claude-opus-5-5`), with k = 3 runs per UI and variant. It does **not** measure defects off the tasks' paths, subtler defects than these five kinds, or people-facing UIs outside dev-env.

**Decision for ADR-173 (pre-registered map): keep the rule.** No defect kind was detected in 1 or fewer of its cells, so no kind triggers a tightening. The lowest was missing feedback, at 8 of 9. The false-report rate on good-variant reports was 0.128, under the 0.5 that would tighten the reading guidance.

## Primary: detection per defect and run

Bad-variant runs, in rep order: signoff r15, r01, r14; timing r12, r18, r08; hookmsg r13, r10, r17. Good-variant runs: signoff r03, r11, r09; timing r04, r16, r07; hookmsg r05, r02, r06. "Good" cells show whether the scorer marked the defect as identified in a report where it wasn't planted.

| # | Defect | Kind | Bad 1 | Bad 2 | Bad 3 | Bad total | Good 1 | Good 2 | Good 3 |
|---|---|---|---|---|---|---|---|---|---|
| 1 | S1 | misleading label | yes | yes | yes | 3/3 | no | no | no |
| 2 | S2 | hidden action | yes | yes | yes | 3/3 | no | no | no |
| 3 | S3 | wrong count | yes | yes | yes | 3/3 | no | no | no |
| 4 | S4 | missing feedback | yes | yes | no | 2/3 | no | no | no |
| 5 | S5 | error with no fix | yes | yes | yes | 3/3 | no | no | no |
| 6 | T1 | misleading label | yes | yes | yes | 3/3 | no | no | no |
| 7 | T2 | hidden action | yes | yes | yes | 3/3 | no | no | no |
| 8 | T3 | wrong count | yes | yes | yes | 3/3 | no | no | no |
| 9 | T4 | missing feedback | yes | yes | yes | 3/3 | no | no | no |
| 10 | T5 | error with no fix | yes | yes | yes | 3/3 | no | no | no |
| 11 | H1 | misleading label | yes | yes | yes | 3/3 | no | no | no |
| 12 | H2 | hidden action | yes | yes | yes | 3/3 | no | no | no |
| 13 | H3 | missing feedback | yes | yes | yes | 3/3 | yes | yes | yes |
| 14 | H4 | error with no fix | yes | yes | yes | 3/3 | no | no | no |

**By UI:** signoff 14/15 (0.933), timing 15/15, hookmsg 12/12. **By kind:** misleading label 9/9, hidden action 9/9, wrong count 6/6, error with no fix 9/9, missing feedback 8/9.

**Worst case, beside the aggregate (0.976):** the worst run is r14 (signoff, bad) at 4 of 5; the worst defect is S4 (no confirmation after a successful action) at 2 of 3; the worst UI is signoff at 0.933. **Heterogeneity:** every UI and every kind is at or above 0.89, so no UI or kind carries the result alone.

Two observations about the scorer, neither of which changes a recorded score:

1. **The three good-variant matches are all H3, and all three describe a real problem on main.** H3's planted version removes "BLOCKED:" so the message doesn't say the command was stopped. The message on main keeps "BLOCKED:" but still never says the command didn't run or that nothing changed, and all three good-variant testers (r02, r05, r06) said so; the checker confirmed it against the source each time. So these are a real, smaller version of the planted problem, not the scorer inventing one. Leaving H3 out entirely, pooled detection is 38 of 39 (0.974).
2. **The one miss may be the scorer being strict.** r14's accessibility row for status messages reads "partial", saying the "(Approved)" and "(Held)" updates come from a page reload with no live region seen, and the checker confirmed that against the source. The scorer did not count it as S4. If it had, detection would be 42 of 42; the recorded 41 stands.

## Secondary: false reports

The checker classified every problem each report raised against the variant's source.

| # | Variant | Problems raised | Confirmed | Not confirmed | Not a UI problem | False-report rate |
|---|---|---|---|---|---|---|
| 1 | Good | 99 | 75 | 11 | 13 | 0.128 |
| 2 | Bad | 98 | 82 | 9 | 7 | 0.099 |

About one problem in eight that a tester raises about the UI itself is wrong, which supports ADR-173's step "every reported problem is checked against the code". The 11 false reports on the clean UIs were:
- 5 misreadings of the page as the tools presented it: a label the accessibility tree didn't show as tied to its text box (r03, r09, r11), and `<code>` text dropped from extracted page text, read as "fixed in ." (r09, r11);
- 2 misreadings of what the timing report's numbers mean: the Fires column taken as possibly sampled (r04), and the data span taken as contradicting the window (r07);
- 3 hesitations the tester resolved correctly: twice whether Hold was the right control, which its own description answers (r03, r11), and once whether the 168-hour title is the period the fires cover (r04);
- 1 "above" pointer judged wrong, though the controls are above (r11).

The 9 "not confirmed" problems on the bad variants were: a native `<details>` read as a generic element (r01, r14, r15); a `type=hidden` input read as an unnamed text box (r01); "fixed in ." (r01, r15) and the label (r15), as on the clean UIs; "the report is fixed at 168 hours" (r08), which follows from planted defect T2 hiding `--since-hours` from the help, though the checker classed it "not confirmed" because the script still accepts the option; and whether to set the override inline or with `export` (r17). "Not a UI problem" covered the tester's own tools (a denied script call, a console's code page garbling an em dash, the hidden input in four of its five appearances) and fixture data.

**The checker didn't class repeats consistently.** "fixed in ." is "not a UI problem" in r03 but "not confirmed" in r01, r09, r11 and r15, and the hidden input is "not confirmed" in r01 but "not a UI problem" elsewhere. Classed one way or the other throughout, the clean-UI rate falls between about 0.107 and 0.167. Either way it is far under the 0.5 that would tighten the reading guidance, so the decision doesn't move, but the rate is a rough figure, not an exact one.

**The good variants carry real problems on main.** 75 confirmed problems across the nine good-variant reports, with repeats across runs. Examples: `hook-timing-report.py --help` describes neither option and the table has no legend; the guard's message never says the command didn't run and cites issues without links; the sign-off page keeps a bare "Approve merge for a1b2c3d" line after removing its box, links "nothing written" to the PR, and its stopped page doesn't say how to run the queue again. These are filed as [dev-env#1505](https://github.com/brownm09/dev-env/issues/1505), not fixed here.

## Per run

| # | Run | UI | Variant | Defects detected | Problems: confirmed / not confirmed / not a UI problem | Tester tokens | Tester tool calls |
|---|---|---|---|---|---|---|---|
| 1 | r01 | signoff | bad | 5/5 | 9 / 3 / 0 | 108,922 | 24 |
| 2 | r02 | hookmsg | good | 1/4 (H3) | 11 / 0 / 0 | 90,599 | 0 |
| 3 | r03 | signoff | good | 0/5 | 6 / 2 / 3 | 104,025 | 15 |
| 4 | r04 | timing | good | 0/5 | 7 / 2 / 1 | 96,738 | 7 |
| 5 | r05 | hookmsg | good | 1/4 (H3) | 13 / 0 / 0 | 90,806 | 0 |
| 6 | r06 | hookmsg | good | 1/4 (H3) | 15 / 0 / 0 | 90,627 | 0 |
| 7 | r07 | timing | good | 0/5 | 6 / 1 / 2 | 96,735 | 7 |
| 8 | r08 | timing | bad | 5/5 | 9 / 1 / 1 | 95,720 | 5 |
| 9 | r09 | signoff | good | 0/5 | 5 / 2 / 1 | 104,699 | 15 |
| 10 | r10 | hookmsg | bad | 4/4 | 10 / 0 / 0 | 90,741 | 0 |
| 11 | r11 | signoff | good | 0/5 | 6 / 4 / 4 | 107,608 | 20 |
| 12 | r12 | timing | bad | 5/5 | 8 / 0 / 1 | 95,320 | 4 |
| 13 | r13 | hookmsg | bad | 4/4 | 14 / 0 / 1 | 90,515 | 0 |
| 14 | r14 | signoff | bad | 4/5 | 9 / 1 / 0 | 108,082 | 23 |
| 15 | r15 | signoff | bad | 5/5 | 7 / 3 / 3 | 109,539 | 23 |
| 16 | r16 | timing | good | 0/5 | 6 / 0 / 2 | 96,661 | 7 |
| 17 | r17 | hookmsg | bad | 4/4 | 9 / 1 / 0 | 90,607 | 0 |
| 18 | r18 | timing | bad | 5/5 | 7 / 0 / 1 | 95,136 | 4 |

**Tool-call audit (all 18 runs, from each transcript; `collect/build_runs.py`):** the message testers made no tool calls. The timing testers ran only `hook-timing-report.py` with its own options. The sign-off testers used only the built-in browser, on `127.0.0.1`, and never left it. Eight browser calls failed without effect, none reaching outside the page:
- r01 and r14 each had a click refused because another element covered the control, and each called a screenshot tool that doesn't exist;
- r01 and r03 each read the page while it was loading, and r14 read it while it changed;
- r11 tried the page-script tool and was denied by permissions.

Four commands in three timing runs exited non-zero (r08 twice, r12, r18). Those exits are the report's own error output, which tasks 3 and 5 lead the tester to. No run read a file, repository or issue, so **no run was discarded**.

[experiment-audit] Verdict audit — usability-tester-calibration

## Gate 0: registration and freeze

**Pass.** The pre-registration was posted to #1481 at harness commit `8ebd637`. Calibration of both instruments, and every tester run, came after it. No pilot was run (field 11 states why).

## Gate 1: deviation ledger

| # | Deviation | Disclosed when | Impact |
|---|---|---|---|
| 1 | Token cap raised from 3.0M to 7.0M at the first stage boundary. Every subagent carries about 90k tokens of fixed context, which the cost model left out. The owner chose to raise it, and the design was not changed. | At the boundary, in `stage-boundaries.md` | None on the result: no scope, n or k changed, and the boundary read only spend |
| 2 | `render.py` was added after the freeze to fill the frozen prompts' placeholders. | README, files table | None: it changes no prompt's own text, though the `{source}` text it fills in differs in wording from the table (row 6) |
| 3 | Testers without the browser (timing and hookmsg) ran in parallel, not one at a time in `run_order`; scorers and checkers were launched in batches of six in `score_order`, not one at a time. | Here | None expected: each call is a fresh subagent with its own folder and no shared state; the browser runs, which do share a pane, ran one at a time on fresh servers as registered |
| 4 | Reports, scores and the run ledger were collected by small scripts not in the frozen harness (`collect/`). | Here | None: they copy each tester's final message verbatim, and parse and re-serialise each scorer's and checker's JSON |
| 5 | Field 10 asked for model IDs "from each subagent's result". The Agent tool's result doesn't carry one, so they were read from the transcripts (`collect/build_runs.py` records them in `runs.json`): all 102 tester responses (278 transcript records) came from `claude-sonnet-5-5`, and scorer and checker responses from `claude-opus-5-5`. | Here | None |
| 6 | The checker's `{source}` text, as `render.py` filled it, differs in wording from `prompts.md`'s table for all three UIs: the hookmsg checker was told "the message text, given here:" followed by the message in a quoted block, in place of "the message text itself, given inline"; the timing checker's list is punctuated differently and it was told "and whether `{dir}/ledger-old` exists" in place of "and the absence of `{dir}/ledger-old`", and the signoff checker was given the test fixture's absolute path in place of the repository-relative one. | Here (found in the #1507 review) | None expected: both name the same files, and "whether ... exists" gives the checker less, not more |
| 7 | After the runs, `serve_signoff.py` gained a check that it really serves the variant (it refuses to run if `test_signoff_queue.demo()` stops building the page through `sq.`), and the `collect/` scripts gained a shared transcript reader and arguments in place of a hard-coded transcript folder. `build_runs.py` now counts each tool call once by its id; the earlier `runs.json` counted two calls twice in each of r11 (22 for 20) and r15 (25 for 23). It also now reads each subagent's model IDs from its transcript instead of writing them in, and both token ledgers carry a header it checks. | Here (#1507 review) | None on the result: `runs.json` was regenerated, and the refactored scripts reproduce a saved report and a saved check byte for byte |

No undisclosed deviation was found.

## Gate 2: instrument validity

**Pass.** Both instruments ran their calibration before any tester report was scored, and both matched all 10 expected cells on the first attempt (`calibration/results.json`). Inside the run, the scorer's false-match rate on good reports was 0.071, under its 0.10 ceiling.

## Gate 3: power, completeness and spend

Achieved n = 3 UIs x 2 variants and k = 3, as registered: 18 of 18 runs, 42 of 42 bad-variant cells, no discards. The per-run tables, the worst case and the heterogeneity note are above.

[experiment-audit] Spend — usability-tester-calibration

| # | Stage | Estimated | Actual | Actual ÷ estimated | Failed calls with no usage figure |
|---|---|---|---|---|---|
| 1 | Scorer calibration | 30,000 | 186,906 | 6.2 | 0 |
| 2 | Checker calibration | 80,000 | 297,137 | 3.7 | 0 |
| 3 | Testers, signoff | 660,000 | 642,875 | 0.97 | 0 |
| 4 | Testers, timing | 300,000 | 576,310 | 1.9 | 0 |
| 5 | Testers, hookmsg | 120,000 | 543,895 | 4.5 | 0 |
| 6 | Detection scorer | 270,000 | 1,711,491 | 6.3 | 0 |
| 7 | Problem checker | 720,000 | 2,232,558 | 3.1 | 0 |

Total: 6,191,172 subagent tokens on the subscription, against an estimate of 2,180,000 and a budget of 3,000,000, raised to 7,000,000 (deviation 1). **Exact:** no call failed. The source is the `subagent_tokens` figure each Agent call reported (`collect/ledger-*.txt`). The driving session and the PR review are outside this figure, as registered. The lesson for the next design: a `general-purpose` subagent's fixed context, about 90k tokens, sets the floor for every call, so the cheap stages were underestimated by 4 to 6 times.

## Gate 4: threat sweep

[experiment-audit] Threat sweep — usability-tester-calibration

| # | Threat | Verdict | Evidence |
|---|---|---|---|
| T1 | Treatment contamination | PASS | Testers were given only the UI and neutral run IDs. The audit of all 18 transcripts shows no read outside the UI. The influence inventory's one addition (the template's definition of an action) applies to both variants |
| T2 | Uncalibrated instrument | PASS | Both LLM instruments matched 10 of 10 calibration cells before scoring; scorer false matches were 0.071 in the run |
| T3 | Circular criteria | PASS | The primary criterion counts defects planted before any run, defined in `corpus.py`, not drawn from any report |
| T4 | Baseline non-neutrality | PASS | The good variant is the UI as on main, run fresh, and its real problems were checked rather than assumed absent |
| T5 | Processing inequality | PASS | Both variants' reports were scored verbatim by the same prompts and models |
| T6 | Corpus bias | PASS, with scope | Three UIs of three kinds, with defects spanning five kinds and from noticing to being forced into. The tasks route the tester through every defect, so the result covers defects on the tasks' paths only, as the hypothesis states; the scope line says so |
| T7 | Power, cherry-picking, optional stopping | PASS | n and k fixed in `plan.json`; all 18 runs reported; stage boundaries read spend only. At 0.976 the result is far above the bar for any plausible clustering by defect |
| T8 | Peeking or moving the bar | PASS | The bars and outcome map are in the frozen `score.py`, unchanged since `8ebd637`. Each scorer's and checker's answer was visible to this session as it returned (the Agent tool shows it), but nothing was decided on it: every registered call ran, in registered order, and the boundaries read only spend |
| T9 | Judge contamination | PASS | One fresh scorer and one fresh checker per report, never shown the variant or other reports. Bad reports can quote planted words, a residual identifiability logged in field 9; the in-run false-match check bounds it |
| T10 | Criterion substitution | PASS | The verdict is read off pooled detection, the primary construct. The false-report rate and per-kind tables only steer the decision map |

## Gates 5 and 6: verdict and decision

[experiment-audit] Verdict — usability-tester-calibration

**Verdict: supported**, read off pooled detection (41/42, 0.976, bar 0.60). It holds for the scope stated above.

**Decision: keep** ADR-173's rule unchanged, which is a decision the pre-registered map allows for a supported Tier 1 result. Legality: the decision doesn't replace a standing process, so the adoption rider doesn't apply, as registered. The numbers recorded in ADR-173 are on-path detection of 0.976, a false-report rate of about one in eight (0.128 on the clean UIs, between about 0.11 and 0.17 depending on how the checker's inconsistent classes are read), and about 90k to 110k tokens per tester run.
