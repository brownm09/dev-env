5. **Missing test-run summary.** Scan PR_BODY for a line of the form
   `Tests: N passed, N skipped, N failed` (with optional duration). Acceptable
   alternative: an explicit statement that the project has no automated tests.

6. For each pattern in (1)–(4), check PR_BODY for a justification that names the
   specific tests/thresholds and explains why removal or degradation is appropriate.

7. **Failures without a tracking issue (ADR-167, ADR-168).** When the summary line from (5)
   shows a non-zero failed count, collect the issue references in PR_BODY: `#N`,
   `owner/repo#N` and `…/issues/N` URLs, leaving out the ones after a closing keyword
   (`Closes`, `Fixes`, `Resolves` and their tenses), which name the PR's own issue, not a
   tracking one. Skip the check when the body shows the failures were fixed in this PR: a
   later run of the failing tests with `0 failed`, or a final `Tests:` line with none. The
   check fails when no reference remains, or when the body names the failing tests one per
   line or bullet and any of those lines has none. For each remaining
   reference, run `gh issue view <N> --json state` (add `--repo owner/repo` when it names
   another repo): a closed issue doesn't track a failure that still happens.

- **Non-blocking [correctness] — Failing test without an open tracking issue** when (7)
  fails or a cited issue is closed. Quote the `Tests:` line and name the uncited failure
  lines or the closed issue. It stays non-blocking until a calibration corpus of cited and
  uncited PR bodies is documented (ADR-144); dev-env#1448 tracks that corpus.
  **Fix:** Fix the failure in this PR, or file an issue for it (or find the open one) and
  cite it by number on the failure's line in the PR body.

