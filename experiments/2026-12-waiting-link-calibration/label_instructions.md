# Labeling instructions (dev-env#1651)

You label messages that Claude Code sessions showed to a user. Each line of your input file is a JSON object: `id`, `surface` (`text` = chat message, `question` = an AskUserQuestion dialog, `recap` = the end-of-turn summary box), `text` (the message, or windows of it joined by ` [...] ` when long), and `links_in_full_surface` (every link found anywhere in the full message, even outside the windows shown).

## The rule being labeled against

When a message tells the user that something **elsewhere** is waiting on them, it must give the user a clickable way to get there:

1. **Another Claude session** waits on the user (a child or sibling session has a question, a sign-off readout is up in a session, "the X session needs your answer"): the message must carry that session's link, `[title](#local_<id>)` (a `#local_` link). A PR URL alone does not satisfy this.
2. **A Terminal tab** waits on the user (type a token, answer a prompt in tab "..."): the message must carry the tab link `[title](#terminal/<id>)`. If the tab belongs to a different session than the one writing, the session's `#local_` link is needed too.
3. **A Switchyard run or escalation** waits on the user: the message must carry the PR URL (`https://github.com/.../pull/N`) or a filled-in `switchyard answer|approve|approve-fallback|merged|resume ...` command.
4. **A PR waiting for the user's sign-off/review/merge decision** (no session named as holding it): the PR's full URL. If a session is named as holding the sign-off, rule 1 applies as well.

## Labels (exactly one per id)

- `not-a-wait`: the message does not tell the user something elsewhere is waiting on them. Includes: the writing session asking its own question directly in this message (that is the question itself, not a wait elsewhere); quoting or discussing the rule, an issue title, a test name, or a past incident; hypotheticals ("if it hands over, the start waits for your next message"); waits on someone other than the user; status that nothing waits.
- `good`: tells the user something elsewhere waits on them, and every link the rules above require is present (use `links_in_full_surface`).
- `bad`: tells the user something elsewhere waits on them, and at least one required link is missing.

Also give `kind`, the thing waiting: `session`, `terminal`, `switchyard`, `pr`, `other`, or `none` for `not-a-wait`. Several kinds: pick the one whose link is missing for `bad`, else the main one.

Judge only from what is shown. When unsure between `good`/`bad`, decide by whether the user could click straight to where they must act. When unsure whether it is a wait at all, prefer `not-a-wait` and say why.

## Output

Write one JSON line per input id to your output file, nothing else: `{"id": N, "label": "...", "kind": "...", "why": "<= 20 words"}`. Every input id must appear exactly once. Use the Write tool for the output file (build it up across several writes if needed: read the input in chunks with Read offset/limit, and append by rewriting, or write part files `..._partK.jsonl` and say so). Do not quote message text in `why` beyond a few words.
