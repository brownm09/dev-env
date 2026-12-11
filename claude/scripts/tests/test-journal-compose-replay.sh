#!/usr/bin/env bash
# Self-test for claude/scripts/journal-compose-replay.sh (dev-env#890).
#
# Drives the REAL script against throwaway fixture repos built with mktemp -d.
# No network, no auth, no `gh`: origin/main is faked with `git update-ref
# refs/remotes/origin/main`, which is all the script actually reads.
#
# Each fixture reproduces the state Step 10.5 hands the script: a draft branch tip
# ($PREV), an origin/main that advanced independently since the merge base, and a
# worktree already switched onto a fresh recovery branch cut from origin/main.
#
# The regression this exists for is fixture A's README.md and fixture B's
# sessions/proj/README.md: before dev-env#890, BOTH replayed as a bare
# `git checkout $PREV -- <path>`, silently discarding whatever origin/main had
# added there (the 2026-07-20 journal's entry rows, in the real incident).
#
# Portable to Git Bash on Windows and Linux CI. Run from anywhere:
#   bash claude/scripts/tests/test-journal-compose-replay.sh

set -uo pipefail

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
SCRIPT="$SCRIPT_DIR/../journal-compose-replay.sh"

PASS=0
FAIL=0
ok()  { echo "  ok: $*"; PASS=$((PASS + 1)); }
bad() { echo "  FAIL: $*"; FAIL=$((FAIL + 1)); }

echo "Testing $SCRIPT"
[ -f "$SCRIPT" ] || { echo "FATAL: script not found at $SCRIPT"; exit 1; }

TMPDIRS=()
cleanup() { for d in ${TMPDIRS+"${TMPDIRS[@]}"}; do rm -rf "$d"; done; }
trap cleanup EXIT

# Read one `KEY=value` line out of the script's stdout.
field() { printf '%s\n' "$1" | sed -n "s/^$2=//p"; }

# Assert helpers -------------------------------------------------------------
eq()       { [ "$2" = "$3" ] && ok "$1" || bad "$1 (expected '$3', got '$2')"; }
contains() { case "$2" in *"$3"*) ok "$1";; *) bad "$1 (expected '$3' within '$2')";; esac; }
missing()  { case "$2" in *"$3"*) bad "$1 ('$3' unexpectedly present in '$2')";; *) ok "$1";; esac; }
has_file() { [ -e "$1/$2" ] && ok "$3" || bad "$3 ($2 should exist)"; }
no_file()  { [ -e "$1/$2" ] && bad "$3 ($2 should be gone)" || ok "$3"; }
file_has() { grep -qF -- "$3" "$1/$2" && ok "$4" || bad "$4 ($2 should contain '$3')"; }
file_hasnt() { grep -qF -- "$3" "$1/$2" && bad "$4 ($2 should not contain '$3')" || ok "$4"; }

# No conflict markers may ever reach the work tree: `merge-file -p` writes to
# stdout and the result is only moved into place on a clean merge.
no_markers() {
  local wt=$1 label=$2 hits
  hits=$(grep -rlE '^(<<<<<<<|>>>>>>>)' "$wt" --exclude-dir=.git 2>/dev/null)
  [ -z "$hits" ] && ok "$label" || bad "$label (conflict markers in: $hits)"
}

# Sets WT rather than printing it: called as `WT=$(new_repo)`, the TMPDIRS append
# below would run in a subshell and the EXIT trap would never remove the repo.
new_repo() {
  local root wt
  root=$(mktemp -d) || exit 1
  TMPDIRS+=("$root")
  wt="$root/wt"
  git init -q -b work "$wt" || exit 1
  git -C "$wt" config user.email "test@example.com"
  git -C "$wt" config user.name  "Replay Test"
  # Pin the CRLF hazard on every platform, not just Windows: with autocrlf the
  # checked-out file is CRLF while `git show` emits the LF blob, so a 3-way merge
  # that mixes work-tree content with blob content sees every line as changed and
  # a trivially disjoint merge conflicts. The script reads all three sides as
  # blobs; this config is what makes the test able to tell.
  git -C "$wt" config core.autocrlf true
  WT=$wt
}

commit_all() { git -C "$1" add -A && git -C "$1" commit -q -m "$2"; }

# ---------------------------------------------------------------------------
# Fixture A — every path resolves mechanically (expect exit 0)
# ---------------------------------------------------------------------------
echo
echo "Fixture A: safe replay, disjoint 3-way merge, deletions, shard restore"

new_repo
mkdir -p "$WT/sessions/proj" "$WT/sessions/other/open-prs"

# A 40-line README whose two edited regions are far apart, so the draft's and
# main's edits merge cleanly.
{ echo "# Journal index"; echo; echo "## TOP"; echo "TOP-base"; echo
  for i in $(seq 1 30); do echo "filler line $i"; done
  echo; echo "## BOTTOM"; echo "BOTTOM-base"; } > "$WT/README.md"
echo "only-draft base" > "$WT/sessions/proj/only-draft.md"
echo "stub content"    > "$WT/sessions/proj/consumed-stub.md"
echo "doomed"          > "$WT/sessions/proj/both-deleted.md"
commit_all "$WT" base
BASE=$(git -C "$WT" rev-parse HEAD)

# Draft side: edits TOP, modifies/adds/deletes under sessions/proj/, and creates a
# shard under a project OUTSIDE the replay pathspec (the dev-env#787 shape).
git -C "$WT" checkout -q -b draftside
sed -i 's/^TOP-base$/TOP-draft-edit/' "$WT/README.md"
echo "only-draft CHANGED" > "$WT/sessions/proj/only-draft.md"
echo "composed journal"   > "$WT/sessions/proj/new-journal.md"
rm "$WT/sessions/proj/consumed-stub.md" "$WT/sessions/proj/both-deleted.md"
echo '{"pr":55}' > "$WT/sessions/other/open-prs/55.json"
commit_all "$WT" draft
PREV=$(git -C "$WT" rev-parse HEAD)

# origin/main side: edits BOTTOM only, and independently deletes both-deleted.md.
git -C "$WT" checkout -q -b mainside "$BASE"
sed -i 's/^BOTTOM-base$/BOTTOM-main-edit/' "$WT/README.md"
rm "$WT/sessions/proj/both-deleted.md"
commit_all "$WT" main
git -C "$WT" update-ref refs/remotes/origin/main HEAD

# The state Step 10.5 hands the script: recovery branch cut from origin/main.
git -C "$WT" checkout -q -b compose origin/main

OUT=$(bash "$SCRIPT" "$WT" "$PREV" "sessions/proj/" README.md 2>&1)
RC=$?

eq "exit 0 when every path resolves" "$RC" "0"
# 2 uncontested A|M checkouts + 1 uncontested D removal; the both-sides-deleted
# path is a no-op, not a replay, so it is deliberately not counted.
eq "REPLAY_SAFE counts the uncontested paths" "$(field "$OUT" REPLAY_SAFE)" "3"
eq "BOTH_CHANGED lists only the contested README" "$(field "$OUT" BOTH_CHANGED)" "README.md"
eq "AUTO_MERGED lists the cleanly merged README" "$(field "$OUT" AUTO_MERGED)" "README.md"
eq "MANUAL_RECONCILE empty" "$(field "$OUT" MANUAL_RECONCILE)" "none"

# 1. M, main untouched -> draft content wins (the common path, unchanged).
file_has "$WT" "sessions/proj/only-draft.md" "only-draft CHANGED" \
  "1. M with main untouched replays from \$PREV"
# 2. A, main untouched -> added.
has_file "$WT" "sessions/proj/new-journal.md" "2. A with main untouched is added"
# 3. M on both sides, disjoint -> auto-merged, BOTH edits survive.
file_has "$WT" README.md "TOP-draft-edit"  "3a. auto-merge keeps the draft's edit"
file_has "$WT" README.md "BOTTOM-main-edit" \
  "3b. auto-merge keeps origin/main's edit (the dev-env#890 regression)"
# 6. D, main untouched -> removed.
no_file "$WT" "sessions/proj/consumed-stub.md" "6. D with main untouched is removed"
# 7. D on both sides -> no-op, no error.
no_file "$WT" "sessions/proj/both-deleted.md" "7. D on both sides is a clean no-op"
# 9a. Shard present only on $PREV -> restored.
eq "9a. shard main never had is restored" \
  "$(field "$OUT" SHARD_INTEGRITY_RESTORED)" "sessions/other/open-prs/55.json"
has_file "$WT" "sessions/other/open-prs/55.json" "9a. restored shard is on disk"
eq "9a. nothing skipped" "$(field "$OUT" SHARD_RESTORE_SKIPPED)" "none"
# 10. No conflict markers anywhere.
no_markers "$WT" "10. fixture A leaves no conflict markers"

# Everything the script touched must be staged, so the caller's commit picks it up.
UNSTAGED=$(git -C "$WT" diff --name-only)
eq "all replayed changes are staged" "${UNSTAGED:-none}" "none"

# ---------------------------------------------------------------------------
# Fixture B — contested paths stop the recovery (expect exit 2)
# ---------------------------------------------------------------------------
echo
echo "Fixture B: overlapping merge, add/add, delete/modify, shard main deleted"

new_repo
mkdir -p "$WT/sessions/proj" "$WT/sessions/other/open-prs"

# The real dev-env#890 shape: a reverse-chronological entry table both composes
# insert a row at the head of.
{ echo "# Project journal"; echo; echo "| Date | Entry |"; echo "|---|---|";
  echo "| 2026-07-19 | earlier |"; } > "$WT/sessions/proj/README.md"
echo "main will edit this" > "$WT/sessions/proj/edited-by-main.md"
echo '{"pr":77}'           > "$WT/sessions/other/open-prs/77.json"
commit_all "$WT" base
BASE=$(git -C "$WT" rev-parse HEAD)

git -C "$WT" checkout -q -b draftside
sed -i 's/^|---|---|$/|---|---|\n| 2026-07-21 | draft row |/' "$WT/sessions/proj/README.md"
echo "draft version of the composed journal" > "$WT/sessions/proj/2026-07-21-slug.md"
rm "$WT/sessions/proj/edited-by-main.md"
commit_all "$WT" draft
PREV=$(git -C "$WT" rev-parse HEAD)

git -C "$WT" checkout -q -b mainside "$BASE"
sed -i 's/^|---|---|$/|---|---|\n| 2026-07-20 | main row |/' "$WT/sessions/proj/README.md"
echo "main version of the composed journal" > "$WT/sessions/proj/2026-07-21-slug.md"
echo "main edited it" > "$WT/sessions/proj/edited-by-main.md"
rm "$WT/sessions/other/open-prs/77.json"
commit_all "$WT" main
git -C "$WT" update-ref refs/remotes/origin/main HEAD

git -C "$WT" checkout -q -b compose origin/main

OUT=$(bash "$SCRIPT" "$WT" "$PREV" "sessions/proj/" README.md 2>&1)
RC=$?

eq "exit 2 when a path needs manual reconciliation" "$RC" "2"
MAN=$(field "$OUT" MANUAL_RECONCILE)

# 4. M on both sides, overlapping -> not merged, main's content intact.
contains "4a. overlapping M is listed for manual reconciliation" "$MAN" "sessions/proj/README.md"
file_has "$WT" "sessions/proj/README.md" "| 2026-07-20 | main row |" \
  "4b. origin/main's row survives (the dev-env#890 regression)"
file_hasnt "$WT" "sessions/proj/README.md" "draft row" \
  "4c. the draft's row is not force-applied over main's"
# 4d. A newest-first table is not a shape the README resolver knows (dev-env#1598).
eq "4d. an unrecognized README shape is not auto-resolved" "$(field "$OUT" README_RESOLVED)" "none"
contains "4e. the refusal is named" "$OUT" "README_NOTE: sessions/proj/README.md: not resolved (exit 3)"
# 5. A on both sides -> no merge attempted (no common ancestor), main's copy kept.
contains "5a. add/add is listed for manual reconciliation" "$MAN" "sessions/proj/2026-07-21-slug.md"
file_has "$WT" "sessions/proj/2026-07-21-slug.md" "main version" \
  "5b. add/add leaves origin/main's file untouched"
missing "5c. add/add is never auto-merged" "$(field "$OUT" AUTO_MERGED)" "2026-07-21-slug"
# 8. D on draft, M on main -> not deleted.
contains "8a. delete/modify is listed for manual reconciliation" "$MAN" "sessions/proj/edited-by-main.md"
file_has "$WT" "sessions/proj/edited-by-main.md" "main edited it" \
  "8b. delete/modify does not blind-delete main's edit"
# 9b. Shard origin/main deleted is NOT resurrected.
eq "9b. shard main deleted is skipped, not restored" \
  "$(field "$OUT" SHARD_RESTORE_SKIPPED)" "sessions/other/open-prs/77.json"
no_file "$WT" "sessions/other/open-prs/77.json" "9b. skipped shard stays deleted"
eq "9b. nothing restored" "$(field "$OUT" SHARD_INTEGRITY_RESTORED)" "none"
# 10. No conflict markers anywhere.
no_markers "$WT" "10. fixture B leaves no conflict markers"

# ---------------------------------------------------------------------------
# Fixture D — the skill's own pathspecs keep shards of stub-less projects (#1109)
# ---------------------------------------------------------------------------
# Step 10.5 deletes the draft branch after the replay, so anything outside the
# pathspecs it passes is lost. Tile shards are filed under the tile's TARGET
# project (ADR-118), which may have no stubs that day. The 2026-10-12 compose lost
# sessions/tech-leadership-reference/tiles/53.json exactly this way. The pathspecs
# are read from SKILL.md itself, so this fails if either call narrows them again.
echo
echo "Fixture D: SKILL.md pathspecs replay shards under a project with no stubs"

SKILL="$SCRIPT_DIR/../../skills/journal-compose/SKILL.md"
# A call is its first line plus every backslash-continued line; keep what follows "$PREV".
mapfile -t CALLS < <(awk '
  { sub(/\r$/, "") }
  /journal-compose-replay\.sh "\$WT" "\$PREV"/ {
    buf = $0
    while (buf ~ /\\$/ && (getline line) > 0) {
      sub(/\r$/, "", line); sub(/\\$/, "", buf); buf = buf " " line
    }
    sub(/.*"\$PREV"/, "", buf); print buf
  }' "$SKILL")
# Extraction gate: an empty capture would make every assertion below pass vacuously.
eq "both Step 10.5 replay calls found in SKILL.md" "${#CALLS[@]}" "2"

build_fixture_d() {
  new_repo
  mkdir -p "$WT/sessions/proj" "$WT/sessions/other/tiles" "$WT/sessions/other/open-prs" \
           "$WT/sessions/elsewhere"
  echo "# Journal index"   > "$WT/README.md"
  echo "stub"              > "$WT/sessions/proj/2026-10-12_090000.stub.md"
  echo '{"issue":10}'      > "$WT/sessions/other/tiles/10.json"
  echo '{"pr":20}'         > "$WT/sessions/other/open-prs/20.json"
  commit_all "$WT" base
  local base
  base=$(git -C "$WT" rev-parse HEAD)

  # Draft: compose proj (stub consumed), and — under "other", which has no stubs —
  # add a tile shard and delete a closed tile's and a merged PR's shards.
  git -C "$WT" checkout -q -b draftside
  rm "$WT/sessions/proj/2026-10-12_090000.stub.md" \
     "$WT/sessions/other/tiles/10.json" "$WT/sessions/other/open-prs/20.json"
  echo "composed journal" > "$WT/sessions/proj/2026-10-12-journal.md"
  echo '{"issue":53}'     > "$WT/sessions/other/tiles/53.json"
  commit_all "$WT" draft
  PREV=$(git -C "$WT" rev-parse HEAD)

  # origin/main advanced with an unrelated compose.
  git -C "$WT" checkout -q -b mainside "$base"
  echo "earlier journal" > "$WT/sessions/elsewhere/2026-10-11-journal.md"
  commit_all "$WT" main
  git -C "$WT" update-ref refs/remotes/origin/main HEAD
  git -C "$WT" checkout -q -b compose origin/main
}

N=0
for CALL in ${CALLS+"${CALLS[@]}"}; do
  N=$((N + 1))
  read -ra SPECS <<< "$CALL"
  for i in "${!SPECS[@]}"; do
    SPECS[i]=${SPECS[i]//\"/}
    SPECS[i]=${SPECS[i]//<project>/proj}
  done
  [ "${#SPECS[@]}" -gt 0 ] && ok "call $N: pathspec list is non-empty" \
                            || bad "call $N: pathspec list is empty"

  build_fixture_d
  OUT=$(bash "$SCRIPT" "$WT" "$PREV" "${SPECS[@]}" 2>&1)
  RC=$?
  eq "call $N (${SPECS[*]}): exit 0" "$RC" "0"
  has_file "$WT" "sessions/proj/2026-10-12-journal.md" "call $N: composed journal replayed"
  has_file "$WT" "sessions/other/tiles/53.json" \
    "call $N: tile shard under a stub-less project survives (the #1109 regression)"
  contains "call $N: that tile shard is staged" \
    "$(git -C "$WT" diff --cached --name-only)" "sessions/other/tiles/53.json"
  no_file "$WT" "sessions/other/tiles/10.json" \
    "call $N: closed tile's shard deletion is replayed, not resurrected"
  no_file "$WT" "sessions/other/open-prs/20.json" \
    "call $N: merged PR's shard deletion is replayed, not resurrected"
done

# ---------------------------------------------------------------------------
# Fixture E — two sessions tiled the same issue (dev-env#1093): an add/add on a
# tile shard keeps the later spawn and exits 0; any other add/add still stops.
# ---------------------------------------------------------------------------
echo
echo "Fixture E: tile-shard add/add keeps the later spawn"

new_repo
mkdir -p "$WT/sessions/cp/tiles" "$WT/sessions/proj"
echo "# Journal index" > "$WT/README.md"
# 1600 exists at the base, so both sides MODIFY it (the M path, merge tried first).
echo '{"issue":1600,"title":"base tile","spawned":"2026-08-30"}' > "$WT/sessions/cp/tiles/1600.json"
commit_all "$WT" base
BASE=$(git -C "$WT" rev-parse HEAD)

git -C "$WT" checkout -q -b draftside
echo '{"issue":1600,"title":"draft rewrite","spawned":"2026-09-05"}' > "$WT/sessions/cp/tiles/1600.json"
echo '{"issue":1471,"title":"draft tile","spawned":"2026-09-03"}' > "$WT/sessions/cp/tiles/1471.json"
echo '{"issue":1500,"title":"older draft tile","spawned":"2026-09-01"}' > "$WT/sessions/cp/tiles/1500.json"
commit_all "$WT" draft
PREV=$(git -C "$WT" rev-parse HEAD)

git -C "$WT" checkout -q -b mainside "$BASE"
mkdir -p "$WT/sessions/cp/tiles"   # the checkout removed the emptied directory
echo '{"issue":1471,"title":"main tile","spawned":"2026-09-02"}' > "$WT/sessions/cp/tiles/1471.json"
echo '{"issue":1500,"title":"newer main tile","spawned":"2026-09-02"}' > "$WT/sessions/cp/tiles/1500.json"
echo '{"issue":1600,"title":"main rewrite","spawned":"2026-09-04"}' > "$WT/sessions/cp/tiles/1600.json"
commit_all "$WT" main
git -C "$WT" update-ref refs/remotes/origin/main HEAD
git -C "$WT" checkout -q -b compose origin/main

OUT=$(bash "$SCRIPT" "$WT" "$PREV" "sessions/" 2>&1)
RC=$?
eq "tile-shard add/add exits 0" "$RC" "0"
eq "no manual reconcile" "$(field "$OUT" MANUAL_RECONCILE)" "none"
file_has "$WT" "sessions/cp/tiles/1471.json" "draft tile" "later draft spawn (09-03) beats main (09-02)"
file_has "$WT" "sessions/cp/tiles/1500.json" "newer main tile" "later main spawn (09-02) beats draft (09-01)"
contains "TILE_SHARD_KEPT names the draft choice" "$(field "$OUT" TILE_SHARD_KEPT)" \
  "sessions/cp/tiles/1471.json=draft:2026-09-03>main:2026-09-02"
contains "TILE_SHARD_KEPT names the main choice" "$(field "$OUT" TILE_SHARD_KEPT)" \
  "sessions/cp/tiles/1500.json=main:2026-09-02>=draft:2026-09-01"
file_has "$WT" "sessions/cp/tiles/1600.json" "draft rewrite" "both-modified tile shard: later draft spawn (09-05) kept"
contains "prints the PR-body note" "$OUT" "Name each choice in the compose PR body"
no_markers "$WT" "no conflict markers after a tile-shard add/add"

# Any other add/add (not under tiles/) still stops for manual reconciliation.
new_repo
mkdir -p "$WT/sessions/proj"
echo "# Journal index" > "$WT/README.md"
commit_all "$WT" base
BASE=$(git -C "$WT" rev-parse HEAD)
git -C "$WT" checkout -q -b draftside
echo "draft" > "$WT/sessions/proj/notes.md"
commit_all "$WT" draft
PREV=$(git -C "$WT" rev-parse HEAD)
git -C "$WT" checkout -q -b mainside "$BASE"
mkdir -p "$WT/sessions/proj"
echo "main" > "$WT/sessions/proj/notes.md"
commit_all "$WT" main
git -C "$WT" update-ref refs/remotes/origin/main HEAD
git -C "$WT" checkout -q -b compose origin/main
bash "$SCRIPT" "$WT" "$PREV" "sessions/" >/dev/null 2>&1
eq "a non-tile add/add still exits 2" "$?" "2"

# ---------------------------------------------------------------------------
# Fixture F — the bounded README collisions every compose now produces
# (dev-env#1598): both sides append an Entries row and replace the day paragraph,
# "Where to start" line and the root README's bullets. The later date wins, rows are
# the union by date, exit 0. The same edits with equal dates stop with exit 2.
# ---------------------------------------------------------------------------
echo
echo "Fixture F: bounded README collisions resolve by date"

# folder_readme <day> <row>... : a sessions/proj/README.md in the bounded format.
folder_readme() {
  local day=$1; shift
  { echo "# Proj — Journal"; echo; echo "Proj is a project."; echo
    echo "## Progress Summary"; echo
    echo "The $day day did work $day ($SIDE)."; echo
    echo "**Where to start next session:** pick up from $day ($SIDE)."; echo
    echo "## Entries"; echo; echo "| Date | Session | Topics |"; echo "|---|---|---|"
    for r in "$@"; do echo "| $r | [s-$r](s-$r.md) | t |"; done; }
}
# root_readme <day> : a top-level README with one project section.
root_readme() {
  { echo "# Engineering Journal"; echo; echo "<!-- start-here:begin -->"
    echo "**Last composed:** $1"; echo; echo "1. item $1"; echo "<!-- start-here:end -->"; echo
    echo "## Projects"; echo; echo "### proj"; echo
    echo "**Recent ($1):** did $1 ($SIDE)."; echo "**Open:** open $1 ($SIDE)."; echo "**Next:** next $1 ($SIDE)."
    echo "**Repo:** [proj](x)"; }
}

# fixture_f <draft-day> <main-day> : builds the repo and runs the replay into OUT/RC.
fixture_f() {
  new_repo
  mkdir -p "$WT/sessions/proj"
  SIDE=base
  folder_readme 2026-12-01 2026-11-30 2026-12-01 > "$WT/sessions/proj/README.md"
  root_readme 2026-12-01 > "$WT/README.md"
  commit_all "$WT" base
  BASE=$(git -C "$WT" rev-parse HEAD)
  git -C "$WT" checkout -q -b draftside
  SIDE=draft
  folder_readme "$1" 2026-11-30 2026-12-01 "$1" > "$WT/sessions/proj/README.md"
  root_readme "$1" > "$WT/README.md"
  commit_all "$WT" draft
  PREV=$(git -C "$WT" rev-parse HEAD)
  git -C "$WT" checkout -q -b mainside "$BASE"
  SIDE=main
  folder_readme "$2" 2026-11-30 2026-12-01 "$2" > "$WT/sessions/proj/README.md"
  root_readme "$2" > "$WT/README.md"
  commit_all "$WT" main
  git -C "$WT" update-ref refs/remotes/origin/main HEAD
  git -C "$WT" checkout -q -b compose origin/main
  OUT=$(bash "$SCRIPT" "$WT" "$PREV" sessions/ README.md 2>&1)
  RC=$?
}

# The draft is the earlier day (a late compose landing after main's): main's block wins.
fixture_f 2026-12-02 2026-12-03
eq "F1. both-sides README collisions exit 0" "$RC" "0"
eq "F1. both READMEs reported as resolved" "$(field "$OUT" README_RESOLVED)" "README.md sessions/proj/README.md"
eq "F1. nothing left for manual reconciliation" "$(field "$OUT" MANUAL_RECONCILE)" "none"
ROWS=$(grep -oE '^\| 20[0-9-]+' "$WT/sessions/proj/README.md" | tr -d '| ' | tr '\n' ' ')
eq "F1. Entries are the date-sorted union, nothing dropped or doubled" "$ROWS" \
  "2026-11-30 2026-12-01 2026-12-02 2026-12-03 "
file_has "$WT" "sessions/proj/README.md" "The 2026-12-03 day did work" "F1. the later day paragraph is kept"
file_has "$WT" "sessions/proj/README.md" "pick up from 2026-12-03" "F1. its 'Where to start' line comes with it"
file_hasnt "$WT" "sessions/proj/README.md" "2026-12-02 day" "F1. the earlier day paragraph is not stacked"
file_has "$WT" README.md "**Recent (2026-12-03):** did 2026-12-03 (main)." "F1. root keeps the later Recent bullet"
file_hasnt "$WT" README.md "open 2026-12-02" "F1. root drops the earlier Open bullet"
contains "F1. each choice is named" "$OUT" "kept origin/main 2026-12-03 over draft 2026-12-02"
contains "F1. the note shows what was dropped" "$OUT" "dropped: The 2026-12-02 day did work 2026-12-02 (draft)."
contains "F1. region notes are joined with ' || '" "$OUT" "(draft). || Entries: 1 draft row(s)"
missing "F1. no carriage return inside a README_NOTE line" "$OUT" $'\r'
UNSTAGED=$(git -C "$WT" diff --name-only)
eq "F1. resolved READMEs are staged" "${UNSTAGED:-none}" "none"
no_markers "$WT" "F1. no conflict markers"

# The draft is the later day: its block wins and its row goes last.
fixture_f 2026-12-05 2026-12-04
eq "F2. later draft day exits 0" "$RC" "0"
file_has "$WT" "sessions/proj/README.md" "The 2026-12-05 day did work" "F2. the draft's later day paragraph is kept"
file_has "$WT" README.md "**Last composed:** 2026-12-05" "F2. the later start-here block is kept"
ROWS=$(grep -oE '^\| 20[0-9-]+' "$WT/sessions/proj/README.md" | tr -d '| ' | tr '\n' ' ')
eq "F2. the draft's later row goes last" "$ROWS" "2026-11-30 2026-12-01 2026-12-04 2026-12-05 "

# Equal dates: no way to choose, so a human must.
fixture_f 2026-12-06 2026-12-06
eq "F3. equal dates still exit 2" "$RC" "2"
contains "F3. both READMEs go to manual reconciliation" "$(field "$OUT" MANUAL_RECONCILE)" "sessions/proj/README.md"
contains "F3. the refusal says why" "$OUT" "same date 2026-12-06"
file_has "$WT" "sessions/proj/README.md" "| 2026-12-06 | [s-2026-12-06]" "F3. origin/main's file is left on disk"
no_markers "$WT" "F3. no conflict markers"

# ---------------------------------------------------------------------------
# Fixture C — precondition failures exit 1, never 0 or 2
# ---------------------------------------------------------------------------
echo
echo "Fixture C: preconditions"

bash "$SCRIPT" >/dev/null 2>&1
eq "no arguments exits 1" "$?" "1"

bash "$SCRIPT" "/nonexistent/worktree" HEAD "sessions/" >/dev/null 2>&1
eq "missing worktree exits 1" "$?" "1"

new_repo
echo x > "$WT/f.md"
commit_all "$WT" base
bash "$SCRIPT" "$WT" HEAD "sessions/" >/dev/null 2>&1
eq "absent origin/main exits 1" "$?" "1"

git -C "$WT" update-ref refs/remotes/origin/main HEAD
bash "$SCRIPT" "$WT" "not-a-commit" "sessions/" >/dev/null 2>&1
eq "bad \$PREV exits 1" "$?" "1"

# The scratch-dir fallback: when the fixed scratch path does not exist (which is
# the case on CI, running as a different user), the script makes its own temp dir
# and the EXIT trap must remove it rather than leaking one per run. TMPDIR is
# pointed at a private dir so `mktemp -d` lands inside it and the assertion is
# deterministic rather than a racy count of the shared temp root.
PRIVATE=$(mktemp -d) || exit 1
TMPDIRS+=("$PRIVATE")
TMPDIR="$PRIVATE" JOURNAL_COMPOSE_REPLAY_SCRATCH="$PRIVATE/no-such-dir" \
  bash "$SCRIPT" "$WT" HEAD "sessions/" >/dev/null 2>&1
eq "fallback scratch dir is removed, not leaked" "$(ls -A "$PRIVATE" | wc -l)" "0"

echo
echo "----------------------------------------"
echo "passed: $PASS   failed: $FAIL"
[ "$FAIL" -eq 0 ] || exit 1
exit 0
