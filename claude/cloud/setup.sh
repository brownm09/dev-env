#!/usr/bin/env bash
# dev-env cloud bootstrap: paste this file's contents into a Claude Code cloud environment's
# setup-script field (dev-env#1409, ADR-174). Steps: docs/REFERENCE.md -> "Cloud environment setup".
#
# 1. Finds the attached dev-env and engineering-journal clones under the clone roots
#    ($DEV_ENV_CLONE_ROOTS, space-separated; default: $HOME, /home/user, /workspace,
#    /workspaces, /code), unless DEV_ENV_REPO / DEV_ENV_JOURNAL_PATH already name them.
# 2. Runs dev-env's setup.sh, which links ~/.claude and syncs settings.json; the sync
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

dev_env="${DEV_ENV_REPO:-}"
if [ -z "$dev_env" ]; then
  dev_env="$(find_clone dev-env is_dev_env)" || {
    echo "[cloud-setup] ERROR: no dev-env clone found under: $roots" >&2
    echo "  Attach brownm09/dev-env to this environment, or set DEV_ENV_REPO." >&2
    exit 1
  }
fi
journal="${DEV_ENV_JOURNAL_PATH:-}"
if [ -z "$journal" ]; then
  journal="$(find_clone engineering-journal is_journal)" || journal=""
elif ! is_journal "$journal"; then
  echo "[cloud-setup] WARNING: DEV_ENV_JOURNAL_PATH=$journal is not a clone of brownm09/engineering-journal."
fi
echo "[cloud-setup] dev-env: $dev_env"

bash "$dev_env/setup.sh"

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
  echo "[cloud-setup] ERROR: no dev-env hooks in $settings. See the [setup] lines above for why." >&2
  exit 1
}

if [ -z "$journal" ]; then
  echo "[cloud-setup] WARNING: no engineering-journal clone found under: $roots."
  echo "  The journal hooks have no journal to work on. Attach brownm09/engineering-journal,"
  echo "  or set DEV_ENV_JOURNAL_PATH, and run this script again."
  exit 0
fi

mkdir -p "$HOME/.claude/backups"
# Named outside the sync's `settings.json.*.bak` pattern, so its pruning leaves this one alone.
backup="$HOME/.claude/backups/settings.cloud-setup.bak"
# Written only if absent, so a rerun keeps the file as it was before the first edit (ADR-079).
[ ! -f "$settings" ] || [ -e "$backup" ] || cp -p "$settings" "$backup"
python3 - "$settings" "$journal" <<'PY'
import json, os, sys
path, journal = sys.argv[1], sys.argv[2]
try:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
except FileNotFoundError:
    data = {}
env = data.get("env") if isinstance(data.get("env"), dict) else {}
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
echo "[cloud-setup] DEV_ENV_JOURNAL_PATH=$journal (persisted in $settings)"
