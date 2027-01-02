#!/usr/bin/env bash
# test-cases-helper.sh -- _cases.sh must never lose a failure (dev-env#1685).
#
# Required when changing claude/scripts/tests/_cases.sh.
# Run: bash claude/scripts/tests/test-cases-helper.sh
#
# Several self-tests count their results through run_cases, so a case it dropped would turn
# them green. Each check runs it in a subshell, with cases that pass, fail, die or collide
# with its variable names, and reads back the counts and the printed report.
set -u

# shellcheck source=_cases.sh
source "$(dirname "$0")/_cases.sh"

TMPROOT=$(mktemp -d) || { echo "FATAL: mktemp -d failed"; exit 1; }
trap 'rm -rf "$TMPROOT"' EXIT

CHECKS=0; BROKEN=0
check() {
  if [ "$2" = "$3" ]; then echo "  ok: $1"; CHECKS=$((CHECKS + 1))
  else echo "  FAIL: $1 (expected '$3', got '$2')"; BROKEN=$((BROKEN + 1)); fi
}

# Cases for run_cases to run. Two passes and a skip; a failure; two that die; one that
# sets every variable run_cases uses.
good()     { echo good; PASS=$((PASS + 2)); SKIP=$((SKIP + 1)); }
failing()  { echo failing; FAIL=$((FAIL + 1)); }
exits()    { echo exits; PASS=$((PASS + 1)); exit 0; }
unset_var() { echo unset_var; PASS=$((PASS + 1)); echo "$NO_SUCH_VARIABLE"; }
# shellcheck disable=SC2034  # the point is to assign run_cases' names and read none of them
clobbers() { echo clobbers; i=99 dir=/nowhere fn=x next=50 running=0 jobs=0; PASS=$((PASS + 1)); }
slow()     { sleep 1; echo slow; PASS=$((PASS + 1)); }
silent()   { PASS=$((PASS + 1)); }
returns_early() { return 0; }
# Ends only once the line before it has been reported, or after a minute.
waits_for_report() {
  local tries=600
  until [[ "$(<"$TMPROOT/live-report")" == *"exits ended"* ]] || [ "$((tries -= 1))" -eq 0 ]; do sleep 0.1; done
  if [ "$tries" -gt 0 ]; then PASS=$((PASS + 1)); else FAIL=$((FAIL + 1)); fi
}
# Two cases that each end only once the other has started, or after a minute.
meet() {
  local tries=600
  : > "$TMPROOT/met.$1"
  until [ -f "$TMPROOT/met.$2" ] || [ "$((tries -= 1))" -eq 0 ]; do sleep 0.1; done
  if [ "$tries" -gt 0 ]; then PASS=$((PASS + 1)); else FAIL=$((FAIL + 1)); fi
}
meets_b() { meet a b; }
meets_a() { meet b a; }

# result_of <jobs> <case>...: print the report, then the counts the caller ends up with.
result_of() { (PASS=0 FAIL=0 SKIP=0; run_cases "$@" 2>/dev/null; echo "$PASS/$FAIL/$SKIP"); }

check "counts from every case are added up" "$(result_of 2 good good failing)" $'good\ngood\nfailing\n4/1/2'
check "a case that exits is a failure, whatever it counted" \
  "$(result_of 2 exits good)" $'exits\n  FAIL: exits ended before it finished\ngood\n2/1/1'
check "a case that hits an unset variable is a failure" \
  "$(result_of 2 unset_var | tail -n 2)" $'  FAIL: unset_var ended before it finished\n0/1/0'
check "a misspelled case name is a failure" \
  "$(result_of 2 no_such_case good | tail -n 3)" $'  FAIL: no_such_case checked nothing\ngood\n2/1/1'
check "a case that checks nothing is a failure" "$(result_of 2 returns_early)" $'  FAIL: returns_early checked nothing\n0/1/0'
check "a case may reuse run_cases' variable names" "$(result_of 1 clobbers good clobbers)" $'clobbers\ngood\nclobbers\n4/0/1'
check "reports keep list order when a later case finishes first" "$(result_of 4 slow good)" $'slow\ngood\n3/0/1'
check "more cases than jobs all run" \
  "$(result_of 2 silent silent silent silent silent silent silent)" "7/0/0"
check "a caller with no SKIP counter still works" \
  "$(unset SKIP; PASS=0 FAIL=0; run_cases 2 good; echo "$PASS/$FAIL/$SKIP")" $'good\n2/0/1'

# The job limit: each case records how many are running at once.
tracks() {
  : > "$TMPROOT/live.$BASHPID"
  local live=("$TMPROOT"/live.*)
  echo "${#live[@]}" >> "$TMPROOT/peaks"
  sleep 0.3
  rm "$TMPROOT/live.$BASHPID"
  PASS=$((PASS + 1))
}
check "cases under the job limit all pass" "$(result_of 2 tracks tracks tracks tracks tracks)" "5/0/0"
PEAK=0
while read -r n; do [ "$n" -le "$PEAK" ] || PEAK=$n; done < "$TMPROOT/peaks"
check "no more than <jobs> cases run at once (saw $PEAK)" "$([ "$PEAK" -ge 1 ] && [ "$PEAK" -le 2 ] && echo yes)" "yes"
check "cases really overlap" "$(result_of 2 meets_b meets_a)" "2/0/0"

: > "$TMPROOT/live-report"
(PASS=0 FAIL=0; run_cases 2 exits waits_for_report; echo "$PASS/$FAIL") > "$TMPROOT/live-report" 2>&1
check "a dead case is reported while a later one still runs" \
  "$(tail -n 1 "$TMPROOT/live-report")" "1/1"

has_line $'one\ntwo words\nthree' 'two words'; check "has_line finds a whole line" "$?" "0"
has_line $'one\ntwo words\nthree' 'two';       check "has_line refuses part of a line" "$?" "1"
has_line $'one\n\nthree' '';                   check "has_line finds an empty line" "$?" "0"
has_line 'a*c' 'abc';                          check "has_line takes its text literally" "$?" "1"
has_line 'abc' 'a*c';                          check "has_line takes its line literally" "$?" "1"

echo "Tests: $CHECKS passed, $BROKEN failed"
[ "$BROKEN" -eq 0 ]
