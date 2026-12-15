#!/usr/bin/env bash
# _cases.sh -- sourced by the bash self-tests; not itself a test.
#
# Git Bash emulates fork, so each command a test launches is slow on Windows and several
# times slower on a busy machine (dev-env#1685). Two helpers: run_cases overlaps a file's
# independent cases, and has_line checks output without launching grep.

# run_cases <jobs> <function>...: run each function in its own subshell, at most <jobs> at
# a time. Each case's output is printed whole, in list order, as soon as every case before
# it has finished. The PASS, FAIL and SKIP counts a case leaves are added to the caller's.
#
# A case that ends early (an `exit`, a `set -u` error) records no counts and is reported as
# a failure, so a case can't vanish from the result. The counts go through descriptor 9,
# opened before the case runs, because a case shares this function's variable names and one
# that loops on `i` would otherwise change where they are written. A case can't pass
# variables to another case, and the caller must set TMPROOT to a directory it removes.
run_cases() {
  local jobs=$1 dir fn i=0 running=0 next=0
  shift
  local names=("$@")
  dir=$(mktemp -d "$TMPROOT/cases.XXXXXX") || { echo "FATAL: run_cases got no temp directory"; exit 1; }
  for fn in "${names[@]}"; do
    if [ "$running" -ge "$jobs" ]; then
      wait -n
      running=$((running - 1))
      while [ -s "$dir/$next.counts" ]; do _report_case "$dir" "$next" "${names[$next]}"; next=$((next + 1)); done
    fi
    (
      PASS=0 FAIL=0 SKIP=0
      "$fn"
      echo "$PASS $FAIL $SKIP" >&9
    ) > "$dir/$i.out" 2>&1 9> "$dir/$i.counts" &
    running=$((running + 1))
    i=$((i + 1))
  done
  wait
  while [ "$next" -lt "$i" ]; do _report_case "$dir" "$next" "${names[$next]}"; next=$((next + 1)); done
}

# _report_case <dir> <index> <name>: print one finished case and add up its counts.
_report_case() {
  local pass fail skip lines
  mapfile -t lines < "$1/$2.out"
  [ "${#lines[@]}" -eq 0 ] || printf '%s\n' "${lines[@]}"
  if [ -s "$1/$2.counts" ]; then
    read -r pass fail skip < "$1/$2.counts"
    PASS=$((PASS + pass)) FAIL=$((FAIL + fail)) SKIP=$((${SKIP:-0} + skip))
  else
    echo "  FAIL: $3 ended before it finished"
    FAIL=$((FAIL + 1))
  fi
}

# has_line <text> <line>: true if <line> is a whole line of <text>.
has_line() { [[ $'\n'"$1"$'\n' == *$'\n'"$2"$'\n'* ]]; }
