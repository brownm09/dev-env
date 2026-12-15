#!/usr/bin/env bash
# _cases.sh -- sourced by the bash self-tests; not itself a test.
#
# Git Bash emulates fork, so each command a test launches is slow on Windows and several
# times slower on a busy machine (dev-env#1685). Two helpers: run_cases overlaps a file's
# independent cases, and has_line checks output without launching grep. Needs bash 5.1.

# run_cases <jobs> <function>...: run each function in its own subshell, at most <jobs> at
# a time. Each case's output is printed whole, in list order, as soon as every case before
# it has finished, so if the runner kills a hung file the report stops at the first case
# that hadn't finished. The PASS, FAIL and SKIP counts a case leaves are added to the caller's.
#
# Two kinds of case are reported as a failure, so a case can't vanish from the result: one
# that ends early (an `exit`, a `set -u` error) and records no counts, and one that counts
# nothing, such as a misspelled name. The counts go through descriptor 9, opened before the
# case runs, because a case shares this function's variable names and one that loops on `i`
# would otherwise change where they are written. A case can't pass variables to another
# case, and the caller must set TMPROOT to a directory it removes.
run_cases() {
  local jobs=$1 dir fn pid i=0 running=0 next=0
  shift
  local names=("$@")
  local -A index_of=() finished=()
  dir=$(mktemp -d "$TMPROOT/cases.XXXXXX") || { echo "FATAL: run_cases got no temp directory"; exit 1; }
  for fn in "${names[@]}"; do
    if [ "$running" -ge "$jobs" ]; then _finish_one; fi
    (
      PASS=0 FAIL=0 SKIP=0
      "$fn"
      echo "$PASS $FAIL $SKIP" >&9
    ) > "$dir/$i.out" 2>&1 9> "$dir/$i.counts" &
    index_of[$!]=$i
    running=$((running + 1))
    i=$((i + 1))
  done
  while [ "$running" -gt 0 ]; do _finish_one; done
}

# _finish_one: wait for one case to end, then report every case that is next in line. Reads
# and sets run_cases' own variables. If bash has no case left to wait for, all have ended.
_finish_one() {
  local n
  if wait -n -p pid "${!index_of[@]}" || [ -n "${pid:-}" ]; then
    finished[${index_of[$pid]}]=1
    unset "index_of[$pid]"
    running=$((running - 1))
  else
    for ((n = 0; n < i; n++)); do finished[$n]=1; done
    running=0
  fi
  while [ -n "${finished[$next]:-}" ]; do _report_case "$dir" "$next" "${names[$next]}"; next=$((next + 1)); done
}

# _report_case <dir> <index> <name>: print one finished case and add up its counts.
_report_case() {
  local pass fail skip lines
  mapfile -t lines < "$1/$2.out"
  [ "${#lines[@]}" -eq 0 ] || printf '%s\n' "${lines[@]}"
  if [ ! -s "$1/$2.counts" ]; then
    echo "  FAIL: $3 ended before it finished"
    FAIL=$((FAIL + 1))
    return
  fi
  read -r pass fail skip < "$1/$2.counts"
  if [ "$((pass + fail + skip))" -eq 0 ]; then
    echo "  FAIL: $3 checked nothing"
    fail=1
  fi
  PASS=$((PASS + pass)) FAIL=$((FAIL + fail)) SKIP=$((${SKIP:-0} + skip))
}

# has_line <text> <line>: true if <line> is a whole line of <text>.
has_line() { [[ $'\n'"$1"$'\n' == *$'\n'"$2"$'\n'* ]]; }
