#!/bin/bash
# Self-test for the pre-push default-branch block (dev-env#1838, ADR-186), and for
# new-branch.sh creating its branch without an upstream.
#
# Required when changing the default-branch block in claude/hooks/pre-push, or claude/scripts/new-branch.sh.
# Run: bash claude/hooks/tests/test-pre-push-default-branch.sh
#
# Each case runs a REAL `git push` from a clone whose core.hooksPath points at the hook under
# test, into a bare fixture remote, and reads the remote's refs afterwards, so the test covers
# git's own destination resolution (push.default=upstream) and not only the hook's stdin parse.
# Portable to Git Bash on Windows and Linux CI.

set -u

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
HOOK_DIR=$(cd "$SCRIPT_DIR/.." && pwd)
NEW_BRANCH="$SCRIPT_DIR/../../scripts/new-branch.sh"
# shellcheck source=../../scripts/tests/_cases.sh
source "$SCRIPT_DIR/../../scripts/tests/_cases.sh"

PASS=0
FAIL=0
ok()   { echo "  ok: $*"; PASS=$((PASS + 1)); }
bad()  { echo "  FAIL: $*"; FAIL=$((FAIL + 1)); }

echo "Testing $HOOK_DIR/pre-push"
[ -f "$HOOK_DIR/pre-push" ] || { echo "FATAL: hook not found"; exit 1; }

TMPROOT=$(mktemp -d) || { echo "FATAL: mktemp -d failed"; exit 1; }
trap 'rm -rf "$TMPROOT"' EXIT

# Template: a bare remote with one commit on main and origin/HEAD set, and a clone of it.
TEMPLATE="$TMPROOT/template"
build_template() {
  mkdir "$TEMPLATE" && cd "$TEMPLATE" || return 1
  git init -q --bare -b main remote.git || return 1
  git init -q -b main work && cd work || return 1
  git config user.email t@t.test
  git config user.name test
  git config commit.gpgsign false
  git commit -q --allow-empty -m init || return 1
  git remote add origin ../remote.git
  git push -q origin main || return 1
  git fetch -q origin && git remote set-head origin main >/dev/null
}
(build_template) >/dev/null 2>&1 || { echo "FATAL: could not build the fixture"; exit 1; }

# Set W to this case's clone, hooked to the hook under test, and R to its remote.
make_fixture() {
  local dir="$TMPROOT/${FUNCNAME[1]}"
  cp -r "$TEMPLATE" "$dir" || exit 1
  W="$dir/work"
  R="$dir/remote.git"
  git -C "$W" config core.hooksPath "$HOOK_DIR"
  git -C "$W" config push.default upstream
}

remote_sha() { git -C "$R" rev-parse --verify --quiet "refs/heads/$1"; }
# push <args...>: run git push in W; sets RC and ERR.
push() {
  ERR=$(cd "$W" && git push "$@" 2>&1 >/dev/null)
  RC=$?
}
expect_blocked() {
  local before=$1
  [ "$RC" != "0" ] && ok "push refused" || bad "push was not refused: $ERR"
  [ "$(remote_sha main)" = "$before" ] && ok "remote main unchanged" || bad "remote main moved"
  case "$ERR" in *"onto main on"*) ok "block message names main" ;; *) bad "no block message: $ERR" ;; esac
}
expect_allowed() {
  [ "$RC" = "0" ] && ok "push allowed" || bad "push refused (rc=$RC): $ERR"
}

# --- Known-bad: the incident shape ---
tracking_branch_upstream() {
  echo "[1] feat/x tracks origin/main, push.default=upstream, git push -u origin feat/x -> BLOCK"
  make_fixture
  local before; before=$(remote_sha main)
  git -C "$W" checkout -q -b feat/x origin/main
  git -C "$W" commit -q --allow-empty -m feat
  push -u origin feat/x
  expect_blocked "$before"
  [ -z "$(remote_sha feat/x)" ] && ok "no feat/x created either" || bad "feat/x appeared on the remote"
  case "$ERR" in *"git push -u origin feat/x:feat/x"*) ok "fix names the branch" ;; *) bad "fix missing: $ERR" ;; esac
}
plain_push_tracking() {
  echo "[2] same, plain git push -> BLOCK"
  make_fixture
  local before; before=$(remote_sha main)
  git -C "$W" checkout -q -b feat/x origin/main
  git -C "$W" commit -q --allow-empty -m feat
  push
  expect_blocked "$before"
}
explicit_head_main() {
  echo "[3] git push origin HEAD:main from feat/y -> BLOCK"
  make_fixture
  local before; before=$(remote_sha main)
  git -C "$W" checkout -q --no-track -b feat/y origin/main
  git -C "$W" commit -q --allow-empty -m feat
  push origin HEAD:main
  expect_blocked "$before"
}
detached_head_main() {
  echo "[4] detached HEAD pushed to main -> BLOCK"
  make_fixture
  local before; before=$(remote_sha main)
  git -C "$W" checkout -q --detach
  git -C "$W" commit -q --allow-empty -m detached
  push origin HEAD:refs/heads/main
  expect_blocked "$before"
  case "$ERR" in *"git switch --no-track -c"*) ok "fix says to make a branch" ;; *) bad "fix missing: $ERR" ;; esac
}
default_from_origin_head() {
  echo "[5] origin/HEAD names trunk: feat/z -> trunk BLOCKED, feat/z -> main allowed"
  make_fixture
  git -C "$W" push -q origin main:trunk 2>/dev/null
  git -C "$W" fetch -q origin && git -C "$W" remote set-head origin trunk >/dev/null
  git -C "$W" checkout -q --no-track -b feat/z origin/main
  git -C "$W" commit -q --allow-empty -m feat
  local trunk_before; trunk_before=$(remote_sha trunk)
  push origin feat/z:trunk
  [ "$RC" != "0" ] && [ "$(remote_sha trunk)" = "$trunk_before" ] && ok "push to trunk refused" || bad "push to trunk went through: $ERR"
  push origin feat/z:main
  expect_allowed
}

# --- Known-good ---
same_name_feature() {
  echo "[6] untracked feat/x pushed with git push -u origin feat/x -> allowed, lands on feat/x"
  make_fixture
  local before; before=$(remote_sha main)
  git -C "$W" checkout -q --no-track -b feat/x origin/main
  git -C "$W" commit -q --allow-empty -m feat
  push -u origin feat/x
  expect_allowed
  [ -n "$(remote_sha feat/x)" ] && [ "$(remote_sha main)" = "$before" ] && ok "landed on feat/x" || bad "wrong destination"
}
main_to_main() {
  echo "[7] main pushed to main -> allowed"
  make_fixture
  git -C "$W" commit -q --allow-empty -m direct
  push origin main
  expect_allowed
}
head_to_feature() {
  echo "[8] git push origin HEAD:feat/h -> allowed"
  make_fixture
  git -C "$W" checkout -q --no-track -b feat/h origin/main
  git -C "$W" commit -q --allow-empty -m feat
  push origin HEAD:feat/h
  expect_allowed
}
tag_push() {
  echo "[9] tag push -> allowed"
  make_fixture
  git -C "$W" tag v1
  push origin v1
  expect_allowed
}
branch_delete() {
  echo "[10] deleting a remote branch -> allowed"
  make_fixture
  git -C "$W" push -q origin main:old 2>/dev/null
  push origin --delete old
  expect_allowed
}
override() {
  echo "[11] ALLOW_PUSH_TO_DEFAULT=1 -> allowed"
  make_fixture
  git -C "$W" checkout -q --no-track -b feat/o origin/main
  git -C "$W" commit -q --allow-empty -m feat
  ERR=$(cd "$W" && ALLOW_PUSH_TO_DEFAULT=1 git push origin feat/o:main 2>&1 >/dev/null)
  RC=$?
  expect_allowed
}
fix_command_works() {
  echo "[12] the block message's fix command pushes the branch to its own name and retargets it"
  make_fixture
  local before; before=$(remote_sha main)
  git -C "$W" checkout -q -b feat/f origin/main
  git -C "$W" commit -q --allow-empty -m feat
  push -u origin feat/f
  [ "$RC" != "0" ] && ok "first push refused" || bad "first push went through"
  push -u origin feat/f:feat/f
  expect_allowed
  [ -n "$(remote_sha feat/f)" ] && [ "$(remote_sha main)" = "$before" ] && ok "landed on feat/f" || bad "wrong destination"
  # The upstream moved off main, so a later plain `git push` goes to feat/f, not main.
  git -C "$W" commit -q --allow-empty -m more
  push
  expect_allowed
  [ "$(remote_sha feat/f)" = "$(git -C "$W" rev-parse HEAD)" ] && [ "$(remote_sha main)" = "$before" ] \
    && ok "later plain push landed on feat/f" || bad "later plain push went elsewhere"
}

# --- new-branch.sh ---
new_branch_untracked() {
  echo "[13] new-branch creates its branch with no upstream"
  make_fixture
  local merge
  # shellcheck source=../../scripts/new-branch.sh
  merge=$(cd "$W" && source "$NEW_BRANCH" && BASELINE_TESTS_SKIP=1 new-branch feat/nb >/dev/null 2>&1 \
    && git config --get branch.feat/nb.merge)
  [ "$(git -C "$W" branch --show-current)" = "feat/nb" ] && ok "on feat/nb" || bad "new-branch did not switch"
  [ -z "$merge" ] && ok "no upstream" || bad "feat/nb tracks $merge"
}

run_cases 4 tracking_branch_upstream plain_push_tracking explicit_head_main detached_head_main \
  default_from_origin_head same_name_feature main_to_main head_to_feature tag_push branch_delete \
  override fix_command_works new_branch_untracked

echo ""
echo "Results: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
