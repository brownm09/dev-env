#!/usr/bin/env bash
# test-get-project-item-rate-limit.sh — dev-env#1061: test-get-project-item-live.sh skips,
# not fails, when the GraphQL budget runs out after its preflight, and still fails on a
# real get-project-item.sh regression.
#
# Required when changing claude/scripts/tests/test-get-project-item-live.sh or get-project-item.sh.
# Run: bash claude/scripts/tests/test-get-project-item-rate-limit.sh
#
# Hermetic: it runs test-get-project-item-live.sh with a stub `gh` first on PATH. The stub
# passes `gh auth status` and the preflight query, and answers every item lookup (the
# query naming issueOrPullRequest) the way the case asks: gh's real rate-limit failure,
# or a board with no items, which is what a lookup regression looks like to the test.
set -u

REPO_ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
TARGET="$REPO_ROOT/claude/scripts/tests/test-get-project-item-live.sh"
[ -f "$TARGET" ] || { echo "FATAL: $TARGET not found" >&2; exit 1; }

PASS=0; FAIL=0
ok()  { echo "  ok: $*"; PASS=$((PASS + 1)); }
bad() { echo "  FAIL: $*"; FAIL=$((FAIL + 1)); }

STUB_DIR=$(mktemp -d)
[ -n "$STUB_DIR" ] || { echo "FATAL: mktemp -d gave an empty path" >&2; exit 1; }
trap 'rm -rf "$STUB_DIR"' EXIT
cat > "$STUB_DIR/gh" <<'STUB'
#!/usr/bin/env bash
case "$*" in
  *issueOrPullRequest*)
    if [ "$GH_STUB_MODE" = rate_limited ]; then
      printf '%s' '{"errors":[{"type":"RATE_LIMITED","code":"graphql_rate_limit","message":"API rate limit already exceeded for user ID 1."}]}'
      echo "GraphQL: API rate limit already exceeded for user ID 1." >&2
      exit 1
    fi
    printf '%s' '{"data":{"repository":{"issueOrPullRequest":{"projectItems":{"nodes":[]}}}}}'
    exit 0 ;;
esac
exit 0
STUB
chmod +x "$STUB_DIR/gh"

# Both runs are independent, so they overlap; Git Bash is slow to start processes on a busy
# machine (dev-env#1685).
start_target() {
  PATH="$STUB_DIR:$PATH" GH_STUB_MODE="$1" bash "$TARGET" > "$STUB_DIR/$1.out" 2>&1 &
}
start_target rate_limited; RATE_LIMITED_PID=$!
start_target regression;   REGRESSION_PID=$!

# Case 1 — the budget is gone after the preflight: a SKIP naming the rate limit.
wait "$RATE_LIMITED_PID"; rc=$?; out=$(<"$STUB_DIR/rate_limited.out")
if [ "$rc" -eq 0 ]; then ok "rate limit mid-run exits 0"; else bad "rate limit mid-run exited $rc: $out"; fi
if printf '%s\n' "$out" | grep -q '^SKIP: GraphQL rate limit hit mid-run'; then
  ok "rate limit mid-run prints a SKIP line naming the rate limit"
else
  bad "no SKIP line naming the rate limit: $out"
fi
case "$out" in
  *"FAIL:"*) bad "rate limit mid-run still recorded a FAIL: $out" ;;
  *)         ok "rate limit mid-run records no FAIL" ;;
esac

# Case 2 — a real regression (the known item no longer resolves): still a FAIL.
wait "$REGRESSION_PID"; rc=$?; out=$(<"$STUB_DIR/regression.out")
if [ "$rc" -ne 0 ]; then ok "a lookup regression exits non-zero"; else bad "a lookup regression exited 0: $out"; fi
case "$out" in
  *"FAIL: script exited non-zero resolving known issue"*) ok "a lookup regression is reported as a FAIL" ;;
  *) bad "a lookup regression was not reported as a FAIL: $out" ;;
esac
if printf '%s\n' "$out" | grep -q '^SKIP:'; then bad "a lookup regression was skipped: $out"
else ok "a lookup regression is not skipped"; fi

echo "Tests: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
