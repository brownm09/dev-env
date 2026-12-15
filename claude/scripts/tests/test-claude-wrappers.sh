#!/usr/bin/env bash
# test-claude-wrappers.sh -- runs bin/claude and bin/claude.cmd against fixture
# install directories and asserts which claude.exe each one starts (dev-env#1142).
#
# Hermetic: LOCALAPPDATA points at a temp directory, and no real claude.exe runs, so
# no tokens are spent. The bash fixtures are shell scripts named claude.exe. A batch
# file can only start a real executable, so the cmd.exe fixtures are copies of
# cmd.exe, and probe.cmd makes the copy report its own path through %CMDCMDLINE%.
# The cmd.exe half is skipped where there is no cmd.exe; a skip is counted, not passed.
#
# Cases run four at a time, and paths and output are handled in bash rather than through
# cygpath, tr, sed and grep. Those helpers were a large part of the processes this file
# started, which ran it past the runner's limit on a busy machine (dev-env#1685).
#
# Run: bash claude/scripts/tests/test-claude-wrappers.sh
set -u

REPO_ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
# shellcheck source=_cases.sh
source "$REPO_ROOT/claude/scripts/tests/_cases.sh"
WRAPPER="$REPO_ROOT/bin/claude"
WRAPPER_CMD="$REPO_ROOT/bin/claude.cmd"
CURRENT="Claude-Data/claude_pzs8sxrjxfjjc/claude-code"
OLDER="Packages/Claude_pzs8sxrjxfjjc/LocalCache/Roaming/Claude/claude-code"

PASS=0; FAIL=0; SKIP=0
ok()   { echo "  ok: $*"; PASS=$((PASS + 1)); }
bad()  { echo "  FAIL: $*"; FAIL=$((FAIL + 1)); }
skip() { echo "  skipped: $*"; SKIP=$((SKIP + 1)); }

TMPROOT=$(mktemp -d) || { echo "FATAL: mktemp -d failed"; exit 1; }
trap 'rm -rf "$TMPROOT"' EXIT

# new_root: set root to a fresh LOCALAPPDATA with nothing installed, named after the case.
new_root() { root="$TMPROOT/${FUNCNAME[1]}"; mkdir -p "$root/bash" "$root/cmd"; }

# The fixture binary in both forms. Every plant links to these rather than making its own.
FAKE_SH="$TMPROOT/fake-claude.sh"
cat > "$FAKE_SH" <<'FAKE'
#!/usr/bin/env bash
echo "STARTED $0"
for arg in "$@"; do echo "ARG=$arg"; done
if [ -n "${FAKE_READ_STDIN:-}" ]; then echo "STDIN=$(cat)"; fi
if [ -n "${FAKE_DUMP_ENV:-}" ]; then env | cut -d= -f1 | LC_ALL=C sort; fi
exit "${FAKE_EXIT:-0}"
FAKE
chmod +x "$FAKE_SH"

HAS_CMD=false
if command -v cmd.exe >/dev/null 2>&1 && command -v cygpath >/dev/null 2>&1; then
  HAS_CMD=true
  FAKE_CMD="$TMPROOT/fake-cmd.exe"
  cp "$(cygpath -u "${COMSPEC:-C:/Windows/System32/cmd.exe}")" "$FAKE_CMD"
  TMPROOT_WIN=$(cygpath -w "$TMPROOT")
  WRAPPER_CMD_WIN=$(cygpath -w "$WRAPPER_CMD")
  PROBE_DIR="$TMPROOT/probe"
  mkdir -p "$PROBE_DIR"
  printf '@echo STARTED %%CMDCMDLINE%%\r\n@echo FIRST=%%~1\r\n@exit /b %%PROBE_EXIT%%\r\n' > "$PROBE_DIR/probe.cmd"
fi

# to_win <path under TMPROOT>: set WIN to its Windows form.
to_win() { WIN="$TMPROOT_WIN${1#"$TMPROOT"}"; WIN=${WIN//\//\\}; }

# link_or_copy <from> <to>: a hard link, or a copy where the filesystem has none.
link_or_copy() { ln "$1" "$2" 2>/dev/null || cp "$1" "$2"; }

# plant <root> <path under root>: install a fixture binary in both forms, each in its
# own tree under the root, because one file can't be both a script and a real executable.
plant() {
  mkdir -p "$1/bash/$2" "$1/cmd/$2"
  link_or_copy "$FAKE_SH" "$1/bash/$2/claude.exe"
  if [ "$HAS_CMD" = true ]; then link_or_copy "$FAKE_CMD" "$1/cmd/$2/claude.exe"; fi
}

# run_bash <root> [args...]: run bin/claude with LOCALAPPDATA at the root's bash tree.
run_bash() {
  local root="$1"; shift
  LOCALAPPDATA="$root/bash" bash "$WRAPPER" "$@" 2>"$root/stderr"
}

# run_cmd <root> [args...]: run bin/claude.cmd with LOCALAPPDATA at the root's cmd tree.
# The default arguments make the fixture copy of cmd.exe run probe.cmd.
run_cmd() {
  local root="$1" WIN; shift
  if [ "$#" -eq 0 ]; then to_win "$PROBE_DIR/probe.cmd"; set -- /c "$WIN"; fi
  to_win "$root/cmd"
  LOCALAPPDATA="$WIN" MSYS_NO_PATHCONV=1 cmd.exe /c "$WRAPPER_CMD_WIN" "$@" 2>"$root/stderr"
}

# flatten <text>: set FLAT to the text with each run of slashes, in either style, made one
# forward slash, because the paths below come back in mixed styles.
flatten() {
  FLAT=${1//\\//}
  while [[ "$FLAT" == *//* ]]; do FLAT=${FLAT//\/\///}; done
}

# expect_pick <description> <root> <path that must have started>
expect_pick() {
  local desc="$1" root="$2" want="$3/claude.exe" out rc FLAT
  out=$(run_bash "$root"); rc=$?
  flatten "$out"
  if [ "$rc" -eq 0 ] && [[ "$FLAT" == *"$want"* ]]; then
    ok "bash: $desc"
  else
    bad "bash: $desc (rc=$rc, wanted $want, got: $out)"
  fi
  if [ "$HAS_CMD" != true ]; then
    skip "cmd: $desc (no cmd.exe here)"
    return
  fi
  out=$(run_cmd "$root"); rc=$?
  flatten "$out"
  if [ "$rc" -eq 0 ] && [[ "$FLAT" == *"$want"* ]]; then
    ok "cmd: $desc"
  else
    bad "cmd: $desc (rc=$rc, wanted $want, got: $out)"
  fi
}

echo "Which binary each layout resolves to"

current_hash() {
  new_root; plant "$root" "$CURRENT/2.1.317/a33aa5518497"
  expect_pick "current location, hash layout" "$root" "$CURRENT/2.1.317/a33aa5518497"
}
current_flat() {
  new_root; plant "$root" "$CURRENT/2.1.200"
  expect_pick "current location, flat layout" "$root" "$CURRENT/2.1.200"
}
older_flat() {
  new_root; plant "$root" "$OLDER/2.1.170"
  expect_pick "older location, flat layout" "$root" "$OLDER/2.1.170"
}
older_hash() {
  new_root; plant "$root" "$OLDER/2.1.295/d2e29494ec83"
  expect_pick "older location, hash layout" "$root" "$OLDER/2.1.295/d2e29494ec83"
}
numeric_sort() {
  new_root
  plant "$root" "$CURRENT/2.1.99/zzzz"
  plant "$root" "$CURRENT/2.1.170/aaaa"
  expect_pick "numeric sort: 2.1.170 beats 2.1.99, whatever the hash names" "$root" "$CURRENT/2.1.170/aaaa"
}
newer_hash_over_flat() {
  new_root
  plant "$root" "$CURRENT/2.1.99"
  plant "$root" "$CURRENT/2.1.170/aaaa"
  expect_pick "newer version in the hash layout beats older flat" "$root" "$CURRENT/2.1.170/aaaa"
}
newer_flat_over_hash() {
  new_root
  plant "$root" "$CURRENT/2.1.99/zzzz"
  plant "$root" "$CURRENT/2.1.170"
  expect_pick "newer flat version beats older in the hash layout" "$root" "$CURRENT/2.1.170"
}
current_over_older() {
  new_root
  plant "$root" "$CURRENT/2.1.300"
  plant "$root" "$OLDER/2.1.999"
  expect_pick "current location wins even over a higher version in the older one" "$root" "$CURRENT/2.1.300"
}
falls_back() {
  new_root
  plant "$root" "$OLDER/2.1.170"
  mkdir -p "$root/bash/$CURRENT/2.1.317/a33aa5518497" "$root/cmd/$CURRENT/2.1.317/a33aa5518497"
  expect_pick "falls back when the current location holds no binary" "$root" "$OLDER/2.1.170"
}
skips_empty_version() {
  new_root
  plant "$root" "$CURRENT/2.1.309/9078b9c1d466"
  mkdir -p "$root/bash/$CURRENT/2.1.317/a33aa5518497" "$root/cmd/$CURRENT/2.1.317/a33aa5518497"
  expect_pick "skips a newer version directory with no binary yet" "$root" "$CURRENT/2.1.309/9078b9c1d466"
}
ignores_non_versions() {
  new_root
  plant "$root" "$CURRENT/2.1.309"
  plant "$root" "$CURRENT/temp"
  plant "$root" "$CURRENT/9.9.9-staging"
  expect_pick "ignores directories that aren't versions" "$root" "$CURRENT/2.1.309"
}

run_cases 4 current_hash current_flat older_flat older_hash numeric_sort newer_hash_over_flat \
  newer_flat_over_hash current_over_older falls_back skips_empty_version ignores_non_versions

echo "Nothing installed"

nothing_bash() {
  local out rc err
  new_root
  out=$(run_bash "$root"); rc=$?
  err=$(<"$root/stderr")
  if [ "$rc" -eq 1 ] && [ -z "$out" ]; then ok "bash: exit 1 with nothing on stdout"; else bad "bash: rc=$rc out=$out"; fi
  case "$err" in
    *"could not find Claude Code binary"*"$CURRENT"*"$OLDER"*) ok "bash: stderr names both locations" ;;
    *) bad "bash: stderr was: $err" ;;
  esac
}
nothing_cmd() {
  local out rc FLAT
  if [ "$HAS_CMD" != true ]; then skip "cmd: nothing installed (no cmd.exe here)"; return; fi
  new_root
  out=$(run_cmd "$root"); rc=$?
  flatten "$(<"$root/stderr")"
  if [ "$rc" -eq 1 ] && [ -z "$out" ]; then ok "cmd: exit 1 with nothing on stdout"; else bad "cmd: rc=$rc out=$out"; fi
  case "$FLAT" in
    *"could not find Claude Code binary"*"$CURRENT"*"$OLDER"*) ok "cmd: stderr names both locations" ;;
    *) bad "cmd: stderr was: $FLAT" ;;
  esac
}

run_cases 4 nothing_bash nothing_cmd

echo "The wrapper only finds and runs the binary"

INSTALLED="$CURRENT/2.1.317/a33aa5518497"

bash_arguments() {
  local out rc
  new_root; plant "$root" "$INSTALLED"
  out=$(run_bash "$root" "two words" 'wow!' ''); rc=$?
  if has_line "$out" 'ARG=two words' && has_line "$out" 'ARG=wow!' && has_line "$out" 'ARG='; then
    ok "bash: arguments arrive intact"
  else
    bad "bash: arguments (rc=$rc): $out"
  fi
}
bash_exit_code() {
  local rc
  new_root; plant "$root" "$INSTALLED"
  FAKE_EXIT=7 run_bash "$root" >/dev/null; rc=$?
  if [ "$rc" -eq 7 ]; then ok "bash: binary's exit code comes back"; else bad "bash: exit code was $rc, wanted 7"; fi
}
bash_stdin() {
  local out rc
  new_root; plant "$root" "$INSTALLED"
  out=$(echo piped | FAKE_READ_STDIN=1 run_bash "$root"); rc=$?
  if has_line "$out" 'STDIN=piped'; then ok "bash: binary gets the caller's stdin"; else bad "bash: stdin (rc=$rc): $out"; fi
}
# The environment is what authentication reads, so the binary must see the same
# variable names as when it's started directly.
bash_environment() {
  local direct wrapped
  new_root; plant "$root" "$INSTALLED"
  direct=$(LOCALAPPDATA="$root/bash" FAKE_DUMP_ENV=1 bash "$root/bash/$INSTALLED/claude.exe" | grep -v '^STARTED\|^_$')
  wrapped=$(FAKE_DUMP_ENV=1 run_bash "$root" | grep -v '^STARTED\|^_$')
  if [ -n "$direct" ] && [ "$direct" = "$wrapped" ]; then
    ok "bash: binary sees the same environment variable names as when started directly"
  else
    bad "bash: environment differs: $(diff <(printf '%s\n' "$direct") <(printf '%s\n' "$wrapped"))"
  fi
}

cmd_arguments() {
  local out rc WIN
  new_root; plant "$root" "$INSTALLED"
  to_win "$PROBE_DIR/probe.cmd"
  out=$(run_cmd "$root" /c "$WIN" "two words"); rc=$?
  if has_line "${out//$'\r'/}" 'FIRST=two words'; then
    ok "cmd: arguments arrive intact"
  else
    bad "cmd: arguments (rc=$rc): $out"
  fi
}
cmd_exclamation() {
  local out rc
  new_root; plant "$root" "$INSTALLED"
  out=$(run_cmd "$root" /c "echo wow!"); rc=$?
  if has_line "${out//$'\r'/}" 'wow!'; then
    ok "cmd: a ! in the arguments survives"
  else
    bad "cmd: ! in arguments (rc=$rc): $out"
  fi
}
cmd_exit_code() {
  local rc
  new_root; plant "$root" "$INSTALLED"
  PROBE_EXIT=7 run_cmd "$root" >/dev/null; rc=$?
  if [ "$rc" -eq 7 ]; then ok "cmd: binary's exit code comes back"; else bad "cmd: exit code was $rc, wanted 7"; fi
}
# Same check as bash: `set` from the binary, against what it prints started directly.
cmd_environment() {
  local direct wrapped set_cmd exe WIN
  names() { tr -d '\r' | cut -d= -f1 | LC_ALL=C sort; }
  new_root; plant "$root" "$INSTALLED"
  printf '@set\r\n' > "$root/set.cmd"
  to_win "$root/set.cmd"; set_cmd=$WIN
  to_win "$root/cmd/$INSTALLED/claude.exe"; exe=$WIN
  to_win "$root/cmd"
  direct=$(LOCALAPPDATA="$WIN" MSYS_NO_PATHCONV=1 cmd.exe /c "$exe" /c "$set_cmd" | names)
  wrapped=$(run_cmd "$root" /c "$set_cmd" | names)
  if [ -n "$direct" ] && [ "$direct" = "$wrapped" ]; then
    ok "cmd: binary sees the same environment variable names as when started directly"
  else
    bad "cmd: environment differs: $(diff <(printf '%s\n' "$direct") <(printf '%s\n' "$wrapped"))"
  fi
}

if [ "$HAS_CMD" = true ]; then
  run_cases 4 bash_arguments bash_exit_code bash_stdin bash_environment \
    cmd_arguments cmd_exclamation cmd_exit_code cmd_environment
else
  run_cases 4 bash_arguments bash_exit_code bash_stdin bash_environment
  skip "cmd: pass-through (no cmd.exe here)"
fi

echo "Line endings"

# cmd.exe can miss a label in an LF-only batch file, and a CRLF shebang breaks bash.
# Count bytes with tr, because Git Bash's grep strips CRs before matching and can't
# see them at all.
count_bytes() { tr -cd "$1" < "$2" | wc -c; }
cmd_lf=$(count_bytes '\n' "$WRAPPER_CMD"); cmd_cr=$(count_bytes '\r' "$WRAPPER_CMD")
if [ "$cmd_lf" -gt 0 ] && [ "$cmd_cr" -eq "$cmd_lf" ]; then
  ok "claude.cmd is CRLF"
else
  bad "claude.cmd has $cmd_cr CRs for $cmd_lf line feeds"
fi
sh_lf=$(count_bytes '\n' "$WRAPPER"); sh_cr=$(count_bytes '\r' "$WRAPPER")
if [ "$sh_lf" -gt 0 ] && [ "$sh_cr" -eq 0 ]; then
  ok "bin/claude is LF"
else
  bad "bin/claude has $sh_cr CRs for $sh_lf line feeds"
fi

echo ""
echo "Results: $PASS passed, $SKIP skipped, $FAIL failed"
[ "$FAIL" -eq 0 ]
