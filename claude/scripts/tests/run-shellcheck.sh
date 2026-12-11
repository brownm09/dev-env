#!/usr/bin/env bash
# run-shellcheck.sh — run shellcheck over the repo's shell scripts and hooks.
#
# Blocking gate at --severity=warning, plus the info-level SC2086 (unquoted
# expansion): the tree is clean at both (verified 2026-12-11, shellcheck 0.11.0,
# dev-env#1606), so a new warning or unquoted expansion fails the check. A finding
# that is wrong for its line gets `# shellcheck disable=SCnnnn  # <reason>` above
# that line. The rest of info (mostly SC2015 `A && B || C` idioms in tests) is
# printed advisorily and never blocks.
#
# Skip-if-absent: shellcheck is not installed by default on this machine and
# cannot be installed without elevation (choco needs admin). When it is missing
# the check SKIPS (exit 0) with an install hint rather than failing, so it never
# blocks a PR on a tool the environment lacks. To enable the gate locally:
#   choco install shellcheck      # from an elevated shell, OR
#   download the portable zip from https://github.com/koalaman/shellcheck/releases
#     and put shellcheck(.exe) on PATH (or set SHELLCHECK_BIN to its path).
#
# Run: bash claude/scripts/tests/run-shellcheck.sh
set -u

REPO_ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
cd "$REPO_ROOT" || exit 1

SC="${SHELLCHECK_BIN:-shellcheck}"
if ! command -v "$SC" >/dev/null 2>&1; then
  echo "SKIP: shellcheck not found (set SHELLCHECK_BIN or install: choco install shellcheck)."
  echo "      Portable: https://github.com/koalaman/shellcheck/releases"
  exit 0
fi

# Enumerate shell files: *.sh under scripts/ (+ test dirs) plus #!sh hook files.
mapfile -t FILES < <(
  {
    ls claude/scripts/*.sh claude/scripts/tests/*.sh claude/hooks/tests/*.sh claude/cloud/*.sh 2>/dev/null
    for f in claude/hooks/*; do
      # `.*sh\b` (not `\bsh\b`): the interpreter basename ENDS in sh — matches
      # `#!/bin/sh`, `#!/usr/bin/env bash`, `zsh`. A leading `\b` would miss
      # `bash` (no word boundary inside "bash"), silently skipping bash hooks.
      [ -f "$f" ] && head -1 "$f" | grep -qE '^#!.*sh\b' && echo "$f"
    done
  } | sort -u
)

if [ "${#FILES[@]}" -eq 0 ]; then
  echo "run-shellcheck: no shell files found." >&2
  exit 1
fi

echo "run-shellcheck: scanning ${#FILES[@]} shell files with $("$SC" --version | awk '/version:/{print $2}')."

# Advisory pass (every severity) — informational, never blocks on its own.
echo "--- advisory (all findings; the blocking ones repeat below) ---"
"$SC" --severity=info "${FILES[@]}" || true

# Blocking passes: warning severity and up, then SC2086 alone (shellcheck rates it info).
echo "--- blocking (warning severity, and SC2086) ---"
RC=0
"$SC" --severity=warning "${FILES[@]}" || RC=1
"$SC" --severity=info --include=SC2086 "${FILES[@]}" || RC=1
if [ "$RC" -eq 0 ]; then
  echo "run-shellcheck: PASS (0 warning-or-worse findings, 0 SC2086)."
  exit 0
else
  echo "run-shellcheck: FAIL — the blocking findings above must be fixed, or disabled on their line with a reason." >&2
  exit 1
fi
