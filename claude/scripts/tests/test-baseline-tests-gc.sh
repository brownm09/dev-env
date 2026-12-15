#!/bin/bash
# Behavioral test for baseline-tests.sh's branch-existence-based gc (dev-env#778).
#
# A follow-up from dev-env#768/PR#777, which deliberately excluded
# baseline_<repo>_<branch>.json from its own age-based sentinel sweep --
# see sweep-scratch-debris.py's module docstring. This snapshot family is
# scoped to a BRANCH's lifetime, not a session/day, so cleanup must be
# keyed on branch existence (local ref or origin), never age.
#
# Sources the real script (guarded by the BASH_SOURCE check at its own
# tail -- sourcing only defines functions, nothing executes) to call
# branch_exists_locally / branch_exists_remotely / branch_is_gone /
# read_baseline_meta / cmd_gc directly against real throwaway git fixtures
# (a bare "origin" + a working clone, mirroring test-merge-stale-pr.sh's
# pattern) -- no mocking, no real network beyond the local filesystem
# transport git uses for a file-path remote. Also drives cmd_gc and
# cmd_snapshot as real subprocesses for the subcommand-dispatch and
# auto-gc-on-snapshot paths.
#
# core.hooksPath is set GLOBALLY on this machine (dev-env's own git hooks) --
# every fixture repo below explicitly overrides it back to an empty
# directory so a throwaway `git commit`/`git push` in a temp fixture never
# invokes a real dev-env hook (e.g. the pre-push lockfile-drift guard).
#
# The origin + clone pair is built once and copied for each test, and tests run four at a
# time: building it seven times was about half of this file's time (dev-env#1685).
#
# Usage:
#   bash claude/scripts/tests/test-baseline-tests-gc.sh
#
# Exit 0 = all pass.
set -u

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
SCRIPT="$REPO_ROOT/claude/scripts/baseline-tests.sh"
# shellcheck source=_cases.sh
source "$REPO_ROOT/claude/scripts/tests/_cases.sh"

TMPROOT=$(mktemp -d)
trap 'rm -rf "$TMPROOT"' EXIT INT TERM

NOHOOKS_DIR="$TMPROOT/no-hooks"
mkdir -p "$NOHOOKS_DIR"

# Point SCRATCH_DIR somewhere inert before sourcing so the script's own
# `: "${SCRATCH_DIR:=...}"` default-assignment never resolves to the real
# machine scratch dir, even transiently. Each test below reassigns it to a
# fixture-specific path before calling any function that touches disk.
export SCRATCH_DIR="$TMPROOT/_unused_default_scratch"
# shellcheck source=/dev/null
source "$SCRIPT"

PASS=0
FAIL=0

pass() { PASS=$((PASS + 1)); echo "PASS: $1"; }
fail() {
  FAIL=$((FAIL + 1))
  echo "FAIL: $1"
  shift
  for line in "$@"; do echo "      $line"; done
}

assert_kept() {
  local desc="$1" path="$2"
  if [ -f "$path" ]; then pass "$desc"; else fail "$desc" "expected $path to survive gc, but it was deleted"; fi
}

assert_removed() {
  local desc="$1" path="$2"
  if [ ! -f "$path" ]; then pass "$desc"; else fail "$desc" "expected $path to be removed by gc, but it still exists"; fi
}

# --- fixture builders --------------------------------------------------

# init_repo <path> [--bare]
init_repo() {
  local path="$1" bare="${2:-}"
  if [ "$bare" = "--bare" ]; then
    git init --quiet --template= --bare --initial-branch=main "$path"
  else
    git init --quiet --template= --initial-branch=main "$path"
    git -C "$path" config user.email "test@example.com"
    git -C "$path" config user.name "Test"
    git -C "$path" config commit.gpgsign false
  fi
  git -C "$path" config core.hooksPath "$NOHOOKS_DIR"
}

# The pair make_fixture copies: origin.git (bare) and myrepo (a working clone with one
# commit on main, pushed to origin). The remote URL is relative, which git resolves from
# the clone's top level, so a copied clone talks to the origin copied beside it.
TEMPLATE="$TMPROOT/template"
build_template() {
  local work="$TEMPLATE/myrepo"
  mkdir "$TEMPLATE"
  init_repo "$TEMPLATE/origin.git" --bare
  init_repo "$work"
  echo "x" > "$work/README.md"
  git -C "$work" add README.md \
    && git -C "$work" commit --quiet -m initial \
    && git -C "$work" remote add origin ../origin.git \
    && git -C "$work" push --quiet -u origin main
}

# make_fixture <root> -- creates <root>/origin.git and <root>/myrepo. Prints the
# working clone's path. Callers exit if it fails: without the clone, gc never runs, and
# a test that expects a baseline to be kept would pass having checked nothing.
make_fixture() {
  cp -r "$TEMPLATE/origin.git" "$TEMPLATE/myrepo" "$1/" && echo "$1/myrepo"
}

# write_baseline <scratch_dir> <repo> <branch> <filename>
write_baseline() {
  local scratch="$1" repo="$2" branch="$3" fname="$4"
  cat > "$scratch/$fname" <<JSON
{"repo": "$repo", "branch": "$branch", "captured_at": "2026-01-01T00:00:00.000Z", "summary": {"passed": 0, "failed": 0, "skipped": 0, "total": 0}, "failures": []}
JSON
}

# --- shared "main" fixture: one gc pass, several dispositions ----------
#
# Building one fixture and calling cmd_gc ONCE against six baseline files
# with different expected dispositions also proves gc handles a mixed batch
# correctly in a single pass, not just one file in isolation.

MAIN_WORK=""
MAIN_SCRATCH=""

setup_main_fixture() {
  local root="$TMPROOT/main"
  mkdir -p "$root"
  MAIN_WORK=$(make_fixture "$root") || exit 1
  MAIN_SCRATCH="$root/scratch"
  mkdir -p "$MAIN_SCRATCH"

  # a) branch exists locally -> kept
  git -C "$MAIN_WORK" branch feature-local >/dev/null
  write_baseline "$MAIN_SCRATCH" "myrepo" "feature-local" "baseline_myrepo_feature-local.json"

  # b) branch exists only on origin (pushed, then local ref deleted) -> kept
  git -C "$MAIN_WORK" branch feature-remote-only >/dev/null
  git -C "$MAIN_WORK" push --quiet origin feature-remote-only
  git -C "$MAIN_WORK" branch -D feature-remote-only >/dev/null
  write_baseline "$MAIN_SCRATCH" "myrepo" "feature-remote-only" "baseline_myrepo_feature-remote-only.json"

  # c) branch never existed anywhere -> removed
  write_baseline "$MAIN_SCRATCH" "myrepo" "feature-long-gone" "baseline_myrepo_feature-long-gone.json"

  # d) a different repo's file sitting in the same scratch dir -> the glob
  #    never matches it, so it is never even scanned, regardless of its
  #    own branch's existence.
  write_baseline "$MAIN_SCRATCH" "otherrepo" "feature-long-gone" "baseline_otherrepo_feature-long-gone.json"

  # e) malformed JSON -> kept (never guess)
  echo "{not valid json" > "$MAIN_SCRATCH/baseline_myrepo_brokenfile.json"

  # f) well-formed JSON missing the branch field -> kept (never guess)
  echo '{"repo": "myrepo", "captured_at": "2026-01-01T00:00:00.000Z", "failures": []}' \
    > "$MAIN_SCRATCH/baseline_myrepo_nobranch.json"

  # g) filename matches the current repo's glob (baseline_myrepo_*.json),
  #    but the envelope's OWN repo field disagrees (hand-edited/corrupted)
  #    -> kept. The glob alone would include this file; only the internal
  #    repo re-check (not exercised by (d) above, since that file's NAME
  #    already excludes it from the glob) keeps it from being deleted on
  #    filename trust alone.
  write_baseline "$MAIN_SCRATCH" "not-actually-myrepo" "feature-long-gone" "baseline_myrepo_impersonating.json"

  (
    cd "$MAIN_WORK" || exit 1
    SCRATCH_DIR="$MAIN_SCRATCH"
    cmd_gc
  ) > "$root/gc.log" 2>&1
}

test_kept_branch_exists_locally() {
  assert_kept "gc keeps a baseline whose branch exists locally" \
    "$MAIN_SCRATCH/baseline_myrepo_feature-local.json"
}

test_kept_branch_exists_on_origin_only() {
  assert_kept "gc keeps a baseline whose branch exists only on origin (deleted locally)" \
    "$MAIN_SCRATCH/baseline_myrepo_feature-remote-only.json"
}

test_removed_branch_gone_everywhere() {
  assert_removed "gc removes a baseline whose branch is gone locally and on origin" \
    "$MAIN_SCRATCH/baseline_myrepo_feature-long-gone.json"
}

test_kept_other_repo_file_never_scanned() {
  assert_kept "gc never scans a different repo's baseline file, regardless of its branch" \
    "$MAIN_SCRATCH/baseline_otherrepo_feature-long-gone.json"
}

test_kept_malformed_json() {
  assert_kept "gc keeps a malformed/unparseable baseline file" \
    "$MAIN_SCRATCH/baseline_myrepo_brokenfile.json"
}

test_kept_missing_branch_field() {
  assert_kept "gc keeps a well-formed baseline file that is missing the branch field" \
    "$MAIN_SCRATCH/baseline_myrepo_nobranch.json"
}

test_kept_filename_repo_matches_but_content_disagrees() {
  assert_kept "gc keeps a file whose filename matches the current repo's glob but whose envelope content names a different repo" \
    "$MAIN_SCRATCH/baseline_myrepo_impersonating.json"
}

# --- direct helper-function tests (reuse the main fixture) -------------

test_branch_exists_locally_true() {
  (cd "$MAIN_WORK" && branch_exists_locally feature-local)
  if [ $? -eq 0 ]; then
    pass "branch_exists_locally: true for an existing local branch"
  else
    fail "branch_exists_locally: true for an existing local branch" "expected exit 0"
  fi
}

test_branch_exists_locally_false() {
  (cd "$MAIN_WORK" && branch_exists_locally definitely-nope-branch)
  if [ $? -ne 0 ]; then
    pass "branch_exists_locally: false for a nonexistent local branch"
  else
    fail "branch_exists_locally: false for a nonexistent local branch" "expected non-zero exit"
  fi
}

test_branch_exists_remotely_confirmed_absent() {
  local rc
  (cd "$MAIN_WORK" && branch_exists_remotely definitely-nope-branch)
  rc=$?
  if [ "$rc" -eq 1 ]; then
    pass "branch_exists_remotely: returns 1 (confirmed absent) for a branch not on origin"
  else
    fail "branch_exists_remotely: returns 1 (confirmed absent) for a branch not on origin" "expected exit 1, got $rc"
  fi
}

test_branch_exists_remotely_confirmed_present() {
  local rc
  (cd "$MAIN_WORK" && branch_exists_remotely feature-remote-only)
  rc=$?
  if [ "$rc" -eq 0 ]; then
    pass "branch_exists_remotely: returns 0 (confirmed present) for a branch pushed to origin"
  else
    fail "branch_exists_remotely: returns 0 (confirmed present) for a branch pushed to origin" "expected exit 0, got $rc"
  fi
}

# dev-env#778 /review regression: git ls-remote's own pattern matching treats
# a bare branch name as a "*/<name>" suffix match, so a sibling branch that
# merely ENDS with the queried name (not equals it) could be mistaken for a
# match unless the result is re-filtered for an exact ref match.
test_branch_exists_remotely_suffix_sibling_not_false_positive() {
  local root work rc
  root="$TMPROOT/remote-suffix"
  mkdir -p "$root"
  work=$(make_fixture "$root") || exit 1
  git -C "$work" checkout --quiet -b topic/foo
  git -C "$work" push --quiet origin topic/foo

  (cd "$work" && branch_exists_remotely foo)
  rc=$?
  if [ "$rc" -eq 1 ]; then
    pass "branch_exists_remotely: a sibling branch sharing only a path suffix (topic/foo vs foo) is not a false positive"
  else
    fail "branch_exists_remotely: a sibling branch sharing only a path suffix (topic/foo vs foo) is not a false positive" \
      "expected exit 1 (confirmed absent), got $rc"
  fi
}

# The mirror-image case: guards against a naive substring-based fix (as
# opposed to git's own suffix-match behavior) introducing a NEW false
# positive in the other direction.
test_branch_exists_remotely_prefix_sibling_not_false_positive() {
  local root work rc
  root="$TMPROOT/remote-prefix"
  mkdir -p "$root"
  work=$(make_fixture "$root") || exit 1
  git -C "$work" checkout --quiet -b foo-bar
  git -C "$work" push --quiet origin foo-bar

  (cd "$work" && branch_exists_remotely foo)
  rc=$?
  if [ "$rc" -eq 1 ]; then
    pass "branch_exists_remotely: a sibling branch sharing only a string prefix (foo-bar vs foo) is not a false positive"
  else
    fail "branch_exists_remotely: a sibling branch sharing only a string prefix (foo-bar vs foo) is not a false positive" \
      "expected exit 1 (confirmed absent), got $rc"
  fi
}

test_read_baseline_meta_batch_ok_and_skip_together() {
  local root scratch ok_file skip_file ok_file_norm skip_file_norm out expected
  root="$TMPROOT/meta-batch"
  mkdir -p "$root"
  scratch="$root/scratch"
  mkdir -p "$scratch"
  ok_file="$scratch/baseline_x_ok.json"
  skip_file="$scratch/baseline_x_broken.json"
  write_baseline "$scratch" "x" "some-branch" "baseline_x_ok.json"
  echo "{not valid json" > "$skip_file"

  # read_baseline_meta_batch normalizes every path via `cygpath -m` before
  # handing it to node (see its own comment), so its OUTPUT echoes back
  # that normalized form too -- not necessarily the exact string the caller
  # passed in.
  ok_file_norm=$(cygpath -m -- "$ok_file")
  skip_file_norm=$(cygpath -m -- "$skip_file")

  out=$(read_baseline_meta_batch "$ok_file" "$skip_file")
  expected=$(printf 'ok\tx\tsome-branch\t%s\nskip\t\t\t%s' "$ok_file_norm" "$skip_file_norm")

  if [ "$out" = "$expected" ]; then
    pass "read_baseline_meta_batch: one node call parses a well-formed file and flags a malformed one, order-preserving"
  else
    fail "read_baseline_meta_batch: one node call parses a well-formed file and flags a malformed one, order-preserving" \
      "got:" "$out"
  fi
}

# --- conservative-on-uncertainty: the remote check itself fails --------

test_kept_when_remote_check_itself_fails() {
  local root work scratch
  root="$TMPROOT/broken-origin"
  mkdir -p "$root"
  work="$root/repo2"
  init_repo "$work"
  echo "x" > "$work/README.md"
  git -C "$work" add README.md
  git -C "$work" commit --quiet -m initial
  git -C "$work" remote add origin "$root/does-not-exist.git"
  scratch="$root/scratch"
  mkdir -p "$scratch"
  write_baseline "$scratch" "repo2" "feature-unknown" "baseline_repo2_feature-unknown.json"

  (
    cd "$work" || exit 1
    SCRATCH_DIR="$scratch"
    cmd_gc
  ) > "$root/gc.log" 2>&1

  assert_kept "gc keeps a baseline when the remote existence check itself fails (unreachable origin)" \
    "$scratch/baseline_repo2_feature-unknown.json"
}

# --- dev-env#778 /review regression: sanitized vs. raw branch name -----
#
# cmd_snapshot must store the RAW (unsanitized) branch name in the
# envelope's `branch` field -- cmd_gc compares it against real git refs,
# which never contain the sanitized ("/" -> "-") form. This repo's own
# branch-naming convention (feat/, fix/, config/, chore/, draft/) always
# contains a slash, so a regression here silently deletes the baseline
# JUST written on nearly every real snapshot -- and every fixture branch
# name elsewhere in this file is deliberately slash-free, so only these two
# tests actually exercise the sanitization round-trip.

test_kept_branch_with_slash_in_name() {
  local root work scratch
  root="$TMPROOT/slash-branch"
  mkdir -p "$root"
  work=$(make_fixture "$root") || exit 1
  scratch="$root/scratch"
  mkdir -p "$scratch"

  git -C "$work" checkout --quiet -b feat/778-foo
  # Filename uses the sanitized form (what baseline_path really produces);
  # the envelope's branch field uses the RAW form (what cmd_snapshot's
  # fixed behavior actually writes) -- branch_is_gone must be fed this raw
  # form to find the real ref.
  write_baseline "$scratch" "myrepo" "feat/778-foo" "baseline_myrepo_feat-778-foo.json"

  (
    cd "$work" || exit 1
    SCRATCH_DIR="$scratch"
    cmd_gc
  ) > "$root/gc.log" 2>&1

  assert_kept "gc keeps a baseline for a branch whose name contains a slash (this repo's own naming convention)" \
    "$scratch/baseline_myrepo_feat-778-foo.json"
}

test_snapshot_with_slashed_branch_name_survives_its_own_gc() {
  local root work scratch out rc new_baseline
  root="$TMPROOT/autogc-slash"
  mkdir -p "$root"
  work=$(make_fixture "$root") || exit 1
  scratch="$root/scratch"
  mkdir -p "$scratch"

  mkdir -p "$work/.claude"
  cat > "$work/.claude/hook-config.json" <<'JSON'
{"test_command": "echo '{\"testResults\":[],\"numPassedTests\":0,\"numFailedTests\":0,\"numPendingTests\":0,\"numTotalTests\":0}'"}
JSON

  # The exact end-to-end shape the review caught: a real `git checkout -b`
  # with a slash, then a real `snapshot` invocation -- the baseline
  # snapshot just wrote for the branch actually checked out must survive
  # snapshot's own auto-gc call in the same run.
  git -C "$work" checkout --quiet -b feat/778-regression

  out=$(cd "$work" && SCRATCH_DIR="$scratch" bash "$SCRIPT" snapshot 2>&1)
  rc=$?
  new_baseline="$scratch/baseline_myrepo_feat-778-regression.json"

  if [ "$rc" -eq 0 ] && [ -f "$new_baseline" ]; then
    pass "snapshot on a slashed branch name does not delete its own just-written baseline (dev-env#778 review regression)"
  else
    fail "snapshot on a slashed branch name does not delete its own just-written baseline (dev-env#778 review regression)" \
      "rc=$rc" "new_baseline_exists=$([ -f "$new_baseline" ] && echo yes || echo no)" "output: $out"
  fi
}

# --- subcommand dispatch + auto-gc-on-snapshot (real subprocesses) -----

test_gc_subcommand_dispatch() {
  local root work scratch out rc
  root="$TMPROOT/dispatch"
  mkdir -p "$root"
  work=$(make_fixture "$root") || exit 1
  scratch="$root/scratch"
  mkdir -p "$scratch"
  write_baseline "$scratch" "myrepo" "feature-long-gone" "baseline_myrepo_feature-long-gone.json"

  out=$(cd "$work" && SCRATCH_DIR="$scratch" bash "$SCRIPT" gc 2>&1)
  rc=$?

  if [ "$rc" -eq 0 ] && [ ! -f "$scratch/baseline_myrepo_feature-long-gone.json" ] \
     && printf '%s' "$out" | grep -q '\[baseline-tests\] gc:'; then
    pass "baseline-tests gc (subcommand dispatch): removes a gone-branch baseline, exits 0, logs via err()"
  else
    fail "baseline-tests gc (subcommand dispatch): removes a gone-branch baseline, exits 0, logs via err()" \
      "rc=$rc" "output: $out"
  fi
}

test_snapshot_auto_invokes_gc() {
  local root work scratch out rc new_baseline
  root="$TMPROOT/autogc"
  mkdir -p "$root"
  work=$(make_fixture "$root") || exit 1
  scratch="$root/scratch"
  mkdir -p "$scratch"

  # A fake test_command emitting minimal valid Jest --json output (no
  # failures) so cmd_snapshot succeeds without a real jest/npx install.
  mkdir -p "$work/.claude"
  cat > "$work/.claude/hook-config.json" <<'JSON'
{"test_command": "echo '{\"testResults\":[],\"numPassedTests\":0,\"numFailedTests\":0,\"numPendingTests\":0,\"numTotalTests\":0}'"}
JSON

  # A real feature branch (so branch_name_sanitized() != "main"), plus a
  # stale baseline for a DIFFERENT, already-gone branch -- proving
  # snapshot's own auto-gc call sweeps it without touching the baseline
  # snapshot is simultaneously writing for the branch actually checked out.
  git -C "$work" checkout --quiet -b feature-under-test
  write_baseline "$scratch" "myrepo" "feature-long-gone" "baseline_myrepo_feature-long-gone.json"

  out=$(cd "$work" && SCRATCH_DIR="$scratch" bash "$SCRIPT" snapshot 2>&1)
  rc=$?
  new_baseline="$scratch/baseline_myrepo_feature-under-test.json"

  if [ "$rc" -eq 0 ] && [ -f "$new_baseline" ] && [ ! -f "$scratch/baseline_myrepo_feature-long-gone.json" ]; then
    pass "snapshot writes its own baseline and auto-gc sweeps a gone-branch baseline in the same run"
  else
    fail "snapshot writes its own baseline and auto-gc sweeps a gone-branch baseline in the same run" \
      "rc=$rc" \
      "new_baseline_exists=$([ -f "$new_baseline" ] && echo yes || echo no)" \
      "stale_still_present=$([ -f "$scratch/baseline_myrepo_feature-long-gone.json" ] && echo yes || echo no)" \
      "output: $out"
  fi
}

main() {
  build_template || { echo "FATAL: could not build the fixture repos"; exit 1; }
  setup_main_fixture

  # These only look at what the one gc pass above left on disk.
  test_kept_branch_exists_locally
  test_kept_branch_exists_on_origin_only
  test_removed_branch_gone_everywhere
  test_kept_other_repo_file_never_scanned
  test_kept_malformed_json
  test_kept_missing_branch_field
  test_kept_filename_repo_matches_but_content_disagrees

  # These each build their own fixture or only read the main one.
  run_cases 4 \
    test_branch_exists_locally_true \
    test_branch_exists_locally_false \
    test_branch_exists_remotely_confirmed_absent \
    test_branch_exists_remotely_confirmed_present \
    test_branch_exists_remotely_suffix_sibling_not_false_positive \
    test_branch_exists_remotely_prefix_sibling_not_false_positive \
    test_read_baseline_meta_batch_ok_and_skip_together \
    test_kept_when_remote_check_itself_fails \
    test_kept_branch_with_slash_in_name \
    test_snapshot_with_slashed_branch_name_survives_its_own_gc \
    test_gc_subcommand_dispatch \
    test_snapshot_auto_invokes_gc

  echo
  echo "Tests: $PASS passed, 0 skipped, $FAIL failed"
  [ "$FAIL" -eq 0 ]
}

main
