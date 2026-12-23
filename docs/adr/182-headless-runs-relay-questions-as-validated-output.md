# ADR-182: Headless Runs on Another Machine Relay Their Questions as Validated Output

**Date:** 2026-12-23
**Status:** Accepted
**Closes:** [dev-env#1420](https://github.com/brownm09/dev-env/issues/1420)
**Tags:** scripts, headless, ssh, machines, sessions, questions
**Related:** [ADR-178](178-two-machine-operation.md), [ADR-113](113-cross-session-handoff-tiles.md), [switchyard#193](https://github.com/brownm09/switchyard/issues/193)

---

## Context

`start_session` refuses a Windows SSH host, so a session on LETHEON can't place one on ANGSTROM-B. `claude -p` over SSH can run there with the same `~/.claude`, but `AskUserQuestion` isn't available in it at all: a run that needs a decision either guesses or ends with a question nobody sees. Probes on 2026-12-23 ([results](https://github.com/brownm09/dev-env/issues/1420#issuecomment-7998287185)) showed that `--resume` continues such a run over SSH with its context intact, and that `--json-schema` works on both the first turn and a resumed one ([CLI reference](https://code.claude.com/docs/en/cli-reference)).

## Decision

1. **A run ends its turn with its question, and the coordinating session resumes it with the answer.** `claude/scripts/headless-relay.py` has two commands, `start` and `answer`; each runs one turn and prints one JSON object, or a plain message if nothing was sent.
2. **The question is schema-validated output,** with a `status` of `question` or `done`. A question in the wrong field, or under `done`, is still asked: the first live run put its question in the message.
3. **Turns are numbered, and an answer names the turn it answers,** so it can't be delivered twice or reach a later question.
4. **An unclear outcome is a failure, never "no question", and is never resent.** A dropped connection looks the same whether or not the run had started, so only an explicit refusal from the host, or `ssh` failing to launch, counts as "never started".
5. **A run that could bill outside the claude.ai plan doesn't start.** The check runs on the host, just before `claude -p`. It reads the variables, settings files and profiles that outrank the plan sign-in as well as `claude auth status`, which doesn't show a key set in a settings file or an Anthropic profile ([precedence](https://code.claude.com/docs/en/authentication#authentication-precedence)).
6. **The program that runs on the host is sent over SSH,** so the two machines can be on different dev-env commits.

## Alternatives rejected

- **A fixed text block in the final message.** Prose around it, or a turn added by a Stop hook, breaks the parse.
- **Keeping the run open** with `--permission-prompt-tool` or streamed input. It needs a live process and connection for as long as the owner takes to answer.
- **A Remote Control session on the other machine, messaged from here.** The owner has to start it there by hand, which is the step this removes.
- **Waiting for switchyard#193.** It covers Switchyard items only.

## Consequences

- A dropped connection loses that turn's output, and the coordinator has to check that the run's process has ended before continuing it. The run itself survives the drop. The session id is chosen before the start, so it always can.
- The billing check refuses every `ANTHROPIC_*` variable and every Anthropic profile, including harmless ones such as a model choice. A false refusal costs a rerun; a missed one costs money.
- Over SSH the host can't read the credentials its desktop stored, so `gh` and `git push` need one sign-in from an SSH shell.
- If a later release lets `start_session` place a session on a Windows host, this script can be deleted; nothing else depends on it.
