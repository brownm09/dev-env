#!/usr/bin/env bash
# test-get-project-item.sh — execution smoke test for get-project-item.sh.
#
# This is the catch that bash -n (syntax only) misses: it actually RUNS the
# script end-to-end and asserts behaviour, which is how dev-env#334 (a runtime
# path-resolution bug that parsed cleanly) would have been caught.
#
# Hermetic, so it runs in CI, which has no `gh` token: the cache-hit case proves it needs
# no `gh` call at all (dev-env#1057, ADR-141), and for the rest a stub `gh` on PATH shows
# which board's item gets picked and what a failed lookup does. The live lookups are in
# test-get-project-item-live.sh.
#
# Run: bash claude/scripts/tests/test-get-project-item.sh
set -u

REPO_ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
SCRIPT="$REPO_ROOT/claude/scripts/get-project-item.sh"

PASS=0; FAIL=0
ok()  { echo "  ok: $*"; PASS=$((PASS + 1)); }
bad() { echo "  FAIL: $*"; FAIL=$((FAIL + 1)); }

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

# --- Test 0 — cache hit: no `gh` call needed ----
#
# Proven, not just asserted: GH_CONFIG_DIR is pointed at an empty temp directory,
# so `gh` has no credentials and any real API call it made would fail immediately
# on auth. If the cache-hit branch in get-project-item.sh ever regressed into
# still calling `gh` on a hit, the script would fall through to that call, it
# would fail under the empty config, and the whole script would abort non-zero
# under `set -e` -- so a passing result here is real evidence the cache short-
# circuited before any `gh` invocation, not just a lucky offline/online coincidence.
CACHE_TMP=$(winpath "$(mktemp -d)")
EMPTY_GH_CONFIG=$(winpath "$(mktemp -d)")
# Left in MSYS form: this one goes on PATH, which bash reads, not node.
STUB_DIR=$(mktemp -d)
if [ -z "$CACHE_TMP" ] || [ -z "$EMPTY_GH_CONFIG" ] || [ -z "$STUB_DIR" ]; then
  echo "FATAL: winpath (cygpath/mktemp) produced an empty temp path -- refusing to install a cleanup trap over an empty/unset target" >&2
  exit 1
fi
trap 'rm -rf "$CACHE_TMP" "$EMPTY_GH_CONFIG" "$STUB_DIR"' EXIT
FAKE_ISSUE=99999001
FAKE_ITEM_ID="PVTI_faketest123"
# Key format must match _gh_project.py's _cache_key exactly: lower-cased
# "<project_owner>/<project_number>|<repo>#<number>" -- get-project-item.sh's
# own defaults are project 3, owner brownm09, repo dev-env.
FAKE_KEY="brownm09/3|brownm09/dev-env#$FAKE_ISSUE"
CACHE_OVERRIDE="$CACHE_TMP/cache.json"
printf '{"%s": "%s"}' "$FAKE_KEY" "$FAKE_ITEM_ID" > "$CACHE_OVERRIDE"

if hit_id=$(GH_CONFIG_DIR="$EMPTY_GH_CONFIG" PROJECT_ITEM_CACHE_PATH_OVERRIDE="$CACHE_OVERRIDE" bash "$SCRIPT" "$FAKE_ISSUE" 2>&1); then
  if [ "$hit_id" = "$FAKE_ITEM_ID" ]; then
    ok "cache hit resolves #$FAKE_ISSUE -> $FAKE_ITEM_ID with no gh call (GH_CONFIG_DIR points at an empty/unauthenticated dir)"
  else
    bad "cache hit returned unexpected value: '$hit_id' (expected $FAKE_ITEM_ID)"
  fi
else
  bad "cache-hit path failed -- likely fell through to an unauthenticated gh call: '$hit_id'"
fi

# --- Test 0b — non-numeric input is rejected before it ever reaches node/gh -----
err=$(bash "$SCRIPT" not-a-number 2>&1 >/dev/null); rc=$?
if [ "$rc" -eq 1 ]; then ok "non-numeric input exits 1"; else bad "non-numeric input expected exit 1, got $rc"; fi
case "$err" in
  *"must be a positive integer"*) ok "non-numeric input emits a clear diagnostic" ;;
  *) bad "non-numeric input stderr missing the expected diagnostic: '$err'" ;;
esac

# --- Test 0c-0h — the cache-miss lookup, against a stub `gh` on PATH ------------
#
# The stub prints a canned response and records its
# arguments, which also pins that a miss never reaches for the full board.
cat > "$STUB_DIR/gh" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$GH_STUB_LOG"
printf '%s' "${GH_STUB_STDOUT:-}"
[ -z "${GH_STUB_STDERR:-}" ] || printf '%s\n' "$GH_STUB_STDERR" >&2
exit "${GH_STUB_RC:-0}"
STUB
chmod +x "$STUB_DIR/gh"
GH_STUB_LOG="$STUB_DIR/calls.log"
STUB_CACHE="$CACHE_TMP/stub-cache.json"

# Runs the script on a guaranteed cache miss against the stub, with the response in
# GH_STUB_STDOUT / GH_STUB_STDERR / GH_STUB_RC. Sets stub_out, stub_err and stub_rc.
run_stubbed() {
  rm -f "$STUB_CACHE"
  stub_out=$(PATH="$STUB_DIR:$PATH" GH_STUB_LOG="$GH_STUB_LOG" \
    GH_STUB_STDOUT="${GH_STUB_STDOUT:-}" GH_STUB_STDERR="${GH_STUB_STDERR:-}" GH_STUB_RC="${GH_STUB_RC:-0}" \
    PROJECT_ITEM_CACHE_PATH_OVERRIDE="$STUB_CACHE" bash "$SCRIPT" "$@" 2>"$STUB_DIR/stderr")
  stub_rc=$?
  stub_err=$(cat "$STUB_DIR/stderr")
}

# The same number on three boards: another owner's, another number, and the wanted one.
TWO_BOARDS='{"data":{"repository":{"issueOrPullRequest":{"projectItems":{"nodes":[
  {"id":"PVTI_otherowner","project":{"number":3,"owner":{"login":"someoneelse"}}},
  {"id":"PVTI_othernumber","project":{"number":2,"owner":{"login":"brownm09"}}},
  {"id":"PVTI_wanted","project":{"number":3,"owner":{"login":"BrownM09"}}}
]}}}}}'

# Test 0c — picks the item on the wanted board, by number AND owner (case-insensitive).
GH_STUB_STDOUT="$TWO_BOARDS" GH_STUB_RC=0 GH_STUB_STDERR="" run_stubbed 42
if [ "$stub_rc" -eq 0 ] && [ "$stub_out" = "PVTI_wanted" ]; then
  ok "cache miss picks the item on the wanted board out of several"
else
  bad "expected PVTI_wanted with exit 0, got '$stub_out' exit $stub_rc: $stub_err"
fi
case "$(cat "$GH_STUB_LOG")" in
  *"project item-list"*) bad "cache miss still fetched the whole board: $(cat "$GH_STUB_LOG")" ;;
  *"api graphql"*)       ok "cache miss asks GitHub for the one item, not the whole board" ;;
  *)                     bad "stub never saw the expected 'api graphql' call: $(cat "$GH_STUB_LOG")" ;;
esac

# Test 0d — on the same number under another owner only: no match, and nothing cached.
ONLY_OTHER_OWNER='{"data":{"repository":{"issueOrPullRequest":{"projectItems":{"nodes":[
  {"id":"PVTI_otherowner","project":{"number":3,"owner":{"login":"someoneelse"}}}
]}}}}}'
GH_STUB_STDOUT="$ONLY_OTHER_OWNER" GH_STUB_RC=0 GH_STUB_STDERR="" run_stubbed 42
if [ "$stub_rc" -eq 1 ] && [ -z "$stub_out" ]; then
  ok "an item only on another owner's same-numbered board exits 1 with no ID"
else
  bad "expected exit 1 and no output for another owner's board, got '$stub_out' exit $stub_rc"
fi
case "$stub_err" in
  *"no item found"*) ok "another owner's board reports 'no item found'" ;;
  *)                 bad "another owner's board stderr missing 'no item found': '$stub_err'" ;;
esac
if [ -e "$STUB_CACHE" ]; then bad "a no-match lookup wrote to the cache: $(cat "$STUB_CACHE")"
else ok "a no-match lookup writes nothing to the cache"; fi

# Test 0e — gh's real NOT_FOUND shape (exit 1, body on stdout) is a clean no-match.
NOT_FOUND='{"data":{"repository":{"issueOrPullRequest":null}},"errors":[{"type":"NOT_FOUND","message":"Could not resolve to an issue or pull request with the number of 42."}]}'
GH_STUB_STDOUT="$NOT_FOUND" GH_STUB_RC=1 GH_STUB_STDERR="gh: Could not resolve to an issue or pull request with the number of 42." run_stubbed 42
if [ "$stub_rc" -eq 1 ]; then ok "NOT_FOUND exits 1"; else bad "NOT_FOUND expected exit 1, got $stub_rc"; fi
case "$stub_err" in
  *"no item found"*) ok "NOT_FOUND reports 'no item found'" ;;
  *)                 bad "NOT_FOUND stderr missing 'no item found': '$stub_err'" ;;
esac

# Test 0f — any other gh failure is not "no item found": it exits 2 with gh's own message,
# so a caller can tell a failed lookup from an absent item. gh exits 1 for these, the same
# code as a no-match, which is why the stub does too. Three shapes: a GraphQL rate-limit
# body on stdout, no stdout at all (offline), and an error about a board the token can't
# read when the wanted item isn't in the response.
RATE_LIMITED='{"errors":[{"type":"RATE_LIMITED","code":"graphql_rate_limit","message":"API rate limit already exceeded for user ID 1."}]}'
FORBIDDEN_NO_MATCH='{"data":{"repository":{"issueOrPullRequest":{"projectItems":{"nodes":[null]}}}},"errors":[{"type":"FORBIDDEN","message":"Resource not accessible"}]}'
for body in "$RATE_LIMITED" "" "$FORBIDDEN_NO_MATCH"; do
  GH_STUB_STDOUT="$body" GH_STUB_RC=1 GH_STUB_STDERR="gh: simulated failure" run_stubbed 42
  if [ "$stub_rc" -eq 2 ]; then ok "a non-NOT_FOUND failure exits 2 (body: '${body:0:20}')"
  else bad "expected exit 2, got $stub_rc (body: '${body:0:20}'): $stub_err"; fi
  case "$stub_err" in
    *"no item found"*)      bad "a failed lookup was reported as 'no item found': '$stub_err'" ;;
    *"simulated failure"*)  ok "a non-NOT_FOUND failure leaves gh's own message as the diagnosis" ;;
    *)                      bad "gh's own message was lost: '$stub_err'" ;;
  esac
done

# Test 0g — the wanted item still resolves beside an error about another board, and a null
# element in the list doesn't throw.
FORBIDDEN_WITH_MATCH='{"data":{"repository":{"issueOrPullRequest":{"projectItems":{"nodes":[null,
  {"id":"PVTI_wanted","project":{"number":3,"owner":{"login":"brownm09"}}}
]}}}},"errors":[{"type":"FORBIDDEN","message":"Resource not accessible"}]}'
GH_STUB_STDOUT="$FORBIDDEN_WITH_MATCH" GH_STUB_RC=1 GH_STUB_STDERR="gh: simulated failure" run_stubbed 42
if [ "$stub_rc" -eq 0 ] && [ "$stub_out" = "PVTI_wanted" ]; then
  ok "the wanted item resolves beside an error about another board"
else
  bad "expected PVTI_wanted with exit 0 beside a partial error, got '$stub_out' exit $stub_rc: $stub_err"
fi

# Test 0h — an issue on no board at all, with no errors, is a clean no-match too.
EMPTY_NODES='{"data":{"repository":{"issueOrPullRequest":{"projectItems":{"nodes":[]}}}}}'
GH_STUB_STDOUT="$EMPTY_NODES" GH_STUB_RC=0 GH_STUB_STDERR="" run_stubbed 42
if [ "$stub_rc" -eq 1 ]; then ok "an issue on no board at all exits 1"
else bad "an issue on no board expected exit 1, got $stub_rc"; fi
case "$stub_err" in
  *"no item found"*) ok "an issue on no board reports 'no item found'" ;;
  *)                 bad "an issue on no board stderr missing 'no item found': '$stub_err'" ;;
esac

echo "Tests: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
