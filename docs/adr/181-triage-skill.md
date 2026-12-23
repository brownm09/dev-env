# ADR-181: A Standalone /triage Skill Groups the Open Backlog into Ranked Workstreams and Hands Off the Start

**Date:** 2026-12-22
**Status:** Accepted
**Closes:** [dev-env#1713](https://github.com/brownm09/dev-env/issues/1713)
**Tags:** skills, issues, prioritization, workstreams, sessions
**Related:** [ADR-179](179-workstream-manager-skill.md), [ADR-180](180-flaky-tests-first.md), [ADR-125](125-check-open-pr-before-implementing-issue.md)

---

## Context

The owner chooses what to work on next by reading the open-issue backlog by hand. dev-env had 194 open issues on 2026-12-22, and every other repo grows the same way. `/workstreams` (ADR-179) runs streams once they are chosen, but nothing surveys the backlog, groups it, ranks it and asks which stream to start. The owner asked for one command that does this in any repo.

A probe showed one paginated GraphQL query returns every open issue with its labels, its project-board `Impact` or `Priority` value and its open closing PRs, and that `gh`'s built-in `--jq` can shape the result into one tab-separated line per issue.

## Decision

1. **A standalone global skill, `claude/skills/triage/SKILL.md`,** invoked as `/triage [--repo] [--label] [--max-streams]`. It lives under `claude/skills/`, so every project gets it through the `~/.claude/skills/` link.
2. **One query, no helper script.** The fetch is a single `gh api graphql --paginate` with `--jq`, keeping a 200-character body excerpt per issue. Where the board fields can't be read, it falls back to labels and activity and says so.
3. **Every issue in exactly one stream,** grouped by component first and theme second, checked against the fetched list before the report is printed.
4. **A fixed ranking:** flaky first (the `flaky-test` label, or "flaky" or "intermittent" in the title; ADR-180), then High board priority, `bug`, `start-here`, `retro-action`, Medium, activity, age. Issues with an open closing PR are in flight and never offered as a start.
5. **One report shape** (summary line, numbered stream table, per-stream top-five lists), saved as a journal report.
6. **Two questions, one at a time:** which stream, then how to start it — here, in a new session, or through `/workstreams init`. The skill is read-only on GitHub.

## Alternatives rejected

- **A `plan` subcommand of `/workstreams`.** One name to remember, but it grows a 260-line manager protocol and ties a one-off survey to the manager workflow, which most triage runs don't need.
- **A Python helper script for the fetch.** `gh --jq` already produces the compact form, so a script would add code and a test with no job of its own.
- **Starting the chosen stream without asking how.** The owner asked to choose between working here, a new session and a manager on each run.

## Consequences

- A run reads about 330 bytes per issue: 64 KB, roughly 18k input tokens, for dev-env's 196 issues on 2026-12-22 (subscription), plus two GraphQL pages. A 400-character excerpt doubled that, so the excerpt is 200.
- Grouping is model judgement, so two runs can draw stream boundaries differently; the completeness check keeps every issue accounted for, and the ranking rules are fixed.
- Excerpts lose detail in long issue bodies; acceptable for grouping, and Step 7 reads the chosen issue in full before work starts.

## Amendment (2026-12-23): how streams rank

Decision 4 ranks issues within a stream. Streams rank by, in turn: flaky, High and bug issues; then startable plain issues; then startable tracking issues (umbrellas and retro action-item lists); then the latest update. A tracking issue only breaks a tie between streams with equally many plain issues. On win11-init-tools a stream of nine retro checklists and one task had ranked first, ahead of streams of real tasks, though a tracker's start is only its first unchecked item ([dev-env#1717](https://github.com/brownm09/dev-env/issues/1717)).

- **Rejected: weighting a tracker as a fraction of an issue.** The fraction would be a constant with nothing to calibrate it against.
- **Rejected: not counting trackers at all.** A stream of only trackers would then tie with streams whose issues are all in flight.

The same change names each map file from its issue file (`${OUT%.tsv}_map.txt`), so a `--label` run no longer overwrites the unfiltered map.
