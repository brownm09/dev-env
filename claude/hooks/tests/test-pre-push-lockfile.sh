#!/bin/bash
# Self-test for the lockfile-drift guard (dev-env#308, ADR-036) and the resurrected-draft
# guard (dev-env#1205) in claude/hooks/pre-push.
#
# Drives the REAL hook against throwaway fixture repos with a stubbed `npm`, asserting:
#   - BLOCK (exit 1) on a drifted lockfile
#   - PASS  (exit 0) on an in-sync lockfile
#   - SKIP  (exit 0 + warning) when npm exits non-zero
#   - SKIP  (exit 0) when npm is absent from PATH
#   - the working tree is restored and no backup leaks into the repo on every path
#   - a repo-level .git/hooks/pre-push still fires (chaining) on the pass path
#   - the merge-base warning stays quiet on engineering-journal draft/YYYY-MM-DD pushes and
#     still fires on every other branch (dev-env#1272)
#   - a push to a past draft/<D> is blocked when the day merged from draft/<D> or
#     compose/<D>, and allowed when neither merged (resurrected-draft guard, dev-env#1205)
#
# The fixture repo is built once and copied for each scenario, and scenarios run four at a
# time: building it 13 times was about a third of this file's time (dev-env#1685).
#
# Portable to Git Bash on Windows and Linux CI. Run from anywhere:
#   bash claude/hooks/tests/test-pre-push-lockfile.sh

set -u

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
HOOK="$SCRIPT_DIR/../pre-push"
# shellcheck source=../../scripts/tests/_cases.sh
source "$SCRIPT_DIR/../../scripts/tests/_cases.sh"

PASS=0
FAIL=0
ok()   { echo "  ok: $*"; PASS=$((PASS + 1)); }
bad()  { echo "  FAIL: $*"; FAIL=$((FAIL + 1)); }

echo "Testing $HOOK"
[ -f "$HOOK" ] || { echo "FATAL: hook not found at $HOOK"; exit 1; }

TMPROOT=$(mktemp -d) || { echo "FATAL: mktemp -d failed"; exit 1; }
trap 'rm -rf "$TMPROOT"' EXIT

# The fixture git repo: commit C1 (in-sync), then C2 touching package.json.
TEMPLATE="$TMPROOT/template"
build_template() {
  mkdir "$TEMPLATE" && cd "$TEMPLATE" || return 1
  git init -q --template= || return 1
  git config user.email t@t.test
  git config user.name test
  git config commit.gpgsign false
  printf '{\n  "name": "fix",\n  "version": "1.0.0",\n  "dependencies": { "left-pad": "^1.0.0" }\n}\n' > package.json
  printf '{\n  "name": "fix",\n  "lockfileVersion": 3,\n  "packages": {}\n}\n' > package-lock.json
  git add -A && git commit -qm c1 || return 1
  # C2 changes package.json so the push range trips PKG_TOUCHED.
  printf '{\n  "name": "fix",\n  "version": "1.0.0",\n  "dependencies": { "left-pad": "^1.1.0" }\n}\n' > package.json
  git add -A && git commit -qm c2
}
(build_template) >/dev/null 2>&1 || { echo "FATAL: could not build the fixture repo"; exit 1; }
C2=$(git -C "$TEMPLATE" rev-parse HEAD)
C1=$(git -C "$TEMPLATE" rev-parse HEAD~1)

# Set REPO to this scenario's own copy of the fixture, named after the calling function.
make_fixture() {
  REPO="$TMPROOT/${FUNCNAME[1]}"
  cp -r "$TEMPLATE" "$REPO" || exit 1
}

# Stub commands, in a dir OUTSIDE any fixture repo. `npm` behaves per $TEST_NPM_MODE
# (drift|fail|pass). `gh` answers `pr list --head <head>` with a merged PR only for
# $TEST_GH_MERGED_HEAD, and logs every head it was asked about.
BIN="$TMPROOT/bin"
mkdir "$BIN"
cat > "$BIN/npm" <<'NPM'
#!/bin/bash
# stub npm for the hook self-test; only `install --package-lock-only` matters.
case "${TEST_NPM_MODE:-pass}" in
  drift) printf '\n{"_drift":true}\n' >> package-lock.json; exit 0 ;;
  fail)  exit 7 ;;
  *)     exit 0 ;;   # pass: leave the lockfile untouched
esac
NPM
cat > "$BIN/gh" <<'GH'
#!/bin/bash
head=""
while [ $# -gt 0 ]; do
  [ "$1" = "--head" ] && head="$2"
  shift
done
echo "$head" >> "$TEST_GH_LOG"
if [ "$head" = "${TEST_GH_MERGED_HEAD:-}" ]; then echo '[{"number":1}]'; else echo '[]'; fi
GH
chmod +x "$BIN/npm" "$BIN/gh"

# Run the hook in REPO for an existing-branch push (remote=C1, local=C2).
# Args: ref path_override npm_mode merged_head. Sets RC to the hook's exit code, HOOK_ERR
# to its stderr and GH_LOG to the heads the gh stub saw.
run_hook() {
  local logs="$REPO.logs"
  mkdir "$logs"
  (
    cd "$REPO" || exit 99
    echo "$1 $C2 $1 $C1" | \
      PATH="$2" TEST_NPM_MODE="$3" TEST_GH_LOG="$logs/gh-heads" TEST_GH_MERGED_HEAD="$4" \
      bash "$HOOK" origin "file://$REPO" >/dev/null 2>"$logs/stderr"
  )
  RC=$?
  HOOK_ERR=$(<"$logs/stderr")
  GH_LOG=""
  [ ! -f "$logs/gh-heads" ] || GH_LOG=$(<"$logs/gh-heads")
}

tree_clean() { [ -z "$(git -C "$1" status --porcelain)" ]; }
no_stray_bak() { [ ! -e "$1/package-lock.json.prepush.bak" ]; }

# --- Scenario 1: in-sync -> PASS (exit 0), tree clean ---
in_sync() {
  echo "[1] in-sync lockfile -> PASS"
  make_fixture
  run_hook refs/heads/main "$BIN:$PATH" pass none
  [ "$RC" = "0" ] && ok "exit 0" || bad "expected exit 0, got $RC"
  tree_clean "$REPO" && ok "working tree clean" || bad "working tree dirty after pass"
  no_stray_bak "$REPO" && ok "no stray backup" || bad "stray .prepush.bak left in repo"
}

# --- Scenario 2: drift -> BLOCK (exit 1), tree restored ---
drift() {
  echo "[2] drifted lockfile -> BLOCK"
  make_fixture
  run_hook refs/heads/main "$BIN:$PATH" drift none
  [ "$RC" = "1" ] && ok "exit 1 (push blocked)" || bad "expected exit 1, got $RC"
  tree_clean "$REPO" && ok "working tree restored" || bad "lockfile not restored after block"
  no_stray_bak "$REPO" && ok "no stray backup" || bad "stray .prepush.bak left in repo"
}

# --- Scenario 3: npm exits non-zero -> SKIP (exit 0) ---
npm_failure() {
  echo "[3] npm failure -> SKIP (no block)"
  make_fixture
  run_hook refs/heads/main "$BIN:$PATH" fail none
  [ "$RC" = "0" ] && ok "exit 0 (not blocked on tooling failure)" || bad "expected exit 0, got $RC"
  tree_clean "$REPO" && ok "working tree clean" || bad "working tree dirty after skip"
}

# --- Scenario 4: npm absent -> SKIP (exit 0) ---
npm_absent() {
  echo "[4] npm absent -> SKIP"
  make_fixture
  local finalpath="$PATH" shim d t src dirs   # npm may already be absent on this host
  if command -v npm >/dev/null 2>&1; then
    # Drop EVERY PATH dir that holds an npm executable — npm can live in more than
    # one (here: an nvm4w shim dir AND a system "Program Files/nodejs" dir), so
    # removing only `dirname $(command -v npm)` leaves npm resolvable elsewhere and
    # the coverage check below fails. Split on ':' only, so dirs with spaces are
    # matched exactly.
    finalpath=""
    IFS=: read -ra dirs <<< "$PATH"
    for d in "${dirs[@]}"; do
      [ -n "$d" ] || continue
      if [ -e "$d/npm" ] || [ -e "$d/npm.cmd" ] || [ -e "$d/npm.exe" ]; then continue; fi
      finalpath="${finalpath:+$finalpath:}$d"
    done
    # If dropping npm's dir also dropped a tool the hook needs, shim that tool back in
    # (handles the pathological case where npm shares a directory with coreutils/git).
    shim="$TMPROOT/shim"
    mkdir "$shim"
    for t in git grep cp rm diff mktemp date bash sed; do
      if ! PATH="$finalpath" command -v "$t" >/dev/null 2>&1; then
        src=$(command -v "$t" 2>/dev/null) && [ -n "$src" ] && ln -s "$src" "$shim/$t" 2>/dev/null
      fi
    done
    finalpath="$shim:$finalpath"
  fi
  # Coverage is only meaningful if npm is genuinely gone AND the hook's tools resolve.
  # A construction failure is a loud FAIL, never a silent skip (dev-env#313).
  if PATH="$finalpath" command -v npm >/dev/null 2>&1 || ! PATH="$finalpath" command -v git >/dev/null 2>&1; then
    bad "could not construct an npm-absent environment (npm still on PATH or git missing)"
  else
    run_hook refs/heads/main "$finalpath" pass none
    [ "$RC" = "0" ] && ok "exit 0 (guard skipped cleanly, npm absent)" || bad "expected exit 0, got $RC"
    tree_clean "$REPO" && ok "working tree clean" || bad "working tree dirty"
  fi
}

# --- Scenario 5: repo-level pre-push chaining fires on pass ---
chaining() {
  echo "[5] chaining to repo-level .git/hooks/pre-push"
  make_fixture
  local sentinel="$REPO/.chained"
  mkdir -p "$REPO/.git/hooks"
  cat > "$REPO/.git/hooks/pre-push" <<CHAIN
#!/bin/bash
touch "$sentinel"
exit 0
CHAIN
  chmod +x "$REPO/.git/hooks/pre-push"
  run_hook refs/heads/main "$BIN:$PATH" pass none
  [ "$RC" = "0" ] && ok "exit 0" || bad "expected exit 0, got $RC"
  [ -f "$sentinel" ] && ok "repo-level hook was invoked" || bad "repo-level hook did not fire"
}

# --- Scenarios 6-8: resurrected-draft guard (dev-env#1205) ---
# Each pushes a past-dated draft branch from a fixture whose origin is the journal repo.
JOURNAL_URL=https://example.test/engineering-journal.git
PAST_DRAFT=refs/heads/draft/2020-01-02

merged_from_compose() {
  echo "[6] day merged only from compose/<D> -> BLOCK"
  make_fixture
  git -C "$REPO" remote add origin "$JOURNAL_URL"
  run_hook "$PAST_DRAFT" "$BIN:$PATH" pass compose/2020-01-02
  [ "$RC" = "1" ] && ok "exit 1 (push blocked)" || bad "expected exit 1, got $RC"
  [[ "$HOOK_ERR" == *"already has a merged PR"* ]] && ok "names the merged PR" || bad "refusal message missing"
}
merged_from_draft() {
  echo "[7] day merged only from draft/<D> -> BLOCK"
  make_fixture
  git -C "$REPO" remote add origin "$JOURNAL_URL"
  run_hook "$PAST_DRAFT" "$BIN:$PATH" pass draft/2020-01-02
  [ "$RC" = "1" ] && ok "exit 1 (push blocked)" || bad "expected exit 1, got $RC"
  [[ "$HOOK_ERR" == *"already has a merged PR"* ]] && ok "names the merged PR" || bad "refusal message missing"
}
not_merged() {
  echo "[8] no merged PR at either head -> PASS"
  make_fixture
  git -C "$REPO" remote add origin "$JOURNAL_URL"
  run_hook "$PAST_DRAFT" "$BIN:$PATH" pass none
  [ "$RC" = "0" ] && ok "exit 0" || bad "expected exit 0, got $RC"
  # The allow is only meaningful if the guard really asked about both heads.
  has_line "$GH_LOG" draft/2020-01-02 && ok "looked up draft head" || bad "draft head not looked up"
  has_line "$GH_LOG" compose/2020-01-02 && ok "looked up compose head" || bad "compose head not looked up"
}

# --- Scenarios 9-13: merge-base warning scope (dev-env#1272) ---
WARNING="merge base"

# Give REPO an origin at $1 whose main has moved past the branch's base.
origin_moved_on() {
  local moved
  git -C "$REPO" remote add origin "$1"
  moved=$(git -C "$REPO" commit-tree "$C1^{tree}" -p "$C1" -m main-moved)
  git -C "$REPO" update-ref refs/remotes/origin/main "$moved"
}
expect_no_warning() {
  [ "$RC" = "0" ] && ok "exit 0" || bad "expected exit 0, got $RC"
  [[ "$HOOK_ERR" == *"$WARNING"* ]] && bad "merge-base warning printed: $HOOK_ERR" || ok "no merge-base warning"
}
expect_warning() {
  [ "$RC" = "0" ] && ok "exit 0 (warning does not block)" || bad "expected exit 0, got $RC"
  [[ "$HOOK_ERR" == *"$WARNING"* ]] && ok "merge-base warning printed" || bad "merge-base warning missing"
}

draft_today_behind() {
  echo "[9] journal draft for today, behind origin/main -> no warning"
  make_fixture
  origin_moved_on "$JOURNAL_URL"
  run_hook "refs/heads/draft/$(date +%Y-%m-%d)" "$BIN:$PATH" pass none
  expect_no_warning
}
draft_past_behind() {
  echo "[10] journal draft for a past unmerged day, behind origin/main -> no warning"
  make_fixture
  origin_moved_on "$JOURNAL_URL"
  run_hook "$PAST_DRAFT" "$BIN:$PATH" pass none
  expect_no_warning
}
# Same fixture as 9-10: these two prove "no warning" above is not a vacuous pass.
journal_branch_behind() {
  echo "[11] journal non-draft branch, behind origin/main -> warning"
  make_fixture
  origin_moved_on "$JOURNAL_URL"
  run_hook refs/heads/fix/something "$BIN:$PATH" pass none
  expect_warning
}
other_repo_draft_behind() {
  echo "[12] draft-named branch outside the journal repo, behind origin/main -> warning"
  make_fixture
  origin_moved_on https://example.test/other-repo.git
  run_hook "$PAST_DRAFT" "$BIN:$PATH" pass none
  expect_warning
}
# Same fixture as 11: a tag ref is not a PR base, so it gets no merge-base warning (dev-env#1661).
tag_behind() {
  echo "[13] tag push, behind origin/main -> no warning"
  make_fixture
  origin_moved_on "$JOURNAL_URL"
  run_hook refs/tags/composed/draft/2020-01-02/abc "$BIN:$PATH" pass none
  expect_no_warning
}

run_cases 4 in_sync drift npm_failure npm_absent chaining \
  merged_from_compose merged_from_draft not_merged \
  draft_today_behind draft_past_behind journal_branch_behind other_repo_draft_behind tag_behind

echo ""
echo "Results: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
