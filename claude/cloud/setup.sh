#!/usr/bin/env bash
# dev-env cloud bootstrap: paste this file's contents into a Claude Code cloud environment's
# setup-script field (dev-env#1409, ADR-174). Steps: docs/REFERENCE.md -> "Cloud environment setup".
#
# 1. Finds the attached dev-env and engineering-journal clones under the clone roots
#    ($DEV_ENV_CLONE_ROOTS, space-separated; default: $HOME, /home/user, /workspace,
#    /workspaces, /code), unless DEV_ENV_REPO / DEV_ENV_JOURNAL_PATH already name them.
# 2. Copies that clone to ~/.dev-env-pinned and runs the copy's setup.sh, which links
#    ~/.claude into the copy and syncs settings.json; the sync
#    rewrites the hook commands for this home and interpreter (ADR-139 Amendment 1).
# 3. Persists DEV_ENV_JOURNAL_PATH in the `env` block of ~/.claude/settings.json, which
#    Claude Code passes to the session and to every hook.
set -euo pipefail

roots="${DEV_ENV_CLONE_ROOTS:-$HOME /home/user /workspace /workspaces /code}"

# origin_is <dir> <repo> -- <dir> is a clone of brownm09/<repo>. Reads the config file itself,
# which git's ownership check doesn't refuse.
origin_is() {
  [ -f "$1/.git/config" ] &&
    grep -qiE "[:/]brownm09/$2(\.git)?/?\$" < <(git config --file "$1/.git/config" --get remote.origin.url)
}

# This script runs dev-env's setup.sh, and the hooks commit and push inside the journal, so a
# directory counts only when it is a clone of the right repo.
is_dev_env() { [ -e "$1/claude/settings.shared.json" ] && origin_is "$1" dev-env; }
is_journal() { origin_is "$1" engineering-journal; }

# find_clone <name> <test> -- the first <name> directory that passes <test>, taking the clone
# roots in order and the matches within a root in name order.
find_clone() {
  local name="$1" matches="$2" root dir
  for root in $roots; do
    [ -d "$root" ] || continue
    while IFS= read -r dir; do
      if "$matches" "$dir"; then
        echo "$dir"
        return 0
      fi
    done < <(find "$root" -maxdepth 3 -type d -name "$name" 2>/dev/null | LC_ALL=C sort)
  done
  return 1
}

# list_skipped <name> <test> -- says which <name> directories were passed over and what their
# origin is, so a fork doesn't read as "nothing there". Credentials are cut from the URL.
list_skipped() {
  local name="$1" matches="$2" root dir url
  for root in $roots; do
    [ -d "$root" ] || continue
    while IFS= read -r dir; do
      "$matches" "$dir" && continue
      url="$(git config --file "$dir/.git/config" --get remote.origin.url 2>/dev/null | sed 's#://.*@#://#')" || url=""
      echo "  Skipped $dir: not a clone of brownm09/$name (origin: ${url:-none})."
    done < <(find "$root" -maxdepth 3 -type d -name "$name" 2>/dev/null | LC_ALL=C sort)
  done
}

dev_env="${DEV_ENV_REPO:-}"
if [ -z "$dev_env" ]; then
  dev_env="$(find_clone dev-env is_dev_env)" || {
    echo "[cloud-setup] ERROR: no clone of brownm09/dev-env found under: $roots" >&2
    list_skipped dev-env is_dev_env >&2
    echo "  Attach brownm09/dev-env to this environment, or set the DEV_ENV_REPO environment variable" >&2
    echo "  to the path of a clone of it." >&2
    echo "  Nothing was changed." >&2
    exit 1
  }
elif ! is_dev_env "$dev_env"; then
  echo "[cloud-setup] ERROR: DEV_ENV_REPO=$dev_env is not a clone of brownm09/dev-env." >&2
  echo "  Nothing was changed." >&2
  exit 1
fi
journal="${DEV_ENV_JOURNAL_PATH:-}"
if [ -z "$journal" ]; then
  journal="$(find_clone engineering-journal is_journal)" || journal=""
elif ! is_journal "$journal"; then
  echo "[cloud-setup] ERROR: DEV_ENV_JOURNAL_PATH=$journal is not a clone of brownm09/engineering-journal." >&2
  echo "  Point it at one, or unset it so the attached clone is found. Nothing was changed." >&2
  exit 1
fi
echo "[cloud-setup] dev-env: $dev_env"

# The hooks run from a copy of the clone taken now, not from the clone itself, so a session that
# checks out another branch there, or edits a hook, doesn't change the hooks it runs under
# (dev-env#1545). The copy has no .git: no branch switch, pull or worktree prune reaches it.
# Built beside the old copy and swapped in, so a failed copy leaves the last one in place.
# Worktrees a session made in the clone are left out too: each is a whole checkout of its own.
pinned="$HOME/.dev-env-pinned"
head="$(cat "$dev_env/.git/HEAD" 2>/dev/null)" || head=""
case "$head" in
  "ref: refs/heads/"*) branch="branch ${head#ref: refs/heads/}" ;;
  "") branch="a checkout whose branch can't be read" ;;
  *) branch="a detached commit (${head:0:12})" ;;
esac
rm -rf "$pinned.new"
mkdir -p "$pinned.new"
tar -C "$dev_env" --exclude=./.git --exclude=./.claude/worktrees -cf - . | tar -C "$pinned.new" -xf -
# The sync seeds this machine-local file into the copy; keep the last copy's, so a re-run neither
# reseeds it nor drops an edit made there.
cfg=.claude/hook-config.json
if [ -f "$pinned/$cfg" ] && [ ! -e "$pinned.new/$cfg" ]; then
  mkdir -p "$pinned.new/.claude"
  cp -p "$pinned/$cfg" "$pinned.new/$cfg"
fi
rm -rf "$pinned"
mv "$pinned.new" "$pinned"
echo "[cloud-setup] Copied $dev_env ($branch) to $pinned, replacing any earlier copy; ~/.claude links into the copy."

# setup.sh leaves the closing line to this script, which knows it runs in the cloud.
DEV_ENV_CLOUD_SETUP=1 bash "$pinned/setup.sh"

settings="$HOME/.claude/settings.json"
# setup.sh carries on when the settings sync fails or holds the hooks back, and a session with
# no hooks looks like a working one.
python3 - "$settings" <<'PY' || {
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as f:
        hooks = json.load(f).get("hooks", {})
except (OSError, ValueError):
    hooks = {}
commands = [h.get("command", "") for groups in hooks.values() for g in groups for h in g.get("hooks", [])]
sys.exit(0 if any(c.startswith("python3 ") and "/.claude/hook-launch.py" in c for c in commands) else 1)
PY
  echo "[cloud-setup] ERROR: no dev-env hooks in $settings. See the [dev-env-sync] lines above for why." >&2
  exit 1
}

# report_active [no-journal] -- the closing lines. The links point into the copy, so what runs
# is what the clone held when this script ran: a branch other than main is named first.
report_active() {
  local from="$pinned, a copy of $dev_env taken now"
  if [ -n "$head" ] && [ "$head" != "ref: refs/heads/main" ]; then
    echo "[cloud-setup] WARNING: $dev_env has $branch checked out, not main, so the copy holds"
    echo "  that branch's hooks and settings, and sessions here run them. To run main's:"
    echo "  git -C $dev_env checkout main && git -C $dev_env pull, then run this script again."
    from="$from (on $branch, see the warning above)"
  fi
  if [ "${1:-}" = no-journal ]; then
    echo "[cloud-setup] Done, but the journal is NOT set up: sessions here run the Claude Code hooks"
    echo "  in ~/.claude/scripts, from $from, and the journal hooks have no journal to write to."
  else
    echo "[cloud-setup] Done: sessions here run the Claude Code hooks in ~/.claude/scripts, from"
    echo "  $from, and write the journal in $journal."
  fi
  echo "  Later changes in that clone don't reach them until this script runs again."
}

if [ -z "$journal" ]; then
  echo "[cloud-setup] WARNING: no engineering-journal clone found under: $roots."
  list_skipped engineering-journal is_journal
  echo "  The journal hooks have no journal to work on. Attach brownm09/engineering-journal,"
  echo "  or set DEV_ENV_JOURNAL_PATH, and run this script again."
  # An earlier run's value stays in settings.json; say so rather than leave it unseen.
  stale="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get("env", {}).get("DEV_ENV_JOURNAL_PATH", ""))' "$settings" 2>/dev/null)" || stale=""
  [ -z "$stale" ] || echo "  $settings still sets DEV_ENV_JOURNAL_PATH=$stale from an earlier run."
  report_active no-journal
  exit 0
fi

mkdir -p "$HOME/.claude/backups"
# Named outside the sync's `settings.json.*.bak` pattern, so its pruning leaves this one alone.
backup="$HOME/.claude/backups/settings.cloud-setup.bak"
# Written only if absent, so a rerun keeps the file as it was before the first edit (ADR-079).
backed_up=""
if [ -f "$settings" ] && [ ! -e "$backup" ]; then
  cp -p "$settings" "$backup"
  backed_up=" To undo only this change: cp \"$backup\" \"$settings\""
fi
# Exits 3 when the value is already set, so a rerun says so instead of reporting a write.
rc=0
python3 - "$settings" "$journal" <<'PY' || rc=$?
import json, os, sys
path, journal = sys.argv[1], sys.argv[2]
try:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
except FileNotFoundError:
    data = {}
env = data.get("env") if isinstance(data.get("env"), dict) else {}
if env.get("DEV_ENV_JOURNAL_PATH") == journal:
    sys.exit(3)
env["DEV_ENV_JOURNAL_PATH"] = journal
data["env"] = env
tmp = f"{path}.{os.getpid()}.tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2)
    f.write("\n")
os.replace(tmp, path)
with open(path, encoding="utf-8") as f:
    assert json.load(f)["env"]["DEV_ENV_JOURNAL_PATH"] == journal
PY
case "$rc" in
  0) echo "[cloud-setup] Set DEV_ENV_JOURNAL_PATH=$journal in $settings, where the journal hooks read it.$backed_up" ;;
  3) echo "[cloud-setup] Already set: DEV_ENV_JOURNAL_PATH=$journal in $settings" ;;
  *) echo "[cloud-setup] ERROR: could not set DEV_ENV_JOURNAL_PATH in $settings (exit $rc)." >&2; exit 1 ;;
esac
report_active
