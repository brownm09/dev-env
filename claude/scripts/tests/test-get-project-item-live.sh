#!/usr/bin/env bash
# test-get-project-item-live.sh — live half of the get-project-item.sh smoke test.
#
# Required when changing claude/scripts/get-project-item.sh (then also run test-get-project-item.sh).
# Run: bash claude/scripts/tests/test-get-project-item-live.sh
#
# Network-dependent: it calls `gh api graphql`, so when gh is unauthenticated or offline
# the file SKIPS (exit 0) rather than failing -- a local pre-PR check, not a CI gate. The
# hermetic half is test-get-project-item.sh. They are two files because together they ran
# to within seconds of the runner's limit on a busy machine, and because
# test-get-project-item-rate-limit.sh runs only this half (dev-env#1685).
#
# GraphQL cost of one run: 6 points (the preflight plus 5 lookups, each one query
# priced at 1 point). Each lookup used to force a full-board fetch, about 2,022
# points per run, which is what exhausted the shared budget on 2026-11-05 (dev-env#1238,
# dev-env#1246). Keep live lookups few: this file runs in every run-hook-tests.py pass.
set -u

REPO_ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
SCRIPT="$REPO_ROOT/claude/scripts/get-project-item.sh"
# Known, stable project #3 item used as the success fixture. If this issue is
# ever removed from the board, the test fails loudly (assertion), which is the
# correct signal — update KNOWN_ISSUE to any current project item number.
KNOWN_ISSUE=334
# Same idea for a PR on board 3, and for an issue that sits on a different owner's
# board 2 (lifting-logbook's board, owned by merickvaughn) and never on board 3.
KNOWN_PR=1254
OTHER_BOARD_REPO=lifting-logbook
OTHER_BOARD_ISSUE=644
OTHER_BOARD_NUMBER=2
OTHER_BOARD_OWNER=merickvaughn

PASS=0; FAIL=0
ok()  { echo "  ok: $*"; PASS=$((PASS + 1)); }
bad() { echo "  FAIL: $*"; FAIL=$((FAIL + 1)); }
# Refuse to skip once a real failure is on the books, so a rate limit hit mid-run can't
# hide one; report it instead.
skip() {
  if [ "$FAIL" -gt 0 ]; then
    echo "FAIL: cannot SKIP with $FAIL already-recorded failure(s) -- reporting failed, not skipped ($*)"
    echo "Tests: $PASS passed, $FAIL failed"
    exit 1
  fi
  echo "SKIP: $*"
  exit 0
}
# dev-env#1061: the preflight below checks the GraphQL budget once, and the live lookups
# after it can still spend it. A lookup that fails on the rate limit is the environment,
# not a get-project-item.sh regression, so it skips the rest like the preflight does.
# The match is gh's own message ("API rate limit exceeded", "API rate limit already
# exceeded"); any other failure stays a FAIL.
skip_if_rate_limited() {
  case "$1" in
    *"rate limit"*) skip "GraphQL rate limit hit mid-run, not a get-project-item.sh regression (after $PASS passed): $1" ;;
  esac
}

[ -f "$SCRIPT" ] || { echo "FATAL: script not found at $SCRIPT" >&2; exit 1; }

# get-project-item.sh embeds its cache-path env var directly into `node -e` source
# text, not as a standalone argument -- so MSYS's automatic Unix-path-to-Windows
# argument translation (which only rewrites an ARGUMENT that IS a bare Unix path,
# not a path embedded inside a larger string) never kicks in, exactly like the
# script's own header comment describes for dev-env#334. A raw `mktemp -d` result
# (MSYS-style `/tmp/tmp.XXXXX`) fed to that env var therefore resolves differently
# in bash (bash's own MSYS translation) than in node (drive-letter-prepend, e.g.
# `/tmp/...` -> `C:\tmp\...`, NOT where bash actually wrote the file) -- so every
# temp path used below is converted to genuine Windows form first, matching the
# convention the script itself follows.
command -v cygpath >/dev/null 2>&1 || { echo "FATAL: cygpath not found (required for winpath -- Git Bash should always provide it)" >&2; exit 1; }
winpath() { cygpath -w "$1" | tr '\\' '/'; }

CACHE_TMP=$(winpath "$(mktemp -d)")
EMPTY_GH_CONFIG=$(winpath "$(mktemp -d)")
ERR_DIR=$(mktemp -d)
if [ -z "$CACHE_TMP" ] || [ -z "$EMPTY_GH_CONFIG" ] || [ -z "$ERR_DIR" ]; then
  echo "FATAL: winpath (cygpath/mktemp) produced an empty temp path -- refusing to install a cleanup trap over an empty/unset target" >&2
  exit 1
fi
trap 'rm -rf "$CACHE_TMP" "$EMPTY_GH_CONFIG" "$ERR_DIR"' EXIT

# --- Preflight: gh present/authenticated/reachable ---
command -v gh >/dev/null 2>&1 || skip "gh CLI not installed"
gh auth status >/dev/null 2>&1 || skip "gh not authenticated (run: gh auth login)"
if ! gh api graphql -f query='{user(login:"brownm09"){projectV2(number:3){number}}}' >/dev/null 2>&1; then
  skip "gh project query failed (offline, or missing 'project' scope: gh auth refresh -s project)"
fi

# Test 1 — success path: resolves a known item to a PVTI_ node id. Isolated from
# the real production cache via PROJECT_ITEM_CACHE_PATH_OVERRIDE (a fresh, empty
# tmp file) so this always exercises the live lookup, not a leftover cache entry
# from a prior run.
FALLBACK_CACHE="$CACHE_TMP/fallback-cache.json"
LIVE_ERR="$ERR_DIR/live-stderr"
if ITEM_ID=$(PROJECT_ITEM_CACHE_PATH_OVERRIDE="$FALLBACK_CACHE" bash "$SCRIPT" "$KNOWN_ISSUE" 2>"$LIVE_ERR"); then
  case "$ITEM_ID" in
    PVTI_*) ok "resolved #$KNOWN_ISSUE -> $ITEM_ID" ;;
    *)      bad "expected a PVTI_ id for #$KNOWN_ISSUE, got: '$ITEM_ID'" ;;
  esac
else
  skip_if_rate_limited "$(cat "$LIVE_ERR")"
  bad "script exited non-zero resolving known issue #$KNOWN_ISSUE (the #334 ENOENT regression): $(cat "$LIVE_ERR")"
fi

# Test 1b — the fallback path populates the cache under the EXACT expected key (not
# just "the item ID appears somewhere in the file", which a /review finding noted
# would pass even if the write landed under a wrong owner/repo/project key -- the
# specific defect class the cache-scoping fixes above exist to prevent -- and which
# degrades unsafely to a false pass via `grep -q ""` if $ITEM_ID were ever empty).
EXPECTED_KEY="brownm09/3|brownm09/dev-env#$KNOWN_ISSUE"
if [ -n "$ITEM_ID" ] && [ -s "$FALLBACK_CACHE" ] \
   && GPI_TEST_CACHE="$FALLBACK_CACHE" GPI_TEST_KEY="$EXPECTED_KEY" GPI_TEST_ID="$ITEM_ID" node -e '
     const cache = JSON.parse(require("fs").readFileSync(process.env.GPI_TEST_CACHE, "utf8"));
     process.exit(cache[process.env.GPI_TEST_KEY] === process.env.GPI_TEST_ID ? 0 : 1);
   '; then
  ok "fallback fetch populated the cache under the exact key $EXPECTED_KEY -> $ITEM_ID"
else
  bad "fallback fetch did not populate FALLBACK_CACHE under the expected key $EXPECTED_KEY -> $ITEM_ID"
fi

# Test 1c — a second invocation for the same issue, same isolated cache, now hits
# with zero `gh` calls (the fallback's own write-back actually gets read back) --
# proven the way test-get-project-item.sh's Test 0 is, via an unauthenticated GH_CONFIG_DIR.
if [ -n "$ITEM_ID" ]; then
  if second_id=$(GH_CONFIG_DIR="$EMPTY_GH_CONFIG" PROJECT_ITEM_CACHE_PATH_OVERRIDE="$FALLBACK_CACHE" bash "$SCRIPT" "$KNOWN_ISSUE" 2>&1) \
     && [ "$second_id" = "$ITEM_ID" ]; then
    ok "second lookup for #$KNOWN_ISSUE hits the now-populated cache with no gh call ($second_id)"
  else
    bad "second lookup for #$KNOWN_ISSUE did not hit the cache the first lookup populated (got: '${second_id:-}')"
  fi
fi

# Test 1d — a PR resolves the same way an issue does.
if PR_ITEM_ID=$(PROJECT_ITEM_CACHE_PATH_OVERRIDE="$FALLBACK_CACHE" bash "$SCRIPT" "$KNOWN_PR" 2>"$LIVE_ERR"); then
  case "$PR_ITEM_ID" in
    PVTI_*) ok "resolved PR #$KNOWN_PR -> $PR_ITEM_ID" ;;
    *)      bad "expected a PVTI_ id for PR #$KNOWN_PR, got: '$PR_ITEM_ID'" ;;
  esac
else
  skip_if_rate_limited "$(cat "$LIVE_ERR")"
  bad "script exited non-zero resolving known PR #$KNOWN_PR: $(cat "$LIVE_ERR")"
fi

# Test 2 — failure path: a non-existent issue exits 1 with the diagnostic.
err=$(PROJECT_ITEM_CACHE_PATH_OVERRIDE="$FALLBACK_CACHE" bash "$SCRIPT" 99999999 2>&1 >/dev/null); rc=$?
skip_if_rate_limited "$err"
if [ "$rc" -eq 1 ]; then ok "no-match exits 1"; else bad "no-match expected exit 1, got $rc"; fi
case "$err" in
  *"no item found"*) ok "no-match emits diagnostic to stderr" ;;
  *)                 bad "no-match stderr missing 'no item found': '$err'" ;;
esac

# Test 2b — an issue on another board only is a no-match for board 3. The control after
# it keeps this from passing vacuously: the same issue does resolve on its real board.
err=$(PROJECT_REPO="$OTHER_BOARD_REPO" PROJECT_ITEM_CACHE_PATH_OVERRIDE="$FALLBACK_CACHE" bash "$SCRIPT" "$OTHER_BOARD_ISSUE" 2>&1 >/dev/null); rc=$?
skip_if_rate_limited "$err"
if [ "$rc" -eq 1 ]; then ok "an issue on another board only exits 1 for board 3"
else bad "an issue on another board only expected exit 1, got $rc"; fi
case "$err" in
  *"no item found"*) ok "an issue on another board only reports 'no item found'" ;;
  *)                 bad "another-board stderr missing 'no item found': '$err'" ;;
esac
if OTHER_ID=$(PROJECT_REPO="$OTHER_BOARD_REPO" PROJECT_ITEM_CACHE_PATH_OVERRIDE="$FALLBACK_CACHE" bash "$SCRIPT" "$OTHER_BOARD_ISSUE" "$OTHER_BOARD_NUMBER" "$OTHER_BOARD_OWNER" 2>"$LIVE_ERR"); then
  case "$OTHER_ID" in
    PVTI_*) ok "control: #$OTHER_BOARD_ISSUE resolves on its real board -> $OTHER_ID" ;;
    *)      bad "control: expected a PVTI_ id on the real board, got: '$OTHER_ID'" ;;
  esac
else
  skip_if_rate_limited "$(cat "$LIVE_ERR")"
  bad "control: #$OTHER_BOARD_ISSUE did not resolve on $OTHER_BOARD_OWNER/$OTHER_BOARD_NUMBER"
fi

echo "Tests: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
