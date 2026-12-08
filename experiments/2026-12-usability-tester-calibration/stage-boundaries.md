# Stage boundaries (field 11's stop rule)

Units are the `subagent_tokens` figure the Agent tool reports per subagent, on the subscription.
Only unit counts and spend are read here, never scores.

## Stage boundary — usability-tester-calibration, before the tester stages

Spent: 484,043 tokens (scorer calibration 93,505 + 93,401; checker calibration 148,607 + 148,530), of a 3,000,000 cap. No failed calls.

Measured: a scorer call costs 93k, not the 15k estimated; a checker call 148k, not 40k. Both calls made one to five tool calls, so nearly all of each figure is the fixed context every `general-purpose` subagent loads (system prompt, global and project instructions, tool schemas), about 90k, which the pre-registration's estimates left out. Testers pay the same floor.

Remaining, re-projected from measured units:
- testers, signoff: 6 x 130k (90k floor + page reads; the #1478 probe's 108k predates two instruction-file growths) = 780k
- testers, timing: 6 x 100k = 600k
- testers, hookmsg: 6 x 95k = 570k
- detection scorer: 18 x 93k (measured) = 1,674k
- problem checker: 6 x 148k (signoff, measured) + 12 x 110k (timing and hookmsg: smaller sources) = 2,208k

Projected 5,832k remaining against 2,516k available. **Does not fit.** Stopped before any tester call; the owner was asked to raise the cap, reduce scope, or shelve.

**Owner's answer (2026-12-07, in the session):** raise the cap to 7,000,000 and run the design as frozen. Projected 6,316k against 7,000k: fits, margin 684k. Logged as deviation 1 (the cap, not the design, changed).

## Stage boundary — usability-tester-calibration, before the detection scorer

Spent: 2,247,123 tokens (calibration 484,043; testers 1,763,080: signoff 6 runs 642,875, timing 6 runs 576,310, hookmsg 6 runs 543,895), of a 7,000,000 cap. No failed calls.

Remaining, re-projected from measured units:
- detection scorer: 18 x 93.5k (measured in calibration) = 1,683k
- problem checker: 6 x 148.6k (signoff, measured) + 12 x 110k (timing and hookmsg, smaller sources, estimate) = 2,212k

Projected 3,895k remaining against 4,753k available. **Fits**, margin 858k.

## Stage boundary — usability-tester-calibration, before the problem checker

Spent: 3,958,614 tokens (calibration 484,043; testers 1,763,080; detection scorer 18 calls 1,711,491, 94.6k to 96.2k each), of a 7,000,000 cap. No failed calls.

Remaining, re-projected from measured units:
- problem checker: 6 x 148.6k (signoff, measured in calibration) + 12 x 110k (timing and hookmsg, smaller sources, estimate) = 2,212k

Projected 2,212k remaining against 3,041k available. **Fits**, margin 829k.
