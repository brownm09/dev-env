# Usability testing for UI/UX changes: which methods, and is a rule worth it

**Issue:** [dev-env#1478](https://github.com/brownm09/dev-env/issues/1478) · **Date:** 2026-12-07 ·
**Related:** [#1458](https://github.com/brownm09/dev-env/issues/1458),
[#1460](https://github.com/brownm09/dev-env/issues/1460) (Pass 3 User experience),
[#1462](https://github.com/brownm09/dev-env/issues/1462) (the sign-off queue),
[ADR-170](../adr/170-design-sign-off-before-merge.md), [ADR-171](../adr/171-pass-3-user-experience-and-tradeoff-points.md)

## 1. The question

The user asked whether UI/UX work in their sessions is ever tested for usability, or only reasoned
about. Today it is reasoned about twice: Pass 3's User experience dimension (ADR-171) at plan time,
and `/review` after the diff exists. Neither watches anyone use the result.

The one check after the fact so far is the walkthrough in
[PR #1469](https://github.com/brownm09/dev-env/pull/1469) (#1462's criterion 4): the agent that built
the sign-off queue clicked through three fixture PRs in the browser pane and counted screens and
actions. It found one real bug (a browser sends `Origin: null` under `Referrer-Policy: no-referrer`,
so Approve was refused). But the tester wrote the page, knew where everything was, and followed a
script, so it measured whether the flow works, not whether someone new to the page can use it.

## 2. What "usable" means here

- **ISO 9241-11:2018** frames usability as an outcome of use: specified users achieving specified
  goals with effectiveness, efficiency and satisfaction in a specified context of use. The standard's
  exact wording is **unverified**: its preview could not be loaded (403, and the browser preview
  needs its terms accepted; [dev-env#1471](https://github.com/brownm09/dev-env/issues/1471)).
  [S1]
- **The Nielsen Norman Group** splits it into learnability, efficiency, memorability, errors and
  satisfaction. [S2]

**Who the "specified users" are in these repos.** The people-facing interfaces here (the sign-off
queue, lifting-logbook's web app, hook and skill output read in a terminal) have a population of
one person: the user. Session-facing output (a hook's message, a skill's instructions, a review
comment another session parses) has a population of model sessions. That changes the economics:

1. For **people-facing** UI, a test with the user is a test with the whole population, but it spends
   the one resource the sign-off flow already competes for: their attention.
2. For **session-facing** output, a fresh model session is not a stand-in for the user; it is a real
   member of the population. A task test by one is the closest thing to a real user test that exists
   for that output.

## 3. Methods compared

Costs: tokens are on the **subscription** (the Claude desktop app's sign-in), not the API.
Estimates are marked; the fresh-agent figure is measured (section 4).

| # | Method | What it measures | What it misses when the tester is a model | Tokens | The user's attention |
|---|---|---|---|---|---|
| 1 | **Heuristic evaluation**: evaluators judge the UI against a list of principles, such as Nielsen's ten | Likely violations of known principles, found without users. NN/g recommends 3-5 evaluators working independently, since each misses some problems [S3]; single evaluators found 42% of major and 32% of minor problems in six case studies, and heuristic evaluation and user testing each find problems the other misses [S4] | Model evaluators overlap little with experts: GPT-4o found 21.2% of the problems experts found, did worst on flexibility, control and efficiency, and reported hallucinated problems [S13]; 52% of GPT-4's suggestions were rated fully accurate, and experts found 62 violations it missed against 29 it shared [S12]. One study points the other way (snippet only) [S14]. When the evaluator is the agent that built the UI, it is not independent either | Estimate: one model pass over each screen, tens of thousands | None |
| 2 | **Cognitive walkthrough**: step through a task asking, at each step, will users try the right thing, notice the action, connect it to their goal, and see progress [S5] | Learnability for a new user, from a reviewer's model of that user. NN/g: it does not involve users and suits new or unfamiliar workflows [S5]. Original method: Polson et al. 1992 [S6] (citation confirmed; text not loaded) | A model walking through completed more tasks than humans and took more optimal paths, and found fewer of the humans' failure points until it was prompted further [S15]. Run by the author, it is the #1469 walkthrough: the author can't un-know the layout | Estimate: similar to row 1 | None |
| 3 | **Task test by a fresh agent**: a subagent that never saw the code, design or PR gets only the running UI and the user's goals, thinks aloud, and records success, steps, first action, errors and hesitations | Effectiveness and efficiency on concrete tasks; where the words and layout mislead someone new; for session-facing output, the real thing. Thinking aloud is what surfaces misconceptions [S7] | It over-succeeds compared with people [S15] and reads page text a person skims (it zoomed in on a small help line a person might never read). It has tools people lack (an accessibility tree, a script call). It can't report satisfaction, fatigue or visual salience the way a person does; simulated participants read as "not like real humans" to UX researchers [S11]. It is one participant, and its reports include false positives, so each needs checking (section 4). The primary sources agree a model can pilot or complement user research, not replace it [S16][S17][S18] | Measured: about 108,000 for five tasks plus an accessibility check, 44 seconds (section 4) | None, until the user reads the result at sign-off |
| 4 | **Moderated test with the user**, scored with SUS or a one-question post-task rating | The real user doing real tasks: effectiveness, efficiency and satisfaction, all three ISO components. SUS is a ten-item questionnaire on a 0-100 scale that is not a percentage, with an average near 68 across 500 studies [S9]. A single 7-point post-task question (the format later called the Single Ease Question) was among the most sensitive one-question ratings at small samples [S10] | Nothing about the tester: the tester is the population. What it misses is statistical weight: NN/g warns that numbers from 5 users should not inform design decisions and quantitative studies usually need more than 30 [S9][S8]. A SUS score from one person is an anecdote; its value is the conversation, not the number. SUS's 1996 source was read only as a catalogue entry, and the 2013 retrospective and the adjective scale paper failed to load [S19][S20] | Small: the session sets up the UI and records answers | The most of any method: estimated 5-15 minutes per UI, on top of reading the sign-off readout |
| 5 | **First-click test**: is the first click on a task the right one | Whether labels and placement lead to the right first step. The usual figure, 87% success after a right first click against 46% after a wrong one, comes from Bailey et al. 2009 [S21], which could not be loaded (snippet only), and a later replication reportedly didn't match (snippet only) | A model's first click follows text match over the whole page, which it reads in full; a person scans. As a separate study it adds little over row 3, which records the first action anyway | Folded into row 3 | None |
| 6 | **Automated accessibility scan**, such as axe-core | Machine-checkable WCAG 2.2 failures [S22]. axe-core's own claim is that it finds on average 57% of WCAG issues automatically, aiming at no false positives [S23]; on a page built with known barriers, the best of the tools GOV.UK tried found 37% (41% counting manual-check prompts) [S24]. W3C: tools "can not determine accessibility, they can only assist" [S25] | Nothing model-specific: it is deterministic. It misses most barriers that need judgement (meaningful alt text, a sensible reading order, clear errors), which is why W3C says human judgement is required [S25] | None for the scan itself | None |

### What each method is for here

- **Rows 1 and 2 already happen.** Pass 3's User experience dimension is a heuristic review at plan
  time (ADR-171 cites Nielsen's heuristics), and a walkthrough by the author is what #1469 did. Run
  again by the same agent after the build, they add little, and the model-evaluator studies show low
  agreement with experts.
- **Row 3 is the only method that is cheap in the user's attention and puts someone who doesn't know
  the design in front of the UI.** Its failures are real signals (section 4); its passes are weak
  evidence, because models over-succeed.
- **Row 4 is the only method with a real person,** and here that person is the whole population.
  SUS's number means little at n=1, so the useful form is the user trying the tasks, not filling in a
  questionnaire.
- **Row 5 is a column of row 3,** not a separate study.
- **Row 6 is cheap where a scanner runs** (lifting-logbook already runs Playwright, so axe-core's
  Playwright package would be one dependency). Where none runs, the fresh agent's accessibility-tree
  check of a short WCAG list is a partial substitute, and says so.

## 4. Tier 0 probe: one fresh-agent task test of the sign-off queue

Declared on #1478 before it ran
([comment](https://github.com/brownm09/dev-env/issues/1478#issuecomment-7487040567)): n=1, one
interface, no calibration against a page with planted defects. Its legal endings are "signal —
escalate to Tier 1", "infeasible as specified" or "shelved — untested".

**Setup.** `py -3 claude/scripts/tests/test_signoff_queue.py --demo` (three fixture PRs; nothing
written to GitHub). A Sonnet subagent got the page URL, a one-paragraph scenario and five goals
("approve the first one", "leave the second for later without recording a decision", ...), and was
told to use only the browser tools, never the code, the design record or PR #1469. Its full report is
in the PR that closes #1478.

**Result.** Every task done, each in the shortest path (1 click for approve, hold and stop; open the
box, type, click for a change request), first action right every time. It reported seven problems.
Checked against `claude/scripts/signoff-queue.py`:

| # | Reported | Checked | Status |
|---|---|---|---|
| 1 | The done screen says "3 of 3 answered, 1 held or skipped", though Hold records nothing | Line 482 writes exactly that | Confirmed |
| 2 | The rendered readout shows its own Approve merge checkbox (accessible name "on") beside the page's Approve merge button | The readout is GitHub's `body_html`, which renders the task-list box | Confirmed |
| 3 | The readout says "Request changes: reply below", but the reply box is above it on this page | `/signoff` Step 3 writes the line for the PR page | Confirmed |
| 4 | A merged PR offers Approve merge without saying what approving does after the merge | The page states "Merged before sign-off, flagged signoff-pending" only | Confirmed |
| 5 | The only explanation of what Approve and Hold write is a small grey help line | The `help` paragraph at line 451 | Confirmed (a judgement about salience) |
| 6 | The summary table's header cells read as generic | The page writes `<th>` cells | Not confirmed: a false positive |
| 7 | All three readouts are identical | Fixture data | Not a page problem |

Five confirmed problems, none found by the #1469 walkthrough, at about 108,000 subscription tokens
and none of the user's attention; filed as
[dev-env#1479](https://github.com/brownm09/dev-env/issues/1479). One report was false, which is why
the rule makes checking each report part of the record.

**Ending: signal — escalate to Tier 1.** This shows the form is feasible and surfaced something; it
does not show the method finds more than another method, how often it misses, or how many of its
reports are false in general. That needs a calibration run against a page with planted defects
(known-bad) and a page with none found by people (known-good), filed as [dev-env#1481](https://github.com/brownm09/dev-env/issues/1481).

## 5. Recommendation: adopt a rule

Adopt, for every PR whose `## Design sign-off` says `Required: yes` because it changes UI/UX
(anything a person or session sees or does differently):

1. **A task test by a fresh agent** (row 3), before `/signoff`, recorded in the PR body's
   `## Usability evidence` section in a fixed form: the tester and what it was given, the UI and
   commit tested, the tokens spent, one row per task (done, actions against the shortest path, first
   action right, errors, hesitations), and one row per problem it reported, checked against the code
   and fixed in the PR or filed. A pass is not proof; a failure is a finding.
2. **An accessibility check for a web page** (row 6): the project's scanner where one runs, otherwise
   the tester's accessibility-tree check, labelled as partial.
3. **The user's own test, offered and not required** (row 4): the sign-off readout carries the
   evidence and the command that opens the UI, so the user can try the same tasks before approving.
   No questionnaire: at n=1 a SUS number means little.

Not adopted: a separate heuristic evaluation or cognitive walkthrough by the building agent (Pass 3
already does the first at plan time, and both are what #1469 did), SUS, and a separate first-click
test.

**Why adopt on this evidence.** The rule fills a gap (nothing checks a finished UI with anyone who
doesn't know it) using the one method that costs no attention, and its basis is the cited sources
plus that gap, not a measured comparison: the probe is Tier 0 and only says the form is feasible.
`/review` reports a missing or malformed record as a non-blocking finding, since whether a PR is
UI/UX is a model's judgement with no calibration corpus (ADR-144). Revisit it if the Tier 1
calibration finds the tester misses most planted defects, or if its confirmed findings stay at zero
across the next ten UI/UX PRs.

## 6. Sources

Status: **loaded** means the page's text was read (through a fetch tool that summarizes, so quotes
are near-verbatim); **snippet only** means a search result summary; **failed** names the error.

| # | Source | URL | Status | Used for |
|---|---|---|---|---|
| S1 | ISO 9241-11:2018, Ergonomics of human-system interaction, Part 11: Usability: definitions and concepts | https://www.iso.org/standard/63500.html | failed (403); the browsing platform https://www.iso.org/obp/ui/#iso:std:iso:9241:-11:ed-2:v1:en also 403. Wording unverified | Section 2 |
| S2 | Nielsen Norman Group, "Usability 101: Introduction to Usability" | https://www.nngroup.com/articles/usability-101-introduction-to-usability/ | loaded in #1460 (ADR-171's sources) | Section 2: five components |
| S3 | Nielsen Norman Group, "How to Conduct a Heuristic Evaluation" | https://www.nngroup.com/articles/how-to-conduct-a-heuristic-evaluation/ | loaded | Row 1: 3-5 evaluators; each misses some issues; "heuristic evaluations cannot replace user research" |
| S4 | Nielsen, "Usability Problems Found by Heuristic Evaluation" (NN/g summary of the CHI '92 work) | https://www.nngroup.com/articles/usability-problems-found-by-heuristic-evaluation/ | loaded | Row 1: 42% major, 32% minor per single evaluator; each method finds problems the other misses |
| S5 | Nielsen Norman Group, "Evaluate Interface Learnability with Cognitive Walkthroughs" | https://www.nngroup.com/articles/cognitive-walkthroughs/ | loaded | Row 2: the four questions; no users; new or unfamiliar workflows |
| S6 | Polson, Lewis, Rieman and Wharton, "Cognitive walkthroughs: a method for theory-based evaluation of user interfaces", International Journal of Man-Machine Studies 36(5), 1992, doi 10.1016/0020-7373(92)90039-N | https://api.crossref.org/works/10.1016%2F0020-7373%2892%2990039-N | citation loaded (Crossref); text not loaded | Row 2: the original method |
| S7 | Nielsen, "Thinking Aloud: The #1 Usability Tool", NN/g, 2012 | https://www.nngroup.com/articles/thinking-aloud-the-1-usability-tool/ | loaded | Row 3: think-aloud surfaces misconceptions |
| S8 | Budiu, "Quantitative vs. Qualitative Usability Testing", NN/g, 2017 | https://www.nngroup.com/articles/quant-vs-qual/ | loaded | Row 4: quantitative studies usually more than 30 users |
| S9 | Nielsen Norman Group, "How Do You Quantitatively Assess Usability?" (reports Sauro's 500-study SUS average) | https://www.nngroup.com/articles/measuring-perceived-usability/ | loaded | Row 4: ten items, 0-100 is not a percentage, average 68, numbers from 5 users shouldn't drive decisions |
| S10 | Sauro and Dumas, "Comparison of three one-question, post-task usability questionnaires", CHI 2009, doi 10.1145/1518701.1518946 | https://measuringu.com/wp-content/uploads/2017/07/Sauro_Dumas_CHI2009.pdf | loaded (the authors' PDF) | Row 4: one-question post-task ratings; Likert and SMEQ most sensitive at small samples |
| S11 | Lu et al., "UXAgent: An LLM Agent-Based Usability Testing Framework for Web Design", arXiv 2502.12561 | https://arxiv.org/html/2502.12561v3 | loaded | Row 3: researchers found the simulated data "not like real humans"; text-only input |
| S12 | Duan, Warner, Li and Hartmann, "Generating Automatic Feedback on UI Mockups with Large Language Models", CHI 2024, arXiv 2403.13139 | https://arxiv.org/html/2403.13139v1 | loaded | Row 1: 52% accurate; 62 expert-only against 29 shared violations; hallucinated overlap |
| S13 | Guerino et al., "Can GPT-4o Evaluate Usability Like Human Experts?", INTERACT 2025, arXiv 2506.16345 | https://arxiv.org/abs/2506.16345 | loaded (abstract) | Row 1: 21.2% overlap; weak on flexibility, control, efficiency; false positives |
| S14 | "Synthetic Heuristic Evaluation: A Comparison between AI- and Human-Powered Usability Evaluation", arXiv 2507.02306 | https://arxiv.org/pdf/2507.02306 | snippet only | Row 1: a contrary result, unchecked |
| S15 | Zhong, McDonald and Hsieh, "Synthetic Cognitive Walkthrough: Aligning Large Language Model Performance with Human Cognitive Walkthrough", arXiv 2512.03568 | https://arxiv.org/abs/2512.03568 | loaded (abstract) | Rows 2 and 3: models complete more tasks than humans; find fewer failure points without more prompting |
| S16 | Rosala and Moran, "Synthetic Users: If, When, and How to Use AI-Generated 'Research' Participants", NN/g, 2024 | https://www.nngroup.com/articles/synthetic-users/ | loaded | Row 3: "Do not use synthetic-user research as a replacement for real-user research" |
| S17 | Agnew et al., "The Illusion of Artificial Inclusion", CHI 2024, arXiv 2401.08572 | https://arxiv.org/abs/2401.08572 | loaded (abstract) | Row 3: substitution conflicts with the values of participant research |
| S18 | Hämäläinen, Tavast and Kunnari, "Evaluating Large Language Models in Generating Synthetic HCI Research Data: a Case Study", CHI 2023, doi 10.1145/3544548.3580688 | https://research.aalto.fi/en/publications/evaluating-large-language-models-in-generating-synthetic-hci-rese/ | loaded (abstract) | Row 3: findings must be validated with real data |
| S19 | Brooke, "SUS: A 'quick and dirty' usability scale", in Usability Evaluation in Industry, 1996 | https://verdi.cs.ucl.ac.uk/constructDB/publications/brooke-susa-1996.html | loaded (catalogue entry only) | Row 4: a low-cost scale for global assessments |
| S20 | Brooke, "SUS: A Retrospective", Journal of Usability Studies 8(2), 2013; Bangor, Kortum and Miller, "Determining What Individual SUS Scores Mean", JUS 4(3), 2009 | https://uxpajournal.org/sus-a-retrospective/ | failed (404 on every URL tried) | Not relied on |
| S21 | Bailey, Wolfson, Nall and Koyani, "Performance-Based Usability Testing: Metrics That Have the Greatest Impact for Improving a System's Usability", HCI International 2009, LNCS 5619 | https://link.springer.com/content/pdf/10.1007/978-3-642-02806-9_1.pdf | failed (sign-in redirect not followed); figures snippet only | Row 5 |
| S22 | W3C, Web Content Accessibility Guidelines (WCAG) 2.2, W3C Recommendation | https://www.w3.org/TR/WCAG22/ | loaded (most of the text) | Row 6: the four principles; conformance levels |
| S23 | Deque, axe-core README | https://github.com/dequelabs/axe-core | loaded | Row 6: "on average 57% of WCAG issues automatically" (the vendor's claim) |
| S24 | Duran, "What we found when we tested tools on the world's least-accessible webpage", GOV.UK accessibility blog, 2017 | https://accessibility.blog.gov.uk/2017/02/24/what-we-found-when-we-tested-tools-on-the-worlds-least-accessible-webpage/ | loaded | Row 6: best tool 37% (41% with manual prompts) |
| S25 | W3C WAI, "Selecting Web Accessibility Evaluation Tools" | https://www.w3.org/WAI/test-evaluate/tools/selecting/ | loaded | Row 6: tools can only assist; human judgement is required |
| S26 | Nielsen, "Why You Only Need to Test with 5 Users", NN/g, 2000 (from Nielsen and Landauer, INTERCHI '93) | https://www.nngroup.com/articles/why-you-only-need-to-test-with-5-users/ | loaded | Background: five comparable users find about 85% of problems; more for distinct user groups |

Not relied on, though loaded or found: NN/g "Usability Inspection Methods" summary
(https://www.nngroup.com/articles/summary-of-usability-inspection-methods/, loaded; doesn't state
the claim it was checked for); UXAgent's follow-up, arXiv 2504.09407 (abstract loaded); the
Nielsen and Molich 1990 paper (ACM 403; a scanned reprint gave no text); Spencer 2000 (no text);
the "~35% per evaluator" figure (secondary slides only).

### Searches run

Three research agents on 2026-12-07, Sonnet, all WebSearch in standard mode:

1. `nngroup cognitive walkthrough` (nngroup.com only)
2. `Nielsen Molich 1990 "Heuristic evaluation of user interfaces" CHI '90 abstract`
3. `ISO 9241-11:2018 usability definition "extent to which a system, product or service can be used by specified users"`
4. `Nielsen "Finding usability problems through heuristic evaluation" CHI 1992 single evaluator finds 35 percent`
5. `Spencer 2000 "The streamlined cognitive walkthrough method, working around social constraints encountered in a software development company" CHI 2000`
6. `Polson Lewis Rieman Wharton 1992 "Cognitive walkthroughs: a method for theory-based evaluation of user interfaces" International Journal of Man-Machine Studies 36(5) 741-773`
7. `Brooke "SUS: A Retrospective" Journal of Usability Studies 2013`
8. `Bangor Kortum Miller "Determining What Individual SUS Scores Mean" adjective rating scale Journal of Usability Studies`
9. `Bailey Wolfson Nall Koyani "Performance-Based Usability Testing: Metrics That Have the Greatest Impact for Improving a System's Usability"`
10. `Sauro Dumas "Comparison of three one-question, post-task usability questionnaires" CHI 2009`
11. `Jeff Sauro measuring usability with the System Usability Scale average 68`
12. `"first click" correct "87%" "46%" successful task completion Bailey Wolfson Nall Koyani`
13. `uxpajournal.org SUS retrospective Brooke "quick and dirty" "System Usability Scale" jus_brooke_feb2013`
14. `LLM agent simulated usability testing compared with human participants web`
15. `Hämäläinen Tavast Kunnari Evaluating Large Language Models in Generating Synthetic HCI Research Data: a Case Study`
16. `large language model heuristic evaluation compared with human experts usability violations GPT-4 study`

The source library (`claude/skills/sources.md`) had no usability entries before this report.
