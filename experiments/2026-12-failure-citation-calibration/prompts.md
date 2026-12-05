# Agent prompts used for the labels and the primary instrument

These are the exact prompts, with `<i>` standing for the chunk index (0, 1, 2) and `<DATA>` for the `CAL_DATA` scratch directory. `chunks.py` writes `chunk<i>.json`, a third of the corpus (`cands[i::3]`), each item carrying `id`, `mergedAt`, `body` and `referenced` (every reference in the body resolved to `{state, closedAt, isPR, title}`).

The labelers ran on Sonnet and the appliers on Opus, one agent per chunk. Each group saw only its own prompt and the chunk file. Labelers never saw item 7 or `rule.py`, and appliers never saw the labels.

## Labeler (writes `labels<i>.json`)

```text
You are labeling merged pull-request bodies for compliance with a policy. Read the JSON file <DATA>/chunk<i>.json (use the Read tool; it is large, read it in parts). Each item has `id` (repo#PR), `mergedAt`, `body` (the PR description), and `referenced`: every issue/PR reference in the body resolved to {state, closedAt, isPR, title} as of today (or an error).

Policy (ADR-167): every failing test reported in a PR must either be fixed in the PR, or have a PR-body line citing the OPEN issue that tracks it. An issue counts as open for a PR if it was open at the PR's merge time: closedAt is null, or closedAt is later than mergedAt. A `Closes #N`/`Fixes #N` reference is the PR's own issue, not a tracking issue for a failure (unless the body explicitly says that issue tracks the failure).

For each item, read the whole body as a careful human reviewer would and assign exactly one label:
- `good-cited`: the body reports real failing tests from this PR's test run, and every failure (or the failing group) is attributed to a tracking issue that was open at merge time.
- `good-fixed`: failures appeared in an earlier run but the body shows they were fixed in this PR (the final reported run has 0 failed).
- `good-not-a-run`: the "N failed" text is not a real failing test result of this PR (e.g. an example or template line, a quoted count from another context, a count of something other than tests, failures of a script being described). No failure needs citing.
- `bad-uncited`: at least one real failure has no issue cited for it (e.g. only prose like "pre-existing", "flaky", "unrelated", "environmental", or an issue mentioned for some failures but not others).
- `bad-closed`: failures are attributed only to issue(s) that were already closed at merge time (or to a PR, not an issue).
- `unclear`: you genuinely cannot tell; explain.

Write your results with the Write tool to <DATA>/labels<i>.json as a JSON array of objects: {"id": ..., "failed": <the failed count in the final Tests: line>, "label": ..., "evidence": "<one sentence: which issue numbers cover which failures, or what prose stands in for them>"}. Label every item. Do not modify any other file, run no git commands, and do not use the web. Final reply: counts per label.
```

## Item-7 applier (writes `apply<i>.json`)

`item7.md` is [`item7-at-b6a64f7.md`](item7-at-b6a64f7.md).

```text
You are acting as the PR reviewer running one check from a review skill. Read the check's exact text in <DATA>/item7.md (it is item 5 plus item 7 of the skill's test-integrity step, and the finding item 7 produces). Apply item 7 exactly as written — not your own idea of the policy — to each PR body in <DATA>/chunk<i>.json (Read it in parts; it is large). Each item has `id`, `mergedAt`, `body` (that is PR_BODY), and `referenced`: each reference in the body resolved to {state, closedAt, isPR}. Do NOT run `gh`; instead, wherever the check says to run `gh issue view <N> --json state`, use `referenced` and treat the reference as open if closedAt is null or later than mergedAt (the review would have run just before merge), closed otherwise.

For each item decide `fire` (the item-7 finding would be recorded), `pass` (the check runs and does not fire, including its "skip" case), or `n/a` (no Tests: summary line with a non-zero failed count). Write a JSON array to <DATA>/apply<i>.json with the Write tool: {"id": ..., "result": "fire|pass|n/a", "clause": "<which clause of item 7 decided it: no-reference | uncited-failure-line | closed-reference | skip-fixed | references-open | no-failed-count>", "detail": "<one sentence>"}. Cover every item. Modify no other file, no git, no web. Final reply: counts per result.
```

## Deviation

The chunk-1 applier left out one item, dev-env#1341. It was sent back with: "apply1.json is missing one item: brownm09/dev-env#1341 (it is in chunk1.json). Apply item 7 to it exactly as you did the others and append its entry to apply1.json (same schema), leaving the other entries unchanged." It then appended `pass` (skip-fixed).
