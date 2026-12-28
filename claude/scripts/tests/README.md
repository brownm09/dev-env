# Test Suite Index — `claude/scripts/tests/`

This directory holds the dev-env hook/script test suite: `test_*.py` files, bash gates, and shared
test-support modules such as `_hook_wiring.py`. The tables below index each file that existed up to
`## Testing` item 118 ([dev-env#822](https://github.com/brownm09/dev-env/issues/822)). A newer test
has no row: its own first lines say when to run it and how
([dev-env#1309](https://github.com/brownm09/dev-env/issues/1309)). `test_readme_index_parity.py`
(Testing item 84) requires every file to have one or the other, and refuses a new row.

**Not the only test directory.** `claude/hooks/tests/` is a second, much smaller test directory
that `run-hook-tests.py` (below) also discovers and runs — e.g. `test-pre-push-lockfile.sh` lives
there, not here. It's out of scope for this index (tracked separately in
[dev-env#314](https://github.com/brownm09/dev-env/issues/314)); if a full suite run shows a file
you can't find a row for below, that's why, or it's a newer test with its own entry.

**This file is a navigational map, not the authoritative behavioral description.** For per-file
detail on tests up to item 118 — what each test pins, what's deliberately out of scope, incident
history — see [`docs/TESTING.md`](../../../docs/TESTING.md) (numbered items, one per file or file
pair, sharing the numbering of the index in the root [`CLAUDE.md`](../../../CLAUDE.md) →
`## Testing`) and the linked ADRs in [`docs/adr/INDEX.md`](../../../docs/adr/INDEX.md). A newer test
holds its own detail in its docstring or header comment.
[`docs/REFERENCE.md`'s "Script verification suite"](../../../docs/REFERENCE.md#script-verification-suite)
table covers a curated ~10-file subset with invocation strings and longer descriptions; this file
covers each test up to item 118, one line each.

**Running tests.** Every `test_*.py` runs as `py -3 claude/scripts/tests/<file>` from the repo
root; every `*.sh` runs as `bash claude/scripts/tests/<file>`. To run everything at once:
`py -3 claude/scripts/run-hook-tests.py` (add `--list` to see what would run without running it).
Discovery is glob-based (`test_*.py` / `*.sh`, `_`-prefixed files excluded) — a new test file is
picked up automatically by the runner. To find the tests for a script, from the repo root:
`git grep -l <script-name> -- claude/scripts/tests claude/hooks/tests`. No hit doesn't mean no
test, because a test may cover a script without naming it.

---

## Shared support modules

Tests for internal `_foo.py` libraries that live in `claude/scripts/` and get imported by
multiple hooks, rather than being wired as a hook themselves. `_hook_wiring.py`,
`_heartbeat_isolation.py`, `_throwaway_repo.py`, `_patient_timeouts.py`, `_rmtree_readonly.py` and `_cases.sh` are the exceptions: they live in *this* directory because they're
test-support infrastructure, not production code.

| Test file | Covers | Purpose |
|---|---|---|
| `test_bash_state.py` | `_bash_state.py` | Per-session repo/branch state file plus the drift-warning formatter shared by the four commit/PR-create/merge/every-Bash-call checkpoint hooks. |
| `test_closing_negation.py` | `_closing_negation.py` | The negated closing keyword: the lines from switchyard PR 21 and lifting-logbook PR 510 name their issues, and ordinary wording doesn't match. |
| `test_composed_output_scan.py` | `_composed_output_scan.py` | Fence- and code-span-aware detection of stray terminal output in composed journal markdown, behind `/journal-compose` Step 8b. |
| `test_gh_issue_state.py` | `_gh_issue_state.py` | Shared GitHub issue/PR REST state helpers (URL validation, PR-vs-issue filtering, `state` case normalization, paged-lookup stop condition) extracted from `reconcile-pending-tiles.py` for reuse by `retro-chain-status.py`. |
| `test_gh_project.py` | `_gh_project.py` | Shared `gh project item-add` wrapper (used by `post-tool-use.py` and `reconcile-project-board.py`'s orphan-add step) plus its best-effort item-ID cache — the zero-cost lookup path `get-project-item.sh` and `post-pr-merge-project.py` check first, falling back to a 1-point single-item query on a miss. |
| `test_hook_launch.py` | `_hook_launch.py` | The launcher in front of every wired hook (ADR-148): a missing script exits 0 with one ASCII `systemMessage` (the two fail-closed gates included, with louder text) rather than Python's blocking exit 2; a present script's exit code, stdio, `__name__`/`__file__`/argv and sibling imports pass through as under a direct `pyw -3` run; the missing-script warning is throttled per script (gates excepted) and its recovery text is PowerShell-safe; the launcher stays stdlib-only and in-process, enforced by an AST scan with known-bad references (timing is reported, not gated); its gate list matches `FAIL_CLOSED`. |
| `test_auto_resume.py` | `_auto_resume.py`, `session-start-auto-resume.py`, `auto-resume-launcher.py` | Auto-resume for interrupted desktop sessions (ADR-152): how a transcript tail is classified (interrupted vs clean, waiting on the user, user-stopped, API error), the fail-closed opt-in rules, the attempt cap, the hook's settle re-check that cancels a wake when a turn started meanwhile, and the launcher's process parsing and candidate filter. |
| `test_hook_dispatch.py` | `hook-dispatch.py` | The in-process dispatcher (ADR-151): how handlers' exit codes and streams combine (exit-2 texts, `systemMessage`s, both as `decision: block`, exit 1 and dropped ignored, ASCII-safe), and end to end through the launcher with fake handlers: stdin reaches each, a crash and a missing script fail open, a child's stdout can't corrupt the result, one duration line per handler, and a handler past its budget is dropped without holding the result back. |
| `test_hookio.py` | `_hookio.py` | Shared PostToolUse command-output reader, merge-marker detection, and the `scan_top_level` command-shape parser five PostToolUse hooks import. |
| `test_hookout.py` | `_hookout.py` | The shared hook advisory/block emitter — one encoding of the stdout/stderr/exit-code channel table every hook should route through. |
| `test_hookutil.py` | `_hookutil.py` | Sentinel-file, transcript-locate, transcript-record-reader, and heartbeat-recording helpers shared across Stop/PostToolUse hooks. |
| `test_journal_canon.py` | `_journal_canon.py` | Shared engineering-journal canonical-path resolution (env-override-or-default plus one comparison normalization) used by the four hooks that each independently duplicated this pattern and by the other journal scripts (dev-env#1409). |
| `test_journal_compose_force.py` | `_journal_compose_force.py` | Marker read/write/freshness helpers behind the journal-compose today-guard's mechanical `--force` enforcement. |
| `test_journal_schema.py` | `_journal_schema.py` | Shared manifest/open-PR/tile shard schema and validation helpers, used by the write-time advisory hook and the pre-compose validator. |
| `test_journal_shards.py` | `_journal_shards.py` | Shared numeric-shard (open-PR + tile) and legacy `open-prs.jsonl` reader, plus `project_dirs` — the `sessions/<project>/` walk that precedes both — used by `reconcile-open-prs.py`, `reconcile-pending-tiles.py`, and `post-compact.py`. |
| `test_repo_scan.py` | `_repo_scan.py` | Shared `find_git_repos()` directory-scan helper used by every `--scan-dir` mode across the worktree/board scripts. |
| `test_repo_target.py` | `_repo_target.py` | Shared `--repo`/PR-URL/issue-URL/positional-number resolver — ends the per-hook ADR-050 amendment treadmill for this concern. |
| `test_settings_sync.py` | `_settings_sync.py` | The owned/seed/machine-local split that keeps `~/.claude/settings.json` a real, app-owned file while dev-env still ships `hooks`/`permissions` (ADR-139). Pins that app-written keys survive a sync, that owned keys are *replaced* (so a silently-dropped `permissions.allow` entry cannot persist), that seed keys are presence-checked (so a `/config` change sticks), the ADR-079 backup/anchor/read-back discipline, and the symlink migration — including the cross-checkout case an earlier detector silently skipped. |
| `test_shell_write_detect.py` | `_shell_write_detect.py` | Shared shell-syntax primitives (quote masking with `<<` neutralization, redirect-target finding, POSIX/PowerShell tokenizers) extracted as a pure move from the ADR-129 journal guard for ADR-138's sibling to share. Item 94 runs the ADR-129 suite alongside it — that suite passing unchanged is the extraction's safety claim. |
| `test_skill_file_size.py` | `_skill_file_size.py` | Shared `SKILL.md` basename match and `.claude/hook-config.json` loader (`(warn_bytes, limit_bytes)`, one fallback contract) used by both size-guard hooks (ADR-127). |
| `test_winsubp.py`, `test_pyw_stdio.py` | `_winsubp.py` | Windows subprocess defaults (`CREATE_NO_WINDOW`, forced UTF-8 text mode) every subprocess-spawning hook applies; the latter probes real `pyw -3` stdio behavior end-to-end (local only; CI skips it). |
| `test_worktree_canon.py` | `_worktree_canon.py` | Shared worktree-path-to-canonical-root regex/resolution, used by the project-board hook pair and the two PreToolUse worktree guards. |
| `test_worktree_liveness.py` | `_worktree_liveness.py` | Active-session liveness check that stops prune/reclaim routines from severing a worktree with a live Claude Code session in it. |
| `test_worktree_recovery.py` | `_worktree_recovery.py` | Orphaned-worktree recovery recipe: renders it (destructive step kept out of the numbered sequence), pins `docs/REFERENCE.md`'s runbook to it by equality over runnable lines, and blocks the dev-env#751-disproven `worktree add --force`/`-f` form from every live surface. |
| `test_worktree_topology.py` | `_worktree_topology.py` | Worktree-on-`main` squat detection/diagnosis and park-target decisions shared by prune, sync, and the journal-canonical guard. |
| — | `_hook_wiring.py` | Not itself a test. Parses `claude/settings.shared.json` into wired hooks/events/timeouts once, shared by the four structural gates below and imported by `dev-env-doctor.py` (so a change here re-runs item 110 too). |
| — | `_throwaway_repo.py` | Not itself a test. `ThrowawayRepo` builds a temp repo with a local bare origin and a merged worktree, so `test_prune_merged_worktrees.py` and `test_reclaim_worktree_disk.py` can run the real scripts with no network and no risk to a real repo. |
| — | `_heartbeat_isolation.py` | Not itself a test. `isolate_heartbeat()` points `HOOK_HEARTBEAT_DIR_OVERRIDE` at a temp dir for the calling test process, so a test that runs a real hook never writes the production heartbeat ledger (dev-env#1163). |
| — | `_patient_timeouts.py` | Not itself a test. `patient_timeouts()` raises any `subprocess.run` timeout below 180 s to 180 s, and `patient_argv(script)` runs a script as `__main__` with that applied, so a hook's 5 to 24 s `git`/`gh` timeout can't make it fail open on a loaded machine in a test that isn't about timeouts (dev-env#1766, dev-env#1768). Tested by `test_patient_timeouts.py`. |
| — | `_rmtree_readonly.py` | Not itself a test. `rmtree_readonly(path, ignore_errors=False)` is the one test-cleanup rmtree: it clears the read-only bit git puts on its object files and retries, and with `ignore_errors` names on stderr what it still couldn't remove, so a cleanup can't leave a repo in %TEMP% (dev-env#1749, dev-env#1783). `_throwaway_repo._rmtree` is the same function under its old name. Tested by `test_rmtree_readonly.py`. |
| — | `_cases.sh` | Not itself a test. `run_cases` runs a bash self-test's independent cases a few at a time, prints them in order and adds up their counts; a case that dies counts as a failure (dev-env#1685). Tested by `test-cases-helper.sh`. |

## Structural / fleet-wide gates

Tests that reason about every wired hook at once — settings wiring, output-stream contracts,
exit-code safety, heartbeat compliance — rather than one script's behavior.

| Test file | Covers | Purpose |
|---|---|---|
| `test_hook_heartbeat_guard.py` | every wired hook | Structural gate: every wired hook calls `_hookutil.record_heartbeat("<own-name>")` as the first statement of `main()`. |
| `test_hook_heartbeat_isolation.py` | every test that runs a wired hook | Structural gate: a test file that runs a real hook (subprocess or `<module>.main()`) isolates the heartbeat ledger via `_heartbeat_isolation.py` or the override variable, so no test writes `~/.claude/scratch/hook-heartbeat/` (dev-env#1163). Calibrated against known-bad and known-good fixtures. |
| `test_hook_output_contract.py` | every wired hook | AST gate: no hook emits to a stream/exit-code combination Claude Code actually discards (stderr-on-exit-0, stdout-on-exit-2, `additionalContext` on a non-context event). |
| `test_hook_static_scans.py` | every wired hook, all `claude/scripts/*.py` | The ADR-007 static scans, run in CI: every hook runs `pyw -3` through the launcher and resolves; every subprocess-using script imports `_winsubp`; none spawns Python via `py`. Known-bad fixtures prove each scan can fail (dev-env#1194). |
| `test_hook_safe_exit_guard.py` | every wired hook | Structural gate: every wired hook has a top-level `try/except` in `__main__` that deterministically exits in its declared fail direction (open vs. closed). |
| `test_no_crude_command_substring_checks.py` | all `claude/scripts/*.py` | AST gate against `if "<cli>" not in command`-shaped string checks that false-match inside heredocs/quotes/subshells — the recurring false-positive class behind many ADR-050 amendments. |
| `test_run_hook_tests.py` | `run-hook-tests.py` | Tests the pure discovery/classification helpers behind the test-suite runner itself — the engine behind `py -3 claude/scripts/run-hook-tests.py` and the `hook-tests` CI workflow. |
| `test_sibling_hooks_hardened_io.py` | 12 of the 13 dev-env#1031/#1033 sibling hooks | AST gate against the unguarded `X.get("tool_input"/"tool_response", {}).get(...)` chain (dev-env#1028's crash class) plus malformed-payload smoke tests driving each hook's `main()` end-to-end; `pre-tool-use-worktree-path-check.py`'s own coverage lives in `test_worktree_path_check.py` instead. |
| `test_settings_hook_wiring.py` | `claude/settings.shared.json` | Lint: every `(event, matcher, hook)` entry resolves to a real script and carries a timeout at or above its budget floor. |
| `test_testing_index_parity.py` | `CLAUDE.md` + `docs/TESTING.md` | Asserts the `## Testing` index and `docs/TESTING.md` carry identical, contiguous item numbers and titles (the ADR-114 two-file sync rule), no numbered line past 118, and no number used twice. |
| `test_readme_index_parity.py` | this README + `claude/scripts/README.md` | Asserts every file in each indexed directory has a README first-column row or, for a new test or script, its own entry (and every row a real file), and that neither README gains a row — the drift `run-hook-tests.py`'s glob discovery never surfaces (dev-env#901). |
| `check-remote-read-hygiene.sh` | all `claude/**` | Lints for a `git show <ref>:<path>` paired with `2>/dev/null` — the MSYS path-mangling false-absent class where git's swallowed `fatal:` reads as "file absent" (dev-env#602/#877, ADR-120). |
| `check-script-path-hygiene.sh` | all `claude/scripts/*.sh`, `claude/hooks/*` | Lints for a `$HOME`-rooted scratch path piped to `node` (Git Bash vs. Node-on-Windows path-resolution mismatch, dev-env#334). |
| `run-pylint-unreachable.sh` | all `claude/scripts/*.py` and `claude/scripts/tests/*.py` | Runs pylint's `unreachable` (W0101) check alone — dead-code-after-return/raise, independent of type annotations. |
| `run-shellcheck.sh` | all repo shell scripts | Shellcheck at `--severity=warning` plus SC2086, blocking; self-skips if shellcheck isn't installed locally. |

## Tests for individual hooks & scripts

### Engineering journal & stub workflow

| Test file | Covers | Purpose |
|---|---|---|
| `test_check_journal_compose_liveness.py` | `check-journal-compose-liveness.py` | Detects an in-flight session still writing stubs for the date `/journal-compose` is about to merge. |
| `test_journal_canonical_guard.py` | `journal-canonical-guard.py` | Detects/auto-corrects the engineering-journal canonical checkout being left on a hijacked branch. |
| `test_journal_compose_force_resolve.py` | `journal-compose-force-resolve.py` | CLI glue that writes the today-guard's `--force` marker to disk. |
| `test_journal_draft_worktree_guard.py` | `pre-tool-use-journal-draft-worktree-guard.py` | Blocks isolating the `draft/YYYY-MM-DD` stub workflow into its own worktree — it must stay on the shared canonical. |
| `test_journal_onboard_check.py` | `journal-onboard-check.py` | One-time per-session onboarding nudge for a project with no journal home yet. |
| `test_journal_compose_meta.py` | `journal-compose-meta.py` | `/journal-compose` Step 6.7 (dev-env#52, #892): a fixture day end to end (records → verified derived stubs and schema-valid manifest shards → gated install → simulated Step 9 → `check-clean`), the old `_draft.md` shape failing the check, `check-staged` and `install`'s tracked-versus-untracked rule against a real linked git worktree, every rejection class named (too-short evidence, the opening brief), replace, all-or-nothing swap and idempotence semantics, the per-category install gate, the skill's own Phase 2 and Step 10 commit blocks run end to end in a real bash, and drift gates (mutation-tested) tying the skill's section headings, trigger slugs, Step 6.7/10/10.5 wiring, `claude/CLAUDE.md`'s trigger list and the routine's meta rule to the helper. `verify`'s report-only TOC-anchor and token-provenance checks (dev-env#1574) are pinned on the 2026-10-01 first-composed and repaired shapes and on slugs GitHub rendered. |
| `test_journal_project_repo_map.py` | `journal-project-repo-map.py` | Step 8a Source 3 project→repo-slug resolution: the dev-env#1045 regression (both the `Repository:` spelling and the `**` bold markers, each with the old pattern as a control), root-README-vs-project-README precedence, rejection of prose PR links that name a *different* repo, and the named-skip / `SOURCE3_MAPPING_EMPTY` observability contract. |
| `test_journal_shard_write_advisory.py` | `journal-shard-write-advisory.py` | Write-time PostToolUse validation of manifest/open-PR/tile shards against the schema (BOMs, missing fields, filename-vs-embedded-number mismatches, tile `cwd`/`stub`/`task_id` shape) as they're written. |
| `test_journal_shell_write_guard.py` | `pre-tool-use-journal-shell-write-guard.py` | Blocks a shell-based content-write (redirect/heredoc/PowerShell write cmdlet) targeting a stub/manifest/open-PR/tile path shape — pins the heredoc-declaration-line masking fix as the critical regression case. |
| `test_journal_stop_check.py` | `journal-stop-check.py` | Stop-hook archive reminder plus stale-draft/unmerged-branch advisories at session end. |
| `test_new_day_journal_check.py` | `new-day-journal-check.py` | Day-rollover detection: the canonical resting on a draft branch dated other than today, and stubs dated *after* their branch. Also the late-commits check against a throwaway git origin: a kept branch with no late commits is not flagged. |
| `test_post_compact.py` | `post-compact.py` | Reads and unions open-PR shards + legacy `open-prs.jsonl` at PostCompact time. |
| `test_pre_tool_use_journal_compose_force_guard.py` | `pre-tool-use-journal-compose-force-guard.py` | Mechanically blocks a same-day `/journal-compose` git operation unless a fresh `--force` marker exists. |
| `test_reconcile_late_stubs.py` | `reconcile-late-stubs.py` | End to end against a throwaway git origin, with only `gh` faked: a moved stub and manifest take the target branch's date so compose finds them, a day merged from `compose/<D>` is found, and the latest merge decides what is late. Also name collisions, repeat runs moving nothing, legacy manifests split into shards, suffixed branches, and report dates not counting as composed days. |
| `test_reconcile_open_prs.py` | `reconcile-open-prs.py` | Reconciles open-PR shards against live GitHub state (removes shards for merged/closed PRs) and classifies uncommitted shard changes into commit-safe deletions vs. a concurrent session's in-flight shards. Also the REST transport's two silent hazards (`state` upper-cased; MERGED recovered from the separate `merged`/`merged_at` signal, pinned end-to-end through the `unlink`), the jq projection's structural gate, and the lookup budget + its unresolved count. |
| `test_reconcile_pending_tiles.py` | `reconcile-pending-tiles.py` | Reconciles tile shards against live issue state; URL validation in front of the unlink, filename-authoritative issue numbers, one paged REST read per repo, and the REST transport's two silent hazards (PR rows dropped, `state` upper-cased). Also covers the orphaned-deletion advisory (dev-env#958): exact porcelain-code classification, per-item re-confirmation, and the ready-to-run commit recommendation. |
| `test_retro_chain_status.py` | `retro-chain-status.py` | Read-only per-repo classifier for the retro-action chained-tile backlog: reports ALIVE/UNRESOLVED/NO_QUEUE_FOUND/QUEUE_EXHAUSTED/ALL_TILED/AMBIGUOUS/NEEDS_REFILL from tile-shard + queue-issue-checklist state; never mutates anything, invoked by the `retro-chain-refill` skill. |
| `test_deferred_followup_sweep.py` | `deferred-followup-sweep.py` | Report-only sweep for deferred acceptance criteria whose follow-up closed after the merge: extraction, the closure rules, and the switchyard PR 13 and lifting-logbook PR 115 references. |
| `test_stop_journal_stub_checkpoint.py` | `stop-journal-stub-checkpoint.py` | Stop-hook checkpoint: a report/analysis/verification session that did substantive work must leave a stub. |
| `test_stub_push_archive_reminder.py` | `stub-push-archive-reminder.py` | Push-error guard plus unresolved-open-PR detection behind the "archive the branch" reminder after a journal push. |
| `test_validate_manifest.py` | `validate-manifest.py` | Pre-compose validator: every manifest shard/legacy entry has all five required fields. |

### PR / merge workflow

| Test file | Covers | Purpose |
|---|---|---|
| `test_canonical_mutate_guard.py` | `pre-tool-use-canonical-mutate-guard.py` | Blocks git-mutating Bash/PowerShell commands run against a canonical (non-worktree) checkout. |
| `test_post_merge_tile_checkpoint.py` | `post-merge-tile-checkpoint.py` | Reminds to enumerate follow-up tiles immediately after a merge. |
| `test_post_pr_merge_project.py` | `post-pr-merge-project.py` | Moves the merged PR's project-board item to Done. |
| `test_post_pr_merge_pull.py` | `post-pr-merge-pull.py` | Fast-forwards local `main` (or parks a squatting worktree) after a merge. |
| `test_post_pr_merge_reclaim.py` | `post-pr-merge-reclaim.py` | Triggers disk reclamation after a successful merge. |
| `test_pr_merge_reminder.py` | `pr-merge-reminder.py` | Journal-stub reminder after a `gh pr create`/`merge`/`push`, scoped to the actual target repo. |
| `test_pre_auto_merge_checkpoint_gate.py`, `test-auto-merge-checkpoint-gate.sh` | `pre-auto-merge-checkpoint-gate.py` | Fail-closed gate on `gh pr merge --auto`: requires a fresh PR comment with both a clean review-findings marker and a complete premerge-checkpoints marker. |
| `test_pre_commit_branch_check.py` | `pre-commit-branch-check.py` | Shows the current branch plus a repo/branch drift warning as a visible checkpoint before commit. |
| `test_pre_merge_branch_check.py` | `pre-merge-branch-check.py` | Shows the current branch plus a drift warning as a visible checkpoint before merge. |
| `test_pre_merge_findings_gate.py`, `test-merge-findings-gate.sh` | `pre-merge-findings-gate.py` | Blocks `gh pr merge` unless open `/review` findings have a recorded disposition. |
| `test_pre_merge_message_check.py` | `pre-merge-message-check.py` | Surfaces any queued user message before a merge proceeds. |
| `test_pre_merge_numbering_check.py` | `pre-merge-numbering-check.py` | Blocks a merge that would collide CLAUDE.md Testing-item numbers or ADR numbers with `origin/main`. |
| `test_pre_pr_create_check.py` | `pre-pr-create-check.py` | Pre-PR checklist (testing, suppression, baseline, doc-reconciliation) plus branch/drift display. |
| `test_stop_tile_enumeration_gate.py` | `stop-tile-enumeration-gate.py` | Stop-hook gate: blocks ending a session with a merged PR, a dangling issue, an untabled tile spawn, or a tile spawned without its shard, unless the follow-up enumeration ran. |

### Worktrees & disk management

| Test file | Covers | Purpose |
|---|---|---|
| `test_disk_space_check.py` | `disk-space-check.py` | Free-space classifier (ok/warn/act) wired to both `UserPromptSubmit` and `PreToolUse(Bash)`. |
| `test_prune_merged_worktrees.py` | `prune-merged-worktrees.py` | Removes worktrees whose branch is merged (or, opt-in, whose diff is all-ephemeral) and not live. |
| `test_reclaim_worktree_disk.py` | `reclaim-worktree-disk.py` | Deletes `node_modules`/`.turbo` from idle, merged, or dirty-excluded worktrees to reclaim disk. |
| `test_sweep_scratch_debris.py` | `sweep-scratch-debris.py` | On-demand sweep of accumulated per-session marker/sentinel files under `scratch/`. |
| `test_worktree_npm_install.py` | `worktree-npm-install.py` | Pre-install free-space gate for a new worktree's `npm install` (refuses rather than silently truncating on low disk), plus the truncation audit that classifies an existing `node_modules` and decides repair vs. advise. |
| `test_worktree_path_check.py` | `pre-tool-use-worktree-path-check.py` | Blocks a Write/Edit from an orphaned worktree, or one whose absolute path escapes to the canonical root. |

### GitHub project board

| Test file | Covers | Purpose |
|---|---|---|
| `test_post_tool_use.py` | `post-tool-use.py` | Adds a newly created issue/PR to the project board and prints the field-set commands. |
| `test_reconcile_project_board.py` | `reconcile-project-board.py` | Finds open issues missing from the board and open board items missing a required field. |

### Session state, reliability & token tracking

| Test file | Covers | Purpose |
|---|---|---|
| `test_claude_md_size.py` | `claude/CLAUDE.md`, `CLAUDE.md` | Caps the global and project instruction files' sizes and checks their local links resolve, including anchors into `docs/REFERENCE.md` (ADR-159). |
| `test_dev_env_sync.py` | `dev-env-sync.py` | Fast-forwards the canonical checkout's `main` on every prompt; escalates a persistent pull failure. |
| `test_hook_liveness_check.py` | `hook-liveness-check.py` | Warns when a wired hook's heartbeat ledger has gone stale (hasn't recorded in its expected cadence). |
| `test_hook_timing_report.py` | `hook-timing-report.py` | Per-hook duration percentiles from the heartbeat's `.dur.jsonl` lines: window and malformed-line filtering, numbered slowest-first table, empty/missing ledger, and a round trip against `_hookutil.record_duration`'s own output. |
| `test_idle_refresher.py` | `idle-refresher.py` | Injects a "here's what we were doing" cue after a long idle gap between prompts, stating the context size re-cached and suggesting `/clear` with a hand-off. |
| `test_memory_write_advisory.py` | `memory-write-advisory.py` | Flags a durable memory write that has no paired immortalization issue. |
| `test_posttooluse_inert_advisory.py` | `posttooluse-inert-advisory.py` | Stop-hook safety net: detects a session with a dev-env board action and no PostToolUse hook output at all. |
| `test_pre_bash_drift_check.py` | `pre-bash-drift-check.py` | Elapsed-time-gated repo/branch drift check on every Bash call, not just the three merge-adjacent checkpoints. |
| `test_pre_tool_use_nested_agent_background_guard.py` | `pre-tool-use-nested-agent-background-guard.py` | Blocks a nested `Agent`-tool spawn that omits `run_in_background` entirely, but only once the same session has shown its subagent schema offers the field; an explicit value or a top-level spawn passes through untouched (ADR-126, Amendment 2026-10-24). |
| `test_scratch_rm_allow.py` | `pre-tool-use-scratch-rm-allow.py` | End-to-end subprocess cases: allows a scratch-only `rm` written with a literal path, in-command variables, `cd`, quoted backslash or `/c/` drive forms, or a final-component glob; gives no decision for a chained non-rm segment, a `..` escape, command substitution, an unresolved variable, a relative path with no `cd`, recursive on the scratch root or a glob, a pipe/redirect, malformed stdin, or a non-Bash tool. Also pins `~`/`$HOME` under a matching vs. divergent `HOME` (against a fake home) and the best-effort approval log. Each fall-through is also checked in-process to come from a deliberate reject, not a swallowed crash; platform-gated cases are counted as skips (ADR-147). |
| `test_session_mode_prompt.py` | `session-mode-prompt.py` | One-time per-session reminder of the active permission mode. |
| `test_shell_content_write_guard.py` | `pre-tool-use-shell-content-write-guard.py` | Blocks a Bash/PowerShell command writing a hazard-bearing inline literal to a file (heredoc, `echo`/`printf`, `node -e`/`py -c`, `sed -i`, a PowerShell `-Value`/here-string) — and, as of ADR-138 Amendment 1, a heredoc feeding `gh`/`git`'s own prose argument (`--body-file -`, `-F -`); program-output redirection and an interpreter's stdin are never matched. Reproduces all three dev-env#1041 occurrences and pins the accepted scope gaps (ADR-138). |
| `test_replay_scratch_rm_allow.py` | `replay-scratch-rm-allow.py` | Hermetic synthetic-transcript tests for the ADR-147 replay: Bash-only extraction and malformed-line tolerance, total/unique/candidate/approval counts, approvals agreeing command-for-command with the hook's `decide()`, the hook's own reject reasons (candidates only), the outside-candidates anomaly counter, truncation, and that replaying never writes the approval log. |
| `test_replay_shell_content_guard.py` | `replay-shell-content-guard.py` | Hermetic synthetic-transcript tests for the ADR-138 Amendment 1 reader: tool_use/tool_result pairing, malformed-line tolerance, dedup, override counting, truncation (the privacy property), and the enrichment ratio's two denominators — pinned against a hand-computed 1.0x fixture so a conflated denominator cannot pass. |
| `test_session_mode_report.py` | `session-mode-report.py` | On-demand report (not a hook) auditing which sessions started outside `plan` mode. |
| `test_session_start_sync.py` | `session-start-sync.py` | Fetch/fast-forward-only-or-warn drift check on `SessionStart`, generalized to any repo a session starts in (ADR-130). |
| `test_skill_file_size_advisory.py` | `skill-file-size-advisory.py` | Non-blocking nudge when a `SKILL.md` write/edit lands at/above a lower watermark, ahead of the hard-block guard's ceiling (ADR-127). |
| `test_skill_file_size_guard.py` | `pre-tool-use-skill-file-size-guard.py` | Blocks a Write/Edit that would leave a `SKILL.md` file over a configurable byte ceiling; an exactly-at-limit size and an Edit that shrinks an already-oversized file both pass (ADR-127). |
| `test_stop_experiment_verdict_gate.py` | `stop-experiment-verdict-gate.py` | Stop-hook backstop for the experiment-verdict half of the Experimental Rigor protocol: blocks the stop when an assistant message states a process-experiment conclusion with no `/experiment-audit` run and no skip override (ADR-115). |
| `test_turn_count_hook.py` | `turn-count-hook.py` | The `[session-size]` warning on growth (silent at a large start). Context-growth journal-stub bands: once per band, post-compaction growth, sidechain records skipped, stub discovery, config fallback, and an end-to-end subprocess run (ADR-150). |
| `test_token_attribution.py` | `_token_pricing.py`, `token-report.py` | Model prices, unknown models reported as unpriced, and `--attribution` dollars pinned against a hand-computed transcript, with no transcript text in the output. |
| `test_token_tracker.py` | `token-tracker.py` | Per-session token/cost aggregation and the once-per-session locate-failure advisory. |
| `test_usage_snapshot.py` | `usage-snapshot.py` | OAuth-token expiry classification plus the merge-confirmation predicate for the post-tool-use usage snapshot. |
| `test_window_flash_monitor.py` | `window-flash-monitor.py` | Console-flash recorder (ADR-155): flash detection, focus-loss timing, source lookup from process history, the title rule, retention and the report, over fixtures. `--live` runs the real monitor against real windows (local only; CI runs only the fixtures). |

### Utility & setup scripts

Scripts invoked directly (by a person or a skill), not wired as Claude Code hooks.

| Test file | Covers | Purpose |
|---|---|---|
| `test-baseline-tests-gc.sh` | `baseline-tests.sh` | Branch-existence-based cleanup (`gc`) of stale pre-existing-test-failure baseline snapshots. |
| `test-claude-wrappers.sh` | `bin/claude`, `bin/claude.cmd` | Runs both wrappers against fixture install directories: which binary each starts for each layout (current and older location, flat and hash directories, numeric version sort), the error and exit 1 when none exists, and arguments, exit code, stdin and environment passing through unchanged (dev-env#1142). |
| `test-get-project-item.sh` | `get-project-item.sh` | Execution smoke test (not just `bash -n`) resolving an issue number to a project item ID. |
| `test-journal-compose-replay.sh` | `journal-compose-replay.sh` | Drives `/journal-compose` Step 10.5's conflict-recovery replay against throwaway fixture repos: uncontested paths replay wholesale, contested ones 3-way merge or stop with exit 2. |
| `test_issue_dup_eval.py` | `experiments/2026-11-issue-dup-retrieval/` | Calibrates the duplicate-issue retrieval experiment's scorer against known-good and known-bad rankers, proves the outcome map can reach every verdict, and checks committed files for private text (ADR-157). |
| `test-merge-stale-pr.sh` | `merge-stale-pr.sh` | Drives the stale-journal-PR remediation script against throwaway fixture repos with `gh` stubbed. |
| `test-setup-link-loop.sh` | `setup.sh` | Drives the extracted `link_claude_windows`/`link_claude_unix` functions against a throwaway `$HOME`, then the rest for real: real items backed up, links pointing outside dev-env recorded, a backup never overwritten; `--restore` putting items, links, `settings.json` and `core.hooksPath` (unset included) back, converging, and refusing a directory setup didn't write; `win_cmd`, the symlink probe, the cmd-special-character and HOME guards, and the dispatch guard; every link fixture asserted to exist first, and a case this machine can't run counted as skipped, never passed. |
| `test_dev_env_doctor.py` | `dev-env-doctor.py` | The install health check's pure decision helpers, fixture-only apart from one real dangling junction: link lists pinned against `setup.sh`, dangling links and missing hook scripts FAIL, zero commands or no readable script path FAIL rather than passing vacuously, gh sign-in decided offline, compile warnings on every Python version, the journal-draft and `core.hooksPath` matrices, and a crashing check reported as a FAIL. |

---

## Adding a new test file

1. Name it `test_*.py` (pure Python, offline-testable where possible) or `*.sh` (a bash gate or a
   behavioral driver against a real hook via stdin/subprocess) and drop it in this directory —
   `run-hook-tests.py` discovers it automatically, no wiring needed.
2. Open the module docstring (Python) or header comment (bash) with what it covers, followed by
   its index entry, within the file's first 10 lines. Each line starts its own line, the first names
   what it covers so `git grep` can find it, and the second names this file on that same line:

       Required when changing `claude/scripts/foo.py`.
       Run: py -3 claude/scripts/tests/test_foo.py

   What the test pins, scope gaps and incident history go below that, in the same docstring or
   comment. `test_testing_index_merge.py` is an example.
3. Add nothing to this README, the root `CLAUDE.md` or [`docs/TESTING.md`](../../../docs/TESTING.md).
   Editing those is what made every pair of test-adding PRs conflict
   ([ADR-074 Amendment 1](../../../docs/adr/074-pre-merge-numbering-collision-check.md)).
   `test_testing_index_parity.py` refuses a new numbered item, and
   `test_readme_index_parity.py` refuses a new row, or a test with neither a row nor an entry. A
   shared support module isn't a test: it needs a row in this README's second column and an
   exemption in that gate.
