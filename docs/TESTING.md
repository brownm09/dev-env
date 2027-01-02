# dev-env Test Suite — Per-Item Behavioral Detail

Moved verbatim from the root `CLAUDE.md` `## Testing` section (2026-07-17, ADR-114) so the
always-loaded instruction file carries only the index. **Item numbers here match the index
in [`CLAUDE.md` → `## Testing`](../CLAUDE.md) one-to-one** — keep the two in sync. The list
stops at item 118: a new test takes no number and adds nothing here, and its detail goes in
the test file ([ADR-074 Amendment 1](adr/074-pre-merge-numbering-collision-check.md)).

For a one-line navigational map of the older tests, see
[`claude/scripts/tests/README.md`](../claude/scripts/tests/README.md). To run everything:
`py -3 claude/scripts/run-hook-tests.py` (from the repo root).

## Items

1. **Hook-script syntax check** — run from the repo root to verify all hook scripts parse:

   ```bash
   py -3 -c "import ast,sys; [ast.parse(open(f,encoding='utf-8').read(),f) for f in sys.argv[1:]]" claude/scripts/*.py
   ```

   `ast.parse` is used instead of `py_compile` because the latter writes `.pyc` files into
   `claude/scripts/__pycache__/` as a side effect (see [dev-env#276](https://github.com/brownm09/dev-env/issues/276));
   neither `-B` nor `PYTHONDONTWRITEBYTECODE=1` suppresses that. On Windows, `python3` resolves
   to the Microsoft Store stub — use `py -3` (the Windows Python Launcher), see [ADR-007](adr/007-hook-command-invocation.md).

2. **`pyw -3` stdio verification** (Windows-only — confirms `pythonw.exe` honors parent-supplied
   pipes, the invariant ADR-007's 2026-06-01 decision relies on). Every check spawns a real
   `pythonw.exe`, so `run-hook-tests.py` skips this file and CI never runs it; run it locally. (The
   static scans that used to live here are now item 109, which CI runs.)

   ```bash
   py -3 claude/scripts/tests/test_pyw_stdio.py
   ```

3. **Pre-push hook self-test** — required when changing `claude/hooks/pre-push`. Drives the real
   hook against throwaway fixture repos with a stubbed `npm` and asserts the lockfile-drift guard's
   BLOCK / PASS / SKIP paths, working-tree restoration, and repo-hook chaining (see [ADR-036](adr/036-lockfile-drift-prevention.md)).
   With a stubbed `gh`, it also asserts the resurrected-draft guard blocks a push to a past `draft/<D>`
   when the day merged from `draft/<D>` or `compose/<D>`, allows it when neither merged, and queries
   both heads (dev-env#1205). It also asserts the merge-base warning stays quiet on an
   engineering-journal `draft/YYYY-MM-DD` push behind `origin/main` and still fires, from the same
   fixture, on a non-draft journal branch and on a draft-named branch in another repo (dev-env#1272),
   and that it stays quiet on a tag push, such as `/journal-compose`'s `composed/*` tag (dev-env#1661).
   The fixture repo is built once and copied, and scenarios run four at a time through `_cases.sh`
   (dev-env#1685):

   ```bash
   bash claude/hooks/tests/test-pre-push-lockfile.sh
   ```

4. **Docs-only guard** — for docs-only changes to `claude/CLAUDE.md`: run
   `grep -n 'date -u' claude/CLAUDE.md` and confirm every match is in an internal operational
   artifact context (lock files, log timestamps) — not in stub filename or branch name descriptions.

5. **Script path-hygiene lint** — required when adding or changing any `claude/scripts/*.sh` or
   `claude/hooks/*` shell script. Flags the [dev-env#334](https://github.com/brownm09/dev-env/issues/334)
   failure class: a `$HOME`-rooted scratch/temp path passed to `node` (Git Bash writes
   `/c/Users/...` → `C:\Users\...`, but Node-on-Windows re-resolves the same string to
   `C:\c\Users\...` → ENOENT). Scripts must use the literal `C:/Users/brown/.claude/scratch`
   instead. Hermetic; comments mentioning `$HOME` are ignored.

   ```bash
   bash claude/scripts/tests/check-script-path-hygiene.sh
   ```

6. **`get-project-item.sh` smoke test** — required when changing `claude/scripts/get-project-item.sh`.
   Actually *runs* the script (which `bash -n` cannot — #334 parsed cleanly yet failed at runtime).
   The test is two files, since together they came within seconds of the runner's limit on a busy
   machine (dev-env#1685). `test-get-project-item.sh` is hermetic and runs in CI: a cache hit makes no `gh` call, and a stub `gh` on `PATH`
   pins the cache-miss lookup — it picks the item on the wanted board by number and owner, including
   past a null element and an error about another board, reports `no item found` (exit 1) for another
   owner's same-numbered board, a `NOT_FOUND` response or no board at all, writes nothing to the cache
   on a no-match, and exits 2 with gh's own message on any other failure. Those stubs exit 1, as gh does
   for a rate limit, so a failed lookup can't pass for an absent item by exit code alone. The stubs need
   no scratch directory, since the response reaches node on stdin. `test-get-project-item-live.sh` is live: a known issue and a known PR resolve to
   `PVTI_` ids, a nonexistent issue and an issue on another board only exit 1 (with a control showing
   that issue does resolve on its real board). It SKIPs
   (exit 0) when `gh` is unauthenticated/offline, so it is a local pre-PR check, not a CI gate.
   It also SKIPs when a live lookup fails on the GraphQL rate limit after the preflight passed
   (gh's message contains `rate limit`), since the budget is shared and the board workflow can spend
   it mid-run; any other failure stays a FAIL (dev-env#1061).

   **GraphQL cost per run: 6 points** — the preflight plus 5 lookups, each one query at 1 point
   (counted with a logging `gh` shim; each query priced with `rateLimit(dryRun: true)`). Before
   dev-env#1246 each lookup forced a full-board fetch, about 2,022 points per run, which is what
   exhausted the shared budget on 2026-11-05 (dev-env#1238). The live file runs in every
   `run-hook-tests.py` pass, so keep live lookups few.

   ```bash
   bash claude/scripts/tests/test-get-project-item.sh
   bash claude/scripts/tests/test-get-project-item-live.sh
   ```

7. **shellcheck gate** — recommended when changing any shell script. Blocking at `--severity=warning`,
   plus the info-level SC2086 (unquoted expansion), on which the tree is clean as of 2026-12-11,
   shellcheck 0.11.0 (dev-env#1606). A finding that is wrong for its line is disabled there with a
   `# shellcheck disable=SCnnnn  # <reason>` comment. The rest of info, mostly SC2015 `A && B || C`
   idioms in tests, is printed advisorily and not gated. SKIPs (exit 0) with an install hint when `shellcheck` is absent — it is not installed by
   default here and `choco install shellcheck` needs an elevated shell, so set `SHELLCHECK_BIN` to a
   [portable binary](https://github.com/koalaman/shellcheck/releases) to run it locally. It skips on
   the Windows CI job too, but runs on every PR in the Linux job (`Cloud bootstrap tests (linux)`,
   step "Run the shellcheck gate"), whose image ships shellcheck (dev-env#1062).

   ```bash
   bash claude/scripts/tests/run-shellcheck.sh
   ```

8. **usage-snapshot classifier test** — required when changing `claude/scripts/usage-snapshot.py`.
   Runs the real `main()` on a confirmed merge against real temp credentials files
   ([dev-env#1299](https://github.com/brownm09/dev-env/issues/1299),
   [dev-env#1139](https://github.com/brownm09/dev-env/issues/1139)): an expired token, a missing file
   and a file with no usable token each exit 2 with an advisory naming `claude auth login`, reach
   neither the usage API nor any process spawn; `ok` and `expiring` tokens reach the usage API and emit
   the snapshot, also with no spawn. Spawns are recorded at `subprocess.Popen`, which `subprocess.run`
   goes through, and refused, so no test can start a real process. The known-bad reference is
   `test_spawn_recorder_catches_a_reinstated_refresh`: the old refresh's call put back inside `main()`,
   with its exception swallowed as the old code did, must be recorded. Without it the empty-list
   assertions could pass vacuously.
   Exercises the pure `classify_token()` helper offline (no network, no credentials file): pins the
   `no_expiry` / `ok` / `expiring` / `expired` states and the expiry boundary, asserting only `expired`
   carries an advisory (an `expiring` token is used, so it has none,
   [#1328](https://github.com/brownm09/dev-env/issues/1328)) and that an expired
   token now yields a user-facing advisory rather than the silent skip it did before
   [#355](https://github.com/brownm09/dev-env/issues/355). Also exercises the pure
   `merge_confirmed(command, output)` predicate offline: pins that a worktree-merge payload (gh's
   success marker present, exit code non-zero) confirms despite the exit code, while a queued
   `--auto` (no marker yet) and a non-merge command do not — the exit-code-only gate this replaced
   silently dropped the snapshot on every worktree merge
   ([dev-env#474](https://github.com/brownm09/dev-env/issues/474), ADR-049/ADR-050 amendment). Also
   (PR5 of dev-env#717, [dev-env#736](https://github.com/brownm09/dev-env/issues/736)) pins
   `status_label()` (renamed from `status_emoji`) and the `format_snapshot()` static template as
   `.isascii()`, plus — the real end-to-end guarantee — that
   `ascii_sanitize(format_snapshot(<non-ASCII action>))` is `.isascii()` (the action column
   interpolates arbitrary Unicode, so wire-safety lives in `emit_block`, not `format_snapshot`): the
   emoji and `≤` were ASCII-ified (OVER/NEAR/OK tokens, `<=`) and all four emissions moved onto
   `_hookout.emit_block` (exit-2 stderr, `ascii_sanitize` backstop + exit-code-safe `finally`), so a
   cp1252 encode crash can no longer flip exit 2→0 and silently drop the snapshot (the #670 pattern);
   `status_label`/`format_snapshot` were previously unexercised. Also pins that `merge_confirmed`
   now recognizes the two-step REST merge fallback (`gh api -X PUT repos/{owner}/{repo}/pulls/{N}/merge`
   whose response body carries `"merged":true`) as a confirmed merge, and that a REST call without that
   marker — or the REST path text sitting only inside a quoted string — is not
   ([dev-env#986](https://github.com/brownm09/dev-env/issues/986); a `gh pr merge` outage, e.g. a
   GitHub GraphQL rate-limit exhaustion, bypasses `gh pr merge` entirely and never prints gh's own
   success marker, so this hook previously silently dropped the snapshot on every REST-only merge).
   Also pins `resolve_merge()` — the pure decision function that replaced the inline branching in
   `main()` and makes each branch's outcome (`"marker"`, `"rest_marker"`, `"not_merge_shape"`,
   `"help_only"`, `"gh_view_confirmed"`, `"gh_view_unconfirmed"`) an explicit,
   traced return value — covering all six `reason`s, including the two live-`gh pr view` outcomes via
   an injected `confirm_fn` so the network
   call is never exercised. A seventh, `no_confirm_needed`, was removed in dev-env#1251: it needed an exit
   code the payload never carries, so a queued `--auto` now pays the live call. Added because two
   live reproductions after the original dev-env#474 fix landed (PR #954 on 2026-08-07, PR #988 on
   2026-08-16) both saw no snapshot appear with no way to tell which fallback branch actually ran; every
   merge-shaped invocation is now appended as one line to a best-effort JSONL trace
   (`C:/Users/brown/.claude/scratch/usage-snapshot-merge-trace.log` via `_log_merge_trace`) so the next
   occurrence has a permanent record. `_log_merge_trace` is pinned for its append/create-dirs,
   never-raise-on-write-failure, and 500-line cap (a `/review` finding on PR #998 — an uncapped trace
   grows forever) contract (real tempfile I/O, no network). The live usage API call is not covered (the
   repo avoids urllib mocks).

   ```bash
   py -3 claude/scripts/tests/test_usage_snapshot.py
   ```

9. **worktree-npm-install gate test** — required when changing `claude/scripts/worktree-npm-install.py`.
   Covers the hook's two decisions: the pre-install free-space gate
   ([ADR-045](adr/045-pre-install-freespace-gate.md)) and the node_modules-truncation audit
   ([ADR-142](adr/142-node-modules-truncation-gate.md), dev-env#970).

   **Free-space half.** Exercises the pure `install_decision()` helper offline (no disk, no network,
   no npm): pins the `proceed` / `reclaim-first` / `abort` decisions and the 10 GB / 5 GB threshold
   boundaries that gate a low-space install against silent ENOSPC truncation. The synchronous
   reclamation ladder and the real install are not covered (they shell out; the repo avoids
   subprocess mocks).

   **Truncation half.** `classify_package_dir()`, `truncation_verdict()` and `is_staging_name()` are
   pure and covered exhaustively; `scan_node_modules()` runs against real temp-directory fixtures,
   following `test_reclaim_worktree_disk.py`'s fake-worktree precedent (item 30). A case that can't
   run on this machine (junctions off Windows, symlinks without the privilege) prints `skipped:` and
   counts as skipped, never as passed — lowercase, because the runner reads a leading `SKIP:` as a
   whole-file skip (dev-env#1212).

   **Several thresholds here are calibration constants, so the tests pin the measurement rather than
   the arithmetic.** `test_measured_benign_ceiling_stays_ok` asserts against
   `EMPTY_SHELL_BENIGN_CEILING` = 15.0% — the worst *confirmed-benign* empty-shell ratio observed
   across the 48-tree corpus (`confident-mcnulty-ad4e52`: 50 of 334 empty, **zero** partials, every
   empty an optional platform dep npm skipped) — and asserts the floor/ceiling margin equals the 3.3×
   that five documents state in prose. A test that only re-checked `0.50 >= 0.50` would pass just as
   happily after an edit slid the floor into the benign band while the docs kept claiming 3.3×.

   **`test_benign_ceiling_is_not_sourced_from_a_known_bad_tree` guards a defect that was real.** The
   first draft set that ceiling to 0.213 — which was the *known-bad* reference tree's
   (empty + partial) / total. A known-good reference taken from a known-bad measurement is exactly the
   contamination [ADR-115](adr/115-experimental-rigor-protocol.md)'s calibration rule exists to
   prevent, in an ADR citing ADR-115. Caught in review, not at calibration time.

   **`test_ratio_arm_never_repairs` pins the ADR's central asymmetry, not an implementation detail.**
   A 100%-empty tree with zero partials must still only `advise`: the empty-shell ratio has no
   confirmed positive of its own, and the global `## Experimental Rigor` rule makes an uncalibrated
   check a diagnostic rather than a verdict. If a future edit lets that arm run `npm ci`, this is the
   test that says so.

   **`test_scan_counts_staging_instead_of_partials` guards a false positive observed live, not
   theorised.** Mid-calibration a re-scan returned different numbers because a concurrent `npm install`
   was extracting into one of the corpus worktrees: npm's `.<pkg>-XXXXXXXX` staging directories have
   exactly the PARTIAL shape, so without the suppression the gate would run `npm ci` over somebody's
   running install. `test_staging_names_are_recognized` pins the benign dot-entries
   (`.bin`, `.cache`, `.vite-temp`, `.package-lock.json`) that must *not* be read as staging, and
   `test_unknown_staging_shape_fails_toward_suppression` pins the direction: matching npm's staging
   *shape* (the original `-[A-Za-z0-9_-]{8}$`, generalised from three samples on one npm version) would
   have made any npm naming change point the **destructive** arm at live installs, so the check is an
   allowlist and an unrecognised dot-entry defers.

   **`test_scan_ignores_a_stray_dot_file` and `test_staging_outranks_every_other_signal` pin the two
   review fixes around that suppression.** `is_staging_name` is a pure *name* test, so without an
   `is_dir()` guard a stray `.DS_Store` **file** counted as staging — deferring the audit, and since the
   defer path deliberately skips its sentinel, re-running the full scan on every prompt forever while a
   genuine partial in the same tree went unrepaired (reproduced live before the fix). The precedence
   itself (`staging` > `partial` > empty-tree > ratio) now lives in the pure `truncation_verdict()`
   rather than as a caller short-circuit, which is what makes the most consequential branch testable.

   **`test_install_lock_*` pin the mutual exclusion that keeps a repair from racing an install.**
   `npm ci` removes `node_modules` before rebuilding, so a repair opens a window where the tree reads as
   *absent* — and `main()`'s absent-tree branch would start a second concurrent `npm ci` in the same
   directory, which is one of the root causes ADR-142 lists for the truncation it repairs. The stale-lock
   case matters just as much: a hook killed mid-install cannot release its own lock, so a lock that were
   honoured forever would disable installs in that worktree permanently.

   **`test_sentinel_key_without_session_id_is_date_bounded`** pins the middle of three bad options: a
   shared constant collides across sessions and (against the 30-day sweep) turns "once per session" into
   "once per month"; a unique fallback re-scans every prompt; the date bounds the blind window to a day.

   **`test_scan_unreadable_tree_returns_none` pins a distinction that is easy to collapse.** An
   unreadable tree must return `None`, not `(0, 0, [], 0)` — the latter would reach the `checked == 0`
   arm and advise, turning a permissions error into a truncation report.

   **Junctions are covered for real, because they are the load-bearing exclusion.**
   `test_scan_skips_workspace_junctions` builds an actual junction with `mklink /J` (which succeeds
   unelevated) and asserts `os.path.islink()` is `False` on it while `os.path.isjunction()` is `True` —
   the exact asymmetry that makes `_ISJUNCTION` necessary and that a symlink-only fixture cannot
   demonstrate. It raises a counted skip on non-Windows.

   **Skips are counted, not disguised as passes.** `test_scan_skips_workspace_links` raises a `_Skip`
   where the platform refuses symlink creation (Windows without Developer Mode or elevation), and the
   runner reports it in the `Tests: N passed, N skipped, N failed` line. It previously returned a
   *passing* note, which made a degraded run indistinguishable from a full one — the thing the repo's
   own Test Integrity Policy Rule 2 exists to prevent.

   **A per-case skip prints `skipped: <name>`, never `SKIP: <name>`** ([dev-env#1138](https://github.com/brownm09/dev-env/issues/1138), fixed by PR #1219).
   `run-hook-tests.py` (item 64) reads a leading `SKIP:` line in an exit-0 run as "the whole file
   self-skipped", so the colon form made the suite report all 25 passing cases as one skipped file.
   The skip is still counted in the file's own `Tests: N passed, N skipped, N failed` line, which is
   where its visibility lives, and the runner now surfaces it too: a passing file is tagged
   `[K case(s) skipped]` and totalled on a `Case skips:` line (item 64). Same no-colon convention as
   `test_scratch_rm_allow.py` (item 101). Item 64's lint keeps it that way for every Python test.

   **Deliberate scope gap.** `_audit_existing_tree()` is not unit-tested: it shells out to `npm ci` and
   `git check-ignore` and writes sentinels under the real `~/.claude/scratch`, all of which this suite's
   convention keeps out. Its decision logic lives in the pure helpers above, and the two pieces of state
   it manages (the install lock, the sentinel key) are directly tested via injectable paths. Its
   end-to-end behaviour was verified before merge against the live corpus: 49 trees, 44 `ok` / 5
   `repair` / 0 `advise`, with the benign ceiling independently re-derived at 0.150. Note the corpus is
   live, not a fixture — `reverent-kowalevski-79b384`, the known-bad reference named in ADR-142, was
   reinstalled during this PR's own review and now scans clean. Named trees are dated observations; the
   reproducible artifacts are the fixtures in this file.

   **`test_scan_dir_relocates_to_fake_home` pins path portability** ([dev-env#1113](https://github.com/brownm09/dev-env/issues/1113)). It reloads the script with
   `Path.home()` patched to a fake home, records the reclaim call instead of running it, and asserts
   that `--scan-dir` is `<fake home>/Git`, that `TARGET_DRIVE` is the fake home's anchor, and that `DEV_ENV_SCAN_DIR` wins when set.

   **Background install (dev-env#1072, ADR-016 2026-12-09 amendment).** The wiring test asserts
   that the install entry is `async` on `SessionStart` and `UserPromptSubmit` and that the `worktree-npm-notice.py`
   entry is synchronous on both. Other tests pin that the install bound stays inside the lock's
   stale window, that the stale-lock sweep keeps a live lock, that the notice fires while
   `node_modules` is absent or an install is running and goes quiet once installed, and that several
   messages print as one JSON object. `test_run_bounded_kills_the_whole_tree` (Windows only) times
   out a shell whose child sleeps and asserts the child is gone. Without `taskkill /T` it goes red,
   which was checked before merge: `proc.kill()` alone ends only `cmd.exe`. The lock tests start
   four processes racing for one worktree's lock and assert exactly one wins; assert that a release
   leaves another process's lock, that the install shell's holder line keeps a lock live after the
   hook dies, and that a dead holder, a reused PID or an old empty lock doesn't hold. Others pin the
   recorded outcome (a failure is reported once and held back an hour; a no-dependency package goes
   quiet), `--wait` returning when the lock is released, the notice hook's output under each event's
   own name (run as a subprocess), a malformed payload exiting 0 with no traceback, Tier 2 skipping
   `npm cache clean` during another install, and `reclaim-worktree-disk.py` skipping a worktree
   mid-install (and naming the cause when the lock can't be read). After the second review: the
   lock key matches across path spellings, the notice warns before a repair, the `--wait` command
   single-quotes a hostile path, a no-dependency hold ends when `package-lock.json` changes,
   reporting a failure keeps its time, `--wait` doesn't call a rebuilt tree broken, and the
   hold bound counts the reclaim ladder, npm and the kill.

   ```bash
   py -3 claude/scripts/tests/test_worktree_npm_install.py
   ```

10. **post-pr-merge-reclaim test** — required when changing `claude/scripts/post-pr-merge-reclaim.py`.
    Exercises the pure `is_successful_merge()` predicate offline: a `gh pr merge` whose output carries
    gh's success marker triggers reclamation, regardless of exit code; a non-merge command, a genuinely
    failed merge, an exit-0 non-merge invocation like `gh pr merge --help` (dev-env#485), or `gh pr merge`
    text mentioned only inside a heredoc body, a quoted argument, or a `$()` subshell (dev-env#529, the
    command-shape check is `scan_top_level`-anchored, not a raw substring test —
    [ADR-050 Amendment 9](adr/050-shared-hookio-sibling-hook-fixes.md)) does not. Also (PR5 of
    dev-env#717, [dev-env#736](https://github.com/brownm09/dev-env/issues/736)) pins the `RECLAIM_MSG`
    constant (content + `.isascii()`): the post-merge status now emits via
    `_hookout.emit_advisory(audience="user")` (a systemMessage toast) rather than a raw exit-0 stderr
    print (invisible on PostToolUse); the channel itself is enforced by the output-contract gate
    (item 61). Also pins that `is_successful_merge` now recognizes the two-step REST merge fallback
    (`gh api -X PUT repos/{owner}/{repo}/pulls/{N}/merge` + `"merged":true`) as a trigger, and that the
    same call without that marker does not
    ([dev-env#986](https://github.com/brownm09/dev-env/issues/986)). The detached reclaim spawn is not
    run (it shells out); only its arguments are recorded, below.

    **`test_scan_dir_relocates_to_fake_home` pins path portability** ([dev-env#1113](https://github.com/brownm09/dev-env/issues/1113)). It reloads the script with
    `Path.home()` patched to a fake home, records the reclaim call instead of running it, and asserts
    that `--scan-dir` is `<fake home>/Git` and that `DEV_ENV_SCAN_DIR` wins when set.

    ```bash
    py -3 claude/scripts/tests/test_post_pr_merge_reclaim.py
    ```

11. **memory-write-advisory test** — required when changing `claude/scripts/memory-write-advisory.py`.
    Exercises the pure `should_advise_memory_write()` predicate offline (no stdin, no Claude session):
    pins that a durable memory write with no immortalization link advises, while a write that already
    cites an issue/ADR/`CLAUDE.md`, the `MEMORY.md` index, a non-`memory/` path, a non-`.md` file, or the
    `Edit` tool stays silent ([ADR-048](adr/048-memory-immortalization-issue-pairing.md)). The stdin
    plumbing and exit-2 emission are not covered (pure-helper convention).

    ```bash
    py -3 claude/scripts/tests/test_memory_write_advisory.py
    ```

12. **post-tool-use test** — required when changing `claude/scripts/post-tool-use.py`. Exercises the pure
    `read_command_output()`, `created_item_url()`, `canonical_root_from_worktree()`, and
    `_canonical_root_from_common_dir()` helpers offline: pins that the real `stdout`-shaped Bash payload yields
    a non-empty output (the pre-fix `output` read was `""` — the [#377](https://github.com/brownm09/dev-env/issues/377)
    silent no-op), that the legacy `output` field still works, that the de-silenced no-URL path distinguishes a
    different-repo miss from a genuine empty ([ADR-049](adr/049-hook-payload-output-field.md)), that a
    Claude-managed worktree cwd whose `hook-config.json` is absent (a project that gitignores it, dev-env's own
    convention — not every project's, e.g. lifting-logbook tracks it) resolves the canonical checkout's
    config — verified end-to-end via a hermetic temp dir — and that the sibling-worktree `git --git-common-dir`
    output resolves to the canonical root ([ADR-052](adr/052-worktree-config-canonical-fallback.md)). Also
    exercises `is_issue_create_command()` / `is_pr_create_command()` (built on the shared
    `_hookio.scan_top_level`, [ADR-050 Amendment 5](adr/050-shared-hookio-sibling-hook-fixes.md)): the four
    dev-env#499 false-positive reproductions (heredoc-embedded commit body, quoted commit message, grep pattern
    argument, `--text` field value) for both PR- and issue-create, plus subshell/quote/cd-prefix/chained cases;
    and a `subprocess`-driven end-to-end pair (`_run_hook`, mirroring `test_worktree_path_check.py`'s pattern)
    pinning that the pre-existing `exit_code != 0` gate still short-circuits immediately after the detection
    swap, without either branch invoking a live `gh` call. Also exercises `is_issue_create_help_only()` /
    `is_pr_create_help_only()` (thin wrappers over the shared `_hookio.is_help_only()`,
    [ADR-050 Amendment 15](adr/050-shared-hookio-sibling-hook-fixes.md); dev-env#636 — the identical
    `--help` false-positive `is_merge_help_only` closes for `gh pr merge`, reproduced here for
    `gh issue create` / `gh pr create`): bare `--help`/`-h`, a real create, no invocation at all, and —
    via three `main()` end-to-end subprocess cases — that `gh issue create --help` and `gh pr create
    --help` each exit 0 silently, and that a help-only issue-create chained with a REAL pr-create still
    reaches the exit-2 "no GitHub URL found" path **and names the PR specifically** (`"PR create ran"`, not
    `"Issue create ran"`) — proving `main()` downgrades each create-flag independently rather than bailing
    out wholesale. Also exercises the dev-env#527 / [ADR-076](adr/076-live-fetch-project-hook-single-select-options.md)
    live-fetch of `single_select` field options: the pure `_parse_live_options()` response parser (valid, empty-options,
    null-node, and malformed-JSON shapes), the pure `_resolve_required_fields()` legacy-config normalization shared
    between rendering and live-fetch target discovery, `fetch_live_required_field_options()`'s field-selection logic
    (single_select-with-field_id only) via an injected fake `fetch_fn`, and `format_reminder()`'s three rendering
    branches — live data used and labeled, a failed fetch falling back to cached data labeled as possibly stale, and
    the no-`live_options`-passed case matching pre-#527 output exactly. The live `gh project item-add` call, the
    `subprocess.run` in `canonical_root_via_git()`, and the live `gh api graphql` call in `fetch_live_field_options()`
    are not covered (the repo avoids subprocess mocks) — the last was instead verified once by hand against dev-env's
    own live Impact field during development of the #527 fix. Also (dev-env#838) exercises
    `extract_repo_flag`'s migration onto the shared `_repo_target` resolver: its `--repo`
    extraction now delegates to `issue_create_args`/`create_args` + the (widened)
    `repo_from_flag` instead of a private `_REPO_FLAG_RE` over `split_top_level` segments — new
    sabotage-verified cases pin that a `--repo` on a backslash-continued `gh pr create` /
    `gh issue create` line resolves (missed by the old segment loop) and that a decoy
    `--repo`/URL buried in a quoted `--title`/`--body` value does not hijack the real trailing
    flag (captured by the old unmasked regex); the pre-existing dev-env#544 URL/host-prefix
    cases now pass unchanged through the widened shared `repo_from_flag`. See
    [ADR-111 Amendment 1](adr/111-shared-repo-target-resolution.md). Also (dev-env#669,
    [ADR-052 Amendment 2](adr/052-worktree-config-canonical-fallback.md)) pins the loud
    no-config path: `expected_opt_in_config()` returns the tracked source only for an item in its
    `repo`, and returns None for another repo or for a source that is missing or lacks the project
    fields. The real `claude/hook-config.shared.json` is asserted to name project #3 with Impact and
    Why. A `main()` end-to-end pair runs a config-less temp cwd: a dev-env issue URL exits 2 with
    ASCII stderr carrying the seed command and the exact `gh project item-add`, and `origin/main`
    exited 0 silently on that same payload. Another repo's URL stays exit 0 and silent.
    dev-env#1243 adds a failed `gh pr create` in a chain, using the real incident's output and a
    payload with no `exitCode` key. Run through `main()` with `add_to_project` swapped for a recorder,
    nothing reaches the board, the comment URL isn't reported, and no message claims a PR was created.
    A successful create adds the created PR even with comment URLs on either side of it, gh's "already
    exists" error adds nothing, and `gh issue create` won't accept a bare PR URL.

    ```bash
    py -3 claude/scripts/tests/test_post_tool_use.py
    ```

13. **_hookio shared-read test** — required when changing `claude/scripts/_hookio.py` or `claude/scripts/_hookinput.py`. Exercises the pure
    `read_command_output()` and merge-marker helpers (`output_has_merge_marker` / `merge_pr_number_from_output`) offline (no network, no gh): pins that the real `stdout`/`stderr`-shaped
    Bash payload yields the command output (the pre-#380 `output` read was always `""`), that stdout and
    stderr are joined, that the legacy `output` field is still honored as a fallback, and that a missing /
    empty / `None` / non-dict `tool_response` yields `""` without raising. (The
    `should_confirm_via_gh(exit_code, output)` predicate it used to cover was removed in dev-env#1251, since
    the payload never carries an exit code.) Also exercises `effective_merge_dir()`
    (cd-chain / cwd resolution, [ADR-067](adr/067-scope-merge-keyed-hooks-to-target-repo.md)) and
    `scan_top_level()` — the stack-based top-level-statement parser shared with `pr-merge-reminder.py` and
    `post-tool-use.py` ([ADR-050 Amendment 5](adr/050-shared-hookio-sibling-hook-fixes.md)): anchored-match
    semantics, non-splitting inside single/double quotes, `$()` subshells, and heredoc bodies, and correct
    splitting on `&&`, `;`, `||`, and newline. Also exercises `is_merge_help_only()` ([ADR-050 Amendment 13](adr/050-shared-hookio-sibling-hook-fixes.md);
    dev-env#557 — a `gh pr merge --help` invocation must never be mistaken for a real merge attempt): bare
    `--help`/`-h`, a real merge, no merge invocation at all, chained help-then-real and two-chained-help
    cases, heredoc/quoted-argument mentions that must not affect a real invocation elsewhere, and
    case-insensitivity. Also exercises `is_help_only(command, invocation_re)` — the generalized core
    `is_merge_help_only` now wraps ([ADR-050 Amendment 15](adr/050-shared-hookio-sibling-hook-fixes.md);
    dev-env#636) — directly, with a non-merge `invocation_re`, proving the extraction is genuinely generic
    rather than merge-specific (the real second/third caller, `post-tool-use.py`'s
    `is_issue_create_help_only()` / `is_pr_create_help_only()`, is covered in item 12 above). `_hookio` is
    imported by all five PostToolUse Bash hooks plus `pr-merge-reminder.py`
    ([ADR-050](adr/050-shared-hookio-sibling-hook-fixes.md)). `confirm_merge_via_gh()`
    itself is not covered here (it shells out to `gh pr view`); its rate-limit fallback to REST is
    covered offline by `claude/scripts/tests/test_confirm_merge_rate_limit.py` (dev-env#999,
    ADR-050 Amendment 33). Also exercises `is_absolute_path()`
    ([ADR-050 Amendment 22](adr/050-shared-hookio-sibling-hook-fixes.md); dev-env#732 — the
    Python 3.13 `ntpath.isabs` regression, where a driveless-rooted path like `/Git/dev-env` now
    reads as non-absolute): forward-slash / backslash / UNC rooted, drive-absolute, and
    relative/empty inputs, plus a **3.13 simulation** that patches `os.path.isabs` to return `False`
    (as 3.13 does for a driveless-rooted path) and asserts the leading-separator short-circuit still
    classifies the target absolute — the only way to pin the 3.13 fix on this 3.12 runtime, where the
    `startswith` and `isabs` branches are otherwise indistinguishable for `/x`. The `effective_merge_dir`
    relative-path assertion is made version-agnostic via `is_absolute_path` in the same change, and
    `_effective_push_dir` / `_blockable_redirect_root` (items 28 / 33) reuse the shared helper. Also
    (dev-env#831) exercises the new `strip_line_continuations(command)` helper — the shell
    backslash-newline line-join hoisted here so the four `gh pr merge` boundary-finders share one
    strip: pins that a backslash+LF continuation is joined, a bare newline and a backslash+CRLF are
    both left intact (the LF-only rule — bash does not treat backslash+CRLF as a continuation), a
    lone backslash is untouched, multiple continuations all join, and a realistic multi-line
    `gh pr merge` collapses to one logical line with `--repo` preserved. Also (dev-env#986,
    ADR-050 Amendment 23) exercises `is_rest_merge_command(command)` / `output_has_rest_merge_marker(output)`
    — the two-step REST merge fallback (`gh api -X PUT repos/{owner}/{repo}/pulls/{N}/merge` +
    `"merged":true`) recognition shared by all five PostToolUse merge-consequence hooks: a top-level
    `gh api` statement carrying a same-segment PUT/`-X PUT`/`--method PUT` flag, paired with a
    whole-command search for the `.../pulls/<N>/merge` path (deliberately **not** segment-scoped,
    unlike the verb+method check — see the module's own comment for why: `gh api`'s documented
    `{owner}`/`{repo}` URL templating, https://cli.github.com/manual/gh_api, and a backslash-line-
    continued invocation both fragment a genuine top-level segment via `split_top_level`'s own
    unconditional `{`/newline statement-splitting, so an earlier same-segment-only design produced a
    false negative on both — the documented, expected form of this exact command). Pins: the quoted
    and unquoted `{owner}`/`{repo}` placeholder forms both detect; a line-continued invocation
    detects; a read-only `gh api repos/.../pulls/N/merge` with no PUT flag (gh's default verb is GET,
    and this is GitHub's own documented "Check if a pull request has been merged" endpoint sharing
    the identical path) does **not** false-positive; `-X PUT`/`--method PUT`/`--method=PUT`/`-XPUT`/
    `gh.exe` are all recognized; a PUT flag in an unrelated chained statement does not leak in; and
    the REST path/heredoc/quoted-string decoy cases mirror this module's existing `scan_top_level`
    decoy convention.

    **Import cost.** `subprocess` and `_winsubp` are imported lazily inside `confirm_merge_via_gh`,
    the only function here that spawns a process, so a hook importing `_hookio` for a pure read helper
    doesn't pay ~20-30 ms per call (PR #1135 review finding 5; the scratch-rm-allow hook runs on every
    Bash call). A probe in a fresh interpreter pins that `import _hookio` loads neither module. No
    caller depends on `_hookio` for the `_winsubp` patch: every script that calls subprocess imports
    `_winsubp` itself, which item 109 (`test_hook_static_scans.py`) enforces.

    **Shared merge predicate and stdin loader (dev-env#1168, ADR-050 Amendment 29).** Every merge
    hook now imports `is_pr_merge_command` and every hook with the standard stdin block imports
    `load_hook_input` (from `_hookinput.py`, re-exported here), so these tests guard all of them.
    `load_hook_input` returns None for an empty, non-JSON or non-object payload and for a
    `tool_name` outside `tools=`. `is_pr_merge_command` matches a top-level `gh`/`gh.exe pr merge`
    in any case, after any `NAME=value` prefix (quoted values included), and rejects quoted,
    heredoc and `$()` mentions. Two tests pin agreement: `is_merge_help_only` and
    `is_pr_merge_command` classify every spelling the same way, and the argument parsers built on
    `GH_PR_MERGE` (`merge_args`, `effective_merge_dir`) find the merge in every spelling the
    predicate admits. Also pins (dev-env#1465, #1467, #1468) `resolve_merge_dir` against real
    directories: Git Bash `/c/Users`, `~`, quoted, relative and chained `cd`s are followed; a `cd`
    inside quotes or a heredoc and `echo abcd` are not a `cd`; and an unfollowable one is
    `UNRESOLVED_DIR` while `effective_merge_dir` returns None (so the post-merge hooks skip). A
    `cd` inside `( ... )` lasts until the subshell closes, a redirect after the `)` included, and a
    `cd` that may not run is unresolved: after `||` (also `|| {` and `|| \` with a new line), in an
    `if`/`while`/`for`/`case` block, or after `&&` in a chain that ends before the merge. That
    `is_pr_merge_command` matches a merge inside
    `( ... )` or an `if`/`while` block but not `iffy gh pr merge`, and that a quoted value mentioning
    `-h` doesn't make a merge help-only. That `is_rest_merge_command(..., any_number=True)` matches a
    `$N`, `${N}`, nested `$(...)` or split-quoted PR number while the default stays literal-only, and
    that `rest_merge_endpoints` reads only the PUT invocation's own endpoint, so a merge path in a
    field value or a later statement doesn't count, while a query string, an attached redirect and
    a Bash or PowerShell line continuation (LF or CRLF) still parse, and a merge path outside
    quotes that no endpoint parse finds still counts as a merge. Also pins (dev-env#1474) that a
    background `&` ends a statement in `split_top_level`, while a redirection's (`2>&1`, `&>x`,
    `>&2`, `<&3`, `|&`), an escaped `\&`, and one inside quotes or `$()` don't; so
    `sleep 1 & gh pr merge 5` is a merge for every gate, `resolve_merge_dir` follows the `cd` in
    `sleep 1 & cd X; gh pr merge 5`, ignores a backgrounded one (`cd X & ...`), and leaves a `cd`
    earlier in a backgrounded chain unresolved (`cd X && sleep 1 & ...`, and
    `cd X && { sleep 1 & } && ...`, whose `&` backgrounds only `sleep 1`), while
    `cd X && (sleep 1 &) && gh pr merge 5` stays X; and a GET before a `&` doesn't borrow the next statement's `-X PUT`
    in `rest_merge_endpoints`. The gates' own parsers are pinned in items 38 and 52, and the stop-tile gate's
    first-word match in item 48. `created_item_url` (dev-env#1243) counts only a line holding nothing
    but an item URL: not a URL in prose, a `#issuecomment-` URL, or a sub-page. It also pins the *kind*
    and *repo* filters, last-match-wins, and skipping gh's "already exists" error.

    ```bash
    py -3 claude/scripts/tests/test_hookio.py
    ```

14. **post-pr-merge-project test** — required when changing `claude/scripts/post-pr-merge-project.py`.
    Exercises the pure `extract_pr_number_from_command()`, `extract_pr_number()`, `merge_succeeded()`, and
    `extract_repo_from_command()` helpers offline: pins command-based extraction (`gh pr merge 380` / a
    `/pull/380` URL / bare form → `None`), output-marker extraction (`Squashed and merged pull request #N`,
    the cross-repo `owner/repo#N` variant, and the legacy `/pull/N` URL), the `--auto`-safe merge gate (a
    queued `--auto` or a failed merge yields no completed-merge number and `merge_succeeded` is `False`),
    and the dev-env#559 repo resolution (a PR URL's owner/repo parsed from the merge command, scoped to
    the same merge-args region as the PR-number extraction so a chained sibling command can't hijack it;
    a bare number or bare form both yield `None`, falling back to cwd's config; an explicit `--repo` flag
    is checked first and wins over a URL mentioned in a `--subject`/`--body` value — review finding on
    PR #572 — mirroring `_effective_merge_repo`'s flag-first precedence in `pr-merge-reminder.py`), and
    also recognizes gh's `-R` shorthand for `--repo` (dev-env#616 — the shorthand previously fell through
    to `None` and silently resolved against cwd's own config instead of the command's actual target repo).
    `extract_pr_number_from_command`'s own positional-number match runs against a
    `mask_quoted_spans`-masked copy of `args` (dev-env#650, ADR-050 Amendment 19), so a `--subject`/`--body`
    value containing a bare decoy number ("resolves 42 items") can't be mistaken for the real merged PR
    number when the command names no real positional number; its `_PR_URL_RE` fallback runs against a
    `mask_prose_flag_values`-masked copy of `args` instead (dev-env#664, ADR-050 Amendment 21), so a
    `--subject`/`--body` value containing a URL-shaped decoy can't false-match either — mirroring
    `extract_repo_from_command`'s own `_PR_URL_REPO_RE` fix immediately below (dev-env#634, Amendment 17).
    `main()` skips the whole operation when the parsed repo doesn't match cwd's config — cwd's
    project-board fields don't apply to a different repo regardless of which PR's body gets fetched —
    but that gate itself is not separately unit-tested, consistent with this file's pure-helper-only
    convention. Also exercises the new `_merge_args()` helper's quote-aware args-region BOUNDARY
    (dev-env#660, ADR-050 Amendment 20 — distinct from, and layered underneath, Amendments 15/17's
    already-existing quote-aware SEARCH within that region): a `--repo` flag or positional PR number
    placed after a `--subject`/`--body` value containing a bare `&`/`|` or a doubled `&&` (confirmed
    live before the fix: an ordinary subject like `"R&D tracking"` already silently dropped a later
    `--repo`, no deliberately-crafted string needed) is no longer truncated away, while a genuine
    top-level `&&` chaining a real sibling command still correctly bounds the region. Also (dev-env#1246)
    pins `_match_project_item`, the board filter on the cache-miss lookup: it matches on board number and
    owner together, case-insensitively on the owner, finds the item past a null element and a partial error,
    and returns `None` for a null target or an item on no board; and `test_lookup_query_matches_the_shell_copy`
    pins `_ITEM_LOOKUP_QUERY` to `get-project-item.sh`'s copy, since both feed the same shared cache. The live `gh`
    calls (`get_pr_body` / `find_project_item` / `move_to_done` / `confirm_merge_via_gh`) are not covered
    ([ADR-050](adr/050-shared-hookio-sibling-hook-fixes.md),
    [ADR-067](adr/067-scope-merge-keyed-hooks-to-target-repo.md)). Also (dev-env#831) pins that
    both extractors resolve a `--repo` / PR-number sitting on a continued line of a multi-line
    `gh pr merge` — the shared `_repo_target.merge_args` now strips backslash-newline
    line-continuations (via `_hookio.strip_line_continuations`) before bounding the args region. Also
    (dev-env#986) pins `merge_succeeded()`'s (now `merge_succeeded(command, output)`) recognition of the
    two-step REST merge fallback, and the new `resolve_command_repo()` / `resolve_command_pr_number()`
    combinators: a `gh api -X PUT repos/{owner}/{repo}/pulls/{N}/merge` command with `"merged":true` in
    its output resolves both the repo and PR number from the REST path itself, preferring the ordinary
    `gh pr merge`-shaped extraction first and falling back to the output's success marker for the PR
    number only when neither command shape names one. `test_load_config_scoped_to_merge_dir` also
    pins (dev-env#1467) that a `cd` the hook can't follow gives `effective_merge_dir` None, which
    `main()` exits on, so the session repo's board is never moved for another repo's merge.

    ```bash
    py -3 claude/scripts/tests/test_post_pr_merge_project.py
    ```

15. **post-pr-merge-pull test** — required when changing `claude/scripts/post-pr-merge-pull.py`. Exercises
    the pure `is_successful_merge()` predicate offline: a `gh pr merge` whose output carries gh's success
    marker triggers the local-`main` fast-forward regardless of exit code (worktree merges exit non-zero but
    print the marker — issue #275); a non-merge command, a genuinely failed merge, an exit-0 non-merge
    invocation like `gh pr merge --help` (dev-env#485), or `gh pr merge` text mentioned only inside a
    heredoc body, a quoted argument, or a `$()` subshell (dev-env#529 — the command-shape check is
    `scan_top_level`-anchored, not a raw substring test) does not. Also exercises the pure `pull_command()`
    predicate: a canonical checked out on `main` gets `fetch origin main` then `merge --ff-only origin/main`,
    never `pull`, which reads the shared `.git/FETCH_HEAD` (dev-env#1166) (the fetch-into-ref trick
    fails with 'refusing to fetch into branch ... checked out' there — dev-env#488,
    [ADR-058 amendment](adr/058-worktree-squatting-main-detection-correction.md)); a feature branch
    (or squatting worktree) checked out gets the original fetch-into-ref, unchanged. Also exercises the
    pure-string resolution paths of `extract_repo()`'s `--repo`/`-R` flag check (`-R` shorthand added in
    dev-env#616) and its GitHub-URL parse. Also (dev-env#986) pins that `is_successful_merge`
    recognizes the two-step REST merge fallback (`gh api -X PUT repos/{owner}/{repo}/pulls/{N}/merge` +
    `"merged":true`) and that `extract_repo()` resolves the merged repo directly from that same REST
    path — checked before the cd-chain/git-remote fallbacks, since the REST path always names its target
    repo explicitly. Also (PR5 of dev-env#717,
    [dev-env#736](https://github.com/brownm09/dev-env/issues/736)) exercises the pure message builders
    `format_pull_message()` (success / already-up-to-date / git-fail / timeout / exception) and
    `format_park_message()` (parked / checkout-raised / branch-already-exists), plus the `plan_advisory()`
    channel decision — a park message means the model's own cwd branch changed underneath it, so it routes
    to `_hookout.emit_block` (exit-2 stderr, model-visible), while routine pull status alone routes to
    `_hookout.emit_advisory(audience="user")` (a systemMessage toast), and nothing-to-say returns `None`;
    `pull_main`/`park_worktree_off_main` now return their message and `main()` dispatches once. The
    `pull_main` / `park_worktree_off_main` / `list_worktrees` git calls and `extract_repo`'s git-remote
    subprocess fallback are not covered
    ([ADR-050](adr/050-shared-hookio-sibling-hook-fixes.md), incl. Amendment 9 for the command-shape
    anchoring).

    ```bash
    py -3 claude/scripts/tests/test_post_pr_merge_pull.py
    ```

16. **stub-push-archive-reminder test** — required when changing
    `claude/scripts/stub-push-archive-reminder.py`. Exercises the pure `has_push_error()` guard offline: a
    successful push output arms the archive reminder, while an `error:` / `fatal:` line (case-insensitive)
    blocks it. The pre-#380 read of the legacy `output` field was always empty, so this guard was a no-op.
    Also exercises the pure `is_git_push_command()` predicate (dev-env#532): a bare top-level `git push`
    matches, while `git push` text mentioned only inside a heredoc body, a quoted argument, or a `$()`
    subshell does not — the command-shape check is `scan_top_level`-anchored, not a raw substring test,
    mirroring `pr-merge-reminder.py`'s identical `is_git_push_command()`
    ([ADR-050](adr/050-shared-hookio-sibling-hook-fixes.md), incl. Amendment 10 for the command-shape
    anchoring). Also exercises the pure `references_engineering_journal()` predicate (dev-env#539): a
    `cd <path>` or `git -C <path>` naming the engineering-journal repo (either the hyphenated or
    underscored spelling) matches, while the same text mentioned only inside a heredoc body, a quoted
    argument, or a `$()` subshell does not — anchored the same `scan_top_level` way as
    `is_git_push_command()`, but keyed on the `cd`/`-C` directory-argument prefix rather than a CLI verb,
    since the target text is itself an argument *value*, never the start of its own statement
    ([ADR-050](adr/050-shared-hookio-sibling-hook-fixes.md), incl. Amendment 12 for the command-shape
    anchoring). Also exercises the now-pure `most_recent_commit_has_stub(files)` (previously a git call,
    intentionally untested; the git call now lives only in the new `head_commit_files()` wrapper),
    `manifest_path_for_stub()`'s stub-to-manifest path derivation, and `head_commit_has_unresolved_pr(repo,
    files)` (dev-env#651, [ADR-091](adr/091-journal-stop-check-archive-reminder-blocking.md) Amendment 1)
    against tmp-dir manifest fixtures: a `prs_opened` PR absent from `prs_closed` blocks the reminder; the
    dev-env PR #633 shape (an unresolved PR recorded by an earlier commit, not the triggering commit's own
    diff) is pinned directly; a still-live stub with no manifest yet, an unreadable manifest, or an
    unparseable line all conservatively block; and a `.stub.md` path this commit deleted (no longer on disk)
    is skipped rather than treated as missing. Reuses `_journal_schema.parse_manifest_text` / the new
    `has_unresolved_open_pr()` (item 41) rather than re-parsing manifests locally. A behavioral layer
    (dev-env#980, [ADR-091](adr/091-journal-stop-check-archive-reminder-blocking.md) Amendment 2) drives
    the real hook end-to-end via subprocess against a minimal, git-committed engineering-journal fixture
    built by `_init_journal_fixture()` (an empty root commit, then a real commit adding one stub + its
    already-resolved paired manifest — two commits because `head_commit_files()`'s `git diff-tree HEAD`
    returns nothing for a repo's very first, parentless commit regardless of what it touched, which would
    otherwise make the test pass for a reason unrelated to what it claims to cover): a positive control
    (`test_session_id_present_writes_sentinel_positive_control`) confirms a valid `session_id` against the
    fixture writes `stub-pushed-<session_id>.flag`, proving the fixture genuinely reaches the write step;
    the paired negative test then runs the SAME fixture with no `session_id` in the payload at all and
    asserts no sentinel is written anywhere in scratch — isolating `session_id` as the one varying input
    (an earlier version of this test used no git fixture and passed even with the guard deleted, since a
    nonexistent `JOURNAL_REPO` already produced the same "exit 0, no sentinel" outcome on its own; a
    /review finding on the PR that introduced it).

    ```bash
    py -3 claude/scripts/tests/test_stub_push_archive_reminder.py
    ```

17. **worktree-liveness guard test** — required when changing `claude/scripts/_worktree_liveness.py` or the
    prune/reclaim scripts' use of it. Exercises the pure `encode_project_slug()` / `is_recent()` and the
    filesystem `transcript_dir_for()` / `newest_jsonl_mtime()` / `worktree_session_is_live()` helpers
    offline (tmp projects root + `os.utime`, no live session): pins the slug encoding (`:` `\` `/` `.` all
    become `-`), the recency boundary (incl. unknown and future mtimes), exact-slug and basename-suffix
    transcript-dir resolution, recursive newest-`.jsonl` mtime (incl. `subagents/`), the live/stale/no-session
    verdicts that stop prune/reclaim from severing an active session, and the prune=24h / reclaim=6h default
    windows ([ADR-051](adr/051-worktree-liveness-guard.md)). Also pins `git_activity_skip_reason()` against
    real throwaway worktrees: work in the worktree reads as active, while `git gc` and a fetch in the primary
    don't, and unreadable git state keeps the worktree ([ADR-051 Amendment 1](adr/051-worktree-liveness-guard.md#amendment-1-2026-11-07-a-worktrees-own-git-state),
    dev-env#1330). The git-driven prune/reclaim loops are exercised by `--dry-run` in the PR, not here.

    ```bash
    py -3 claude/scripts/tests/test_worktree_liveness.py
    ```

18. **posttooluse-inert-advisory test** — required when changing
    `claude/scripts/posttooluse-inert-advisory.py`. Since dev-env#1331 (ADR-055's 2026-11-07 amendment)
    it also pins the narrowed decision: a `gh pr merge` refused by an API rate limit is no merge; a create
    inside a call marked `is_error` fires even when `bash_state` was written later, labelled as a failed
    call; a silent successful create with `bash_state` written after the call started stays silent; a file
    older than the call, no file, or no call timestamp fires as before; and an end-to-end run plants the
    file under the isolated HOME to show `main()` reads it. Exercises the pure transcript-scanning helpers offline
    (synthetic records; no stdin, network, gh, or disk): pins that an `attachment` record with
    `hookEvent == "PostToolUse"` (both the exit-0 `hook_success` and exit-2 `hook_blocking_error` shapes)
    proves PostToolUse fired, that `iter_bash_calls` pairs each Bash command with its result by `tool_use_id`
    (so parallel calls don't cross), that `detect_board_actions` triggers only on dev-env (project #3)
    creates/merges and ignores other-repo URLs, URL-less creates, hard-merge-failures, and bare merges from a
    non-dev-env cwd, that `_devenv_merge_pr`'s `--repo`/`-R` flag check resolves both forms identically
    (`-R` shorthand added in dev-env#616), that its bare positional-number match ignores a decoy number
    inside a `--subject`/`--body` value while a real number still resolves alongside one (dev-env#650,
    ADR-050 Amendment 19), that `should_emit` stays silent whenever any PostToolUse
    attachment is present (the healthy session), and that the advisory is ASCII/cp1252-encodable so it
    can't vanish under Claude Code's
    cp1252-piped hook stdout ([ADR-053](adr/053-posttooluse-hooks-inert-in-background-sessions.md),
    [ADR-055](adr/055-reliable-event-inert-posttooluse-advisory.md)). Also exercises `_devenv_merge_pr`'s
    quote-aware args-region BOUNDARY (dev-env#660, ADR-050 Amendment 20): a `--repo` flag or PR number placed
    after a `--subject`/`--body` value containing a bare `&`/doubled `&&` is no longer silently dropped (the
    args region's own end-boundary search, distinct from Amendments 15/17's already-fixed search WITHIN that
    region, previously had no quote-awareness of its own), while a genuine chained `&&` command still
    correctly bounds it. `iter_bash_calls`,
    `load_records`, and `_result_text` are imported from `_hookutil`
    ([ADR-090](adr/090-shared-transcript-readers-hookutil.md)) and reached via module-attribute
    indirection, so this suite pins the advisory-specific behavior unchanged. Since dev-env#740
    ([ADR-103](adr/103-shared-hookout-emitter.md)) the advisory is delivered on **exit-2 stderr** (a
    Stop hook's exit-0 stdout is invisible; ADR-091) rather than the former invisible exit-0 stdout
    `print()`, so a behavioral layer now drives the real hook end-to-end over stdin via subprocess
    (HOME/USERPROFILE isolated to a temp dir so the sentinel + transcript-locate resolve under the tmp
    scratch, mirroring item 50): an inert session blocks (exit 2, advisory on stderr, **empty stdout**);
    a `stop_hook_active` continuation and a healthy session (a PostToolUse attachment present) each exit
    0; and the per-session sentinel suppresses a second fire — proving the advisory fires at most once and
    that `mark_resolved` ran on the blocking Stop, *after* the emission (the dev-env#629 retry-safety
    ordering). The remaining `main()` I/O beyond those end-to-end runs is not separately unit-tested
    (pure-helper convention). Also (dev-env#831) pins that `_devenv_merge_pr` resolves a multi-line
    `gh pr merge` whose `--repo`/PR-number is on a continued line, via the shared
    `_repo_target.merge_args` backslash-newline line-continuation strip. Also exercises the two-step REST
    merge fallback (`gh api -X PUT .../pulls/<N>/merge`, dev-env#986, dev-env#991,
    [ADR-050 Amendment 23](adr/050-shared-hookio-sibling-hook-fixes.md)): `detect_board_actions` counts a
    REST merge only when `is_rest_merge_command` AND `output_has_rest_merge_marker` both hold (a stronger
    positive-confirmation gate than the `gh pr merge` branch's absence-of-hard-failure-text check, since
    `gh api`'s JSON response is ordinary stdout rather than the stderr-only success line the `gh pr merge`
    branch works around), ignores a read-only GET and a REST path naming a non-dev-env repo, and falls
    back to cwd-based dev-env detection for the unquoted `{owner}`/`{repo}` placeholder form (mirroring the
    bare-positional-number `gh pr merge` case); `_devenv_merge_pr`'s own REST branch (gated on
    `args is None`, checked BEFORE the `--auto`/flag/positional-number logic) resolves the same
    repo/PR-number/placeholder shapes directly, and a REST-path-shaped decoy inside an ordinary
    `gh pr merge` command's `--subject` value is confirmed to never reach that branch at all (`merge_args`
    is non-None there, mirroring ADR-050 Amendment 23's decoy-hijack fix for the five sibling hooks).

    ```bash
    py -3 claude/scripts/tests/test_posttooluse_inert_advisory.py
    ```

19. **reconcile-open-prs test** — required when changing `claude/scripts/reconcile-open-prs.py`. Exercises
    the pure helpers and the per-PR shard reconciler offline (tmp dirs + an injected `state_fn`, no `gh`):
    pins `should_remove` (MERGED/CLOSED remove; OPEN/None/unknown keep), `shard_pr_number` /
    `repo_from_url` / `entry_repo_and_pr` parsing, and the [ADR-056](adr/056-per-session-sharding-journal-companion-files.md)
    structural guarantee that `reconcile_shard_dir` unlinks only the merged shard and leaves the surviving
    shard **byte-identical** (the no-clobber property), removes an emptied `open-prs/` dir, never auto-deletes
    malformed/non-numeric shards, and that the legacy `reconcile_file` still drains `open-prs.jsonl`. Also
    exercises `find_dirty_open_pr_paths` (dev-env#578, [ADR-082 Addendum](adr/082-journal-compose-worktree-isolation.md)):
    the pure `git status --porcelain` line filter that surfaces any currently-uncommitted
    `sessions/*/open-prs*` change (this session's own fresh unlinks, or a prior session's
    never-committed ones) — pins the porcelain `XY <path>` slicing, that shard/legacy-file paths are
    kept while unrelated paths (stub files, script edits) are dropped, backslash-to-forward-slash
    path normalization, rename lines (`old -> new`) resolving to just the destination path (review
    finding on PR #581 — nothing in this hook renames a shard, but a rename from elsewhere no longer
    produces an unaddable combined string), and graceful handling of empty/short input.

    **REST transport** (dev-env#888, [ADR-018 Amendment 1](adr/018-reconcile-open-prs-hook.md)) —
    state is resolved by one `gh api repos/<owner>/<repo>/pulls/<n>` read on the `core` bucket,
    REST-only, replacing ADR-119's GraphQL-then-REST fallback. Two hazards that a naive
    per-function test passes straight through are pinned on the pure `pr_state_from_row`:
    **(a) MERGED is not a REST `state`** — REST returns `state: "closed"` plus a separate
    `merged` boolean (`GET /pulls/{n}`) or, on the `GET /pulls` list shape, only `merged_at`;
    both signals are honoured, and both are covered, because collapsing merged into closed
    would *not* change what gets pruned (`should_remove` accepts both) and so would go
    unnoticed. **(b) `state` is lowercase** — `should_remove` is deliberately case-sensitive,
    so dropping the `.upper()` leaves the hook *inert* rather than fixed, fail-safe in
    direction but total in effect. The case pin runs **raw REST rows all the way to the
    `unlink`** (`test_rest_rows_prune_end_to_end`), because that is the only level at which the
    omission actually fails. `_PR_PROJECTION` gets a structural gate (carries `state` +
    **both** merge signals, contains no `select(`) since gh owns the jq and it cannot be
    executed offline.

    **Hook-wide lookup budget** (dev-env#888) — `WorkBudget` / `budgeted_state_fn` gate the
    start of every lookup so N sequential ones cannot exhaust the 30s `settings.json` timeout
    and get the hook killed before printing the `Open PRs:` line that is its original ADR-018
    job. Covered: pass-through within budget, short-circuit to `None` once spent, and the
    end-to-end consequence that an exhausted budget keeps **every** shard even against an
    all-MERGED oracle. `test_work_budget_cannot_outrun_the_hook_timeout` asserts
    `WORK_BUDGET_SECONDS + max(GH_CALL_TIMEOUT, GIT_CALL_TIMEOUT) + NONLOOKUP_RESERVE_SECONDS
    <= HOOK_TIMEOUT_SECONDS` as an invariant rather than a comment (the `/review` finding on
    dev-env#886, applied here) — the reserve is a *term*, not the leftover, because the hook's
    ungated local work (heartbeat, sentinel sweep, stdin read) otherwise made the assertion
    claim more coverage than it had, and a second assertion pins the reserve above zero so it
    cannot be neutralised back into a leftover.

    **Unresolved count** (`counting_state_fn`, `/review` finding on PR #897) — a spent budget
    makes step 5's keep-on-unresolved apply to *every remaining* PR at once, and those are then
    listed under `Open PRs:` indistinguishably from confirmed-open ones, so a merged PR can read
    as outstanding work. Covered: only `None` lookups are counted (resolved ones pass through
    untouched), and the count equals the number of survivors GitHub never confirmed — with a
    malformed shard, which takes no lookup, explicitly excluded so it cannot inflate the figure.

    All four structural/invariant guards were **mutation-checked** — dropping `.upper()`,
    collapsing MERGED into CLOSED, stripping the merge signals from the projection, and raising
    `WORK_BUDGET_SECONDS` past the hook timeout each turn their named test red.

    The live REST boundary (`check_pr_state`) and the git boundaries
    (`dirty_open_pr_status_lines`, `committed_shard_identity`, `merge_in_progress`,
    `current_branch`) are not covered (the repo avoids subprocess mocks).

    `project_dirs` is no longer *behaviourally* tested here — dev-env#881 hoisted it into
    `_journal_shards.py` and its behaviour is pinned once in item 21. What remains is a one-line
    identity pin (`project_dirs is _journal_shards.project_dirs`) asserting this hook still resolves
    to that shared helper rather than a reintroduced local copy. That is the failure mode worth
    guarding: this file and `reconcile-pending-tiles.py` are the exact pair whose duplicated shard
    logic already drifted once (lexical vs. numeric sort), which is why ADR-057 exists.

    ```bash
    py -3 claude/scripts/tests/test_reconcile_open_prs.py
    ```

20. **post-compact open-PR + pending-tile reader test** — required when changing
    `claude/scripts/post-compact.py`. Exercises the two pure readers offline (tmp dirs, no `git`).

    `read_open_pr_entries()`: pins that per-PR shards `open-prs/<N>.json` and the legacy
    `open-prs.jsonl` are unioned and deduped by PR number (shard wins), that shards sort
    numerically (not lexically), that a malformed shard is skipped without dropping valid ones, and
    that a record with no `pr` is skipped (no None-key collapse, no downstream KeyError)
    ([ADR-056](adr/056-per-session-sharding-journal-companion-files.md)).

    `read_tile_entries()` / `format_pending_tiles()` (dev-env#869,
    [ADR-118](adr/118-tile-persistence-shards.md)) — compaction is the *other* boundary at which tile
    context is lost, and the workflow prompts `/compact` right after a PR is opened, which is exactly
    when follow-up tiles have just been spawned. Pins numeric ordering, `[]` for a missing `tiles/`
    dir, malformed/non-numeric-named shards skipped, and two properties specific to this path:
    **the read is non-destructive** (asserted by reading twice and comparing bytes — pruning belongs
    to the session-start reconciler, the only place that checks live issue state first, so a
    `/compact` must never unlink), and **the `issue` value falls back to the filename** when the
    field is missing or non-numeric, since the filename is the authoritative key and this path only
    reports. `format_pending_tiles` is pinned to state the true total when it caps the list, and to
    keep the payload (`prompt`) out of the message.

    `get_journal_project` (a git call) and the systemMessage emission are not covered.

    ```bash
    py -3 claude/scripts/tests/test_post_compact.py
    ```

21. **journal-shards shared-reader test** — required when changing `claude/scripts/_journal_shards.py`.
    Exercises the pure shard/legacy readers offline (tmp dirs, no network, no `gh`): pins `shard_pr_number`
    parsing, that `iter_pr_shards` returns `(path, entry)` pairs numerically sorted (PR 2 before 10) with
    non-numeric-named, unparseable, non-UTF-8, and non-object shards skipped and a missing/non-dir path
    yielding `[]`, that a pr-less dict shard is still returned (the reader stays content-agnostic — the
    consumer dedups), and that `read_legacy_entries` drains one JSON object per line while skipping
    blank/malformed/non-dict lines and a missing or non-UTF-8 file. Both readers originally caught only
    `(json.JSONDecodeError, OSError)` / `OSError` around their `read_text(encoding="utf-8")` call, letting
    a non-UTF-8 file's `UnicodeDecodeError` (a `ValueError` subclass, not an `OSError`) escape uncaught —
    widened to also catch it (dev-env#804, the same fix shape as item 42's `_bash_state.read_state` and
    item 56's `dev-env-sync.py` precedents from dev-env#801/#800). The two consuming hooks
    (`reconcile-open-prs.py`, `post-compact.py`) import these helpers as one source of truth
    ([ADR-057](adr/057-shared-journal-shard-reader.md)).

    [ADR-118](adr/118-tile-persistence-shards.md) added tile shards
    (`sessions/<project>/tiles/<issue-number>.json`) on the identical numeric-filename layout, so the
    enumeration generalised to `iter_numeric_shards` with `iter_pr_shards` / `iter_tile_shards` as named
    delegations and `shard_pr_number` retained as an alias of a generic `shard_number` (the advisory hook
    imports it by the old name). Added coverage pins: `shard_number` parses any `<N>.json` and agrees with
    `shard_pr_number` on every input (a diverged alias would desync the write-advisory's
    filename-vs-field cross-check from the reader that enumerates it); `iter_tile_shards` returns
    `(path, parsed_entry)` with the spawn payload surviving the round-trip, sorts by *issue* number
    numerically (issue numbers span the same wide range as PR numbers, so ADR-057's lexical-sort bug would
    bite identically), and yields `[]` for a missing `tiles/` dir (the common pre-first-tile case, since
    the reconcile hook calls it unconditionally per project). The load-bearing one is
    `test_all_shard_readers_are_one_implementation`: it asserts all three entry points return *identical*
    results over a directory containing valid, non-numeric, unparseable, and non-dict shards — so it fails
    if anyone later re-specialises an entry point and reintroduces the exact two-divergent-copies drift
    this module was extracted to end. That test also pins **which** shards survive
    (`[e["pr"] for _p, e in base] == [2, 10]`), not merely how many: the three cross-entry-point equality
    assertions compare the readers to *each other*, so a **uniform** regression — all three returning the
    malformed shards, or the right two misordered — would satisfy every one of them. An earlier draft
    asserted `[n for _p, n in base] and len(base) == 2`, whose first conjunct was vacuous (`n` binds the
    entry dict, and non-emptiness is already implied by the length check) and which never checked identity
    at all; caught in this PR's own `/review`.

    dev-env#881 moved `project_dirs` — "every `sessions/<project>/` directory, sorted; `[]` if
    `sessions/` is absent", the walk both reconcile hooks run *before* reading either shard kind —
    into the module, so its behaviour is pinned here: sorted project dirs, a non-directory entry
    under `sessions/` excluded, and a missing `sessions/` yielding `[]` (callers invoke it
    unconditionally). A second case pins that it returns full `Path`s *under* `sessions/`, not bare
    names: both callers join a shard-kind subdirectory onto each result (`<project>/open-prs`,
    `<project>/tiles`), so the `[p.name for p in ...]` assertion alone would pass for a helper that
    returned strings and broke both hooks. It had been copy-pasted a third time (the tile reader
    duplicated `reconcile-open-prs.py`'s copy rather than conflict with an in-flight PR) — the same
    two-divergent-copies shape, in the same pair of files, that ADR-057 exists for.

    ```bash
    py -3 claude/scripts/tests/test_journal_shards.py
    ```

22. **worktree-topology test** — required when changing `claude/scripts/_worktree_topology.py` or the
    squat-detection paths in `prune-merged-worktrees.py` / `post-pr-merge-pull.py` / `dev-env-sync.py` /
    `journal-canonical-guard.py`.
    Exercises the pure topology + decision helpers offline (no git, no network, no disk; paths need not
    exist): pins `parse_worktree_porcelain` (path/branch/detached/`refs/heads/` stripping), `canonical_worktree`
    (first entry), `park_branch_for` (`claude/<basename>`, Windows + POSIX spellings), `main_squatter`
    (a non-canonical worktree on `main`, and `None` when the canonical holds `main` or the ref is free),
    `diagnose_main_topology` (healthy / squat / canonical-off-main-no-squatter), `canonical_sync_action`
    (`warn-squatter` / `return-canonical` / `warn-dirty` / `on-main` — what `dev-env-sync` does), and
    `merge_park_target` (parks a repo's own worktree left on `main`; `None` for the canonical / not-on-main /
    empty / **cross-repo** cwd-not-a-worktree-of-the-merged-repo / Windows-vs-POSIX spelling — what
    `post-pr-merge-pull` does). Also exercises two dev-env#619/dev-env#630 additions: `resolve_current_branch`
    (a non-zero `git symbolic-ref` returncode -> the `"<detached>"` sentinel instead of the silent early exit
    `dev-env-sync.py` used to take; returncode 0 -> stripped stdout) — including a dedicated regression test
    that threads `"<detached>"` through the **full** `diagnose_main_topology` -> `canonical_sync_action`
    pipeline (both a hand-built topology and one parsed from a real detached-canonical worktree list), not
    just the isolated helper, confirming it lands on `return-canonical`/`warn-dirty` and never
    `warn-squatter`/`on-main` — and `is_hijacked_branch` (the dev-env#630 hijack signature: `"<detached>"` or
    a `claude/*`-prefixed branch; `main`/`draft/YYYY-MM-DD`/any other named branch/empty/`None` all read as
    NOT hijacked, the last two without raising — what lets `journal-canonical-guard.py` leave
    engineering-journal's legitimately-many-branched canonical alone except for the actual hijack signature).
    `prune`'s park, and `journal-canonical-guard.py`'s own orchestration (subprocess calls, the TOCTOU
    re-check against a fresh worktree-list read, the actual git mutation), are exercised end-to-end by
    `--dry-run` / a throwaway-repo run in the PR, not here (they shell out to git)
    ([ADR-058](adr/058-worktree-squatting-main-detection-correction.md) incl. 2026-07-09 amendment,
    [ADR-093](adr/093-journal-canonical-hijack-guard.md)). Also pins the dev-env#747/ADR-105
    additions: `DRAFT_BRANCH_RE` (draft/YYYY-MM-DD and the `-recovery` suffix match; malformed dates,
    other suffixes, and other branches don't), `non_canonical_worktrees_matching` (finds every
    non-canonical squatter of a pattern, not just the first; the canonical itself is never flagged
    even when it legitimately holds the pattern), and `pattern_squat_action` (`warn-live` /
    `park-and-remove` / `park-only`, keyed on the caller-supplied `live`/`dirty`/`fully_pushed`
    booleans — see [ADR-105](adr/105-draft-branch-worktree-squat-guard.md)). Also pins the
    dev-env#1104/ADR-146 addition, `find_orphaned_worktree_dirs(disk_dirs, worktrees)` — this
    module's "fifth concern" (a directory `git worktree remove` already deregistered on a failed
    Windows delete, so no check elsewhere in this module can see it): every disk dir registered ->
    `[]`; a mix of registered and unregistered -> only the unregistered one returned; empty
    `disk_dirs` -> `[]`; and a path-normalization case (a redundant `.` segment still resolves to
    the same registered spelling via the shared `_norm()`, so it is never falsely flagged as an
    orphan). The caller's filesystem checks and delete are exercised in item 26 below, not here:
    this function stays pure.

    ```bash
    py -3 claude/scripts/tests/test_worktree_topology.py
    ```

23. **post-merge-tile-checkpoint test** — required when changing
    `claude/scripts/post-merge-tile-checkpoint.py`. Exercises the pure
    `is_successful_merge()` predicate offline (no subprocess, no network, no disk):
    pins that a successful merge (gh's stdout success marker present, regardless of exit
    code) triggers the tile checkpoint reminder, while a non-merge command, a genuinely
    failed merge (no success marker), an exit-0 non-merge invocation like
    `gh pr merge --help` (dev-env#485), or `gh pr merge` text mentioned only inside a
    heredoc body, a quoted argument, or a `$()` subshell (dev-env#529 — the command-shape
    check is `scan_top_level`-anchored, not a raw substring test) does not
    ([ADR-060](adr/060-post-merge-tile-checkpoint-hook.md);
    [ADR-050 Amendment 9](adr/050-shared-hookio-sibling-hook-fixes.md)). Also (dev-env#986) pins that
    the two-step REST merge fallback (`gh api -X PUT repos/{owner}/{repo}/pulls/{N}/merge` +
    `"merged":true`) also triggers the reminder, while the same call without that marker does not.

    **Deliberate scope gap: the reminder's text is not pinned here.** This item covers *when* the
    reminder fires, never *what it says* — so the ADR-137/ADR-140 look-ahead + open-issue-survey
    pointer added to the exit-2 message (dev-env#1044) has no assertion behind it in this file. That
    is the right split: this hook is the freshest-context reinforcement, not the gate. The
    equivalent message content **is** pinned on the enforcing side, by item 48's
    `format_workstream_reminder` assertions (ASCII, both resolution paths, the ranking anchors, and
    chaining-stated-before-surveying) — see [ADR-053](adr/053-posttooluse-hooks-inert-in-background-sessions.md)
    for why the Stop trigger, not this PostToolUse hook, is the real gate.

    ```bash
    py -3 claude/scripts/tests/test_post_merge_tile_checkpoint.py
    ```

24. **pre-merge-message-check test** — required when changing `claude/scripts/pre-merge-message-check.py`.
    Exercises the pure `is_pr_merge_command` predicate (`_hookio`'s shared one, which every merge hook
    imports — dev-env#1168) and the
    `_read_queue()` helper offline (tmp files for queue content; no network, no gh): pins that
    detection fires on a bare / flagged / chained / `cd`-chained `gh pr merge` invocation and stays
    silent on a non-merge command or a `gh pr merge` mentioned only inside a heredoc body
    (dev-env#499), that `_read_queue` returns content verbatim, returns `""` for an empty or
    whitespace-only file, and returns `""` when the queue file is absent (fail-open). The stdin
    plumbing and exit-2 emission are not covered (pure-helper convention). ([ADR-061](adr/061-pre-merge-message-queue.md))

    ```bash
    py -3 claude/scripts/tests/test_pre_merge_message_check.py
    ```

25. **manifest field validator test** — required when changing `claude/scripts/validate-manifest.py`.
    Since dev-env #556 / [ADR-081](adr/081-write-time-journal-shard-validation-hook.md), the
    pure helpers this test exercises (`missing_required_fields()`, `find_entries_missing_fields()`,
    `parse_manifest_text()`) live in `claude/scripts/_journal_schema.py` and are re-imported by
    `validate-manifest.py` — this test still exercises them unchanged, through that re-export. Run
    this test, and item 41's, when changing `_journal_schema.py`. Pins that a fully-valid entry (all
    five required fields) reports no missing fields; that a single absent field is returned in
    canonical schema order; that a non-dict entry (list or scalar) is treated as missing every required
    field; that `find_entries_missing_fields` skips valid entries and preserves input order; and that
    `parse_manifest_text` handles blank-line skipping, ADR-056 single-object shards, legacy multi-line
    manifests, invalid JSON, and JSON non-objects — all returning `(lineno, None)` so callers can
    report parse errors with a file-and-line reference. The `main()` I/O (argv, file reads, exit code)
    is not covered (pure-helper convention). Converts the silent-skip class from #423 (missing field
    found mid-compose, hand-patched) into a visible up-front gate in `/journal-compose` Step 0.7.

    ```bash
    py -3 claude/scripts/tests/test_validate_manifest.py
    ```

26. **prune-merged-worktrees test** — required when changing `claude/scripts/prune-merged-worktrees.py`.
    The `test_scan_*` tests run the real script twice against a throwaway repo with an unmerged detached
    worktree and a broken fetch: a repeat `--scan-dir` lists neither and keeps `RESULT:`, a new worktree is
    the only one listed, a missing or corrupt state file gives the full report, and `--full` and `--dry-run`
    leave the state alone ([dev-env#1307](https://github.com/brownm09/dev-env/issues/1307), [ADR-161](adr/161-maintenance-routines-report-what-changed.md)).
    Exercises `prune_one()` via subprocess mocking (subprocess.run mocking, unlike the other offline
    pure-helper tests): pins that a `subprocess.TimeoutExpired` from a slow `git worktree remove` is caught, the timed-out
    worktree is counted as skipped, and the prune loop continues rather than propagating the exception
    and aborting the scan ([dev-env#350](https://github.com/brownm09/dev-env/issues/350)). Also exercises
    the ADR-075 ephemeral-diff prunability signal offline: `files_are_all_ephemeral()` (matches-all,
    one-mismatch, the empty-patterns opt-in gate, and empty-files all resolve correctly) and
    `load_ephemeral_patterns()` against a real tmp `.claude/hook-config.json` (reads a configured
    list; fails open to `[]` on a missing file, an unreadable file (`OSError`, e.g. a transient
    `PermissionError` — a review finding, since the original code only caught `FileNotFoundError`
    and an uncaught exception here would abort every remaining repo in a `--scan-dir` run), missing
    key, malformed JSON, a non-list value, a non-string element, or an invalid regex — the last
    case also prints a `WARNING:` line, captured via `redirect_stdout`). Also exercises the
    ADR-078 `--include-named` opt-in via `prune_one()`'s `include_named` parameter: a merged,
    clean, non-`claude/*` branch worktree is skipped via the unchanged prefix-guard reason when
    `include_named=False` (the default — regression proof), and pruned via the exact same
    `is_merged()`/`is_dirty()` path `claude/*` branches already use when `include_named=True`
    ([dev-env#545](https://github.com/brownm09/dev-env/issues/545)). Also exercises the dev-env#747/
    ADR-105 draft-branch-squat wiring via the same `subprocess.run` mocking, now against a
    call-recording dispatcher (`_make_dispatch_draft_squat`) so each case asserts not just the
    `(pruned, skipped)` counts — identical for park-and-remove vs. park-only — but whether `git
    worktree remove` was actually invoked (a `/review` finding: the original two tests asserted
    only the counts, so a regression that stopped removing entirely still passed): a non-canonical
    worktree squatting an engineering-journal `draft/YYYY-MM-DD` branch is parked AND removed
    (remove call recorded) when idle, clean, and fully pushed, or parked ONLY (worktree left
    untouched, remove NEVER called) when dirty — mirroring the real `stub-829-165612` (park+remove)
    / `stub-823-120134` (park-only) disposition from the live 2026-07-12 incident. Two more cases
    cover `git worktree remove` failing (non-zero exit) or timing out after a successful park: both
    must still count the item as pruned (the branch was freed independently of the removal) while
    flagging it skipped for manual retry — a deliberate divergence from the generic merged-worktree
    timeout path above, which skips only. The
    merge-detection and worktree-list steps have no mocked coverage here — they are exercised
    end-to-end by `--dry-run` in the PR.

    The command-line tests ([dev-env#1310](https://github.com/brownm09/dev-env/issues/1310)) run the
    real script against a throwaway repo from `tests/_throwaway_repo.py` (local bare origin, no
    network): `--help`, `-h`, an undefined flag and a stray argument leave the worktree, its branch and
    `FETCH_HEAD` alone. A control run proves that same repo really does get pruned, and it checks a
    `--dry-run` named the throwaway repo before its live step, so a regression in `--repo-path` handling
    stops there rather than reaching the real dev-env repo. Abbreviated flags and empty paths are tested
    at parser level only, because a regression that ignored `--repo-pat` or an empty `--repo-path` would
    go live on the real repo.

    Also required when changing `claude/scripts/tests/_throwaway_repo.py` (with items 17 and 30, its
    other users). It builds each default branch's repo once per process and copies it per test,
    rewriting every file that names the template's folder and failing if one still does, so no copy can
    act on the template. Building it fresh cost about 1.8 seconds and 12 git launches each time, and
    the file builds about 30: this cut its run from 138 to about 70 seconds against the runner's
    300-second limit ([dev-env#1415](https://github.com/brownm09/dev-env/issues/1415)).

    Run time under load ([dev-env#1633](https://github.com/brownm09/dev-env/issues/1633)): after
    #1415 the file still timed out at 300 and 900 s on a loaded machine, because its 25 real-repo cases
    launched the script and git one after another. The 21 that patch nothing in-process, listed in
    `_POOLED`, now run four at a time on a thread pool once the templates are built, and report in list
    order. The cases that patch `subprocess.run`, `sys.stdout` or `sys.argv`, including the four that
    call `run_main_failing_on`, run alone before the pool starts. A new real-repo case joins `_POOLED`
    only if it patches nothing.

    Also required when changing `claude/scripts/_default_branch.py`. In `--scan-dir` mode, a `git fetch`
    or `ls-remote` that raises `subprocess.TimeoutExpired`, and any other exception from one repo, must
    still reach the next repo, with the summary naming timed-out, failed and errored repos separately
    ([dev-env#1087](https://github.com/brownm09/dev-env/issues/1087)). Throwaway repos with a non-`main`
    default branch cover `origin/HEAD` unset and set, discovery failure, a squatter on that branch, and a
    worktree on the default branch under a detached primary, which `--include-named` must not remove
    ([dev-env#1088](https://github.com/brownm09/dev-env/issues/1088)). An exception in one worktree
    (injected in-process by `run_main_failing_on()`) leaves the repo's other worktrees pruned and
    counted, names the failing one, exits 1 in both modes, and keeps that worktree's last-run record
    ([dev-env#1344](https://github.com/brownm09/dev-env/issues/1344)). A worktree path holding U+4E2D,
    run with stdout and stderr as strict cp1252 streams, is removed and counted once with exit 0 in
    both modes ([dev-env#1358](https://github.com/brownm09/dev-env/issues/1358)).

    Also exercises the dev-env#1104/ADR-146 orphaned-worktree-directory scan against real
    temporary folders: `list_worktree_subdirs()`; `git_link_state()` (no `.git`; a working
    `gitdir:` link; a relative one; a stale one; an MSYS or WSL spelling on Windows and an
    unreadable `.git`, both counted as working; a `.git` directory); `is_reparse_point()`;
    `changed_since()` (a deep change counts, a junction isn't walked); `remove_tree()` (removes a
    junction, not its target; stops at the deadline; an interrupted delete has already removed
    the `.git` file); and `find_and_remove_orphaned_worktrees()`:
    a safe orphan is deleted, including one holding a real read-only file; a junction, a
    `.keep-worktree` file, a working `.git` link, a live session and a change anywhere in the last
    ten minutes each keep a folder with their own reason; `--dry-run` deletes nothing; an
    undeletable orphan gets the fixed `SKIP_ORPHAN_UNDELETABLE` reason and the next is still
    removed; an unexpected error is one skip; past the deadline a deletable folder is deferred
    with a reported skip while a kept one keeps its own reason. The stale-link rules: in
    lifting-logbook a folder goes once idle 7 days; elsewhere the first run proposes a report date
    (nothing is written into the folder), the wait counts only from a committed date, the reason
    names the same date each run, and the folder goes 7 days after a committed report; a committed
    date is kept through a passing skip, a passing skip with nothing committed starts no date, and
    a date is dropped after a repair or once the folder is gone; a scan that didn't run keeps the
    committed dates; only a finite stored date in range counts;
    `.keep-worktree` keeps it everywhere. `merge_orphan_results()` keeps one entry per folder and
    never lets a passing scan skip hide a failed removal. `scan_orphans()` never raises, and
    `prune_one()` end to end removes an orphan reading `git worktree list` once, records a
    no-remote repo's skips and report dates in last-run state (saved, committed and reloaded as
    a non-baseline state) while its registered worktrees' stored skips stand, an orphan scan error keeps the stored orphan skips and dates while a scan that ran clears a gone one (each with and without a remote), and removes and counts once a folder its own
    part-failed removal just touched. The junction cases print `skipped:` and pass off Windows.
    `/signoff` screenshot worktrees (dev-env#1754), made in a real repo the way Step 2b makes
    them and placed outside `.claude/worktrees/`: a detached one and one on a local branch, both
    pushed to `origin/signoff-assets`, clean and idle, are removed without `--include-named` and
    the branch deleted; one with an unpushed commit, one with an uncommitted file and one
    recently active are each kept with their reason. Replacing the containment check with a
    constant `False` or `True` turns these two cases red.

    ```bash
    py -3 claude/scripts/tests/test_prune_merged_worktrees.py
    ```

27. **_hookutil shared-helper test** — required when changing `claude/scripts/_hookutil.py`.
    Exercises the pure `cleanup_stale_sentinels(prefix)`, `sentinel_path(prefix, session_id)`,
    and `find_transcript(session_id)` helpers offline (injected tmp dirs, no real
    `~/.claude/scratch` or `~/.claude/projects`): pins sentinel-path correctness, that
    `cleanup_stale_sentinels` removes flags older than `MAX_AGE_DAYS` matching the given prefix
    while leaving fresh ones and files with other prefixes intact, that it does not raise when the
    scratch directory is absent, that its default `ext` stays `.flag` (backward compatible with
    every pre-existing caller, which passes only `prefix`) and that an overridden `ext` (e.g. `.txt`)
    sweeps only that suffix (dev-env#768 — the generalization `session-mode-prompt.py`'s `.txt`
    markers needed; see item 70), that an empty `prefix` with `ext=".tmp"` sweeps every `.tmp` under
    the dir while sparing live `.ts` ledgers (dev-env#802 — the heartbeat-orphan sweep
    `hook-liveness-check.py` relies on; see item 67), and that `find_transcript` returns the matching path (or `None`)
    including when the JSONL is nested under a project subdirectory. Also exercises the
    transcript-record readers ([ADR-090](adr/090-shared-transcript-readers-hookutil.md)):
    `_content_items` (list content vs the non-dict-rec / non-dict-message / non-list-content guard
    cases -> `[]`), `_result_text` (string / list-joined / `toolUseResult` stdout+stderr fallback /
    empty -> `''`), `iter_bash_calls` (id-pairing returning `(command, output, cwd)`, out-of-order
    parallel results not crossing, default `cwd=''`, and non-dict/non-Bash/orphan records -> `[]`
    without raising), `iter_bash_call_details` (dev-env#1331: the same pairing plus the result's
    `is_error`, counted only when literally `True`, and the issuing record's timestamp;
    `iter_bash_calls` is its first three fields), `_parse_records` (keeps only JSON objects, dropping blank/malformed/non-object
    lines), and `load_records` (reads a JSONL file to its object records). Imported by
    `posttooluse-inert-advisory.py`, `stop-tile-enumeration-gate.py`, `reconcile-open-prs.py`, and
    `token-tracker.py` ([ADR-064](adr/064-shared-hookutil-sentinel-transcript-locate.md),
    [ADR-090](adr/090-shared-transcript-readers-hookutil.md)). Also exercises the bounded tail
    reader ([dev-env#679](https://github.com/brownm09/dev-env/issues/679),
    [ADR-090 Amendment 1](adr/090-shared-transcript-readers-hookutil.md)): `_record_from_line`
    (a valid dict line, and blank/malformed/non-object lines -> `None`) and `iter_records_reverse`
    (most-recent-first order; a property check that results match `reversed(load_records(...))`
    across 9 chunk sizes from 1 byte to 4096, forcing lines to be reassembled across many chunk
    boundaries; multi-byte UTF-8 characters decoding correctly even when a chunk boundary lands
    inside one; a file with no trailing newline; blank/malformed lines skipped; an empty file;
    `FileNotFoundError` on a missing path; `ValueError` on a non-positive `chunk_size`; and —
    the one test in this file that mocks, following `test_prune_merged_worktrees.py`'s precedent,
    since the property isn't otherwise observable from pure inputs/outputs — a `builtins.open`
    read-call counter proving a ~4000-line file yields its single matching tail record after just
    one chunk read, never touching the unread remainder, with its own `>= 1` floor assertion so the
    test can't vacuously pass if a future refactor stops routing reads through `open()`). Also
    exercises, via a dedicated timing-based regression test (`chunk_size` far smaller than a single
    ~2MB line, forcing ~15600 chunk reads across it, generous 5s bound), that a single line spanning
    many chunks parses in `O(line length)`, not the `O(line length^2 / chunk_size)` an adversarial
    `/review` pass on this same PR caught in the first implementation (a `chunk + tail` buffer
    re-concatenated on every chunk read) — the exact shape that bites `idle-refresher.py`'s live
    caller, since the record immediately before whatever it's scanning past is often the
    transcript's newest entry (the user's just-submitted prompt), whose size a large paste puts
    directly under the user's control. Used by `idle-refresher.py`, which needs only the newest
    records (the last assistant timestamp, and the last usable usage once the gap has fired) and
    would otherwise pay a full parse on every prompt submit. `record_context_tokens`, the one
    context-size definition `turn-count-hook.py` and `idle-refresher.py` share (dev-env#1217), is
    pinned to a main-thread turn's input + cache read + cache write, and to `None` without raising
    for a sidechain, zero or malformed usage, or a non-assistant or non-dict record.
    Also exercises `record_heartbeat(hook_name, heartbeat_dir=None)`
    ([ADR-106](adr/106-hook-heartbeat-liveness-ledger.md); dev-env#745, PR8 of #717): a real
    tmp-dir round trip pins that it writes a parseable, current Unix timestamp to
    `heartbeat_dir / f"{hook_name}.ts"`, creates the directory (and parents) if absent, overwrites
    with an updated timestamp on a second call, leaves no leftover tmp file (the atomic
    `os.replace` swap), swallows errors when the target directory can't be created (a plain file
    occupying the path), and that the default `heartbeat_dir` is `SCRATCH / "hook-heartbeat"`. This
    is the writer side, called as the first statement of `main()` by all 41 currently-wired hooks
    plus `hook-liveness-check.py` itself — see item 67 for the reader side. Also exercises the
    per-fire duration record that same call arms (dev-env#848, ADR-106 Amendment 2):
    `record_duration` appends one `{t, run_ms, startup_ms}` line per call, compacts to the newest
    lines past its byte cap without leaving a tmp file, honors `HOOK_HEARTBEAT_DIR_OVERRIDE` and
    swallows errors; a failed `os.replace` (the target held open, as Windows does under parallel
    fires) leaves no PID-named tmp file behind, for both the `.ts` and the compaction write; a hook
    that is not the process's `__main__` script (a test or a dispatcher calling `main()`
    in-process) gets its heartbeat but no exit record; the `atexit` half skips a ledger directory
    that has since been deleted (so a test's temp ledger is never resurrected), records
    `startup_ms` only on a sampled fire and only when the launch time precedes `main()`;
    `_launch_time` returns a plausible launch time on Windows and `None` elsewhere, and in real
    children uses the py launcher parent's earlier creation time under `py -3` but the process's
    own under a bare interpreter; and, in a real subprocess, a hook that calls `record_heartbeat`
    twice and then `sys.exit(2)`s or raises keeps its exit code (2, 1), writes nothing to stderr on
    the clean exit, and leaves exactly one duration line. Also exercises the
    user-text extraction helpers `_user_message_texts(rec)` and `_is_synthetic_user(rec)` (dev-env#710):
    the bare-string / list-of-`{"type":"text"}` extraction with its `[]` guards for a non-user / non-dict
    / malformed record and missing-`text`→`""` coercion, and that `_is_synthetic_user` flags
    `isMeta`/`isCompactSummary` while returning `False` (not raising) on a non-dict — the guard that lets
    `stop-tile-enumeration-gate.py`'s `skip_override` front it ahead of `_user_message_texts`'s own dict
    check. Promoted here from `stop-journal-stub-checkpoint.py` and shared with that tile gate, which
    previously inlined the same extraction (the transcript-parsing drift ADR-090 hoists readers here to
    prevent). Also exercises `first_user_prompt_text(records)`
    ([ADR-140](adr/140-unchained-merge-workstream-gate.md); dev-env#1044), which composes those two
    into "how did this session start?" — the first genuine user prompt, which nothing read before the
    unchained-merge trigger needed it. Three tests pin what the trigger's scope test depends on: it
    returns the FIRST prompt (not the last or a joined blob) and joins one record's multiple text items
    with newlines, since they render as a single prompt; it **skips** synthetic (`isMeta` /
    `isCompactSummary`) records and user records carrying only `tool_result` items, so a transcript that
    opens with either still resolves to the first real prompt rather than `""`; and a blank
    (whitespace-only) prompt is walked past, while an empty or malformed record list yields `""` without
    raising. That last distinction is load-bearing downstream, not cosmetic: `""` is what the caller
    reads as "the scope test is unreadable" and treats as out-of-scope rather than firing a blocking
    gate, so a helper that returned `""` for a session that *does* have an opening prompt (or raised on
    a truncated transcript) would silently disable the trigger.

    The shared transcript helpers the Stop hooks call (dev-env#1169, ADR-050 Amendment 30): the
    locate helper `resolve_transcript` returns the payload path when it is an existing file and otherwise falls
    back to `find_transcript` (a missing path and a directory both fall through; no session id or no
    match gives `None`); the scan `iter_tool_uses` yields `(index, record, item)` for every assistant
    tool_use, skipping user records and malformed records or items; `iter_assistant_texts` yields
    assistant `text` items only, never a tool_use input or user text.

    ```bash
    py -3 claude/scripts/tests/test_hookutil.py
    ```

28. **pr-merge-reminder test** — required when changing `claude/scripts/pr-merge-reminder.py`.
    Exercises the pure command predicates (`is_pr_create_command` / `is_pr_merge_command` /
    `is_git_push_command` — now built on the shared `_hookio.scan_top_level`,
    [ADR-050 Amendment 5](adr/050-shared-hookio-sibling-hook-fixes.md)), the `_create_shard_step` /
    `_is_successful_merge_call` helpers, and the
    [ADR-065](adr/065-scope-push-reminder-to-target-repo.md) push-scoping behavior offline
    (no network/gh): pins that `_effective_push_dir` redirects the open-PR lookup to a
    `cd <repo> && git push` target — so a cross-repo push is evaluated against THAT repo, not the
    session cwd — and falls back to cwd for a bare push; and that `_is_successful_merge_call` gates
    solely on gh's success marker, not the exit code, so an exit-0 non-merge invocation like
    `gh pr merge --help` no longer fires the reminder (dev-env#485). Also exercises `_build_messages`'s
    `live_confirmed: bool | None` parameter (dev-env#504 — the live `gh pr view` fallback for when the
    marker itself is lost, dev-env#489): `True` overrides a marker-less `merge_ok` to fire the merge
    reminder, `False` leaves it unfired, and the default `None` (every pre-existing call in this suite)
    reproduces the exact pre-#504 marker-only behavior — `main()`, not `_build_messages`, decides
    whether to attempt the live call, so this suite never shells out. Also exercises `_effective_merge_repo`'s
    `--repo`/`-R` flag check (`-R` shorthand added in dev-env#616) overriding cwd and any cd-chain, falling
    back to `effective_merge_dir` when absent. Also exercises `_effective_create_repo` (dev-env#646, ADR-050
    Amendment 18) — the `is_create` branch's own counterpart, gaining the identical `--repo`/`-R` flag-first
    precedence, but falling back to plain cwd (no cd-chain dir) when absent, since that branch never had one.
    The live `_open_pr_for_cwd` and `confirm_merge_via_gh` subprocess boundaries are not covered (the repo
    avoids subprocess mocks). `_effective_push_dir` now decides absoluteness via the shared `is_absolute_path`
    ([ADR-050 Amendment 22](adr/050-shared-hookio-sibling-hook-fixes.md); dev-env#732), and this suite's
    relative-push-dir assertion is version-agnostic accordingly (`os.path.isabs` on a driveless
    `\base\sub\repo` is `False` on Python 3.13+, which would otherwise break the assertion independently of the
    fix). Also exercises the two-step REST merge fallback (`gh api -X PUT .../pulls/<N>/merge`,
    dev-env#986, dev-env#991, [ADR-050 Amendment 23](adr/050-shared-hookio-sibling-hook-fixes.md)):
    `_build_messages` fires the merge reminder from the REST OR-branch alone (`is_merge` stays False for
    this shape — `is_pr_merge_command` never matches `gh api`) when `output_has_rest_merge_marker` finds
    `"merged":true`, stays silent without the marker, and stays silent for a read-only GET (`gh api`'s
    default verb, sharing GitHub's identical "check if merged" path); `main()`'s top-level gate admits the
    REST shape too, since none of `is_create`/`is_merge`/`is_push` match it on their own; and
    `_effective_merge_repo` uses cwd directly for a REST-only command instead of `effective_merge_dir`
    (which has no cd-chain convention for this shape and would wrongly read a `cd` occurring AFTER the
    REST call as governing it) — including the unquoted `{owner}`/`{repo}` placeholder form, a
    documented, expected shape of this command; and (a `/review` finding on the implementing PR) the
    push-suppression check (`is_push and not (is_create or is_merge or is_rest_merge_command(command))`)
    no longer fires a duplicate push reminder when a REST merge is chained with a `git push` in the same
    command — `is_merge` alone stays False for the REST shape, so without the addition the suppression
    check missed it even though `merge_ok` (and the merge reminder) fired correctly via the REST
    OR-branch. dev-env#1243 adds a failed `gh pr create` in a chain, using the real incident's output:
    no reminder fires and PR 1218, linked in the prose, is not named. A successful create names the
    created PR, gh's "already exists" error fires nothing, empty output (a `run_in_background` create)
    keeps the generic reminder, and a failed create chained with `git push` keeps the push reminder.

    ```bash
    py -3 claude/scripts/tests/test_pr_merge_reminder.py
    ```

29. **reconcile-project-board test** — required when changing `claude/scripts/reconcile-project-board.py`.
    The `test_scan_dir_*` tests run the real `main()` with only the `gh` boundary and the production item
    cache patched out: a repeat `--scan-dir` lists no issue and keeps `RESULT:`, one new issue is the only
    one listed, a missing or corrupt state file gives the full list, and a failed repo doesn't make its old
    issues read as new ([dev-env#1307](https://github.com/brownm09/dev-env/issues/1307), [ADR-161](adr/161-maintenance-routines-report-what-changed.md)).
    Exercises the pure helpers offline (no network/gh/disk): pins `canonical_repo_root` (a Claude-managed
    worktree path resolves to the canonical checkout where the machine-local hook-config lives), `field_key`
    (field name -> item-list JSON key), `board_items_query` (names each required field through a variable and
    never asks for the 101-point `fieldValues` connection, dev-env#1246), `normalize_board_node` (a raw GraphQL
    node reads through every helper the same as a `gh project item-list` item, including unset fields, draft and
    unreadable content, and PRs), `required_field_problems` (a field type the query doesn't read is reported by
    name and type, in words that don't trip the scope-error abort; so is GitHub's own error for a name it doesn't know), `board_issue_numbers` (counts issues and PRs, ignores cross-repo / number-less items),
    `open_list_commands` (the open-item fetch lists PRs as well as issues, so a PR the add-hook missed is an
    orphan, [dev-env#883](https://github.com/brownm09/dev-env/issues/883); a `--scan-dir` run adds an orphan
    PR by its URL and leaves a boarded one alone),
    the `compute_orphans` set difference (open issues minus board issues — the #434/#435/#436 case),
    `item_missing_fields` / `board_items_missing_fields` (a field is missing unless it holds a non-empty
    value; only OPEN same-repo issues and PRs are surfaced), `looks_like_scope_error`, and `render_report` —
    including the **no-guessing contract** (it emits `gh project item-edit` commands but never assigns a
    field value), the dry-run wording, and the machine-readable `RESULT:` line the routine reads. The `gh`
    boundary (`fetch_open_issues_and_prs` / `fetch_board_items` / `add_to_project`) is not mocked (repo convention) —
    it is exercised by the `--dry-run` integration run in the PR
    ([ADR-068](adr/068-reconcile-project-board-orphan-issues.md)).

    ```bash
    py -3 claude/scripts/tests/test_reconcile_project_board.py
    ```

30. **reclaim-worktree-disk test** — required when changing `claude/scripts/reclaim-worktree-disk.py` or `claude/scripts/_default_branch.py`.
    Also covers a throwaway repo with a non-`main` default branch, and a `--scan-dir` run reaching the
    next repo after a fetch timeout or unexpected error, and an exception in one worktree leaving the
    repo's other worktrees reclaimed and counted, with exit 1 in both modes
    ([dev-env#1344](https://github.com/brownm09/dev-env/issues/1344)), and a worktree path holding
    U+4E2D on strict cp1252 stdout and stderr reclaimed and counted once with exit 0
    ([dev-env#1358](https://github.com/brownm09/dev-env/issues/1358)).
    Exercises the pure decision/discovery helpers offline (real tmp-dir fixtures, no mocking): pins the
    `is_idle_eligible` merged/commits-ahead decision table, the `.claude/worktrees/` membership gate
    (`is_claude_managed_worktree`), `find_reclaim_dirs` (discovers top-level and nested-workspace
    `node_modules`/`.turbo`, does not descend into a found reclaim dir, skips `.git`), `dir_size_bytes`,
    and `reclaim_worktree` (dry-run reports without deleting; a real run deletes only the reclaim dirs,
    preserving source files and `.git`). Beyond the control run's one eligible worktree below, the
    git-dependent eligibility guards (dirty check, primary/cwd exclusion, merge detection) are
    exercised end-to-end by `--dry-run` in the PR. This test
    file pre-dates this list — added here to close the gap where it existed but was never
    cross-referenced ([ADR-037](adr/037-worktree-disk-reclamation.md)). Its command-line tests
    ([dev-env#1310](https://github.com/brownm09/dev-env/issues/1310)) use the same throwaway repo and
    the same `--dry-run` target check as item 26: `--help`, `-h`, an undefined flag and a stray argument
    leave `node_modules` and `FETCH_HEAD` alone, and a control run proves that same worktree really does
    get reclaimed. They also mock the subprocess call in `disk-space-check.py`, `post-pr-merge-reclaim.py`
    and `worktree-npm-install.py` and parse what each really passes, because those hooks discard the
    script's stderr and a rejected flag would otherwise silently stop reclaim.

    Run time under load ([dev-env#1681](https://github.com/brownm09/dev-env/issues/1681)): the seven
    real-repo cases, listed in `_POOLED`, run four at a time after the others. The two in
    `_OWN_PROCESS` call `run_main_failing_on`, which patches `subprocess.run`, `os.environ` and the std
    streams, so each runs in a process of its own (`py -3 <this file> <test name>` runs one case); the
    other five share this process and its templates. Back to back on a busy machine: 103 s and 51 s
    before, 42 s and 40 s after. A new real-repo case goes in `_OWN_PROCESS` if it patches anything.
    The script gives each git call 30 seconds, so a saturated machine can still time out a fetch.

    ```bash
    py -3 claude/scripts/tests/test_reclaim_worktree_disk.py
    ```

31. **_repo_scan shared-module test** — required when changing `claude/scripts/_repo_scan.py` or the
    `--scan-dir` discovery path in `prune-merged-worktrees.py` / `reclaim-worktree-disk.py` /
    `reconcile-project-board.py`. Exercises the pure `find_git_repos(scan_dir)` helper offline (real
    `tempfile.TemporaryDirectory()` fixtures, no mocking): pins that a primary repo (`.git` directory) is
    discovered while a worktree (`.git` file), a plain non-repo directory, and a bare file are all
    excluded; case-insensitive sort order; a nonexistent `scan_dir` returning `None` (distinct from
    `[]`); and an empty-but-readable `scan_dir` returning `[]`. `PermissionError` shares the same
    `except` tuple as the tested `FileNotFoundError` path and is not separately exercised (mirrors the
    pure-helper convention elsewhere in this list). [ADR-072](adr/072-shared-repo-scan-module.md)

    ```bash
    py -3 claude/scripts/tests/test_repo_scan.py
    ```

32. **worktree-path-check test** — required when changing `claude/scripts/pre-tool-use-worktree-path-check.py`.
    Exercises the pure `_worktree_is_live()` decision table offline (stubbed `path_exists` / `git_toplevel`
    helpers, no real git): pins the six liveness combinations — a live worktree, a missing `.git` link, git
    resolving up to the canonical root, git resolving to an unrelated path, a failed git call treated as live
    rather than false-blocking, and a live match differing only by case/separator — plus that the `.git`-link
    check short-circuits before git is ever spawned. End-to-end `main()` tests drive the real hook over stdin:
    an Edit from an orphaned worktree cwd (missing `.git` link) is blocked with the orphan recovery recipe; a
    Write whose absolute path escapes a *live* worktree to the canonical root is blocked with the escape
    recovery recipe (ADR-024's primary, most-documented scenario, and a code path the orphan test doesn't
    reach); and a call from a non-worktree cwd is a no-op. Both block scenarios assert the reason lands on
    stderr with empty stdout — Claude Code discards a PreToolUse hook's stdout on exit code 2, so a reason
    printed there would be silently invisible to the model even though the block itself still worked
    ([dev-env#469](https://github.com/brownm09/dev-env/issues/469)). This test file pre-dates this list —
    added here to close the gap where it existed but was never cross-referenced
    ([ADR-024](adr/024-worktree-path-guard-hook.md)).

    ```bash
    py -3 claude/scripts/tests/test_worktree_path_check.py
    ```

33. **canonical-mutate-guard test** — required when changing `claude/scripts/pre-tool-use-canonical-mutate-guard.py`.
    Exercises the pure `classify()` / `is_mutating_segment()` helpers offline: pins the full mutating-verb
    matrix (checkout / `checkout -b`, switch, commit, merge, rebase, reset, cherry-pick, revert, stash
    pop/apply — including flag-prefixed forms like `git -c gc.auto=0 stash pop` — `branch -d`/`-D`/`--delete`,
    and bare pull) against the explicitly-allowed read-only surface (status, log, diff, show, fetch,
    `branch --show-current`, rev-parse, ls-tree, blame, `remote -v`, plain branch, stash list/show,
    `checkout -- <path>`, `pull --ff-only`, and non-git commands); the segment-split/anchor behavior so a
    mutating verb merely mentioned inside a heredoc body does not trigger (the career-playbook
    [#442](https://github.com/brownm09/career-playbook/issues/442) lesson); the redirect handling where a
    `cd <path>` takes the *whole* command out of scope (including env-prefixed forms) while a
    `git -C <path>` / `--git-dir=<path>` / `--work-tree=<path>` target is captured by `_parse_git_prefix`
    and resolved against the canonical-root check (dev-env#576, ADR-071 Amendment 2 — with the
    engineering-journal checkout a temporary `_REDIRECT_TARGET_ALLOWLIST` carve-out); and the override
    token's anchored-prefix requirement
    (`ALLOW_CANONICAL_MUTATE=1` as a genuine leading prefix bypasses, while the same string merely mentioned
    inside a commit message argument does not). End-to-end `main()` tests drive the real hook over stdin
    against a real throwaway `git init` repo: a mutating command from a canonical (non-worktree) checkout —
    the concurrent-session HEAD-thrashing collision the hook exists to prevent
    ([dev-env#453](https://github.com/brownm09/dev-env/issues/453)) — is blocked with the reason on stderr
    and empty stdout; read-only commands and `pull --ff-only` are allowed while bare `pull` is blocked; any
    command from a worktree-pattern cwd is allowed (out of scope — ADR-024's hook covers that surface); the
    override token bypasses the block; and a non-git cwd, malformed JSON, non-dict JSON (`[]`, `"x"`, `123`,
    `null`), missing/empty `cwd`, and a non-Bash `tool_name` all fail open. A `-C`/`--git-dir`/`--work-tree`
    redirect *into* a canonical root from elsewhere IS now covered and tested (dev-env#576, ADR-071
    Amendment 2 — e.g. `git -C <canonical> checkout` from a worktree cwd blocked, `git -C <journal>` allowed
    by the carve-out, `git --work-tree=<canonical> commit` blocked); the sole remaining documented v1 gap is
    a bare `cd` *into* a canonical root, a deliberate scope limitation
    ([ADR-071](adr/071-canonical-checkout-mutate-guard-hook.md)).

    Also exercises `is_mutating_gh_segment()` ([ADR-071 Amendment 1](adr/071-canonical-checkout-mutate-guard-hook.md);
    dev-env#558): `gh pr merge --delete-branch`/`-d` (any flag order, other flags present) is classified as
    mutating — it checks out the base branch and deletes the local branch locally, the same silent-HEAD-thrash
    harm model reached through a `gh` invocation instead of a `git` verb — while a bare `gh pr merge` or
    `gh pr merge --squash` (no delete-branch flag, remote-API-only) stays classified as safe; the same
    heredoc-mention and anchored-override-prefix guarantees apply to the `gh` classifier as to the `git` one.
    End-to-end: `gh pr merge --delete-branch`/`-d` from a canonical (non-worktree) checkout is blocked (exit 2)
    with the matched command named in the reason; the same command from a worktree-pattern cwd is allowed
    (out of scope, unchanged); a bare `gh pr merge`/`--squash` is allowed from a canonical root; and the
    override token bypasses the block. `_blockable_redirect_root`'s `-C`/`--git-dir`/`--work-tree` redirect
    resolution now decides absoluteness via the shared `is_absolute_path`
    ([ADR-050 Amendment 22](adr/050-shared-hookio-sibling-hook-fixes.md); dev-env#732 — a forward-slash
    redirect target like `git -C /repo` would otherwise fail-open the guard on Python 3.13+); the pure
    resolution semantic is pinned by `is_absolute_path`'s own tests (item 13), so this file needs no new case
    for it. Also (dev-env#514) pins `_ALWAYS_MUTATING_VERBS` — the extracted single-source frozenset of
    unconditionally-mutating verbs `is_mutating_segment()` reads — by exact contents, that the four
    conditional verbs (checkout/stash/branch/pull) stay OUT of it (they keep their own guarded branches),
    and that each always-verb still classifies mutating end-to-end. The worktree-path regexes this hook
    needed are now single-sourced in `_worktree_canon.py` (dev-env#510): `_worktree_root_from_cwd()`
    delegates to `_worktree_canon.worktree_root_from_path()` and `_is_confirmed_worktree_root()`'s fail-open
    backstop to `_worktree_canon.is_worktree_path()`; both keep their existing tests
    (`test_worktree_root_from_cwd_*`, `test_is_confirmed_worktree_root_*`) green unchanged (the shared
    functions return the same result for the absolute paths this hook passes), with the equivalence itself
    pinned in `test_worktree_canon.py` (item 35). The block message's wording (dev-env#1505, from
    #1481's usability testers): the canonical-root end-to-end case asserts that it opens by saying the
    command did not run and nothing changed, that its remedy's `worktree add` names the branch the
    command creates and a path under the Root's `.claude/worktrees/`, that its links are full URLs, and
    that it carries no `<branch>`/`<path>` placeholder and no redirect note; the `-C` redirect case
    asserts the redirect note is there, and that a redirected `commit` (which names no branch) gets
    `<new-branch>` and no "leave out the -b" clause. `test_branch_hint_names_only_a_branch_the_command_creates`
    pins `_branch_hint` on nine commands, so a `git -C <path>` redirect is never read as
    `switch -C <branch>`. `test_blocked_commit_says_how_to_carry_edits_over` (dev-env#1538) asserts that a
    blocked `commit`, ambient and through `-C`, says how to carry the session's own uncommitted edits into
    the new worktree (`diff --binary HEAD --output=<patch>`, `apply` in the worktree, then
    `checkout HEAD --` on those paths) and to leave alone edits it didn't make, and that a blocked
    `checkout -b` says neither. It runs each carry-over command from the message, plus its
    `status --short` and `rm --cached` hints, through the real hook from the canonical checkout and
    expects exit 0, so the remedy can't name a command the guard blocks; it goes red if the restore loses
    its `--`. It then runs the three commands for real on a throwaway repo with one staged edit, one
    unstaged edit and a third file standing for another session's: both edits must reach the worktree,
    and afterwards only the third file may still show as changed in the canonical checkout.

    Run time under load (dev-env#1616): on a machine at 100% CPU the file used to take 273 to 525 s,
    over `run-hook-tests.py`'s 300 s per-file limit, because it ran about 166 process launches one after
    another and each waited 2 to 6 s for the CPU. Two changes fix that. Each fixture repo is built once per
    run and copied for each test: a "plain" repo (`git init` plus user config) and a "committed" one (one
    empty commit on `main`). Neither records its own path in `.git`, and `_template` checks that. Second,
    the end-to-end cases run four at a time on a thread pool and report in list order. The one in-process
    case, which swaps `sys.stderr`, runs alone afterwards, and the unit cases that swap `subprocess.run`
    run alone before the pool starts. A new case that swaps module-wide state belongs in `_SERIAL_E2E`.
    Each hook run's timeout is 120 s, as a hang guard: single runs went past 30 s at 100% CPU.

    ```bash
    py -3 claude/scripts/tests/test_canonical_mutate_guard.py
    ```

34. **merge-stale-pr self-test** — required when changing `claude/scripts/merge-stale-pr.sh`. Drives the
    REAL script against throwaway fixture repos (a bare "origin" + a working clone standing in for the
    shared engineering-journal checkout) with `gh` stubbed — no network, no auth. Asserts the Step 4
    orphaned-draft-file commit touches only the files it just deleted, never a file already staged by a
    simulated concurrent session in the same shared checkout (the explicit-pathspec `git add --` / `git
    commit --` safety fix from [dev-env#461](https://github.com/brownm09/dev-env/pull/461)); that a clean
    branch with no orphaned drafts skips Step 4 without a spurious commit and runs to completion; that
    multiple orphaned drafts across different directories are all included in one commit (guards the
    `"${DRAFT_FILES[@]}"` array handling); and that a missing composed-journal file plus a declined prompt
    aborts before any mutation. Rebase and push (Step 5) run for real against the fixture remote; only
    `gh pr view` (Step 1) and `gh pr merge` (Step 6) are stubbed. The fixture repos are built once and
    copied, and scenarios run four at a time through `_cases.sh` (dev-env#1685).

    ```bash
    bash claude/scripts/tests/test-merge-stale-pr.sh
    ```

35. **worktree-canon shared-module test** — required when changing `claude/scripts/_worktree_canon.py`.
    Exercises the pure `canonical_root_from_worktree()` / `canonical_repo_root()` helpers offline (no
    I/O): pins the shared `_WORKTREE_RE` match (forward-slash, backslash, a cwd nested below the
    worktree name, POSIX paths) side by side with each function's own no-match contract —
    `canonical_root_from_worktree` returns `None` (post-tool-use.py's `load_config()` uses this to know
    whether to fall through to the sibling-worktree git fallback, which is not shared here), while
    `canonical_repo_root` returns the input unchanged (reconcile-project-board.py's `default_repo_root()`
    always has a real path and would crash `os.path.join` on `None`) — including on a sibling worktree
    path (e.g. `dev-env-188`, outside `.claude/worktrees/`, so the regex misses it by design) and on
    empty/`None` input. `post-tool-use.py`'s and `reconcile-project-board.py`'s own test files continue
    to exercise the same functions unchanged, through the module-attribute indirection `from X import Y`
    preserves. dev-env#510 adds coverage for the three SSOT functions this module now single-sources for
    the two PreToolUse worktree guards: `match_worktree()` (exposing `group(1)`=canonical root and
    `group(0)`=worktree root), `worktree_root_from_path()`, and `is_worktree_path()` — with two equivalence
    pins that the latter two return exactly what `pre-tool-use-canonical-mutate-guard.py`'s former local
    `_NESTED_WORKTREE_ROOT_RE`/`_SIBLING_WORKTREE_ROOT_RE`/`_WORKTREE_RE` produced for the ABSOLUTE paths
    that hook ever passes (a git-resolved `--show-toplevel`), plus the sole theoretical divergence (a
    marker at the very start of a RELATIVE path, unreachable as a resolved toplevel) documented as a pinned
    boundary. [ADR-073](adr/073-shared-worktree-canon-gh-project-modules.md)

    ```bash
    py -3 claude/scripts/tests/test_worktree_canon.py
    ```

36. **`_winsubp` shared-module test** — required when changing `claude/scripts/_winsubp.py`. Exercises the
    pure `_apply_windows_subprocess_defaults(kwargs)` helper offline (a plain dict in, no subprocess spawn,
    no mock): pins the `CREATE_NO_WINDOW` constant value, that `creationflags` is OR-merged (not overwritten)
    with any existing value (the dev-env#297 behavior, now covered for the first time), that
    `encoding="utf-8", errors="replace"` is defaulted onto a call requesting text mode (`text=True`, the
    legacy `universal_newlines=True`, or `errors=` alone — Popen enters text mode whenever any of
    `encoding`/`errors`/`text`/`universal_newlines` is truthy) with no `encoding=` of its own, that
    binary-mode calls are left untouched, that an explicit `encoding=` (or `errors=`) from the caller is
    never overridden, and that the function mutates and returns the *same* dict object — an invariant the
    patched `Popen.__init__` relies on since it doesn't reassign the return value. A second check in
    `claude/scripts/tests/test_pyw_stdio.py` reproduces the exact dev-env#503 crash end-to-end under a
    real `pyw -3` child: byte `0x9d` (unmapped in cp1252, the Windows default codepage) is written by a
    grandchild process and asserted to decode as U+FFFD rather than being silently lost (the reader-thread
    exception does not propagate to the caller — see that test's docstring for the mechanism). Originally
    motivated by a crash reading `gh project item-add`'s output in `post-tool-use.py`'s `add_to_project` —
    independently fixed by PR #507's extraction of that function into `_gh_project.py` (explicit
    `encoding="utf-8"`) before this fix merged. This module's ongoing value is the repo-wide default for
    every *other* subprocess-using script's text-mode call that doesn't set its own encoding (e.g.
    `canonical_root_via_git` in `post-tool-use.py`, `confirm_merge_via_gh` in `_hookio.py`, and ~20 further
    scripts that all already import `_winsubp`) ([ADR-007 → 2026-07-02 follow-up](adr/007-hook-command-invocation.md)).

    ```bash
    py -3 claude/scripts/tests/test_winsubp.py
    py -3 claude/scripts/tests/test_pyw_stdio.py
    ```

37. **numbering-collision check test** — required when changing
    `claude/scripts/pre-merge-numbering-check.py`. Two layers. Pure-helper tests exercise
    `extract_section`, `extract_testing_numbers`, `extract_adr_numbers`, `is_dev_env_repo`,
    `find_new_collisions`, `find_gaps`, `find_new_gaps`, `format_block_message`, and
    `is_pr_merge_command` offline (no disk, no network, no subprocess): pins that a number this
    branch newly claims (absent at the merge-base) which origin/main has also claimed is a
    collision, while an edit to an *existing* item is never flagged even when branch and main's
    text for it diverge; pins the CLAUDE.md Testing-section and docs/adr/INDEX.md table extractors
    against realistic samples (an indented code block inside an item, and the ADR table's
    header/separator rows, must not be mistaken for list entries); pins the dev-env repo-scope
    check against https, ssh, and other-repo origin URLs; pins that a gap already present on
    `origin/main` alone is never re-advised (only a gap this branch's own numbers create or
    extend is), so a long-standing legitimate hole doesn't nag on every future merge; and pins
    `is_pr_merge_command` (`_hookio`'s shared predicate, dev-env#1168) against a bare invocation, a
    `cd`-chained one, and a `gh pr merge` mentioned only inside a heredoc body, which must NOT
    match (dev-env#499). A second, end-to-end layer drives the real `main()` over stdin via
    subprocess against real throwaway git repos (a bare "origin" plus independent clones,
    mirroring `test_canonical_mutate_guard.py`'s Layer 2 pattern): a non-dev-env repo and a
    non-merge command are both a silent no-op, and a genuine cross-branch collision — discovered
    only because the hook's own `git fetch` pulls in a competing branch's already-pushed commit —
    blocks the merge (exit 2) with the reason on stderr and empty stdout. Unlike
    `pre-merge-message-check.py` (whose `main()` never shells out to git and has no such layer),
    this hook's git/subprocess orchestration is exercised directly rather than left as a
    documented gap ([ADR-074](adr/074-pre-merge-numbering-collision-check.md); dev-env#516). The
    block message tells a Testing-section collision not to renumber, since a new test takes no
    number (dev-env#1309). Two end-to-end cases pin the directory resolution (dev-env#1467): a merge
    after a `cd` the hook can't follow (a variable, a missing path) blocks with the literal-path fix,
    and the same `cd` before a merge naming another repo (`--repo o/r`, a PR URL, `-Ro/r`,
    `GH_REPO=`) exits 0. A `GH_REPO=$R` it can't read isn't another repo, so that merge blocks.

    ```bash
    py -3 claude/scripts/tests/test_pre_merge_numbering_check.py
    ```

38. **pre-merge-findings-gate test** — required when changing `claude/scripts/pre-merge-findings-gate.py`.
    Two layers, mirroring this hook family's established split. A pure-helper Python test exercises
    `is_pr_merge_command` offline (`_hookio`'s shared predicate, dev-env#1168): pins a bare, `&&`-chained, and `cd`-chained top-level `gh pr merge` match, and that
    a non-merge command or a `gh pr merge` mentioned only inside a heredoc body (dev-env#499) does not match, so
    the hook's live `gh pr view` call is never paid for a command that never actually merges. A
    behavioral shell test drives the real hook end-to-end via the `MERGE_GATE_TEST_JSON` seam (no
    live `gh`, no network): pins the clean-review / open-findings-blocked / disposition-recorded /
    no-review-marker / gh-failure-fail-open / non-merge-command decision paths, and that `--repo` and
    `--repo=` both parse to the right repo in `_parse_merge_target`. Also pins `_parse_merge_target`'s
    quote-aware args-region BOUNDARY (dev-env#660, ADR-050 Amendment 20): a real `--repo` flag placed
    after a `--subject` value containing a doubled `&&` or an ordinary bare `&` (e.g. `"R&D tracking"`)
    is no longer silently dropped by the tail's own end-boundary search — previously unprotected by
    Amendment 17's `mask_quoted_spans(tail).split()` fix, which only made the search WITHIN an
    already-bounded tail quote-aware, not the boundary-finding step itself — while a genuine chained
    `&&` command still correctly bounds it. The shell test file pre-dates
    this list — added here (alongside the new pure-helper file) to close the gap where it existed but
    was never cross-referenced ([ADR-028](adr/028-all-findings-merge-gate.md), [ADR-039](adr/039-merge-gate-findings-enforcement.md)).
    A step `[10]` in the shell test (dev-env#831) pins that `_parse_merge_target` resolves a
    multi-line `gh pr merge` whose `--repo`/PR-number sits on a backslash-newline-continued line
    (its inline `re.split` now strips continuations first via `_hookio.strip_line_continuations`),
    while a real top-level `&&` after the continuation is still excluded.
    The pure-helper file also pins (dev-env#1468) that `_parse_merge_target` reads `GH_REPO=o/r`
    before the merge and the attached `-Ro/r` as the repo, with `--repo` overriding `GH_REPO` and a
    `GH_REPO=` inside a quoted value ignored, and that it stops at the `)` closing a subshell, so
    `(gh pr merge 5)` reads ref `5`, not `5)`. It returns quoted values as written, quotes removed
    (`gh pr merge "$N"` reads `$N`, not a masked `####`), so the gate can block a variable target
    instead of failing open on a PR read that can't succeed. It finds the merge outside quotes
    (`echo "gh pr merge 99"; gh pr merge 5` reads `5`) and skips the `-F`/`--body-file` and `-A`
    values. It stops at a background `&` but not at `2>&1` (dev-env#1474), so
    `gh pr merge --squash & sleep 1` reads no ref instead of the ref `&`. The gate's block of a
    command holding two merges (two `gh pr merge`s, two literal REST merges, or one of each, with
    "one merge per command" in the fix), and that a `--help` beside one merge doesn't count, are
    pinned end to end in `test_signoff_gate.py`'s `test_two_merges_in_one_command_block_with_the_fix`.

    ```bash
    py -3 claude/scripts/tests/test_pre_merge_findings_gate.py
    bash claude/scripts/tests/test-merge-findings-gate.sh
    ```

39. **Crude command-substring-check regression test** — required when adding or changing any
    `claude/scripts/*.py` file. AST-based (not grep-based, so a comment or docstring merely
    *mentioning* the pattern is structurally invisible to it, not just filtered — see
    [ADR-050](adr/050-shared-hookio-sibling-hook-fixes.md) Amendment 11) repo-wide gate
    against the recurring `if "<cli-invocation>" not in command: return False` false-positive
    class (Amendments 5/6/9/10/12): a raw substring test matches literal text inside a heredoc body,
    a quoted argument, or a `$()` subshell as if it were a real top-level statement. Generalizes
    beyond the ADR's three originally-named literals (`gh pr merge` / `gh pr create` / `git push`)
    to flag *any* string-literal `in`/`not in` check against a variable named `command` — this is
    what caught two previously-untracked checks of the identical shape in
    `stub-push-archive-reminder.py` (dev-env#534), since converged onto `scan_top_level` (dev-env#539,
    Amendment 12), that neither Amendment 9's nor Amendment 10's own three-literal grep would have
    found. A small, auditable `_KNOWN_EXCEPTIONS` allowlist (matched on file + literal text, not line
    number) covers pre-existing, not-yet-fixed debt — currently empty, since Amendment 12 converged
    the last two tracked entries — and the test fails on both a new unlisted offense and a stale
    listed exception whose underlying check has since been fixed, so the allowlist can't silently rot.

    ```bash
    py -3 claude/scripts/tests/test_no_crude_command_substring_checks.py
    ```

40. **journal-shard-write-advisory test** — required when changing
    `claude/scripts/journal-shard-write-advisory.py`. This is the write-time PostToolUse
    (Write/Edit/Bash) hook that validates engineering-journal shards against the schema at the
    moment they're written, rather than waiting for the next day's compose gate (item 25) to catch
    them (dev-env #556, [ADR-081](adr/081-write-time-journal-shard-validation-hook.md)).
    Exercises every pure helper offline: `classify_shard_path` (canonical/backslash/Git-Bash forms,
    a shard nested under a Claude-managed journal worktree, the `engineering_journal` underscore
    spelling, all three shard kinds, and the non-matches — legacy `open-prs.jsonl`, a non-journal repo, a
    journal path missing `sessions`, `.stub.md`, and a `tiles/<N>.json` path outside the journal tree,
    which is what keeps this hook off unrelated repos); `extract_candidate_tokens` (the redirect / heredoc /
    `node -e`-quoted-string / multi-path `git add` / `rm -f` command shapes, the legacy-file
    non-match, and the 20-item cap); `extract_base_dirs` / `resolve_candidates` (cwd first, harvested
    `git -C`/`cd` directories, the constant journal-repo fallback, all via an injected `isfile` so
    they run fully offline); `validate_shard_bytes` (a healthy shard; missing fields in schema order;
    a BOM reported alongside missing fields, not instead of them; the open-PR non-numeric-filename
    and stem-vs-embedded-`pr` mismatch checks — reusing `_journal_shards.shard_number` (the generic
    name, since the same call site now serves both numeric kinds; it was `shard_pr_number` when
    open-PR was the only one), computed
    once against the real path to avoid a `Path.stem` double-strip bug a naive re-derivation from the
    stem string would hit; an empty shard; non-JSON-object content); `format_advisory` (multi-file
    aggregation, all three schema templates present, and an `.isascii()` + `.encode("cp1252")` pin per
    `test_posttooluse_inert_advisory.py`'s precedent); and `candidate_paths` (Write/Edit passthrough,
    Bash harvest, other tools and missing `tool_input` yielding nothing). `collect_problems` is
    exercised against real `tempfile.TemporaryDirectory()` fixtures (its only impure surface is the
    filesystem, matching `test_hookutil.py`) including the size-cap skip. `main()`'s stdin plumbing is
    covered once, by the duplicate-tile test below. The token-harvest regexes are deliberately **not**
    `_hookio.scan_top_level`-anchored — this hook validates on-disk data, not command intent, so a
    path merely mentioned inside a heredoc/quoted argument/subshell is harmless to check — which also
    means item 39's AST gate does not apply to this file's `re.findall` calls (confirmed: they are not
    `Constant-str in/not in Name('command')` Compare nodes).

    **Tile shards** ([ADR-118](adr/118-tile-persistence-shards.md), dev-env#870) are the third kind,
    and the one whose write is otherwise wholly unverified — a manifest or open-PR shard is written by
    a session already doing PR bookkeeping, whereas a tile shard is written right after the
    tile proposal whose payload it preserves, so a malformed one fails *silently*
    (`iter_numeric_shards` skips it without a word) *and* late, surfacing only when the payload is
    needed back after a crash. Covered: a healthy shard; missing fields in schema order; the
    `prompt`-only omission called out on its own (the field whose loss is total — the issue survives
    without it, the exact re-spawn does not); `stub` confirmed **optional** both present and absent
    (ADR-118 deliberately does not require it, since the tiling rule fires when a follow-up is
    identified while stub triggers are PR-open/PR-merge/report); a non-numeric filename; a BOM
    reported alongside a missing field rather than instead of it; non-object content; the tile token
    appearing in a multi-path `git add` alongside a manifest and an open-PR path; a real on-disk
    fixture through `collect_problems`; and — the one with a stated consequence — a filename that
    disagrees with the embedded `issue`, whose message names what actually happens
    (`reconcile-pending-tiles.py` treats the shard as corrupt and will never prune it).

    **`cwd` shape** (dev-env#904, [ADR-081](adr/081-write-time-journal-shard-validation-hook.md)
    Amendment 2) is the tile check that presence validation could not make. The shape logic itself
    is item 41's to pin; what this item covers is its *wiring into the hook* and the end-to-end
    path: the live corruption value flagged through `validate_shard_bytes`; a relative `cwd`
    flagged; a correctly-escaped backslash path staying healthy (the deliberate non-flag — it is a
    valid value, and firing on it would make the advisory noise on every command that merely names
    such a shard); a corrupt `cwd` and a missing `prompt` **both** reported, since presence and
    shape are separate passes that must not mask each other; a real on-disk fixture carrying the
    corrupt bytes driven through `collect_problems`; and `format_advisory` prescribing forward
    slashes. One negative pin guards the schema boundary —
    `test_open_pr_shard_is_not_subject_to_the_cwd_check` fixes that an open-PR shard carrying a
    stray `cwd` is *not* validated against a tile-only rule. The corrupt fixture (`_CORRUPT_CWD`)
    is written as an explicit `\b` escape rather than pasted, and
    `test_corrupt_cwd_fixture_is_the_real_shape` asserts its exact codepoints — otherwise a
    reformat or a copy-paste through an editor could silently "fix" the fixture and leave every
    test below it passing against a value that no longer reproduces the bug.

    **`stub`/`task_id` shape** (dev-env#907,
    [ADR-081](adr/081-write-time-journal-shard-validation-hook.md) Amendment 3) follows the same
    wiring-vs-shape split as the `cwd` entry above: the shape logic is item 41's to pin, this item
    covers the end-to-end path through `validate_shard_bytes`/`collect_problems` — a bare-filename
    `stub` flagged, a project-qualified one staying healthy, a backslash-separated-but-qualified one
    also staying healthy (`test_validate_tile_backslash_stub_stays_healthy`, found by this PR's own
    `/review` — mirrors the pre-existing `cwd` backslash pin), a control character in `stub` flagged
    (`test_validate_tile_stub_control_character_flagged`), a stray `task_id` flagged, all three of
    `stub`+`task_id`+a missing `prompt` reported together on one entry (independent defects, none
    masking another), and a real on-disk fixture reproducing dev-env#907's own motivating shard
    (`career-playbook/tiles/849.json`: `task_id` plus a bare-filename `stub`, no other defect) driven
    through `collect_problems`. A negative pin
    (`test_open_pr_shard_is_not_subject_to_the_task_id_check`) fixes the schema boundary the same way
    the `cwd` entry's does.

    `format_advisory`'s tile-schema line and a new guidance paragraph state both rules explicitly,
    but — found by this PR's own `/review` — the guidance paragraph and a new pre-existing-data
    caveat are both *gated*, not printed unconditionally like every other block in this function: a
    manifest shard's missing-field advisory has no reason to also ship the tile `stub`/`task_id`
    rules, and once these two checks match roughly 60% of the live tile inventory (measured at fix
    time — 145 of 240 shards, consistent with ADR-081 Amendment 3's own 143/246 estimate), a command
    that merely *references* an old shard (not necessarily one this session wrote — the Bash harvest
    matches either, deliberately, per this ADR's own Decision point 2) can no longer be told with
    confidence "the write already happened, fix it now." `test_format_advisory_stub_task_id_guidance_gated_on_relevance`
    and `test_format_advisory_pre_existing_data_caveat_gated_on_relevance` pin both gates: absent for
    an irrelevant problem (e.g. a missing manifest field), present when a reported problem is
    actually `stub`/`task_id`-shaped. `test_format_advisory_documents_stub_and_task_id_rules` (updated
    to pass a `stub`/`task_id`-shaped input, since the paragraph it checks for is now conditional)
    confirms the guidance text itself.

    **Duplicate tile shards** (dev-env#1554, [ADR-118](adr/118-tile-persistence-shards.md)
    Amendment 9) are tested against real git, not offline: a throwaway bare origin, built once per
    run, with `tiles/5.json` and `open-prs/5.json` on `main` and, pushed only after the journal clone
    is made, a `draft/2026-12-09` branch carrying `tiles/7.json` (git 2.28 or later, for
    `init -b`). The tests pin: a draft shard found only through the hook's own fetch (the ref is
    deleted first); a `main` shard reported once with every ref sharing its blob; an absent shard
    and an `open-prs` path silent; only a `type: "create"` result checked (`update`, `{}` and `None`
    are silent); a draft merged into `main` and a draft deleted on origin not reported
    (`--no-merged` and `--prune`); a hung fetch (`uploadpack` sleeps 60 s) waited on for
    `FETCH_WAIT_S`, not killed, with the lookup answered from refs already fetched; no git at all
    for a path outside the journal checkout; no advisory when git can't run or times out; and
    `main()` once end to end (exit 2, stderr), with `isolate_heartbeat()` keeping item 106 green.
    The red checks run at fix time were removing `--prune`, `--no-merged` or the journal-root
    guard, each of which fails its test. These tests patch the journal root and raise the time
    budget through `_patched`; the fixture's `git` calls pass `-c core.hooksPath=<nonexistent>` so
    the machine's global pre-push hook does not run inside it. The file takes about a minute on a
    loaded Windows machine.

    ```bash
    py -3 claude/scripts/tests/test_journal_shard_write_advisory.py
    ```

41. **`_journal_schema` shared-module test** — required when changing
    `claude/scripts/_journal_schema.py`. Exercises every export offline: the moved
    `missing_required_fields` / `find_entries_missing_fields` / `parse_manifest_text` (parity with
    the coverage item 25 already pinned pre-extraction); `missing_open_pr_fields` against
    `OPEN_PR_REQUIRED_FIELDS` (all-present, one missing, and the `summary`-instead-of-`topic` shape
    from the 2026-07-02 meta-shard incident); and `decode_shard_bytes` (plain UTF-8; a UTF-8 BOM,
    text returned past the BOM with the problem named rather than surfacing as an opaque line-1 JSON
    parse failure; UTF-16 LE/BE BOMs; invalid UTF-8; empty bytes). This module has no `main()` — it
    is the shared schema/validation core for both `validate-manifest.py` (item 25) and
    `journal-shard-write-advisory.py` (item 40), so a schema change here is validated by both gates
    without duplicating the rule ([ADR-081](adr/081-write-time-journal-shard-validation-hook.md)).
    Also exercises the new `has_unresolved_open_pr()` (dev-env#651,
    [ADR-091](adr/091-journal-stop-check-archive-reminder-blocking.md) Amendment 1): a `prs_opened`
    PR number absent from `prs_closed` is unresolved (True); a matching PR compared across int/str type
    mismatch, an already-resolved or never-opened entry, and a non-dict or non-list-valued entry all
    return the documented conservative result. This is now a third consumer of this module, alongside
    `validate-manifest.py` (item 25) and `journal-shard-write-advisory.py` (item 40) —
    `stub-push-archive-reminder.py` (item 16).

    [ADR-118](adr/118-tile-persistence-shards.md) added a third schema, `TILE_REQUIRED_FIELDS` /
    `missing_tile_fields()`, for tile shards (`sessions/<project>/tiles/<issue-number>.json`). Coverage
    mirrors the open-PR set (field order, all-present, one missing, a missing subset in schema order,
    non-dict and empty entries) plus three tile-specific pins: a missing `prompt` is flagged (the field
    without which the shard cannot reconstruct a chip, which is its entire reason to exist — a shard
    missing only this one would otherwise pass a shallow eyeball check and fail silently at re-spawn
    time); a stray `task_id` does not mask a genuinely missing required field (ADR-094's rejected
    "task_id record only" alternative, kept rejected); and `test_tile_and_open_pr_schemas_are_distinct`
    asserts the two schemas are **not** interchangeable — both are single-object shards on the same
    numeric-filename layout sharing `url`/`stub`, so a copy-paste validating a tile against
    `OPEN_PR_REQUIRED_FIELDS` would "pass" on the overlap while silently ignoring `prompt`/`cwd`.

    Two further pins cover `stub`, which is **optional** in this schema (the manifest's `priorities` is
    the same shape) and is the one field the open-PR precedent gets wrong for tiles.
    `test_tile_stub_is_optional` fixes that it may be absent: the tiling rule fires the moment a
    follow-up is identified, while the stub triggers are PR-open / PR-merge / report-generation, so a
    session that tiles something in passing writes no stub at all and requiring the field would force it
    to invent a value. `test_tile_stub_present_is_project_qualified` fixes that when present it carries
    its project (`sessions/<project>/…stub.md`) rather than the open-PR shard's bare filename — a tile
    shard is filed under its **target** project, so the spawning session's stub can live under a
    different one and a bare filename would not resolve. Both gaps were found in this PR's own `/review`.

    `malformed_tile_fields()` (dev-env#904,
    [ADR-081](adr/081-write-time-journal-shard-validation-hook.md) Amendment 2) is the second
    shape checker in this module, alongside `malformed_manifest_fields()` — same contract, same
    reason: a *present* field whose value defeats its purpose passes every presence check. It
    validates `cwd`, the one required tile field that is a filesystem path. Pinned: the live
    corruption shape (`C:Users<U+0008>rownGitdev-env` — `C:\Users\brown\Git\dev-env` through a
    double-quoted `node -e` string literal, which eats `\U`/`\G` and turns `\b` into U+0008),
    reported as a control-character problem naming the codepoint, the cause, and the fix; a wrong
    type; empty and whitespace-only values; a relative path; a bare word with no separator at all
    (the issue's own "unambiguously corrupt" bar); a bare `C:` drive with no separator; a
    single-backslash `\Users\…` root, which is *drive-relative* rather than absolute; and — all
    accepted — a POSIX absolute root (the schema is not Windows-only) and a **UNC** root in both
    slash forms.

    The UNC and surrounding-whitespace pins came from this PR's own `/review` and both guard the
    same rule in opposite directions. `test_tile_unc_cwd_accepted_both_slash_forms` fixes that
    `\\wsl$\Ubuntu\…` — a valid absolute Windows path — is **not** flagged, which the first draft
    got wrong; `test_tile_single_backslash_root_still_flagged` is its regression pin, since
    widening the pattern for UNC must not also admit a drive-relative path.
    `test_tile_surrounding_whitespace_flagged_both_sides` fixes an asymmetry the start-anchored
    regex created: leading whitespace was reported as "not an absolute path" (misleading) and
    trailing whitespace passed entirely, though Windows silently strips trailing spaces from path
    components, so both compare unequal to the path they resolve to.

    Three pins fix judgment calls rather than mechanics. `test_tile_control_character_reported_alone_not_also_as_relative`
    fixes that the corrupt value — which is *also* non-absolute — yields one problem, not two
    restatements of the same defect. `test_tile_backslash_cwd_is_valid_and_not_flagged` and
    `test_tile_nonexistent_but_well_formed_cwd_is_not_flagged` fix the two deliberate non-flags:
    a correctly-escaped Windows path is a *correct* value (only the escaping layer it must survive
    is fragile, so forward slashes are a docs rule — REFERENCE.md → Tile shards — not a validation
    one, and flagging it would turn an advisory into a nag on healthy shards), and existence is
    never checked because this module is import-only/offline and shards are read on machines other
    than the one that wrote them. `test_tile_absent_cwd_not_double_reported` holds the shared
    contract with `malformed_manifest_fields`: an absent field is the presence checker's to report,
    so one omission never produces two problem lines. Message text is `.isascii()`-pinned (it rides
    the hook's exit-2 stderr, cp1252-decoded on Windows) and the echoed value is length-bounded so
    one pathological shard cannot flood stderr with its own contents.

    `malformed_tile_fields()` was extended again (dev-env#907,
    [ADR-081](adr/081-write-time-journal-shard-validation-hook.md) Amendment 3) to validate `stub`
    and `task_id`, the two remaining tile fields ADR-118 documents a rule for but that had no
    mechanical check — found live in `sessions/career-playbook/tiles/849.json`, which carried both
    simultaneously while passing every existing check (all seven required fields present, `cwd`
    syntactically fine). Unlike the single-field `cwd` check, this made the function accumulate
    across independent fields rather than return on the first defect found: a shard can have a bad
    `cwd` *and* a bad `stub` *and* a stray `task_id` at once, and all three must surface, not just
    whichever the function happened to check first — `test_tile_stub_and_task_id_problems_accumulate_with_cwd`
    pins exactly that shape (three problems from one entry, one per field, each identifiable by its
    own `field:` prefix).

    `stub`, when present, must start with `"sessions/"` after normalizing backslashes to forward
    slashes (project-qualified, ADR-118) — a bare filename (`test_tile_bare_filename_stub_flagged`,
    the live `849.json` shape) or a filename with *a* prefix that still isn't rooted at `sessions/`
    (`test_tile_project_prefixed_but_unqualified_stub_flagged`, also a live shape found in this
    session's own inventory sweep) are both flagged; absent is not (`test_tile_absent_stub_not_flagged`
    — `stub` stays optional, this check narrows the *shape* of a present value, it does not make the
    field required); a non-string value is flagged by type, same convention as `cwd`; and the echoed
    value is length-bounded the same way (`test_tile_long_bad_stub_echo_is_bounded`, bound widened to
    500 from a since-removed 400 literal that left only 8 chars of headroom against the actual
    392-char message — found by this PR's own `/review`, same fix applied to `cwd`'s sibling test).
    `stub` also gets `cwd`'s control-character and surrounding-whitespace checks
    (`test_tile_stub_control_character_flagged`, `test_tile_stub_surrounding_whitespace_flagged`),
    and — also found by `/review` — a backslash-separated but otherwise-qualified value is a
    *correct* value and must not be flagged (`test_tile_backslash_stub_accepted`), mirroring `cwd`'s
    own established backslash carve-out; the prefix test normalizes before comparing.

    `task_id` has no shape to validate — ADR-118 says it is "deliberately not stored" at all, so
    presence alone is the defect (`test_tile_present_task_id_flagged`); the value's content is
    never inspected. `test_tile_absent_task_id_contributes_nothing_alongside_a_real_defect` confirms
    the common case (no `task_id` key) stays silent — discriminatingly: it pairs the absence with a
    genuine `cwd` defect and asserts the result names only that defect, rather than asserting `== []`
    on an all-healthy fixture (a claim the pre-existing `test_tile_healthy_cwd_is_not_flagged` already
    covers, and one that cannot fail for the reason a "task_id absence" test implies — found by this
    PR's own `/review`, which also caused the removal of a since-deleted `test_tile_qualified_stub_not_flagged`
    that asserted the identical redundant claim). Message text for both new checks is
    `.isascii()`-pinned (`test_tile_stub_and_task_id_messages_are_ascii`), same convention as `cwd`'s
    — and, also from `/review`: the pre-existing `cwd` echo and the new `stub` echo both used
    `{value!r}`, which leaves printable non-ASCII intact and would have rendered a non-ASCII corrupt
    value's diagnostic message itself as mojibake (dev-env#952's class) on the cp1252-decoded exit-2
    stderr; both now use `ascii(value)` instead, and `test_tile_non_ascii_cwd_echo_is_escaped` /
    `test_tile_non_ascii_stub_echo_is_escaped` pin the fix with real non-ASCII fixtures (the earlier
    ASCII-only fixtures in the messages-are-ascii tests exercised nothing about this specific hole).

    ```bash
    py -3 claude/scripts/tests/test_journal_schema.py
    ```

42. **`_bash_state` shared-module test** — required when changing `claude/scripts/_bash_state.py`.
    Exercises every pure helper offline (tmp dirs via an injected `scratch=` parameter, mirroring
    `_hookutil.py`'s test convention — no real `~/.claude/scratch`): `state_path` correctness with
    and without an override; a `write_state`/`read_state` round-trip; `read_state` returning `None`
    on a missing file, malformed JSON, a JSON array (non-dict), or a non-UTF-8 file (`UnicodeDecodeError`, a `ValueError` subclass — dev-env#801) rather than raising; `write_state`
    swallowing an `OSError` when the scratch path is unwritable (a file occupying where a directory
    is expected); `cleanup_stale_state` removing files older than `MAX_AGE_DAYS` while keeping fresh
    ones and files that don't match the `bash_state_*.json` glob, and not raising when the scratch
    dir is absent (mirrors `_hookutil.cleanup_stale_sentinels` — this module was the only
    per-session-file producer in the codebase without this, caught in `/review`); and
    `format_drift_warning`'s six decision cases — `None` recorded state, both current values `None`
    (the checkpoint's own git read failed/timed out — nothing to meaningfully compare, and firing
    here would show an unchanged cwd on both the "was" and "now" lines, another `/review` catch), an
    unchanged `(repo_root, branch)` pair (including a same-repo `cwd`-only change, which must **not**
    fire — the key precision property this module exists for), a `repo_root` change (the
    worktree-silently-replaced-by-canonical-root incident shape), a branch-only change with the same
    `repo_root` (the same-repo-branch-reverted incident shape), and a recorded state with `None`
    fields rendering a `<unknown>` placeholder instead of raising. Also exercises the new
    `state_age_seconds()` (dev-env#682, [ADR-101](adr/101-bash-drift-check-every-call.md)):
    a missing state file returns `None`; a file `os.utime`'d ~90s into the past reports an age
    within a few seconds of 90; a file `os.utime`'d into the future returns a negative age rather
    than raising; and the same file-where-directory-expected fixture `write_state`'s own
    unwritable-scratch test uses returns `None` rather than raising. Also exercises the new
    `drift_warning_for()` (dev-env#682 `/review` — extracted after the three-call
    `current_repo_state`/`read_state`/`format_drift_warning` sequence was found duplicated
    verbatim across all four checkpoint hooks, the same class of divergence risk this module's
    own `current_repo_state()` consolidation was originally meant to close): run against this
    repo's own real checkout (via `REPO_ROOT`, a real git repo, so the test needs no `git`
    mocking) with an injected `scratch` dir — an empty `session_id` still resolves a real
    `(repo_root, branch)` but never returns a warning; a recorded state written to match the real
    current state returns no warning; a recorded state written to deliberately differ fires one.
    Backs `post-tool-use-cwd-track.py`'s state writes and the drift check in
    `pre-commit-branch-check.py` / `pre-pr-create-check.py` / `pre-merge-branch-check.py`
    ([ADR-085](adr/085-bash-repo-branch-drift-detection.md); dev-env#573), plus the
    elapsed-time gate in `pre-bash-drift-check.py` (item 59 below) — all four now call
    `drift_warning_for()` rather than re-composing the sequence by hand. `current_repo_state()`
    — the single combined `git rev-parse --show-toplevel --abbrev-ref HEAD` call shared by all five
    consuming files (extracted here after three near-duplicate copies existed briefly and one already
    diverged in its failure-mode return value) — shells out and is not covered here (pure-helper
    convention).

    **File-based repo state (dev-env#849, ADR-085 Amendment 1).** `current_repo_state()` now
    answers from `repo_state_from_files()` and calls git only as a fallback, so that read is
    covered: temp-directory fake repos pin the branch from `HEAD`, discovery from a
    subdirectory, a detached SHA, a worktree's `.git` file (absolute and relative `gitdir:`),
    and the cases that must defer to git (a non-branch ref, a cwd inside `.git`, a deleted cwd,
    a missing `HEAD`, an empty cwd, `GIT_DIR` set). Only that git fallback is still uncovered. One test compares the read with
    `git rev-parse --show-toplevel --abbrev-ref HEAD` on the test's own checkout, because the
    drift checks compare the values as exact strings. `read_branch()` is pinned to answer from
    `HEAD` without calling its git runner, and to call it only when the file cannot answer.

    ```bash
    py -3 claude/scripts/tests/test_bash_state.py
    ```

43. **pre-commit-branch-check test** — required when changing `claude/scripts/pre-commit-branch-check.py`.
    Exercises the pure `is_git_commit_command()` detector (bare and `&&`-chained `git commit`
    matches; an unrelated git command does not) and the new `build_message()` formatter added for
    the dev-env#573 drift-warning integration: unchanged pre-existing output when there is no drift,
    the drift warning appended on its own line when present, and a `None` branch (detached HEAD /
    git failure) rendering a display placeholder rather than the raw `None`. The repo/branch lookup
    itself is `_bash_state.drift_warning_for()` (shared with the other three checkpoint hooks — see
    item 42), not a function local to this file. This test file pre-dates this list — added here
    alongside the drift-check change ([ADR-085](adr/085-bash-repo-branch-drift-detection.md)).

    ```bash
    py -3 claude/scripts/tests/test_pre_commit_branch_check.py
    ```

44. **pre-pr-create-check test** — required when changing `claude/scripts/pre-pr-create-check.py`.
    Exercises the new `build_checklist()` formatter added for the dev-env#573 branch-display and
    drift-warning integration: the numbered checklist plus a branch/repo display line always
    present, `None` branch/repo_root rendering display placeholders, the drift warning appended
    after the branch-display line when present, and — the fragility this test specifically guards
    against — that `baseline_line`'s pre-existing hardcoded "4." numbering and `doc_warning`'s
    relative order are unchanged, since the new branch/drift content is inserted *between* the
    numbered checklist and those two conditionally-numbered lines rather than into the numbered
    sequence itself. `_doc_reconciliation_warning()` and `_baseline_advisory()` shell out to git /
    read files and are not covered (pure-helper convention; this file's pre-existing untested logic
    is not backfilled per the Test Coverage Gate, [ADR-022](adr/022-test-coverage-gate-before-pr.md)
    — only the new behavior is tested); the repo/branch lookup itself is
    `_bash_state.drift_warning_for()` (shared with the other three checkpoint hooks — see item 42).
    ([ADR-085](adr/085-bash-repo-branch-drift-detection.md))

    ```bash
    py -3 claude/scripts/tests/test_pre_pr_create_check.py
    ```

45. **pre-merge-branch-check test** — required when changing `claude/scripts/pre-merge-branch-check.py`.
    Exercises `is_pr_merge_command()` (`_hookio`'s shared predicate, dev-env#1168): a bare and a `cd`-chained `gh pr merge` match, a `gh pr merge` mentioned only
    inside a heredoc body does not (dev-env#499), and an unrelated `gh` command does not. Also
    exercises `build_message()`: no drift is a single line with no warning appended, a drift warning
    appends on its own line after the branch-display text, and `None` branch/repo_root render
    display placeholders. The repo/branch lookup itself is `_bash_state.drift_warning_for()`
    (shared with the other three checkpoint hooks — see item 42), matching item 43's identical scope
    decision for the sibling commit-time hook. ([ADR-085](adr/085-bash-repo-branch-drift-detection.md))

    ```bash
    py -3 claude/scripts/tests/test_pre_merge_branch_check.py
    ```

46. **check-journal-compose-liveness test** — required when changing
    `claude/scripts/check-journal-compose-liveness.py`. Exercises the pure
    `has_uncommitted_target_date_changes()` and `format_abort_message()` helpers offline — no
    subprocess, no git, no filesystem: pins that an untracked (`??`) or modified (` M`) stub/manifest
    shard for the target date is dirty, that a different date or a non-date-named path (e.g. an
    open-PR shard) is clean, that a renamed path (`OLD -> NEW`) checks the destination side, that
    blank lines and multi-line mixed output are handled correctly, that a date-marker match without
    the shard suffix is clean, that `main()` rejects a malformed date (including an unsubstituted
    `YYYY-MM-DD` placeholder left in `journal-compose/SKILL.md`) with exit 2, and that the abort
    message is ASCII (and therefore cp1252-safe), matching the encoding-safety convention pinned
    elsewhere in this repo's advisory-emitting scripts (items 18, 40). The script itself stays pure
    I/O (porcelain text via stdin, not a live `git status` call) so this test needs no subprocess
    mocking — the two callers (`journal-compose-with-retry.sh`'s primary check and
    `journal-compose/SKILL.md` Step 0.6's defense-in-depth check) both run `git status --porcelain`
    themselves and pipe the output in ([ADR-086](adr/086-journal-compose-liveness-guard.md)).

    ```bash
    py -3 claude/scripts/tests/test_check_journal_compose_liveness.py
    ```

47. **disk-space-check test** — required when changing `claude/scripts/disk-space-check.py`.
    Exercises the pure `classify_free_space(free_gb, warn_gb, act_gb)` helper extracted from
    `main()`'s inline threshold if/elif (dev-env#592,
    [ADR-087](adr/087-pretooluse-disk-space-check.md)): pins the three bands (ample space is
    `"ok"`, mid-range is `"warn"`, low space is `"act"`) and both threshold boundaries as inclusive
    on the healthier side (`free_gb == WARN_GB` is `"ok"`, `free_gb == ACT_GB` is `"warn"`, never
    `"act"`) — the exact behavior the inline if/elif already had, now pinned rather than only
    implicit. This hook is now registered under both `UserPromptSubmit` and `PreToolUse(Bash)`,
    reusing the same script and the same per-session marker-file gate for both (ADR-087); the
    `disk_usage` syscall, marker-file I/O, and the detached `reclaim-worktree-disk.py` spawn are not
    covered here (pure-helper convention, matching item 9's `install_decision()` precedent). Also
    exercises the extracted `should_cleanup_sentinels(hook_event_name)` predicate (dev-env#768): the
    sentinel sweep now added to `main()` (this hook never swept its own markers) is gated to `True`
    only for `"UserPromptSubmit"` — `"PreToolUse"`/`"Stop"`/empty are all `False` — so the
    scratch/ directory scan doesn't run on every single Bash call under this hook's `PreToolUse`
    registration.

    **`test_scan_dir_relocates_to_fake_home` pins path portability** ([dev-env#1113](https://github.com/brownm09/dev-env/issues/1113)). It reloads the script with
    `Path.home()` patched to a fake home, records the reclaim call instead of running it, and asserts
    that `--scan-dir` is `<fake home>/Git`, that `TARGET_DRIVE` is the fake home's anchor, and that `DEV_ENV_SCAN_DIR` wins when set.

    ```bash
    py -3 claude/scripts/tests/test_disk_space_check.py
    ```

48. **stop-tile-enumeration-gate test** — required when changing
    `claude/scripts/stop-tile-enumeration-gate.py`. Two layers, mirroring this hook family's
    established split ([ADR-088](adr/088-state-keyed-tile-enumeration-gate.md); dev-env#599),
    now covering **six independent triggers** that share the same enumeration/skip-override
    machinery (each with its OWN per-trigger sentinel as of
    [ADR-097](adr/097-per-trigger-tile-gate-sentinels.md); dev-env#677 — see that paragraph at
    the end of this item): the merged-PR trigger (below), the dangling-created-issue trigger
    ([ADR-092](adr/092-dangling-issue-tile-enumeration-gate.md); dev-env#638), the
    tiles-spawned-without-a-table trigger ([ADR-094](adr/094-tile-tables-and-issue-per-tile.md)
    addendum; dev-env#656), the tile-spawned-without-its-shard trigger
    ([ADR-118](adr/118-tile-persistence-shards.md); dev-env#870 — trigger 3b, detailed below),
    the deferral-question trigger ([ADR-109](adr/109-tile-gate-deferral-question-trigger.md);
    dev-env#772), and the unchained-merge trigger
    ([ADR-140](adr/140-unchained-merge-workstream-gate.md); dev-env#1044 — trigger 5, detailed
    below).

    **Trigger 5 (unchained merge).** Fires when a PR merged, the session's own opening prompt named
    no follow-on work, and nothing was queued AT OR AFTER that merge — no `spawn_task`,
    `AskUserQuestion`, or `gh issue create` (dev-env review of PR #1053 added the temporal scoping
    and the third resolution path; both were originally unscoped/two-path and are covered below).
    Four groups of tests, matching the four things that can silently break it. *The scope predicate*
    (`prompt_is_chain_bearing`) is pinned across all three chain-bearing forms — a bare `#N`, a
    `github.com/.../issues|pull/N` URL (which carries no `#N`, so it needs its own branch, and both
    the issues/ and pull/ paths are covered since a tile prompt may name either), and the
    `=== CHAIN` marker — plus the rejections that make it a real test: a plain task prompt, an empty
    string, a bare number that is not an issue reference, an ordinal/step "#N" usage ("do step #2 of
    the runbook", "priority #1" — `_CHAIN_ORDINAL_WORDS` — that used to read as chain-bearing and
    silently, permanently disarm the trigger for the session, since the branch it feeds is marked
    RESOLVED, not merely not-firing), and a non-ASCII decimal digit after "#" (`re.ASCII` on
    `_CHAIN_ISSUE_REF_RE`, mirroring `_TILE_SHARD_PATH_RE`). *The resolution detectors*
    (`session_asked_user`, and `session_created_issues` reused from trigger 2) are pinned on a bare
    and a namespaced `AskUserQuestion` `tool_use` (the bare-verb match `_SPAWN_TASK_RE` uses, so a
    rehosted MCP prefix still resolves), and on the three non-matches: assistant prose merely
    *mentioning* `AskUserQuestion`, a `spawn_task`, and user text — the same prose-is-not-a-tool-call
    asymmetry trigger 3 has. *Temporal scoping* (`_records_after_merge` /
    `_bash_call_record_indices`) is pinned directly: a `spawn_task` or `gh issue create` strictly
    BEFORE the merge, with nothing queued after, still fires trigger 5 rather than resolving it —
    the original unscoped check accepted evidence from anywhere in the session, including before a
    merge it had nothing to do with; the same fixture shape with the evidence moved to AFTER the
    merge resolves it, for both new paths. *`first_user_prompt_text`'s wrapper filter*
    (`_hookutil.py`, shared with `stop-journal-stub-checkpoint.py`'s `report_intent`, which now
    imports the hoisted `_is_wrapper_text` instead of keeping its own copy) is pinned in
    `test_hookutil.py`: a `<command-name>...</command-name>` slash-command wrapper is skipped even
    though it is a genuine (non-`isMeta`) user record, a record mixing one wrapper text item with
    one genuine item keeps only the genuine one, and a session whose only user record is the wrapper
    resolves to `""` (the unreadable-prompt path). *The evaluator quadrant* covers fire /
    spawn-resolves / ask-resolves / issue-create-resolves / skip-waives / no-merge-no-op, plus three
    cases that encode deliberate decisions rather than mechanics: enumeration text alone does
    **not** resolve it (that sentence — "Follow-ups considered: none -> not tiled" — is precisely the
    decision the trigger questions, the same call ADR-109 made for its own); a chain-bearing prompt
    returns `(None, True)` — resolved, not merely not-firing, because the first genuine user prompt
    is immutable for the session, so restoring ADR-097's skip-the-parse fast path is free; and an
    **unreadable** opening prompt likewise resolves rather than fires, the conservative direction for
    a blocking gate. Lowest-PR determinism mirrors `evaluate()`. An interaction test pins that a
    spawn resolves trigger 5 while independently *arming* triggers 3 and 3b — the asymmetry those two
    already have with trigger 1, and what keeps "chained the next thread" from excusing the tile's
    own table and shard. `format_workstream_reminder` is asserted ASCII, to name all three resolution
    paths, to point at (never restate) the survey ranking — `claude/CLAUDE.md` is asserted present
    and `start-here`/`retro-action` asserted ABSENT, since ADR-140's own Rationale argues the ranking
    belongs in prose specifically because it will keep evolving, and the hook used to restate it
    anyway, pinned in place by an earlier version of this same test — and — by index comparison, not
    just membership — to state *chaining before surveying*: a reminder that led with the fallback
    would invert the rule it exists to carry. The e2e layer pins the block, the chain-bearing silence
    (trigger 1 still blocks there, so the assertion is on trigger 5's own message being **absent**,
    not on the exit code), all three resolution paths, the skip override, and the once-per-session
    `workstream-` sentinel — asserted directly (not just via `rc == 0`) on the one e2e fixture
    (`_MERGED_UNCHAINED` plus a spawn) that actually exercises the spawn-resolves path, since the
    OTHER "fully compliant" e2e fixture (`_MERGED_NO_ENUM`-based) sets that same sentinel via the
    unreadable-prompt path instead — see that test's own comment for why a prior version of it
    claimed otherwise.

    **Why trigger 5 needed its own e2e fixture, not `_MERGED_NO_ENUM`.** That long-standing fixture
    carries no genuine user record at all, so trigger 5 reads its scope test as unreadable and
    resolves out of scope — which is *why* adding it turned no existing test red, and equally why it
    cannot serve as the firing fixture in `test_prefilter_is_a_superset_of_each_evaluator`. Dropped
    in there it would have made that test report "5 checked" of 6 and fail loudly, exactly as the
    `checked == len(_TRIGGER_SPECS)` assertion is designed to. `_MERGED_UNCHAINED` (a real,
    non-chain-bearing opening prompt prepended to that same merge) is the fixture that actually
    fires it.

    **Trigger-table structural gate ([dev-env#696](https://github.com/brownm09/dev-env/issues/696)).**
    Each trigger's identity used to live in five hand-synchronized sites in `main()` — the
    `_TRIGGERS` tuple, its pre-filter clause, the evaluate block's skip-default, the
    sentinel-marking loop's `fired` test, and the message-building block — and two of them
    disagreed on shape: a `(None, False)` skip-default and an `is not None` fired test for
    triggers 1/2, against `(False, False)` and bare truthiness for the rest. Nothing failed when
    they drifted. A `_TriggerSpec` table now holds one row per trigger, and five tests pin the
    invariants it exists to guarantee: `_TRIGGERS` **derives** from `_TRIGGER_SPECS` (with distinct
    keys — two triggers sharing a sentinel suffix would make each silently resolve the other's
    condition); every evaluator returns `(None, False)` on an empty transcript, so the uniform
    `(payload, resolved)` contract cannot be half-adopted; every formatter takes exactly one
    payload argument and returns ASCII; **exactly one** trigger is advisory, since
    `emit_advisory` is `NoReturn` and a second non-blocking spec would silently make
    "at most one advisory per Stop" a real limitation rather than a theoretical one; and each
    pre-filter admits every transcript its own evaluator fires on — the pre-filter exists to skip
    the parse, so a clause narrower than its evaluator would silently drop a real violation.
    `blocking` now decides both the emission channel and *where* the sentinel is marked, which is
    what makes trigger 4's formerly hand-written exclusion principled: advisory triggers mark
    FIRED at the point of emission, so a co-firing blocking trigger's early `exit(2)` cannot
    permanently silence a condition [ADR-109](adr/109-tile-gate-deferral-question-trigger.md)
    promises can resurface on a later Stop (pinned separately by the pre-existing
    `test_e2e_deferral_advisory_resurfaces_after_blocking_trigger_resolves` regression test).
    The three evaluators whose payload changed (`evaluate_tile_table`, `evaluate_tile_shard`,
    `evaluate_deferral`) had their **non-firing** assertions updated `is False` -> `is None`;
    every "fires" assertion was left untouched, which is what makes the unchanged suite evidence
    the refactor was behavior-preserving.

    **Trigger 3b (tile spawned without its shard).** `tile_shard_write_present` is pinned across
    all three evidence sources, and the third is the one that matters: a `Write` `file_path`, a
    Bash `command`, **and Bash tool output**. That last case has its own test with a comment
    explaining why it is not belt-and-braces — the documented write recipe uses a serializer
    *script*, so a multi-tile session runs one `py -3 <script>` whose command text contains no
    `tiles/` path at all and whose shard paths appear only in stdout (observed live: three shards,
    one call, in the session that shipped the reader). An input-only scan would false-block a
    compliant session. Also pinned: `tiles/index.json` and `open-prs/<N>.json` are **not**
    shard-write evidence (the filename is the issue key, and the sibling directory is a different
    shard kind); `evaluate_tile_shard`'s fire / resolved-by-shard / resolved-by-skip-override /
    no-spawn-is-a-no-op quadrant; that enumeration *text* alone does not satisfy it (only a real
    write does, mirroring trigger 3's asymmetry); and that triggers 3 and 3b are **independent** —
    a session that spawns, tables, but writes no shard resolves 3 while 3b still fires, because
    they guard different losses (the table tells the user a tile exists; the shard is what lets
    the tile be re-spawned once the chip dies). `format_shard_reminder` is asserted ASCII (cp1252
    stderr) and to name the path shape, the target-project rule, the never-`echo` warning, and the
    escape hatch.

    **Adding trigger 3b turned nine previously-green end-to-end fixtures red, correctly** — each
    spawned a tile and wrote no shard, which is now precisely the violation. They were fixed by
    making the fixtures *compliant* (adding a shard write via the shared `_asst_shard_write`
    helper), never by weakening an assertion; `test_e2e_fully_compliant_session_...` now asserts
    all five blocking sentinels rather than four (a sixth, trigger 5's `workstream-` sentinel,
    is set here via the unreadable-prompt path rather than the spawn -- see its own comment and
    Trigger 5's paragraph below for why that fixture can't exercise the real resolution path).
    Treat that helper's docstring as the record of why every compliant fixture in the file needs
    one.
    Pure-helper tests exercise the detection/decision core offline (no stdin, network, gh, or disk):
    `session_merged_prs` across all three merge paths — a `gh pr merge` success marker, a
    `gh api .../pulls/N/merge` with `"merged":true`, and the auto-merge case (a `--auto` enqueue or a
    `gh pr create`, then a later `gh pr view` MERGED state, correlated with a PR the session acted on) — plus the
    non-matches that must NOT count: a `gh pr view` MERGED for a PR the session never acted on (an
    unrelated old PR merely inspected), a queued `--auto` alone with no MERGED confirmation, a
    `gh pr merge --help` (no marker, no PR — dev-env#485 shape), and a `gh pr merge` mentioned only
    inside a heredoc body or `$()` subshell (the dev-env#499 `split_top_level` anchoring class);
    `enumeration_recorded` (a `spawn_task` tool call; the prescribed "Follow-ups considered" /
    "-> not tiled, because" / "-> tiled" text, both ASCII `->` and Unicode `→`) INCLUDING the
    bare-"no follow-ups" rejection that is the lifting-logbook#700 skip; `skip_override` (a genuine
    user "skip tiles" / "no tiles" / "don't spawn tiles", and that the phrase inside a `tool_result`
    does NOT waive); the `evaluate()` composition (fire / resolved / no-op, lowest-PR determinism);
    `iter_bash_calls` id-pairing (parallel calls don't cross); and the reminder's ASCII/cp1252
    encodability. It also pins the PR #604 review regressions: the observed PR number preferring the JSON
    `"number"` (A1), that a compact-summary / `isMeta` record restating "skip tiles" does NOT waive the
    gate (A2), that malformed / non-dict records neither raise nor silently disable it (A3), and that the
    auto-merge correlation is `(repo, number)`-aware so a same-numbered PR in another repo does not
    false-fire (A4). `_target_pr`'s own bare positional-number fallback now runs against a
    `mask_quoted_spans`-masked copy of its input (dev-env#650, ADR-050 Amendment 19), so a
    `--subject`/`--body` value containing a decoy number can't be mistaken for the real target PR
    number — covered by direct tests (its own `_PR_URL_RE` check deliberately stays unmasked, an
    already-documented out-of-scope gap) plus an integration-level `session_merged_prs` case via the
    auto-merge acted-on/observed correlation path. A behavioral layer drives the real hook end-to-end over stdin via subprocess against
    a synthetic transcript, with HOME/USERPROFILE pointed at a temp dir so the per-trigger sentinels
    (ADR-097) are isolated: pins merged-no-enum -> exit 2 with the reason on stderr and empty stdout,
    merged+enum and no-merge -> exit 0, the `stop_hook_active` loop guard -> exit 0, and that the
    merged-PR trigger's own sentinel suppresses a second fire of THAT trigger. `main()`'s
    stdin/sentinel plumbing beyond the end-to-end runs is not separately unit-tested (pure-helper
    convention). The transcript-record readers
    (`load_records` / `_parse_records` / `iter_bash_calls` / `_result_text` / `_content_items`) now
    live in `_hookutil` ([ADR-090](adr/090-shared-transcript-readers-hookutil.md)) — the gate
    imports the three it uses (`_content_items`, `_parse_records`, and the shared `iter_bash_calls`,
    aliased) and wraps the last in a thin 2-tuple adapter (it never needs `cwd`), so
    `session_merged_prs` and these tests are unchanged by that extraction.

    **REST-merge detection now converges on `_hookio`'s shared primitives (dev-env#992, ADR-050
    Amendment 24).** `session_merged_prs`'s `gh api .../pulls/N/merge` branch used to gate on its
    own local `_GH_API_STMT_RE` (any `gh api` verb, no method-flag check) and `_MERGED_TRUE_RE`;
    ADR-050 Amendment 23 deliberately left this unconverged with `_hookio.is_rest_merge_command`/
    `output_has_rest_merge_marker` (which additionally require a same-segment `-X PUT`/`--method
    PUT` flag) as a named follow-up rather than a snap judgment. The audit found the looser check
    had no offsetting benefit — GitHub's read-only "check if merged" GET variant of the same path
    returns 204/404, never the `"merged":true` body the PUT response uniquely carries — so
    `session_merged_prs` now calls `is_rest_merge_command(command) and
    output_has_rest_merge_marker(output)` directly; its own `_GH_API_STMT_RE`/`_MERGED_TRUE_RE` are
    deleted. `_PULLS_MERGE_PATH_RE` stays local and capturing (`_hookio`'s own copy is deliberately
    non-capturing, since nothing there needs the PR number) — it now runs only to extract the
    number after `is_rest_merge_command` has already confirmed a genuine invocation.
    `test_gh_api_merge_detected`'s fixture already used `-X PUT`, so this tightening changed no
    existing test's expected outcome. A new regression test,
    `test_gh_api_get_no_put_flag_not_merged`, pins the negative case at THIS file's own
    integration level (not just `_hookio`'s primitive-level
    `test_is_rest_merge_command_get_method_not_matched`): a `gh api .../pulls/N/merge` call with
    no `-X PUT`/`--method PUT` flag — gh's default verb is GET, GitHub's own documented read-only
    "check if merged" endpoint — must not add a PR to `session_merged_prs`'s merged set, even
    against a synthetic `"merged":true` output (the real GET endpoint never returns that body —
    204/404 only — so the test pins that the METHOD check gates this branch, not just the output
    shape).

    The dangling-created-issue trigger (ADR-092) adds its own pure-helper coverage, fully independent
    of the merged-PR path above: `session_created_issues` (issue-number/repo extraction from a
    `gh issue create`'s output URL; that `gh issue create --help` yields nothing, since `--help`
    prints no issue URL — the same false-positive shape dev-env#636/ADR-050 Amendment 16 closes for
    `post-tool-use.py`, naturally inert here rather than needing its own guard; heredoc-anchoring).
    `session_resolved_issue_numbers` across GitHub's three documented auto-close keyword stems
    (Close/Fix/Resolve, present and past tense, case-insensitive —
    [GitHub's linking-a-pull-request-to-an-issue doc](https://docs.github.com/en/issues/tracking-your-work-with-issues/administering-issues/linking-a-pull-request-to-an-issue)),
    scoped to each `gh pr create` / `gh pr edit` segment's own text (including its heredoc body, this
    repo's own `--body "$(cat <<'EOF' ...)"` idiom) so an unrelated Closes-style mention on a different
    chained segment can't leak in; that a Closes-keyword mention in a PR that never merged does NOT
    resolve the issue (no auto-close without a merge); `gh pr edit <N>`'s Closes keyword resolving a
    PR merged this session (the "attach the keyword after creation" flow, both bare-number and
    PR-URL target forms); and explicit `gh issue close N` resolution, **including the URL form**
    (`gh issue close <url>` — the bare-positional-only lookup originally missed this, since a URL's
    issue number is preceded by `/`, never whitespace; review of PR #639, confirmed independently by
    two reviewers). `_closed_issue_number`'s own bare positional-number fallback (the same compiled
    `_POS_NUM_RE` object `_target_pr` uses) now runs against a `mask_quoted_spans`-masked copy of its
    input too (dev-env#650, ADR-050 Amendment 19 — found by grepping this file for the pattern, not
    named in the issue itself), covered by direct tests plus an integration-level
    `session_resolved_issue_numbers` case. `session_unresolved_created_issues` (created minus resolved) and
    `evaluate_issues()`'s full composition (fire / enum-resolved / skip-resolved / no-issue no-op /
    **created-and-resolved-with-no-enum-needed also sets the sentinel** (review of PR #639 — distinct
    from "nothing created," else a create-then-close session with no merge anywhere never sets the
    sentinel and re-pays the full scan every subsequent turn) / lowest-issue-number determinism / the
    shared #700 bare-assertion rejection) mirror `evaluate()`'s exact shape as a fully independent
    sibling — zero modification to `evaluate()` or any of its 39 pre-existing tests, all of which pass
    unmodified against the extended file. Also covers `format_issue_reminder` (cp1252-encodability)
    and the combined-trigger cases: a merged PR and a dangling issue in the same session fire
    independently when unenumerated, and one recorded enumeration satisfies both. The behavioral layer
    gains seven end-to-end subprocess cases mirroring the merged-PR e2e pattern exactly: dangling
    blocks on stderr; enum, skip-override, explicit-close, and merge-resolution each allow; a combined
    merged-PR-plus-dangling-issue session emits both reminders in one exit-2 write; and the sentinel
    suppresses a second fire. The pre-filter also reuses the real `_ISSUE_CREATE_STMT_RE` detection
    regex (`.search()`) rather than a hand-written substring, so it can't drift from what the detector
    actually matches (a literal single-space `"issue create"` check would miss a tab/multi-space
    invocation — review of PR #639, confirmed independently by two reviewers).

    The tiles-spawned-without-a-table trigger (ADR-094 addendum, dev-env#656) adds a third fully
    independent pure-helper suite, mirroring the shape of the two above: `session_spawned_tiles`
    (a real `spawn_task` tool_use vs. none) and `table_marker_present` (the line-anchored
    `^#{1,6}\s*tiles\s+spawned\s+this\s+session` heading regex — case- and heading-level-insensitive,
    but requires the marker to start its own line so a mid-sentence mention of the phrase, or the
    same text merely echoed inside a user/tool_result record, does not false-satisfy it — only
    `assistant` `text` items are scanned). `evaluate_tile_table`'s composition (fire / resolved-by-marker /
    resolved-by-skip / no-op-without-a-spawn) and `format_table_reminder` (cp1252-encodability) mirror
    `evaluate`/`evaluate_issues`'s existing shape as a third sibling. Also pins the key interaction this
    trigger introduces: a spawned tile satisfies `enumeration_recorded` and so silently resolves
    triggers (1)/(2), but does **not** by itself satisfy trigger (3) — a session that merges a PR,
    spawns a tile, and never emits the table sees (1) resolve while (3) still fires; the reverse (a
    merged PR with no spawn at all) leaves trigger (3) a no-op, since there is nothing to table. The
    pre-filter gains a third OR-branch: a bare substring check for `"spawn_task"` (deliberately not
    `scan_top_level`-anchored, since it is a pre-filter substring check on JSON-recorded tool-call
    data, not a command-shape check). Matches `_SPAWN_TASK_RE`'s own deliberately namespace-agnostic
    "any namespacing hits" philosophy rather than the exact fully-qualified tool name
    `mcp__ccd_session__spawn_task` an earlier version hardcoded — that narrower check was a STRICT
    SUBSET of what the real detector (`session_spawned_tiles`, which `enumeration_recorded` now also
    delegates to — dev-env#674 review) can match, so a spawn recorded under any other MCP namespace
    would satisfy the detector but be silently skipped by the pre-filter, defeating the detector's own
    namespace-robustness (empirically not currently triggerable — all recorded spawns use the standard
    prefix — but a real, fixable soundness gap independently flagged by two review passes). The bare
    substring costs a few extra full-transcript reparses in sessions that merely mention "spawn_task"
    in prose (empirically ~8x in one real no-tile transcript) — a bounded, accepted perf cost matching
    the pre-existing "merged" pre-filter branch's own tradeoff. A dedicated regression test spawns a
    tile under a fabricated non-standard namespace and confirms both the pure detector and the full
    end-to-end hook still catch it. The behavioral layer gains six end-to-end subprocess cases mirroring
    the existing pattern: spawn-with-no-table blocks on stderr naming the exact heading; spawn-with-table
    and spawn-with-skip each allow; a combined merged-PR + dangling-issue + spawn session (no table)
    blocks naming **only** the table trigger (the spawn silently resolves the other two); the sentinel
    suppresses a second fire; and the other-namespace spawn still blocks. Two **pre-existing** e2e tests
    (`test_e2e_merged_with_enum_allows`, `test_e2e_dangling_issue_with_enum_allows`) were extended to
    also emit the table heading alongside their bare `spawn_task` tile, since a bare spawn alone no
    longer reaches exit 0 once trigger (3) exists — their original intent (proving triggers (1)/(2)
    resolve on enumeration) is preserved by making the session genuinely fully compliant rather than by
    weakening the new trigger.

    **Per-trigger sentinels** ([ADR-097](adr/097-per-trigger-tile-gate-sentinels.md); dev-env#677)
    replace the single sentinel all three triggers previously shared: before this fix, whichever
    trigger fired or resolved FIRST suppressed evaluating the other two for the rest of the session,
    including one whose own condition (e.g. a tile spawned in a later, separate turn) hadn't even
    happened yet when the sentinel was set — found during the PR #674 review that landed trigger (3).
    `main()` now checks three independent sentinel files (`-pr-`/`-issue-`/`-table-` suffixes on the
    same `SENTINEL_PREFIX`) and only skips reading the transcript at all when **all three** are
    already set; otherwise it evaluates only the still-open triggers, marking each independently. The
    cheap pre-filter (the `"merged"` / `gh issue create` / `spawn_task` substring/regex check, run
    after the transcript is read but before the full JSON parse) is likewise gated per trigger — a
    review pass on this PR found that an unqualified combined check would force a full reparse on
    every remaining Stop of the session once trigger 1 had ever fired, since `"merged"` never
    disappears from a transcript once written; each clause is now `already_done[trigger] or <original
    check>`, restoring the parse-skipping fast path the instant every trigger with a live signal in the
    transcript is either resolved or genuinely absent. No pure evaluator changed, so all 112
    pre-existing tests (including the three "sentinel suppresses a second fire" e2e tests, traced by
    hand) pass **unmodified**. Four new tests cover the fix directly: a two-turn simulation reproducing
    the dev-env#677 bug itself (trigger 1 fires in turn 1; a tile spawned with no table in turn 2 must
    still fire trigger 3 — it would wrongly stay silent under the pre-fix code); that a partial
    (merge-only) session sets ONLY the `pr-` sentinel file on disk, not `issue-`/`table-`; that a
    fully-compliant session sets all three sentinel files and a second Stop with the same transcript
    stays allowed; and a three-turn sequence proving trigger 1's stale `"merged"` text does not block
    detection of trigger 3 arising two turns later.

    **A fourth trigger, deferral-question** ([ADR-109](adr/109-tile-gate-deferral-question-trigger.md);
    dev-env#772), catches a session asking the user a scheduling/permission question about a known
    follow-up instead of tiling it (e.g. "let me know if you want me to start it now") — the motivating
    incident was the next PR in a multi-PR initiative (ADR-059) asked about instead of tiled, even
    though the plain-language tile-now rule already existed and other genuine follow-ups WERE correctly
    tiled in that same turn. That last detail is exactly why `evaluate_deferral` deliberately does NOT
    accept `enumeration_recorded` as resolution the way triggers 1/2 do — only `skip_override` — since
    the first draft, which did reuse `enumeration_recorded`, would have been silently resolved by those
    unrelated tiles and never fired for the incident it exists to catch (walked through by hand against
    the real incident, not caught by `/review`; see the ADR's own "rejected first draft" section). Also
    unlike triggers 1-3, this one is a bounded natural-language phrase match
    (`_DEFERRAL_QUESTION_RES`), not an objectively verifiable fact, so a fire here does NOT block via
    exit 2 — it rides `_hookout.emit_advisory("Stop", ..., audience="user")` (a systemMessage, exit 0),
    and is silently skipped in favor of the harder block whenever a blocking trigger ALSO fires in the
    same turn (only one exit code exists per invocation). 19 initial tests: phrase detection (including
    that an unrelated design question like "should I use approach A or B" does NOT match, and that a user
    record / tool_result containing the phrase is correctly ignored — assistant-text-only scope);
    `evaluate_deferral`'s composition, including the regression pin for the rejected first draft (an
    unrelated `spawn_task` elsewhere in the session must NOT resolve this trigger); and 5 e2e cases
    covering the motivating-incident shape end-to-end (exit 0 + systemMessage), the
    blocking-trigger-wins precedence case, a clean session emitting no systemMessage at all, the
    "should i" phrasing after an issue-create, and sentinel suppression. Also sharpens the
    command-keyed `post-merge-tile-checkpoint.py`'s existing blocking reminder (ADR-060) to explicitly
    name this same anti-pattern — that hook's own test file only exercises its merge-detection
    predicate, not message text, so no test change was needed there.

    **`/review` on PR #776 found 3 findings, all fixed, +2 more tests (137 total)** — see the ADR's own
    "Review hardening" section for full detail. The headline one: two independent subagents both caught
    that the shared sentinel-marking loop set trigger 4's FIRED sentinel whenever `fire_defer` was true,
    even on a turn where a co-firing blocking trigger (1-3) preempted the advisory via an early
    `sys.exit(2)` — silently and permanently suppressing the advisory for the rest of the session, the
    opposite of what this ADR and the module docstring explicitly promise. Fixed by marking trigger 4's
    FIRED sentinel only at its actual point of emission (unreachable when a blocking trigger fired first),
    not in the shared pre-emission loop. Also fixed: a dead regex-alternation branch (`_DEFERRAL_QUESTION_RES[0]`
    required an unnatural space before the apostrophe in "'d like", so the real contraction "you'd like" —
    one of the two phrasings the ADR documents as targeted — never matched); and the pre-filter's 4th
    clause forcing a full reparse on every Stop in ANY session containing the common phrases "should i "/
    "want me to", regardless of whether a merge or issue-create ever happened (fixed by adding the same
    scoping check `evaluate_deferral` itself already requires — a safe superset, confirmed no dedicated
    test needed since it's a pure internal-optimization with no externally observable behavior change).

    ```bash
    py -3 claude/scripts/tests/test_stop_tile_enumeration_gate.py
    ```

    **`start_session`** (dev-env#1298): the app replaced `spawn_task`, the older name that most
    of this item still uses and the gate still reads for older transcripts. `_START_SESSION_DECISIONS`
    states what each way a call can end counts as, and pins it through triggers 1, 2, 3, 3b and 5:
    only a proposal card is a tile. `_CARD_LIFE_DECISIONS` does the same for what follows a card:
    `dismiss_task` withdraws it, and a `proposal_id` start turns it into a started session, both
    matched on the `task_id` in the proposal's result. The fixtures' result text is taken from
    recorded transcripts, because a refusal can come back with no error flag ("Nothing was
    proposed"). See
    [Detail: Tiles](REFERENCE.md#detail-tiles).

    **Two detection misses** (dev-env#1054). A bare `MERGED` line, which `gh pr view -q .state`
    prints, and gh's non-tty `state:\tMERGED` both count as an observed merge (dev-env#1029); a
    `MERGED` mid-line, or one for a PR the session never acted on, does not. And a `gh pr create`
    split across backslash line continuations still has its heredoc body's Closes keyword read:
    `_join_continuations` rejoins the segments `split_top_level` leaves apart, while a separate
    `&&` statement still doesn't leak in (dev-env#989). The same join lets a PR URL, `--repo` or
    number on a continued line of `gh pr view`, `gh pr edit` or `gh issue close` be read (review
    of PR #1553). The fixtures are the two recorded incidents' command shapes.

49. **setup-link-loop test** — required when changing `setup.sh`'s link arrays
    (`CLAUDE_FILE_LINKS` / `CLAUDE_DIR_LINKS` / `CLAUDE_JUNCTION_LINKS` / `HOME_LINKS`), its
    `link_claude_windows()` / `link_claude_unix()` functions, its backup/restore path
    (`prepare_link_target`, `restore_setup_backup` and its helpers, `set_hooks_path`, the
    settings.json capture in `seed_claude_settings`), its Windows preflight (`preflight_windows`,
    `symlink_probe`, `cmd_safe_path`), `win_cmd`, or its dispatch guard.
    Sources `setup.sh` unmodified — the dispatch at the bottom runs only when the file is
    executed, never when it's sourced (scenario 11), so sourcing only defines functions/arrays.
    Nothing touches a real `~/.claude` or the real global git config. Scenarios run four at a
    time through `_cases.sh` (dev-env#1664).

    Scenarios 1–3 exercise the extracted link functions with `win_link`/`ln` stubbed to a call
    log, so they need no Administrator/Developer Mode privilege: they pin the four link arrays
    (`CLAUDE.md`; `scripts`, `skills`, `hooks`, `templates`; the `routines` junction; `~/bin`)
    against [ADR-003](adr/003-config-in-version-control.md)'s table, and that
    `link_claude_windows()` / `link_claude_unix()` each call their link primitive for exactly
    those 7 targets in order, with the settings seed between them
    ([ADR-139](adr/139-machine-local-settings-with-shared-source-sync.md)), against a real
    throwaway `$HOME` — so the unstubbed `mkdir -p` calls are verified for real too.

    Scenarios 4–15 ([dev-env#1114](https://github.com/brownm09/dev-env/issues/1114)) run
    `setup.sh`'s functions for real in a throwaway `$HOME`, building directory links as
    junctions on Windows (no privilege needed) and symlinks elsewhere.

    - **Scenario 4 (`prepare_link_target`):** proceeds on an empty target without creating a
      backup directory, and moves a real file or directory into `~/.claude/backups/setup-<ts>/`
      with its contents intact. A link already pointing at the target is removed without a
      record; one pointing anywhere else (compared by identity, `-ef`) is recorded as
      `<name>.link`, announced and removed. Neither link's target is touched. An existing
      backup of the same name is never overwritten: the item stays put and the call fails.
    - **Scenario 5 (`restore_setup_backup`):** copies the originals back over setup's links and
      recreates the recorded link, leaving the repo target and the backup untouched and no
      staging directory behind. A second run converges ("Already restored", exit 0); a different
      item in the way is reported and never overwritten (exit 1); `~/.claude/backups` itself and
      an empty directory are refused before anything changes.
    - **Scenario 6 (`set_hooks_path`):** with global git config redirected to a temp file
      (`GIT_CONFIG_GLOBAL`, the system file ignored via `GIT_CONFIG_NOSYSTEM`), it saves a
      different prior value and saves nothing when the value is already its own. An unset prior
      value is recorded as unset, and `--restore` unsets it again. The value is stored in `C:/`
      form even with `MSYS_NO_PATHCONV` exported.
    - **Scenario 7 (`same_path`):** one directory reached through its 8.3 short and long
      spellings is the same path, and its parent is not. A volume without 8.3 names — CI's
      `D:\a\_temp` — is a skip, not a pass.
    - **Scenario 8 (`win_cmd`):** runs `echo` through `cmd.exe` and requires its output, not
      cmd's interactive banner. It then creates a junction under a directory whose name
      contains a space, requiring `mklink` to receive both paths intact.
    - **Scenario 9 (`symlink_probe`):** creates and removes a real directory symlink, leaving
      nothing behind (a skip when the shell lacks the right); with `mklink` refused, it fails
      and shows mklink's own message.
    - **Scenario 10 (`cmd_safe_path`):** calibrated on three paths that must pass (a space,
      parentheses, the usual clone) and seven that must not (`& ^ % ! , ; =`).
    - **Scenario 11 (dispatch guard):** `bash -c 'source "$0" …' setup.sh` — the shape that ran
      a full setup under the old `BASH_SOURCE == $0` guard — only sources it. Harmless if the
      guard regresses: the dispatch would try to restore a nonexistent directory and fail.
    - **Scenario 12 (HOME guard):** a `HOME` that isn't the Windows profile is refused, while one
      directory spelled `/c/…` and `C:\…` passes. (Hooks written for another home are withheld
      by the settings sync itself — ADR-148's `hooks_guard`, item 98 — so setup has no guard of
      its own for them.)
    - **Scenario 13 (`win_link` failure):** a refused `mklink` stops with an error naming the
      link, mklink's reason, the backup directory and the `--restore` command, with the
      original safe in the backup.
    - **Scenario 14 (settings capture):** a `settings.json` the seed changed is captured first;
      a seed that changes nothing captures nothing and leaves no temp file; `--restore` puts the
      captured one back after saving the current one.
    - **Scenario 15 (nested links):** a junction inside a backed-up directory comes back as a
      link still reaching its source (a skip when the shell can't create symlinks).

    **Fixture guarantee.** Every link fixture is asserted to exist before its case runs.
    `make_dir_link` prints a `FIXTURE:` line and fails when no link is there afterwards — what
    mklink said, whether the path exists, and the volume's filesystem — so no case can pass on a
    fixture that was never built. It creates links through `setup.sh`'s own `win_cmd`. A case
    that can't run on this machine prints `skipped:` and counts as skipped, never as passed —
    lowercase, because the runner reads a leading `SKIP:` as a whole-file skip.

    **CI history.** The PR's first two CI runs failed with local runs green, and both guesses at
    the cause were wrong: 8.3 short names, then runtimes reporting link targets differently. The
    fixture assertion then showed the real cause. On Git for Windows 2.55 (CI) a bare
    `cmd.exe /c "mklink ..."` from Git Bash loses its `/c` to argument path conversion, so
    cmd.exe starts an interactive shell, prints its banner, and runs nothing. No junction was
    ever created: the "correct link" case failed for want of a link, and the "stale link" case
    passed vacuously. `setup.sh` itself had the same bug — it could create no link at all on a
    current Git for Windows. It now runs every `cmd.exe` call through `win_cmd`, with conversion
    off.

    A fourth run exposed a second layer. A single pre-quoted command string
    (`"mklink /J \"...\" \"...\""`) has its embedded quotes escaped as `\"` by 2.55, which
    cmd.exe rejects: "The filename, directory name, or volume label syntax is incorrect."
    `win_cmd` now takes each argument separately and lets the runtime quote the ones that hold
    a space. Scenario 8 pins both layers.

    Removing and recreating setup's own links, adopted along the way, stayed: it is simpler than
    judging whether a link is already correct, and it is what `setup.sh` did before this PR. A
    link pointing anywhere else is now recorded first (scenario 4).

    **Review round.** The PR's review found that `--restore` couldn't return to the captured
    state (an unset `core.hooksPath`, a link into a dotfiles repo, nested links, a partial copy),
    that sourcing the file could run it, and that the Developer Mode gate inferred the privilege
    from the registry — a probe that had failed silently under Git Bash (an MSYS-mangled
    `reg.exe /v` switch, found by a sandboxed end-to-end run) — instead of testing it.
    Scenarios 4–6 and 9–15 pin the fixes. `setup_windows()` itself stays out of scope
    ([dev-env#614](https://github.com/brownm09/dev-env/issues/614)): it only sequences these
    functions, and the whole script was run end-to-end in a sandboxed
    `HOME`/`USERPROFILE`/`GIT_CONFIG_GLOBAL` — first run, idempotent re-run, and restore.

    ```bash
    bash claude/scripts/tests/test-setup-link-loop.sh
    ```

50. **journal-stop-check test** — required when changing `claude/scripts/journal-stop-check.py`.
    Check 0 (leftover journal edit, dev-env#1699) is covered by `test_journal_leftover_edits.py`,
    which runs this hook end to end; run it too when changing Check 0.
    Three layers, mirroring this hook family's split ([ADR-091](adr/091-journal-stop-check-archive-reminder-blocking.md);
    dev-env#622, dev-env#980). Pure/fixture-helper tests exercise the changed surface offline: `archive_reminder_message()`
    is ASCII/cp1252-encodable (so the exit-2 stderr text cannot vanish under Claude Code's cp1252
    hook-output pipe on Windows — mirroring items 18/40) and names the `ccd_session_mgmt__archive_session`
    MCP tool + the `list_sessions` lookup, and (dev-env#1516, ADR-091 Amendment 6) names all six session
    archive criteria, links `detail-session-archive` and no longer says "archive this session now";
    `parse_stop_hook_active()` returns True only when the payload
    sets the flag and False on false / missing / empty / malformed / non-dict stdin (so a parse hiccup
    never suppresses a genuine first Stop); `parse_session_id()` mirrors that same tolerant-parsing shape
    for the payload's `session_id` field (dev-env#980, ADR-091 Amendment 2); and
    `consume_stub_pushed_sentinel(session_id, sentinel=tmp, scratch=tmp)` returns the reminder and deletes
    a present flag (the consume-on-read one-shot guard for the exit-2 block) when an explicit `sentinel`
    override is given, returns None on a second read, and None on an absent flag — with no override,
    the sentinel path is derived from `session_id` via the injectable `scratch` param (not a monkeypatch
    of `_hookutil.SCRATCH`), and a falsy or `_SAFE_SESSION_ID`-rejected `session_id` (anything outside
    `[A-Za-z0-9_-]`, guarding the path-traversal surface a session_id-derived `unlink()` target otherwise
    opens — dev-env#980 review finding) returns None without touching the filesystem. A cross-module
    parity test asserts this file's `SENTINEL_PREFIX` literal equals `stub-push-archive-reminder.py`'s —
    nothing else would catch the two drifting apart, which would silently and totally kill the archive
    mechanism (dev-env#980 review finding). A behavioral layer drives the real hook end-to-end over stdin
    via subprocess with HOME/USERPROFILE pointed at a temp dir (the per-session sentinel isolated from
    the real `~/.claude/scratch`, mirroring item 48): a present flag under the payload's OWN `session_id` +
    `stop_hook_active:false` blocks the stop (exit 2, reminder on **stderr**, **empty stdout** — Claude
    Code shows a Stop hook's stderr on exit 2, not stdout) and consumes the flag; no flag exits 0
    (advisory path, fail-closed against the tmp journal repo); a no-flag run with a *planted* stale
    (uncomposed, pre-today) stub in the tmp journal repo delivers the Checks 2-3 advisory as a
    `{"systemMessage": ...}` JSON object on **stdout** (exit 0) with empty stderr — the re-pin of the
    corrected non-blocking channel (dev-env#740, [ADR-103](adr/103-shared-hookout-emitter.md): a Stop
    hook's exit-0 stdout is invisible, so the former plain-`print()` surfaced nothing, and Checks 2-3 now
    ride the `_hookout` systemMessage channel); a present flag under the OWN session_id +
    `stop_hook_active:true` exits 0 (loop guard, no re-block) and **preserves** the flag (never consumed
    without delivery); a flag planted under a DIFFERENT session_id than the payload's own -> exit 0, no
    block, the other session's flag left untouched (the direct dev-env#980 regression case); and a
    payload carrying no `session_id` at all -> exit 0 regardless of what flags exist on disk. `main()`'s
    advisory branches (stale-draft / unmerged-branch) shell out to git and are not
    separately unit-tested (pure-helper convention) — the end-to-end runs exercise their fail-closed path
    and, with the planted stub, the systemMessage delivery.

    dev-env#1221 pins that the hook deletes no journal file. A real git fixture repo holds one untracked pre-today
    artifact, first a `*.stub.md` and then a `*_draft.md`, and asserts `git status` reports it as `??` so
    the case cannot pass vacuously. After the end-to-end run the file must still exist, the advisory must
    name its path after `Stale draft artifact:`, and `Removed orphaned draft` must not appear. Both cases
    failed before the fix, which deleted any stale artifact git reported as untracked.

    dev-env#628 pins that the unmerged-branch advisory makes no network call. A real git fixture repo has an
    unresolvable `origin` (`*.invalid`, RFC 6761) and local `refs/remotes/origin/draft/*` refs for an
    uncomposed date, a date composed on `origin/main`, and today. `unmerged_draft_branches()` is called
    in-process with `subprocess.run` wrapped to record every git command. It must return only the uncomposed
    date and issue no `ls-remote`/`fetch`/`pull`. An end-to-end run against the same fixture must still
    deliver the `Unmerged draft branch(es)` systemMessage. Both tests fail against the former live
    `git ls-remote` implementation.

    dev-env#1165 pins that `composed_project_dates_on_main()` runs its `git ls-tree origin/main` at most
    once per hook invocation. Against the same fixture, `stale_draft_artifacts()` then
    `unmerged_draft_branches()` are called in-process (the order `main()` uses) with `subprocess.run`
    recorded, and exactly one `ls-tree` must appear while the composed-date filter still applies. The
    reader is `functools.lru_cache`-memoized like its twin in `new-day-journal-check.py`; a cache
    persists across tests in one process, so both fixture tests call `cache_clear()` before and after.
    The test fails against the former uncached reader (two `ls-tree` calls).

    dev-env#1209 pins, with `subprocess.run` stubbed, that `composed_project_dates_on_main()` counts
    only a journal directly in `sessions/<project>/`, so a report, retro or memory audit never marks its
    project and date composed. Item 81 pins the same rule for the twin in `new-day-journal-check.py`.

    dev-env#1002 (ADR-091 Amendment 3) adds a fourth pure-helper group and end-to-end cases addressing
    the archive reminder's own blind spot: it previously fired unconditionally even when the session's
    own transcript showed other approved, unfinished work. A `/review` pass on the closing PR (#1009)
    independently verified the initial implementation against real transcript data before merge and found
    it targeted the wrong tool name entirely and missed most real backgrounded-agent completions — see
    ADR-091 Amendment 3's "Correction during `/review` before merge" section for the full incident; the
    coverage below describes the corrected, shipped implementation. `pending_task_count()` scans
    non-`isSidechain` assistant records for `TaskCreate` and `TaskUpdate` tool_use calls — NOT `TodoWrite`,
    which does not exist in this harness at all (confirmed live: 0 occurrences across every transcript on
    the machine). A `TaskCreate` call's assigned task id isn't in its own `input`; it's resolved via the
    paired tool_result's `"Task #N created successfully"` text. State folds across the whole call sequence
    (create defaults a task to `"pending"`; each `TaskUpdate` mutates one task's status by id) rather than
    reading the last call alone, since `TaskCreate`/`TaskUpdate` don't share `TodoWrite`'s single-artifact
    "last call replaces the list" property. Counts only `"pending"`/`"in_progress"`; never raises on
    malformed records mixed in. `open_background_agent_count()` collects the tool_use `id` of every
    non-`isSidechain` `Agent` call whose `input.run_in_background` is NOT explicitly `False` (`True` or
    omitted both count — an omitted flag is the documented default for a top-level spawn per
    `pre-tool-use-nested-agent-background-guard.py`'s own docstring, confirmed live to behave like an
    explicit `true`, not like an explicit `false`) and, for each, checks whether the literal substring
    `<tool-use-id>{id}</tool-use-id>` — the harness's own completion-notification shape for a finished
    background Agent call, confirmed by direct observation — occurs anywhere in the transcript via
    `_notification_texts()`, which scans `type=="user"` text, a `queue-operation` record's `content`, and
    an `attachment` record's `attachment.prompt` (confirmed live: half of all real completion notifications
    in a 600-transcript sample appear ONLY in the latter two record types, never in a `type=="user"`
    record); unresolved ids are counted as still open. Checked per-text-item rather than against one
    joined/flattened haystack, so two unrelated messages can never coincidentally concatenate into a false
    match at their boundary. An explicit `run_in_background: false` call is always 0 regardless of
    notification presence, since it blocks the turn and cannot be in flight by the time Stop fires.
    `format_in_flight_note()` renders both counts (or `""` when both are zero) into one ASCII/cp1252-safe,
    count-derived sentence only — the "`archive_session` requires explicit agreement, never speculative"
    invariant lives unconditionally in `archive_reminder_message()` instead, so it survives every
    detection-miss degrade path rather than vanishing whenever the scan comes up empty.
    `parse_transcript_path()` mirrors `parse_session_id()`'s tolerant-parsing shape for the payload's
    `transcript_path` field. `in_flight_work_note()` is the best-effort orchestrator: it resolves a
    transcript path (the payload's `transcript_path` if it names a real file, else
    `_hookutil.find_transcript(session_id, projects=...)`, else gives up — `find_transcript()` itself now
    validates `session_id` against `[A-Za-z0-9_-]+` before the glob, closing a pre-existing unsanitized-glob
    gap shared with `stop-experiment-verdict-gate.py`), reads its text once, skips the full parse via a
    cheap substring pre-filter (neither `"TaskCreate"`, `"TaskUpdate"`, nor `"Agent"` present ⇒ both
    counts are provably 0, matching every sibling Stop hook's pre-filter-then-parse pattern —
    deliberately the tool name, not the `run_in_background` flag text, since an omitted flag counts as
    backgrounded now but never appears as literal `run_in_background` text) when possible, and returns
    `format_in_flight_note()`'s caveat — or `""` on ANY failure (unresolvable path,
    unreadable/malformed transcript, a forced exception), so a transcript problem degrades to the
    unconditional-invariant base reminder rather than breaking the block. `main()` appends a non-empty note
    to the reminder text (with a single space) before the existing stderr write and `exit(2)` — the
    sentinel consume-on-read, the exit code, and the `stop_hook_active` gating are all unchanged. End-to-end
    cases (via `_run_hook()`'s optional `records=` parameter, which plants a JSONL file under the tmp `home`
    and adds its path as the payload's `transcript_path` only when given — every existing call site is
    unaffected) assert BYTE-EXACT stderr, not loose substring containment: a flag-blocking run whose
    planted transcript shows only a pending task asserts stderr equals the base reminder plus the exact
    task-count phrase; one whose transcript shows an unresolved backgrounded `Agent` call asserts the exact
    agent-count phrase; and — the critical no-false-positive regression case — one whose transcript shows a
    backgrounded `Agent` call WITH a matching completion notification (built from each of the `user`/
    `queue-operation`/`attachment` record shapes) asserts stderr is byte-identical to the unmodified
    `archive_reminder_message()` text, proving a resolved agent never gets flagged as still open. The
    existing no-transcript e2e case (`test_e2e_flag_blocks_on_stderr_and_consumes`) needed no changes:
    `_hookutil.find_transcript` on a session_id with no matching file under a nonexistent
    `~/.claude/projects` returns `None` (a directory glob on a nonexistent path yields nothing rather than
    raising), so `in_flight_work_note()` returns `""` and the reminder is unmodified.

    ```bash
    py -3 claude/scripts/tests/test_journal_stop_check.py
    ```

51. **idle-refresher test** — required when changing `claude/scripts/idle-refresher.py`. Twenty-five
    cases. Most exercise the pure helpers offline (no stdin, network, gh, or disk, matching item 47's
    precedent), and the `main()` tests described at the end run a subprocess against a temp transcript:
    `parse_iso_to_epoch` (the transcript `Z` / `+00:00` / naive / microsecond timestamp forms agree, and
    bad/`None`/non-str input yields `None`); `last_activity_epoch` (anchors on the **last** assistant
    record's timestamp — deliberately not "the last record of any type," which would be the just-submitted
    user prompt appended around submit time and always read as gap ~0 — and returns `None` when no assistant
    turn exists, which doubles as the first-prompt-of-session skip); `compute_gap_seconds`; `should_refresh`
    (the strict-`>` threshold boundary: `== thresh` does not fire, `> thresh` does, `None` never does);
    `load_threshold_minutes` via `tempfile.TemporaryDirectory` (the `idle_refresher_minutes` override
    honored, and the missing-config / absent-key / malformed-JSON fallbacks to the 60-min default);
    `is_automated_prompt` (the XML-prefixed skip, incl. leading whitespace and the lowercase-initial-only
    match); `humanize_gap`; and the ASCII/cp1252-encodability of the injected `additionalContext` cue (per
    `test_posttooluse_inert_advisory.py`'s precedent, so it can't vanish under Claude Code's cp1252-piped
    hook stdout). Since [dev-env#679](https://github.com/brownm09/dev-env/issues/679)
    ([ADR-090 Amendment 1](adr/090-shared-transcript-readers-hookutil.md)),
    `last_activity_epoch` takes an already most-recent-first iterable (no internal `reversed()`) so a live
    caller can feed it a lazy, bounded generator instead of a fully materialized list — the three fixtures
    above are written newest-first accordingly, and a dedicated test
    (`test_last_activity_epoch_consumes_lazily`) proves the laziness itself with a hand-rolled generator
    that raises `AssertionError` if pulled past its first match. `main()`'s stdin plumbing and the live
    transcript read (through the already-tested `_hookutil.iter_records_reverse` / `find_transcript`) were
    left to a manual smoke run at first
    ([ADR-095](adr/095-session-boundary-summaries-and-idle-refresher.md); dev-env#655).

    Since [dev-env#1217](https://github.com/brownm09/dev-env/issues/1217) the cue states the context size
    the return re-caches and suggests `/clear` with a hand-off. `last_context_tokens` is pinned to the
    newest main-thread turn with real usage (a prompt, a synthetic zero-usage turn, malformed usage and a
    sidechain record are skipped), and to `None` when a compaction comes first, since the turn behind it
    carries the larger context it replaced. A read that raises also gives `None`. The cue keeps its
    `/clear` sentence and drops only the size sentence when the size is unknown. End to end, the size
    reaches the stdout JSON with exit 0 and empty stderr, the cue still fires without a size for a record
    with no usage and for a compaction just before the gap, and an automated prompt and garbage stdin
    stay silent with exit 0.

    Since [dev-env#1125](https://github.com/brownm09/dev-env/issues/1125) a `compact_boundary` record
    met before any assistant record anchors the gap, because `/compact` re-appends older records with
    their original timestamps ahead of the boundary. `test_last_activity_anchors_on_compaction` pins the
    issue's shape (boundary first, then stale re-appended turns, then the real last turn), a later turn
    winning over the boundary, and an untimed boundary being skipped. `test_main_no_cue_right_after_compaction`
    runs it end to end: a prompt a minute after the boundary, behind 18-hour-old re-appended records, gets
    no cue. Both fail on the code before the fix (the end-to-end one with the 17-hour cue the issue
    reported). The compacted case of the unknown-size test above keeps an untimed boundary, so it still
    fires.

    ```bash
    py -3 claude/scripts/tests/test_idle_refresher.py
    ```

52. **pre-auto-merge-checkpoint-gate test** — required when changing
    `claude/scripts/pre-auto-merge-checkpoint-gate.py`. Two layers, mirroring this hook family's
    established split ([ADR-083](adr/083-auto-merge-checkpoint-gate.md); dev-env#574). A
    pure-helper Python test exercises the flag-parsing, marker-parsing, freshness-comparison, and
    qualifying-comment-selection logic offline (no disk, no network, no gh): `wants_auto_merge`'s
    shlex-based tokenization of the merge tail — bare `--auto`, `--auto=true`, the falsy
    `--auto=false`/`0`/`no` set (plain and quoted), no `--auto` at all, `--disable-auto` (turns OFF
    a pending auto-merge, never in scope), survival across a `cd`-chain, `--auto` in an earlier
    unrelated chain segment or inside an unrelated flag's value (e.g. `--body`) correctly NOT
    detected, a shell-quoted `--auto` (quotes stripped before `gh` sees argv) still detected — a
    real pre-fix bypass a plain whitespace regex missed — and an unparseable tail (`shlex.split`
    raising on an unterminated quote) defaulting to *wanting* `--auto`, failing toward the stricter
    gate rather than letting an unparseable command through ungated. `_merge_tail` itself (the
    shared tail-extraction `wants_auto_merge` tokenizes) is separately pinned for its dev-env#660 /
    [ADR-050 Amendment 20](adr/050-shared-hookio-sibling-hook-fixes.md) boundary-masking fix:
    the end-boundary search now runs against a `mask_quoted_spans`-masked copy first, so a quoted
    `&&`/`||`/`;`/newline inside a `--subject`/`--body` value (e.g. `--subject "part1 && part2"
    --auto`) no longer truncates the tail before a real trailing `--auto` is seen — one test pins
    the full, untruncated tail and that the trailing `--auto` is now found by direct parse rather
    than the `shlex.split`-`ValueError` fallback it accidentally reached pre-fix; one confirms a
    genuinely real trailing `&&`-chained command still correctly bounds the tail (the fix must not
    simply widen the boundary unconditionally); and one — a review finding on PR #668 — combines a
    quoted decoy separator with a real trailing chain in the same command, pinning that the
    boundary-finder picks the FIRST unmasked separator rather than being shadowed by the earlier
    masked decoy. The `gh pr merge --auto --help` composition with the reused
    `_hookio.is_merge_help_only` confirms the hook's check order (`is_pr_merge_command` →
    `wants_auto_merge` → `is_merge_help_only`) exits 0 before any live lookup even though
    `wants_auto_merge` itself reports `True`. The `premerge-checkpoints` marker regex is pinned
    against valid values, the deliberate third `missing` literal (in neither `_VALID_ADR_WARRANT`
    nor `_VALID_DOC_RECONCILIATION`, so an unresolved gap is visibly recorded rather than blank
    while still failing validity), an absent marker, and a marker alongside the sibling gate's
    `review-findings` marker in the same comment body; `_is_stale`'s ISO-8601 string comparison
    (fresh, stale, and the equal-timestamps-counts-as-fresh boundary); and `_qualifying_comment`'s
    single-comment-carries-both-markers requirement — two comments each carrying only one marker
    must not combine, the one comment carrying both is found, most-recent-qualifying-comment wins,
    marker order within a comment doesn't matter, an empty comment list, and `_last_match` binding
    to the LAST marker occurrence within one comment's body rather than the first, so a comment
    quoting an earlier stale marker for context ahead of its own current one resolves correctly (a
    gap inherited from the sibling gate's identical `.search()`-per-comment pattern, fixed here
    specifically because this hook's fail-closed, no-override design raises the stakes). Also
    sanity-checks the reused `is_pr_merge_command` import. `main()`'s stdin/exit-2 plumbing and the
    live `gh pr view` call (`_fetch_pr_json`, reused from `pre-merge-findings-gate.py` and already
    covered by that file's own suite — item 38 above) are not covered (pure-helper convention,
    matching `test_pre_merge_findings_gate.py`'s own scope note). A behavioral shell test drives
    the real hook end-to-end over stdin via the `MERGE_GATE_TEST_JSON` seam (no live `gh`, no
    network): the no-`--auto`/explicit-`--auto=false` paths never touch `gh` at all; allow on
    clean-review-plus-complete-checkpoints-plus-fresh and on open-findings-with-recorded-
    disposition; BLOCK on open findings with no disposition, no comment carrying the
    `review-findings` marker, no comment carrying the `premerge-checkpoints` marker, an incomplete
    checkpoints marker, a stale marker, and a `gh` failure — the last confirming this hook's
    deliberately **flipped, fail-closed** default versus the sibling gate's fail-open one (ADR-083
    Decision point 3); a `commits` array at or above the 100-entry suspect-truncation threshold
    also BLOCKs (`gh pr view`'s `commits` field is a paginated connection with no documented page
    size, so `commits[-1]` can't be trusted as the true head commit past that size); and a
    shell-quoted `--auto` is still gated and passed while `--auto` appearing only as prose inside a
    `--body` value is correctly NOT gated at all (plain merge, never touches `gh`), alongside the
    `--auto --help` and non-merge-command allow paths. This shell layer pre-dates the dev-env#660
    boundary-masking fix and is unchanged by it — no case combines a quoted separator with the
    merge tail. Two crash-path cases added for dev-env#718 (Phase A of the hook-reliability
    initiative dev-env#717) pin the new fail-CLOSED crash guards: `[16]` a `main()` crash after the
    `--auto` trigger (a malformed `gh` response whose `commits[-1]` is not a dict raises
    `AttributeError`, caught by the new `__main__` guard) and `[17]` a corrupted sibling import (a
    temp-dir copy of the hook whose `pre-merge-findings-gate.py` raises on `exec_module`, caught by
    the new module-level dependency-load guard), both asserting exit 2 where the pre-#718 unguarded
    `exec_module` / un-`try`-wrapped `main()` exited 1 = fail-OPEN = silently ungated `--auto`. Four
    pure-helper cases and one e2e case (`[19]`) added for dev-env#823 pin the multi-line-command
    fix: a plain (non-`--auto`) `gh pr merge --squash` written with shell backslash-newline
    line-continuations must not be misdetected as `--auto` (before the fix, `_merge_tail`'s
    `\n`-split truncated the tail at the first continuation, leaving a dangling backslash that made
    `wants_auto_merge`'s `shlex.split` raise `ValueError` and fall through to its fail-closed
    `return True` — blocking a plain merge; incident: PR #820, 2026-07-16), while a genuine
    `--auto` on the merge line OR a continued line is still detected (no bypass introduced),
    `_merge_tail` joins continuations rather than truncating (no surviving backslash-newline, full
    argument set preserved), and the e2e `[19]` proves the full `main()` flow exits 0 without ever
    reaching `gh` — a sabotage-then-reconfirm check confirmed exit 2 (the #820 regression) once the
    `re.sub` join is reverted, so the case genuinely discriminates. 37 pure-helper tests and 20
    behavioral cases, both suites green as of 2026-07-17. (dev-env#831 retrofitted `_merge_tail`'s
    inline continuation strip to call the shared `_hookio.strip_line_continuations` helper —
    behaviour-identical, so these suites are unchanged and stay green.) `_merge_tail` also stops
    at a background `&` but not at `2>&1`, as `_parse_merge_target` does (dev-env#1474), so
    `gh pr merge 5 --squash & echo --auto` isn't read as `--auto`.

    ```bash
    py -3 claude/scripts/tests/test_pre_auto_merge_checkpoint_gate.py
    bash claude/scripts/tests/test-auto-merge-checkpoint-gate.sh
    ```

53. **`_journal_compose_force` shared-module test** — required when changing
    `claude/scripts/_journal_compose_force.py`. Exercises every pure helper offline: `resolve_force()`
    (a bare `--force`, with a date before/after, absent, `--forceful`/`--force-push` correctly NOT
    matched, empty string, `None`-safe); `marker_dir()`/`marker_path_for()` (default path, the
    `JOURNAL_COMPOSE_FORCE_MARKER_DIR` env override, filename shape); `build_marker()` (shape,
    bool-coercion, `None` raw-args handling); `write_marker()`/`read_marker()` (a real tmp-file round
    trip — the only impure surface, matching `test_hookutil.py`'s convention — overwrite-on-rerun,
    missing file, malformed JSON, non-dict JSON all returning `None`); and `is_marker_fresh()` (a
    recent marker, the exact `MAX_MARKER_AGE_SECONDS` boundary inclusive, one second past it, a
    future-timestamped marker treated as not fresh rather than trusted, malformed/missing
    `resolved_at`, a non-dict marker, and a custom `max_age_seconds` override). `now`/`resolved_at`
    are always explicit `datetime` values passed by the test, never the real clock. Extended during
    `/review` on PR #671 with a timezone-aware `resolved_at` (an ordinary `.isoformat()` shape that
    previously raised an uncaught `TypeError` on naive-minus-aware subtraction — outside the
    `except ValueError` — propagating out of the guard hook's `main()` and failing OPEN instead of
    closed; must now resolve to "not fresh") and a simulated-concurrent-writer case for
    `write_marker()` (a monkeypatched `os.getpid()` proving one writer's in-progress, not-yet-renamed
    temp file survives an independent writer's own write-and-rename, now that the temp filename is
    per-PID rather than a single fixed `path + ".tmp"`)
    ([ADR-096](adr/096-journal-compose-mechanical-force-guard.md); dev-env#631). Also exercises
    the new `cleanup_stale_markers()` (dev-env#768): removes a marker older than
    `MARKER_CLEANUP_MAX_AGE_DAYS` (default 30) while keeping a fresh one, ignores files that don't
    match the `journal-compose-force-*.json` glob, does not raise when the marker directory is
    absent, and honors a custom `max_age_days` override. Age-based sweeping is safe here — unlike
    e.g. a branch-lifetime-scoped baseline snapshot — because a marker is only ever consulted on the
    same calendar day it was written; any earlier date's marker has zero remaining utility the
    moment that day ends. Extended for dev-env#806 with
    `test_cleanup_stale_markers_tmp_orphan_swept_by_tmp_cleanup()`: a stale (just past
    `MARKER_CLEANUP_MAX_AGE_DAYS`) orphaned `journal-compose-force-<date>.json.<pid>.tmp` — left
    behind if `write_marker()`'s `os.replace` ever fails, e.g. a rare Windows sharing violation — is
    swept by the new second `cleanup_stale_sentinels(..., ext=".tmp")` call `cleanup_stale_markers()`
    now makes, while a fresh in-flight `.tmp` and the live `.json` marker are both spared. Driven
    through the real `cleanup_stale_markers()` end-to-end via `_with_marker_dir` (the function has no
    `scratch=` param of its own) rather than by calling `_hookutil.cleanup_stale_sentinels` directly,
    so the pre-existing `.json` sweep and the new `.tmp` sweep are proven not to interfere with each
    other in one call. Mirrors the identical fix in `dev-env-sync.py` (dev-env#797/PR #800, item 56)
    and `hook-liveness-check.py` (dev-env#802/PR #805, item 67).

    ```bash
    py -3 claude/scripts/tests/test_journal_compose_force.py
    ```

54. **journal-compose-force-resolve end-to-end test** — required when changing
    `claude/scripts/journal-compose-force-resolve.py`. Drives the real script as a subprocess
    (mirroring `test_canonical_mutate_guard.py`'s `_run_hook` pattern) with
    `JOURNAL_COMPOSE_FORCE_MARKER_DIR` redirected at a disposable temp dir: pins the printed
    `FORCE=true`/`FORCE=false` line for a `--force`-bearing argument, a force-less argument, a bare
    `--force`, and no argument at all; that the marker written to disk carries the expected schema
    (`force`, `raw_arguments`); that a second invocation overwrites the first day's marker rather than
    merging with it; and that a nonexistent marker directory is created rather than erroring. The
    script's own logic (`resolve_force`, `build_marker`, `write_marker`) is unit-tested directly in
    item 53 above — this file exercises only the CLI-glue layer (argv handling, stdout format,
    on-disk effect). Also exercises the new `cleanup_stale_markers()` wiring (dev-env#768): a stale
    marker from an earlier calendar date, planted in the redirected marker dir before invocation, is
    swept by the same run that writes today's own marker — proving the sweep call and the write
    don't race each other (today's fresh write always survives its own run's cleanup pass).
    ([ADR-096](adr/096-journal-compose-mechanical-force-guard.md); dev-env#631)

    ```bash
    py -3 claude/scripts/tests/test_journal_compose_force_resolve.py
    ```

55. **journal-compose-force-guard test** — required when changing
    `claude/scripts/pre-tool-use-journal-compose-force-guard.py`. Two layers, mirroring this hook
    family's established split. Pure command-classification tests exercise
    `segment_targets_today_compose()`/`command_targets_today_compose()` offline against every real
    `journal-compose` `SKILL.md` command shape: `worktree add` matching via a today-dated `-C` value
    and via the positional ref, a non-today date correctly not matching, a `-C`-scoped commit/push
    matching, **the key regression this hook exists to avoid** — a commit message merely *mentioning*
    "draft/2026-07-09" or "compose-2026-07-09" as prose (this repo's own commits legitimately discuss
    this pattern) never matching, whether via `-m`, `--message`, or `--message=` — a bare push with no
    date reference not matching, read-only `status`/`diff` never gated, `branch -D` cleanup
    (out of scope by design) never gated, `worktree remove` matching loosely (harmless — the marker
    already exists by the time cleanup runs), a heredoc-body-only mention not matching, the
    `draft/<date>-recovery` suffix still extracting the base date, an env-prefixed git invocation
    still classified correctly, and the `--git-dir=`/chained-segment forms. A behavioral layer drives
    the real hook end-to-end over stdin via subprocess (today-dated fixtures built from
    `datetime.date.today()` at test-run time, never hardcoded, so the suite is deterministic
    regardless of which day it runs), with `JOURNAL_COMPOSE_FORCE_MARKER_DIR` redirected at a
    disposable temp dir: no marker blocks (reason on stderr, empty stdout); a fresh `force=true`
    marker allows; `force=false` blocks; a **stale** `force=true` marker (past
    `MAX_MARKER_AGE_SECONDS`) blocks; a **corrupt** marker file **fails closed** (the deliberate
    reversal of this hook family's usual fail-open convention); a non-today date allows regardless of
    marker state (this hook's trigger condition never reaches it); and malformed JSON / empty stdin /
    a non-Bash tool / a missing `command` / non-dict JSON all fail open. Extended during `/review` on
    PR #671 with four fixes and their regression coverage: a `-c <name>=<value>` git-level flag (e.g.
    `-c core.hooksPath=x`) no longer lets its config value get mistaken for the verb, silently
    escaping the gate entirely (pure-classification cases plus an end-to-end no-marker-still-blocks
    case); the `git commit -am "..."` combined-short-flag idiom and the glued `-m<value>`/`-F<value>`
    (no space) forms are now excluded from the date scan exactly like the separate-token
    `-m`/`--message` forms (plus a `-ma` glued-value edge case pinning it resolves to a message value,
    per real git/getopt semantics, rather than misparsing); a cheap `today not in command`
    substring pre-filter now short-circuits the interpreted `split_top_level` parse for the
    overwhelming majority of Bash calls, since this hook is globally registered and runs on every one
    (pinned via a dateless-command case, deliberately placed in `command_targets_today_compose` rather
    than `segment_targets_today_compose` so the prose-exclusion tests still exercise the real parse
    path); and an end-to-end case pinning that a timezone-aware marker blocks cleanly (exit 2, no
    traceback on stderr) rather than crashing open (see item 53's `_journal_compose_force` entry for
    the underlying `is_marker_fresh()` fix). Extended for dev-env#718 (Phase A of the
    hook-reliability initiative dev-env#717) with a crash-path e2e case
    (`test_e2e_crash_after_trigger_fails_closed`): the new `__main__` crash guard converts an
    unexpected `main()` crash on a matched same-day compose target into a fail-CLOSED exit 2 (it was
    exit 1 = fail-OPEN before). Because the gate is otherwise fully defensive (`read_marker` /
    `is_marker_fresh` swallow their own exceptions), this is driven by a small env-gated
    (`JOURNAL_COMPOSE_FORCE_GUARD_TEST_CRASH`), production-inert fault-injection seam in `main()`;
    `_run_hook` now pops that var from the inherited env so only the opt-in test trips it. The gate's
    *top-level imports* deliberately stay fail-OPEN (it runs on every Bash call, so a broken
    `_hookio` must not exit 2 and block all Bash).
    ([ADR-096](adr/096-journal-compose-mechanical-force-guard.md); dev-env#631, dev-env#718)

    ```bash
    py -3 claude/scripts/tests/test_pre_tool_use_journal_compose_force_guard.py
    ```

56. **dev-env-sync test** — required when changing `claude/scripts/dev-env-sync.py`. Exercises
    the pure message-formatting helpers offline (no subprocess, no network, no git): `_plural()`
    singular/plural; `_count_from()` parsing a clean `git rev-list --count` result and failing
    open to `0` on a non-zero returncode or non-digit stdout (this diagnostic is advisory only,
    never load-bearing); `format_sync_note()` short-SHA truncation and pluralization;
    `format_pull_failure_message()` preserving git's own named-conflicting-file text alongside
    the new behind-count clause; `format_diverged_message()` showing both the ahead and behind
    counts for a true fork, and — a review finding on this same PR — using distinct,
    non-contradictory wording ("is ahead of origin/main", not "has diverged") when `behind == 0`
    (local merely has commits origin/main doesn't, e.g. a commit landed directly on the
    canonical) rather than always claiming divergence; and `format_pulled_message()` — matching
    pre/post commit counts print no extra note, a genuine mismatch (the pre-pull `behind_count`
    disagreeing with the actual post-pull `git log` range — the central ambiguity in
    dev-env#694's unreproduced "Pulled 0 commits" report) prints an explicit "a concurrent
    process likely moved origin/main mid-pull" note, a `behind_count == 0` case is instead
    labeled "could not be measured" rather than misattributed to a concurrent process (another
    review finding — `base == local` and `local != remote` are already established at the call
    site, so a real measurement is always >= 1, meaning 0 can only be `_count_from`'s fail-open
    sentinel), the local/remote short SHAs now actually appear in the success message (a third
    review finding — the parameters were previously accepted but never used, contradicting this
    PR's own stated behavior), and the existing >5-lines-pulled truncation trailer is unchanged.
    Also pins that every formatter's output is `.encode("cp1252")`-safe (not the stricter
    `.isascii()`, since the pre-existing em dash is non-ASCII but cp1252-safe) — a fourth review
    finding, since this PR's entire premise is fixing a cp1252 failure and the original test
    suite had no assertion that would catch a regression. Also (dev-env#797,
    [ADR-110](adr/110-escalate-persistent-dev-env-sync-ff-failures.md)) exercises the
    persistent-ff-failure escalation helpers offline: `parse_blocking_files()` (git's two
    `--ff-only`-abort stderr shapes — a dirty tracked file and an untracked-file conflict —
    multiple files in order, and the no-tab-lines / empty cases -> `[]`); `format_duration()`
    (the under-a-minute / `Xm` / `Xh` / `Xh Ym` renderings and negative-clamp);
    `record_failure()` (a fresh run from `None`, an ongoing run preserving `first_failure_at`
    while incrementing the count, and the malformed-prev / valid-timestamp-corrupt-count
    recovery paths, including `bool`-rejection so a JSON `true` can't masquerade as a
    timestamp/count); `should_escalate()` (the count and time boundaries in isolation, and the
    key robustness property that the time arm still fires when the count was lost to a
    concurrent-write race); `format_escalated_pull_failure_message()` (naming the
    consecutive-prompt count, duration, commits-behind count + SHAs, blocking file path(s), the
    STALE-tooling blast radius, and still echoing git's own diagnostic; singular
    prompt/commit; graceful degradation when git names no files; and `.isascii()`-safety for the
    stdout channel); and the best-effort scratch-state I/O (`read`/`write`/`clear_failure_state`)
    against a `tempfile.TemporaryDirectory()` — a write/read round-trip, no `.tmp` orphan left by
    the atomic `os.replace` swap, `clear` deleting (and a double-`clear` being a no-op), and
    malformed / non-dict JSON both reading back as `None`. The PR #800 `/review` (two independent
    opus reviewers) added coverage for its fixes: `build_failure_response()` — the escalate-vs-plain
    decision extracted from `main()` into a pure helper — is unit-tested for the fresh/plain,
    count-arm, and time-arm cases (so the state machine is no longer exercised only through the
    git-shelling `main()`); the escalated message's `behind == 0` guard (renders "unmeasured number
    of commits", never the "0 commits behind … STALE" self-contradiction PR #701 fixed in the sibling
    formatters); the `_hookout.ascii_sanitize` of the echoed `git_stderr` in BOTH failure formatters
    (a non-cp1252 stderr no longer `UnicodeEncodeError`s the advisory away — asserted `.isascii()` for
    the all-ASCII escalated message and `.encode("cp1252")` for the one-off message, which carries a
    pre-existing cp1252-safe em dash); `read_failure_state`'s `(OSError, ValueError)` catch (a non-UTF-8
    state file reads back as `None`); the per-PID-tmp write isolation (monkeypatched `os.getpid`,
    mirroring `test_journal_compose_force.py`); and the `.tmp` orphan sweep (a stale orphan reaped,
    a fresh in-flight one spared). `main()`'s remaining glue (`read` → `build_failure_response` →
    `write` + `print`, the `clear_failure_state` calls, and the `_hookutil.cleanup_stale_sentinels`
    backstop sweeps) is not covered (pure-helper convention). The git/subprocess orchestration
    (fetch, rev-parse, merge-base, the actual pull, and the off-main worktree-topology diagnosis
    reused from `_worktree_topology.py`) is not covered here — it has no local pure logic beyond
    the formatters above, matching this repo's established convention for topology-diagnosing
    orchestration scripts (items 22/26/30; PR #661's own note that this file previously had
    "zero local pure logic"). dev-env#1140 (ADR-110 Amendment 1) adds the off-main escalation.
    The tests cover:
    - `parse_reflog_unix` (`HEAD@{N}` → N; empty, relative-date or error output → `None`);
    - `parse_behind`, which keeps a genuine `0` apart from a failed count (`None`);
    - the `should_escalate_off_main` boundaries for each arm alone; an unmeasured arm never
      escalates by itself, and a measured 0 behind suppresses the time arm;
    - `format_off_main_escalation`, which names the branch, gap, duration, blast radius and the
      ask, keeps the base remediation, and is `.isascii()`; plus its unmeasured wording;
    - `format_off_main_summary` and the `build_failure_response` summary, each a single ASCII line;
    - `render_output`: `None` when nothing was collected, plain text when not escalated, and one
      JSON object once anything escalates (the full text as `additionalContext`, only the summaries
      as `systemMessage`);
    - the plain path stays ASCII when a pulled-commit subject contains U+2192;
    - `deliver` sets `delivered` before a write that then fails, so the fallback can't write
      twice;
    - `run` refuses to spawn once the shared deadline is spent.
    
    `_report_off_main` runs against a stubbed `run` in six cases:
    1. The 2026-10-09 incident state (HEAD last moved 108 days ago, 266 behind) must produce a
       one-line STALE CANONICAL `systemMessage`.
    2. A fresh drift (5 minutes, 0 behind) stays a plain warning with its measurements.
    3. A git timeout degrades to "unmeasured" without dropping the base warning.
    4. It never runs `git fetch`.
    5. A reflog timeout leaves the behind arm intact.
    6. 108 days idle at 0 behind stays plain.
    
    `build_failure_response` now returns `(state, message, summary)`, where `summary` is `None`
    when it did not escalate.
    
    `main()`'s settings-sync and topology glue is still not covered (pure-helper convention).

    **Fetch gate (dev-env#849, ADR-006 Amendment 1).** `fetched_recently()` decides whether the
    per-prompt `git fetch` runs: a fresh `.git/FETCH_HEAD` skips it, while a missing, stale or
    future-dated one fetches.

    **Fast-forward without `git pull` (dev-env#1174, ADR-056 Addendum 2026-11-01).**
    `_fast_forward` runs against a stubbed `run` and a temporary `SCRATCH`. Its first git call
    must be `git merge --ff-only origin/main`, with no `pull` and no `fetch`, because a pull
    merges whatever the canonical's shared `.git/FETCH_HEAD` holds. A success reports the
    pulled commit and clears the failure state. A failed merge records a failure run and puts
    git's blocking path in the warning.
    ([ADR-098](adr/098-dev-env-sync-advisories-to-stdout.md),
    [ADR-110](adr/110-escalate-persistent-dev-env-sync-ff-failures.md);
    dev-env#694, dev-env#797, dev-env#1140). The dev-env#1148 cases pin the settings re-sync: a
    successful fast-forward re-syncs once, after the merge, and a failed one never does;
    `_resync_settings` runs the *reloaded* module's `sync()` and reports its note or error; and a
    reload that raises leaves one warning line and no exception. The reload is a parameter and the
    fast-forward tests stub the re-sync, so no test writes the real `~/.claude/settings.json`. The
    return-to-main call site is not exercised (`main()` is uncovered, as above).

    ```bash
    py -3 claude/scripts/tests/test_dev_env_sync.py
    ```

57. **journal-canonical-guard stdout-routing test** — required when changing
    `claude/scripts/journal-canonical-guard.py`. End-to-end only (no pure-function layer — this
    fix adds no new logic, only a stream-routing change); drives the real hook via subprocess
    against a disposable throwaway git repo, using the `JOURNAL_CANONICAL_GUARD_REPO_PATH` test
    seam PR #661 already built in. Pins: a missing repo path and a canonical already on `main`
    are both silent no-ops (no output at all); a canonical on a legitimate non-hijacked branch
    (e.g. `draft/2026-07-10`, the common case per the documented Stub file workflow) is left
    untouched; **the core regression proof** — a hijacked-and-dirty canonical's warning, and a
    hijacked-canonical-blocked-by-a-squatter warning, both land on **stdout with stderr
    empty** (dev-env#699 — previously both were on stderr, invisible to Claude on this
    always-exit-0 `UserPromptSubmit` hook); and the already-working auto-return success message
    stays on stdout (regression pin). Two warning paths (worktree-list-unreadable,
    auto-return-checkout-failed) are deliberately not exercised — see the test file's own
    docstring for why each is fragile to construct reliably, matching this repo's established
    convention for hard-to-construct git-failure-injection paths (items 22/26/30). This is a
    deliberate, narrow departure from ADR-093's "no dedicated test file" precedent for this
    file — that decision was reasoned about topology-*decision* correctness (unaffected, still
    covered by item 22's `test_worktree_topology.py`), not the orthogonal stream-*routing* axis
    this test suite covers. ([ADR-099](adr/099-journal-canonical-guard-advisories-to-stdout.md);
    dev-env#699)

    ```bash
    py -3 claude/scripts/tests/test_journal_canonical_guard.py
    ```

58. **stop-journal-stub-checkpoint test** — required when changing
    `claude/scripts/stop-journal-stub-checkpoint.py`. Two layers, mirroring this hook family's
    established split. Pure-helper tests exercise the detection/decision core offline (no stdin,
    network, gh, or disk): `report_intent` (report-group and verify/deploy-group keywords in a
    genuine user prompt; the text-item content form; and the false-positive guards — a keyword in
    assistant text, a tool_result, an `isMeta`/`isCompactSummary` record, or a `<command-name>`
    slash-command wrapper never counts); `substantive_tool_count` (counts each of the nine
    substantive tools, ignores `TaskCreate`/`TaskUpdate`/`Agent`/`start_session`/text — this
    harness's real bookkeeping/delegation tools; the original comment named the nonexistent
    `TodoWrite`/bare `Task` instead, dev-env#1020 — counts parallel tool_use in one record, and
    the 4-vs-5 threshold boundary); `opened_or_merged_pr` (anchored `gh pr create`/
    `merge` via the shared `_hookio.scan_top_level`, with heredoc-body / `$()`-subshell mentions, a
    `--help`-only invocation, and `gh pr checks`/`view` all excluded); `wrote_stub` (a Write/Edit
    `*.stub.md` file_path, a backslash path, a non-stub `.md` non-match, and a Bash `git add
    ...stub.md` reference — the Bash side uses a `re.search`, not a `"..." in command` check, so this
    file stays clear of item 39's AST gate); `is_review_only_session` (the `<command-name>/review`
    wrapper, not prose mentioning `/review`); `skip_override` (a genuine user "skip journal"/"no
    stub", and that a tool_result or `isCompactSummary` mention does NOT waive); `evaluate` (the
    FIRE case `(True, False)`; each terminal exemption — stub written / PR opened / skip / `/review`
    — resolving to `(False, True)`; and the two non-terminal no-ops — no intent, or intent but
    count < 5 — as `(False, False)`); `format_reminder` (`.isascii()` + `.encode("cp1252")` so the
    exit-2 stderr text can't vanish under Claude Code's cp1252 hook-output pipe on Windows, plus the
    `[journal-stub-checkpoint]` prefix and the dismissal text); and that malformed/non-dict records
    spliced around the FIRE fixture still yield `(True, False)` without raising. A behavioral layer
    drives the real hook end-to-end over stdin via subprocess with HOME/USERPROFILE pointed at a
    temp dir (sentinel isolated from the real `~/.claude/scratch`, mirroring items 48/50): the FIRE
    case blocks (exit 2, reminder on **stderr**, **empty stdout** — a Stop hook's exit-0 stdout is
    not added to Claude's context, [ADR-091](adr/091-journal-stop-check-archive-reminder-blocking.md));
    wrote-stub / opened-PR / `/review` / skip / no-intent (pre-filter fast-exit) /
    intent-below-threshold all exit 0; `stop_hook_active=true` exits 0 (loop guard); and running the
    FIRE fixture twice under one `session_id` fires once then is suppressed by the sentinel.
    `main()`'s stdin/sentinel plumbing beyond the end-to-end runs is not separately unit-tested
    (pure-helper convention). Extended during `/review` on PR #706 with the narrowed-keyword
    non-fires (`analytics`, bare `deploy`) and the `check the deploy` still-fires case, the
    write-scoped stub-Bash detection (an `ls`/`cat` read of a `*.stub.md` does not count; a
    `git add`/redirect write does), the `/review-*` hyphen boundary, the non-ASCII-cwd cp1252
    sanitization, and the empty-stdin / non-dict-payload fail-open e2e paths. dev-env#1020
    (ADR-100 Amendment 1) rebuilt the exclusion test from real-shaped `TaskCreate`/`TaskUpdate`/
    `Agent` tool_use records rather than a hand-built `TodoWrite` fixture, and added an
    `evaluate()`-level regression pinning that 8 `TaskCreate` + 8 `TaskUpdate` calls plus only 3
    real reads stays below `SUBSTANTIVE_THRESHOLD` (65 tests total).
    ([ADR-100](adr/100-stop-journal-stub-checkpoint-hook.md); dev-env#702)

    ```bash
    py -3 claude/scripts/tests/test_stop_journal_stub_checkpoint.py
    ```

59. **pre-bash-drift-check test** — required when changing `claude/scripts/pre-bash-drift-check.py`.
    Exercises the pure `should_check_drift(age_seconds, min_gap)` gate offline: `None` age (no
    prior state file yet) -> `False`; an age below the threshold -> `False`; the exact boundary
    (`age == min_gap`) -> `False` (strict `>`, the cheaper "skip" side owns the boundary, matching
    `disk-space-check.py`'s `classify_free_space` convention — item 47); an age above the
    threshold -> `True`; and a negative age (future/skewed mtime) -> `False`. Also pins
    `build_message()`'s `[bash-drift-check]` tag wrapping. `format_drift_warning` itself is not
    re-tested here — already fully covered by `test_bash_state.py` (item 42), which also covers
    the new `state_age_seconds()` and `drift_warning_for()` helpers this hook's gate and `main()`
    read/call. `main()`'s stdin plumbing and `drift_warning_for()`'s underlying git subprocess call
    are not covered (pure-helper convention, matching `pre-commit-branch-check.py` /
    `pre-pr-create-check.py` / `pre-merge-branch-check.py`'s own test files — items 43-45).
    ([ADR-101](adr/101-bash-drift-check-every-call.md); dev-env#682)

    ```bash
    py -3 claude/scripts/tests/test_pre_bash_drift_check.py
    ```

60. **_hookout emitter test** — required when changing `claude/scripts/_hookout.py`. Exercises the
    pure surface offline (no stdin, network, gh, or disk): the `plan_emission` channel-routing
    matrix across every (audience x event-class x blocking) cell, `ascii_sanitize`, the exit-0 JSON
    shape, and the `.isascii()` wire-safety guarantee. Pins that a `model` advisory on a context
    event (UserPromptSubmit / SessionStart / UserPromptExpansion) routes to
    `hookSpecificOutput.additionalContext` (exit 0), a `model` advisory with `blocking=True` (on a
    context event AND on a non-context event) routes to exit-2 stderr, a `user` advisory routes to
    `systemMessage` (exit 0) on any event, and `both` on a context event carries both keys in one
    JSON object; that the undeliverable classes raise `ValueError` — a non-blocking `model` advisory
    on a non-context event (there is no non-blocking model channel there), `user`+`blocking`, `both`
    wherever its model half isn't deliverable, an invalid audience, and `event=None` non-blocking.
    Pins `ascii_sanitize`'s punctuation/operator map (dashes, curly quotes, ellipsis, arrows,
    comparison ops, bullet, middle dot, and the no-break space spelled `chr(0xA0)` so the source is
    unambiguous), the emoji/unmapped `?` backstop, C0-control/DEL neutralization (except
    newline/tab, so an ANSI/ESC or carriage-return sequence can't reach the raw stderr stream),
    None/non-str coercion, and that the result is ALWAYS `.isascii()`; that exit-0 stdout is valid
    JSON and stays `.isascii()` even when the
    advisory text carries Unicode (ensure_ascii escaping) while `json.loads` restores the original
    content; and that exit-2 stderr is `.isascii()` (ascii_sanitize applied). The `emit_advisory` /
    `emit_block` deliverers are exercised in-process (redirecting stdout/stderr to `io.StringIO` and
    catching the `SystemExit` they raise — still offline, no subprocess): each writes the planned
    stream and exits with the planned code, an undeliverable `emit_advisory` propagates the
    `ValueError` rather than reaching a stream write, and `_deliver` still delivers the exit code
    even when the stream write raises `OSError` (closed-pipe resilience — a block's exit code is
    load-bearing and must survive a broken pipe).
    ([ADR-103](adr/103-shared-hookout-emitter.md); dev-env#719)

    ```bash
    py -3 claude/scripts/tests/test_hookout.py
    ```

61. **hook output-contract + ASCII-literal gate** — required when changing
    `claude/scripts/tests/test_hook_output_contract.py` or the shared
    `claude/scripts/tests/_hook_wiring.py` (the settings.json parser all three PR3 gates —
    items 61/62/63 — share, and `dev-env-doctor.py` imports; run all three and item 110 when
    changing it). AST gate over every wired hook
    (via `_hook_wiring`, cross-referencing each script's event class against the SSOT
    `_hookout.STDOUT_MODEL_VISIBLE_EVENTS`, ADR-103) for four invisible-emission shapes: **A**
    stderr write whose governing exit is 0 (invisible everywhere); **B** *bare* stdout write whose
    governing exit is 0 on a hook wired only to non-context events (model-invisible there — a
    `json.dumps(...)`-wrapped write is not B; Check D inspects its payload keys instead); **C** stdout
    write whose governing exit is 2 (dropped — exit 2 ignores stdout, NOT json.dumps-exempt), now also
    firing **cross-function one level**: a stdout emission in a helper whose direct call site's
    continuation reaches `sys.exit(2)` is dropped by the caller's exit 2 (`analyze_dropped_by_caller`,
    dev-env#727); **D** a `json.dumps({"hookSpecificOutput": {"additionalContext": ...}})` stdout write,
    governing exit 0, on a non-context-only hook — model-invisible there (additionalContext is honored
    only on the context events), while a `json.dumps({"systemMessage": ...})` write stays exempt (the
    user channel, any event). D is the structured-channel refinement of Check B's former blanket json
    exemption (dev-env#727). Plus an ASCII-literal lint: a non-`.isascii()` string literal passed
    directly to a raw-stream call (json.dumps-exempt via `ensure_ascii`). Governing exit is a documented
    reaching approximation (forward-then-ascending scan; a `return`/scope-end -> exit 0; compound
    statements scanned over are pass-through — can only over-flag into the allowlist, never miss an
    emission co-located with its `sys.exit(2)`, incl. the if/else-branch-then-exit-2 shape by ascent).
    Pins the reaching self-tests (stderr->exit0/exit2, if/else ascent, bare-print fall-through,
    `print(file=...)` stream classification, the `json.dumps` systemMessage exemption, the
    `ensure_ascii=False` non-exemption), the payload-channel classifier
    (systemMessage/additionalContext/both-keys/dynamic/no-known-keys), the pure `_classify_emission`
    (A/B/C/D plus the exempt cells), and the cross-function drop-by-caller pass (helper-stdout + exit-2
    caller flagged; exit-0 caller / helper-stderr / helper-own-exit-2 / two-hops not flagged). Two-sided
    allowlists (the `test_no_crude_command_substring_checks.py` mechanism): `_OUTPUT_CONTRACT_ALLOWLIST`
    keyed by `(script, check)` (**empty** as of PR6/dev-env#740 — PR5 swept the PostToolUse hooks and PR6
    the Stop-family hooks, so every output-contract offender is now migrated onto `_hookout`; a new entry
    the gate reports is a genuine regression), `_NONASCII_EMISSION_ALLOWLIST` keyed by script (**empty**
    as of PR7/dev-env#743 — `dev-env-sync.py`'s 4 em-dash print() calls were hand-fixed to plain ASCII
    hyphens, the last remaining offender; token-tracker's 2 lines were cleared in PR6 when the per-turn
    echoes carrying them were dropped; a new entry the gate reports is a genuine regression). Documented limitations: the ASCII lint and Check D both see only literals
    *direct* in the emission call (usage-snapshot's emoji reach stderr via a variable, flagged only via
    an incidental em-dash — PR5's own `.isascii()` self-pin covers the emoji; a json payload built from
    a variable classifies as "unknown" and is exempt), and the cross-function Check C pass is one level
    and matches only a bare-`Name` call site (a two-hop or `mod.helper()` call is not traced). No wired
    hook hits Check D or the cross-function C today (both latent).
    ([ADR-103](adr/103-shared-hookout-emitter.md); dev-env#720, dev-env#727, dev-env#740)

    ```bash
    py -3 claude/scripts/tests/test_hook_output_contract.py
    ```

62. **hook safe-exit structural gate** — required when changing
    `claude/scripts/tests/test_hook_safe_exit_guard.py` (or `_hook_wiring.py`, item 61). Structural AST
    gate: every wired hook has a top-level `if __name__ == "__main__":` block with a
    `try: ... except Exception|<bare>:` handler that deterministically `sys.exit(N)`s (a literal, or a
    one-level call to a module-level helper that does — e.g. pre-auto-merge-checkpoint-gate's
    `_fail_closed`), and that N equals the hook's declared fail direction in `FAIL_CLOSED` (exit 2 for
    the two ADR-083/ADR-096 fail-closed gates, exit 0 for every other wired hook — including the
    *blocking* gates that exit 2 to block but fail OPEN on their own crash). An `except SystemExit: raise`
    pass-through is correctly ignored (not mistaken for the fail-direction handler). Pins the guard-shape
    self-tests (guarded exit 0/2, exit-2-via-helper, unguarded bare `main()` / `sys.exit(main())` / no
    `__main__` block / handler-without-exit, wrong-direction reported faithfully) and that `FAIL_CLOSED`
    names only wired scripts. Two-sided `_UNGUARDED_ALLOWLIST` (**empty** as of PR7/dev-env#743 — the last
    14 offenders (awake-blocker, idle-refresher, multi-worktree-alert, pre-commit-branch-check,
    pre-merge-branch-check, pre-merge-findings-gate, pre-merge-message-check, pre-merge-numbering-check,
    pre-pr-create-check, pre-tool-use-canonical-mutate-guard, pre-tool-use-worktree-path-check,
    session-mode-prompt, token-tracker, turn-count-hook) were all guarded; a stale entry, i.e. a
    now-guarded script, fails too, and a new unguarded hook not in the allowlist also fails). A
    guarded hook whose crash-exit contradicts its declared direction is a hard failure, never
    allowlist-able. Does NOT verify the fail-closed gates' module-level dependency-load guard (rule 5) —
    that surface is pinned by items 52/55. ([ADR-103](adr/103-shared-hookout-emitter.md);
    dev-env#720)

    ```bash
    py -3 claude/scripts/tests/test_hook_safe_exit_guard.py
    ```

63. **settings-hook wiring lint** — required when changing
    `claude/scripts/tests/test_settings_hook_wiring.py` (or `_hook_wiring.py`, item 61) or the `hooks`
    block of `claude/settings.shared.json`. For every `(event, matcher, hook)` entry: the command resolves to a
    `<name>.py` that exists in `claude/scripts/`, and it carries an explicit integer `timeout` (seconds)
    at or above its budget floor — `usage-snapshot.py` -> 90, a hook importing `_winsubp` (the
    subprocess-hook marker, authoring rule 4) -> 30, pure-Python -> 10 (a FLOOR, `>=`, so a longer
    timeout is allowed). Pins `min_timeout`'s three tiers and `script_from_command`. A dispatcher entry
    (ADR-151) is checked per handler: every handler must exist, the launcher-form regex accepts
    `hook-dispatch.py` followed by one or more handlers and rejects it alone or two scripts without
    it, Bash/PowerShell mirroring compares handler sets, and `test_dispatcher_commands_are_well_formed`
    (with known-bad references) rejects a dispatcher listing itself or the launcher, a repeated
    handler, a budget below a handler's floor, or a timeout under the largest budget plus 10 s. The `pyw -3`
    invocation invariant (authoring rule 3) is deliberately not re-checked here — `test_hook_static_scans.py`'s
    `test_all_settings_hooks_use_pyw_and_resolve_to_repo` (item 109) already gates it; the resolution check
    overlaps that test's resolution half by design (it is the precondition for the `_winsubp`-based
    budget). Iterates entries generically, so a new event/matcher group (e.g. PR9's PowerShell mirror) is
    covered with no change beyond any new script's budget classification. The PreToolUse and
    PostToolUse Bash/PowerShell mirror tests (dev-env#620, #763) assert each pair of matchers wires
    the identical script set. The PreToolUse one exempts, by name, the approve-only hooks in
    `APPROVE_ONLY_PRETOOLUSE_HOOKS` (today only `pre-tool-use-scratch-rm-allow.py`, ADR-147): they
    carry no safety check, so there is nothing to bypass. An exempt hook must be wired under Bash, must
    not be wired under PowerShell, and its source must not contain `emit_block(` or `exit(2)`.
    ([ADR-103](adr/103-shared-hookout-emitter.md); dev-env#720)

    ```bash
    py -3 claude/scripts/tests/test_settings_hook_wiring.py
    ```

64. **run-hook-tests runner test** — required when changing `claude/scripts/run-hook-tests.py`.
    Exercises the runner's pure helpers offline (tempfile fixtures; no subprocess, no network, no
    real test execution): `discover_python_tests` / `discover_bash_tests` (the `test_*.py` / `*.sh`
    glob with `test_`-prefix and leading-`_` filtering, multi-directory union, and missing-directory
    tolerance), `runner_skip_reason` / `SKIP_TESTS` (the deliberately single-entry runner-skip list —
    `test_pyw_stdio.py`, a real-`pyw` Windows-subsystem stdio probe a non-interactive CI runner can't
    host — pinned so any future runner-skip is a test-visible change), `_command_for` (the interpreter
    argv for a `.py` vs `.sh` file, plus the bash-missing → `None` and non-test-suffix → `None`
    cases), `classify_result` (the pass / self-skip / fail mapping, including a non-zero exit
    overriding a `SKIP:` marker so a bash gate that prints `SKIP:` but still fails is a real failure,
    and a per-case skip line that is not `SKIP:` — `skipped: <name>` / `  SKIP  <name> -- ...` — beside
    a passing summary classifying as `pass`, not `skip`; dev-env#1138), `case_skips` (reads the
    skipped-case figure from a file's own last `Tests: N passed, K skipped, …` line or a unittest
    `OK (skipped=K)` line; `0` for the bash shape with no skipped figure, empty/`None` output, and
    an indented or non-line-start `Tests:`; dev-env#1728), the `[K case(s) skipped]` tag
    `result_block` adds to a passing file's line, the `Case skips:` summary line end to end through
    `main` over fake files (present with the total and each file, absent when nothing skipped, the
    `Tests:` line still counting files), and a producer-side lint
    that no Python test (this file excepted, since its fixtures spell the marker out) contains a
    string literal the runner's own `_SELF_SKIP_RE` would read as `SKIP:`, unless the statement
    printing it is followed at once by an exit 0 (a genuine whole-file skip, as in
    `test_cloud_setup.py` and `test_signoff_queue_mod.py`) — AST-based so a comment
    quoting the marker is ignored, with a known-bad fixture (the exact line #1219 removed) proving it
    can fail and a non-empty-discovery assertion proving it cannot pass vacuously,
    and `suite_discovery_error` (dev-env#730 review — the zero-Python-test floor guard that turns a
    broken `REPO_ROOT`/glob into a loud failure instead of a silent green). The `_run_one`
    bash-missing branch (which returns a skip *without* shelling out) is covered too, and its
    subprocess path through `run_file`'s timeout retry (below). Running the real suite is not
    covered here — the
    runner's end-to-end acceptance test is the first green run of the `hook-tests` CI workflow
    (`.github/workflows/hook-tests.yml`, `windows-latest`, `pull_request`), which is also how the
    whole suite is now gated on every PR ([ADR-103](adr/103-shared-hookout-emitter.md);
    dev-env#721).

    Also exercises the file-level retry helper `run_with_retries` (dev-env#994,
    [ADR-134](adr/134-run-hook-tests-retry-mechanism.md)), added after 4 test files were found to
    fail intermittently only under the full suite (never standalone, and never reproduced across 4
    local full-suite runs) with no shared-state pollution mechanism found across 3 independent
    investigative passes. Pinned via a canned zero-arg-callable mock (`_Canned`), no real subprocess
    spawning: a fails-then-passes sequence resolves with `retries_used == 1` and the FINAL attempt's
    `(status, elapsed, output)`, not the first's; a status that fails through the full `max_retries`
    budget returns `status == "fail"` with `retries_used == max_retries`; `max_retries=0` makes
    exactly one call (no retry loop entered); and a `"skip"` or `"pass"` status on the very first
    attempt is never retried regardless of `max_retries`, pinning the mechanical guarantee that
    `run_with_retries` can never re-attempt a self-skip. The optional `on_attempt` notification
    callback (used by `main()` to print a live `RETRY` line per re-attempt, with no I/O inside
    `run_with_retries` itself) is also pinned: called once per attempt with a 0-based index and
    `is_final` true only on the attempt whose result is returned. `main`'s own retry wiring
    (`--max-retries`, default 2, the `RETRY`/`[retried Nx]` output, and the new `Retried:` summary
    line) is, like `main` itself, exercised end-to-end only by the first green CI run on the PR that
    adds it — not by this offline suite.

    `--jobs N` / `--serial` (dev-env#843) are the exception: those cases run `main()` for real over
    tiny fake test files in a temp dir (`TESTS_DIRS` patched, `CLAUDE_TEST_SLOTS=0`). They pin that
    under `--jobs 3` a failing file still gets both retries and ends `FAIL`, a self-skip is never
    retried, a timeout in one file leaves the others to pass, and `--jobs 1`, `--jobs 3` and
    `--serial` give the same exit code, `Tests:` counts and `Failed:` line. A slow failing file
    discovered first still heads the `Failed:` and `Retried:` lists though it finishes last (a
    mutation returning finish order turns this red), and six failing files run four at a time
    print six unbroken blocks. `default_jobs` caps the default at 4 and `--jobs 0` is refused.
    A Ctrl-C (`_thread.interrupt_main()`, which reaches the main thread as a real one does) sets
    `STOP`, and with `STOP` set `run_with_retries` makes no further attempt, so files the interrupt
    killed aren't run again while the pool winds down; removing either half turns its case red.

    A retry after a timeout gets twice the limit (dev-env#1766, ADR-134 Amendment 3):
    `attempt_timeout` doubles the base only after output starting `TIMEOUT after`, never after
    another failure, and never compounds; and `run_file`, through the real `_run_one`, retries a
    file that sleeps 6 s at a 5 s limit with a 10 s one, so it passes `[retried 1x]` with its time
    summed over both attempts. Keeping the base limit turns that case red.

    Under memory pressure (dev-env#1720, ADR-134 Amendment 4): `MemoryGate`, driven through
    `run_files` with four 0.2 s fake files at `--jobs 4` and a stubbed memory reader, lets one file
    run at a time at 1.5 GB free (and prints one line saying so), all four at 12 GB, and all four
    when memory can't be read; a file the gate held when STOP was set never starts (dropping
    that check starts both files). `quiet_git_template` sets `GIT_TEMPLATE_DIR` so a `git init` repo
    has `maintenance.auto=false` and an `info/exclude`, then restores the variable. Replacing the
    gate with a no-op, or the template with one that sets nothing, turns those cases red. The
    `--jobs` cases that run `main` stub free memory at 64 GB, so a starved host keeps them parallel.

    Also pins `resolve_bash` and `is_wsl_launcher` (dev-env#887, ADR-103 Amendment 1), which
    choose the bash that runs the `.sh` gates, with stub `which`/`exists` callables rather than the
    host's PATH. Covered: WSL's launcher (`System32`, any case, and the `WindowsApps` alias) is
    recognised and Git's own bash is not; PATH's bash is kept when it is already Git Bash; the
    launcher is replaced by Git Bash beside the `git` on PATH (`bin\bash.exe` first, `usr\bin`
    fallback), then under `ProgramFiles`; and with no Git Bash the result is `None`, never the
    launcher. The Windows-path cases return early off Windows; outside Windows, PATH's bash is
    used unchanged. The cross-shell check (the same `Tests:` line from a PowerShell PATH and from
    Git Bash) needs a real PATH, so it is a manual step in the PR, not a test here.

    `test_per_case_skip_in_worktree_npm_install_does_not_skip_the_file` (dev-env#1212) is the one
    case that isn't a pure helper check. It runs item 9's cases in-process with the symlink case
    forced to skip, then asserts `classify_result` still reads the output as a pass. A per-case skip
    in that file must not print `SKIP:`, or the runner labels the whole file skipped.

    Four cases pin the summary wording (dev-env#1617): no `Suite:` line, a `Summary (counts are
    test files ...; the time is the whole run's; ...)` label right above a `Tests:` line that fully matches the PR-body shape
    `Tests: N passed, N skipped, N failed (N.Ns)`; one retry wording, `[retried 2x]`, on the
    file's line and in `Retried:`; a retried file's time over all its attempts, labelled
    `all 3 attempts` (three 1 s attempts report at least 3 s); and the two kinds of skip named
    apart, `on the runner's skip list` and `not runnable here: SKIP: ...`, with the `SKIP:` line
    chosen as the reason even when the test printed something first.

    Each file runs with `TEMP`, `TMP` and `TMPDIR` set to a folder of its own (dev-env#1781).
    Through the real `_run_one`, a fake test sees a `run-hook-tests-temp-*` folder under the
    runner's own temp folder, which is gone afterwards; a passing fake that leaves two `tmp*`
    folders and a file fails with a `LEAKED TEMP ENTRIES` line naming all three, and its `FAIL`
    line ends `[left files or folders in TEMP]` (another failure's doesn't); and a failing
    fake's leftovers are not charged as a leak. `check_temp_leaks` turns a pass or a skip with
    leftovers into a fail, `_remove_tree` removes a read-only file, and a folder the runner can't
    remove is named in the file's output (`Could not remove ...`). Dropping the `env` that
    points the child at the folder, or listing nothing, turns three of those cases red.

    ```bash
    py -3 claude/scripts/tests/test_run_hook_tests.py
    ```

65. **token-tracker test** — required when changing `claude/scripts/token-tracker.py`. Exercises the
    pure helpers offline (no stdin, network, gh, or disk): `format_locate_error(session_id)` — the
    user-facing "could not locate the transcript" diagnostic, now delivered via
    `_hookout.emit_advisory(audience="user")` as a systemMessage (exit 0) because a Stop hook's exit-0
    stderr is invisible (dev-env#740, [ADR-103](adr/103-shared-hookout-emitter.md)) — pinned
    `.isascii()` + `.encode("cp1252")` (so it can't vanish under Claude Code's cp1252 hook-output pipe on
    Windows), names the hook + the session id + "not recorded", and stays ASCII for an empty session id;
    `should_advise_locate_failure(session_id, scratch=tmp)` — the once-per-session guard added in the
    PR6 review (dev-env#740): a Stop hook fires every turn-end, so a persistently unlocatable transcript
    would re-toast every turn without it; pins advise-once-then-suppress, per-session (not global)
    keying, and the empty-session-id "always advise" fallback (can't dedupe -> fail toward visible);
    plus `get_pricing` (known models incl. a dated/suffixed id via substring match, and an unknown/empty
    model reported as unpriced) and `compute_cost` (the four-bucket per-million arithmetic, and
    `$0` for empty usage). Also (dev-env#804) `read_token_log_lines(path)` — extracted from `main()`'s
    previously-inline, unguarded `TOKEN_LOG.read_text(encoding="utf-8")` (which let a non-UTF-8 log's
    `UnicodeDecodeError` escape uncaught, silently dropping the current session's entire summary) so the
    degrade-to-fresh-log behavior is unit-testable: a missing, unreadable (`OSError`, incl. a directory
    path), or non-UTF-8 (`UnicodeDecodeError`) log all resolve to `[]`, and a real log round-trips its
    lines unchanged (same fix shape as item 42's `_bash_state.read_state`, dev-env#801); and
    `_count_turns` / `aggregate_session` — a happy-path smoke test each (pinning that the shared
    `_iter_file_lines_safely(path)` generator refactor didn't change normal behavior) plus the matching
    resilience case: a file of only invalid UTF-8 bytes degrades to the zero/None defaults instead of
    raising, so a corrupted subagent or session transcript no longer crashes `main()` before it can
    record anything (dev-env#804 — these two functions had no prior test coverage; kept to a smoke test
    plus the new behavior rather than backfilling exhaustive pre-existing-behavior coverage).
    `aggregate_session` also takes `last_turn_ts` as the newest assistant timestamp, not the last by
    file position: `/compact` re-appends earlier records with their original timestamps, and a fixture
    of two turns, a copy of the first and a `compact_boundary` pins the later turn's timestamp and a
    turn count of 2 (dev-env#1566). A `/review`
    finding on PR #808 found the two functions had each pasted an identical try/except-around-open()+
    for-loop scaffold; both now consume the shared `_iter_file_lines_safely` generator instead, exercised
    only indirectly through these same two functions' tests (it has no behavior of its own beyond what
    its callers already prove). A second `/review` finding on the same PR: `main()`'s existing-session
    dedup now writes `TOKEN_LOG` fresh (instead of appending) whenever `read_token_log_lines` returns `[]`
    — covering a missing, empty, *or* corrupted log, which it can't distinguish — so a corrupted log
    actually gets replaced instead of accreting unreadable growth forever; this branch lives entirely
    inside `main()`'s untested I/O and has no dedicated test, consistent with the convention below. Added
    in PR6 (the file had no test before): the migration moved the transcript-locate diagnostic onto the
    systemMessage channel and **dropped** the two per-turn stdout status echoes (invisible on a Stop hook,
    and a systemMessage in their place would be per-turn toast spam), which also cleared token-tracker's
    `_OUTPUT_CONTRACT_ALLOWLIST` entries (A + B) and its `_NONASCII_EMISSION_ALLOWLIST` entry (the
    `…`/`—` lived only in the dropped echoes) — verified by item 61's gate. `main()`'s remaining I/O
    (stdin parse, transcript locate, the log write/rewrite, the emission) is not covered (pure-helper
    convention); the emission channel is pinned by items 60/61 (`test_hookout.py` / the output-contract
    gate). `_count_turns` and `aggregate_session` count each API response once through
    `_token_pricing.ResponseTotals` (dev-env#1223): three records of one message id give the last record's
    usage and one turn, in a main file and a subagent; a later record with no tokens or a synthetic model
    changes nothing; records with no id stay separate; and an unhashable id skips that record instead of
    losing the session. A mixed fixture holds `aggregate_session` to `token-report.py`'s `read_transcript`,
    and its last record for one id is smaller than the one before, so a "largest wins" rule would fail.

    ```bash
    py -3 claude/scripts/tests/test_token_tracker.py
    ```

66. **journal-draft-worktree-guard test** — required when changing
    `claude/scripts/pre-tool-use-journal-draft-worktree-guard.py`. Two layers, mirroring item 33's
    (`canonical-mutate-guard`) convention: pure-function tests of `find_worktree_add_blocks()` (a
    bare `git worktree add <path> ... draft/YYYY-MM-DD` blocks unconditionally, no git subprocess
    needed and — unlike `find_checkout_candidates()` below — a leading `cd` provides NO exemption
    here, since this function needs no cwd at all; `-b <newbranch>` naming a *different* branch with
    `draft/YYYY-MM-DD` as a mere commit-ish startpoint is correctly NOT blocked, while `-b
    draft/YYYY-MM-DD` itself IS; `--detach` is never a candidate (a detached HEAD holds no branch
    ref); a mention inside a commit-message heredoc body does not trigger) and
    `find_checkout_candidates()` (ambient/`-C`-redirected `checkout`/`switch` of a
    `draft/YYYY-MM-DD`-shaped branch is a candidate with its redirect dirs captured, resolution
    deferred to `main()`; a `cd` anywhere DOES take this extractor's candidates out of scope, since
    resolving a target genuinely requires a real cwd; `checkout <branch> -- <path>` — a file
    restore, not a branch switch — is not a candidate, but a *trailing* `--` with nothing after it
    still switches branches and IS a candidate; a non-draft branch is not a candidate);
    `_worktree_add_target()`'s `-b`-present-vs-absent token scan (including a dangling `-b` with no
    value not raising) and its `--detach` short-circuit; and `_has_override()` (a leading
    `ALLOW_JOURNAL_DRAFT_WORKTREE=1` bypasses; the same text merely quoted inside a commit message
    does not). Plus end-to-end `main()` tests via subprocess against real throwaway git repos: `git
    worktree add` onto a draft branch blocked (exit 2) from any repo, including when preceded by an
    unrelated `cd`; a `-C` redirect at the (env-overridden) journal canonical, with the path
    rendered in **forward slashes** — matching the documented production convention, and load-
    bearing: `_tokenize()`'s `shlex.split(posix=True)` silently strips every backslash from a
    Windows-rendered path, so a test built via `str(Path(...))` would pass regardless of whether the
    canonical-matching logic is even correct — allowed (exit 0), the one legitimate case; the
    identical checkout with no redirect from a non-canonical cwd blocked (exit 2), naming the
    resolved (wrong) target; the override token bypassing the block; a non-draft `checkout main`
    allowed regardless of cwd; and malformed JSON / missing cwd / non-Bash `tool_name` / non-object
    JSON all failing open. A relative `-C` redirect resolving against the *command's* cwd (not the
    hook script's own process cwd) — the identical fix `_blockable_redirect_root` needed in item
    33's hook (dev-env#576/PR#584) — was verified manually against a real target during development
    and is exercised by the redirect test above; the resolution loop also shares a `toplevel_cache`
    across candidates within one command, the same memoization item 33's hook uses. Five gaps in
    this list (the `cd`-bypass on `find_worktree_add_blocks`, the tautological forward-slash-vs-
    backslash `-C` test, the trailing-`--`-still-switches case, the `--detach` false-positive, and
    the park-and-remove/park-only tests in item 26 below not actually verifying `git worktree
    remove` was invoked) were found by `/review` on the PR that introduced this hook and fixed
    before merge — each independently confirmed via a sabotage-then-reconfirm check (break the
    logic, watch the test fail, restore, watch it pass), not just re-read. See
    [ADR-105](adr/105-draft-branch-worktree-squat-guard.md).

    ```bash
    py -3 claude/scripts/tests/test_journal_draft_worktree_guard.py
    ```

67. **hook-liveness-check test** — required when changing `claude/scripts/hook-liveness-check.py`.
    Exercises the pure helpers offline (tmp dirs for heartbeat files, hand-built settings.json
    fixtures — never the live `claude/settings.shared.json`, so this suite's pass/fail doesn't drift with
    production wiring changes; [ADR-106](adr/106-hook-heartbeat-liveness-ledger.md);
    dev-env#745, PR8 of #717): `hook_names_from_command` (every script-basename-minus-`.py` after
    the launcher, matching the literal string each hook passes to `_hookutil.record_heartbeat` —
    a dispatcher command yields the dispatcher and every handler (ADR-151), trailing whitespace is
    tolerated, and a non-`.py` command and empty/`None` input both give `[]`);
    `wired_hook_events` (a settings.json fixture mapping each wired hook name to the union of
    events it's registered under; multiple matcher groups under one event — e.g.
    `journal-shard-write-advisory`'s real Bash/Write/Edit tripling — dedupe to a single event
    membership; a non-`.py` command contributes nothing; malformed structure at any level — a
    non-list event group, a non-dict group, non-dict hook entries, a non-dict top-level `hooks`
    key — degrades to skipping that piece rather than raising); `exempt_hooks` (a hook wired
    *exclusively* to `PostCompact` and/or `Notification` is exempt; a hook also wired to any other
    event — e.g. `awake-blocker`'s real `Notification`+`UserPromptSubmit`+`Stop` shape — is NOT
    exempt even though `Notification` is among its events; a hand-built empty event set is not
    exempt either, guarding the vacuous-subset case); `stale_hooks` (fresh/missing/old/malformed-
    content decisions against injected heartbeat files and a caller-supplied `now` — never the real
    clock; the boundary is inclusive on the healthy side, exactly `cadence_days` old is NOT stale,
    one second past it IS; an exempt hook is never flagged even with no heartbeat file at all;
    output sorted by hook name); `_age_desc` and `format_warning` (`.isascii()`-safe; names the
    stale hook(s); shows `"never recorded"` for `last_seen=None` and a one-decimal day count for a
    real stale timestamp; a whole-number `cadence_days` renders `"7 days"`, not `"7.0 days"`).

    Extended same-PR (`/review` findings on PR #752, recorded in
    [ADR-106's 2026-07-13 addendum](adr/106-hook-heartbeat-liveness-ledger.md)) with
    `format_self_check_failure` (`.isascii()`-safe; names the specific failure reason and the
    parsed hook count; text distinct from `format_warning`'s so the two failure classes are never
    conflated) and a cross-check test, `test_wired_hook_events_agrees_with_hook_wiring_module`, that
    runs `wired_hook_events()` and `tests/_hook_wiring.wired_script_events()` against the **real**
    `claude/settings.shared.json` and asserts agreement (modulo the `.py`-suffix convention) — a regression
    guard against the two deliberately-not-yet-consolidated parsers (see the ADR's Settings-parsing
    scope decision) silently drifting apart. `main()`'s stdin plumbing IS now covered: a behavioral
    layer drives the real hook end-to-end over stdin via subprocess, with HOME/USERPROFILE isolated
    to a temp dir (mirroring `test_stop_journal_stub_checkpoint.py`'s pattern, so
    `_hookutil.HEARTBEAT_DIR` and the once-per-session sentinel never touch the real
    `~/.claude/scratch/`) and `SETTINGS_PATH` overridden via the `HOOK_LIVENESS_SETTINGS_PATH` test
    seam. Seven cases: the healthy no-stale-hooks path is silent (own heartbeat just recorded, exit 0,
    empty stdout/stderr); a stale non-exempt hook (no heartbeat file at all) emits a model-visible
    `additionalContext` warning naming it; an unreadable/malformed settings.json emits the
    self-check-failure advisory rather than a silent exit; a settings.json missing this hook's own
    wiring emits the self-check-failure advisory (the review's core finding — this hook's own
    heartbeat previously stayed fresh even while this exact failure silently no-op'd); and the
    once-per-session debounce silences an identical second call in the same session while a
    different `session_id` still fires; and (dev-env#802) a >30-day-old orphaned heartbeat `.tmp`
    (`<hook>.ts.<pid>.tmp`) planted in the temp `HEARTBEAT_DIR` is swept by the new
    `cleanup_stale_sentinels("", scratch=HEARTBEAT_DIR, ext=".tmp")` call in `main()`, while a fresh
    in-flight `.tmp` and the live `.ts` ledger are spared. The writer side
    (`_hookutil.record_heartbeat`) is covered in
    item 27 above; the structural enforcement that every wired hook (including this one) actually
    calls it correctly is item 68 below.

    ```bash
    py -3 claude/scripts/tests/test_hook_liveness_check.py
    ```

68. **hook-heartbeat-guard structural gate** — required when changing which hooks are wired in
    `claude/settings.shared.json`, or any wired hook's `main()`. Mirrors
    `test_hook_safe_exit_guard.py` / `test_hook_output_contract.py`'s established AST-gate pattern
    ([ADR-106](adr/106-hook-heartbeat-liveness-ledger.md)'s 2026-07-13 addendum;
    dev-env#745, PR8 of #717 `/review`): asserts every currently-wired hook (discovered via
    `tests/_hook_wiring.py`, so the checked set self-updates with `claude/settings.shared.json` — never a
    hardcoded list) calls `_hookutil.record_heartbeat("<own-name>")` as the literal first statement
    of its own `main()` (after any docstring). Unlike its two precedent gates, ships with an
    **empty allowlist from day one** — PR8 made every wired hook compliant in the same change that
    introduced the gate, so there is no pre-existing debt to migrate; a newly wired hook must be
    compliant from its first commit. Pure-fixture self-tests pin the detector
    (`classify_heartbeat`) against: compliant (first statement, and first statement after a
    docstring); no `main()`; an empty `main()` (only `pass`); a docstring-only `main()`; the call
    present but not first; the call naming a *different* hook; a non-literal (variable) name
    argument (documented scope limitation — this is exactly the shape the gate itself caught in
    `hook-liveness-check.py`'s own first draft, which used a module-level `OWN_HOOK_NAME` variable
    instead of the literal, fixed immediately); the unqualified `from _hookutil import
    record_heartbeat` call shape (also out of scope by design); and an unrelated first call. The
    repo-wide gate then asserts zero non-compliant wired hooks against the real
    `claude/settings.shared.json` + `claude/scripts/*.py`.

    ```bash
    py -3 claude/scripts/tests/test_hook_heartbeat_guard.py
    ```

    ```bash
    py -3 claude/scripts/tests/test_hook_liveness_check.py
    ```

69. **journal-onboard-check sentinel test** — required when changing
    `claude/scripts/journal-onboard-check.py`. Drives the real hook end-to-end over stdin via
    subprocess, with HOME/USERPROFILE pointed at a temp dir (mirroring items 48/50/58's pattern):
    pins that a new session writes `scratch/journal_onboard_<session_id>.flag` via the now-shared
    `SENTINEL_PREFIX` + `_hookutil.sentinel_path()`/`cleanup_stale_sentinels()` convention — replacing
    a hand-rolled path that was never swept (dev-env#768; this single prefix accounted for 986 files
    at the 2026-07-10 hook-reliability assessment); that a repeat invocation for an already-acked
    session is a no-op; that a >30-day-old flag from an unrelated session is swept while a fresh one
    is kept; and that a missing `session_id` or malformed stdin JSON both fail open (exit 0). The
    `get_repo_name()` git subprocess and journal-home-detection logic (unchanged by this fix) are not
    exercised here.

    ```bash
    py -3 claude/scripts/tests/test_journal_onboard_check.py
    ```

70. **session-mode-prompt sentinel test** — required when changing
    `claude/scripts/session-mode-prompt.py`. Drives the real hook end-to-end over stdin via
    subprocess, with HOME/USERPROFILE pointed at a temp dir: pins that a new session writes
    `scratch/session_mode_ack_<session_id>.txt` and emits the `additionalContext` reminder; that a
    second prompt in an already-acked session passes through silently (no output); that a
    >30-day-old marker from an unrelated session is swept via
    `_hookutil.cleanup_stale_sentinels(SENTINEL_PREFIX, ext=".txt")` — the generalized `ext` parameter
    this dev-env#768 fix added (see item 27) — while a fresh marker is kept; and that an automated
    (XML-tagged) prompt is still suppressed after adding the cleanup call. Two further cases cover the
    ADR-138 bypass-mode carve-out (dev-env#1041): a `permission_mode: "bypassPermissions"` payload gets
    the content-authoring precedence note *appended to* — never replacing — the base mode reminder, and
    `plan`/`auto`/`default`/empty/missing all get the base reminder only. Both assert on the injected
    `additionalContext` payload rather than importing the text constant, so a change that builds the
    string correctly but fails to reach stdout is still caught; see also item 95, which pairs this
    suite with the guard hook that enforces the same rule. `MARKER_DIR`/`LOG_PATH`
    were changed from a hardcoded absolute-path string to a `Path.home()`-derived one in the same fix
    (identical real-world value, but now honors HOME/USERPROFILE) — the hardcoded string had silently
    defeated this test's own HOME-redirection isolation on first write, caught while authoring this
    test file and cleaned up before landing (no stray files left on the real machine).

    ```bash
    py -3 claude/scripts/tests/test_session_mode_prompt.py
    ```

71. **sweep-scratch-debris test** — required when changing `claude/scripts/sweep-scratch-debris.py`.
    Exercises `find_stale()`/`sweep()` offline against real `tempfile.TemporaryDirectory()` fixtures
    (no real `~/.claude/scratch`): pins that `KNOWN_PATTERNS` is a non-empty list of well-formed
    `(prefix, ext)` pairs; a structural safety net asserting none of the module docstring's
    documented "deliberately excluded" filenames (`awake.lock`, a per-hook `hook-heartbeat/*.ts`,
    `token-sessions.jsonl`, a `baseline_<repo>_<branch>.json`) match any `KNOWN_PATTERNS` glob, so a
    future edit can't accidentally widen a prefix to catch one of them; `find_stale()`'s
    prefix/ext/age filtering; `sweep(apply=False)` reporting counts/bytes without deleting;
    `sweep(apply=True)` deleting only stale matches across multiple families independently in one
    pass; and no crash when the scratch directory is absent. This is the one-time/on-demand utility
    used to force-clear the existing backlog (dev-env#768 — 513 files / 1,303 bytes removed across
    `journal_onboard_*`/`session_mode_ack_*`/`disk_space_check_*` at merge time; the 11 other
    already-self-cleaning families reported zero backlog, confirming they were already compliant)
    rather than waiting for each hook's own next natural invocation to self-clean.

    ```bash
    py -3 claude/scripts/tests/test_sweep_scratch_debris.py
    ```

72. **baseline-tests gc test** — required when changing `claude/scripts/baseline-tests.sh`.
    Drives the real script end-to-end against throwaway git fixtures (a bare "origin" + a working
    clone, mirroring item 34's `merge-stale-pr.sh` pattern) via both sourced-function calls
    (`branch_name_raw`, `branch_exists_locally`, `branch_exists_remotely`, `branch_is_gone`,
    `read_baseline_meta_batch`, `cmd_gc` — the file is now sourcing-safe via a `BASH_SOURCE` guard
    at its own tail instead of an unconditional `main "$@"`) and real subprocess invocations
    (`baseline-tests gc`, `baseline-tests snapshot`). Pins the branch-existence-based cleanup this
    test file exists for (dev-env#778, a follow-up from dev-env#768/PR#777, which deliberately
    excluded this snapshot family from its own age-based sweep — see `sweep-scratch-debris.py`'s
    module docstring, item 71 above): a baseline is kept when its branch still exists locally, kept
    when it exists only on `origin` (pushed, then deleted locally — the remote check queries the
    real remote via `git ls-remote`, not a stale local remote-tracking ref), removed only when
    confirmed gone in both places, and — the conservative-on-uncertainty guarantee this design
    centers on — kept whenever the remote check itself fails (an unreachable `origin`), since
    `branch_exists_remotely` returns a three-way result (exists / confirmed-absent / check-failed)
    and only confirmed-absent counts as gone. Also pins that `gc` scans only the CURRENT repo's own
    `baseline_<repo>_*.json` files (a different repo's file sitting in the same scratch dir is
    never even touched, by construction of the glob) and never guesses on malformed JSON, a
    well-formed envelope missing the `branch` field, or a file whose NAME matches the current
    repo's glob but whose own envelope content names a different repo (a hand-edited/corrupted
    file) — all three are kept, matching this codebase's convention elsewhere for irreversible-ish
    cleanup (e.g. item 71's `sweep()` never counting a failed unlink as removed). `cmd_snapshot` is
    proven to auto-invoke `gc` on its way out (a fake `test_command` emits minimal valid Jest
    `--json` output so no real jest/npx install is needed) — sweeping a stale, unrelated
    gone-branch baseline in the same run that writes the new one, without touching the baseline
    snapshot just wrote for the branch actually checked out. Every fixture repo explicitly
    overrides `core.hooksPath` to an empty directory, since this machine sets it globally and a
    throwaway fixture's `commit`/`push` would otherwise invoke dev-env's own real git hooks (e.g.
    the pre-push lockfile-drift guard).

    **`/review` on the PR that introduced this item found two ship-blocking correctness bugs and a
    reliability hang risk, all fixed before merge (see [ADR-030](adr/030-baseline-test-failure-policy.md)'s
    2026-07-16 amendment for full detail) — this test file's coverage grew specifically to pin
    each one:**
    - `cmd_snapshot` originally stored the *sanitized* branch name (`branch_name_sanitized()`,
      slashes replaced with dashes for the filename) in the JSON envelope's `branch` field, but
      `cmd_gc` compares that field against *real* git refs — which never contain the sanitized
      form. Since this repo's own branch-naming convention (`feat/`, `fix/`, `config/`, `chore/`,
      `draft/`) always contains a slash, `gc` would delete the just-written baseline on nearly
      every real invocation, silently (`cmd_gc || true`). Every other fixture branch name in this
      file is deliberately slash-free, so nothing else exercises this. Fixed by adding
      `branch_name_raw()` and storing *that* (not the sanitized form) in the envelope; the
      sanitized form is now used only for the filename. `test_kept_branch_with_slash_in_name` (a
      direct `cmd_gc` call) and `test_snapshot_with_slashed_branch_name_survives_its_own_gc` (the
      full `git checkout -b feat/...` → `snapshot` pipeline) both pin the fix — the second is the
      exact end-to-end shape the review caught and is the more important of the two.
    - `branch_exists_remotely` originally passed a bare branch name straight to `git ls-remote
      --heads origin`, which git matches as a `*/<name>` suffix — a sibling branch merely ending in
      `/<name>` (e.g. `topic/foo` when checking `foo`) falsely reported "present". Fixed by
      extracting just the ref-name column from the output and requiring an exact match against
      `refs/heads/<branch>`. `test_branch_exists_remotely_suffix_sibling_not_false_positive` pins
      the original bug's shape; `test_branch_exists_remotely_prefix_sibling_not_false_positive`
      (a sibling sharing only a string *prefix*, e.g. `foo-bar` vs `foo`) pins that the fix's own
      exact-match approach doesn't introduce the mirror-image false positive a naive
      substring-based fix would have.
    - The `git ls-remote` call had no timeout and did nothing to suppress interactive credential
      prompts — since it now runs on `cmd_snapshot`'s hot path (every `new-branch` in an opted-in
      repo), an unreachable `origin` or a stale credential cache could hang branch creation
      indefinitely (this machine's own git credential helper GUI is documented elsewhere in this
      repo to hang non-interactively). Fixed with `GIT_TERMINAL_PROMPT=0 GCM_INTERACTIVE=never
      timeout 10`. Not separately unit-tested (a real hang is not practical to construct in a
      test); `test_kept_when_remote_check_itself_fails` continues to cover the resulting "check
      failed → keep" behavior once a failure occurs, by whatever means.
    - Two Windows-specific fixes surfaced *while writing* the new tests, not by `/review`: (1) the
      performance fix batching `read_baseline_meta`'s per-file `node -e` spawn into one
      `read_baseline_meta_batch` call initially piped bash-side POSIX-style paths (e.g.
      `/tmp/tmp.XXXX/...` from a test's own `mktemp -d`) to `node` over stdin — unlike an argv or
      environment variable, Git Bash's MSYS2 layer does not auto-translate a POSIX path handed to a
      native Windows binary over a pipe, so `node.exe` silently misread every path (including
      well-formed files) as a nonexistent literal path and reported them all as unparseable. Fixed
      by normalizing every path through `cygpath -m` (a single extra subprocess call for the whole
      batch, not one per file) before the pipe. (2) `read_baseline_meta_batch` echoes back
      whatever path form it was fed *after* that normalization, so
      `test_read_baseline_meta_batch_ok_and_skip_together`'s expected value has to be built from
      `cygpath`'s own output, not the original bash-constructed path string, or the test fails
      against otherwise-correct behavior.

    ```bash
    bash claude/scripts/tests/test-baseline-tests-gc.sh
    ```

73. **`_repo_target` shared-module test** — required when changing `claude/scripts/_repo_target.py`
    or the six hooks that delegate to it (`post-pr-merge-project.py`, `pr-merge-reminder.py`,
    `posttooluse-inert-advisory.py`, `post-pr-merge-pull.py`, `stop-tile-enumeration-gate.py`,
    `post-tool-use.py`).
    Exercises the pure resolver offline (no I/O — the module is pure): `repo_from_flag` (the
    `--repo`/`-R` flag in both `=` and space forms — the `=` form three of the five copies
    silently missed, dev-env#482 — strict GitHub slug, case preservation, the `(?<!\S)`
    standalone-token lookbehind rejecting a mid-word `-R`, the internal `mask_quoted_spans` that
    blinds a `--subject` "-R other/repo" decoy, and a non-slug value -> None); `merge_args` /
    `create_args` (the quote-aware statement-bounding, incl. the dev-env#667 chained create+merge
    cross-contamination case in both statement orders — each resolves its OWN invocation's flag —
    and the dev-env#660 quoted-`&&`/bare-`&` no-early-truncation boundary while a genuine chained
    `&&` still bounds it); `repo_from_pr_url` / `pr_number_from_pr_url` / `iter_pr_urls` and
    `issue_number_from_issue_url` / `iter_issue_urls` (scheme-agnostic, strict slug,
    multiple-in-order, and the deliberate **no-internal-masking** contract — the caller decides
    masking, so a URL inside a quoted `--subject` is still matched here); and `positional_number`
    (the bare token, the internal `mask_quoted_spans` decoy safety of dev-env#650, and that a digit
    inside a URL / a `--flag=12` value / a hyphenated branch name is not a standalone token). The
    six consumers each delegate to this module and keep their own suites (items 12/14/15/18/28/48)
    green, with per-bug regression cases added for #482 (equals form + chained-flag scoping), #569
    (`load_config` scoped via `effective_merge_dir`), #667 (chained create+merge), and #685
    (tile-gate URL fallbacks masked with `mask_prose_flag_values`). See
    [ADR-111](adr/111-shared-repo-target-resolution.md) — the module ends the per-site ADR-050
    amendment treadmill (Amendments 14/15/17/18/19/20/21) for the repo-flag/URL/number concern.
    Also (dev-env#831) pins that `merge_args`/`create_args` keep a `--repo` / PR-number on a
    continued line of a multi-line invocation — `_invocation_args` now strips backslash-newline
    continuations (via `_hookio.strip_line_continuations`) before the `[^\n…]` region regex — while
    a real top-level `&&` after a continuation still bounds the region. Also (dev-env#838, ADR-111
    Amendment 1) pins the sixth-consumer additions: `repo_from_flag` normalizing a full-URL /
    `github.com/`-host-prefixed / `www.` `--repo` value to the bare `owner/repo` (the optional
    non-capturing host prefix that folds in `post-tool-use.py`'s former `_REPO_HOST_PREFIX_RE` and
    fixes the same latent `github.com/owner` mis-capture in the other five), and `issue_create_args`
    — the `gh issue create` counterpart of `create_args` — with basic, chained-sibling-not-leaked,
    and continuation cases. Also (dev-env#986, ADR-050 Amendment 23) pins `repo_from_rest_merge_path`
    / `pr_number_from_rest_merge_path` — the two-step REST merge fallback's `repos/<owner>/<repo>/pulls/<N>/merge`
    path, deliberately split into two INDEPENDENT regexes rather than one combined capture: `gh api`'s
    own documented `{owner}`/`{repo}` URL templating (https://cli.github.com/manual/gh_api) means a
    genuine invocation can carry the literal placeholder text, which this module has no way to resolve
    without a network round-trip, so `repo_from_rest_merge_path` correctly returns `None` for that
    shape rather than the literal placeholder string — while `pr_number_from_rest_merge_path`, which
    has no such templating to worry about, still resolves the PR number independently of whether the
    repo half is a real slug or a placeholder (the original combined-regex design lost both on this
    exact shape, a review finding: detection succeeded but PR-number extraction silently failed right
    alongside the repo). Also pins non-confusion with a `/pull/N` web URL ("pulls" vs. "pull").
    Also pins (dev-env#1468) that `repo_from_flag` reads the attached `-Ro/r` form but not `-r` or a
    quoted `-Rx/y`, and that `repo_from_gh_repo_prefix` reads an inline `GH_REPO=o/r` (quoted or a
    github.com URL) before `gh pr merge` only, not before another command, inside a quoted value or
    after an `echo`, and returns a value that isn't `owner/repo` (`$R`) as written, which
    `is_repo_slug` then rejects.

    Since [dev-env#1143](https://github.com/brownm09/dev-env/issues/1143) the module also holds
    `extract_pr_number_from_command`, `extract_repo_from_command` (moved from `post-pr-merge-project.py`,
    whose suite still covers them in depth) and `merge_target`. `test_merge_target_shapes` pins a
    positional number, `--repo`, a quoted PR URL, no argument, decoys in `--subject`, a decoy in an
    earlier `echo`, and a non-merge command. `test_no_hook_confirms_without_the_commands_pr` fails if any
    of the six merge-consequence hooks calls `confirm_merge_via_gh(None, ...)` again (ADR-050 Amendment
    34). The behavioural side is in `test_usage_snapshot.py`, `test_pr_merge_reminder.py` and
    `test_hookio.py`.

    ```bash
    py -3 claude/scripts/tests/test_repo_target.py
    ```

74. **session-mode-report test** — required when changing `claude/scripts/session-mode-report.py`.
    Exercises the pure `parse_log()` / `build_rows()` / `filter_rows()` helpers offline against a
    synthetic JSONL fixture (a real tempfile, no live `~/.claude/scratch` log): pins that a
    multi-prompt session's startup mode resolves to its **earliest** `ts` entry rather than
    whichever line appears first in the file — the fixture deliberately writes the later
    (`bypassPermissions`) prompt before the earlier (`plan`) one, so this also proves the
    lexicographic-`ts` comparison, not file order, drives the selection; that a malformed
    (non-JSON) line and a line with no `session_id` are both counted in `stats` rather than
    raising; `build_rows()`'s classification (an `automated_suppressed`/`<scheduled-task>` entry is
    `"automated"` and never flagged even though it started in `bypassPermissions`) and flagging (an
    interactive session starting in anything other than `plan` IS flagged; one starting in `plan`
    is not); and `filter_rows()`'s three flags (`--non-plan-only`, `--interactive-only`,
    `--since`) against the same fixture. A behavioral layer drives the real `main()` against
    fixture files: a clean fixture exits 0; a prompt containing an em-dash, smart quotes, and an
    emoji also exits 0 without a `UnicodeEncodeError` (pins `_force_utf8_streams()`'s stdout/stderr
    reconfiguration — a *redirected* Windows stdout falls back to the narrow cp1252 locale encoding
    rather than the console's native UTF-16 path, and this report echoes `prompt_prefix` verbatim);
    and a missing log path returns non-zero with the error on stderr. Read-only, stdlib-only report
    utility — no `_winsubp` import, no live git/gh call to mock. Not a wired hook (no
    `settings.json` entry): it is the on-demand report a maintainer runs against
    `session-mode-prompt.py`'s append-only log (item 70 above) to audit which sessions started off
    the `defaultMode: "plan"` setting — see ADR-027 background, named in the script's own
    docstring.

    ```bash
    py -3 claude/scripts/tests/test_session_mode_report.py
    ```

75. **Unreachable-code lint (pylint `unreachable` / W0101)** — required before any PR touching
    `claude/scripts/*.py` or `claude/scripts/tests/*.py`. `run-pylint-unreachable.sh` runs pylint
    with `--disable=all --enable=unreachable`, a single-check invocation covering ONLY pylint's
    dead-code-after-`return`/`raise`/`continue`/`break` detector (a pure control-flow check,
    independent of type annotations) — catching the dev-env#813 class of bug (a trailing `return` in
    `_resolve_worktree_scope()` that could never execute, only noticed by hand during an unrelated
    refactor) that nothing else in this suite caught. mypy's `--warn-unreachable` was evaluated and
    rejected: it skips the bodies of untyped functions by default, and there is no clean way to run
    "just unreachable" without either bringing the whole tree to mypy-clean or grep-filtering a wave
    of unrelated type errors. Ruff has no unreachable-code rule at all
    ([astral-sh/ruff#970](https://github.com/astral-sh/ruff/issues/970) still lists pylint's W0101 as
    unimplemented). SKIPs (exit 0) with an install hint when pylint is absent, matching
    `run-shellcheck.sh`'s convention — but unlike shellcheck, CI installs `pylint==4.0.6` explicitly
    (see `.github/workflows/hook-tests.yml`), so it is NOT self-skipped there. Auto-discovered by
    `run-hook-tests.py`, so it runs as part of the whole-suite command too. Originally scoped to
    `claude/scripts/*.py` only (dev-env#815 / PR #818), with widening to
    `claude/scripts/tests/*.py` explicitly deferred as a follow-up in ADR-112's "Considered
    alternatives"; dev-env#821 does that widening — same tool, same single check, wider glob
    (68 → 134 files scanned), zero new findings surfaced. See
    [ADR-112](adr/112-unreachable-code-lint-check.md).

    ```bash
    bash claude/scripts/tests/run-pylint-unreachable.sh
    ```

76. **Testing-index parity gate** — required when changing the `## Testing` index in `CLAUDE.md` or `docs/TESTING.md`; asserts both files carry identical, contiguous item numbers and titles (the ADR-114 two-file sync rule), and no item past 118, because a new test takes no number (`LAST_NUMBERED_ITEM`, dev-env#1309, ADR-074 Amendment 1). The freeze check counts any numbered line past 118, bold or not and indented or not, and two more checks hold it: no item number is used twice, since `items_of` builds a dict and a repeat would otherwise vanish from every check, and the highest item equals the constant. Pure offline file parse (no subprocess/network/git); auto-discovered by `run-hook-tests.py`, so it gates CI on every PR. Exists because the merge-time numbering-collision gate (ADR-074) reads only the CLAUDE.md index against `origin/main` — it never opens `docs/TESTING.md` — so cross-file drift (an item added to one file but not the other, or one number titling different tests) had no mechanical guard. Added from `/review` findings on PR #855.

    ```bash
    py -3 claude/scripts/tests/test_testing_index_parity.py
    ```

77. **experiment-verdict-gate test** — required when changing `claude/scripts/stop-experiment-verdict-gate.py` (ADR-115). Pins the Stop hook that nudges when a session states a process-experiment conclusion with no `/experiment-audit` run. Verdict-language detection: each of the four operative idioms fires ("the spike failed", "experiment was a success", "adopt the challenger", "challenger outperformed ..."), while a bare unit-test "the test failed", meta-discussion that keeps words between the experiment noun and the outcome word, and — the load-bearing rigor-docs guarantee — verdict wording confined to a `Write`/`Edit` `tool_use` input (a session authoring an ADR/report) all do NOT fire. Also pins the suppressors (the `[experiment-audit]` marker in assistant text, a `/experiment-audit` command wrapper, and the "skip experiment audit" user override — a `tool_result`/compact-summary mention of the phrase does not waive), the `evaluate()` composition, the cp1252-encodable reminder, and the end-to-end behavior (fire → exit 2 on stderr with empty stdout; audit-ran / skip / no-verdict / docs-editing / `stop_hook_active` → exit 0; the once-per-session sentinel suppresses a second fire; empty/non-dict stdin → exit 0 fail-open). Structural compliance (heartbeat, safe-exit fail-open, output-contract channel, settings wiring) rides the shared PR3/PR8 gates (items 61/62/63/68), which auto-discover the hook once it is wired in `claude/settings.shared.json`.

    ```bash
    py -3 claude/scripts/tests/test_stop_experiment_verdict_gate.py
    ```

78. **worktree-recovery recipe + runbook-parity gate** — required when changing `claude/scripts/_worktree_recovery.py`, the orphan block message in `claude/scripts/pre-tool-use-worktree-path-check.py`, or the `docs/REFERENCE.md` "Worktree deregistration recovery" runbook (dev-env#862, [ADR-116](adr/116-single-source-worktree-recovery-recipe.md)). Three layers, all pure offline file parse — no subprocess, network, or git. **(1) Rendering:** `recovery_recipe()` emits every `RECOVERY_STEPS` command in order with the `<canonical>`/`<orphan>` path placeholders substituted (in a **single pass** — chained `.replace()` is order-dependent and could rewrite a canonical path containing the literal `<orphan>` into the destructive step), leaves `<branch>` unsubstituted (the hook cannot read an orphan's HEAD), and stays `.isascii()`. That ASCII constraint is kept for the **raw** exit-2 stderr channel this hook moves to under dev-env#865 — today's `_block()` uses `json.dumps`, whose default `ensure_ascii=True` would already escape non-ASCII on the wire, so the constraint is insurance rather than a live requirement. Also pins the load-bearing *safety* invariants on the `destructive`/`conditional` flags rather than on list position: `worktree repair` is first, every destructive step is `conditional`, a salvage/capture step precedes the first destructive one, and no destructive step is rendered as a numbered item — the failure a position-only test misses is a stressed reader executing a numbered list top-to-bottom, not a reordering. **(2) Runbook parity:** the REFERENCE.md runbook fence's *runnable* lines must **equal** `RECOVERY_STEPS`' commands in order (modulo the named `RUNBOOK_ONLY_COMMANDS` allowlist), and must not reintroduce `rm -rf` or `checkout main`. Equality over runnable lines, not substring containment: the original substring form let **four** separate drift mutations pass — every step commented out, `rm -rf`/`checkout main` injected, a step swapped while its text survived only in a `# (formerly: …)` comment, and the destructive step hoisted to first. The section scanner is also deliberately fence-aware — the runbook's own `# 1. …` shell comments are indistinguishable from `#` headings by prefix, and a fence-blind scan ends the section early and yields an empty code block, i.e. the parity check would pass **vacuously**. Both failure modes were hit and fixed during authoring, so treat `_section()`, `_runnable_lines()`, and the equality assertion as safety-critical. **(3) Anti-regression:** the dev-env#751-disproven `worktree add --force` *or* `-f` form (both verified to fail identically) must not appear as a prescription. Two complementary passes, **neither claimed exhaustive**: an AST pass over non-docstring string literals in `claude/scripts/*.py` — comments never reach the AST, so prose explaining *why* the form fails is exempt by design while a prescription is caught — and a text pass over runnable fenced lines in the live docs, skills, and routines. Known, deliberate gaps: the AST pass does not see `+`/`%`/`.format()`/f-string-variable/`bytes`/`join()` constructions, and neither pass scans `claude/scripts/tests/`, since a test asserting the form is *absent* necessarily contains it. The matching regex bounds the verb→flag gap and excludes backticks and pipes, so it cannot span a markdown code-span or table-cell boundary — an unbounded version matched 874 characters across a whole hooks-table row. `docs/adr/` is exempt as a historical record: ADR-024's 2026-06-06 addendum legitimately quotes the then-believed-correct recipe, and ADR-116 supersedes it rather than rewriting it. The recipe itself was re-derived from a throwaway-fixture matrix against git 2.37.1.windows.1 rather than inherited — see ADR-116's evidence table, including that `worktree repair` exits 1 on success *and* on failure with the same message (so step 2 is the only reliable signal) and that plain `add` does *not* tolerate a non-empty target (correcting dev-env#862's own report).

    ```bash
    py -3 claude/scripts/tests/test_worktree_recovery.py
    ```

79. **remote-read hygiene lint** — required when adding or changing anything under `claude/` that
    reads a file from a remote ref. Flags the [dev-env#602](https://github.com/brownm09/dev-env/issues/602)
    / [#877](https://github.com/brownm09/dev-env/issues/877) failure class: a `git show <ref>:<path>`
    paired with `2>/dev/null`. MSYS path conversion **deterministically** mangles that argument
    whenever the path has a leading-dot segment (`origin/main:.gitignore` → `origin\main;.gitignore`);
    git exits non-zero, the redirect swallows the `fatal:`, and the empty output reads exactly like
    "absent" — so the check reports *clean* rather than erroring, which is why nothing caught it for
    three live instances in the `/review` skill ([ADR-120](adr/120-review-skill-absence-checks-over-api.md)).
    Scans every **tracked** file under `claude/` (git's own file list, not a filesystem walk),
    **excluding `claude/scripts/tests/` and `claude/hooks/tests/`** — for the reason ADR-116's
    anti-regression pass already established (item 78): a gate asserting a pattern is absent
    necessarily contains that pattern, and this script's own diagnostic `echo` lines are
    executable rather than comments, so a self-scan flags it every time. Nothing in those two
    directories performs a remote read to decide an absence, so the exclusion costs no real
    coverage. ⚠️ **`git ls-files` lists tracked files only**, so a not-yet-committed script is
    invisible to it — verify any change to this gate with the file staged (`git add -N`), never
    from a clean working tree. That blind spot (ADR-117 item 5, *Visibility blind spots*) is
    exactly how this gate passed locally and then failed in CI on its first run.
    Deliberately keys on the **co-occurrence** of `git show` and `2>/dev/null` on one line rather
    than on `git show <ref>:<path>` alone — the sanctioned `MSYS_NO_PATHCONV=1 git show …` form
    carries no `2>/dev/null`, so it never trips, which is what makes a static lint viable here where
    ADR-117 rejected a `PreToolUse` hook. Comments (`#`) and Markdown blockquotes (`>`) are stripped
    before matching, so a file may *document* the hazard — `claude/skills/review/SKILL.md` and
    `claude/CLAUDE.md` both do, at length — without being flagged. One `git grep` searches every file, since two `grep`
    launches per file ran it past the runner's limit on a busy machine (dev-env#1685), and a
    `git grep` error fails the lint rather than reading as clean. No network; auto-discovered by `run-hook-tests.py`, so it
    gates CI on every PR. Exit 1 on any offender, with the offending file and real line numbers.

    ```bash
    bash claude/scripts/tests/check-remote-read-hygiene.sh
    ```

80. **reconcile-pending-tiles test** — required when changing
    `claude/scripts/reconcile-pending-tiles.py` (dev-env#869, dev-env#882, dev-env#958,
    dev-env#950, [ADR-118](adr/118-tile-persistence-shards.md) + its Amendments 1, 3, and
    5). Pins the
    UserPromptSubmit hook that re-surfaces tiles whose cards lapsed (they expire after 7 days; the
    older chips died on an app restart). Pure offline fixtures — the live `gh` boundary (`fetch_repo_issue_states`)
    is untested per this repo's fixture-only convention, but everything *around* it is:
    `lookup_states`' injectable `fetch`/`clock`, plus the two pure helpers the REST migration
    deliberately factored out of the subprocess call so its hazards stay coverable
    (`issue_states_from_rows`, `should_stop_paging`).

    Four properties carry the real risk and get the most coverage:

    **(1) URL validation gates a destructive path.** Unlike its `reconcile-open-prs.py`
    model, this reconciler's remove branch `unlink`s the shard — so a mis-resolved `--repo`
    answering `CLOSED` destroys a payload that cannot be reconstructed, and `gh --repo`
    accepts a `HOST/OWNER/REPO` form, making an unvalidated `url` a redirect primitive.
    Pinned: foreign and crafted hosts (`evil.com`, `github.com.evil.com`, a `userinfo@`
    prefix, an explicit port, a `githubusercontent` subdomain), bad owner/repo characters
    (space, `;`, `:`), non-string/garbage input, and — the load-bearing one — that a shard
    failing validation survives even when the state oracle says `CLOSED` for everything.
    **Two of these cases were failing when first written and drove fixes to the
    implementation, not to the test:** `ssh://github.com/o/r` passes a `netloc`-only check
    (hence the added `https` scheme requirement), and `../..` is spelled entirely from
    characters `^[A-Za-z0-9._-]+$` admits (hence the added dot-segment rejection). Treat
    both as regression pins, not hypotheticals.

    **(2) The issue number comes from the filename, never the URL.** Pinned directly (a
    shard named `42.json` whose `url` claims issue 999 and whose `issue` field is absent
    still resolves to 42, and 42 is what gets looked up), so even a URL passing every check
    cannot redirect the lookup to a different issue in the same repo. The corrupt case — an
    `issue` field contradicting the filename — is skip-and-keep: the disagreement is itself
    evidence the shard cannot be trusted to drive a delete.

    **(3) Cost scales with repo count, not shard count.**
    `test_lookup_states_one_fetch_per_repo` asserts 9 shards across 2 repos cost exactly 2
    `gh` calls. This is the cold-start guard: shards accumulate un-pruned across the whole
    window before the reader lands, so a per-shard `gh issue view` would fan out into N
    sequential subprocess spawns on the *first* prompt — against a `gh` with documented
    quota-exhaustion history (dev-env#769). Also pinned: a per-repo fetch failure yields
    `None` for that repo only; an issue absent from the fetched page resolves to `None`
    (never `CLOSED` — absence must not delete a live tile's payload); a non-dict fetch
    return degrades to unresolved rather than raising; the wall-clock budget stops further
    fetches (so a hanging `gh` degrades instead of letting the hook be killed mid-flight and
    lose the whole index); and an empty plan issues zero subprocess calls. Since dev-env#882
    the fetch also receives each repo's requested numbers — pinned, because dropping that
    argument breaks nothing visible: the fetch would just walk its full page cap on every
    repo, every session, silently.

    **(4) The REST transport's two silent hazards** (dev-env#882). Moving the lookup off
    GraphQL onto the `core` bucket introduced two failure modes that a naive test passes
    straight through, which is why both rules live in the pure `issue_states_from_rows`
    rather than in the `--jq` payload projection or the untested subprocess call.

    *PR rows.* REST models a pull request as an issue, so `GET /issues` returns both,
    distinguished only by a `pull_request` key — the GraphQL predecessor filtered them
    server-side and needed no such check. Issues and PRs share **one** number sequence per
    repo, so the hazard is not a collision between two live objects: it is a shard whose
    number names a PR, which without the filter resolves to that PR's state and is unlinked
    on a closed one. Pinned three ways: a full REST-shaped row (`pull_request` as an object,
    exactly what the API returns) is dropped and its number left *absent* rather than
    resolved; the `--jq`-projected `pull_request: true` shape classifies identically, so the
    projection can never quietly become classification logic living in an untested jq string;
    and `pull_request: null` still counts as a PR, because keying on *presence* means a future
    projection change degrades to everything-unresolved-and-kept rather than to a mis-prune.

    *State case.* REST answers lowercase `"open"`/`"closed"` where GraphQL answered uppercase,
    and `should_remove_tile` compares `"CLOSED"` without case-folding. Skipping normalization
    leaves the hook **inert** rather than fixed — fail-safe in direction, but a total loss of
    pruning that nothing reports. `test_rest_closed_row_prunes_end_to_end` therefore runs raw
    REST rows all the way through `lookup_states` → `reconcile_tiles` → `unlink`, because a
    per-function assertion still passes when normalization is dropped; only the full chain
    goes red. The existing `should_remove_tile("closed") is False` case is now the paired
    regression pin: it is what keeps the predicate strict so the boundary must normalize.

    *The jq projection.* `_ISSUE_PROJECTION` decides what shape reaches
    `issue_states_from_rows` and cannot be executed offline (`gh` owns the jq), so it is pinned
    **structurally** — it must detect `pull_request`, re-emit it, and never `select(` rows away.
    Added from this file's own `/review` (dev-env#886), which found it referenced by no test at
    all: the natural simplification `[.[] | {number, state}]` drops the marker as redundant since
    Python does the filtering, at which point PR rows arrive indistinguishable from issues and a
    shard numbered like a closed PR is unlinked — with every other test here still green. Same
    spirit as the AST scan of the `emit_advisory` call site: pin the properties that make it safe,
    not its exact spelling.

    *The page/lookup budget invariant.* `fetch_repo_issue_states` deliberately carries no deadline
    of its own; the constants are balanced so `MAX_ISSUE_PAGES * GH_CALL_TIMEOUT <=
    LOOKUP_BUDGET_SECONDS` and one hanging repo exhausts the budget exactly, after which
    `lookup_states` skips the rest. That property lived only in a comment until the same review
    flagged it. Widening the issue window by bumping `MAX_ISSUE_PAGES` — plausible, since REST
    rows include PRs and 100 rows resolved only 65 issues in the live run — would otherwise double
    the per-repo worst case against an unchanged budget with nothing going red, the symptom being
    a slow first prompt in a session nobody is timing.

    *Pagination.* `should_stop_paging` ends the per-repo walk on any of four rules — a short
    or unusable page, nothing requested, every requested number resolved, or a row below
    `min(wanted)` (REST `GET /issues` is created-desc and GitHub assigns numbers in creation
    order, so crossing that floor means every later page is older still). The floor test reads
    raw rows, PRs included, since they share the sequence. Both wrong directions are bounded
    and safe and the tests say so: stopping late costs one extra page, stopping early costs a
    kept shard.

    Beyond those: the conservative keep/remove contract (`CLOSED` removes; `OPEN`, `None`,
    unknown, and lowercase `closed` all keep), the ADR-056 no-clobber guarantee inherited
    from the open-PR shards (the survivor file is asserted **byte-identical**, not merely
    present), cross-project discovery with numeric ordering, junk tolerance (unparseable /
    non-numeric-named / non-object shards are skipped and **never deleted**), race-tolerant
    `rmdir` (a shard written after the unlink survives the cleanup), and that pruning is
    scoped to dirs this run emptied so an unrelated empty `tiles/` is untouched.

    **(5) Orphaned-deletion classification** (dev-env#958, dev-env#950,
    [ADR-118](adr/118-tile-persistence-shards.md) Amendment 5). A tile shard's `unlink()`
    above is a raw filesystem delete, never git-committed, so an orphaned deletion can sit
    uncommitted in the shared canonical indefinitely — the same failure shape
    [ADR-119](adr/119-day-rollover-draft-branch-and-orphaned-shard-deletions.md) §3 already
    solved for open-PR shards, mirrored here with two genuinely tile-specific departures.
    Pinned: the exact-porcelain-code deletion filter (only ` D`/`D ` count; `AD`/`RD`/
    `DD`/`DU`/`UD` land in the hands-off `other` bucket, never `deleted`), rename handling
    (keep only the destination path) and backslash normalization; that `classify_tile_deletions`
    buckets by confirmed state into `closed`/`open`/`unverified`/`skipped` (renamed from the
    open-PR model's `merged`/`open`/`unverified`/`skipped`, since an issue closes rather than
    merges); a filename/embedded-`issue` mismatch routes to `unverified` while a *missing*
    embedded `issue` field does **not** (a deliberate, narrower departure from the open-PR
    model's stricter check, matching `make_tile`'s existing on-disk tolerance); the probe
    count/deadline budget reports rather than drops what it could not reach; and — the
    security-relevant pin with no open-PR analog —
    `test_classify_tile_deletions_rejects_crafted_host_in_committed_url`, which proves `repo`
    is derived through the same strict `repo_from_issue_url` the primary loop uses, never a
    raw URL split, since this path reads `url` from `git show HEAD:<path>` (committed
    history) rather than a live, already-validated shard field.

    The second departure: state re-confirmation for a deletion candidate is **one
    `gh api repos/<repo>/issues/<n>` call per candidate**, deliberately never folded into the
    batched `fetch_repo_issue_states` property (3) above pins. That batch is a
    recency-windowed view (bounded pages, newest-created-first) — sound for a *pending*
    tile's issue, which is recent by construction, but not for an orphaned deletion, which by
    definition already survived at least one uncommitted session: while it sits uncommitted
    the repo keeps creating issues, and every one created pushes an already-resolved issue
    one position deeper into that window until it silently falls outside it. A dedicated
    single-item lookup has no such decay. `check_issue_state` reuses the already-tested
    `issue_states_from_rows([row])` rather than a second parsing implementation, so it is not
    independently pinned; its correctness rides entirely on that shared function's own
    coverage in (4) above.

    `format_deletion_message` gets the same single-pure-formatter treatment `format_message`
    already has (rather than `reconcile-open-prs.py`'s untested inline-in-`main()` shape):
    every bucket, the unsafe-path fallback to manual inspection, the OPEN-issue warning with
    its `git checkout HEAD --` restore hint, the hands-off `other` report, and the
    mid-merge case are each independently pinned. One property specific to this file's
    design: mid-merge suppresses only the deletions-bucket text (closed/open/unverified/
    skipped) — the hands-off `other` report needs no git mutation to be safe, and is asserted
    to survive mid-merge suppression identically to the normal case, mirroring
    `reconcile-open-prs.py`'s own `main()`, which reports its `other` bucket unconditionally
    regardless of merge state.

    A dedicated test documents, as a live assertion rather than a comment, that the primary
    loop's realistic worst case — `LOOKUP_BUDGET_SECONDS + MAX_ISSUE_PAGES * GH_CALL_TIMEOUT`,
    not `LOOKUP_BUDGET_SECONDS + GH_CALL_TIMEOUT` alone — already **exceeds**
    `HOOK_TIMEOUT_SECONDS`, because `lookup_states` only gates the *start* of each repo's
    fetch, so a repo whose fetch starts just under the budget can still run its own full
    per-repo worst case on top of what earlier repos already consumed. (An earlier version of
    this test asserted the opposite — a false exact-equality claim that directly contradicted
    this same file's pre-existing `test_page_budget_cannot_outrun_the_lookup_budget`; both of
    `/review`'s independent subagents caught the contradiction, confirmed by direct
    execution before the fix landed.) Given that there is no fixed slack to safely assume,
    `deletion_advisory_time_remains` gates the *entire* deletion-advisory pass — not just
    probing — on actual elapsed time against `HOOK_TIMEOUT_SECONDS`, and is pinned directly
    at its boundary conditions (comfortably inside the floor, exactly at it, and past it).
    `partition_known_closed` is pinned separately: a deletion matching this run's own
    `reconcile_tiles` output is pre-seeded into the `closed` bucket without a probe, and an
    empty `removed[]` sends every deletion to probing as before. `safe_for_command` gained a
    test for the tightened `SAFE_TILE_PATH_RE` (`[0-9]+\Z`, not `\d+$`): a non-ASCII digit
    stem (which Python's `int()` — and so `shard_number` — would otherwise accept) and a
    trailing newline are both now rejected. `_safe_branch_label` (mirrored in
    `reconcile-open-prs.py`) is pinned to pass a safe branch name through unchanged, replace
    an unsafe one (shell metacharacters, spaces) with a fixed placeholder, and render `None`
    as `DETACHED` — and `format_deletion_message` is pinned to route the branch parameter
    through it and to single-quote the `git -C` target path.

    Two output-contract tests close the [ADR-098](adr/098-dev-env-sync-advisories-to-stdout.md)
    loop, which is the failure mode that would make this whole feature silently inert: one
    asserts the planned emission is exit-0 **stdout** carrying `additionalContext` with
    `stderr is None` and no `systemMessage` (stderr reaches no one on UserPromptSubmit at
    exit 0; `systemMessage` is the *user* toast, while the tile index exists for Claude to
    act on), and one is an **AST scan of the hook's own call site** confirming it passes a
    *literal* `"UserPromptSubmit"` with `audience="model"` — per `_hookout`'s migration
    note, a dynamic event would make `plan_emission` raise into the fail-open guard and
    vanish while still passing an end-to-end "emitted nothing" test.

    Structural compliance (heartbeat, safe-exit fail-open, output-contract channel, settings
    wiring) rides the shared gates — items 61/62/63/68 — which auto-discover the hook from
    `claude/settings.shared.json`; no registry edit was needed to bring it under them.

    `project_dirs` is no longer *behaviourally* tested here — dev-env#881 hoisted it into
    `_journal_shards.py` and its behaviour is pinned once in item 21. What remains is a one-line
    identity pin (`project_dirs is _journal_shards.project_dirs`) asserting this hook still resolves
    to that shared helper. This file is where the third copy was born: the tile reader duplicated
    `reconcile-open-prs.py`'s helper rather than conflict with in-flight PR #873, with a docstring
    note deferring the hoist — so it is exactly where a future copy-paste would land again.

    **(6) A bounded, verified digest** (dev-env#1082). The index lists at most `MAX_SHOWN` rows,
    newest spawn first (`rank_pending`), and `verify_shown` spends a single-issue lookup on each row
    about to be shown whose state is still unknown, skipping a row it finds closed and showing the
    next one in its place. Pinned: the ranking; that only rows that will be shown are looked up, and
    a closed one is skipped and refilled; that the probe count and the deadline stop it; and that
    `format_message` marks a shown row it could not check `[unverified]` and puts the hidden rows on
    one count line saying how many of them were not checked. The 8-second verify window comes from a
    measurement (one GET took 0.51-0.67s on 2026-12-10); at 5s a live run over 673 shards left 2 of
    the 10 shown rows unverified, at 8s none.

    ```bash
    py -3 claude/scripts/tests/test_reconcile_pending_tiles.py
    ```

81. **new-day-journal-check day-rollover + stale-canonical-recovery test** — required when changing `claude/scripts/new-day-journal-check.py` (ADR-119, amended for dev-env#911). Pins the pure helpers behind check 4 (day rollover): `branch_date` (parses `draft/<date>`, including the documented `-recovery` and other suffixed forms that exist on the remote today; returns None for `main`, feature branches, and malformed/unpadded dates, so no false rollover fires) and `mismatched_stub_paths` (deliberately one-sided — only a stub dated *after* the branch is the rollover failure; older-dated stubs are branch-lineage artifacts already covered by `stale_draft_artifacts`/`unmerged_draft_branches`, and including them buried the 6 real hits under 27 unrelated ones on the first live run). Also pins that non-convention filenames — the ones compose's own glob would not match either — are ignored, and that a branch on its own date reports nothing. The git-reading helpers (`canonical_current_branch`, `branch_stub_paths`) and `day_rollover_message` are subprocess boundaries, left untested per this repo's fixture-only convention. The dirty-canonical caution is also pinned to name the 24-hour stale test and the clean fix, so it cannot go back to contradicting the rule (ADR-119 Amendment 2). `composed_dates_on_main` and `composed_project_dates_on_main` are pinned, with `subprocess.run` stubbed, to count only a journal directly in `sessions/<project>/`, so a report, retro or memory audit never marks its date composed (dev-env#1206, dev-env#1209). Check 3 runs against a real bare origin and clone with only the merged-PR lookup faked: a kept branch with no commits after its day's last merged PR is not flagged and one with them is, a later merge moves the cutoff, `main`'s own commits on a branch cut later are not late, a suffixed branch is reported by its full name, a tip at its `reconciled/<branch>` tag is silent until a newer commit lands, a late commit with only an open-PR shard is not flagged, a late parent under an older-dated child is found, a branch name with shell characters is never reported, and a day with no PR at either head, today's branch, an uncomposed day and a failed lookup report nothing, with the failure logged. A spent time budget stops the check. The tests share one process but not the hook's import-time clock: the file's `main()` spends that clock before running anything, so a test reading it fails on every run, and the fixture helper gives each check its own and raises on any failure the check would log, so a spent budget can't turn a finding into `[]` or pass a test expecting `[]` (dev-env#1288). The warning is pinned to name who acts and to give a command per branch (dev-env#1262). Check 6 (remote-ahead, dev-env#1111) runs `remote_today_not_in_head` against a real bare origin and two clones, one per machine: the other clone's pushed `draft/<today>` tip missing from HEAD gives the advisory, merging that tip clears it, a remote branch for another day only gives none, and once today is composed on `origin/main` the stale remote-tracking ref the squash-merge leaves behind gives none. A `main()` test pins that the advisory names the branch, the fetch / checkout / `merge --ff-only` recovery, the plain-merge fallback when the fast-forward fails on divergence, and the no-force-push rule, and prints once per sentinel window. Check 2 and the open engineering-journal PRs (dev-env#1571) are pinned through `main()`: a worktree session gets the incomplete-journals message (draft dates, a `/journal-compose <date>` suggestion, and no check 1 or 3 output), the open PRs share that one message, a failed `gh` leaves the PRs out and prints nothing when there are no draft branches either, the message is told once per session even past the recheck window, a quiet run re-checks after it, and a partial read (a failed `gh` or a failed `ls-remote`) is read again later, telling only the items not yet told, then stops once both sources have read. The `main()` tests stub `stale_canonical_recovery_message` too, so they never read, or check out, the real journal canonical. Each fixture (the late-commits pair, the two clones, the canonical) is built once per process and copied per test, its remote and hooks path named relative to the clone, and the 20 real-repo tests run four at a time after every other test, holding a lock only while they point the hook's module globals at their fixture: 418 process launches became 250, and a run on a loaded machine went from 68 to 216 s down to 26 s (dev-env#1644). `open_journal_prs` is pinned, with `subprocess.run` stubbed, to make one `gh pr list` call, sort its lines by PR number, and return None when `gh` fails or is missing. This item and item 111 also cover `_journal_late.py`. The leftover-edit commit this hook runs before check 5 (dev-env#1699) is `_journal_leftover.commit_idle_edits`, covered end to end by `test_journal_leftover_edits.py`.

    Check 5 (stale-canonical self-healing, ADR-119 Amendment 1) gets the same pure-function treatment for `stale_canonical_recovery_decision` (named `_decision`, not `format_*` like its sibling `format_day_rollover`, since a non-None return here also authorizes the checkout, not just advisory text — a PR #912 review finding) — silent on today's branch, a non-draft branch, any dirty tree regardless of idle time, under-threshold idle, and unknown idle time; fires only when clean AND idle >= `STALE_CANONICAL_IDLE_MINUTES` (15); a regression pin asserts dirty short-circuits before idle_minutes is even consulted. Unlike every other check in this file, check 5's action is a REAL `git checkout main`, not just advisory text, so it ALSO gets five real-repo end-to-end tests — the one deliberate departure from this item's "subprocess boundaries are left untested" convention, justified because only a real repo can prove the single most important safety property: a dirty tree is never actually checked out. These drive the real `stale_canonical_recovery_message()` against a disposable throwaway git repo (borrowing the init-a-real-repo fixture technique from `test_journal_canonical_guard.py`'s `_init_throwaway_repo`, backdating commits via `GIT_AUTHOR_DATE`/`GIT_COMMITTER_DATE` instead of sleeping) and assert on the repo's actual branch afterward: today's branch is never touched even when artificially idle; a dirty stale branch is never checked out (and the uncommitted change itself survives untouched); a recently-committed (<15min) stale branch is left alone; **a branch with an ancient tip commit but JUST checked out is left alone** (the PR #912 review regression pin — see `canonical_head_idle_minutes`'s docstring for why idle time is measured from HEAD's own reflog, not the branch's tip-commit time); and a clean, sufficiently idle stale branch is actually restored to `main`. The test runner's per-test exception handling was widened from `except AssertionError` to also catch generic `Exception` (matching `test_journal_canonical_guard.py`'s pattern) so an unexpected real-git-subprocess failure in one of these fixtures reports as a single clean `ERROR:` line instead of aborting the rest of the suite.

    ```bash
    py -3 claude/scripts/tests/test_new_day_journal_check.py
    ```

82. **composed-output stray-terminal-scan test** — required when changing `claude/scripts/_composed_output_scan.py` or `claude/scripts/validate-composed-output.py` ([ADR-121](adr/121-composed-output-stray-terminal-scan.md), dev-env#894). Pure offline string scan — no disk, network, or subprocess. Pins the **real** 2026-07-11 corruption (engineering-journal#183) verbatim as a fixture, asserting each check independently rather than "some finding exists": the non-indented `Please specify which branch` / `See git-rebase(1)` lines trip `signature` (lines 4, 5, 11) while the indented command lines trip `progress-summary-indent` (lines 7, 11), so a regression in either check still leaves the incident caught. Also pins that the finding carries the **full** offending line, since the welded-on real sentence (`ADR count now at 101+.`) is exactly what blind deletion would destroy. Exemptions are pinned against the three real false-positive sites that made fence-awareness mandatory (`career-playbook/2026-06-21-…:75`, `dev-env/2026-07-02-…:392`, `dev-env/2026-07-13-…:190` all quote `fatal:` inside fences), plus the **meta case** — a journal *about* this bug names the signatures in inline code spans, including a ``` ``double-tick span containing `single` ticks`` ``` that a naive ``` `[^`]*` ``` regex splits and leaks. Fence mechanics: info strings, tilde fences, `~~~` inside a ``` block not closing it, a shorter closer not closing a longer opener, an unclosed fence running to EOF (CommonMark), and the delimiter lines themselves counting as fenced. Anchoring: `fatal: `/`hint: ` match only at line start, so "Git printed the fatal: line" is not a hit. Section bounds: the indent check starts at `## Progress Summary`, stops at the next heading of any level, reopens on a second such heading, and ignores blank indented lines.

    ```bash
    py -3 claude/scripts/tests/test_composed_output_scan.py
    ```

83. **journal-compose-replay conflict-recovery test** — required when changing `claude/scripts/journal-compose-replay.sh` or the Step 10.5 recovery block in `claude/skills/journal-compose/SKILL.md` ([ADR-104](adr/104-journal-compose-conflict-recovery-diff-and-replay.md) + Amendment 1, dev-env#890). Drives the **real** script against throwaway fixture repos (`mktemp -d`, `git update-ref refs/remotes/origin/main` standing in for a remote) — no network, no auth, no `gh`.

    Two fixtures split on the script's contract. **Fixture A** (exit 0) covers the mechanical paths: an `M` and an `A` that only the draft branch touched replay from `$PREV`; a `D` main left alone is removed; a `D` both sides made is a clean no-op; an open-PR shard main never had is restored (the dev-env#787 case); and a `README.md` both sides changed in *disjoint* regions is 3-way merged with **both** edits surviving. **Fixture B** (exit 2) covers the contested paths, each asserted to leave `origin/main`'s content intact on disk: an overlapping `M` (the literal dev-env#890 shape — two composes inserting a row at the same entry-table head), an add/add with no common ancestor to merge against, a delete/modify, and a shard `origin/main` deleted, which must be reported as `SHARD_RESTORE_SKIPPED` rather than resurrected ([ADR-119](adr/119-day-rollover-draft-branch-and-orphaned-shard-deletions.md)). **Fixture C** pins that every precondition failure exits 1, never 0 or 2.

    Two assertions exist specifically because they caught real bugs during authoring, and both are invisible to a markdown-only fix:

    - **Conflict markers never reach the work tree.** Both fixtures grep the whole tree for `^<<<<<<<`/`^>>>>>>>`. `merge-file -p` writes to stdout precisely so a conflicting merge leaves the on-disk file untouched.
    - **`core.autocrlf true` is set on every fixture, on every platform.** `git show` emits the stored LF blob while the checked-out file is CRLF, so a merge mixing work-tree content with blob content sees *every* line as changed and a trivially disjoint merge conflicts. The script reads all three sides as blobs; this config is what lets the test tell the difference. The same run surfaced that `MSYS_NO_PATHCONV=1` is all-or-nothing per command — applied to `git -C "$WT" show`, it also stops `-C`'s path from being translated and git cannot find the repo — hence the `cd`-subshell form in `show_blob`.

    Fixture C also pins that the scratch-dir **fallback** cleans up after itself. When the fixed scratch path is absent — which is the case on CI, running as a different user — the script creates its own temp dir, and the `EXIT` trap must `rmdir` it rather than leaking one per run. `JOURNAL_COMPOSE_REPLAY_SCRATCH` exists solely to make that branch reachable from a machine where the fixed path *does* exist; `TMPDIR` is pointed at a private directory so the assertion is deterministic rather than a racy count of the shared temp root.

    **Fixture D** pins the caller's pathspecs rather than the script's logic ([ADR-104](adr/104-journal-compose-conflict-recovery-diff-and-replay.md) Amendment 2, dev-env#1109). It reads both Step 10.5 replay calls out of `claude/skills/journal-compose/SKILL.md`, asserts it found exactly two (so an extraction that matches nothing fails instead of passing vacuously), and runs the real script with each call's pathspecs. The fixture is the 2026-10-12 incident shape: the draft composes one project and, under a project with **no stubs**, adds a tile shard and deletes a closed tile's shard and a merged PR's shard. All three must be replayed, because Step 10.5 deletes the draft branch afterward. Against the pre-fix SKILL.md, which listed only the composed projects, this fixture failed 9 assertions.

    **Fixture E** pins the tile-shard add/add rule ([ADR-118](adr/118-tile-persistence-shards.md) Amendment 7, dev-env#1093), from the 2026-09-04 incident shape: two sessions each added `tiles/<N>.json` for one issue. With the draft's spawn later, the draft's shard is kept; with main's later, main's is; the run exits 0, `TILE_SHARD_KEPT` names both choices and a NOTE asks for them in the PR body. A non-tile add/add in the same fixture still exits 2. Against the script before the rule, it failed 6 assertions (both tile paths went to `MANUAL_RECONCILE`, exit 2).

    **Fixture F** pins the README date resolver ([ADR-104](adr/104-journal-compose-conflict-recovery-diff-and-replay.md) Amendment 5, dev-env#1598). Both sides compose a different day into a bounded-format folder README and a root README with one project section. F1 (draft older) and F2 (draft newer) must exit 0, list both READMEs in `README_RESOLVED`, keep the later day's paragraph, "Where to start" and project bullets, hold every Entries row from both sides in date order, and print a `README_NOTE` naming each choice and the dropped text, with no carriage return in it. F3 (the same day on both sides) must exit 2 with the note "same date". Fixture B's overlapping README adds 4d (`README_RESOLVED` stays `none` when a README is not in the bounded format) and 4e (its `README_NOTE` says the resolver refused it, exit 3). The resolver's own shapes, including every refusal, are unit-tested in `test_journal_readme_merge.py`.

    Deliberate scope gap: the caller-side contract (that Step 10.5 actually stops on exit 2 before committing) is prose in the skill, not code, so it is unenforced here — the same limit ADR-104 already accepted for bash embedded in a markdown skill.

    ```bash
    bash claude/scripts/tests/test-journal-compose-replay.sh
    ```

84. **README index-parity gate** — required when changing `claude/scripts/tests/test_readme_index_parity.py`, or when adding/removing/renaming any file in `claude/scripts/tests/` or `claude/scripts/` ([ADR-122](adr/122-directory-index-readme-parity-gate.md), dev-env#901). Pure offline file parse — no subprocess, network, or git. The directory<->README analogue of item 76 (`test_testing_index_parity.py`, which gates `CLAUDE.md` <-> `docs/TESTING.md`): here the two hand-maintained per-file indexes `claude/scripts/tests/README.md` (dev-env#822) and `claude/scripts/README.md` (dev-env#830) are checked against the directories they claim to index. Neither directory's tooling reads its README — `run-hook-tests.py` discovers tests by glob and Claude Code loads scripts by their `settings.json` wiring — so a file with no row still works and the index rots invisibly; by the time the gate was written both had drifted (missing rows, plus header counts that were stale and, in `claude/scripts/README.md`, self-contradicting: it stated both "79 files" and "76 files" for the same 82-file set).

    Four checks per indexed directory, table-driven over a per-directory `DirSpec` (directory, README, first-column exemptions, the frozen number of rows, and the check for a file's own entry), each README parsed once in `setUpClass` (matching the item-76 sibling):

    1. **Row coverage** — every indexable file (a top-level `.py`/`.sh`/`.ps1`/`.js` — `.js` since dev-env#1417, when `switchyard-lane.js` was the first — excluding `README.md`, subdirectories, and the exemption set) appears in some table's **first** column, or carries its own entry. First column, not "mentioned anywhere": a prose cross-reference is not an index entry. A first cell may legitimately name two files (a shared module's paired tests, e.g. ``` `test_winsubp.py`, `test_pyw_stdio.py` ```) — both count. In `claude/scripts/tests/` a new test's own entry is, in its first 10 lines, one line starting `Required when` with text after it, and one starting `Run:` that names the file. Only a file the runner discovers qualifies, so a support module takes an exemption, and the unit tests in `TestHasOwnEntry` pin the accepted and refused shapes (dev-env#1309). In `claude/scripts/` a new script's own entry is one line in its first 10 lines starting `Purpose:` with text after it, in a docstring or comment so it changes nothing about how a hook, module, `.sh` or `.ps1` file runs; The line may also open a `<#` block or a prefixed docstring (`r"""`), or be a JSDoc block's ` * ` line (never a `*/` close), and the text after `Purpose:` can't be just a docstring's closing quotes or a block's `*/`. `TestHasPurposeLine` pins 14 accepted and 8 refused shapes, a `.ps1` after `#Requires`, inside a `<# #>` block and on its opener among them (dev-env#1311), plus 4 refused JSDoc shapes, and `TestFirstColumnNames` reads a first-column name of each of the four extensions (dev-env#1417). Accepted gap, stated in the gate's docstring: the check reads text, not syntax, so a code line starting `Purpose:` in the first 10 lines would count.
    2. **No orphan rows** — every first-column filename exists on disk, catching a rename or delete that updated the file but not its row.
    3. **Exemptions are real and indexed** — each exempt file both exists and appears *somewhere* in the README, so an exemption can never silently hide a file's deletion. The current exemptions are `_hook_wiring.py`, `_heartbeat_isolation.py` and `_throwaway_repo.py` in `claude/scripts/tests/`, which are deliberately indexed in the **second** column (with a `—` first cell) because they are test-support infrastructure, not tests.
    4. **Frozen rows** — neither README has more first-column names than it had when its rows were frozen: 118 in `claude/scripts/tests/README.md` (`FROZEN_TEST_ROWS`, dev-env#1309) and 115 in `claude/scripts/README.md` (`FROZEN_SCRIPT_ROWS`, dev-env#1311), because a new row would conflict with the next PR that adds one. It's a ceiling, so removing a file leaves room for one row, and zero rows fails too, so a parse that finds nothing can't pass.

    Neither README carries a file count or a `### Title (N)` heading count any more, so the checks that gated them are gone: every new file changed those lines, which made any two file-adding PRs conflict (dev-env#1309 for the tests README, dev-env#1311 for the scripts README). Before dev-env#1309, a since-removed check reported a `.ps1` in the tests directory as uncovered; check 1 does that now. Item 84's known-bad references for the scripts README are built by `test_testing_index_merge.py`: a script with neither a row nor a `Purpose:` line, and a new row, both refused; two rows added at the same point, which conflict. Verified during authoring that raising `FROZEN_SCRIPT_ROWS` to 116, or ignoring the `Purpose:` line, turns that test red.

    ```bash
    py -3 claude/scripts/tests/test_readme_index_parity.py
    ```

85. **skill-file-size-guard test** — required when changing `claude/scripts/pre-tool-use-skill-file-size-guard.py` ([ADR-127](adr/127-skill-file-size-guard.md), dev-env#939). Two layers: pure-function tests against the imported module (`_is_skill_md` case-insensitive basename matching, `resulting_write_size` UTF-8 byte counting vs. char counting, `resulting_edit_size`'s substitution logic, `current_file_size`, `load_limit_bytes`'s config fallback matrix), plus subprocess end-to-end tests driving the real hook over stdin.

    Notable pins: the hard-limit boundary is strictly greater-than — `test_write_at_exactly_limit_bytes_passes` and `test_write_one_byte_over_limit_blocks` both exercise the exact edge, since a limit is a ceiling a file may legitimately reach, not a value that itself blocks. The block predicate compares against BOTH the limit and the file's current on-disk size (`size > limit AND size > current_size`) — `test_edit_shrinks_but_stays_over_limit_passes` starts from an oversized fixture and shrinks it by a genuine amount that still leaves it over the limit, and must NOT block (an oversized file must be trimmable incrementally across multiple edits, not just in one all-at-once edit); `test_edit_grows_already_oversized_file_still_blocks` confirms the shrink allowance isn't a blanket bypass for already-oversized files. `resulting_edit_size` compares and substitutes on a line-ending-normalized copy of `current`/`old_string`/`new_string`, then re-applies the file's own line ending when measuring the final size: `test_resulting_edit_size_multiline_old_string_matches_crlf_file` pins the regression this fixes directly — a real bug found by `/review`, verified against the real `Edit` tool, where a byte-literal comparison never matched a multi-line `old_string` against a CRLF file, so the guard silently never enforced the limit on any multi-line CRLF edit; `test_resulting_edit_size_reapplies_crlf_to_new_string_newlines` pins that `new_string`'s `\n` bytes are correctly re-measured as `\r\n` on a CRLF file, not counted literally (which would undercount by one byte per inserted line); `test_resulting_edit_size_preserves_crlf_bytes` covers the simpler single-line case. `test_resulting_edit_size_non_unique_without_replace_all_returns_none` pins that a non-unique `old_string` with `replace_all` unset fails open rather than estimating a misleading size, matching the real `Edit` tool's own refusal in that case. `test_resulting_edit_size_old_string_not_found_returns_none` and `test_edit_nonexistent_file_fails_open` pin the fail-open contract for the cases where the real Edit tool would independently refuse the call anyway, so a wrong size estimate here can never cause an incorrect write. `test_load_limit_bytes_non_dict_root_falls_back` and its end-to-end counterpart `test_hook_config_non_dict_root_still_blocks` pin a second `/review`-found regression: a syntactically valid but non-dict `hook-config.json` root used to raise `AttributeError` past the fail-open handler, silently disabling the guard for that call.

    Scope gap: `Bash`-based writes to a `SKILL.md` (redirects, heredocs, `cp`/`tee`) are not covered — same deferral `pre-tool-use-worktree-path-check.py` ([ADR-024](adr/024-worktree-path-guard-hook.md)) documents for itself.

    ```bash
    py -3 claude/scripts/tests/test_skill_file_size_guard.py
    ```

86. **skill-file-size-advisory test** — required when changing `claude/scripts/skill-file-size-advisory.py` ([ADR-127](adr/127-skill-file-size-guard.md), dev-env#939). Same two-layer shape as item 85, but every Layer-2 test writes a real on-disk fixture file rather than relying on `tool_input` content, since this `PostToolUse` hook always `os.path.getsize()`s the file *after* the write/edit already landed — there is no "resulting size" to estimate.

    Notable pins: the warn threshold is inclusive (`>=`) — `test_file_exactly_at_warn_threshold_advises` and `test_file_one_byte_under_warn_threshold_silent` pin the boundary in the opposite direction from item 85's guard hook, since a watermark is a "you're here or past it" signal rather than a ceiling. `test_bash_tool_name_not_matched` pins that this hook is deliberately **not** wired to the `Bash` matcher, unlike its neighbor `journal-shard-write-advisory.py` — a `SKILL.md` read/cat via Bash must not trigger it. `test_load_bytes_config_independent_override` confirms `skill_file_size_warn_bytes` and `skill_file_size_limit_bytes` fall back to their own defaults independently, so configuring one never silently moves the other; `test_load_bytes_config_non_dict_root_falls_back` / `test_hook_config_non_dict_root_still_advises` pin the same non-dict-config-root regression fix as item 85. The dedup sentinel (`_hookutil.sentinel_path()`, keyed on `session_id` + a hash of `file_path`) is pinned by `test_dedup_second_call_same_session_same_file_silent` (a second call for the same session+file is silent), `test_dedup_different_files_same_session_both_advise` and `test_dedup_different_session_same_file_both_advise` (the key is genuinely per-session-per-file, not a blanket suppression), and `test_no_session_id_skips_dedup_always_advises` (a payload with no `session_id` can't be deduped, so it always advises rather than silently going quiet).

    ```bash
    py -3 claude/scripts/tests/test_skill_file_size_advisory.py
    ```

87. **`_skill_file_size` shared-module test** — required when changing `claude/scripts/_skill_file_size.py` ([ADR-127](adr/127-skill-file-size-guard.md) Addendum, dev-env#939). Direct pure-function coverage of `is_skill_md()` and `load_config()` — the basename match and `.claude/hook-config.json` loader shared by both size-guard hooks, extracted from what was previously near-duplicated logic in each hook (held in sync only by a prose comment). `test_load_config_non_dict_root_falls_back` iterates a list, string, and number as config roots, confirming each falls back to defaults rather than raising `AttributeError`. Both hooks' own test files (items 85/86) also exercise this module indirectly through their thin wrapper functions (`_is_skill_md`, `load_limit_bytes`, `load_bytes_config`).

    ```bash
    py -3 claude/scripts/tests/test_skill_file_size.py
    ```

88. **journal-shell-write-guard test** — required when changing `claude/scripts/pre-tool-use-journal-shell-write-guard.py` ([ADR-129](adr/129-journal-shell-write-guard.md) + Amendment 1, dev-env#961, dev-env#962). Two layers: pure-function tests against the imported module (`journal_path_kind`, `find_bash_redirect_targets`, `find_tee_targets`, `find_serializer_journal_mentions`, `find_powershell_write_targets`, `find_journal_shell_writes`, `_is_overridden`, `_might_write_journal_content`), plus subprocess end-to-end tests driving the real hook over stdin. 63 cases as of Amendment 1 (grown from the original 39 after `/review` on PR #962 found 16 findings, all fixed and pinned in the same PR).

    Notable pins, original design: `test_find_bash_redirect_targets_heredoc_declaration_line` pins the `_mask_first_line_quotes` `<<`-neutralization fix for the classic `cat <<'EOF' > <journal-file>` shape. `test_find_journal_shell_writes_heredoc_body_mention_not_triggered`, `_git_add_commit_push_not_triggered`, `_rm_remove_item_not_triggered`, `_plain_reads_not_triggered`, and `_mkdir_new_item_directory_not_triggered` together pin every documented-legal operation on these paths as explicitly out of scope.

    Notable pins, Amendment 1 (each pins a `/review` finding fixed post-merge-checkpoint, before merge): `test_find_bash_redirect_targets_escaped_apostrophe_in_prose` is now the single most important test in the suite — an unquoted `\'` (the standard Bash apostrophe-in-prose workaround) silently defeated detection until `_neutralize_unquoted_escaped_quotes` was added; its sibling `_trailing_backslash_before_close_quote_not_regressed` pins that this fix does NOT break a single-quoted string legitimately ending in a literal backslash (a blind, context-free version of the fix regressed exactly this case, caught only by re-testing pre-fix behavior directly). `test_find_powershell_write_targets_sub_expression_read_not_a_target` and `_quoted_log_message_not_a_target` pin that only the cmdlet's actual bound path argument counts as a target, not any journal-shaped mention anywhere on the line. `test_find_journal_shell_writes_powershell_cmdlet_gated_on_tool_name` pins both the `tool_name`-gating and segment-start-anchoring fixes for a Bash command merely containing a cmdlet-shaped word. `test_find_powershell_write_targets_backslash_windows_path` pins that `_tokenize_line`'s `posix=False` switch preserves Windows backslash paths. `test_find_journal_shell_writes_node_e_continuation_line_write` and `_py_c_continuation_line_write` pin detection of the exact dev-env#904 incident shape (the write target on a later physical line than the interpreter invocation), previously undetected entirely. `test_find_journal_shell_writes_cross_repo_false_positive_not_triggered`, `_sessions_component_self_sufficient`, and `_relative_path_needs_journal_cwd` pin `_target_is_genuinely_journal`'s sessions-or-cwd gate against an unrelated repo's same-shaped file. `test_main_powershell_env_override_bypasses_block` and `test_is_overridden_powershell_env_assignment_applies_forward` pin the new `$env:ALLOW_JOURNAL_SHELL_WRITE=1` PowerShell override form; `test_main_override_does_not_exempt_unrelated_later_segment` pins that a Bash override no longer exempts an unrelated later segment. `test_find_journal_shell_writes_multiline_quoted_argument_is_a_known_accepted_gap` pins a deliberately-unfixed residual gap (a redirect hidden by a preceding multi-line quoted argument) as an explicit, asserted decision rather than an unexamined one. `test_might_write_journal_content_true_for_every_marker`/`_false_for_ordinary_commands` pin the cheap pre-filter added for performance (a first, regex-based attempt measured SLOWER than the walk it was meant to replace; the shipped plain-`in`-check version measured a genuine ~24x speedup — see the ADR amendment for the full benchmark).

    ```bash
    py -3 claude/scripts/tests/test_journal_shell_write_guard.py
    ```

89. **session-start-sync test** — required when changing `claude/scripts/session-start-sync.py`
    or `claude/scripts/_worktree_liveness.py`. Two files, since the hook's auto-fix eligibility
    depends on the shared liveness check this PR also extended. 61 cases in
    `test_session_start_sync.py` and 18 in `test_worktree_liveness.py` as of ADR-130 Amendment
    1 (a two-pass adversarial `/review` on the introducing PR found and fixed several defects
    before merge — most notably `resolve_default_branch` not stripping the `origin/` prefix
    `git symbolic-ref --short refs/remotes/origin/HEAD` retains, and `tree_clean` counting
    untracked files as dirty — both of which silently disabled the auto-fix feature entirely
    despite the original 44/17-case suite passing; see the ADR for the full finding list).

    `test_session_start_sync.py` exercises every pure decision/formatting helper offline (no
    subprocess, no network, no git): `is_valid_ref_name` (ordinary names accepted, a
    leading-dash name and an empty string rejected — the Amendment-1 argument-injection
    defense); `resolve_default_branch` (the corrected `"origin/main\n" -> "main"` shape,
    verified live against real repos before the fix landed; `origin/HEAD` unset -> `"main"`
    fallback; blank stdout -> fallback; a non-`main` default's prefix stripped correctly);
    `is_canonical_checkout` (worktree-list entry 0 matches, a linked worktree does not, an
    empty or undeterminable worktree list fails safe to `False`, and — pinning the
    identity-vs-value-comparison fix — a distinct string object with the same path value still
    matches); `resolve_compare_ref` (a tracked branch's own upstream wins, a
    detached/untracked branch falls back to `origin/<default-branch>`, and the fallback itself
    respects a non-`main` default); `can_autofix`'s full truth table (the all-true baseline,
    plus one case per individually flipped condition — not-canonical, off-default-branch,
    ahead>0, an *unmeasurable* (`None`) ahead count treated the same as a positive one, dirty,
    concurrent-session — each alone forcing `False`); `classify_block_reason`'s fixed
    precedence (not-canonical > off-default-branch, naming detached HEAD specifically >
    unmeasurable ahead count, its own named reason distinct from "diverged" > diverged, naming
    the ahead-count > dirty tree ("tracked files," not just "uncommitted," post-fix) >
    concurrent session), including two precedence tie-break cases (diverged beats dirty;
    unmeasurable beats both diverged and concurrent-session); all four message formatters
    (`[session-start-sync]` tag, repo/branch/SHA-truncation/pluralization content, the
    divergence clause only appearing when `ahead_count > 0` — and omitted, not crashing, when
    it's `None` — the untracked-branch softened-wording case vs. the tracked/detached
    "files may be stale" case, `format_unmeasured_drift_warning`'s shape,
    `format_autofix_success`'s pre/post-merge SHA reporting and its mismatch note when they
    differ vs. its absence when they match, and `format_autofix_failure`'s reuse of
    `_hookout.ascii_sanitize` on echoed git stderr — pinned against an em-dash regression case
    — plus its empty-stderr case not leaving a dangling trailing newline); `load_disable_flag`
    (missing key, explicit `true`/`false`, a non-bool value, and non-dict input — all fail safe
    to "enabled" except a literal `True`); and `_parse_left_right_counts` (replacing the former
    `_count_from` — a valid `"1\t0\n"` parse verified against real git output, and every
    failure shape — nonzero returncode, empty stdout, a single field, a non-digit field — fails
    open to `(None, None)`, never `(0, 0)`, since a failed measurement must never read as
    "confirmed zero" on either side). The file-I/O helper `_read_hook_config_json` is
    exercised against `tempfile.TemporaryDirectory()` rather than the real
    `.claude/hook-config.json` (valid JSON round-trips, a missing file and malformed/non-dict
    JSON all degrade to `{}`, never raising). `_resolve_path` is tested only for its
    Amendment-1 falsy-path-guard fix (empty string / `None` -> `""`, never the cwd) — beyond
    that it is not directly tested, a thin filesystem-state-dependent wrapper mirroring
    `_worktree_topology`'s own private `_norm` (also exercised only via its callers, not in
    isolation). `main()`'s own subprocess orchestration — the fetch/compare/merge sequence
    itself, including the shared-deadline threading — is deliberately not covered here,
    matching the established pure-helper convention for this class of hook (`dev-env-sync.py` /
    item 56, `pre-bash-drift-check.py` / item 59 — not item 22, which has no `main()` at all
    and so is not valid precedent for this specific citation, an inconsistency Amendment 1
    also corrected across this file, the ADR, and the test file's own docstring).

    ADR-130 Amendment 2 (dev-env#1427) adds the one exception: three end-to-end cases run the
    real hook as a subprocess against throwaway repos (a bare origin, a canonical clone, a
    second clone that pushes ahead, and a worktree of the canonical). A worktree session whose
    canonical `main` is 3 commits behind gets an advisory naming the canonical's path (as
    `git worktree list` reports it) and "3 commits behind origin/main"; this case fails against
    the pre-amendment script. A worktree session with a current canonical, and a session in the
    canonical itself, get no such advisory. The cases isolate the heartbeat ledger
    (`_heartbeat_isolation`) and point `GIT_CONFIG_GLOBAL` at the null device so the user's
    global `core.hooksPath` never runs against the test repos. A fourth case pins
    `format_canonical_behind_warning`'s singular wording. Not covered: a canonical on a feature
    branch or detached (deliberately silent) and a failed count (fails open to no warning).

    `test_worktree_liveness.py` (already covered by item 17; this entry adds no new item number
    for it, only new cases) gains 5 cases for the new `exclude_session_id` parameter on
    `newest_jsonl_mtime`/`worktree_session_is_live`: the excluded session's transcript is
    skipped even when it is the newest; a nested `<session-id>/subagents/*.jsonl` transcript is
    excluded too, not just a top-level filename-stem match (the Amendment-1 fix — the
    recursive `rglob` that finds subagent activity was, before this case existed, able to find
    it past the exclusion filter as well); a genuinely different, non-excluded concurrent
    session is still detected as live; and — regression safety for the two pre-existing callers
    (`prune-merged-worktrees.py`, `reclaim-worktree-disk.py`) — omitting the parameter and
    passing `None` explicitly both preserve prior behavior exactly.

    ([ADR-130](adr/130-session-start-fetch-ff-only-or-warn.md) + Amendment 1; dev-env#966,
    [dev-env PR #968](https://github.com/brownm09/dev-env/pull/968))

    ```bash
    py -3 claude/scripts/tests/test_session_start_sync.py
    py -3 claude/scripts/tests/test_worktree_liveness.py
    ```

90. **`_gh_issue_state` shared-module test** — required when changing
    `claude/scripts/_gh_issue_state.py` (dev-env#967, [ADR-131](adr/131-retro-chain-idempotent-refill.md)).
    Direct pure-function coverage of the generic GitHub issue/PR REST state helpers extracted from
    `claude/scripts/reconcile-pending-tiles.py` (a behavior-preserving move, not a rewrite — item
    80's already-hardened logic is reused rather than re-derived): `repo_from_issue_url` (strict
    `https://github.com/<owner>/<repo>` validation, including the same foreign-host and dot-segment
    rejection cases item 80 pins), `issue_states_from_rows` (the REST-conflates-PRs-with-issues
    filter and the lowercase-`state` normalization — both already-hard-won fixes from #882),
    `should_stop_paging`, and `is_closed` (case-sensitive, `"CLOSED"`-only — the paired regression
    pin that catches the `issue_states_from_rows` upper-casing being dropped, since `None`/`"OPEN"`/
    an unrecognized state all read the same, silently-inert `False`), plus the associated
    regex/constants. Also pins the one function new to this module, `issue_number_from_url(url) ->
    int | None` (parses the trailing `/issues/<N>` or `/pull/<N>` segment — needed because, unlike a
    tile shard's own filename-derived identity, a *referenced* queue issue has no independent
    filename to source its number from): both path shapes, and a non-issue/PR URL returning `None`.
    `fetch_repo_issue_states` and `check_issue_state` both stay untested — both are subprocess
    boundaries (`gh api` calls), matching the existing fixture-only convention (item 80).

    `test_reconcile_pending_tiles.py` (item 80) carries the paired identity-pin assertion
    (`test_gh_issue_state_names_are_the_shared_helpers`, checking `repo_from_issue_url`,
    `issue_states_from_rows`, `should_stop_paging`, `fetch_repo_issue_states`, `check_issue_state`,
    and `_ISSUE_PROJECTION` all still resolve to this module's objects), mirroring item 21's
    `project_dirs is _journal_shards.project_dirs` pin — so a future accidental re-duplication of
    these functions back into `reconcile-pending-tiles.py` (the exact two-divergent-copies shape
    ADR-057 already exists for) fails loudly rather than silently drifting.

    ```bash
    py -3 claude/scripts/tests/test_gh_issue_state.py
    ```

91. **retro-chain-status test** — required when changing `claude/scripts/retro-chain-status.py`
    (dev-env#967, [ADR-131](adr/131-retro-chain-idempotent-refill.md)). Exercises the pure per-repo
    classifier offline (no network, no `gh`, no live GitHub state): `parse_checklist` (every
    `- [ ]`/`- [x]`/`* [ ]`/`+ [ ]` line in document order — all three GFM task-list bullet markers,
    not `-` alone — skipping fenced code blocks; the literal dev-env#963 issue body is pinned as a
    fixture, confirming an "Escalations" `- **bold**` bullet never matches — checkbox syntax alone is
    sufficient, no heading-based scoping needed; an unterminated fence disables fence-awareness for
    the whole body rather than silently truncating every item after it, pinned directly — a
    `/review` finding: the original version dropped the tail silently); `is_queue_body` (a non-empty
    checklist is the structural signal that tells a queue issue apart from a single-item anchor
    issue); `find_queue_issue` (newest-first by `created_at` among open, `retro-action`-labeled
    issues, first one passing `is_queue_body` — handles a repo with several open queue issues at
    once, e.g. career-playbook's five); `extract_bare_issue_refs` (bare `#NNN` only, via a
    `(?<![\w\[])#(\d+)\b` lookbehind excluding both a word character, e.g. `dev-env#945` — the
    literal phrase containing it is pinned as the "must not extract 945" regression case, a real
    false positive found in dev-env#963's own body — and `[`, e.g. a markdown link's visible
    `[#945](url)` text, a `/review` finding the lookbehind was widened to cover); `chain_field` (a
    shard's `chain` field, if present and its `queue_issue` passes
    `_gh_issue_state.repo_from_issue_url`); and `is_chain_shard` / `newest_chain_shard` (recognizes a
    chain link via either a valid `chain` field or, for shards predating that field, the CHAIN
    block's header line anchored to the start of a line — not a bare substring test, per a
    `/review` finding: an unanchored match would also fire on a tile merely quoting or discussing
    the block in prose, e.g. this PR's own items-3/4 follow-ups; picks the CHAIN-tagged shard with
    the latest `spawned` date, tie-broken by issue number, as the recency proxy — also a `/review`
    fix: issue number alone is not a safe proxy once a repo reuses a pre-existing, lower-numbered
    issue as a later link's anchor, exactly what ADR-131's Context documents most chained repos
    actually do). `classify_repo_status`'s outcomes are pinned directly against the decision table —
    a richer set than this mechanism's original 5-status framing in dev-env#967, widened during
    implementation and `/review`: ALIVE (the most-recently-spawned chain candidate's issue state
    resolved `OPEN`), UNRESOLVED (that candidate's issue state could not be confirmed, *or* resolved
    to a value `_gh_issue_state.is_closed` does not recognize as closed — both conservative: never
    refill rather than risk a duplicate spawn against a chain that might still be alive; the
    unrecognized-state branch is itself a `/review` fix — an earlier version fell through an
    unqualified `else` and treated any non-OPEN, non-None state as CLOSED), NO_QUEUE_FOUND,
    QUEUE_EXHAUSTED (queue found, no unchecked items), ALL_TILED (queue found, unchecked items
    exist, but every one's inline issue reference already has a shard on disk), AMBIGUOUS (an
    untagged shard spawned on/after a reference point — the most recent chain-tagged shard's own
    `spawned` date when one exists, or the queue's `created_at` only when this project has never had
    a chain shard for this queue at all; pinned directly against both cases, including the specific
    regression the reference-point fix targets: a shard spawned after the queue was created but
    *before* the chain's own last move must NOT trigger AMBIGUOUS — a `/review` finding against the
    original "queue's `created_at`, unconditionally" version, which flagged routine, unrelated tile
    activity across a queue issue's entire ~2-week life), and NEEDS_REFILL (the first unchecked item
    whose candidate issue, if any, doesn't already collide with an existing shard) — plus the
    QUEUE_EXHAUSTED-vs-NO_QUEUE_FOUND boundary pinned directly. The `candidate_valid` field an
    earlier version added to a `NEEDS_REFILL` result was removed during `/review`: the consuming
    skill was already required to re-validate live at mutation time regardless (state moves too fast
    between classification and mutation to trust a stale check), making the script's own extra `gh`
    call and output field dead weight rather than merely redundant. Two fixtures pinned as real,
    previously-observed text (matching this repo's existing convention of pinning actual incidents,
    e.g. ADR-121's stray-terminal-scan fixture): the literal dev-env#963 body (confirms escalations
    never match the checklist parser), and the literal phrase containing `dev-env#945` as the "must
    not extract 945" regression case for `extract_bare_issue_refs`. The script's own CLI wrapper
    (`classify_one_repo`, `main()`) never mutates anything and exits 0 always, with a per-repo
    failure landing in that repo's own `{"status": "ERROR", "error": "..."}` entry rather than
    aborting the batch (mirrors `reconcile-project-board.py`'s per-repo isolation, item 29) —
    including a total `fetch_open_labeled_issues` transport failure, which reports `ERROR` rather
    than being coerced into a false `NO_QUEUE_FOUND` (a `/review` finding: the original version made
    a `gh` outage during a scheduled run indistinguishable from a definitively empty backlog). The
    live `gh`/subprocess boundary (`fetch_open_labeled_issues`, `check_issue_state`) is not covered
    here, matching this repo's fixture-only convention.

    `test_is_chain_shard_header_after_cutover_needs_queue_step` pins dev-env#975: a shard spawned
    on or after `CHAIN_SIGNATURE_CUTOVER` (2026-08-09) whose prompt reproduces the CHAIN header in
    a disclaimer is not a chain link; the same header before the cutover still is; a missing
    `spawned` gets the stricter rule; and a post-cutover block carrying the refill template's
    "tick its checkbox in the queue issue: <URL>" step after the header, with a URL passing host
    validation, is one (the shape of three genuine 2026-08-28 links with no `chain` field). It goes
    red with the rule removed.

    ```bash
    py -3 claude/scripts/tests/test_retro_chain_status.py
    ```

92. **journal-canon shared-module test** — required when changing `claude/scripts/_journal_canon.py`
    or the four hooks that delegate to it (dev-env#982, [ADR-133](adr/133-shared-journal-canon-module.md)).
    Exercises the pure `resolve_journal_path()` / `normalize_journal_path()` helpers offline (no I/O, no
    subprocess): default resolution when the env var is unset, an explicit `default` override, env-var
    override under two of the four hooks' real env-var names (`CANONICAL_MUTATE_GUARD_JOURNAL_PATH`,
    `WORKTREE_PATH_CHECK_JOURNAL_PATH`) including an explicitly-empty override falling back to the
    default (dev-env#982 review — an empty override backs a blocking guard's exemption allowlist in two
    of the four consumers, so it must not silently resolve to a degenerate non-empty normalized value),
    and that `resolve_journal_path()` returns the value verbatim (no case/separator normalization —
    needed by `journal-canonical-guard.py`, which interpolates it into printed advisory text and a
    subprocess `cwd=`). `normalize_journal_path()` is pinned for case-insensitivity and mixed-separator
    agreement (both guarded by an explicit `os.name == "nt"` precondition assertion — `os.path.normcase`
    is the identity function on POSIX, and this repo is Windows-only by CLAUDE.md declaration and CI
    matrix), trailing-slash agreement, and `.`/`..`/double-separator collapsing — a capability the
    legacy `.replace("\\","/").rstrip("/").lower()` scheme two of the four hooks used did not have. A
    dedicated test loads the REAL `pre-tool-use-canonical-mutate-guard.py` and
    `pre-tool-use-worktree-path-check.py` modules (not a reimplementation) and asserts their own
    `_normalize_path()` / `_normalize()` wrappers delegate to `normalize_journal_path()` byte-for-byte —
    both wrappers were converted from independent, byte-identical copies of the algorithm to genuine
    delegation in dev-env#982's review round, closing a drift risk the original PR left undocumented. A
    separate test pins the one found divergence from the retired legacy scheme — empty/None input
    (`"" -> ""` under the legacy scheme vs. `"" -> "."` under the new one, since `os.path.normpath("")`
    is `"."`) — as a documented, provably-unreachable-in-production boundary rather than a silent trap,
    matching `_worktree_canon.py`'s own precedent (item 35 above). All four consumer hooks' own existing
    test suites (`test_canonical_mutate_guard.py`, `test_journal_canonical_guard.py`,
    `test_journal_draft_worktree_guard.py`, `test_worktree_path_check.py`) required zero edits for the
    original extraction — confirmed by running each after the refactor, not just by tracing call sites;
    re-run all four alongside this module's own suite on any future change, since two of them
    (`pre-tool-use-canonical-mutate-guard.py`, `pre-tool-use-worktree-path-check.py`) now call into
    `_journal_canon.py` at normalization time, not just at module-load time for their constants.

    ```bash
    py -3 claude/scripts/tests/test_journal_canon.py
    py -3 claude/scripts/tests/test_canonical_mutate_guard.py
    py -3 claude/scripts/tests/test_journal_canonical_guard.py
    py -3 claude/scripts/tests/test_journal_draft_worktree_guard.py
    py -3 claude/scripts/tests/test_worktree_path_check.py
    ```

93. **sibling-hooks hardened-IO migration test** — required when changing any of the 12 sibling
    hooks covered here (`post-merge-tile-checkpoint.py`, `post-pr-merge-project.py`,
    `post-pr-merge-pull.py`, `post-pr-merge-reclaim.py`, `post-tool-use.py`,
    `pr-merge-reminder.py`, `pre-auto-merge-checkpoint-gate.py`, `pre-commit-branch-check.py`,
    `pre-merge-branch-check.py`, `pre-merge-message-check.py`, `pre-merge-numbering-check.py`,
    `pre-pr-create-check.py`), `_hookio.py`'s `read_command`/`read_tool_input_field`/`read_cwd`,
    or `test_sibling_hooks_hardened_io.py` itself. (`pre-tool-use-worktree-path-check.py`'s
    own dev-env#1031 coverage lives in item 32's `test_worktree_path_check.py` instead, since that
    file already carried a loaded-module reference this file would otherwise duplicate;
    `pre-merge-findings-gate.py`'s coverage is item 38's `test_pre_merge_findings_gate.py` +
    `test-merge-findings-gate.sh`, dev-env#1032.) Two responsibilities in one file, both hardened in
    a `/review` round on the PR that introduced this item (dev-env#1033) after the first revision of
    each was found to have real gaps — see ADR-050 Amendment 28's own "post-review" section for the
    full incident:

    **Mechanical regression test.** An AST-based scan asserting no `claude/scripts/*.py` file reads
    `tool_input`/`tool_response` as a dict without a guard against a present-but-non-dict value.
    TWO independent detector arms, since the first revision's single arm had real, live blind
    spots:
    - *Inline arm* (`find_inline_offenses`): a single expression `X.get("tool_input"/"tool_response",
      <empty-dict-like>)` (or the `X.get(key) or <empty-dict-like>` spelling) immediately used via
      `.get(...)`/`[...]`. `X` may be *any* expression (`self.data`, `payload[0]`,
      `json.loads(raw)`), not just a bare name — the first revision required a bare `ast.Name`
      receiver and silently missed all three. The empty-dict-like default may be `{}` or `dict()`;
      the outer accessor may be `.get(...)` or `[...]` (a subscript).
    - *Two-statement arm* (`find_two_statement_offenses`): the identical risky extraction assigned
      to a name in one statement, used via `.get(...)`/`[...]` in a LATER statement in the same
      block, with no intervening `isinstance(name, dict)` / None-or-falsy check on that name in
      between. This is the dominant house style for this exact read elsewhere in
      `claude/scripts/` — some existing call sites pair it with a guard (safe, e.g.
      `journal-shard-write-advisory.py`), some didn't (found live and fixed in the same PR:
      `memory-write-advisory.py`, `pre-tool-use-canonical-mutate-guard.py`,
      `pre-tool-use-journal-compose-force-guard.py`, `pre-tool-use-journal-draft-worktree-guard.py`,
      `stub-push-archive-reminder.py` — five more files, six sites, beyond the thirteen originally
      scoped by dev-env#1031's own repo-wide grep, which was assignment-anchored and missed the
      `or {}`-only-protects-falsy-not-truthy variant entirely). The guard-recognition check itself
      (`_guards_name`) required a fix mid-development: an early version treated ANY mention of the
      risky name inside an `if`'s test as a guard, which incorrectly read the name's OWN unguarded
      use (nested inside the test expression's arguments) as protecting itself, silently clearing
      the very offense it should have caught — `test_two_statement_guard_check_does_not_confuse_use_with_guard`
      pins this regression directly.

    Both arms recognize the shared risk underlying `X.get(key, {})` (substitutes only when the KEY
    is absent) and `X.get(key) or {}` (substitutes only when the VALUE is falsy) alike: neither
    protects a PRESENT, TRUTHY, non-dict value (a non-empty string/list/number), which survives
    either spelling unchanged and raises on the next access. `_KNOWN_EXCEPTIONS` is keyed on
    `(filename, field, LINE NUMBER)`, not just `(filename, field)` — a review finding on the first
    revision: two distinct call sites in one file reusing the same field would otherwise collide
    under a (filename, field)-only key. Self-tests confirm the hardened
    `read_tool_input_field()` implementation itself trips neither arm. Empty as of dev-env#1033:
    this migration's whole point is that no live offense should remain anywhere in the tree —
    confirmed live, not just asserted: run against this PR's own branch *before* rebasing onto
    Part 1's merged fix, it correctly flagged `pre-merge-findings-gate.py`'s still-unfixed line as a
    genuine offense.

    **Malformed-payload smoke test.** Each of the 12 files is driven via a DIRECT call to its own
    `main()` — bypassing its `__main__` try/except safe-exit wrapper entirely — with the
    dev-env#1028 payload shapes (`tool_input: null` + `cwd: null` combined in one payload; a bare
    non-dict top-level JSON list), asserting a clean `SystemExit` rather than an uncaught exception.
    NOT subprocess-based: the first revision drove each hook via `subprocess.run([sys.executable,
    hook_path], ...)` and asserted only the exit code — `/review` verified, by reverting the
    production fix and re-running these exact payloads, that every one of those assertions passed
    IDENTICALLY whether or not the fix was present, because every hook's own `__main__` guard
    (`except Exception: sys.exit(0)`, or `_fail_closed()` → exit 2) launders a crash into the SAME
    exit code a correct, deliberate early-return also produces — an exit code observed from OUTSIDE
    the process cannot tell "handled cleanly" from "crashed, caught by the safe-exit guard" apart.
    Calling `main()` directly removes that safety net: a pre-fix crash now propagates as an
    uncaught Python exception IN the test process, which the test runner reports as a genuine
    failure — re-verified empirically after the fix (temporarily reverting one file to its pre-fix
    blob and confirming the smoke test then fails with the expected `AttributeError`, then restoring
    it). Mirrors `test_usage_snapshot.py`'s `_run_main_capturing_trace` pattern and
    `test_worktree_path_check.py`'s `_load_module()` pattern; the latter's own two malformed-payload
    tests were converted from subprocess to the identical direct-call design in the same review round.

    A second review finding, orthogonal to the discrimination gap: every migrated hook's `main()`
    calls `_hookutil.record_heartbeat(...)` unconditionally as its first statement, and — unlike the
    old subprocess design — a direct call runs that write IN this test process, against the
    developer's real `~/.claude/scratch/hook-heartbeat/`, on every test run; a heartbeat write is
    exactly what `hook-liveness-check.py` (ADR-106) reads to judge whether a wired hook has gone
    silently quiet, so this would blind that detector for up to its 7-day cadence every time this
    suite runs. `_hookutil.record_heartbeat` gained a `HOOK_HEARTBEAT_DIR_OVERRIDE` environment-variable
    override (checked at call time, not import time, so it applies to an already-loaded hook module)
    — see item 27's own test additions for `_hookutil.py`'s side of this fix. This file's own
    `main()` sets the override for its whole run (subprocess-spawned children inherit it
    automatically via `env=None`'s default environment-inheritance); `test_worktree_path_check.py`'s
    `main()` does the same for its own suite.

    Two deliberate, honestly-documented scope boundaries remain (in the test file's own module
    docstring, not left implicit):
    - `pre-auto-merge-checkpoint-gate.py`'s `isinstance(data, dict)` guard was ADDED in the same
      review round (a corrected reversal — see ADR-050 Amendment 28's own "post-review" section for
      why an earlier asymmetric design was wrong), so it now exits 0 for non-dict data exactly like
      its eleven siblings; pinned as its own explicit, clearly-labeled test
      (`test_pre_auto_merge_checkpoint_gate_exits_open_on_non_dict_data`) specifically because a
      PRIOR revision asserted the opposite (exit 2) for this exact payload, making the reversal
      worth a dedicated regression pin rather than folding silently into the 11-file loop.
    - `post-tool-use.py` and `pr-merge-reminder.py` are driven with a genuinely malformed
      `tool_response` alongside a non-matching command (`"git status"`). The four merge hooks
      (`post-merge-tile-checkpoint.py`, `post-pr-merge-project.py`, `post-pr-merge-pull.py`,
      `post-pr-merge-reclaim.py`) are not: a `gh pr merge` with a malformed `tool_response` (which
      also empties `output`, so no marker survives) would attempt a *real* `gh pr view`
      subprocess call. Forcing that call (or monkeypatching `confirm_merge_via_gh`, which none of
      these four files' own test suites do — ADR-050 Amendment 3/8's no-subprocess-mocks
      convention) is exactly the environment-dependent-assertion trap dev-env#1028's own
      post-review CI failure warned against. These four files' `tool_input:null` coverage already
      proves the primary, most-severe crash class doesn't crash their `main()` dispatch. (All six
      used to read an exit code too; dev-env#1251 removed those reads, since the payload never
      carries one.)

    ```bash
    py -3 claude/scripts/tests/test_sibling_hooks_hardened_io.py
    py -3 claude/scripts/tests/test_worktree_path_check.py
    py -3 claude/scripts/tests/test_hookio.py
    py -3 claude/scripts/tests/test_hookutil.py
    ```

94. **`_shell_write_detect` shared-module test** — required when changing
    `claude/scripts/_shell_write_detect.py` ([ADR-138](adr/138-shell-content-write-guard.md),
    dev-env#1041). The module holds the shell-syntax primitives extracted, as a pure move, from
    `pre-tool-use-journal-shell-write-guard.py` so the new content-write guard could share them rather
    than hand-copy them: `mask_first_line_quotes`, `neutralize_unquoted_escaped_quotes`, `next_token`,
    `find_redirect_targets`, `first_line`, `segments_or_whole`, and the POSIX/PowerShell tokenizers.
    Hand-copying was rejected because ADR-129 Amendment 1 findings #1 and #5 both landed *inside* those
    functions — a second copy would be a second place a future fix has to remember to reach.

    The 21 cases are offline and pure (no subprocess, no I/O). The two load-bearing ones are inherited
    directly from that amendment. First, `mask_first_line_quotes` must neutralize `<<` **before**
    masking: fed a first-line-truncated `cat <<'EOF' > f`, `_hookio`'s heredoc handling otherwise treats
    the remainder as an unterminated declaration and masks the redirect target away with it — so the
    single most common real-world shape of the bug becomes invisible. Second,
    `neutralize_unquoted_escaped_quotes` must be quote-state aware rather than a blind substitution:
    both directions are pinned, the escaped apostrophe in unquoted prose (`echo Claude\'s > f`, which
    must be neutralized) *and* the single-quoted string ending in a literal backslash (`'C:\dir\'`,
    which must not be, or its real closing quote never closes and everything after it — including a
    redirect target — is masked away). Length-preservation is asserted for every shape, since the whole
    offset-alignment scheme depends on it. `tokenize_powershell` is pinned for backslash preservation
    (`posix=True` silently destroys a Windows path before any check sees it) and both tokenizers for
    their whitespace-split fallback on an unterminated quote.

    One test documents a *contract*, not a bug: `segments_or_whole`'s fallback is guarded on
    `cmd.strip()`, so content-free input passes `split_top_level` through rather than getting a
    fabricated segment. An earlier draft of that test asserted the opposite and failed — the fallback
    only ever fires for a command `split_top_level` genuinely *dropped* (the escaped-apostrophe shape),
    which is covered separately.

    **Scope note — run the consumer suite too.** This module's safety claim is not its own suite but
    that `test_journal_shell_write_guard.py`'s 63 cases pass **unchanged** across the extraction
    (confirmed by running them after the refactor, not by tracing call sites). That is the same pairing
    item 92 uses for `_journal_canon.py`, and for the same reason: a shared module's real risk is a
    silent behavior change in a consumer, which its own tests cannot see.

    ```bash
    py -3 claude/scripts/tests/test_shell_write_detect.py
    py -3 claude/scripts/tests/test_journal_shell_write_guard.py
    ```

95. **shell-content-write-guard test** — required when changing
    `claude/scripts/pre-tool-use-shell-content-write-guard.py` or `claude/scripts/session-mode-prompt.py`'s
    bypass-mode carve-out ([ADR-138](adr/138-shell-content-write-guard.md), dev-env#1041). ADR-138 lands
    in both files — the guard blocks the shape, the prompt hook delivers the precedence rule that stops
    the bypass-mode instruction contradicting it — so the two suites are paired here.

    55 cases in two layers, both hermetic (layer 2 spawns the real hook but touches no files or git —
    this hook does no filesystem or subprocess work at all). Layer 1 covers `body_hazard` / `arg_hazard`
    / `is_file_target` / the five extraction-and-detection functions / `find_content_writes` /
    `_is_overridden` / `might_write_content`; layer 2 drives `main()` over stdin, asserting exit codes
    and plain-text `in proc.stderr` (`_hookout.emit_block` emits ASCII-sanitized text, not a JSON
    envelope — the `test_skill_file_size_guard.py` convention, not the older `json.loads(proc.stderr)`
    shape some pre-migration siblings use).

    **The three cases that matter most** are verbatim reproductions of dev-env#1041's occurrences, since
    the hook exists to stop exactly them: a quoted heredoc authoring a `.mjs` guard script, a `node -e`
    file edit carrying the apostrophe in `user's`, and a quoted heredoc writing a PR body. Two of the
    three used the **quoted** delimiter — the mitigation the pre-ADR-138 guidance recommended — which is
    why `body_hazard` deliberately does not exempt that form, and why
    `test_quoted_delimiter_is_not_treated_as_safe` pins the non-exemption on its own.

    **The must-ALLOW set is tested as seriously as the block set**, and deliberately so: ADR-129
    Amendment 1 found its sibling hook over-matching legitimate commands fleet-wide despite a green
    63-case suite, and this hook runs on every Bash and PowerShell call in every repo. Pinned as
    allowed: program-output redirection (`gh … > "$TMPFILE"`, `npm test > out.log`, `git diff > patch`,
    `… | tee f`), short clean literals (`echo done > flag.txt`), the documented read-only `node -e` jq
    replacement, the single-quoted `sed -i 's/a\.b/c/'` idiom, `/dev/null`, and reads, commit messages,
    and greps that merely carry prose.

    Two override tests are structural, not incidental. `test_journal_override_token_also_exempts` pins
    that ADR-129's `ALLOW_JOURNAL_SHELL_WRITE=1` is honoured here too — without it a deliberate journal
    override would clear hook 1 and then be blocked by hook 2, silently breaking a live escape hatch.
    `test_override_does_not_exempt_a_later_segment` pins real Bash `VAR=1` scoping (one statement, not
    the whole command), the asymmetry ADR-129 Amendment 1 finding #8 established; the PowerShell `$env:`
    form correctly applies forward instead.

    **Deliberate scope gaps are pinned as accepted, not left silent** — the Amendment 1 finding #9
    pattern, so a future change to either is made on purpose rather than discovered later:
    `test_accepted_gap_heredoc_to_interpreter_stdin` (a heredoc feeding an interpreter's stdin,
    `py -3 - <<'PY'` — the body is a *program*, not file content, so the Write tool is the wrong
    remedy) and `test_accepted_gap_second_heredoc_on_one_line` (only the first heredoc opener on a
    line is inspected — one hazardous body is enough to block). Both fail loudly, with a message
    naming ADR-138, if the behavior changes.

    **That loud-failure design did its job**: [ADR-138 Amendment 1](adr/138-shell-content-write-guard.md)
    (dev-env#1046) narrowed the first gap on measured evidence, and the rewrite is deliberately a
    *rename*, not a deletion. v1's gap was "any heredoc with no file destination." Replaying the guard
    over 54,330 real historical commands (item 96) split that population: a heredoc feeding a
    content-publishing command's own prose argument (`gh pr create --body-file -`, `git commit -F -`)
    is now blocked as `stdin-content-arg`, while the interpreter-stdin half — 86% of the population —
    stays accepted. Five `test_amendment1_*` / `test_prefilter_*` cases pin the new half:
    `..._blocks_heredoc_to_content_argument`, `..._content_arg_allowlist_stays_closed` (`gh api
    --input -`, `grep -F -`, `sort -F -` must all still pass — the allowlist may not leak past
    `gh`/`git`), `..._content_arg_still_obeys_the_hazard_test` (widening changed *where* the rule
    reaches, not *what* counts as hazardous), `test_prefilter_admits_heredoc_with_no_redirect` (the
    `<<` pre-filter marker — without it the new shapes, carrying no redirect and no mechanism keyword,
    would never reach the walk, and that regression would be silent), plus two `main()` cases covering
    the mechanism's own remedy text and the still-allowed interpreter form.

    **Four cases are `/review` regressions** (dev-env#1042), each pinning a defect that was verified
    by executing the hook's own functions before it was reported, then fixed in the same PR:
    `test_find_inplace_edit_long_form_in_place` (GNU sed's `--in-place` slipped through while `-i`
    blocked — the flag regex `^-[a-z]*i` cannot cross a second `-`);
    `test_powershell_safe_here_string_does_not_mask_hazardous_value` (the cmdlet detector returned
    only its first candidate and checked the here-string first, so a *safe* here-string suppressed a
    genuinely hazardous `-Value` downstream — the test carries the control case proving that `-Value`
    blocks in isolation); and two for the `<#` sentinel colliding with PowerShell block-comment
    syntax — `..._ignores_powershell_block_comment` and `..._finds_real_heredoc_past_a_literal_hash`.
    That last pair is worth reading for what it does *not* claim: the misparse produced no false
    block and no false negative in any reachable shape, only a wrong reason string, so it was
    reported as maintainability rather than correctness.

    A PowerShell case worth calling out: `test_powershell_here_string_across_a_pipe`. The canonical form
    pipes the literal *into* the cmdlet (`@'…'@ | Set-Content f`), so pipe splitting puts the literal and
    its cmdlet in different segments — the first implementation searched only the cmdlet's own segment
    and missed the whole shape. The fix scopes the here-string search to *upstream* segments, not the
    entire command, so a here-string in an unrelated later statement cannot be misattributed.

    ```bash
    py -3 claude/scripts/tests/test_shell_content_write_guard.py
    py -3 claude/scripts/tests/test_session_mode_prompt.py
    ```

96. **replay-shell-content-guard test** — required when changing
    `claude/scripts/replay-shell-content-guard.py`
    ([ADR-138 Amendment 1](adr/138-shell-content-write-guard.md), dev-env#1046).

    The script is the *reader* half of dev-env#1046 item 1. That issue proposed an append-only block
    log inside the hook; weighing it produced a different answer, recorded in the amendment — **the
    record already exists**. Every Bash/PowerShell call is written to a session transcript under
    `~/.claude/projects/<project>/<session>.jsonl` together with its `tool_result`, which is strictly
    more than a block log could hold: a log records that a block happened, a transcript records
    whether the command *actually failed*. So no forward log was added; only this reader.

    15 cases, **fully hermetic** — every one builds a synthetic transcript tree in a temp directory
    and passes `--scan-dir`. Nothing reads the developer's real `~/.claude/projects`, which is both a
    correctness requirement (the real corpus changes constantly, so any assertion against it would be
    flaky) and a privacy one (real transcripts carry live command text).

    **The load-bearing case is `test_enrichment_inputs_are_computed_over_the_right_denominators`.**
    Enrichment — the blocked set's shell-parse-failure rate divided by the corpus baseline rate — is
    the one number that distinguishes "concentrating real failures" from "over-matching," and it is a
    ratio of two rates over two *different* denominators. Its fixture is hand-computed to land on
    exactly **1.0x**, deliberately not a value >1: a bug that conflated the two denominators would
    still produce a plausible-looking number, so a fixture that "passes" by returning something large
    would prove nothing. `test_enrichment_handles_a_zero_baseline` pins the no-divide-by-zero path.

    `test_gap_excludes_amendment1_content_arguments` is the coupling test between script and hook: now
    that `gh pr create --body-file -` is blocked, the gap report must stop counting it, or the
    still-open gap would be overstated by double-counting commands the guard already catches.

    `test_truncate_flattens_and_caps` and `test_samples_are_truncated_not_verbatim` pin the privacy
    property — truncation is the only thing between a transcript's secrets and this tool's stdout, so
    it is asserted directly rather than assumed from the call site.

    Extraction robustness is covered for the shapes a real corpus actually contains: non-shell
    `tool_use` blocks, malformed JSON lines, non-list `content`, non-dict `input`, and — deliberately
    counted rather than dropped — a `tool_use` whose `tool_result` never arrived because the session
    ended mid-turn. Dropping those would quietly understate every denominator above.

    ```bash
    py -3 claude/scripts/tests/test_replay_shell_content_guard.py
    ```

97. **journal-project-repo-map test** — required when changing
    `claude/scripts/journal-project-repo-map.py` or the Step 8a Source 3 block in
    `claude/skills/journal-compose/SKILL.md`
    ([ADR-032 Amendment 1](adr/032-journal-start-here-dashboard.md), dev-env#1045). The amendment
    lands in both: the script resolves the mapping and names every skip, and the skill consumes
    `query_order` and surfaces those skips to the user.

    The script resolves each `sessions/<project>/` directory to a GitHub `owner/repo` slug so Step 8a
    Source 3 can query it for `start-here`-labeled issues. It exists as a script, rather than the
    inline regex it replaced, because that regex matched **zero** of the 11 project READMEs — Source 3
    had never contributed an entry for any repo between dev-env#292 adding it and dev-env#1045 finding
    it — and nothing tested the inline form.

    **Two independent defects, so two independent regression cases**, each carrying the old pattern
    applied to the same fixture as a control. Without those controls a test would pass just as happily
    against the broken implementation: `test_regression_1045_repository_spelling_resolves` (the one
    project README that *does* carry a repo line spells it `**Repository:**`, and `Repo:` is not a
    substring of it — after `Repo` comes `s`, not `:`) and `test_regression_1045_bold_markers_resolve`
    (the pattern also did not tolerate the `**` bold markers that actually precede the colon).

    **The load-bearing case is `test_regression_1045_live_shape_resolves_every_project_from_root_readme`.**
    Ten of the eleven live project READMEs carry no repo line at all, so no per-project pattern —
    however wide — can resolve them; only the root README can. A fix that merely widened the regex
    would have resolved exactly one project, `gas-lifting-logbook`, which is also the end-to-end test
    case the issue named. It would have looked correct while leaving ten projects silently skipped.
    That test fixes the fixture so *no* project README carries a repo line, reproducing the live shape,
    and asserts all three still resolve.

    `test_root_readme_section_title_differs_from_directory` pins why the resolver keys on the
    `**Journal:** [sessions/<project>/` bullet and never the heading: section titles deliberately do
    not match directory names (`### Job Search` → `sessions/job-search/`).

    `test_prose_pr_link_is_not_mistaken_for_a_repo_slug` pins the trap that makes "grab the first
    github.com link" actively wrong here — `sessions/cover-letter-runtime/README.md`'s first link
    points at **career-playbook**, a different repo. A deep path (`owner/repo/pull/16`) is rejected
    outright rather than truncated to its first two segments. The same strictness is what keeps a
    malformed README from reaching the `gh issue list --repo <slug>` command line the caller builds.

    **The observability half is tested, not just the resolution half** — it is what prevents a
    recurrence, since the original defect's real cost was that a bare `continue` made a broken mapping
    indistinguishable from "no labeled issues". `test_every_skipped_project_is_named_in_the_report`,
    `test_skips_alone_are_information_not_failure` (exit 0 — a partial resolution must never fail a
    compose), and `test_mapping_empty_signals_the_1045_signature_and_exits_1` pin the contract, with
    `test_empty_sessions_tree_is_not_a_mapping_failure` as its counterpart: nothing to resolve is not
    the same as failing to resolve everything.

    **Deliberate scope note.** `main()` *is* covered here, unlike the pure-helper convention most
    `test_*.py` in this directory follow (see item 25). The exit contract and the stdout report are the
    observability half of the fix, so leaving them to the untested surface would miss the point of the
    change. The `gh issue list` call is deliberately *not* in this script — it stays in the skill —
    which is what keeps the extracted unit pure filesystem parsing and lets every case above run
    offline with no network and no `gh`.

    ```bash
    py -3 claude/scripts/tests/test_journal_project_repo_map.py
    ```

98. **`_settings_sync` shared-module test** — required when changing
    `claude/scripts/_settings_sync.py`, its `OWNED_KEYS`/`SEED_KEYS` classification,
    `claude/settings.shared.json`, or `setup.sh`'s `seed_claude_settings()`
    ([ADR-139](adr/139-machine-local-settings-with-shared-source-sync.md), dev-env#1049).

    121 cases in 9 groups, **fully hermetic** — every scenario builds a throwaway
    shared/live/backup trio in a temp directory. Nothing writes the developer's real
    `~/.claude/settings.json`, which matters more than usual here: the subject under test is
    the file that defines every hook on the machine. Group 7, which reads the real shared
    file, also pins the spend defaults from
    [ADR-156](adr/156-compact-early-and-default-subagents-to-sonnet.md): the 400k compaction
    window, the Sonnet subagent default with its force variable off, an accepted
    `effortLevel`, and that a live `env` block or compaction window is left alone.

    **The groups, in order of how badly a regression would hurt:**

    - **Machine-local keys survive (group 2).** The whole bug was the app's own writes landing
      in a tracked file. A sync that dropped `theme`/`tui`/`autoMode` would have traded a
      blocked fast-forward for silent destruction of the user's config — strictly worse than
      the bug. Each of the six app-written keys observed in the dev-env#1049 dirty diff is
      asserted individually, and `autoMode`'s *content* is asserted intact, because that block
      is a written description of personal career data and is the reason it stays out of git.
    - **Owned keys are replaced, not merged (group 1).** The motivating incident was an app
      rewrite silently *removing* two committed `permissions.allow` entries. A merge-style
      union would let such a removal persist forever; the test drives a live file with an
      emptied allow-list and asserts the shared list comes back verbatim.
    - **Seed keys are presence-checked, not value-checked (group 1).** The mirror hazard: a
      sync that reverted a deliberate `/config` change to `model` every prompt would be a new
      bug, so a *differing* live seed value is asserted to be left alone.
    - **ADR-079 discipline (group 4).** The `settings.json.pre-migration.bak` anchor is written
      once and asserted **not** overwritten by a later sync (rule 3). A backup that cannot be
      captured is asserted to abort the write with the live file byte-identical (rule 1) — the
      failure is induced by parking a *file* where the backup directory must go, so the refusal
      is exercised rather than mocked.
    - **Backup pruning never eats the anchor (group 4b).** `prune_backups` caps the
      timestamped backups, and the glob it uses (`settings.json.*.bak`) *does* match
      `settings.json.pre-migration.bak` — so the anchor is excluded by an explicit name check,
      not by the pattern. That is asserted directly, along with the anchor's content surviving,
      because a pruning bug here would delete the one artifact ADR-079 rule 3 exists to
      preserve. Also pinned: the *newest* backups survive, not the oldest.
    - **The pre-write re-read (group 4c).** `sync()` re-reads the live file immediately before
      writing and re-applies the plan to that fresh copy. The test monkeypatches `read_json` to
      mutate the file on the second call — precisely the window where the app persists a
      `/config` change after the plan was computed — and asserts the concurrent write *survives*.
      A stale-snapshot write would silently revert it. This matters because `dev-env-sync` fires
      on every prompt across many concurrent sessions.
    - **Degraded inputs fail safe (group 5).** An unparseable live file is asserted
      byte-identical afterwards. Overwriting it would be irrecoverable: the app-written half
      exists nowhere else, so "repair by regenerating" is not available.
    - **Symlink migration (group 6).** Includes the regression that testing actually caught:
      **a symlink into a *different* checkout must still migrate.** An earlier detector asked
      "does this resolve inside *this* checkout?", which is silently false when the fix ships
      from a worktree — the live symlink points at the canonical while the shared file being
      synced sits in the worktree — leaving the live file a symlink to a repo file the merge
      was about to delete. The detector now tests the symlink bit alone. The group also pins
      that post-migration writes no longer reach the repo file, which is the entire point.
    - **The shipped file is well-formed (group 7).** Asserts the real
      `claude/settings.shared.json` has zero unclassified top-level keys, still carries
      `Bash(node -e *)` and `Bash(rm -f C:/Users/brown/.claude/scratch/*)` **by name**, and
      carries none of the machine-local keys. This is the guard against a future edit quietly
      re-introducing the collision or re-dropping the two permissions.

    **Deliberate scope gap:** the two `os.symlink` scenarios self-skip with a printed note when
    the platform refuses symlink creation (Windows without Developer Mode or elevation), rather
    than failing. The pure detector is still exercised on that path. Consequence to know about:
    a CI runner without symlink privileges reports green while covering 3 fewer cases.

    `setup.sh`'s half is covered by item 49, whose two link-loop scenarios stub
    `seed_claude_settings` and assert it runs — *and where in the sequence* — rather than
    shelling out to python against a fake repo path.

    **Group 8, the hook launcher and the missing-script guard (dev-env#1146,
    [ADR-148](adr/148-missing-hook-script-fails-open-via-launcher.md)).** `ensure_launcher`
    installs, no-ops on equal bytes, replaces on a change, leaves no temp file, keeps an
    installed launcher when the source is gone (an older tree), and returns a named error,
    never a raise, when there is neither. `hooks_guard` passes when every path every command
    names exists, and refuses a missing hook script, a missing launcher, a command that names
    no `.py` at all (an empty extraction is not a pass), and a non-object `hooks`. End to end:
    a shared file wiring a script the tree lacks keeps the live `hooks` untouched while the
    other keys still apply, says so in an ASCII note naming the script and the recovery
    command on every sync, and applies once the script appears; the launcher is installed
    *before* hooks naming it are written; a fresh machine gets a settings file without
    `hooks` rather than one that blocks. Calibration (ADR-144): the real shipped hooks, with
    paths remapped into this repo, all resolve (known-good, n=84 commands at the time of
    writing), and the same set with one script relocated is caught (known-bad). The `Env`
    fixture now builds its `hooks` from a real launcher and script under its temp root, so
    every earlier group runs through the guard too. Added in review (PR #1147):
    - a launcher source with a syntax error is refused and the installed copy kept;
    - an install from a non-canonical tree is named as such in the note;
    - `py_tokens` keeps a quoted path containing a space as one token, and returns nothing for
      unbalanced quotes or a non-Python command;
    - the guard accepts an existing quoted path;
    - the withheld-hooks recovery text uses absolute paths and no `&&`;
    - the calibration remap asserts that no shipped path still points at the real home. The
      prefix comes from `_hook_wiring.HOME_PREFIX`, the single definition dev-env#1113 will change.

    Group 9 pins `iter_hook_entries`, the one walker of the `hooks` block that the guard,
    `hook-liveness-check.py` and `tests/_hook_wiring.py` share (dev-env#1169): order, event and
    group are preserved, every malformed level is skipped, a non-object `hooks` yields nothing, and
    on the shipped file it reaches every entry the parsed JSON holds (and more than zero), so a walk
    that silently skipped a level could not pass as clean. `test_pyw_stdio.py` (item 2) walks the
    same block through it.

    **Hook-config seed (dev-env#669, [ADR-052 Amendment 2](adr/052-worktree-config-canonical-fallback.md)).**
    `seed_hook_config` writes the tracked source to an absent live path and the result equals the
    source. An existing live copy, including a machine's own `turn_threshold`, is a skip that leaves it
    untouched (write-if-absent). An unreadable source returns a named error and writes nothing. The real
    `claude/hook-config.shared.json` is asserted to parse. Run this item when changing that file too.

    ```bash
    py -3 claude/scripts/tests/test_settings_sync.py
    bash claude/scripts/tests/test-setup-link-loop.sh
    ```

99. **`_gh_project` shared-module test** — required when changing
    `claude/scripts/_gh_project.py` ([ADR-141](adr/141-project-item-id-creation-time-cache.md),
    dev-env#1057).

    `_gh_project.py` is the shared `gh project item-add` wrapper used by both
    `post-tool-use.py`'s hook-triggered adds and `reconcile-project-board.py`'s orphan-add step
    (ADR-073). This item covers its newer half: a best-effort item-ID cache that turns "resolve
    a board item ID from an issue/PR number" from an unconditional ~719-item board fetch into a
    near-zero-cost lookup for the common case (the recipe root `CLAUDE.md` → `## GitHub Project`
    documents, `get-project-item.sh`, and `post-pr-merge-project.py`'s `find_project_item` all
    read the same cache — see those files' own tests, items 6 and 12, for their consumer-side
    coverage; `reconcile-project-board.py`'s opportunistic full-board backfill is covered by
    item 29's `test_backfill_item_cache_populates_every_item`, not here, since it's pure with
    respect to `reconcile-project-board.py`'s own fixtures).

    22 cases, **fully hermetic** — every scenario passes an explicit `cache_path` (or the
    `PROJECT_ITEM_CACHE_PATH_OVERRIDE` env var, checked at call time exactly like
    `_hookutil.record_heartbeat`'s `HOOK_HEARTBEAT_DIR_OVERRIDE`) pointed at a tmp-dir file.
    Nothing writes the real `~/.claude/scratch/project-item-cache.json`. `add_to_project`'s own
    `subprocess.run` call stays untested by this repo's no-subprocess-mock convention (see the
    module's own docstring) — but its cache-write side effect, `_cache_new_item`, sits entirely
    on the Python side of that boundary and is fully covered directly, which is what actually
    exercises the new logic without needing to mock `gh`.

    Mirrors `test_hookutil.py`'s env-override precedence tests exactly (env override beats an
    explicit `cache_path` argument; an empty-string override falls through rather than being
    treated as a real path) — same shared idiom, same regression shape worth guarding the same
    way. `write_item_cache_entry`'s atomic tmp-file + `os.replace` swap is pinned the same way
    `record_heartbeat`'s is: no leftover `.tmp` file, and a write that can't create its parent
    directory (a plain file occupying that path) degrades silently rather than raising.

    ```bash
    py -3 claude/scripts/tests/test_gh_project.py
    ```

100. **journal-compose-meta test** — required when changing
    `claude/scripts/journal-compose-meta.py`, the meta handling in
    `claude/skills/journal-compose/SKILL.md` (Step 2b, Step 3's no-prompt rule, the Phase 1 template's `META_TRIGGER=` lines,
    Step 6.7, Phase 2's `verify` error check, Step 10's `check-clean` and `check-staged`, Phase 2's and Step 10's staging and commit
    blocks (the end-to-end tests extract and run them), both Step 10.5 pathspec lists),
    the "Meta journal (`sessions/meta/`)" trigger list in `claude/CLAUDE.md`, or the meta rule in
    `claude/routines/daily-journal-compose/SKILL.md`
    ([ADR-082 Addendum, 2026-10-02](adr/082-journal-compose-worktree-isolation.md),
    [ADR-129 Amendment 2](adr/129-journal-shell-write-guard.md), dev-env#52 and dev-env#892). Also run
    item 83 when the Step 10.5 block changes.

    The helper is the mechanical half of `/journal-compose` Step 6.7: it verifies the trigger records a
    compose reports, writes the survivors as compose-generated derived stubs, gates the composed meta
    journal before it enters the compose worktree, and proves nothing for the date was left behind —
    in the working tree (`check-clean`) and in the index the commit is built from (`check-staged`).
    It is a script, rather than skill prose, because the harness refuses the coordinator's Write/Edit
    into the compose worktree (dev-env#1119) and nothing else could give "an unattended compose writes
    its meta entry" a regression test. The LLM steps (a Phase 1 subagent reporting records, the
    coordinator composing the journal) are **not** exercised offline — the dry run below stands in for
    them.

    104 cases, hermetic: `tempfile` trees, no network and no `gh`, and the git fixtures pin
    `core.hooksPath` to an empty directory and `commit.gpgsign` off so a developer's global git setup
    cannot reach them (dev-env's own global `pre-push` hook calls `gh` for a past `draft/` branch pushed
    to a remote whose URL contains "engineering-journal" — exactly what the end-to-end fixture does when
    the temp path says so; the tests were re-run with such a path and the hooks active). The
    subprocesses are `git` itself —
    the `check-staged` cases and the `install` cases that need to know whether a journal is tracked
    need a real index (a linked worktree built in a temp directory) — and, for the two end-to-end
    tests, a Git for Windows `bash` (found beside `git` if `PATH` offers the WSL launcher; the test
    fails loudly rather than skipping when none exists):

    **The #52 acceptance, as a fixture day** —
    `test_issue_52_acceptance_a_fixture_day_ends_with_a_composed_meta_journal_and_no_prompt`: two
    projects' stubs and no `sessions/meta/`, records for two trigger categories plus one fabricated
    quote. It asserts derived stubs and schema-valid manifest shards appear, the fabricated record is
    rejected by name, a composed journal installs, `check-clean` fails before Step 9 and passes after
    a simulated Step 9, and the worktree ends holding `sessions/meta/DATE-<slug>.md` and no `_draft.md`.

    **The #892 regression** — `test_issue_892_regression_the_old_draft_file_fails_check_clean` is the
    old Step 2b's output (`sessions/meta/DATE_draft.md`); it must fail the tree-wide check.
    `test_issue_892_regression_meta_composes_the_same_whether_or_not_real_meta_stubs_exist` pins the
    convergence the design rests on: meta already in the composed set and meta absent from it end in
    one canonical journal path.

    **The single-project flow never asks either** (dev-env#1128) —
    `test_single_project_step_3_never_asks_for_a_slug_or_confirmation`: Step 3, whitespace-flattened, may
    not say "ask the user", "confirm before writing" or "What slug should I use", and must say "never
    prompts". It carries the pre-#1128 Step 3, reflowed, as its known-bad case; the real pre-#1128
    `SKILL.md` from `origin/main` tripped all four checks when the test was written.

    **Every rejection class is named** (`test_each_rejection_class_is_named`): `meta` as a source
    project, an unsafe or unknown project, an unknown type, a wrong-date or missing stub, a stub path
    for another project, `../` traversal, empty fields, a non-object record. A record is a claim; the
    report says which claim failed and why, and a rejected record writes nothing.

    **The coordinator enters its compose worktree** (dev-env#1119) —
    `test_compose_session_enters_its_worktree_and_exits_before_removing_it`: Step 0.6 must decide by the
    session's repository (`--git-common-dir`) and call `EnterWorktree` on `$WT` after `worktree add`, and
    Step 11 must call `ExitWorktree` with `keep` before `worktree remove "$WT"`. Its known-bad case is the
    pre-#1119 shape (create and remove, never enter); `origin/main`'s pre-fix `SKILL.md` reported all
    three gaps when the test was written. What the app refuses, and that the entry lifts it for
    subagents too, was probed by hand (ADR-082's 2026-12-10 addendum); no offline test can call the
    app's tools.

    **Evidence has to discriminate** (`test_evidence_too_short_to_discriminate_is_rejected_by_name`): a
    verbatim match proves little when the quote is a letter. The PR #1126 review showed `e` and `PR`
    are substrings of every stub, so a fabricated record carrying either verified; evidence under
    `MIN_EVIDENCE_WORDS` (3) words is now rejected by name. A phrase that occurs **only in the opening
    brief** — the block that starts at the `<!-- opening-brief` marker (or, in the three stubs that omit it, a
    line beginning "Opening brief") and runs to the first heading; it carries the previous day's context
    — is rejected by name too (`test_evidence_in_the_opening_brief_is_rejected_by_name`). The search
    runs outside the block first, because session bodies repeat the brief that carried their work
    forward (`test_evidence_the_session_body_repeats_from_the_opening_brief_is_found_in_the_body`; the
    first version took the first occurrence and rejected a quote copied correctly from the body).
    Earlier drafts of this rule failed on real shapes no fixture had, each found by replaying real data:
    "no H2 above" rejected the real `### Session:` stubs the scheduled routines write
    (`test_a_scheduled_routine_stub_with_only_an_h3_session_heading_stays_citable`), and "anything above
    the first heading" rejects the `**PR:**` / `**Issue:**` metadata lines two lifting-logbook stubs
    carry there (`test_lines_above_the_heading_that_are_not_an_opening_brief_stay_citable`). The other
    evidence cases pin NFKC, whitespace and wrapped-line matching, a correctly escaped Windows path, an
    excerpt that stops at headings and HTML comment markers so none are copied into a derived stub, and
    JSON Lines input where one malformed line costs only itself
    (`test_one_malformed_json_line_is_a_named_rejection_not_a_failed_batch`).

    **Replace semantics, idempotence, and real stubs.** Two runs are byte-identical; a re-run replaces
    the earlier derived set; a *failed* re-run leaves it alone. A write that fails while staging leaves
    the earlier set untouched; one that fails while swapping clears every derived file — all or nothing,
    because the swap deletes the earlier set first and so cannot restore it, and a mixture is the worst
    state — with no temp file left either way (`test_a_failed_swap_leaves_no_derived_files_and_a_failed_staging_keeps_the_earlier_set`).
    A file that cannot be removed is reported (`META_ABANDON_FAILED=`, exit 1), never raised as a
    traceback (`test_a_locked_derived_file_is_reported_by_abandon_and_stub_not_raised_as_a_traceback`). A
    derived stub bumps past a real `2359NN` stub and past the name of a real orphan manifest, and
    `abandon` never deletes a real file; records for the same stub, category and evidence line are
    deduped and counted, the latest attempt winning.

    **`install` is a gate, not a copy.** A missing heading, or a derived stub whose own `## Session`
    section does not cite each of its `Source:` paths, refuses with exit 2 and copies nothing. The
    check is per category and assigns each category its own session — the one whose title *begins*
    with the category's label (Step 6.7's contract; a subtitle may follow), compared the way
    `resolve_type` compares labels: NFKC, backticks dropped, whitespace collapsed, case folded, leading
    `**` ignored, because the Step 2b table itself writes two labels with backticks
    (`test_install_matches_a_title_to_its_label_ignoring_backticks_case_and_spacing`): a journal that folds two
    categories sharing one source stub into one session fails, a source cited only in some other
    session fails, a real meta session that merely mentions a label cannot hide the derived one
    (`test_install_matches_each_category_to_its_own_session_not_the_first_one_carrying_the_label`), and
    a subtitle that names another category cannot capture that category's session
    (`test_install_does_not_let_a_subtitle_naming_another_category_capture_its_session`; matching the
    label anywhere in a title sent the coordinator to fix the wrong session and then accepted a journal
    with the real citation still missing).
    Derived stubs with no extractable `Source:` or category label are exit 1 (a citation check that would
    pass vacuously is refused), as is a day with no meta stub at all; zero derived stubs prints
    `SOURCES_CITED=n/a` explicitly. It **replaces the journal it installed earlier in the run**
    (untracked in the compose worktree) so Step 6.7's "expand the staged file and re-run" remedy works —
    including under a different slug, because there is one journal per date
    (`test_install_replaces_the_journal_it_installed_earlier_so_the_fidelity_remedy_works`; the second
    review found the remedy refused by the very journal it had just written). It never replaces one the
    draft branch already carries (tracked): `META_JOURNAL_EXISTS=` and exit 1, with a byte-identical
    re-install a no-op (`test_install_never_replaces_a_journal_the_draft_branch_already_carries`). Where
    git cannot say — no linked worktree, or a worktree whose link is broken — it stays conservative and
    replaces nothing, and says so under its own key, `META_INSTALL_UNVERIFIED=<why>`, not as "already
    exists in the draft branch": Step 6.7's failure policy treats `META_JOURNAL_EXISTS=` as a reason to
    stop, and a git problem must not be reported as that
    (`test_install_never_replaces_a_journal_git_cannot_vouch_for_and_names_a_different_cause`,
    `test_install_in_a_linked_worktree_whose_git_fails_is_unverified_not_already_existing`). CRLF input
    is written LF.

    **`check-clean` and `check-staged`.** `check-clean` names each leftover shape — a date's stub,
    manifest shard, legacy `DATE.manifest.jsonl`, `DATE_draft.md` or temp file — one level deep in
    every `sessions/<project>/`, ignores other dates and composed journals, and treats a worktree
    without `sessions/` as a precondition error, not a pass. `check-staged` runs against a real linked
    git worktree and fails on the blind spot `check-clean` cannot see: a clean working tree whose real
    meta stub deletion, composed meta journal and README edit were never staged (the #892 shape, shipped
    with a green check). It passes once the skill's own staging commands have run, ignores the compose
    lock files, and reports a failing `git status` as exit 1. The helper also refuses a primary checkout
    (a `.git` directory) and an empty or relative worktree argument, which would resolve against the
    current directory.

    **`verify` measures, so Phase 2 never acts on a subagent's report** (dev-env#971, ADR-082's
    2026-12-10 addendum). It reads the same `REQUIRED_HEADINGS` as `install` and counts the journal's
    lines against the project's `DATE_*.stub.md` files only. The cases: a complete journal passes with
    the exact measured counts; one missing two headings fails with `STRUCTURE=missing:Key
    Decisions,Reflection` (the 2026-10-01 report said `ok`); 33% fails `under-50` and 67% passes as
    `under-80`; exactly 50% passes and one more source line fails; a "no-op expansion" (the same
    file written back) measures the same and still fails, the 2026-08-08 incident; CRLF and BOM
    journals count like LF ones; and `meta`, a traversal, another project's directory or date, an
    unreadable journal, too few arguments and a run after Step 9 deleted the stubs are each exit 1.
    Calibration of the 50% floor: 276 project composes on engineering-journal (`main` and every
    pull-request head, 2026-12-10), which it fails on 5, each genuinely compressed (8.8% to 47.2%).
    Raising the floor to 30% or dropping the heading check turns three of these cases red.
    A drift case requires Phase 2 to show the `verify` invocation, the no-resend rule and the
    `FIDELITY_SHORTFALL` / `FIDELITY_MISREPORTED` lines, and the Phase 1 template its
    `STATUS=no-progress`.

    **`verify`'s two report-only checks** (dev-env#1574, ADR-082's 2026-12-11 addendum). Neither
    changes the exit code. Calibration harness:
    `py -3 experiments/2026-12-journal-verify-calibration/calibrate.py --render 10`, which prints
    counts only because engineering-journal is private.
    - **`TOC_ANCHORS`**: a TOC entry (a list item that is only `[text](#anchor)`) whose anchor
      matches no heading's GitHub slug, no `-N` repeat and no `<a id|name>`. Headings and fences
      follow CommonMark as GitHub renders it: up to three spaces of indent, closing `#`s, a fence
      closed only by the same character at least as long, and a percent-encoded anchor decoded
      before matching. Corpus:
      every composed journal on engineering-journal `main` at 2026-12-11, 647 with a TOC (of 869).
      It flags 84 (13%), spread over every month from 2026-04 to 2026-12, so no window on `main` is
      free of them. Ground truth is GitHub's own rendering of each file (`Accept:
      application/vnd.github.html`): **84/84 flagged journals are really broken there** (no false
      positives), and 56/56 unflagged journals (every 10th) agree. Known-bad cases are the 2026-10-01
      career-playbook first compose (eight TOC entries whose text had been rewritten) and entries
      such as `#session-1` for a `Session 1 — …` heading. The slug cases in
      `test_heading_slug_matches_githubs_rendered_anchors` are taken from that rendering: emphasis
      markup outside code spans renders away (`__file__` becomes `file`), and a space before `--`
      gives three hyphens.
    - **`TOKEN_PROVENANCE` / `TOKEN_PLACEHOLDER`**: sessions in `token-sessions.jsonl` whose first
      turn falls on the date (UTC, as `token-report.py` buckets them) and whose `cwd` is under
      `Git/<project>` (worktrees included) must each be named by short id in Token Usage, outside the
      raw report's rows (`| YYYY-MM-DD |`, numbered or not) and outside a subsection whose heading
      names `token-report`. A stub with no row for the date requires nothing. `TOKEN_SESSIONS` is
      that count, or `unknown` when the log is missing; an unreadable or hostile log (bad bytes,
      non-object rows, deep nesting) degrades to `unchecked`, never a crash. The project is the
      folder after `Git` in `cwd`, which matches `token-report.py --project` for a project's own
      clone and worktrees. **Scope gap:** a session run in a sibling clone or a folder outside
      `Git/` counts for no project, so the check can't see it.
      `TOKEN_PLACEHOLDER` counts lines with an `input=0` outside backticks. Known-bad: the 2026-10-01
      dev-env and career-playbook journals as first composed (engineering-journal #273's head),
      `missing` 3/3 and 4/4. Known-good: the same two journals as repaired (#274), `ok`. Both are
      reproduced as fixtures in `test_issue_1574_*`, since the real journals are private and the
      2026-10-01 log rows are on another machine. On `main`'s journals from 2026-10-20 (this
      machine's log start) it reports `missing` on 92, `ok` on 5 and no rows on 82, and
      `TOKEN_PLACEHOLDER` is non-zero on 15. These hits are
      real, because the Section 7a template named no session id until this change, so this check
      measures conformance to a new rule. The log is per machine, so a compose sees only that
      machine's sessions.
    - **Why neither fails a compose.** `TOKEN_PROVENANCE` has two known-good references and fires on
      92 of the 97 recent journals that have logged sessions (95%), which is too thin to fail a scheduled run. `TOC_ANCHORS` is precise, but
      a broken anchor is a navigation defect that the coordinator fixes in one edit. Failing a
      project on it would cost a re-spawn round on about one journal in eight. Phase 2 has the
      coordinator fix what each line names, or copy it into the PR body as `VERIFY_REPORT`.

    **Drift gates** (extraction asserted non-empty before anything is compared): the eleven heading
    regexes equal both `chk()` copies in `SKILL.md`; the seven trigger slugs equal the skill's
    `**Trigger slugs**` line **and** the copy inlined in the Phase 1 template (a subagent acts on its
    own template's copy, not a pointer to another section — ADR-082's 2026-07-23 addendum), and the
    Step 2b table's category labels equal the helper's; the template tells each subagent to emit its
    own `project`; the old y/n prompt and any `_draft.md` staging are absent (checked on
    whitespace-flattened text, so a reflowed paragraph cannot hide one); Step 6.7 shows the `stub`,
    `install` and `abandon` invocations and its closing sentence still routes meta through Steps 8a and
    8b; Step 10 shows `check-clean` and `check-staged`; the meta staging lines in Step 10 and Phase 2
    are real commands, not commented-out ones, and neither section mentions `META_STATUS` at all
    (a `FAILED` pass can still have installed a real-stub journal; `META_JOURNAL` says one exists, and
    Step 6.7 must still define both); **every fenced block that commits — Phase 2's and Step 10's —
    re-runs `check-staged` first, on a line that is exactly a brace-group stop** (`|| { echo "…"; exit
    1; }`; `test_every_commit_block_re_runs_check_staged_first_and_stops_on_its_failure`), because a
    looser match let `|| ( …; exit 1 )` (the `exit` leaves only a subshell), `|| echo "…exit…"` and
    `|| true # exit 1` through — each looks like a guard and stops nothing; Phase 2's push target is an
    explicit `<placeholder>` so a coordinator that substitutes only the date fails loudly on the
    `-recovery` path instead of pushing to the wrong branch; **both** Step 10.5 replay pathspec lists
    name `sessions/meta/` (omitting it silently drops the meta journal on the conflict-recovery
    path); the "Meta journal" trigger list in
    `claude/CLAUDE.md` has the helper's seven categories; the routine carries the unattended meta rule,
    and its step 5 and step 6 each carry their own instruction (the constraint bullet also says
    `Meta journal:`, so a whole-file substring check could not tell whether either step still did).

    **Calibration (ADR-144), run at implementation and again after each review round.** Two checks
    classify stubs the tests do not enumerate — the evidence minimum and the opening-brief block —
    and every other check keys on a literal token. Heading check against real
    engineering-journal corpora — known-good: the four meta journals dated 2026-10-01, 2026-08-25,
    2026-08-31 and 2026-07-21, **4/4** pass; known-bad: the career-playbook 2026-10-01 journal as
    merged in engineering-journal #273, flagged for exactly the four headings #971's comment names (Key
    Decisions, Token Optimization Suggestions, Next Session Context, Further Reading). Evidence minimum
    — known-good: the six real evidence phrases of the dry run below run **7 to 12 words** (shortest:
    `` `CLAUDE.md` is at 109,791 of 110,000 bytes ``, 7 words), so the constant sits 4 words below the
    worst known-good observation, and 6/6 are accepted; known-bad: `e`, `PR`, `.`, `-`, `the`,
    `The merged` and `the gap`, 7/7 rejected, the first two being the records the PR #1126 review showed
    verifying against every stub; one fabricated phrase of ordinary length, 1/1 rejected by name.
    **Opening-brief block**, measured with the helper's own `opening_brief_span` and `locate_evidence`
    over **all 750 stubs ever committed to engineering-journal** (every ref, first-added blob; a
    reviewer re-ran it later that day over 751 with the same result): 65 carry
    an opening brief (62 behind the `<!-- opening-brief` marker, 3 older ones that begin "Opening
    brief") and the rule finds the block in **65/65**; the other **685** (683 with only blank or
    comment lines above the first heading, 2 with `**PR:**` / `**Issue:**` metadata lines) get no
    block, **0/685** — the 2 are exactly what a blanket "anything above the first heading" rule would
    have wrongly rejected. Known-bad probes (a 5-word phrase from the brief's first prose line): 65/65
    rejected as brief-only. Known-good probes (a 5-word phrase from the first prose line below the first
    heading): 750/750 accepted, 0 false rejections. The echo class — a session-body line repeating a
    7-word run of the brief — occurs in 10 of the 65 briefed stubs; the rule accepts all 10, and the
    first-occurrence version would have rejected all 10. Drift gates, mutation-tested on copies of the
    skill, routine and global `CLAUDE.md` — controls: **13/13**
    pass unmutated; known-bad: **57/57** mutation cases caught (the old prompt, also reflowed across
    lines, `_draft.md` staging and "create it with" text reappearing; a `chk()` regex drifting or a copy
    deleted; a slug dropped, renamed or the slugs line deleted; a category label drifting; a slug
    renamed or the list deleted in the Phase 1 template's inline copy, or the template no longer
    emitting its own project; Step 6.7 renamed, losing `abandon`, or its closing list dropping 8a and
    8b; Step 10 losing `check-clean` or `check-staged`; the meta staging commands commented out, or
    the meta stub deletions no longer staged; either replay call omitting `sessions/meta/`; the
    routine losing the rule, the status line, its whole meta bullet, its step-6 report instruction or
    its step-5 pointer to Step 6.7; a trigger bullet removed from, or an eighth added to,
    `claude/CLAUDE.md`; and, added after the second review found them uncaught, Phase 2's
    `check-staged` invocations deleted while prose mentions remain (checked against two gates), the
    check moved after the push in Phase 2's or Step 10's commit block, either commit block's guard
    losing its stop or being deleted, and either section's staging keyed on `META_STATUS=composed`
    again; and, added after the third review found them uncaught, the guard rewritten as a subshell
    (`|| ( …; exit 1 )`), as `|| echo "…exit…"` or as `|| true # exit 1`, a commit block losing its
    guard, Phase 2 losing `git add -u sessions/`, Step 10's meta block losing its stub-deletion staging,
    the meta staging reworded to "When `META_STATUS` is `composed`", Step 6.7's `META_STATUS`
    definition reworded away, and Phase 2's push target turned back into a literal branch name — each
    of the guard and staging ones checked against both the structural gate and the end-to-end gate).
    The fourth review's additions are in the 57: either commit block pushing to a **literal**
    `draft/YYYY-MM-DD` (checked against the structural gate and the end-to-end gate; the fixture runs
    on the `-recovery` branch so a literal push lands on another ref), and Phase 2's `WT=` path or
    helper path reworded so a block would run against the real journal checkout or the installed
    helper (the end-to-end tests assert every substitution took effect).
    The behavior added in each review round was checked the other way too: the new helper tests and
    gates were run against the previous commit's helper and skill (`9e1fffd` for the second round,
    `fc8918f` for the third, `7783d12` for the fourth) and every one **fails** there (7 of 7, 7 of 7,
    2 of 2), then passes on the fix.

    **Documented dry run on the day that motivated this** (2026-10-01; scratch tree rebuilt from the
    pre-compose commit `11c69f99`, 8 career-playbook and 3 dev-env stubs with their manifests, no
    `sessions/meta/`): 7 records modelled on the hand-written meta entry's categories gave 6 accepted, 1
    fabricated record rejected by name, and four derived stubs (102 lines) whose manifests pass the
    repo's real `validate-manifest.py`. The real hand-written 2026-10-01 meta journal stood in for the
    composed output: `install` refused it as-is (`SESSIONS_MISSING` for all four derived categories)
    and accepted a per-category journal that cites every derived `Source:` path in its own session
    (`STRUCTURE=ok`, `SOURCES_CITED=6/6`, 187 lines against 102 derived source lines); installing the
    same bytes again is a no-op and a different slug is refused. `check-clean` reported 30 leftovers
    before the simulated Step 9 (22 real stub and manifest files, 8 derived) and `ok` after, leaving
    only `sessions/meta/2026-10-01-meta-triggers-career-playbook-dev-env.md`. Re-running this on the
    real day is what exposed the `###`-heading stub the first opening-brief rule rejected (5 of 7
    accepted instead of 6). The LLM steps — a subagent emitting `META_TRIGGER=` lines and the
    coordinator composing the journal — are not exercised.

    **End to end: the skill's own commit blocks, run for real** (second review, blocking 1; made a
    committed test by the third, non-blocking 2). `test_phase_2_blocks_end_to_end_…` and
    `test_step_10_blocks_end_to_end_…` extract the fenced bash blocks from `SKILL.md` — not retyped —
    substitute the placeholders and the helper under test, and run them in a real Git Bash against a
    real linked worktree and a bare origin. With the meta `git add` omitted (a real-stub-only meta
    journal left untracked), the staging block ends `CHECK_STAGED=unstaged` (exit 2) and the commit
    block exits non-zero **without moving the remote draft tip**: nothing is published. With the meta
    `git add` run, the staging block prints `CHECK_STAGED=ok` and the commit block pushes a commit that
    adds the meta journal, deletes the real meta stub and modifies the meta README. Before the second
    round's fix the same omission produced a pushed commit that deleted the stub and carried no
    journal. A structural test of the text alone could not tell a guard that stops from one that
    merely looks like it (`|| ( …; exit 1 )` passed the substring check and let the commit through),
    which is why these run the blocks: the mutation check shows each looks-like-a-guard variant
    failing the end-to-end gate. The tests find the interpreter beside `git` when `PATH` offers the
    WSL launcher, and fail rather than skip when there is none. The fixture is isolated from the
    developer's global git setup (hooks path, signing) and runs on a `draft/<date>-recovery` branch;
    every placeholder, `WT=` path and helper path substitution is asserted to have taken effect, so a
    reworded skill line fails loudly instead of running against the real journal checkout or the
    installed helper. The blocks call `py -3` exactly as the skill does, so the helper runs under
    whichever interpreter that launcher resolves (3.14 on the CI image).

    **Deliberate gaps.** `evidence` matching is exact after NFKC and whitespace normalization, so a
    mis-copied quote rejects a real trigger — loud and recoverable through the PR body and the
    late-meta runbook; a fuzzy matcher would need a calibrated similarity cutoff and would pass a
    fabricated claim at the margin. A verbatim quote proves the line exists, not that it supports the
    trigger type it is filed under: that judgment stays with the coordinator's composition and the PR
    reviewer; and a three-word phrase that recurs in a stub still verifies a fabricated record, quoting
    its first occurrence. The opening-brief block is recognized by its marker or its "Opening brief"
    label only, so a brief written some other way would not be excluded (every one of the 65 in the
    history is one or the other). Seven stubs label something "Opening brief" as a heading or below
    their first heading (five lifting-logbook `### Opening brief` stubs, one meta `## Opening Brief`, one
    `Opening brief:` under a heading); each holds that session's own opening request, not carried-forward
    context, and the rule leaves them citable.
    The `FIDELITY` ratio is reported, never gated.

    Run time under load ([dev-env#1681](https://github.com/brownm09/dev-env/issues/1681)): the linked
    worktree from `git_worktree()` is built once and copied per test, with the paths naming the template
    rewritten, which saves about 55 of the file's 125 git launches. The cases
    without git share one fixture tree that `worktree()` resets after each case instead of writing and
    deleting it 109 times ([dev-env#1684](https://github.com/brownm09/dev-env/issues/1684)): the reset
    removes what a case added and rewrites what it changed, told by size and a fixed old modification
    time, so unchanged files are never opened. A tree that can't be reset is discarded. Most of these
    cases redirect the process-wide stdout, so they can't share a thread pool. About three quarters of
    the run is the 55 `git` and `bash` launches that remain, the two end-to-end cases' skill blocks above
    all: measure those first if the file needs to be faster still.

    ```bash
    py -3 claude/scripts/tests/test_journal_compose_meta.py
    ```

101. **scratch-rm-allow test** — required when changing
    `claude/scripts/pre-tool-use-scratch-rm-allow.py`, or `_hookout.py`'s `plan_allow`/`emit_allow`
    (also run item 60 then) ([ADR-147](adr/147-scratch-only-rm-auto-allow-hook.md), dev-env#1134).

    The hook is the only one in this repo that *approves* rather than blocks or advises, so the suite
    is built around its one failure that matters: approving something it shouldn't. 51 cases, almost
    all end-to-end: each spawns the real hook with a PreToolUse JSON payload on stdin and asserts on
    stdout and exit code. Every case must exit 0, because the hook never blocks. An allow case must print
    exactly the PreToolUse allow JSON. A fall-through case must print nothing and leave stderr empty.

    **Allow cases** cover the shapes autonomous sessions actually wrote (dev-env#1134): a literal path;
    `S=...; rm -f "$S/x"`; `T="..." && rm -f "$T"`; a variable assigned on an earlier line and used
    unquoted; `cd <scratch> && rm -f rel`, including a chain of two absolute `cd`s; an absolute target after a
    `;` that follows a `cd`; `rm -rf` on
    a scratch subdirectory; a quoted backslash path; the `/c/` drive form (Windows only); a glob in the
    final component; `${NAME}` inside double quotes; `--` and a flag after a target (GNU rm permutes
    options); several targets, all named in the reason; and a backslash-newline continuation.

    **`~` and `$HOME`** (review finding 1 on PR #1135). Git Bash expands both from `HOME`, while Python
    (and so `_hookutil.SCRATCH`, the hook's default scratch) reads `USERPROFILE` on Windows. The cases
    run against a fake home (`HOME` and `USERPROFILE` both pointed at a temp directory, no scratch
    override), so they are hermetic and also pin that the default scratch is `_hookutil.SCRATCH`.
    Allowed: `~`, `$HOME`, and `S=~/...` with a matching `HOME`; `HOME` unset; `HOME` in MSYS `/c/...`
    form naming the same directory. No decision: a `HOME` naming a different directory (a literal
    path still allows then). The divergence cases are Windows-only end-to-end, because elsewhere
    Python's home *is* `$HOME`; an in-process case patches `_python_home` so the same rule (divergent,
    empty, and relative `HOME` are unresolved; a trailing separator is not divergence) runs on every
    platform.

    **Approval log.** An allow appends exactly one `<UTC ISO timestamp> scratch-only rm: ...` line to
    `scratch-rm-allow.log` in scratch; a fall-through writes nothing; a log past
    `APPROVAL_LOG_MAX_BYTES` rotates to `.1`; and a log path that can't be opened (a directory) still
    yields the allow, exit 0, and empty stderr.

    **Fall-through cases** each pin a rejection the ADR names: a non-rm segment chained on (`gh`,
    `|| true`, `; echo`); any `..` component, including in a `cd`; `||`, including
    `S=<outside> || S=<scratch>; rm -rf "$S/sub"`, where bash never runs the second assignment; a
    relative target after a `;` or newline that follows a `cd` (if the `cd` failed, `rm` runs in the
    session's repo cwd); a relative `cd` (`$CDPATH`); `$(...)` and backticks, including inside an assignment; an
    unresolved variable; a relative path with no `cd`; recursive on the scratch root (spelled four
    ways, including `cd <scratch> && rm -rf .` and `<scratch>/sub/..`); recursive with a final glob;
    a target outside scratch, alone and mixed with an inside one; a glob in a directory component; a
    pipe, a redirect, a background `&`, and an input redirect; disallowed flags and verbs (`-i`, `-v`,
    `sudo`, `xargs`, `/bin/rm`); an assignment prefix on `rm` (bash expands `$S` before that
    assignment applies); an unquoted expansion carrying a space; a single-quoted `'$S/x'`, which is a
    literal and so a relative path; a `cd` outside scratch; unterminated quotes; assignments or `cd`
    with no `rm`; `rm` with no target; brace expansion, a subshell, and `${S:-...}`; malformed stdin
    (empty, non-JSON, a JSON list, `null`, a `null` `tool_input`); and a non-Bash tool.

    **Non-vacuity.** The hook fails open, so a crash looks exactly like a correct fall-through from
    outside. Each Bash fall-through case therefore also loads the module in-process and asserts
    `evaluate()` raises the module's own `Reject`. A case that only falls through because of an
    unexpected exception fails. A heartbeat case confirms the `record_heartbeat` call fires.

    **Skips are visible.** A platform-gated case raises `Skip` and is printed as `SKIP` and counted in
    the `Tests:` line, never as a pass. Six cases are Windows-only (the backslash and `/c/` drive
    forms, and the four `HOME` divergence, unset, MSYS-form, and MSYS-root cases), so a non-Windows
    run reports `6 skipped`. The marker is deliberately not a leading `SKIP:`, which
    `run-hook-tests.py` would read as a whole-file skip.

    Hermetic: `SCRATCH_RM_ALLOW_DIR_OVERRIDE` points the hook at a temporary scratch directory and
    `HOOK_HEARTBEAT_DIR_OVERRIDE` keeps the heartbeat out of the real ledger. The hook only computes
    paths (`realpath`) and never deletes anything; the approval-log cases use their own temp scratch
    directories. Deliberate scope gap: the
    hook trusts `realpath` for symlinks and junctions, and no case builds one, because creating a
    symlink on Windows needs Developer Mode or elevation.

    ```bash
    py -3 claude/scripts/tests/test_scratch_rm_allow.py
    ```

102. **replay-scratch-rm-allow test** — required when changing
    `claude/scripts/replay-scratch-rm-allow.py`, or the hook's `check_command`/`Reject` surface it
    calls (also run item 101 then) ([ADR-147](adr/147-scratch-only-rm-auto-allow-hook.md) section 6;
    PR #1135 review finding 3).

    The script is ADR-147's calibration replay, committed so the success signal ("re-run the replay
    once the guidance has been live; a non-zero approval count, every approval spot-checked") is
    reproducible. It walks `~/.claude/projects/**/*.jsonl`, takes every Bash `tool_use` command,
    dedups, and runs the hook's own `check_command` in-process (the exact function `decide` calls). It
    reports total, unique, the rm+scratch candidate population, approvals (each listed with its
    resolved targets for spot-checking), approvals *outside* the candidate set, and the hook's own
    `Reject` messages for the candidates it did not approve.

    Ten hermetic cases over synthetic transcript trees under a temp directory, with
    `SCRATCH_RM_ALLOW_DIR_OVERRIDE` naming a temp scratch; nothing reads the real
    `~/.claude/projects`. Pinned: only Bash `tool_use` blocks count (PowerShell, text blocks, non-list
    content, and malformed lines are skipped without aborting the file); total vs. unique counts;
    candidates and approvals; the replay's approvals agree command-for-command with the hook's
    `decide()`, so the measurement can't drift from the hook; rejection reasons are the hook's own
    messages and are counted for candidates only; an approval outside the candidate filter (a scratch
    path without the word "scratch") is counted and marked; `is_candidate`'s word and case handling;
    `truncate` caps every printed command at `--width` (the privacy property); replaying never writes
    the hook's approval log; a missing `--scan-dir` exits 1; and the `--json` and text reports agree.

    ```bash
    py -3 claude/scripts/tests/test_replay_scratch_rm_allow.py
    ```

103. **hook-launch test** — required when changing `claude/scripts/_hook_launch.py`, the command
    form of any hook in `claude/settings.shared.json`, or `_settings_sync.py`'s `ensure_launcher`
    (also run item 98 then) ([ADR-148](adr/148-missing-hook-script-fails-open-via-launcher.md),
    dev-env#1146).

    Every wired hook runs as `pyw -3 ~/.claude/hook-launch.py <script>`. Without the launcher a
    missing script makes Python exit 2, which Claude Code reads as a block on every matching tool
    call, machine-wide; that happened live on 2026-10-09. Eighteen cases, most running the launcher
    as a real subprocess against throwaway fixture scripts in a temp directory. Every run points
    `HOOK_LAUNCH_STATE_DIR` at a fresh temp directory, so no case touches the real
    `~/.claude/scratch` and no throttle state leaks between cases:

    - **A missing script fails open.** Exit 0 and exactly one stdout line that parses as
      `{"systemMessage": ...}`, pure ASCII, naming the script and the recovery commands. The
      recovery text is asserted PowerShell-safe, with no `&&` and no `git -C ~`, since a locked-out
      user's hook-free terminal is Windows PowerShell 5.1. The repo it names is the realpath of the
      scripts directory, two levels up, falling back to the expanded `~/Git/dev-env`. The same
      holds for a directory path and for no argument. Both fail-closed gates fail open too, with a
      "NOT enforcing" warning: a missing gate has no code left to scope its block, and both are wired
      on every Bash call, so failing closed would block all Bash (the user's decision, recorded in
      ADR-148). The known-bad reference, a bare `python <missing>.py`, is asserted to exit 2, so the
      premise is re-checked on every run. A missing `hook-dispatch.py` whose arguments name a gate
      (dev-env#1180: the gates run inside it) also fails open, but warns on every run, naming the
      gate; one naming no gate is throttled like any other script.
    - **The warning is throttled, gates excepted.** A second run within the window is silent, a
      different script has its own window, a missing gate is announced every time, and a state
      directory that cannot be created means "announce" (fail open).
    - **A present script is untouched.** Exit codes 0, 2, 7, a fall-through 0 and a traceback's 1
      pass through, with stderr intact. stdin reaches the hook and its stdout comes back.
      `__name__ == "__main__"`, `__file__` (absolute), `sys.argv` (extra arguments included), `sys.path[0]` (the
      script's own directory, so a sibling `import _helper` resolves),
      `sys.modules["__main__"]` and `__spec__ is None` all match a direct run, and a UTF-8 BOM with
      non-ASCII source compiles.
    - **It stays cheap and in-process, enforced structurally.** An AST scan forbids
      `subprocess`, `runpy`, `multiprocessing`, `pkgutil`, `importlib` and `os.exec*`/`os.spawn*`/
      `os.system`, and allows only `builtins`/`os`/`sys` at module level. Four known-bad snippets
      are checked first to prove the scan can fail. A timing case reports the median of five
      interleaved runs but never fails: a bound loose enough to survive a shared CI runner also
      passed a runpy-based draft (+44 ms against +2 ms).
    - **It is stdlib-only.** An AST scan of its imports rejects any module that lives in
      `claude/scripts/`, because the installed copy has to work when that tree is stale or broken.
      `GATE_SCRIPTS` equals `test_hook_safe_exit_guard.FAIL_CLOSED`.
    - **One real `pyw -3` run** when pyw is on PATH; without it that one case reports a skip in its
      own detail line, and the `py -3` cases still run.

    The wiring side is gated elsewhere: item 63 asserts every shipped command uses the exact
    launcher form (with the direct form as its known-bad reference), and item 2 asserts `pyw` plus
    the launcher in position 3. Item 98, group 8, covers install (including refusing a source that
    does not compile), the sync-time guard, quoted-path tokenizing and the PowerShell-safe recovery
    text.

    ```bash
    py -3 claude/scripts/tests/test_hook_launch.py
    ```

104. **hook-timing-report test** — required when changing `claude/scripts/hook-timing-report.py`,
    or `_hookutil.py`'s `record_duration` line format (also run item 27 then) (dev-env#848,
    [ADR-106 Amendment 2](adr/106-hook-heartbeat-liveness-ledger.md)).

    Every wired hook's `record_heartbeat` call now also appends `{t, run_ms, startup_ms}` to
    `<hook>.dur.jsonl` beside its heartbeat, and this report turns those lines into per-hook
    medians and 90th percentiles: the before/after evidence for hot-path gating (dev-env#849) and
    the hook dispatcher (dev-env#851). Nine offline cases, each with its own temp ledger:
    nearest-rank `percentile` (including one value and none); `load_hook` keeping in-window samples
    while skipping out-of-window, malformed, non-object and untimestamped lines; `main` printing a
    `#`-numbered table slowest median run first, with `-` for a hook whose startup was never
    sampled, a final column giving how many hours back each hook's data reaches (retention is by
    line count, so it can be shorter than the window), and ignoring the `.ts` heartbeat files
    beside the data; an empty ledger, one with no `*.dur.jsonl` files, one whose fires are all older
    than the window (naming the newest fire's age and a `--since-hours` that shows it, then checking
    that it does) and a missing folder each getting their own message, with exit 0; `--since-hours 0`
    exiting 2 as a usage error; `--help` describing both options with unit, default and contents; the
    table naming its sort key and ending with a legend for every column (dev-env#1505); and a round trip
    proving the report reads exactly what `_hookutil.record_duration` writes, so the writer and
    reader cannot drift apart unnoticed.

    ```bash
    py -3 claude/scripts/tests/test_hook_timing_report.py
    ```

105. **turn-count-hook journal-stub band test** — required when changing
    `claude/scripts/turn-count-hook.py`
    ([ADR-150](adr/150-context-growth-journal-stub-trigger.md), dev-env#1160).

    The hook nudges Claude to update the session's journal stub the first time cumulative context
    growth reaches each band, and warns with `[session-size]` on the same growth figure. Twenty-four
    cases, all against fixture transcripts in a temp directory with the module's `SCRATCH` swapped out,
    so no case touches the real `~/.claude/scratch`:

    - **Growth is cumulative, from the first turn.** `get_context_stats` sums every increase between
      consecutive main-thread assistant turns. A compaction's drop is not subtracted. Sidechain
      records, and zero-usage synthetic turns (`"model": "<synthetic>"`, such as "No response
      requested."), neither set the current size nor add growth. Before that skip, a synthetic
      turn reset the current size to 0 and the next real turn added the whole context back as
      growth, which the `/review` of PR #1164 found in 38 of 192 local transcripts. A record with
      a non-integer usage field (`null`, a string) is skipped rather than raised, since one bad
      record would otherwise silence every warning for the rest of the session. A record whose uuid
      was already seen is skipped: `/compact` re-appends earlier turns, same uuids, before its
      `compact_boundary`, and counting them made the replaced context read as current and added
      its rises to growth twice (dev-env#1566, [ADR-150 Amendment 2](adr/150-context-growth-journal-stub-trigger.md)).
      The fixture is turns, copies of two of them, the boundary, the summary, then a later turn.
    - **The size warning keys on growth, not absolute size** ([ADR-150 Amendment 1](adr/150-context-growth-journal-stub-trigger.md#amendment-1-2026-11-06--the-size-warning-also-keys-on-growth),
      dev-env#1217). A 167k start with no growth is silent and writes no state file. It fires at the
      first threshold and each step, naming the growth and the current size. A jump over several
      thresholds warns once and records the highest, a post-compaction re-climb fires only when
      growth reaches the next threshold, and the text is ASCII. End to end, the warning is absent at
      a large start and present on stdout after growth, with exit 0 both times.
    - **Each band fires once.** Below the first band is silent. Band 1 and band 2 each fire exactly
      once, and a jump straight to band 3 nudges once and records band 3.
    - **Post-compaction.** After a compaction, climbing back past the absolute size that fired band 1
      does not fire it again. Band 2 fires only when cumulative growth reaches it, and a second
      compaction leaves the recorded band unchanged.
    - **Unsafe or missing session id** (empty, `None`, `../evil`, or a trailing newline, which `$`
      would accept under `.match`) never fires and writes no state file, so sessions without an id
      cannot suppress each other. End to end, an unsafe id makes the existing warnings fall back to
      `*-unknown` scratch files.
    - **Config.** `hook-config.json` overrides are honored, and each key falls back to its default
      independently on a missing, non-positive, non-integer, JSON `Infinity`, non-object or
      malformed value.
    - **Stub discovery and the nudge.** The newest main-thread Write/Edit of a `*.stub.md` is named,
      with the Edit tool. A Read, a Bash `git add`, a sidechain write, and a write whose
      `tool_result` is an error (blocked, denied, failed) are ignored. With no stub,
      the nudge says to create one with the Write tool. The text is ASCII, starts with
      `[journal-stub]`, and carries the ADR-129 rule.
    - **End to end.** `main()` runs as a subprocess with a temporary home directory: two prompts in
      the same band produce one nudge, and garbage stdin still exits 0.

    The `[prompt-count]` warning is covered only for firing at its threshold with ASCII text, and in
    the unsafe-id case.

    ```bash
    py -3 claude/scripts/tests/test_turn_count_hook.py
    ```

106. **heartbeat-ledger isolation gate** — required when adding or changing any test that runs a
    real wired hook (a subprocess or a `<module>.main()` call), or when changing
    `claude/scripts/tests/_heartbeat_isolation.py` (dev-env#1163).

    Every wired hook's `main()` starts with `_hookutil.record_heartbeat()` (ADR-106), which writes
    `~/.claude/scratch/hook-heartbeat/<hook>.ts` and appends to `<hook>.dur.jsonl` (item 104). A
    test that runs a real hook without `HOOK_HEARTBEAT_DIR_OVERRIDE` refreshes that hook's
    liveness heartbeat, which can hide a hook that stopped firing in production for up to the
    7-day cadence, and mixes test fires into the timing data. Hook-driving tests call
    `isolate_heartbeat()` from `_heartbeat_isolation.py` once at module level. It points the
    override at a temp directory for that test process, so in-process `main()` calls and every
    subprocess that inherits `os.environ` are covered. A test that builds a subprocess
    environment from scratch sets the variable in it itself, as `test_hook_liveness_check.py`
    does (it points the override at its temp home's ledger, the directory the hook reads back),
    and the two bash gates export it. The override is set per test file, not by
    `run-hook-tests.py`, because `test_hookutil.py`'s precedence tests need it unset.

    The gate classifies every `test_*.py` and `*.sh` in both test directories. A file is
    *hook-driving* when a code string contains a wired script's basename from
    `claude/settings.shared.json` and the file runs something:
    - A subprocess call that launches Python. That covers `subprocess.run` and friends, also
      under an alias (`import subprocess as sp`) or as a bare `run` from
      `from subprocess import run`. The call launches Python when its arguments name
      `sys.executable`, a `py`/`python` literal, or a shell string starting with one, or when
      they use a launcher: a function, method or variable anywhere in the file that names one
      (`_py_cmd()`, `self._py()`, `PY = [sys.executable]`, `cmd = [sys.executable, HOOK]`).
    - A `.main()` call on a module or an expression (`mod.main()`, `_load().main()`).
    - A `runpy` call.
    - In bash, any `py -3`, `pyw -3`, `python`, `$PY` or `$PYTHON`, matched case-insensitively.

    A bare `main()` (the test file's own runner) and `unittest.main()` do not count. A file is
    *isolated* when one of these holds:
    - It calls `isolate_heartbeat()` as a module-level statement, so the call runs at import.
      A call inside a test function runs too late.
    - It *sets* the override: a subscript assignment (`env["…"] = …`), a dict-literal key, or
      a keyword argument (`dict(os.environ, …=…)`). In bash, an assignment or `export`.

    Naming the override in a docstring, a comparison, a `.pop()` or an `unset` does not count.
    Every hook-driving file must be isolated, with no exemptions.

    Known gaps:
    - The detector does not follow a launcher defined in another module.
    - It misses a hook path built without the hook's literal basename, and `main` reached
      through `getattr`.
    - It cannot tell whether a hand-built environment (`env={"PATH": …}`) in a file that also
      calls `isolate_heartbeat()` drops the override.
    - The bash rule only checks that some line sets the override, not that it does so before
      the hook runs.

    The non-empty floor guards against the detector going blind across the board, not against
    one new test using such a shape. Embedded fixtures cover the shapes it does recognize.

    Calibration, measured 2026-10-30 against `ec66eb1` before the fix. A temporary probe in
    `record_heartbeat` logged every call that resolved to the real ledger, tagged by test file.
    Fifteen files wrote there (13 Python, plus `test-auto-merge-checkpoint-gate.sh` and
    `test-merge-findings-gate.sh`), led by `test_canonical_mutate_guard.py` at 43 fires per
    run. The detector flagged all 15. It also flagged 10 more that ran real hooks under a
    temp-HOME redirect. The rule above treats those as offenders too, since one of the 15,
    `test_skill_file_size_advisory.py`, mixed both and leaked from its unredirected cases. It
    flagged no file that never ran a hook. An earlier version that counted any `main()` call or
    any subprocess flagged 19 extra files; the bare-`main()` and Python-launch rules removed
    them. After the fix the same probe logged zero writes across the whole suite.

    Two rounds of review widened the hook-driving shapes to everything listed above and
    narrowed "isolated" to setting the override rather than naming it. On the real corpus the
    detector still classifies the same 29 files as hook-driving, all isolated, so neither
    round added a false positive or exposed a new leak. The 29 are the 15 writers, the 10
    temp-HOME drivers, and 4 files isolated before this change (`test_worktree_path_check.py`,
    `test_sibling_hooks_hardened_io.py`, `test_scratch_rm_allow.py`, `test_turn_count_hook.py`).

    Embedded fixtures pin each known-bad shape:
    - every hook-driving form listed above, unisolated;
    - a docstring-only mention of the override;
    - `isolate_heartbeat()` called only inside a test;
    - the override name only compared and popped;
    - two bash gates: one unisolated, one that only `unset`s the override and calls `$PYTHON`.

    They also pin the known-good ones:
    - each isolation form (module-level call, subscript, keyword) and an isolated bash gate;
    - a test that loads a hook and runs git and its own `main()`/`unittest.main()`, but never
      runs the hook. Two non-empty checks fail the gate if the wired-script list or the
    hook-driving set shrinks below its floor, so a detector that stops recognizing anything
    cannot pass.

    ```bash
    py -3 claude/scripts/tests/test_hook_heartbeat_isolation.py
    ```

107. **hook-dispatch test** — required when changing `claude/scripts/hook-dispatch.py`, or which hooks a dispatcher command runs in `claude/settings.shared.json` (also run items 2, 61-63, 67, 68 and 98 then). The in-process dispatcher runs a group of hooks in one process ([ADR-151](adr/151-in-process-hook-dispatcher.md), dev-env#851); stage 1 runs the ten PostToolUse Bash/PowerShell hooks through it, stage 2 the UserPromptSubmit and Stop hooks, and stage 3 the PreToolUse Bash and PowerShell hooks.

    Offline, `combine()` pins how handler results become the one output Claude Code reads:
    blocks (exit-2 texts, or an exit-0 JSON `decision: "block"`) joined on stderr with exit 2;
    `systemMessage`s joined into one JSON message; both together as
    `{"decision": "block", "reason", "systemMessage"}` with exit 0, so a merge's user messages aren't
    dropped; a handler's exit 1, one past its budget, and an exit-0 JSON key that can't be carried
    each become a warning, and a dropped handler's own output is not used; stderr is ASCII-sanitized
    and JSON ASCII-escaped. `handler_paths()` skips the dispatcher itself, the launcher and repeats,
    and gives a missing file the launcher's throttled warning. End to end, through the real launcher
    with fake handler scripts in a temp directory: the stdin payload reaches every handler, a block and
    a toast combine, an uncaught error is reported and fails open, each handler gets its own heartbeat
    and exactly one duration line (the exit-time record does not double it), and a handler past a 1 s
    budget is dropped with a warning while the rest still report and the process does not wait for it.

    Stage 2 (dev-env#1179) adds `--event`: `parse_argv` reads `UserPromptSubmit` and `Stop`, defaults
    to PostToolUse and reports any other name, an explicit `PostToolUse` included. On UserPromptSubmit
    two handlers' plain stdout, or two `additionalContext` outputs, become one `additionalContext` with
    nothing reported as not carried; a `systemMessage` rides beside it; exit 2 blocks with its text and
    the others' context is dropped. On Stop an exit-2 block and a JSON block keep both texts in the
    reason, a crash stays a warning, plain stdout stays unseen and `hookSpecificOutput` is reported as
    not carried, never sent beside a block. On every event exit 2 with empty stderr, and
    `decision: "block"` with an empty reason, still block. A joined `additionalContext` or
    `systemMessage` past the 10,000-character cap warns the user; with no event the PostToolUse output
    is unchanged. End to end, each handler sees a one-entry `sys.argv` (without that trim, a mutant
    shows 6 entries and fails), and the others still run after one rewrites a settings file mid-run,
    which fails only for a dispatcher that re-reads its handler list after start. A Stop block
    survives beside a crash, and a gate that blocks just past its own 1 s budget while a sibling is
    still awaited still blocks (with the old budget check on ended handlers, that case fails). `test_settings_hook_wiring.py` checks each dispatcher's
    `--event` matches the event it is wired to, and that UserPromptSubmit and Stop name theirs.

    Stage 3 (dev-env#1180) adds `--event PreToolUse` and per-handler fail direction. `FAIL_CLOSED`
    names exactly the ADR-083 auto-merge gate and the ADR-096 compose force guard. Offline, a
    fail-closed handler's crash (exit 1) or missed budget blocks, by exit 2 alone or as a JSON `deny`
    beside a toast, while the same faults on a fail-open handler only warn. Permission decisions merge
    most-restrictive first: an allow alone passes through unchanged; with an exit-2 block, a legacy
    `decision: "block"` or a `deny` it becomes that block; with an `ask` it becomes the ask; a toast
    rides beside an allow; an unknown decision is reported, not carried. End to end, known-bad fake
    handlers marked fail-closed by the wrapper (an import that fails, a 20 s sleep under a 1 s budget,
    and a file that does not exist) each exit 2 with a block naming the handler, and the same three
    unmarked exit 0. A crash of a PreToolUse dispatcher that names a fail-closed gate exits 2, and one
    that names none fails open. Known-bad: in a copy of the scripts tree whose `_hookout.py` raises on
    import, a dispatcher naming the auto-merge gate exits 2 with the block, and one naming only
    `disk-space-check` exits 1 as before. With the fail-closed branches disabled, two of these cases
    fail; with the import-failure block disabled, the last one does.
    `test_settings_hook_wiring.py` requires PreToolUse dispatchers to name `--event PreToolUse` and
    their timeout to clear the docker-start budget (170 s) plus a 20 s PreToolUse margin (10 s for
    other events), and
    `test_hook_safe_exit_guard.py` reads its fail-closed set from `hook-dispatch.FAIL_CLOSED`, pins it
    to the two gates, and checks every entry that runs one is a PreToolUse dispatcher.

    Not covered here: the real handlers' behavior, which their own items cover; the dispatcher only
    runs them. The structural gates (items 61-63 and 68), item 2 and the liveness check (item 67) read
    every handler path in a dispatcher command (`_hook_wiring.scripts_from_command` and
    `hook_names_from_command`, both over `_settings_sync.py_tokens`), so they keep checking each handler.

    ```bash
    py -3 claude/scripts/tests/test_hook_dispatch.py
    ```

108. **auto-resume test**: required when changing `claude/scripts/_auto_resume.py`, `session-start-auto-resume.py`, `auto-resume-launcher.py` or `register-auto-resume.ps1` ([ADR-152](adr/152-auto-resume-interrupted-desktop-sessions.md), dev-env#1182).

    Offline, it pins the decisions that keep auto-resume from doing harm.

    **Transcript classification (`classify()`).** These tail shapes read as `interrupted`:
    - a trailing `tool_use` with no result;
    - a `tool_result` followed only by `api-request`;
    - a prompt with no reply.

    The first two are the shapes a 2026-11-01 reboot left. None of these reads as interrupted:
    - an `end_turn` reply, or any message followed by `stop_hook_summary`;
    - a `/compact` tail (`compact_boundary`, the summary, and the `<command-name>` /
      `<local-command-stdout>` entries), or another local slash command;
    - a turn paused on AskUserQuestion or ExitPlanMode;
    - a stop the user pressed;
    - an API-error reply.

    Sidechain and `isMeta` entries are ignored. `read_tail()` grows its window when the last line
    alone is larger than 512 KB.

    **After a restart (dev-env#1185).** These were added from the 2026-11-01 reboots:
    - A finished turn whose background Bash or Agent never reported back is
      `waiting_on_background`. So is a Monitor still inside its `timeout_ms` at the restart.
    - A completion notification clears the task, whether it arrived as a user entry or mid-turn
      as a `queued_command` attachment. So does a stop notice the session already dealt with, and
      so does a Monitor past its timeout.
    - The CLI's synthetic "No response requested." placeholder is ignored.
    - A trailing stop notice and its reply turn are set aside, which reveals the interruption.
      A prompt, a wake or a tool call after the notice means the session moved on.
    - Only CLI-written notices count. A tool result or a completed notice that quotes the stop
      sentence is not one; a grouped "N background agents" notice is.
    - Completion is matched by the launch's task ID (`agentId:` / `with ID:`) as well as its
      `tool_use` id.
    - A Monitor's deadline uses the 300 s default and the 30 min ceiling.
    - Several notice-only turns, and an `isMeta` line inside one, are still set aside. A
      `queued_command` prompt typed mid-turn is not.
    - Three wakes with no human prompt in between stop further wakes across instances.
    - `read_since()` reads a half-written line whole once it's finished, and reports one still
      being written.
    - In the settle step: a finished CLI notice turn still wakes; one still running gets one more
      wait and then no wake; a tool call or a typed prompt during it cancels.

    **Opt-in rules.** `pinned`, a case-insensitive `cwd:` glob and `session:` all opt a session in.
    An exclude rule, an archived session and a disabled config always win. A session with no
    desktop metadata, or whose archived state is unknown, is never opted in. A config that can't be
    parsed, has an unknown rule (such as `"pinned,cwd:..."`) or has an out-of-range number is
    disabled, with the reason given. The attempt cap is one file per session. It counts only wakes
    inside `maxAgeHours` and since the current app instance started, so a new instance starts a
    fresh count.

    **The hook's `decide()`:**
    - a recent, opted-in interruption wakes;
    - a message newer than the hook's own start (the prompt that launched the CLI) is not treated as
      interrupted;
    - a new message, `api-request` or `attachment` during the settle wait cancels the wake, but an
      app bookkeeping line does not;
    - these all skip: a `startup` source, an interruption past `maxAgeHours`, no matching rule, no
      metadata, a disabled config and an invalid config;
    - the CLI's own stop-notice turn during the settle doesn't cancel the wake, and a lost
      background task gets a "rerun it" message, but a user prompt during that turn still cancels;
    - a wake from an earlier app instance doesn't count against the cap;
    - a background wait 12.6 h old is still resumed under `maxWaitAgeHours` (48), a mid-turn
      interruption that old is not (`maxAgeHours` 12), and a wait past 48 h is not
      (dev-env#1189).

    **The launcher:**
    - the app start comes only from `WindowsApps\Claude_*\app\Claude.exe` with no `--type=`;
    - any `claude.exe --resume` counts as running, including a native CLI install;
    - `candidates()` opens only an opted-in `local_` session that was interrupted before this app
      start and has no running CLI;
    - `plan_opens()` re-opens a session on later runs until `MAX_OPENS`, and the instance is done
      when none remain.

    Not covered here: the PowerShell process query, `os.startfile` on the deep link, the model wake,
    and `register-auto-resume.ps1`.

    For `register-auto-resume.ps1`:
    1. Parse-check it (the win11-init-tools parse snippet works on one file).
    2. Run it. `Get-ScheduledTask ClaudeAutoResumeLauncher` should show exactly two triggers: a
       daily trigger repeating every 3 minutes for 24 hours, and a sign-in trigger delayed 1 minute.
    3. Check that `~/.claude/auto-resume.json` exists and is BOM-free.
    4. Run `-Include pinned,'cwd:C:\x*'` against a missing config. It should write two rules, and an
       unknown rule should throw.
    5. Run `-Unregister`. It should write `Documents\LOGS\ClaudeAutoResumeLauncherBackup.xml`,
       remove the task, and set `"enabled": false`.

    To verify the rest live:
    1. Kill the app while an opted-in session is mid-turn, then start it again.
    2. Within a few minutes, `Documents\LOGS\claude-auto-resume_<date>.jsonl` should show the
       launcher's `scan`, `open` and `started` lines and the hook's `wake` line.
    3. The session should continue on its own.

    ```bash
    py -3 claude/scripts/tests/test_auto_resume.py
    ```

109. **hook static-scan test** — required when adding or changing any `claude/scripts/*.py` that uses
    subprocess or spawns Python, any hook command in `claude/settings.shared.json`, or
    `claude/scripts/tests/test_hook_static_scans.py` itself (dev-env#1194, [ADR-007](adr/007-hook-command-invocation.md)).

    The three ADR-007 static source scans, which need no console and so run in CI:
    - every hook command runs `pyw -3` through `hook-launch.py` (ADR-148), alone or with the
      dispatcher and its handlers (ADR-151), and every script it names exists and parses;
    - every `claude/scripts/*.py` that uses subprocess imports `_winsubp` (only `_winsubp.py` is
      exempt);
    - no `claude/scripts/*.py` spawns Python through `py` / `py.exe` as argv[0] of a
      `subprocess.<spawn>([...])` call.

    They used to live in `test_pyw_stdio.py` (item 2). `run-hook-tests.py` skips that whole file
    because its `pythonw.exe` probes need a console, so CI never ran the scans. `_auto_resume.py`
    then merged without `import _winsubp` and stayed red on `main` until a local run caught it
    (dev-env#1191).

    **Calibration (ADR-144).** Each scan is a function over a directory. Fixture tests run the same
    function on a temporary directory:
    - the `_winsubp` scan must report a `subprocess.run` module and a `from subprocess import run`
      module, both without the import, and must pass a module that has it. A comment mentioning
      `_winsubp` does not count as the import. A `_winsubp.py` in the fixture is exempt, and a
      module with no subprocess use is not counted.
    - the `py` scan must report `['py', ...]` and `('PY.EXE', ...)` spawns, and a file that does
      not parse (it would otherwise go unchecked), and must pass a `sys.executable` spawn.

    Each real-directory scan also fails if it examined no files, so an empty glob cannot pass.

    Out of scope: string commands such as `shell=True` with `"py -3 ..."`.

    ```bash
    py -3 claude/scripts/tests/test_hook_static_scans.py
    ```

110. **dev-env-doctor test** — required when changing `claude/scripts/dev-env-doctor.py`,
     `setup.sh`'s link arrays (the doctor's `LINKED_ITEMS` / `HOME_LINKS` are pinned against
     them), `claude/scripts/tests/_hook_wiring.py` (the doctor imports it), or the command form
     of the hooks in `claude/settings.shared.json`. Exercises the doctor's pure decision helpers
     (`*_result` / `*_results`, `hook_files`, `parse_ls_remote`, `guarded`) against fixtures
     only — temp files, fake path resolvers, injected `which`/`is_file`/`exists` callables — so
     nothing reads this machine's real `~/.claude`, git config, clones or network. One case
     builds a real dangling junction (a symlink off Windows) in a temp directory, because a
     dangling link passing is a property of the real `realpath()`. The untrusted-junction case
     (WinError 448, [dev-env#1514](https://github.com/brownm09/dev-env/issues/1514)) uses fake
     `resolve`/`stat` callables: a real one needs a junction made without administrator rights,
     read from a process that enforces redirection trust, and turning that mitigation on can't
     be undone for the test process. `collect()`, `_run()` and
     `_kill_tree()`, the thin I/O layer around the helpers, are deliberately untested, per the
     repo's no-subprocess-mock convention; the whole script was run live on this machine, online
     and offline, and in a sandboxed `HOME` for
     [dev-env#1114](https://github.com/brownm09/dev-env/issues/1114). (Numbered 110 because items
     100–109 went to tests that merged to `main` while this one's PR was open.)

     34 cases, passing on Python 3.12 and 3.10. `LINKED_ITEMS` and `HOME_LINKS` equal
     `setup.sh`'s four parsed link arrays, after asserting each parse extracted something — an
     empty parse compared against nothing would pass. A hook command's files are read with
     `_settings_sync.py_tokens`, the extraction the sync's own `hooks_guard` uses
     ([ADR-148](adr/148-missing-hook-script-fails-open-via-launcher.md)), and the launcher is
     recognized by its name, `_hook_wiring.LAUNCHER_NAME`, as the structural gates recognize it.
     So the doctor, the sync and the gates agree on what a hook needs: the launcher form, the
     [ADR-151](adr/151-in-process-hook-dispatcher.md) dispatcher form (the dispatcher and every
     handler it runs), the direct form, trailing arguments and a quoted path with a space all
     resolve. A missing launcher FAILs as blocking every prompt. A missing script, dispatcher or
     handler behind the launcher FAILs as a hook that isn't running, counted once per command
     however many of its files are missing. A missing script run directly FAILs as blocking, and
     all present is a PASS. Zero commands, no readable script path, or an
     unreadable settings file FAIL rather than pass vacuously
     ([ADR-144](adr/144-gate-calibration-pass-3-dimension.md)). Scripts under a different home get
     the [dev-env#1113](https://github.com/brownm09/dev-env/issues/1113) relocation hint, scripts
     under this home don't, and an interpreter missing from `PATH` FAILs. The link check reports
     missing, real-not-a-link, points-elsewhere and dangling links in one FAIL; the checkout
     check FAILs a checkout that's gone and passes one reached through a junction. Compile
     severity: clean or BOM'd PASS, invalid escape WARN (`SyntaxWarning` from 3.12,
     `DeprecationWarning` before), syntax error or NUL byte FAIL, no files FAIL. gh sign-in is
     decided by `gh auth token`: a failed `gh auth status` is a WARN, never "not signed in", and
     `--offline` or a timeout an INFO. `parse_ls_remote` accepts only a 40-hex line for the exact
     ref. Also covered: tool presence, the git 2.38 minimum (2.37 WARNs with the upgrade
     command, and the minor version compares as a number, so 2.100 passes;
     [dev-env#1375](https://github.com/brownm09/dev-env/issues/1375)), Windows sudo's mode from
     `sudo config`'s text (disabled, with sudo's own hyperlink escapes, WARNs with the Settings
     path; Inline PASSes; Force New Window and Disable Input WARN; absent or unrecognized output is
     INFO; [dev-env#1377](https://github.com/brownm09/dev-env/issues/1377)), the gh credential helper, git identity, a global
     `core.hooksPath` that's unset or missing (FAIL) or different (WARN), per-clone overrides
     (a WARN that names the command removing the override, dev-env#1261),
     the journal / `origin/draft/<today>` matrix (an unreadable branch included, and advice that
     fetches and merges `origin/draft/<today>` by name and never pulls, per the
     [ADR-056](adr/056-per-session-sharding-journal-companion-files.md) addendum of 2026-10-31),
     the board config (a missing one WARNs with the command that seeds it from the tracked
     `claude/hook-config.shared.json`, [dev-env#669](https://github.com/brownm09/dev-env/issues/669)),
     the routine-host flag (only JSON `true` counts; UTF-16 WARNs), a crashing check becoming a
     FAIL line, and the exit code.

     ```bash
     py -3 claude/scripts/tests/test_dev_env_doctor.py
     ```

111. **reconcile-late-stubs test** — required when changing `claude/scripts/reconcile-late-stubs.py`
     or `claude/scripts/_journal_late.py`. A moved stub must take the target branch's date or
     `/journal-compose` skips it (dev-env#1203).
     Runs the script's real `main()` against a throwaway bare origin and clone, so every assertion
     is about the tree actually pushed. Only `gh` is faked, by wrapping `subprocess.run`. The
     fixture sets its own `core.hooksPath`, so the machine's global pre-push hook stays out of it.
     To stay well inside the runner's 300-second cap on a busy machine (dev-env#1325), most tests
     copy a shared snapshot of the repositories, and tests run side by side, each in its own process.
     Pass a test's name to run just that one.
     A moved stub and manifest take the target branch's date, checked with the same glob
     `/journal-compose` uses, and the manifest's `stub` field names the new path in whichever form
     it had: a bare filename or a `sessions/<project>/` path, since both occur in real shards. A
     day merged from `compose/<D>` is found, and when both heads merged, the latest merge decides
     what is late. A failed `gh` lookup raises rather than reading as "no PR". A different
     session's file at the new name steps `HHMMSS` forward and keeps the stub and manifest paired.
     A late stub brings its manifest along, and a late manifest alone is skipped as bookkeeping for
     a session already composed. Late reports and tile shards are copied unrenamed. Today's branch
     as the source stops the run and is kept, since moving onto itself and deleting it would lose
     the stubs. A stub renamed in a late commit still moves. A legacy per-day manifest is split into
     a shard for each moved stub, keeping the last topic, the costliest tokens and every PR number.
     An unreadable one, or a manifest with no `stub` field, stops the run before the remote is
     touched, and the error names the file. A report dated for an uncomposed day does not count that
     day as composed. A second run after the target composed moves nothing, because the first run's
     `reconciled/<branch>` tag excludes those commits: this holds after a failed delete and after a
     move by hand marked with that tag, and a stub pushed after the tag still moves (dev-env#1262).
     A suffixed branch uses its date's merged PR, and is kept if it holds commits from before that
     merge. Commits a branch got from `main` are not late, and a late parent under an older-dated
     child is found. A late file of an unknown kind stops the run. A commit pushed during the run
     survives the delete, the files and tag land in one atomic push, and a rewritten branch stops
     the run rather than moving its tag. Deliberately not covered: a stub committed before
     the merge but pushed after it. `--after` filters on committer date, so such a stub is not treated
     as late. A stub edited after its day composed is moved and composed again, which ADR-119
     Amendment 2 accepts as cheaper than losing the edit.

     ```bash
     py -3 claude/scripts/tests/test_reconcile_late_stubs.py
     ```

112. **token attribution and pricing test** — required when changing `claude/scripts/_token_pricing.py`,
     `claude/scripts/backfill-tokens.py`, or `token-report.py`'s `--attribution` mode or session tables.
     Also run item 65 when changing `_token_pricing.py`, since `token-tracker.py` prices through it
     (dev-env#1214, #1122, ADR-154). Expected dollars are worked out by hand in the fixtures: hourly and
     5-minute cache writes price separately, the Haiku 5.5 long-prompt tier applies per call, a message id
     counts once across all files with its last record that has tokens, and a call outside the window is
     excluded. A re-cache needs a lost cache prefix and a write of at least `REWRITE_MIN_TOKENS`, at any
     idle gap, and a write at a compaction has its own row. A tool-result row charges its write once and a
     read per later call, stopping at a `compact_boundary` record and at the window's edge. Only an exact
     price-table key with an optional date or bracket suffix gets a price, so a successor model is listed
     as unpriced, as are fast-mode and US-only calls. Every price row keeps the published ratios to its
     input price. Malformed records are counted, not fatal, and a project with no transcripts says so.
     Sentinel text in prompts, tool inputs, tool results and the model field is checked absent from the
     markdown and JSON output. The command line runs through `main()` with a fixture root, covering the
     inclusive `--until`, `--project`, and the flag combinations it rejects. Session tables mark unpriced
     rows, and `backfill-tokens.py`'s `process_transcript` records `model_unpriced` and takes
     `last_turn_ts` as the newest assistant timestamp, so a record `/compact` re-appended with its
     original timestamp does not move it back (dev-env#1566). The empty-extraction
     check asserts tables rendered before it checks their `#` columns. Deliberately not covered: whether
     the bands, `CHARS_PER_TOKEN` and `PREFIX_LOST_RATIO` are the right values. They only sort spend into
     rows, and no check acts on them. `_count_turns_from_jsonl` and `read_subagents` count a repeated
     message id once through `_token_pricing.ResponseTotals`, each checked with three records of growing
     output (dev-env#1223). Item 65 holds that class and `read_transcript` to the same rule.

     ```bash
     py -3 claude/scripts/tests/test_token_attribution.py
     ```

113. **window-flash-monitor test** — required when changing `claude/scripts/window-flash-monitor.py` or
     `register-window-flash-monitor.ps1` (dev-env#1225, ADR-155). The default run is pure, over fixtures
     modelled on what the real monitor logged: focus-loss timing and its bound, the source lookup order (a
     window's own owner, then a pseudo console's owner on a name match and only once, then the program named
     in the title), a process still nameable after it exits, a reused parent pid including at startup,
     what counts as a flash, origin needing evidence, the title rule, retention and the size cap, write
     failures, a flash across midnight, and the report's counts, numbered rows, gaps and errors. A timing
     check keeps `find_flashes` from going quadratic. It also pins that an empty log claims nothing and a
     missing log is an error, so neither reads as zero flashes.

     `--live` runs the real monitor against real windows and briefly takes focus, so it is local only,
     like item 2. The probes are uniquely named copies of `PING.EXE`, so another session's flash can't be
     mistaken for one. The `CREATE_NEW_CONSOLE` copy must be reported with this test in its chain, proving
     the recorder isn't blind. The `CREATE_NO_WINDOW` copy must add no flash, proving it doesn't over-count.
     A titled window started through WMI, outside Claude's process tree, must stay out of the log, with the
     monitor confirmed alive at that moment so the check can't pass vacuously. Deliberately not covered:
     `register-window-flash-monitor.ps1` has no automated test, because it changes real scheduled tasks. To
     check it by hand, register it twice, confirm one task and one `pythonw.exe` monitor, kill the monitor
     and confirm it returns within 5 minutes, then `-Unregister` and confirm both are gone. CI can't run
     `--live`, so a regression in the Windows calls shows up only when it is run locally.

     ```bash
     py -3 claude/scripts/tests/test_window_flash_monitor.py
     py -3 claude/scripts/tests/test_window_flash_monitor.py --live
     ```

114. **claude-wrappers test** — required when changing `bin/claude` or `bin/claude.cmd` (dev-env#1142). Runs
     the real wrappers with `LOCALAPPDATA` pointed at temp directories, so no real `claude.exe` runs and no
     tokens are spent. It checks which binary each wrapper starts for each layout: the current and older
     install locations, flat and hash directories, 2.1.170 over 2.1.99 whatever the hash names, the current
     location over a higher version in the older one, skipping a version directory with no binary yet, and
     ignoring directories that aren't versions. With nothing installed, each must print the error on stderr,
     nothing on stdout, and exit 1. It also checks that arguments (including a `!`), the exit code and, for
     bash, stdin arrive intact, and that the binary sees the same environment variable names as when started
     directly, because the environment is what authentication reads. Line endings are pinned too: CRLF for
     `claude.cmd` and LF for `bin/claude`. They are counted with `tr`, because Git Bash's `grep` strips CRs
     before matching and a `grep` check passes on any file. CRLF for a batch file with labels is a precaution
     against a widely reported `cmd.exe` problem, not a documented requirement: an LF copy of this wrapper ran
     correctly here on Windows 11.

     The bash fixtures are shell scripts named `claude.exe`. A batch file can only start a real executable,
     so the `cmd.exe` fixtures are copies of `cmd.exe`, and a probe batch file makes the copy report its own
     path through `%CMDCMDLINE%`. Where there is no `cmd.exe`, that half is counted as skipped. Checked against
     known-bad copies: with the wrappers as they were before this fix, 29 of the 36 checks fail; with a lexical
     sort, the 6 that compare 2.1.170 with 2.1.99 fail; with the wrong line endings in either wrapper, that
     wrapper's line-ending check fails. Deliberately not covered: the real binary. To check it, run `bash
     bin/claude --version` from Git Bash and `bin\claude.cmd --version` from `cmd.exe`, and each should print
     the installed version.

     ```bash
     bash claude/scripts/tests/test-claude-wrappers.sh
     ```

115. **claude-md-size test** — required when changing `claude/CLAUDE.md`, the repo-root `CLAUDE.md`, or the
     `## Instruction Detail` and `## Project Instruction Detail` headings in `docs/REFERENCE.md` (dev-env#1216,
     dev-env#1297, ADR-159).

     **Project file (dev-env#1297).** The repo-root `CLAUDE.md` loads in every dev-env session, so it gets the
     same checks as a second row of `CAPPED_FILES`, the table every check loops over: a 38,500-byte ceiling,
     about 5% over its 36,860 bytes after the trim; the pre-trim sizes 52,943 (when #1297 was filed) and
     56,572 (when it landed) rejected; a read that isn't implausibly small; every local link resolving from
     the repo root (more than 20 required); and a link of the exact form `(docs/REFERENCE.md#<anchor>)` to
     every `Project detail:` heading. Each file's link form is pinned the same way. A separate check keeps
     the two heading prefixes from overlapping, so neither file's check claims the other's sections.

     **Global file.** The file loads in every session in every project, so the test fails
     above a byte ceiling set about 5% over its size after the trim, with line endings normalized so a CRLF checkout
     measures the same. It pins that the ceiling rejects the pre-trim sizes, 166,696 and 181,551 bytes, and that the
     read isn't implausibly small. Rules now lean on links for their detail, so it also resolves every local link,
     including same-file anchors and anchors into `docs/REFERENCE.md`, using GitHub's heading-to-anchor form with its
     `-1` suffix for repeats, and checks a target's case, which `os.path.exists` ignores on Windows. Every
     `Detail:` heading must have a link pointing to it. It requires more than 50 links, more than 20 detail links and
     more than 20 detail headings, so a broken extraction can't pass on nothing. Fixtures show a missing file, a wrong
     case, a titled link and a missing anchor being caught, and that fenced and inline code isn't read as a link or
     heading. The literal target `url` is skipped, for the tile table's template row `[#N](url)`. Deliberately not
     covered: whether a shortened rule kept its meaning, which is a review question.

     ```bash
     py -3 claude/scripts/tests/test_claude_md_size.py
     ```

116. **deferred-followup-sweep test** — required when changing `claude/scripts/deferred-followup-sweep.py`
     ([ADR-153](adr/153-acceptance-criteria-filing-and-verification.md), dev-env#1292). Fixtures cut down from
     the two references pin the outcome: switchyard PR 13 reports #12, and lifting-logbook PR 115 reports
     nothing and counts #106 as not judged. They are fixtures because a live run of PR 13 changes if #12 is
     reopened. Also pinned: only a deferring Evidence cell of a `not verifiable` row counts, in the newest block
     for each issue; the block's own issue is skipped; a prose line gives only references after its deferral
     word, never the PR's own closing issue; the negated forms GitHub still acts on report, and a body that also
     closes the issue doesn't; two names for one issue count once; a closure before the merge reports nothing;
     a missing issue or repo is unresolved while any other read failure exits 1 and keeps the other repos'
     results; reaching the PR limit is a failure; a bad `--closed-since` is refused; and zero deferrals warns.
     `gh` is stubbed. Deliberately not covered: the sweep's hit rate, which is in ADR-153 because it needs
     labelled data.

     ```bash
     py -3 claude/scripts/tests/test_deferred_followup_sweep.py
     ```

117. **duplicate-issue retrieval scorer test** — required when changing anything under
     `experiments/2026-11-issue-dup-retrieval/`
     ([ADR-157](adr/157-duplicate-issue-retrieval-experiment.md), dev-env#1260). Pins the
     instrument behind the experiment's verdict: known-good rankers score 1.0 and known-bad ones
     0.0 through `score.py`'s real path, a partial keyword file is rejected, and `score.py`
     reproduces the committed `scored.json`. The outcome map must reach all three verdicts and hold
     at each exact threshold. Draft text comes from one helper, which raises on an empty draft. The
     evaluation set must be non-empty.

     This pins the frozen outcome map's reading, not the audit's verdict, which `results.md` records
     after the threat sweep.

     Privacy: the committed data files may hold only numbers and short structure, and the title
     scanner must catch a known-bad fixture. **Scope gap:** the scan of committed files against real
     private titles runs only when `DUP_EVAL_ISSUE_CACHE` names a local issue cache, because CI can't
     read the private repos, and it skips visibly otherwise. It checks full verbatim titles only. It's
     run by hand before committing results, and the result is in
     `results.md`.

     ```bash
     py -3 claude/scripts/tests/test_issue_dup_eval.py
118. **closing-negation test** — required when changing `claude/scripts/_closing_negation.py`
     ([ADR-153](adr/153-acceptance-criteria-filing-and-verification.md), dev-env#1300). The lines that closed
     an issue by accident in switchyard PR 21 and lifting-logbook PR 510 must name #12 and #468. Emphasis and a
     colon still match, and ordinary wording doesn't, nor do the forms GitHub doesn't link (a code span, and
     emphasis closing after a keyword's colon), nor an issue the body also really closes. The
     fixtures hold only the lines #1300 quotes, because both repos are private. Item 38's shell test covers the
     warning at merge. The hit rate over merged PRs is in ADR-153, because it needs labelled data. Its two
     callers are items 38 and 116, so run those too.

     ```bash
     py -3 claude/scripts/tests/test_closing_negation.py
     ```
