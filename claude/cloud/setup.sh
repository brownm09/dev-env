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

# find_clone <name> <marker> -- the first <name> directory under a clone root that holds <marker>.
find_clone() {
  local name="$1" marker="$2" root dir
  for root in $roots; do
    [ -d "$root" ] || continue
    while IFS= read -r dir; do
      if [ -e "$dir/$marker" ]; then
        echo "$dir"
        return 0
      fi
    done < <(find "$root" -maxdepth 3 -type d -name "$name" 2>/dev/null)
  done
  return 1
}

dev_env="${DEV_ENV_REPO:-}"
if [ -z "$dev_env" ]; then
  dev_env="$(find_clone dev-env claude/settings.shared.json)" || {
    echo "[cloud-setup] ERROR: no dev-env clone found under: $roots" >&2
    echo "  Attach brownm09/dev-env to this environment, or set DEV_ENV_REPO." >&2
    exit 1
  }
fi
journal="${DEV_ENV_JOURNAL_PATH:-}"
if [ -z "$journal" ]; then
  journal="$(find_clone engineering-journal .git)" || journal=""
fi
echo "[cloud-setup] dev-env: $dev_env"

bash "$dev_env/setup.sh"

if [ -z "$journal" ]; then
  echo "[cloud-setup] WARNING: no engineering-journal clone found under: $roots."
  echo "  The journal hooks fall back to ~/Git/engineering-journal."
  exit 0
fi

settings="$HOME/.claude/settings.json"
mkdir -p "$HOME/.claude/backups"
[ ! -f "$settings" ] || cp -p "$settings" "$HOME/.claude/backups/settings.json.cloud-setup.bak"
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
