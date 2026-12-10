#!/usr/bin/env python3
"""End-to-end test for claude/cloud/setup.sh, the cloud bootstrap (dev-env#1409, ADR-174).

Required when changing claude/cloud/setup.sh, repo-root setup.sh's Linux path, or
_settings_sync.py's relocate_owned.
Run: py -3 claude/scripts/tests/test_cloud_setup.py

Runs the script against a temporary HOME holding fake attached clones (a copy of this
repo's setup.sh, bin/ and claude/, plus an empty journal repo) and checks the ~/.claude
links, the relocated hook commands, the persisted journal variable, the one settings backup,
and that a same-named directory which isn't a journal clone is passed over. Linux/macOS only:
the script targets Linux cloud sessions, and setup.sh takes its Windows path on Git Bash.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "claude" / "cloud" / "setup.sh"
JOURNAL = "engineering" + "-journal"

if os.name == "nt":
    print("SKIP: claude/cloud/setup.sh targets Linux cloud sessions; setup.sh runs its Windows path here")
    sys.exit(0)

FAIL = 0


def check(cond: bool, msg: str) -> None:
    global FAIL
    print(("  ok: " if cond else "  FAIL: ") + msg)
    FAIL += 0 if cond else 1


def run(home: Path, **extra: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items()
           if k not in ("DEV_ENV_REPO", "DEV_ENV_JOURNAL_PATH", "GIT_CONFIG_GLOBAL", "SETUP_BACKUP_DIR")}
    env.update(HOME=str(home), DEV_ENV_CLONE_ROOTS=str(home), **extra)
    return subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=300)


with tempfile.TemporaryDirectory() as tmp:
    home = Path(tmp) / "home"
    clone = home / "clones" / "dev-env"
    ignore = shutil.ignore_patterns("__pycache__", "tests")
    clone.mkdir(parents=True)
    shutil.copy2(REPO / "setup.sh", clone / "setup.sh")
    shutil.copytree(REPO / "bin", clone / "bin", ignore=ignore)
    shutil.copytree(REPO / "claude", clone / "claude", ignore=ignore)
    def clone_of(path: Path, origin: str) -> Path:
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        subprocess.run(["git", "-C", str(path), "remote", "add", "origin", origin], check=True)
        return path

    clone_of(clone, "https://github.com/brownm09/dev-env.git")
    # A fork's dev-env, sorting ahead of the real one: its setup.sh must never run.
    (home / "a-other" / "dev-env" / "claude").mkdir(parents=True)
    (home / "a-other" / "dev-env" / "claude" / "settings.shared.json").write_text("{}\n", encoding="utf-8")
    clone_of(home / "a-other" / "dev-env", "https://github.com/someone/dev-env.git")

    # Both sort ahead of the real clone, so name order alone would pick one of them.
    (home / "a-notes" / JOURNAL / ".git").mkdir(parents=True)
    clone_of(home / "a-other" / JOURNAL, f"https://github.com/someone/{JOURNAL}.git")
    journal = clone_of(home / "clones" / JOURNAL, f"https://github.com/brownm09/{JOURNAL}.git")

    result = run(home)
    print(result.stdout[-3000:], result.stderr[-3000:], sep="\n")
    check(result.returncode == 0, f"setup exits 0 (got {result.returncode})")

    claude = home / ".claude"
    for item in ("CLAUDE.md", "scripts", "skills", "hooks", "templates", "routines"):
        link = claude / item
        check(link.is_symlink() and link.resolve() == (clone / "claude" / item).resolve(),
              f"~/.claude/{item} links into the attached dev-env clone")

    settings = json.loads((claude / "settings.json").read_text(encoding="utf-8"))
    commands = [h.get("command", "") for groups in settings.get("hooks", {}).values()
                for g in groups for h in g.get("hooks", [])]
    prefix = f"python3 {home.as_posix()}/.claude/hook-launch.py {home.as_posix()}/.claude/scripts/"
    check(len(commands) > 50 and all(c.startswith(prefix) for c in commands),
          f"all {len(commands)} settings.json hook commands run python3 from the temporary home")
    check(not any("C:/Users/brown" in c for c in commands), "no hook command names the author home")
    check((claude / "hook-launch.py").is_file(), "the hook launcher is installed")
    check(settings.get("env", {}).get("DEV_ENV_JOURNAL_PATH") == str(journal),
          "DEV_ENV_JOURNAL_PATH is persisted in settings.json env")
    seeded = json.loads((clone / "claude" / "settings.shared.json").read_text(encoding="utf-8"))["env"]
    check(bool(seeded) and set(seeded) <= set(settings.get("env", {})),
          "the seeded env block is kept alongside it")

    again = run(home)
    settings2 = json.loads((claude / "settings.json").read_text(encoding="utf-8"))
    check(again.returncode == 0 and settings2 == settings, "a re-run leaves settings.json unchanged")
    backup = claude / "backups" / "settings.cloud-setup.bak"
    check("DEV_ENV_JOURNAL_PATH" not in backup.read_text(encoding="utf-8"),
          "a re-run keeps the backup taken before the first edit")

    missing = run(Path(tmp) / "empty")
    check(missing.returncode != 0 and "no dev-env clone found" in missing.stderr,
          "no attached dev-env clone -> a loud failure, nothing half-done")

    # A home the sync refuses to rewrite: it holds the hooks back, and setup.sh carries on.
    held = run(Path(tmp) / "a&b", DEV_ENV_REPO=str(clone), DEV_ENV_JOURNAL_PATH=str(journal))
    check(held.returncode != 0 and "no dev-env hooks" in held.stderr,
          "hooks held back by the sync -> a loud failure, not a success line")

print(f"\nResults: {'FAIL' if FAIL else 'all passed'} ({FAIL} failed)")
sys.exit(1 if FAIL else 0)
