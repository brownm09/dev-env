#!/usr/bin/env bash
# merge-stale-pr.sh — remediate a stale engineering-journal draft PR
#
# Usage: merge-stale-pr.sh <pr-number>
#
# Steps:
#   1. Look up the branch from the PR
#   2. Check out the branch, fetch and merge latest
#   3. Warn if no composed journal file exists on the branch
#   4. Delete orphaned *_draft.md files if present
#   5. Rebase against main (resolve README conflicts by keeping branch version)
#   6. Merge PR with squash, delete remote branch
#
# Prerequisites: gh CLI authenticated, run from the engineering-journal repo root
# or set JOURNAL_REPO env var.

set -euo pipefail
shopt -s globstar

PR_NUMBER="${1:-}"
if [[ -z "$PR_NUMBER" ]]; then
  echo "Usage: merge-stale-pr.sh <pr-number>" >&2
  exit 1
fi

# Exit 1, not 0: a caller must not take a skipped merge for a finished one.
if [[ "${CLAUDE_CODE_REMOTE:-}" == [Tt][Rr][Uu][Ee] ]]; then  # gh pr is rejected in cloud (dev-env#1410)
  echo "[cloud] skipped: CLAUDE_CODE_REMOTE=true (gh pr/issue are unavailable in cloud sessions)" >&2
  exit 1
fi

JOURNAL_REPO="${JOURNAL_REPO:-$HOME/Git/engineering-journal}"

if [[ ! -d "$JOURNAL_REPO/.git" ]]; then
  echo "Error: $JOURNAL_REPO is not a git repository." >&2
  echo "Set JOURNAL_REPO env var to point at the engineering-journal repo." >&2
  exit 1
fi

cd "$JOURNAL_REPO"

# ── Step 1: resolve branch from PR ────────────────────────────────────────────
echo "==> Fetching PR #${PR_NUMBER} details..."
BRANCH=$(gh pr view "$PR_NUMBER" --json headRefName --jq '.headRefName' 2>/dev/null)
if [[ -z "$BRANCH" ]]; then
  echo "Error: could not resolve branch for PR #${PR_NUMBER}." >&2
  exit 1
fi
echo "    Branch: $BRANCH"

# ── Step 2: check out branch, fetch and merge───────────────────────────────────
echo "==> Checking out $BRANCH..."
git fetch origin
git checkout "$BRANCH"
# Merge the remote-tracking ref, not `git pull`: pull merges .git/FETCH_HEAD, which a
# concurrent session's fetch in this shared checkout can overwrite (dev-env#1166).
git merge --no-edit "origin/$BRANCH"

# ── Step 3: check for composed journal ────────────────────────────────────────
DATE_PART="${BRANCH#draft/}"  # e.g. "2026-04-19"
# First sessions/**/<date>*.md that is not a _draft.md or .stub.md. A glob loop
# (globstar enabled above) instead of `ls | grep` so the match is robust to
# unusual filenames and the exclusions are exact suffix tests (SC2010).
COMPOSED_FILE=""
for _cand in sessions/**/"${DATE_PART}"*.md; do
  [ -e "$_cand" ] || continue   # pattern with no match expands to itself — skip
  case "$_cand" in
    *_draft.md|*.stub.md) continue ;;
  esac
  COMPOSED_FILE="$_cand"
  break
done

if [[ -z "$COMPOSED_FILE" ]]; then
  echo "WARNING: No composed journal file found for $DATE_PART." >&2
  echo "         The PR may not have been composed yet. Proceed anyway? [y/N]" >&2
  read -r REPLY
  if [[ ! "$REPLY" =~ ^[Yy]$ ]]; then
    echo "Aborted." >&2
    exit 1
  fi
else
  echo "    Composed journal: $COMPOSED_FILE"
fi

# ── Step 4: delete orphaned _draft.md files ───────────────────────────────────
DRAFTS=$(find sessions -name "*_draft.md" 2>/dev/null || true)
if [[ -n "$DRAFTS" ]]; then
  echo "==> Deleting orphaned draft files:"
  mapfile -t DRAFT_FILES <<< "$DRAFTS"
  for f in "${DRAFT_FILES[@]}"; do
    echo "    $f"
    rm -f "$f"
  done
  # Explicit pathspec on both add and commit -- not `add -u` + a bare commit --
  # so this only touches the draft files just deleted, not anything else a
  # concurrent session may have staged in this shared engineering-journal
  # checkout (docs/adr/056-per-session-sharding-journal-companion-files.md -> Addendum).
  git add -- "${DRAFT_FILES[@]}"
  git commit -m "chore: remove orphaned draft files from $DATE_PART" -- "${DRAFT_FILES[@]}" || true
fi

# ── Step 5: rebase against main ───────────────────────────────────────────────
echo "==> Rebasing against main..."
git fetch origin main

# Attempt rebase; on conflict, try auto-resolution for README files
if ! git rebase origin/main; then
  CONFLICTS=$(git diff --name-only --diff-filter=U 2>/dev/null || true)
  echo "    Conflicts detected: $CONFLICTS"

  ALL_RESOLVABLE=true
  while IFS= read -r f; do
    [[ -z "$f" ]] && continue
    if [[ "$f" == *README* ]]; then
      # During rebase, --theirs = commits being replayed from our branch (--ours = upstream).
      echo "    Resolving $f — keeping our branch's version..."
      git checkout --theirs "$f"
      git add "$f"
    else
      echo "    Cannot auto-resolve: $f" >&2
      ALL_RESOLVABLE=false
    fi
  done <<< "$CONFLICTS"

  if ! $ALL_RESOLVABLE; then
    echo "Error: non-README conflicts remain. Resolve manually and re-run." >&2
    git rebase --abort
    exit 1
  fi

  # GIT_EDITOR=true skips the commit-message editor; --no-edit is invalid for rebase --continue.
  GIT_EDITOR=true git rebase --continue
fi

echo "==> Pushing rebased branch..."
git push --force-with-lease origin "$BRANCH"

# ── Step 6: merge PR (squash) and delete branch ───────────────────────────────
echo "==> Merging PR #${PR_NUMBER} (squash)..."
gh pr merge "$PR_NUMBER" --squash --delete-branch

echo ""
echo "Done. PR #${PR_NUMBER} merged and branch $BRANCH deleted."
