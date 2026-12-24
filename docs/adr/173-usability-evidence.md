# ADR-173: UI/UX Sign-Off PRs Carry Usability Evidence from a Fresh-Agent Task Test

**Date:** 2026-12-07
**Status:** Accepted
**Closes:** [dev-env#1478](https://github.com/brownm09/dev-env/issues/1478)
**Tags:** ux, usability, accessibility, review, sign-off, testing, design, claude-md
**Related:** [ADR-170](170-design-sign-off-before-merge.md), [ADR-171](171-pass-3-user-experience-and-tradeoff-points.md), [ADR-144](144-gate-calibration-pass-3-dimension.md), [ADR-115](115-experimental-rigor-protocol.md)

---

## Context

UI/UX changes were reasoned about at plan time (Pass 3's User experience dimension, ADR-171) and in
`/review`, then put to the user for sign-off (ADR-170). Nobody new to a finished UI ever used it. The
only check after the fact was the walkthrough in
[PR #1469](https://github.com/brownm09/dev-env/pull/1469), run by the agent that built the page: it
showed the flow worked, not that the page was usable by someone who hadn't designed it. The user
asked on 2026-12-07 whether UI/UX work is ever tested for usability, click tests or the like, or only
reasoned about.

The research report, [`docs/research/2026-12-usability-testing-for-ui-changes.md`](../research/2026-12-usability-testing-for-ui-changes.md),
compares six methods on what each measures, what it misses when a model is the tester, and what it
costs in tokens and in the user's attention, with primary sources. Two facts shape the decision:

1. **The populations are small and known.** People-facing UI here has one user. Session-facing
   output (hook messages, skill instructions) has model sessions as its users, so a fresh session is a
   real member of that population.
2. **Model testers over-succeed and over-report.** A model walkthrough completed more tasks than
   people and found fewer of their failure points
   ([Zhong et al.](https://arxiv.org/abs/2512.03568)); model heuristic evaluators overlapped little
   with experts and reported problems that weren't there
   ([Guerino et al.](https://arxiv.org/abs/2506.16345),
   [Duan et al.](https://arxiv.org/html/2403.13139v1)). Primary sources agree a model can pilot or
   complement user research, not replace it
   ([NN/g, Synthetic Users](https://www.nngroup.com/articles/synthetic-users/)).

## Decision

1. **Every `Required: yes` PR has a `## Usability evidence` section.** When the PR changes what a
   person or session sees or does, the section records a task test by a fresh subagent that was
   never shown the code, design, issue or PR: it gets the running UI (on fixture data or another
   place where nothing real is written), a scenario and 3-5 of the user's goals, thinks aloud, and
   reports per task whether it finished, its actions against the shortest path, whether its first
   action was right, its errors and its hesitations. Otherwise the section says `Not applicable` and
   why.
2. **A web page also gets an accessibility check:** the project's scanner where one runs, otherwise
   the tester's accessibility-tree check, recorded as partial, since tools only assist and can't
   establish WCAG 2.2 conformance ([W3C WAI](https://www.w3.org/WAI/test-evaluate/tools/selecting/)).
3. **Every reported problem is checked against the code,** then fixed in the PR (the task re-run) or
   filed. A pass is weak evidence; a failure or hesitation is a finding.
4. **One form, one file.** [`claude/templates/usability-evidence.md`](../../claude/templates/usability-evidence.md)
   holds the steps and the PR-body form. `/review` Step 2h checks the section against it and reports
   gaps as non-blocking findings. `/signoff` copies it into the readout after Design decisions, with
   a **Try it yourself** line so the user can run the same tasks before approving; that is offered,
   not required.
5. **The rule line is in `claude/CLAUDE.md`** beside the sign-off rule; its story is
   [Detail: Usability evidence](../REFERENCE.md#detail-usability-evidence) (ADR-159).

## Alternatives considered

1. **No rule; keep Pass 3 and `/review`.** Rejected: neither puts anyone new in front of the built
   UI, which is the gap the user asked about.
2. **A heuristic evaluation or cognitive walkthrough by the agent that built the UI.** Rejected:
   Pass 3 already applies Nielsen's heuristics at plan time, the author can't un-know the layout (the
   #1469 walkthrough is this method), and model evaluators agree little with experts.
3. **A moderated test with the user, scored with SUS, on every UI PR.** Rejected as a requirement:
   it is the only test with a real person, but it costs the attention the sign-off already spends,
   and a SUS number from one respondent says little (NN/g: numbers from five users shouldn't drive
   design decisions). Kept as the optional **Try it yourself**.
4. **A separate first-click test.** Rejected: the task table records whether the first action was
   right, and the first-click success figures could not be verified from their source.
5. **An automated accessibility scan alone.** Rejected: the best tools find well under two-thirds of
   barriers (axe-core claims 57% on average; GOV.UK's best tool found 37-41%), and a scan says
   nothing about whether tasks can be done.
6. **Block the merge on a missing section.** Rejected: whether a PR changes UI/UX is a model's
   judgement with no calibration corpus, so under ADR-144 the check may report, not block.
7. **Run a Tier 1 experiment before adopting.** Rejected as a precondition: the rule fills a gap with
   the only method that costs no attention, and makes no comparative claim. The experiment is
   filed as [dev-env#1481](https://github.com/brownm09/dev-env/issues/1481) and decides whether the
   rule stays.

## Consequences

- **First trial (a Tier 0 probe, declared on #1478 before it ran).** On the sign-off queue's demo
  page the tester finished all five tasks in the shortest path and reported seven problems: five
  confirmed in the code, none of them found by the #1469 walkthrough, filed as
  [dev-env#1479](https://github.com/brownm09/dev-env/issues/1479); one false; one about fixture data.
  About 108,000 subagent tokens on the subscription, 44 seconds, none of the user's attention. The
  probe ends "signal — escalate to Tier 1": it shows the form works and can surface problems, not how
  often the tester misses one.
- Each UI/UX PR now spends a subagent run (around 100,000 tokens for five tasks) plus the time to
  check its reports.
- The readout grows by one section; the sign-off queue shows it with no code change, since it renders
  the readout as GitHub does.
- The readout now copies text the PR's author wrote, which could carry a ticked Approve merge box
  line. So the merge gate (`_signoff_gate.approved`) counts only a readout's first box line, and
  `/signoff` drops box-shaped lines and HTML comments from what it copies (found in this PR's
  review; ADR-170's gate is otherwise unchanged).
- `claude/CLAUDE.md` was at its 95,800-byte ceiling once #1484's design-record rule landed the same
  day. This rule tightens the sign-off rule's wording (its detail lives in REFERENCE) and still
  raises the ceiling to 96,000 (at 95,956 bytes); the trim back is
  [dev-env#1486](https://github.com/brownm09/dev-env/issues/1486).
- **Revisit** when dev-env#1481's calibration reports, or if ten UI/UX PRs in a row record no
  confirmed problem. The first trigger was answered on 2026-12-07 (Amendment 1): keep.

## Amendment 1 (2026-12-07): calibration result, keep

[dev-env#1481](https://github.com/brownm09/dev-env/issues/1481) ran the Tier 1 calibration that
alternative 7 deferred, pre-registered on the issue before any run. Fresh Sonnet testers used three
dev-env UIs (the sign-off queue page, `hook-timing-report.py` and the canonical-mutate-guard's block
message), each as on main and with planted defects (14 in all, of five kinds), three runs of each. A blinded
Opus scorer, calibrated first, counted which defects each report identified.

- **Verdict: supported.** The testers reported 41 of 42 defects on their tasks' paths (0.976,
  against a bar of 0.60). The scorer matched 3 of 42 cells on the clean UIs, and all three matched
  a real problem on main.
- **False reports:** about one in eight problems a tester raised about the UI was wrong (0.128 on
  the clean UIs, between about 0.11 and 0.17 depending on how the checker's inconsistent classes of
  repeated reports are read). Of the 11 on the clean UIs, 5 misread the page as the tools showed it
  (a label not shown as tied to its text box, `<code>` text dropped), 2 misread what the timing
  report's numbers mean, 3 were hesitations the tester resolved correctly (twice over a control its
  own description explains, once over the report's window), and 1 judged a correct pointer wrong.
  That supports decision 3: check every reported problem against the code before acting on it.
- **Cost:** 90,000 to 110,000 subagent tokens per tester run on the subscription; most of it is
  the fixed context every subagent loads.
- **Decision: keep the rule unchanged.** No defect kind fell to the pre-registered tightening bar
  (the lowest was missing feedback, 8 of 9), and the false-report rate stayed far under 0.5.
- **Scope:** defects on the paths of the PR's own tasks, in these three UIs, with the template at
  `acd61e9`. It says nothing about problems off those paths or about people-facing UIs elsewhere,
  so a pass remains weak evidence, as decision 3 says.

Harness, per-run results and the verdict audit:
[`experiments/2026-12-usability-tester-calibration/`](../../experiments/2026-12-usability-tester-calibration/results.md).
The second revisit trigger stands.

## Amendment (2026-12-07) — a trivial confirmed problem may be accepted

Decision 3 said every confirmed problem is fixed in the PR or filed. Three fresh-agent runs of the
template in a row ([PR #1496](https://github.com/brownm09/dev-env/pull/1496), problem rows 10, 15
and 29) asked whether a trivial one, such as a small help line the tester paused over, really costs
an issue. The user decided ([dev-env#1495](https://github.com/brownm09/dev-env/issues/1495)) to add
a third disposition, `accepted: <why>`, for a confirmed problem that stopped no task, cost no wrong
action, loses or writes nothing, and isn't from a `fail` or `partial` accessibility check. The reason is carried into the
`/signoff` readout, where the user can still ask for the fix; `/review` Step 2h reports an
`accepted` problem that doesn't meet that bar.

- **Rejected: keep fix-or-file and say so plainly.** Nothing slips through, but every cosmetic
  nit becomes an issue nobody will prioritise, and the backlog grows with noise.
- **Rejected: always fix a trivial one in the PR.** Keeps the backlog clean, but forces another
  commit and task re-run for cosmetic points, the loop #1496 had to stop by rule.
- **Cost of the choice:** a session could use `accepted` to skip a fix it should make. The bar
  above, the user reading each reason before approving, and Step 2h's check bound that.

## Amendment (2026-12-10) — desktop and phone sizes, and native mobile apps

The task test ran once, at whatever size the browser opened, and `/signoff` added one phone
screenshot in one theme. Nothing exercised a page's phone layout or touch, and a native mobile app
(lifting-logbook's Expo app) had no path at all, though an Android emulator was set up for it. The
user asked that web UIs be checked at both sizes and mobile UIs handled
([dev-env#1575](https://github.com/brownm09/dev-env/issues/1575)), and chose how:

- **The same tester repeats the tasks at the second size.** A web page used on phones is tested at
  desktop (1280 by 800) then phone (375 by 812, touch emulated by the built-in browser's mobile
  preset), one task table per size. A page reachable only on the machine serving it, or that its
  project calls desktop-only, is tested at desktop size and says why. A native app runs its tasks on
  the Android emulator `pixel_8_api_36`, driven with `adb`; iOS isn't available and is recorded as
  untested.
- **Rejected: a second fresh tester for the second size.** It would catch first-use confusion
  peculiar to the phone layout, which the repeating tester, already knowing the UI, can miss, but
  it doubles the cost (about 100,000 subscription tokens per run, Amendment 1).
- **Rejected: screenshots and measurements only at phone size.** Cheapest, but menus, taps and
  scrolling at phone size are never used, which is what the user asked to have checked.
- **Measured, not judged, at phone size.** The session adds two accessibility rows itself: no
  sideways scrolling at 320 CSS px ([WCAG 2.2 SC 1.4.10](https://www.w3.org/TR/WCAG22/#reflow))
  and controls of at least 24 by 24 CSS px
  ([SC 2.5.8](https://www.w3.org/TR/WCAG22/#target-size-minimum)); for a native app, every
  tappable element named and at least 48 by 48 dp
  ([Android accessibility guidance](https://developer.android.com/guide/topics/ui/accessibility/apps)).
- **Screenshots follow the sizes tested:** every theme at desktop and phone size (ADR-170's Step 2b
  had phone in one theme only), and light and dark from the emulator for a native app. `/review`
  Step 2h reports a one-size test with no desktop-only reason, and a readout missing its phone
  images, as non-blocking gaps.
- **Cost of the choice:** roughly 30 to 50 percent more tester tokens on a page used on phones,
  and a blind spot for first-use confusion that appears only on the phone. Calibration
  (Amendment 1) covered one size; the second-size run is uncalibrated, so its findings stay
  non-blocking like the rest.

## Amendment (2026-12-22) — the tester logs its actions instead of thinking aloud

On 2026-12-15 a tester run was stopped by a safeguard that read the prompt as a request for the
model's internal reasoning
([Claude Code errors](https://code.claude.com/docs/en/errors#safeguards-flagged-a-request-for-claudes-reasoning)).
The prompt asked for "one think-aloud line before and after each action", as the template said, and
dev-env PR #1693 was left with no usability evidence for that commit
([dev-env#1695](https://github.com/brownm09/dev-env/issues/1695)).

- **Decision 1 now reads "logs its actions" for "thinks aloud".** The template asks the tester to
  note each action, what the UI showed after it, and where it wasn't sure what to do or what a word
  meant, and its report carries that as an action log. These are the parts of the report the form
  uses: actions, errors, hesitations and confusing words.
- **A safeguard stop is recorded, not retried:** `Not run`, quoting the error, with the prompt kept
  so the wording can be fixed.
- **No new calibration.** Amendment 1's scorer counted a defect as found only from the task table,
  the accessibility table or "Anything confusing", never from a think-aloud line alone, and those
  parts are unchanged. The tester's prompt did change, so Amendment 1's scope (the template at
  `acd61e9`) no longer covers the current wording exactly; its second revisit trigger stands.
- **Rejected: keep "think aloud" and retry when stopped.** The stop isn't every run (the same
  words passed on 2026-12-14), so a retry would often work, but a stopped run leaves a PR without
  evidence, and the safeguard's own documentation says to change such wording.
- **Cost of the choice:** a tester no longer explains why it chose an action, so a wrong turn's
  cause is inferred from the log, not read from the tester. The report form never had a place for
  that explanation.

## Amendment (2026-12-23) — a text read's name, role or layout problem is checked in the tree

In the lifting-logbook workout-timer test on 2026-12-23, the built-in browser's `read_page` and
`get_page_text` gave element text, not the accessibility tree. The tester reported a chevron in a
button's name that Chrome's tree didn't have, since the chevron was `aria-hidden`
(lifting-logbook#2806, [dev-env#1760](https://github.com/brownm09/dev-env/issues/1760)).

- **Decision.** The tester marks a name, role or layout problem it saw only in a text read
  `unconfirmed (from <the read>)`. Before filing or fixing one, the session checks it in the
  running page, at the size where it was seen. Names and roles come from the accessibility tree,
  read with Playwright or the Chrome DevTools Protocol; layout comes from those or from the
  page-script tool. The session quotes what the check shows in the problem table. A pass from a
  text read names that read in its evidence.
- **Rejected: trust the text read.** The incident shows it misreports names.
- **Rejected: have the tester run Playwright.** That needs installs and setup outside the tester's
  rules, and the tester's job is to use the UI, not to check it.
- **Rejected: a hook or gate.** Whether a problem came from a text read is a model's judgement with
  no calibration corpus ([ADR-144](144-gate-calibration-pass-3-dimension.md)).
- **Cost of the choice:** a few tool calls per affected problem, and sometimes a scratch Playwright
  install. Revisit if the built-in browser's reads start returning the real tree.

## References

The full source list, with each source's load status and the searches run, is section 6 of the
research report. Sources cited above: Zhong, McDonald and Hsieh, arXiv 2512.03568 (abstract);
Guerino et al., INTERACT 2025, arXiv 2506.16345 (abstract); Duan et al., CHI 2024, arXiv 2403.13139;
Rosala and Moran, NN/g 2024; W3C WAI, Selecting Web Accessibility Evaluation Tools; NN/g, How Do You
Quantitatively Assess Usability?
(https://www.nngroup.com/articles/measuring-perceived-usability/); axe-core README
(https://github.com/dequelabs/axe-core); Duran, GOV.UK accessibility blog, 2017
(https://accessibility.blog.gov.uk/2017/02/24/what-we-found-when-we-tested-tools-on-the-worlds-least-accessible-webpage/).
