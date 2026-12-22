---
name: triage
description: Survey every open issue in a GitHub repo, group them into workstreams by component and theme (each issue in exactly one), rank the issues in each stream and the streams themselves, print one fixed report and save it as a journal report, then ask which workstream to start and how (here, in a new session, or through /workstreams init). Read-only on GitHub. Works in any repo with a GitHub remote. Invoke as /triage [--repo <owner/name>] [--label <name>] [--max-streams N].
argument-hint: "[--repo <owner/name>] [--label <name>] [--max-streams N]"
allowed-tools: Bash Read Write Grep Glob AskUserQuestion ToolSearch
---

Choosing the next thing to work on means reading the whole backlog, and the backlog only grows.
This skill reads it once, groups it, ranks it, and ends with a choice
([dev-env#1713](https://github.com/brownm09/dev-env/issues/1713),
[ADR-181](../../../docs/adr/181-triage-skill.md)). It is the step before `/workstreams`: triage
picks a stream, `/workstreams` runs streams once picked.

**Read-only on GitHub.** The skill never edits an issue, label or project board. Its only writes are
a scratch file and the journal report (Step 5).

| # | Argument | Default | Effect |
|---|---|---|---|
| 1 | `--repo <owner/name>` | `gh repo view --json nameWithOwner --jq .nameWithOwner` in the current folder | Repo to triage |
| 2 | `--label <name>` | none | Only issues carrying this label |
| 3 | `--max-streams N` | 10 | Upper bound on streams; aim for 4 to N |

## Step 1 — Fetch every open issue in one query

Resolve the repo. If `gh repo view` fails (no GitHub remote), stop and say "/triage needs a GitHub
repo: pass --repo <owner/name>." Split it into `OWNER` and `NAME`. Pick a scratch file named for this
session (global *Scratch directory* rule): `OUT=~/.claude/scratch/<worktree-or-tag>_triage_issues.tsv`.

One paginated GraphQL query returns everything, one tab-separated line per issue: number, board
priority, open closing PRs, labels, created, updated, activity (comments plus reactions), title and
the first 200 characters of the body. `gh`'s built-in `--jq` does the shaping, so `jq` itself is not
needed.

```bash
gh api graphql --paginate -F owner="$OWNER" -F name="$NAME" -f query='query($owner:String!,$name:String!,$endCursor:String){repository(owner:$owner,name:$name){issues(states:OPEN,first:100,after:$endCursor){pageInfo{hasNextPage endCursor} nodes{number title body createdAt updatedAt comments{totalCount} reactions{totalCount} labels(first:15){nodes{name}} projectItems(first:5){nodes{impact:fieldValueByName(name:"Impact"){... on ProjectV2ItemFieldSingleSelectValue{name}} priority:fieldValueByName(name:"Priority"){... on ProjectV2ItemFieldSingleSelectValue{name}}}} closedByPullRequestsReferences(first:5,includeClosedPrs:false){nodes{number}}}}}}' --jq '.data.repository.issues.nodes[] | [.number, ([.projectItems.nodes[] | (.impact.name // .priority.name)] | map(select(.)) | first // "-"), ([.closedByPullRequestsReferences.nodes[].number | "#\(.)"] | join(",")), ([.labels.nodes[].name] | join(",")), .createdAt[0:10], .updatedAt[0:10], (.comments.totalCount + .reactions.totalCount), .title, ((.body // "") | gsub("[\\r\\n\\t]+"; " ") | .[0:200])] | @tsv' > "$OUT"
```

**Fallback.** If the query fails on `projectItems` (no `read:project` scope, or the account can't
read the board), run this one instead, which leaves the board out. Don't run `gh auth refresh` for
the user.

```bash
gh api graphql --paginate -F owner="$OWNER" -F name="$NAME" -f query='query($owner:String!,$name:String!,$endCursor:String){repository(owner:$owner,name:$name){issues(states:OPEN,first:100,after:$endCursor){pageInfo{hasNextPage endCursor} nodes{number title body createdAt updatedAt comments{totalCount} reactions{totalCount} labels(first:15){nodes{name}} closedByPullRequestsReferences(first:5,includeClosedPrs:false){nodes{number}}}}}}' --jq '.data.repository.issues.nodes[] | [.number, "-", ([.closedByPullRequestsReferences.nodes[].number | "#\(.)"] | join(",")), ([.labels.nodes[].name] | join(",")), .createdAt[0:10], .updatedAt[0:10], (.comments.totalCount + .reactions.totalCount), .title, ((.body // "") | gsub("[\\r\\n\\t]+"; " ") | .[0:200])] | @tsv' > "$OUT"
```

When the second column is `-` on every line (the fallback ran, or the repo has no board), say above
the report: "No project-board priority found; ranked from labels and activity."

With `--label`, keep only issues carrying exactly that label:

```bash
awk -F'\t' -v L="<label>" '{n=split($4,a,","); for(i=1;i<=n;i++) if(a[i]==L){print; next}}' "$OUT" > "$OUT.label" && mv "$OUT.label" "$OUT"
```

Zero issues: say so and stop.

Read the file with the Read tool: about 330 bytes, under 100 tokens, per issue. Past about 250
issues, read it in pages with `offset` and `limit`, grouping as you go.

## Step 2 — Group into workstreams

Read the repo's `CLAUDE.md` and `README.md` section headings, if present, for the names its authors
use for components. Then put each issue in **exactly one** stream:

1. **Component first:** a file, script, skill, hook, module, package, screen or service the title or
   body names (`journal-compose`, `prune-merged-worktrees.py`, `apps/web`). Issues sharing one go
   together.
2. **Theme second:** what is left groups by the problem it addresses (session coordination, journal
   integrity, CI, onboarding).
3. **Merge small streams:** a stream of one or two issues joins its nearest neighbour unless it is
   High priority or a bug, so the result has at most `--max-streams` streams.
4. **Miscellaneous** holds whatever still fits nowhere. Nothing is dropped.

Name each stream with plain descriptive words ("Journal compose and draft branches"), never a coined
abbreviation (global *Abbreviations*).

Write the grouping with the Write tool to a map file beside `$OUT`
(`MAP=~/.claude/scratch/<tag>_triage_map.txt`), one stream per line as `Stream name|31 51 65`.
Don't name the variable `GROUPS`: Bash reserves it.

## Step 3 — Rank issues within each stream

Sort by the first rule that separates two issues:

1. Flaky: the `flaky-test` label, or "flaky" or "intermittent" in the title
   ([ADR-180](../../../docs/adr/180-flaky-tests-first.md): flaky tests first).
2. Board priority High (column 2: `High`, `P0`, `P1`, `Urgent`).
3. `bug` label.
4. `start-here` label.
5. `retro-action` label.
6. Board priority Medium (`Medium`, `P2`).
7. More activity (column 7).
8. Older first (column 5).

An issue with an open closing PR (column 3 not empty) is **in flight**: list it last in its stream,
marked with its PR, and never offer it as the stream's first issue.

## Step 4 — Rank the streams

Order streams by, in turn: the number of issues meeting rules 1 to 3 above, then the number of
startable (not in flight) issues, then the most recent `updated` date. A stream whose issues are all
in flight ranks last. Write a one-line reason for each stream's place ("3 High bugs in the merge
hooks; nothing in flight").

## Step 5 — Report

Check completeness first, mechanically: every fetched issue in the map once, and nothing else.

```bash
diff <(cut -f1 "$OUT" | sort -n) <(cut -d'|' -f2 "$MAP" | tr ' ' '\n' | grep . | sort -n) && echo COMPLETE
```

Any output other than `COMPLETE` lists the numbers missing (`<`) or extra or doubled (`>`). Fix the
map and rerun until it prints `COMPLETE`; never report from a map that fails.

Then print this shape, and only this shape:

1. One line: `<owner/name>: <N> open issues in <S> workstreams (<date>). <fallback note, if any>`
2. **The stream table**, numbered in rank order:
   `# | Workstream | Open | High / bug / flaky | In flight | First issue | Why this rank`.
   "First issue" is the top startable issue as `#N short title`.
3. **Per stream**, in rank order, a heading `### <#>. <Workstream>` and a numbered list of its top 5
   issues: `[#N](https://github.com/<owner>/<name>/issues/N) title — <priority>, <labels>, opened <date>`,
   in-flight ones suffixed `— in flight: PR #M`. Then one line: `Also: #a, #b, #c …` for the rest.

Save the same report, with every stream's full issue list, to the engineering journal as
`sessions/<project>/reports/YYYY-MM-DD-triage.md` (global *Report / analysis generated* trigger) and
link it from the session stub. `<project>` is the project journal path from the repo's `CLAUDE.md`.
A repo with no journal path keeps the report in chat only and says so.

## Step 6 — Ask which stream, then how to start

Two `AskUserQuestion` calls, the second sent after the first is answered (global *Asking the User*):

1. **Which workstream.** Question: "Which workstream should we start? The table above ranks <S>
   streams; options are the top 3, or type any stream number." Options: the top three streams,
   the first labelled "(Recommended)", each description giving its open count, its High/bug count
   and its first issue. When High, bug or flaky issues sit in more than one stream, replace the
   third option with **All High / bug / flaky first**: every such startable issue across streams,
   in stream rank order. The user's typed "Other" answer may name a stream number, a stream, or a
   combination ("the High ones, then stream 1"); take it as the ordered list it describes.
2. **How to start it.** Question: "How should <choice> start? Its first issue is #N <title>." Name
   the issues when the choice spans streams. Options:
   - **Here**: this session takes the first startable issue.
   - **New session**: a separate session works through the list in rank order.
   - **/workstreams init**: a manager with the list in its Not started table, starting child
     sessions so independent issues run in parallel.

Recommend "Here" for a short list in an otherwise idle session, "New session" when this session
has other work in flight, and "/workstreams init" when the list spans several streams or more
than about five issues.

## Step 7 — Act on the answers

Nothing starts before both answers are in.

- **Here:** check the issue has no open PR (`gh pr list --search "<N>" --state open`; a match goes to
  the user through `AskUserQuestion`, [ADR-125](../../../docs/adr/125-check-open-pr-before-implementing-issue.md)),
  read it (`gh issue view <N>`), then plan it as the session's next objective, plan first.
- **New session:** load `start_session` with `ToolSearch` if deferred, then call it with
  `initiation: "user_asked"`, `model: "claude-opus-5-5"` (the current Opus id) and a brief that
  names the repo and its local clone path, the stream, and its issues in rank order with full URLs,
  saying to start with the first and to check each for an open PR before implementing. Link the
  session in the reply.
- **/workstreams init:** a manager is a long-lived session. If this session is otherwise idle, run
  `/workstreams init <slug>` here and seed the file's Not started table with the list in order, each
  written `<repo>#<N>`, grouped one row per stream. If this session has other work in flight, start
  the manager as a new session (`user_asked`, Opus, as above) whose brief says to run
  `/workstreams init <slug>`, gives that seeded list with full URLs, and quotes the user's choice.
