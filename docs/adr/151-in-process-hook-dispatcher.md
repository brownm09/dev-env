# ADR-151: Run a Group of Hooks in One Process Through an In-Process Dispatcher

**Date:** 2026-10-31
**Status:** Accepted

## Context

Claude Code starts one process per wired hook command. On angstrom-b every process start costs
0.5-4.3 s under Defender and Acronis, and a Bash call fires about 25 hooks. The baseline taken before
this change (dev-env#851, 2026-10-30, from `hook-timing-report.py` over about 6 hours of production
fires) put the 10 PostToolUse (Bash) hooks at 336 ms of run time against 4,313 ms of startup, and the
15 PreToolUse hooks at 256 against 7,899 ms (sums of per-hook medians). The hooks' own work is a small
fraction of what each Bash call costs the machine.

dev-env#851 asks for one dispatcher per event group, staged: PostToolUse first (all advisory), then
UserPromptSubmit and Stop, then the PreToolUse gates. This ADR records the model; stage 1
(dev-env#1173) applies it to PostToolUse for the Bash and PowerShell matchers.

## Decision

1. **The wiring names every handler.** A dispatched group is one command:
   `pyw -3 <launcher> <scripts>/hook-dispatch.py <scripts>/a.py <scripts>/b.py ...`. What runs stays
   visible in `claude/settings.shared.json`, and `_settings_sync.hooks_guard` (ADR-148), which already
   checks every `.py` token, still refuses to apply hooks while any handler file is missing. The
   dispatcher skips its own path, the launcher and any repeated handler, so a misconfigured command
   cannot recurse or run a handler twice at once; the wiring lint rejects those commands too.
2. **Each handler runs as it did alone.** `hook-dispatch.py` executes each handler's file as
   `__main__`, so its own `if __name__ == "__main__":` block and crash guard run, with the same stdin
   payload and its own globals. Handlers run concurrently in threads, as Claude Code runs an event's
   hooks in parallel. `sys.stdin`/`stdout`/`stderr` are routed per thread to the handler's own buffers
   and stay routed until the process exits, so a handler still running when the result is written can
   never write into it. A child process inherits the real standard handles, as it did when its
   handler was its own hook. (A first cut also pointed file descriptors 1 and 2 at the null device;
   under `pythonw.exe` that leaves the Win32 standard handles stale, so a child redirecting only some
   streams inherits a closed or reused handle. It was removed in review.)
3. **Each handler keeps its time budget.** The timeout it had as its own command
   (`BUDGET_SECONDS`, default 30 s) counts from the dispatch start, and each handler is judged against
   its own deadline once, when the dispatcher stops waiting. A handler that missed it is dropped with a
   warning, as a killed hook got Claude Code's timeout notice, and if one is still running the process
   ends with `os._exit` rather than wait for it. The wiring lint checks each budget is at least that
   handler's floor and that the dispatcher's settings timeout is the largest budget plus 10 s, since
   Claude Code's timeout starts at process spawn.
4. **One combined output.** Blocks (exit 2 with stderr, or an exit-0 JSON `decision: "block"`) only:
   the texts joined, on stderr, exit 2. `systemMessage`s and warnings only: one joined
   `systemMessage`, exit 0. Both: the PostToolUse JSON form
   `{"decision": "block", "reason": ..., "systemMessage": ...}`, exit 0, because exit 2 would drop the
   user's messages; per the Claude Code hooks reference, `decision: "block"` prompts Claude with
   `reason`, as exit-2 stderr does. A handler's exit 1 (an error its own guard missed) and any exit-0
   JSON key the dispatcher cannot carry through become warnings rather than vanishing.
5. **Fail direction.** Stage 1's handlers are all advisory, and so is the dispatcher: a missing
   handler file gets the launcher's own warning with its throttle, and any dispatcher error exits 0.
   Stage 3, which dispatches the fail-closed ADR-083 and ADR-096 gates, must carry each handler's fail
   direction explicitly before it can apply this model to them.
6. **Heartbeats and durations.** Each handler's own `record_heartbeat` still writes its liveness file.
   Its exit-time duration record (ADR-106 Amendment 2) does not arm, because `__main__` in
   `sys.modules` stays the dispatcher; the dispatcher records each kept handler's run time instead.
   That `run_ms` spans compiling and importing the handler as well as its body, and `startup_ms` is
   null, so it is not like-for-like with the old per-hook rows: the dispatcher's own `hook-dispatch`
   row (recorded even on the `os._exit` path) is the comparison.
7. **The gates read every script.** `tests/_hook_wiring.py` gives each entry a `scripts` tuple (the
   dispatcher, then each handler), and `wired_scripts()` covers all of them, so the output-contract,
   safe-exit and heartbeat gates (Testing items 61, 62 and 68) still check every handler, as do
   `test_pyw_stdio.py` (item 2) and `hook-liveness-check.py` (item 67). The gates, the liveness check
   and the missing-script guard all tokenize a command with `_settings_sync.py_tokens`, so they agree,
   quoted paths included.

## Consequences

- **Measured (pre-registered on #851):** wall time per Bash call spent in PostToolUse hooks,
  15 alternating pairs after 2 warm-ups, the same scripts and payload on both sides.
  - On the first cut: median 548 ms before, 382 after; 90th percentile 629 before, 885 after. A
    reviewer's probe found the dispatcher's own run time steady (about 156 ms) in a slow run, so the
    slow outliers came before `main()`, from process start and the antivirus, not from the shared
    interpreter.
  - On the reviewed code, which also defers `usage-snapshot.py`'s `urllib` import (about 85 ms, needed
    only after a confirmed merge): median 342 before, 229 after; 90th percentile 464 before, 391 after.
    The machine was less loaded than in the first run, which moved both sides.
  - Spawns per Bash call for this event: 10 before, 1 after. With n=15 the 90th percentile is the 14th
    value, so one slow run moves it; the production timing report is the follow-up measure.
- **Shared process state.** Handlers now share one interpreter: `_winsubp`'s `Popen` patch, module
  state and `os.environ` reach every handler. The stage 1 survey found no handler that changes the
  working directory or environment, uses threads or `os._exit`, reads `sys.argv` or stream attributes,
  or binds `sys.std*` at import. Temp files named only by process ID could collide between threads;
  `_gh_project`'s cache and `_hookutil`'s heartbeat writes now add the thread ID. A future handler that
  changes process state must not be dispatched, or the dispatcher must isolate it.
- **Budgets bound output, not work.** Some handlers' own subprocess timeouts can exceed their budget
  (`post-pr-merge-pull`, `post-pr-merge-project` on a merge), as they could exceed their hook timeout
  before. A dropped handler keeps running until the process ends, up to the dispatcher's largest
  budget, and its report is lost, as a killed hook's was. A handler stuck in a C call that holds the
  GIL delays every budget until it returns; none is known.
- **Failure scope.** One dropped handler costs only its own output. A dispatcher crash or a dispatcher
  killed at its timeout costs every handler's output for that call, where separate processes failed
  one at a time; the margin over the largest budget and the tests keep that rare. If the canonical
  regresses to before this change, `hook-dispatch.py` itself is the missing file, and all ten handlers
  stop behind one throttled launcher warning.
- **Rollback** is a settings change: restore the per-handler commands in
  `claude/settings.shared.json`. No handler's behavior changed.

## Alternatives Considered

- **Keep the handler list inside the dispatcher** (`hook-dispatch.py post-bash`). Rejected: the wiring
  would no longer show what runs, and the missing-script guard (ADR-148) would stop covering handlers.
- **Run handlers sequentially in one thread.** Rejected: on a merge several handlers wait on network
  calls (GitHub, `git pull`, the usage API), and running them one after another would sum their waits
  against a single timeout, where Claude Code ran them in parallel.
- **`runpy.run_path(..., run_name="__main__")`.** Rejected: it swaps `sys.modules["__main__"]`, which is
  process-global, so concurrent handlers would race, and it makes each handler arm an exit-time duration
  record running to the dispatcher's exit.
- **Point file descriptors 1 and 2 at the null device while handlers run.** Tried and removed: under
  `pythonw.exe` the Win32 standard handles go stale (see Decision 2).
- **Merge the handlers into one hook.** Rejected: it would rewrite ten tested hooks, lose their
  separate suites and fail directions, and couple unrelated behavior; #850's post-merge fold is
  subsumed by dispatching them instead.
- **Always exit 2 when any handler blocks.** Rejected: on a merge it drops the post-merge pull and
  reclaim messages meant for the user.

## Amendment 1 (2026-12-10): stage 2, UserPromptSubmit and Stop

dev-env#1179 wires the UserPromptSubmit hooks and the Stop hooks through the dispatcher, one command
per event. The PostToolUse behavior above is unchanged.

1. **The dispatcher knows its event.** A leading `--event UserPromptSubmit` or `--event Stop` selects
   how output is combined; with no `--event` it is PostToolUse, as stage 1 wired it. An unknown name is
   reported and combined as PostToolUse. The wiring lint checks each dispatcher's `--event` matches the
   event it is wired under.
2. **Context is carried per event, as each event delivered it.** On UserPromptSubmit a handler's plain
   stdout and its `hookSpecificOutput.additionalContext` both reached Claude, so both are joined into
   one `additionalContext` in one JSON object, which also escapes plain text that used to cross the
   pipe raw. On Stop plain stdout never reached Claude, so it stays unseen, and `hookSpecificOutput` is
   reported as not carried: `_hookout` gives Stop no model context, and no Stop handler emits it, so
   nothing rides in the same object as a block. A block (exit 2, or JSON `decision: "block"`) from any
   handler blocks, with every blocking handler's text joined, and a block with an empty reason still
   blocks under a placeholder naming the handler, as its exit 2 did on its own: exit 2 with stderr when
   nothing else needs carrying, else the JSON `decision: "block"` form, so the user's `systemMessage`s
   survive. On UserPromptSubmit a block rejects the prompt, so the others' context is dropped, as it was
   when each ran as its own hook.
3. **Fail direction is unchanged from separate hooks.** The Stop gates (`stop-tile-enumeration-gate`,
   `stop-journal-stub-checkpoint`, `stop-experiment-verdict-gate`) block by exit 2 or JSON, which the
   dispatcher carries; a handler that crashes (exit 1) becomes a warning and does not block, exactly as
   an exit 1 from its own hook did not. A crash of the dispatcher itself exits 0 and drops any block,
   as Decision 5 accepts for advisory groups; these gates already fail open on their own errors, so
   the group fails in the same direction its members do. It says so in a `systemMessage`, so a lost
   gate is seen rather than read as "no gate fired".
   **A handler that has ended is kept, even past its own budget.** The handlers now share one
   interpreter, so a Stop gate can run past its 10 s budget because of its siblings' transcript work,
   not its own. Three gates record that they fired before writing their block, so dropping a late
   block would lose it for good, whereas Claude Code killed a late hook before it got that far. The
   budget therefore only bounds how long the dispatcher waits: anything that has ended when the
   waiting ends (at most the largest budget, inside the command's timeout) is kept, and only a
   handler still running is dropped.
4. **One background hook stays separate.** `worktree-npm-install.py` is wired `async` with an
   1800-second timeout, which a synchronous dispatcher command can't carry, so it stays its own
   command: 15 UserPromptSubmit hooks are dispatched, not all 16.
5. **Each handler sees a one-entry `sys.argv`.** As its own hook a handler saw only its script name.
   Inside the dispatcher `sys.argv` held the handler list, and `routine-findings.py` switches to its
   command-line mode on any argument, so the dispatcher trims `sys.argv` to its first entry before
   running handlers. The handler list is read once, before any handler runs, so `dev-env-sync.py`
   rewriting `settings.json` mid-run cannot change it.
6. **Shared modules are shared.** Handlers in one process import one copy of each shared module.
   `dev-env-sync.py` reloads `_settings_sync` after a pull (dev-env#1148) while
   `hook-liveness-check.py` may be reading it in another thread. Reload re-executes the module in place,
   and `hook-liveness-check.py` only calls `py_tokens`, which exists before and after; the window is
   accepted rather than giving each handler its own module copies.
7. **Output size.** Claude Code caps each hook's output at 10,000 characters (beyond that it saves the
   text to a file and shows a 2,000-character preview), and merged handlers now share one cap. Over the
   last 1,174 prompts on ANGSTROM-B the combined UserPromptSubmit context peaked at 5,955 characters;
   the dispatcher adds a warning to the user if a joined `reason`, `additionalContext` or
   `systemMessage` ever passes the cap.
8. **A stale canonical degrades, it doesn't break.** If the shared settings land before the scripts do,
   an old dispatcher reads `--event` and the event name as two handler paths, warns that they are
   missing, and combines the rest as PostToolUse until the pull brings the new dispatcher. Since
   `~/.claude/scripts` and the settings source come from the same canonical pull, the window is one
   prompt at most.
9. **Measurement.** Pre-registered on dev-env#851 before any run (issuecomment-7606774674); the
   results are in the stage 2 PR's Testing section. Per-handler headroom against each budget under
   the shared interpreter is read after merge from the `hook-timing-report.py` duration lines, with
   the production measurement.

**Alternative rejected:** a separate dispatcher script per event. It would duplicate the threading,
routing and budget logic stage 1 tested, for a difference that is only in how output is combined.

## Amendment 2 (2026-12-22): stage 3, PreToolUse gates, fail direction per handler

dev-env#1180 wires the PreToolUse Bash hooks (16) and PowerShell hooks (15) as one
`hook-dispatch.py --event PreToolUse` command each, so every Bash call starts one hook process
instead of 16. Write, Edit, NotebookEdit and Agent keep their own commands. Two things differ from
stages 1 and 2, where every handler is advisory or fails open.

1. **Fail direction is per handler.** `FAIL_CLOSED` names the two gates that fail closed:
   `pre-auto-merge-checkpoint-gate` (ADR-083) and `pre-tool-use-journal-compose-force-guard`
   (ADR-096). It is derived from the launcher's `GATE_SCRIPTS` (ADR-148), so the two lists cannot
   drift. For these, a crash that escapes their own guard (an exit other than 0 or 2), a missed
   budget, or a missing file is a block naming the gate, never a warning. So is a PreToolUse
   dispatcher that names one and crashes, or fails to import `_hookout` or `_hookutil`: the
   dispatcher defines the gate set and a standard-library block writer before those imports. Every
   other handler keeps the fail-open behavior above.
   **This is stricter than separate hooks were, in three places.** As its own process, a gate whose
   file was missing was skipped by the launcher (ADR-148), and a timeout was a non-blocking error.
   The compose guard also failed open on an import failure, by choice: it runs on every Bash call, so
   a broken import should not block all Bash. (The auto-merge gate already blocked on a failed
   dependency load, through its own module-level guard since dev-env#717/#718.) The dispatcher is the
   one place that sees all of these faults, and the choice is now fail closed for both gates: a
   silent pass of `gh pr merge --auto` or a same-day force compose is the harm they exist to prevent,
   while a block is loud, names the gate, and says to fix it from the user's own terminal if every
   call is blocked.
   **The missing-file case reverses ADR-148 inside the dispatcher.** ADR-148 made the launcher fail
   open for a missing gate because failing closed would block all Bash, the lockout it was written to
   end. A dispatcher told to run a gate that is not on disk now blocks every Bash and PowerShell call
   until the gate is restored. CI parses and tests both gates, and the settings sync refuses to apply
   hooks that name a missing script, but that check runs only at sync time: a canonical checkout that
   drifts after the sync (the ADR-148 incident) is not covered. This is the cost the user rules on at
   sign-off.
   **What still fails open.** Claude Code killing the dispatcher at its own timeout, as it did per
   hook; a syntax error in `hook-dispatch.py` itself, or a missing `_hook_launch.py` beside it, which
   no code in the file can catch; and a missing `hook-dispatch.py`, which the launcher skips as it
   skips any missing script (ADR-148). For that last one the launcher warns on every call, as for a
   missing gate, naming the gates the dispatcher would have run.
2. **Permission decisions merge most-restrictive first.** Claude Code lets a deny outrank an ask and
   either outrank an allow when separate hooks disagree ([hooks reference, PreToolUse decision
   control](https://code.claude.com/docs/en/hooks#pretooluse-decision-control)). The dispatcher does
   the same: an exit 2, a legacy `decision: "block"` or a `permissionDecision: "deny"` from any
   handler denies, then an `ask`, and the `allow` from `pre-tool-use-scratch-rm-allow` (ADR-147)
   passes only when nothing blocks or asks. A block with nothing else to carry still goes out as exit
   2 with stderr, exactly as before; beside a `systemMessage` it goes out as a JSON `deny`, whose
   reason Claude sees, so the user's messages survive. Plain stdout stays transcript-only, as it was.
3. **Budgets come from the timing ledger.** `hook-timing-report.py` on 2026-12-22 (ANGSTROM-B, 168 h)
   gave run p90s of 12-556 ms. In-process a handler's run also carries its imports, so each budget is
   the worst ledger run plus the startup p90, rounded up to 5 s and doubled for a fail-closed gate
   (whose missed budget blocks), and never under the wiring lint's floor. Every handler lands on its
   floor except the compose guard (20 s, from 10) and docker-start, whose own wait is bounded at
   150 s plus a 15 s probe, so it gets 170 s (it had 180 s as its own hook). The dispatcher timeout
   is 190 s. Its output goes out only after the slowest handler, so if Claude Code killed it at that
   timeout a deny other handlers had already reached would be lost; the 20 s between the largest
   budget and the timeout is over four times the slowest dispatcher start measured (4.3 s).
4. **The structural gates follow.** The wiring lint accepts `--event PreToolUse`, requires it on a
   PreToolUse dispatcher, and checks the timeout clears the largest budget plus the margin, which
   is 20 s for a PreToolUse dispatcher (10 s for the others). The
   safe-exit gate reads its fail-closed set from `hook-dispatch.FAIL_CLOSED`, pins it to the two
   gates, and checks each entry that runs one is a PreToolUse dispatcher; the dispatcher's own guard
   is still classified fail-open, since it blocks only through `block_for_gates`.
5. **Measurement.** Wall time and process starts per Bash call before and after are measured after
   merge on ANGSTROM-B under a pre-registration posted to dev-env#851, which then closes.

**Alternative rejected:** a fail-closed gate that blocks only commands it could have gated (a cheap
pattern per gate in the dispatcher, such as `gh pr merge` with `--auto`), so a broken gate would not
block unrelated calls. It copies each gate's trigger into a second place that must be kept in step
with the gate, and a pattern narrower than the gate's real trigger lets the gated command through,
which is the failure this amendment exists to close.

## References

- [Claude Code hooks reference](https://code.claude.com/docs/en/hooks): parallel execution of an
  event's hooks, exit-code semantics, and the PostToolUse JSON `decision`/`reason`/`systemMessage` fields.
- dev-env#851 (top-level), dev-env#1173 (stage 1), dev-env#848 (timing ledger, ADR-106 Amendment 2),
  dev-env#849 (hot-path gating), dev-env#850 (merge-path consolidation).
- ADR-007 (hook invocation), ADR-103 (output channels), ADR-106 (heartbeats), ADR-148 (launcher).
