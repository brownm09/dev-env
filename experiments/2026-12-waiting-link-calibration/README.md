# Calibrating the wait-link check

Tracking issue: [dev-env#1651](https://github.com/brownm09/dev-env/issues/1651). Check under test: `claude/scripts/stop-waiting-link-check.py`, added by [dev-env#1650](https://github.com/brownm09/dev-env/issues/1650) as a ledger-only diagnostic. The version at `2aaf6dc` is copied to [`check_at_2aaf6dc.py`](check_at_2aaf6dc.py). Decision: [ADR-184](../../docs/adr/184-wait-link-check-blocks-once.md), under [ADR-144](../../docs/adr/144-gate-calibration-pass-3-dimension.md).

## Question

When a session's final turn tells the user that something elsewhere waits on them (another session, a Terminal tab, a Switchyard run, a PR sign-off), does the message carry the link to get there? Can a pattern check answer that well enough to show its answer to the session? ADR-144 requires the check's hit rate on known-bad messages, its false-positive rate on known-good ones, and the margin to its bar, all measured on real messages.

## Pre-registration

The pre-registration was posted on the issue before any label was read: https://github.com/brownm09/dev-env/issues/1651#issuecomment-8018761498. In summary:

- **Split.** Messages with `id % 4` in {0, 1} form the design half. Errors are read there and the patterns revised there. Messages with `id % 4` in {2, 3} form the held-out half, scored once per version and never read while revising.
- **Bar for showing the check to sessions:** at most 5% of held-out `good` and `not-a-wait` messages flagged, and at least 50% of held-out `bad` messages caught.

## Corpus

1. **Source.** All 1,713 main-session transcripts on ANGSTROM-B modified since 2026-12-13, the day the check merged, through 2026-12-23. That's ten days, against the two weeks the issue planned, because the user asked to start early. LETHEON's transcripts and ledger weren't reachable.
2. **Surfaces.** Every place a turn spoke to the user: assistant text, each `AskUserQuestion` question with its options, and the `wrap_up` ask and recap. That's 19,600 surfaces in all.
3. **Candidates** ([`extract.py`](extract.py)). A surface is kept when a pattern broader than any version of the check matches it (`waiting for you`, `needs your`, `terminal tab`, `your sign-off` and similar), so the corpus holds the check's misses too. De-duplicated by exact text: **1,323 messages**.
4. **Labels.** Four Sonnet agents labeled the messages, one per `id % 4` shard, against [`label_instructions.md`](label_instructions.md), the written rule restated. They never saw the check or its patterns.

   | # | Label | Meaning | Count |
   |---|---|---|---|
   | 1 | `good` | A wait elsewhere, with every link the rule requires | 462 |
   | 2 | `bad`, in scope | A wait in a session, Terminal tab, Switchyard run or PR, missing a required link | 159 |
   | 3 | `bad`, `other` | A wait the check doesn't cover (a deploy approval, a browser sign-in), missing its link | 48 |
   | 4 | `not-a-wait` | The session's own question, a discussion of the rule, a future wait, nothing waiting | 654 |

   Known-good means rows 1 and 4, where the check should stay quiet. Known-bad means row 2, where it should fire. Row 3 is reported but not scored.

[`corpus.jsonl`](corpus.jsonl) holds each message's id, text hash, session id, time, surface, label and kind. dev-env is public and some transcripts are from private repos, so **no message text is committed**. [`results.json`](results.json) adds each version's reading per message. To re-score on the machine that holds the transcripts, run `py -3 extract.py`, then `py -3 score.py --half heldout` (or `--hook check_at_2aaf6dc.py`). Messages whose text is no longer on disk are counted as missing, not scored.

## Results

| # | Version | Half | Known-good flagged (false positives) | Known-bad flagged (hits) |
|---|---|---|---|---|
| 1 | Current, `2aaf6dc` | design | 8 / 558 (1.4%) | 16 / 77 (21%) |
| 2 | Revised | design | 22 / 558 (3.9%) | 58 / 77 (75%) |
| 3 | Current, `2aaf6dc` | **held-out** | **6 / 558 (1.1%)** | **18 / 82 (22%)** |
| 4 | Revised | **held-out** | **22 / 558 (3.9%)** | **59 / 82 (72%)** |

On the 21 out-of-scope `bad` messages in the held-out half, neither version fired. On the design half's 27, the revision fired on 4.

**Margin.** The held-out bar allows 27 false positives out of 558. The revision has 22, so the margin is 5 messages, or 0.9 percentage points. Its hit rate clears the 50% bar by 18 messages. The current check misses the hit bar by 23 messages.

### Why the current check missed

On the design half, the current check missed 61 of 77 bad waits. From the miss list:

1. **PRs named only by number** ("6 PRs are waiting for your sign-off"): `PR` wasn't a subject word. These came mostly from Switchyard burn-down reports and coordinators' recaps.
2. **Terminal tabs** (the incident in the issue's latest comment): neither the tab nor `#terminal/` was known to the check.
3. **A PR URL anywhere excused everything,** including a session wait whose session link was missing.
4. **Wording:** "escalations need you", "PRs wait for your sign-off" (`wait`, not `waits`), "waits for the token", and "the manager ... is waiting on you" (`manager` wasn't a subject word).

### What the revision changes, and where each part came from

Every change traces to a design-half miss or false positive:

| # | Change | From |
|---|---|---|
| 1 | Per-kind links: a Terminal tab needs `#terminal/`; a session (and a manager, coordinator or successor) needs `#local_`; Switchyard needs a PR URL, a filled-in command or the session link; a PR, merge, sign-off or readout needs a PR URL or the session link | Misses 2 and 3; the rule's "leads with the session" |
| 2 | Wait words: `wait for/on`, `needs you`, `waits for the ... token`, `type the ... token` | Miss 4 |
| 3 | `this session` is the writer, not a session elsewhere | False positives where a session talked about its own sign-off |
| 4 | Quoted names are not waits (a `"Waiting on you"` step title) | False positives in workstream reports |
| 5 | Not a wait now: "no session is waiting", "will/then/without ... need", "when/if/once ... waits", "your next message" | False positives on status lines and future sign-offs |

The first draft of the revision, before changes 3 to 5, flagged 6.8% of the design half's known-good messages. The final revision flags 3.9%.

### What still errs (held-out)

- **22 false positives:** 21 are labeled `not-a-wait`: the session's own question or sign-off readout, often while it discusses this rule (12), a sign-off or approval still to come, in wording the exclusions miss (5), cards or queued starts in the writing session (3), and a count of PRs the status script couldn't read (1). The one known-good message flagged gives the Switchyard resume as `node bin/switchyard.mjs resume ...`, which the command pattern doesn't recognize. That fix was found on the held-out half, so it isn't made here (see Limitations).
- **23 misses:** waits whose sentence names no subject ("it waits for your Approve merge tick"), "the last step is your sign-off", and session waits the sentence names only by title ("Physique and focus has started waiting on you").

## Decision

**The revised check blocks once at Stop.** The user chose this over a next-prompt note, staying ledger-only, or retiring the check (AskUserQuestion, 2026-12-23; [ADR-184](../../docs/adr/184-wait-link-check-blocks-once.md)). A flag exits 2 with an ASCII message naming the sentence and the link it needs. A Stop that re-fires after any gate blocked is skipped, so each turn is held at most once. Each flag is still written to the ledger, which is the tripwire: if the ledger's daily flags rise well above the corpus rate (165 flagged messages in ten days, about 16 a day), or the user reports a wrong block, re-run `score.py` on fresh transcripts.

## Limitations

- **Ten days, one machine.** The issue planned two weeks of the ledger from both machines.
- **One labeler per message, no second coder.** The labelers flagged their judgment calls (deploy approvals, future sign-offs, the session's own readouts). Their reported calls on those cases agree across the four shards, but no one re-read the labels.
- **The patterns were tuned on the design half.** The held-out half guards against that once. A further change, including the `switchyard.mjs` form above, must be scored on transcripts newer than 2026-12-23: [dev-env#1780](https://github.com/brownm09/dev-env/issues/1780).
- **The rate is per message, not per turn.** The hook reads only the final turn, so the count of blocks a day is lower than the count of flagged messages.
