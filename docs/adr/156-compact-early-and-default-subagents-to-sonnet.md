# ADR-156: Compact at 400k and Default Subagents to Sonnet, and Leave the Main-Session Model to a Registered Test

**Date:** 2026-11-06
**Status:** Accepted
**Closes:** [dev-env#1215](https://github.com/brownm09/dev-env/issues/1215)
**Tags:** token-efficiency, cost, settings, auto-compact, subagents, model-selection, experiment
**Related:** [ADR-154](154-token-attribution-and-shared-pricing.md), [ADR-139](139-machine-local-settings-with-shared-source-sync.md), [ADR-115](115-experimental-rigor-protocol.md)

---

## Context

The spend report from [ADR-154](154-token-attribution-and-shared-pricing.md) priced 2026-10-22 to 2026-11-05 at $3,025.67 at published API prices. Main-session calls over 400k of context were 33.1% of that, subagents 25.6%, and main-session Opus 5.5 about 74%.

Sessions on models with a native 1M window compact at about 967K unless a lower window is set ([model configuration](https://code.claude.com/docs/en/model-config#default-auto-compact-thresholds)), and nothing here set one.

This work started from [an article on Portal and the shunt plugin](https://engineering.atspotify.com/2026/9/portal-by-spotify-cut-my-claude-code-token-usage-by-90), which saves the expensive model for reasoning by redirecting large file reads to a cheap worker. Full reads of files over 350 lines were about 1% of spend here, so that target is small on this workload, while the principle still applies to the larger costs above.

## Decision

1. **Seed `autoCompactWindow: 400000`.** A replay of the recorded sessions modelled the net saving, after the cost of the compactions themselves, at 9.0% for 300k, 9.8% for 400k, 7.6% for 500k and 5.5% for 600k. The replay can't see work repeated because a compaction lost detail, so it ranks the window choices and doesn't state a saving. `/autocompact` overrides the seed for a model, as its value takes precedence in the same file ([settings reference](https://code.claude.com/docs/en/settings-reference#modelsettings)).
2. **Seed `env.CLAUDE_CODE_SUBAGENT_MODEL: sonnet`.** It is only a default: a model named by the call or the agent definition wins ([subagents](https://code.claude.com/docs/en/sub-agents#choose-a-model)). General-purpose subagents on Opus 5.5 were about 15% of spend, so at half the price this can save at most about 7%, and less where a call names its model.
3. **Leave the main-session model alone, and test it.** The desktop app's Code tab picker remembers its own choice. 255 of the last 287 sessions started on Opus 5.5 while `model` said Sonnet 4.6, so no setting in this repo controls it. [dev-env#1266](https://github.com/brownm09/dev-env/issues/1266) decides it with a registered replay.
4. **Correct the two stale seeds.** `model` moves to the `sonnet` alias, which can't go stale the way a dated model name did and which matches `## Model Selection`. It only affects terminal sessions, and only on a machine without the key. `effortLevel` moves from `max`, which neither settings key accepts ([model configuration](https://code.claude.com/docs/en/model-config#adjust-effort-level)), to `xhigh`, the nearest accepted value.
5. **Run the first two as a Tier 0 probe.** Spend per merged PR over the last three 2-week windows was about $11, $49 and $18, so comparing periods of normal work can't detect a change of this size. The settings stay on because they are cheap to reverse, and no saving is claimed from them. The registered probe is on [dev-env#1215](https://github.com/brownm09/dev-env/issues/1215#issuecomment-6689405470).

## Alternatives considered

- **Portal and the shunt plugin, as the article describes.** Rejected: they target about 1% of spend here and would add a third party that sees file contents.
- **`opusplan` as the default main-session model.** Rejected for now. Sonnet 5.5's window is 1M, so the context limit isn't the obstacle. Only 24 switches out of plan mode happened across 293 sessions, so most sessions would run entirely on Sonnet with no test of whether that holds up, and it isn't confirmed to be selectable in the Code tab. [dev-env#1266](https://github.com/brownm09/dev-env/issues/1266) can still select it.
- **`CLAUDE_CODE_SUBAGENT_MODEL_FORCE`.** Rejected: it would also move Explore and Plan, but it ignores the `model` field in agent definitions and stops a call naming a model, which would override the Opus pin on `/review` ([subagents](https://code.claude.com/docs/en/sub-agents#run-every-subagent-on-one-model)). Explore is only about 0.5% of spend.
- **`CLAUDE_CODE_DISABLE_1M_CONTEXT`.** Rejected: it compacts at 200K, and a typical session starts at about 167k, which leaves about 33k of working room.
- **`env` as an owned key.** Rejected: owned keys replace the live value on every sync, which would delete any variable a machine set for itself. As a seed key, `env` keeps a machine's existing block whole, at the cost that such a machine gets no new shared variables.
- **A registered before and after test of these two settings.** Rejected: at this noise it would almost certainly end inconclusive, and a replay long enough to reach 400k would be expensive.

## Consequences

- **Compaction can lose working detail mid-task.** This is the main risk. The probe reads compactions per session after 14 days and writes down any repeated work it finds.
- **Subagents doing hard reasoning may do worse on Sonnet.** A call can name a model when the work needs it.
- **Rollback is cheap, but order matters.** While the seed is in the shared file, the sync writes a removed key back on the next prompt, so removing a key by hand or restoring an older backup doesn't stick. To turn a setting off without a revert, keep the key present: run `/autocompact auto`, and set `env` to `{}`. To undo it for good, revert the seed first, then remove both keys from `~/.claude/settings.json`. The sync never removes them itself.
- **Sessions already over 400k may compact when the setting lands.** Claude Code reloads most settings edits in running sessions ([settings](https://code.claude.com/docs/en/settings#when-edits-take-effect)), so a session mid-task may compact on its next turn. The probe's 14 days start after that first day.
- **A seed reaches an existing machine only if the key is absent.** The sync writes `autoCompactWindow` and `env` to this machine with its normal backup, but not a changed `model`, which needs a one-time edit.

## Amendment 1 (2026-12-12) — a session started with `start_session` runs on Opus

**Context.** Decision 3 left the main-session model to the Code tab picker. Sessions now start other sessions with `start_session`, and those are main sessions too. The user asked three times, in two manager sessions between 2026-12-09 and 12-11, for every descendant session to run on Opus. The instruction lived only in each manager's briefs, so descendants got it unevenly, and `## Model Selection`'s "default to Sonnet" pointed the other way ([dev-env#1639](https://github.com/brownm09/dev-env/issues/1639)).

**Decision.** A session started with `start_session` runs on Opus, and its brief tells it to do the same for any session it starts. The parent checks the child's model with `get_session` right after starting it; if it isn't Opus, the parent switches it with `set_session_model` and says so in its report. `start_session`'s `model` parameter can only lower the model and omitting it inherits the caller's, so an Opus parent gets an Opus child by leaving it out. Decision 2 (subagents default to Sonnet) is unchanged.

**Alternatives rejected.**
- **Pass `model` on every `start_session` call.** It can't raise the model above the caller's, so a Sonnet parent couldn't start an Opus child this way.
- **A hook that forces the model.** No hook event reliably sees `start_session`'s arguments, and it would be a gate with no calibration corpus (ADR-144).
- **Leave it to inheritance alone.** A session that was itself started on another model passes that model on, which is the uneven result the user reported.

**Consequences.** Started sessions use Opus rates, drawn from the subscription's plan limit. Revert by removing the sentence from `## Model Selection`.

## Amendment 2 (2026-12-13) — the `model` seed is `opus`, because started sessions start on it

**Context.** After Amendment 1, children were still starting on Sonnet. "Workout editing and accessibility batch" runs on `claude-opus-5-5`, but every child it started on 2026-12-13 began on Sonnet and had to be switched. The app reports the user settings `model` as the default for new sessions (`settings_default_model: sonnet`). Two earlier claims here were wrong: decision 4's "it only affects terminal sessions", and Amendment 1's "omitting it inherits the caller's". A session started with `start_session` and no `model` starts on the settings `model`, not on its parent's model ([dev-env#1666](https://github.com/brownm09/dev-env/issues/1666)).

**Decision.** Seed `model: opus` in `claude/settings.shared.json`. `model` is a seed key, so the sync never changes an existing value. Each machine gets a one-time edit of `~/.claude/settings.json`, with a backup taken first. Amendment 1's `get_session` check and `set_session_model` switch stay as a backstop. Decision 2 (subagents default to Sonnet) is unchanged.

**Alternatives rejected.**
- **Remove the `model` key.** The built-in default depends on the plan and can change. Seed keys are never deleted, so removing it here wouldn't change any live file either.
- **Rely on the backstop alone.** The child's first turn still runs on Sonnet before the parent switches it.

**Consequences.** Terminal `claude` sessions started without `--model` also run on Opus, which uses more of the subscription's plan limit. To undo it, revert the seed, then restore `model` in each live file from its backup.

## Amendment 3 (2026-12-14) — pass `model` to `start_session`, because an omitted one means the subagent model

**Context.** Amendment 2's cause was wrong. After it merged and `~/.claude/settings.json` on ANGSTROM-B read `"model": "opus"`, six sessions started from an Opus coordinator without a `model` argument (lifting-logbook #2262, #2171, #2324, #2283, #2326 and #2270) all began on `claude-sonnet-5-5`, and each `start_session` result said it ran on "the configured subagent model". The tool's own description says the same: omit `model` "for yours, or the user's cheaper subagent model", and a model "same family or cheaper than yours" is accepted, anything higher ignored. So an omitted `model` starts the child on `env.CLAUDE_CODE_SUBAGENT_MODEL` (`sonnet`, decision 2), not on the settings `model` and not on the parent's model. Amendment 1 was also wrong that the parameter "can only lower the model": it accepts the caller's own model. A throwaway session started from an Opus session with `model: "claude-opus-5-5"` reported `claude-opus-5-5` through `get_session` half a second after it was created, before its first turn finished ([dev-env#1674](https://github.com/brownm09/dev-env/issues/1674)).

**Decision.** `## Model Selection` tells a session to pass `model: "claude-opus-5-5"`, the current Opus id, on every `start_session` call. The `get_session` check and `set_session_model` switch stay as a backstop, for a parent that isn't on Opus itself and so can't name it. Decision 2 (subagents default to Sonnet) is unchanged. The `model: opus` seed from Amendment 2 stays: it doesn't govern started sessions, but it does set the model of a terminal `claude` session started without `--model`, which the user also wants on Opus, and reverting it would need another one-time edit on every machine to undo a value that is now right.

**Alternatives rejected.**
- **Set `CLAUDE_CODE_SUBAGENT_MODEL` to `opus`.** Every subagent nothing else assigns would move to Opus too, reversing decision 2 and raising the cost of the subagents that were about 15% of spend.
- **Revert the `model` seed to `sonnet`.** It would send terminal sessions back to Sonnet for no gain here, since started sessions never read it.

**Consequences.** A session that passes the model to `start_session` gets an Opus child from the first turn. The id is pinned in `## Model Selection`, so a new Opus release needs a one-line edit there. What an outdated id does is untested; the `get_session` backstop catches a child that doesn't start on Opus. Revert by removing the clause from `## Model Selection`.
