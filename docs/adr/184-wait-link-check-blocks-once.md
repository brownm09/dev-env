# ADR-184: The Wait-Link Check Blocks Once at Stop, After Calibration

**Date:** 2026-12-23
**Status:** Accepted
**Closes:** [dev-env#1651](https://github.com/brownm09/dev-env/issues/1651)
**Tags:** hooks, stop, gates, calibration, sessions, links, terminal, switchyard, claude-md
**Related:** [ADR-144](144-gate-calibration-pass-3-dimension.md), [ADR-091](091-journal-stop-check-archive-reminder-blocking.md), [ADR-170](170-design-sign-off-before-merge.md) Amendment 7

---

## Context

The global rule in *User-Actionable References* says a wait on the user leads with the session holding it, `[title](#local_<id>)`, before any PR or readout URL. For Switchyard, it gives the PR URL or the filled-in command. Sessions keep breaking it: on 2026-12-23 a manager asked the user to type a token in a Terminal tab with neither the session link nor the tab link, and the user had to ask for it again ([comment](https://github.com/brownm09/dev-env/issues/1651#issuecomment-8018410177)).

[dev-env#1650](https://github.com/brownm09/dev-env/issues/1650) added `stop-waiting-link-check.py` as a ledger-only diagnostic. It was uncalibrated, so under ADR-144 it could report but not block. dev-env#1651 calibrated it on 1,323 real messages from ten days of transcripts (`experiments/2026-12-waiting-link-calibration/`), with a split-half design pre-registered on the issue. On the held-out half, the original patterns flagged 1.1% of fine messages but caught only 22% of linkless waits. A revision designed on the other half flagged 3.9% and caught 72%, against a pre-registered bar of at most 5% and at least 50%. Review of the PR then found cases it handled wrongly; the fixed version, which merges, flags 2.9% and catches 72% on the same held-out half, which by then had been read twice (the experiment README lists this deviation).

## Decision

1. **The revised patterns replace the original ones.** Each kind of wait needs its own link anywhere in the same surface: a Terminal tab needs `#terminal/<id>`; another session (child, manager, coordinator, successor) needs `#local_<id>`; a Switchyard run or escalation needs a PR URL, a filled-in `switchyard` command or the session link; a PR, merge, sign-off or readout needs a PR URL or the session link. The kind named first in a sentence decides the link, and a Terminal tab named anywhere in it also needs its tab link. A PR URL no longer excuses a session wait. `AskUserQuestion` questions are not scanned, since a question is the writer's own ask. "This session", "I need" and quoted titles, "no session is waiting", future or conditional waits, and "your next message" don't count as waits.
2. **It blocks once at Stop.** A flag exits 2 with an ASCII stderr message naming each sentence and the link it needs, so the session adds the link in a short follow-up before the user reads on. A Stop re-fired after any gate blocked (`stop_hook_active`) is skipped, so the check holds a turn at most once. A user prompt containing `skip wait-link` turns it off for that turn, the override for a run of wrong blocks. The user chose this through AskUserQuestion on 2026-12-23.
3. **The ledger stays as the tripwire.** Each flag is still appended to `~/.claude/scratch/waiting-link-check/ledger.jsonl`. A pattern change is scored with the experiment's `score.py --corpus` on a newly labeled corpus of transcripts newer than 2026-12-23, since the ten-day corpus has been seen ([dev-env#1780](https://github.com/brownm09/dev-env/issues/1780) re-checks after two weeks of blocking).
4. **The global rule names the Terminal tab link.**

## Alternatives considered

1. **A note at the user's next prompt.** Rejected by the user: the user has already read the linkless message by then, and that is the complaint.
2. **Stay ledger-only with the revised patterns.** Rejected: nothing would change for the user, who has asked for the link repeatedly.
3. **Retire the check and rely on the written rule.** Rejected: the rule alone failed on 159 of the 552 in-scope waits in the corpus (29%).
4. **A model judge at Stop.** Rejected: it would add cost and latency to every turn and need its own calibration. The pattern check reaches the bar.
5. **Keep accepting any link anywhere (the original rule).** Rejected: in 13 of the 61 design-half misses, a link elsewhere in the message excused a wait whose own link was missing, and the written rule puts the session first.

## Consequences

- About 15 messages a day were flagged across the ten days (151 of 1,323, merged version). The hook runs at every Stop on the turn just ended, so each message is scanned once, and several flagged surfaces in one turn make one block: blocks a day are at most that. Each block costs one short continuation. About 3 a day are wrong (30 in ten days), mostly a session's own PR or sign-off not yet asked for, or a description of the rule. For those, the stderr message tells the session to say so in one line.
- The check doesn't see waits outside its four kinds (deploy approvals, browser sign-ins: 48 linkless ones in the corpus), sentences that name no subject ("it waits for your Approve merge tick"), or whether the question was copied in full.
- Rollback is reverting the hook to exit 0, which leaves it ledger-only. No format changes.
