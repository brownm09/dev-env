---
name: experiment-audit
description: Rigor protocol for process experiments — design mode pre-registers (tier, hypothesis + primary outcome construct, contamination inventory, instrument calibration, frozen win bar, measured cost model with a stage-boundary stop rule) before any results exist; verdict mode gates the conclusion (deviation ledger, estimated against actual spend, threat sweep T1–T10, verdict read off the primary construct, decision legality). Invoke as /experiment-audit design <description> | verdict <results-path, issue #N, or description>.
argument-hint: "design <experiment description> | verdict <results path | issue #N | description>"
allowed-tools: Read Grep Glob Bash AskUserQuestion Write Edit
---

# Experiment Audit

Enforces experimental rigor for any **process experiment** — a comparative claim about a
process change (A/B arms, before/after, challenger vs. incumbent). Two modes:

- **`design`** — run *before generating any results*. Produces a pre-registration that is
  frozen in the tracking issue.
- **`verdict`** — run *before stating any conclusion*. Gates the conclusion through Gates 0–6.

**The one law:** *no conclusion without a design that could have produced the opposite
conclusion.* An unfair or unregistered experiment cannot yield adopt/reject — only a hypothesis
for a proper run. See [ADR-115](../../../docs/adr/115-experimental-rigor-protocol.md) and the
global `## Experimental Rigor` section.

**Vocabulary — keep these two layers separate (collapsing them was the motivating incident):**
- **Verdict** (epistemic): `supported` | `refuted` | `inconclusive — confounded by <X>`. "Failure"
  is banned as a verdict word.
- **Decision** (operational): `adopt` | `reject` | `iterate` | `escalate` | `shelve — untested`.

**Every block you emit in either mode MUST begin with a literal `[experiment-audit]` marker line**
— it is the signal `stop-experiment-verdict-gate.py` reads to confirm the audit ran.

---

## Step 0 — Parse mode and load the project's experiment config

Parse `$ARGUMENTS`: the first token is the mode (`design` or `verdict`); the rest is the
experiment description, a results path (e.g. `calibration/<slug>/`), or an issue ref (`#N`). If the
mode is missing or unrecognized, ask with `AskUserQuestion` (options: *design* / *verdict*).

Load the project's `## Experiments` section from its CLAUDE.md (corpus catalog, instrument registry
with known-good/known-bad calibration references, results home, tier triggers):

```bash
grep -n -A40 '^## Experiments' CLAUDE.md
```

If absent, tell the user the project has no `## Experiments` section, propose one (corpus,
instruments + calibration references, results home), and proceed using answers gathered via
`AskUserQuestion` — do not block. Read the tracking issue when one is referenced
(`gh issue view <N>`).

---

## Step D1 — Determine the tier (design mode)

**Tie-breaker:** if the session is about to write **adopt, reject, failure, or success** about a
process change, it is **Tier 1**. Otherwise:

- **Tier 0 — probe.** An n=1 exploration. Emit the three-line declaration into the tracking issue
  and STOP — no corpus, calibration, or bar required:

  ```
  [experiment-audit] Tier 0 probe — <experiment slug>
  Hypothesis: <one falsifiable sentence>
  Trying: <what will be run, once>
  Legal endings: signal — escalate to Tier 1 | infeasible as specified | shelved — untested
  ```

  A Tier 0 probe may conclude *only* one of those three endings — **never** adopt / reject /
  "failure" / "success."

- **Tier 1 — test.** Required before any adopt/reject of a standing process (a briefing, a workflow
  step, a gate threshold, any rule justified by "we tested it"). Continue to D2.

---

## Step D2 — Draft pre-registration fields 1–5 (the question)

Auto-draft each field; mark any you cannot derive with a `<CONFIRM>` tag for the user to fill.

1. **Hypothesis & goal — name the one primary outcome construct.** One falsifiable sentence, then the
   goal stated *arm-agnostically* as the **single primary construct the change exists to improve** —
   the outcome itself, never a mechanism or proxy of it. For the narrative-flow case that construct is
   *overall letter cohesion (a naturally emergent, JD-relevant theme carrying the whole letter)* —
   **not** "the close resolves the opener's frame," which is one easily-fixed ~20% mechanism of
   cohesion. State it arm-agnostically ("a more cohesive letter"), never as a paradigm preference
   ("generate-then-decide is better"). **The hypothesis verdict is read off this construct** (field
   10); every field-3 criterion traces to it and is classified against it.
2. **Manipulated variable.** Exactly one, named, with a held-constant list (model, briefing version,
   corpus, processing tail, judge). If the challenger inherently bundles changes, name the bundle and
   pre-narrow the conclusion to the bundle.
3. **Success criteria — classify PRIMARY vs. SECONDARY, and trace each to the goal.** Tag every
   criterion **PRIMARY** (it directly operationalizes the field-1 construct — e.g. a blind
   whole-letter cohesion rating) or **SECONDARY / mechanism** (a necessary condition, sub-property, or
   diagnostic — e.g. bookend correspondence, one ~20% easily-fixed slice of cohesion). **The
   hypothesis verdict is read off the PRIMARY criteria only; a SECONDARY criterion may FLAG or
   diagnose, but a FLAG on it alone can NEVER produce a `refuted` / failure verdict on the primary
   construct** — deciding on it would substitute a measurable proxy for the goal (threat **T10**). If
   no criterion validly operationalizes the primary construct, the instrument set is uncalibrated *for
   the goal* — a construct-validity gap; build a primary-construct measure before scoring. Separately,
   mark any criterion that exists *because one arm is known to fail it*: it runs as **DIAGNOSTIC**, not
   verdict-bearing, until calibrated in D4 (threat T3).
4. **Baseline (control arm).** Default: a *fresh* incumbent run on this corpus at the D5 stage. An
   archived artifact needs a one-line representativeness justification; a known-*failure* artifact is
   **not** a neutral baseline.
5. **Corpus.** List inputs *before* any generation, apart from a field 11 pilot, whose input stays
   off this list; span difficulty; do not compose solely of
   incumbent-failure cases; include ≥1 input where the incumbent is known-good. A probe's origin case
   may be included, flagged "origin case."

---

## Step D3 — Incumbent-influence inventory (field 6)

Trace every briefing, template, default, prompt, or gate the **challenger's generation** will read.
Emit a table:

```
[experiment-audit] Incumbent-influence inventory — <slug>
| # | Input the challenger reads | Encodes the incumbent's METHOD or the TASK? | Action |
|---|----------------------------|--------------------------------------------|--------|
| 1 | <file/default>             | method / task                              | neutralize (strip/substitute) / log as threat T1 |
```

**Equal-integration clause:** the challenger runs with its *own* natural defaults and comparable
integration effort. A challenger run through a hostile harness tests the harness, not the challenger.
Anything left un-neutralized is logged as threat **T1 (treatment contamination)**.

---

## Step D4 — Instrument-calibration worksheet (field 7)

Every judge/check that will touch results must be validated against ≥1 known-good **AND** ≥1
known-bad reference **before any arm is scored** (references come from the project `## Experiments`
section). Emit:

```
[experiment-audit] Instrument calibration — <slug>
| # | Instrument | Known-good ref → expected | Known-bad ref → expected | Runs before arm scoring? |
|---|------------|---------------------------|--------------------------|--------------------------|
| 1 | <judge/check> | <ref> → PASS            | <ref> → FLAG             | yes                      |
```

An **uncalibrated** instrument is **quarantined**: it may run, its output is reported as instrument
data, but it **cannot bear on the verdict** (unresolved = threat **T2**). LLM judges state their
ensemble plan (e.g. min-of-3 lenses).

---

## Step D5 — Parity, judging, and the decision rule (fields 8–10)

8. **Processing parity.** Name the pipeline stage at which arms are compared ("post-draft, pre-gate"
   or "fully gated"). Same tail both sides, or neither.
9. **Judging protocol.** Record scorer identity; drafter ≠ scorer; fresh context per scored artifact
   (no judge scores both arms in one context after seeing labels/prior scores); strip labels;
   randomize order; log residual identifiability (a style tell that unblinds an arm) as a threat
   rather than papering over it.
10. **Decision rule.** Win bar; aggregation function (median / win-rate) fixed; **n (inputs) and k
    (generations per input per arm) fixed — no optional stopping**; discard criteria (technical
    failures only, all logged); the outcome map (which results → supported / refuted / inconclusive);
    one sentence on why this n/k makes a fluke unlikely to clear the bar; a provenance plan (model IDs
    + prompt/briefing SHAs per arm); the results home; and the tier + rider status.

**Adoption rider** (attach when the decision would *replace* a standing process, not merely inform
iteration): ≥1 held-out input never seen during challenger iteration, scored once at the end; a named
post-adoption tripwire (a golden-set entry or dated baseline snapshot); and the rollback path.

Resolve every `<CONFIRM>` marker with the user before freezing.

---

## Step D6 — Budget: cost model, pilot, stop rule, and screen (field 11)

A budget is a measured projection that gets checked between stages, not a single number.
[cover-letter-runtime#204](https://github.com/brownm09/cover-letter-runtime/issues/204) estimated
$7.50 and would have cost about $29. Its priciest instrument was estimated per call, but its cost
scaled with claims per run, and that count wasn't known until the arms finished. They finished with
$5.17 left and a known need of at least $14.60. Nothing checked that, so scoring spent $5.03 before
reaching the cap, with no verdict to show for it.

An experiment where no stage uses tokens or paid calls writes `Field 11: N/A — no token or paid use`
and skips this step. A stage on subscription limits still counts.

**What the budget covers.** State the limit and who approved it, then name what counts against it.
The default is the experiment's own model calls. Say in the field that the session driving the
experiment and any review of it are outside the budget unless they are listed as stages, because
they can be the larger bill:
[dev-env PR 1276](https://github.com/brownm09/dev-env/pull/1276) estimated query writing at $1.75
and spent $1.73, while its session ($15.45) and review subagents ($5.04) dominated a total of about
$22.60. Name each stage's billing source, API or subscription (global *Context & Token Efficiency →
Token source*). API use, including the pilot's, needs the owner's approval first.

**Per-unit cost model.** Emit one row per stage, including calibration, the pilot, retries, and any
held-out input:

```
[experiment-audit] Cost model — <slug>
| # | Stage | Unit | Units expected (source) | Cost per unit (source) | Projected | Billed to |
|---|-------|------|-------------------------|------------------------|-----------|-----------|
| 1 | <arm runs> | per run | n × k × arms | $X (pilot) | $Y | API |
| 2 | <scorer>   | per claim | runs × claims per run × passes (derived: known after stage 1) | $X (pilot) | $Y | API |
| 3 | <subagent checker> | per call | runs × passes | 90k fixed context + 50k work (pilot) | 140k × units | subscription |
```

- **Name the unit the cost actually scales with**, such as per claim or per run. "Per call" is the
  right unit only when every call is about the same size.
- **Count each subagent's fixed context as a per-unit cost.** Every subagent loads its system
  prompt, instruction files and tool schemas before it does any work: about 90k tokens for a
  `general-purpose` subagent in [dev-env#1481](https://github.com/brownm09/dev-env/issues/1481),
  whose estimates left it out (measured in `stage-boundaries.md` under
  `experiments/2026-12-usability-tester-calibration/`) and so under-projected the cheap stages by
  4 to 6 times (`results.md`, same folder). Price a stage of
  subagent calls as units × (fixed context + per-call work). Measure the fixed context from the
  token figure one near-empty call of that agent type reports (the pilot's, or one run for the
  purpose), since it grows with the instruction files.
- **Mark any unit count an earlier stage determines** as `derived: known after stage <n>`, with the
  pilot's figure as the placeholder. These are what the stop rule re-projects.
- **Say how a failed call is priced.** A call that times out may return no usage figure, so a ledger
  can't price it and a cap doesn't bound the bill: #204's ledger read $9.86 while the real bill may
  be near $11.80.
- **State the margin** between the projected total and the budget, and where it came from. The
  projection must fit before the freeze. If it doesn't, change n or k in field 10 or ask the owner.

**Pilot.** Before the freeze, run a pilot on an input outside the corpus and any held-out set,
through every stage at real size, or state in the field why you are skipping it. A reason might be
that the same instrument was already measured on same-sized inputs in a run you cite. Without a
pilot, mark the affected rates `unmeasured`.

- **The pilot's numbers go in the pre-registration:** the input, units per stage, cost per unit,
  failures and timeouts, and what the pilot itself cost.
- **Calibration calls don't stand in for a pilot.** #204's calibration calls held a few claims each,
  against an average of 23 and a maximum of 64 on real artifacts, and the cost per claim came in
  about 1.5 times higher on the corpus.
- **A declared pilot is the one generation allowed before the freeze** (Gate 0). It may inform the
  design, including n, k, unit counts, and timeouts. It never scores in the verdict, and its output
  isn't compared by arm to set the win bar (T8).

**Stop rule at each stage boundary.** List the boundaries in the field. Before the first call of
each stage, re-project the remaining stages from measured units and measured cost per unit, and
keep this block in the results home:

```
Stage boundary — <slug>, before <stage>
Spent: $X priced, plus up to $Y for failed calls with no usage figure, of a $B budget
Remaining: <stage>: <measured units> × <measured cost per unit> = $Z; <next stage>: ...
Projected $R against $A available. Fits | Does not fit
```

- **If it doesn't fit, stop and ask the owner** with `AskUserQuestion`: raise the budget, reduce the
  scope, or stop and shelve. Spend nothing further until they answer. A scope change is a Gate 1
  deviation.
- **A hard cap isn't this check.** A cap fires mid-stage, after the money is gone.
- **Read only unit counts and spend at a boundary, never scores by arm.** That is what keeps the
  check from being optional stopping (T7) or peeking (T8). The one by-arm read allowed is a screen
  pre-registered below.
- **It runs during the experiment,** after design mode has ended, which is why the frozen field
  carries it. If one command runs several stages, it must run this check itself or be split.
- **Leave the `[experiment-audit]` marker off this block.** `stop-experiment-verdict-gate.py` reads
  that marker as "the audit ran", so a mid-run block would silence the verdict backstop.

**Reader-free screen.** Ask whether a reader-free screen can gate the expensive instrument. In #204
the reader was the blinded model that judged every claim. A reader-free screen compares only what
the arms already produced, such as failures, finding counts, or ratings, so it costs nothing extra.
Pre-register the screen and what each outcome does, or say why none applies.

**A screen may gate spending, but it may not decide the verdict (threat T10),** because it stands in
for the primary construct. When a clean screen skips the reader, the construct went unmeasured, so
the verdict is `inconclusive — primary construct not measured`. Keep the screen's by-arm results
away from blinded scorers (field 9).

---

## Step D7 — Freeze

Emit the complete 11-field pre-registration as one `[experiment-audit] Pre-registration — <slug>
(Tier 1)` block, then **post it to the tracking issue before any generation** (with the user's
confirmation, per the messaging rules) — GitHub's timestamp + edit history is the tamper-evidence
Gate 0 checks later. Optionally also write `<results-home>/preregistration.md`. Design mode ends
here; generation happens *after* the freeze, apart from a pilot declared in field 11.

---

## Step V1 — Locate the pre-registration (verdict mode)

Find the frozen pre-registration (the tracking issue, or `<results-home>/preregistration.md`) and the
results (artifacts, scores, timestamps — `git log --format=%ci -- <path>` dates generation vs. the
freeze). **If none exists**, the verdict is capped at `inconclusive — unregistered`; the only product
is a *salvage design* (run `design` mode to produce a Tier-1 pre-registration for a proper re-run).
Do not manufacture a retroactive pre-registration.

---

## Step V2 — Gates 0–1

- **Gate 0 — Registration & freeze.** The pre-registration exists AND its freeze timestamp precedes
  *every* generation timestamp, apart from a pilot declared in field 11 on a non-corpus input. Missing
  or post-hoc ⇒ cap at `inconclusive — unregistered` (→ salvage).
- **Gate 1 — Deviation ledger.** Diff conduct against each registered field (11, or 10 for a
  pre-registration frozen before field 11 existed). Where field 11 registers a stop rule, a missing
  stage-boundary block is a deviation. Author-listed deviations: assess impact per deviation. An **auditor-discovered** deviation the
  author did not disclose ⇒ the verdict is **void** (re-audit only after full disclosure).

---

## Step V3 — Gates 2–3

- **Gate 2 — Instrument validity.** Every verdict-bearing instrument's calibration ran, *before* arm
  scoring, and passed (known-good → PASS, known-bad → FLAG). Instruments failing this are quarantined
  retroactively; if the headline result depended on one, verdict = `inconclusive — confounded by T2`.
- **Gate 3 — Achieved power, spend & complete reporting.** Report achieved n and k vs. registered; a
  per-input × per-generation table with **no silent discards** (each discard cites its pre-registered
  criterion); the **worst-case row beside the aggregate**; and a heterogeneity note (win/loss
  direction per input — an aggregate may not hide a split). Also report **estimated against actual
  spend**, per stage, and **state whether unpriced failures make the total a lower bound**. Name where
  the actual figure came from (the run's ledger, or the provider's billed amount):

  ```
  [experiment-audit] Spend — <slug>
  | # | Stage | Estimated | Actual | Actual ÷ estimated | Failed calls with no usage figure |
  |---|-------|-----------|--------|--------------------|-----------------------------------|
  | 1 | <stage> | $X | $Y | 1.0 | 0 |
  Total: $Y against an estimate of $X and a budget of $B.
  Exact | Lower bound: N failed calls returned no usage figure, up to $W more at the measured rate.
  ```

  For a pre-registration with no field 11, report the actual spend and write `not registered` for the
  estimate. Spend is reported for the next design; it isn't evidence for the verdict.

---

## Step V4 — Gate 4: threat sweep T1–T10

Emit one row per threat, each `PASS` / `FLAG` / `N/A` with one line of evidence. Any `FLAG` on a
load-bearing threat forces `inconclusive — confounded by <Tn>`.

```
[experiment-audit] Threat sweep — <slug>
| # | Threat                                              | Verdict | Evidence |
|----|----------------------------------------------------|---------|----------|
| T1  | Treatment contamination (incumbent leaks in)      | PASS/FLAG | ... |
| T2  | Uncalibrated instrument                           | ... | ... |
| T3  | Circular criteria (gate from one arm's known fail)| ... | ... |
| T4  | Baseline non-neutrality                           | ... | ... |
| T5  | Processing inequality (stage mismatch)            | ... | ... |
| T6  | Corpus bias / regression to the mean              | ... | ... |
| T7  | Power / cherry-picking / optional stopping        | ... | ... |
| T8  | Peeking / HARKing (bar moved after results)       | ... | ... |
| T9  | Judge contamination / dependence                  | ... | ... |
| T10 | Criterion substitution / surrogate endpoint       | ... | ... |
```

**T10 (criterion substitution)** is the "wrong-yardstick" threat and is distinct from T3: a criterion
can be perfectly fair and independent yet still be the wrong *construct* — the verdict decided on a
measurable proxy or a SECONDARY / mechanism criterion instead of the field-1 primary construct.
FLAG it whenever the headline verdict rests on anything other than the primary criteria (field 3),
including a screen pre-registered in field 11 only to gate spending. The motivating incident: a "failure" verdict driven by bookend correspondence (a ~20%, easily-fixed
mechanism) while the actual goal — overall letter cohesion — went unmeasured.

---

## Step V5 — Gate 5: verdict, scope, decision legality

State the **verdict** from the pre-registered outcome map *only* — `supported` | `refuted` |
`inconclusive — confounded by <X>`. **The verdict must be read off the field-1 PRIMARY construct via
its PRIMARY criteria** (field 3): a FLAG confined to SECONDARY / mechanism criteria (e.g. bookend
correspondence) can drive `iterate` or, if it undermines the primary measure, `inconclusive` — but
**never `refuted`** of the primary hypothesis; concluding failure on a proxy is threat T10, and Gate 4
must already have FLAGged it. Add a **scope statement**: "holds for `<corpus>` under `<model IDs /
prompt-briefing SHAs / processing stage>`" — no unscoped generalization. Then read the **decision**
off the legality matrix:

| | supported | refuted | inconclusive |
|---|---|---|---|
| **Tier 0** | escalate only | infeasible-as-specified only | shelve |
| **Tier 1** | adopt (rider satisfied) / iterate | reject *scoped to tested conditions* / iterate | proper re-run or shelve — never adopt/reject |

`shelve` is always legal, recorded as `shelved — untested` (abandoning for cost is legitimate;
mislabeling it refuted is not).

---

## Step V6 — Gate 6: record

Write the full audit — with the **same depth for a negative result as a positive one** — to the
engineering-journal report path `sessions/<project>/reports/YYYY-MM-DD-<slug>.md` (per the global
journal "Report / analysis generated" trigger; link it from the session stub), and to the project's
results home (e.g. career-playbook's `calibration/<slug>/notes.md` + `scores.md`). Comment the
verdict + scope on the tracking issue (and close it if the decision resolves it).

---

## Notes

- **Probe data designs the test; it never scores in it.** The act of noticing signal selected the
  probe's output (threat T7), so counting it in a Tier-1 verdict is cherry-picking by construction.
  Probe artifacts may legally inform the design and serve as calibration / known-bad references only.
- **Quarantine is mechanical, not a judgment call.** A FLAG from an uncalibrated instrument is
  excluded from the verdict — do not argue it back in. That exclusion was the fix for the motivating
  incident's Part-4 problem.
- **A circular gate is a hypothesis, not evidence.** A check purpose-built from one arm's known
  failure tests that failure mode; it is verdict-bearing against the *other* arm only after it passes
  known-good calibration (then it graduates).
- **Measure the goal, not a proxy for it (T10).** Name the one primary outcome construct the change
  exists to improve, and decide the verdict on *that*. A secondary/mechanism criterion — even a fair,
  independent, goal-connected one — can diagnose or trigger `iterate`, but never declare failure of
  the primary hypothesis. The incident: a spike judged a "failure" on bookend correspondence (a
  ~20%, easily-fixed mechanism) while its real target, overall cohesion, was never measured. This is
  distinct from T3 (a proxy can be perfectly fair and still be the wrong construct).
- **The audit is a table, not a re-run.** Verdict mode reasons over recorded results + the frozen
  pre-registration; it does not regenerate arms.
- **Project cross-references** (career-playbook): its calibration harness already encodes
  *no-single-model-emulation* (drafter ≠ scorer) and *scorer-identity-recorded* — incorporate those
  by reference in fields 7/9 rather than duplicating them.
- Residual limitations (small-sample calibration is discrimination-in-principle not a measured
  false-positive rate; the owner remains an unblinded final judge over time; rubric outcomes are not
  market outcomes) are documented in [ADR-115](../../../docs/adr/115-experimental-rigor-protocol.md)
  — name them in the scope statement rather than pretending they are closed.
