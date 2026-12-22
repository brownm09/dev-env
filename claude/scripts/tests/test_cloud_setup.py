#!/usr/bin/env python3
"""End-to-end test for claude/cloud/setup.sh, the cloud bootstrap (dev-env#1409, ADR-174).

Required when changing claude/cloud/setup.sh, repo-root setup.sh's Linux path, or
_settings_sync.py's relocate_owned.
Run: py -3 claude/scripts/tests/test_cloud_setup.py

Runs the script against a temporary HOME holding fake attached clones (a copy of this
repo's setup.sh, bin/ and claude/, plus an empty journal repo) and checks the ~/.claude
links into the pinned copy, that another branch checked out in the clone leaves the live hooks
alone (dev-env#1545), the relocated hook commands, the persisted journal variable, the one settings backup,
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
    clone_of(home / "a-other" / "dev-env", "https://user:pa/ss@github.com/someone/dev-env.git")

    # Both sort ahead of the real clone, so name order alone would pick one of them.
    (home / "a-notes" / JOURNAL / ".git").mkdir(parents=True)
    clone_of(home / "a-other" / JOURNAL, f"https://github.com/someone/{JOURNAL}.git")
    journal = clone_of(home / "clones" / JOURNAL, f"https://github.com/brownm09/{JOURNAL}.git")

    result = run(home)
    print(result.stdout[-3000:], result.stderr[-3000:], sep="\n")
    check(result.returncode == 0, f"setup exits 0 (got {result.returncode})")

    claude = home / ".claude"
    pinned = home / ".dev-env-pinned"
    for item in ("CLAUDE.md", "scripts", "skills", "hooks", "templates", "routines"):
        link = claude / item
        check(link.is_symlink() and link.resolve() == (pinned / "claude" / item).resolve(),
              f"~/.claude/{item} links into the copy of the attached dev-env clone")
    check(not (pinned / ".git").exists(), "the copy has no .git for a branch switch or prune to act on")

    settings = json.loads((claude / "settings.json").read_text(encoding="utf-8"))
    commands = [h.get("command", "") for groups in settings.get("hooks", {}).values()
                for g in groups for h in g.get("hooks", [])]
    prefix = f"python3 {home.as_posix()}/.claude/hook-launch.py {home.as_posix()}/.claude/scripts/"
    # Every shipped hook command, counted from the tracked source rather than a fixed floor,
    # which dispatcher stages keep lowering (dev-env#1180: 55 to 26).
    shared = json.loads((REPO / "claude" / "settings.shared.json").read_text(encoding="utf-8"))
    shipped = sum(len(g.get("hooks", [])) for groups in shared.get("hooks", {}).values() for g in groups)
    check(shipped > 0 and len(commands) == shipped and all(c.startswith(prefix) for c in commands),
          f"all {len(commands)} settings.json hook commands run python3 from the temporary home")
    check(not any("C:/Users/brown" in c for c in commands), "no hook command names the author home")
    check((claude / "hook-launch.py").is_file(), "the hook launcher is installed")
    check(settings.get("env", {}).get("DEV_ENV_JOURNAL_PATH") == str(journal),
          "DEV_ENV_JOURNAL_PATH is persisted in settings.json env")
    seeded = json.loads((clone / "claude" / "settings.shared.json").read_text(encoding="utf-8"))["env"]
    check(bool(seeded) and set(seeded) <= set(settings.get("env", {})),
          "the seeded env block is kept alongside it")

    # What a first-time reader needs from the output (dev-env#1546).
    out = result.stdout
    check("ADR-" not in out and "dev-env#" not in out, "the output uses plain words, not ADR or issue numbers")
    check(out.count("Done") == 1 and out.rstrip().splitlines()[-3].startswith("[cloud-setup] Done:"),
          "one closing Done line, from the cloud script, at the end")
    check("Reload your shell" not in out, "no shell-reload advice in a cloud session")
    check("scripts/ (the Claude Code hook scripts" in out and "not the Claude Code hooks)" in out,
          "the output says scripts/ holds the Claude Code hooks and hooks/ does not")
    check("Permission mode for new sessions: " in out and "Model: " in out and "tools sessions may not use: " in out,
          "the applied settings name the permission mode, model and denied tools")
    undo = [line for line in out.splitlines() if "--restore" in line]
    check(len(undo) == 1 and undo[0].startswith("  bash ") and "setup.sh\" --restore \"" in undo[0],
          f"the one line naming --restore gives the whole command: {undo}")
    heading = [line for line in out.splitlines() if line.startswith("To undo this run")]
    check(len(heading) == 1 and "git's global core.hooksPath" in heading[0]
          and "settings.json" not in heading[0] and "added where nothing was stays" in heading[0],
          f"on a fresh home the undo names only what its backup holds, not settings.json: {heading}")
    check(f"Set DEV_ENV_JOURNAL_PATH={journal}" in out, "the first run says it set the journal path")

    again = run(home)
    settings2 = json.loads((claude / "settings.json").read_text(encoding="utf-8"))
    check(again.returncode == 0 and settings2 == settings, "a re-run leaves settings.json unchanged")
    fresh_words = [line for line in again.stdout.splitlines()
                   if line.lstrip().startswith(("Linked", "Created", "Seeded", "Recorded", "Set "))
                   or ("[dev-env-sync]" in line and "nothing changed" not in line)
                   or "[cloud-setup] Set " in line]
    check(not fresh_words and "Already linked scripts/" in again.stdout
          and "nothing changed" in again.stdout and "--restore" not in again.stdout
          and f"Already set: DEV_ENV_JOURNAL_PATH={journal}" in again.stdout,
          f"a re-run reports nothing as newly made: {fresh_words}")
    backup = claude / "backups" / "settings.cloud-setup.bak"
    check("DEV_ENV_JOURNAL_PATH" not in backup.read_text(encoding="utf-8"),
          "a re-run keeps the backup taken before the first edit")

    missing = run(Path(tmp) / "empty")
    check(missing.returncode != 0 and "no clone of brownm09/dev-env found" in missing.stderr
          and "Nothing was changed." in missing.stderr and not (Path(tmp) / "empty" / ".claude").exists(),
          "no attached dev-env clone -> a loud failure that says nothing was changed, and nothing was")

    check("[cloud-setup] Done: sessions here run the Claude Code hooks in ~/.claude/scripts" in result.stdout,
          "a full run ends by saying the hooks are active")

    # The wired hooks must start under python3 here, not only be named in settings.json.
    for event in ("SessionStart", "Stop"):
        command = settings["hooks"][event][0]["hooks"][0]["command"]
        ran = subprocess.run(command.split(), input="{}", capture_output=True, text=True,
                             timeout=120, env={**os.environ, "HOME": str(home)}, cwd=str(home))
        # The launcher exits 0 for a missing script too, so the path is checked here.
        script = Path(command.split()[2])
        check(script.is_file() and ran.returncode == 0 and "Traceback" not in ran.stderr,
              f"the first {event} hook loads {script.name} under python3 (exit {ran.returncode}) "
              f"{ran.stderr[-600:]}")

    # dev-env#1545: checking out another branch in the clone doesn't change the hooks that run.
    git = ["git", "-C", str(clone), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "-C", str(clone), "symbolic-ref", "HEAD", "refs/heads/main"], check=True)
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-qm", "main"], check=True)
    hook = Path(settings["hooks"]["SessionStart"][0]["hooks"][0]["command"].split()[2]).name
    subprocess.run(git + ["checkout", "-qb", "unreviewed"], check=True)
    with open(clone / "claude" / "scripts" / hook, "a", encoding="utf-8") as f:
        f.write("\n# UNREVIEWED-BRANCH-EDIT\n")
    subprocess.run(git + ["commit", "-qam", "unreviewed"], check=True)
    live = (claude / "scripts" / hook).read_text(encoding="utf-8")
    check("UNREVIEWED-BRANCH-EDIT" not in live,
          f"another branch checked out in the clone leaves the live {hook} unchanged")
    rerun = run(home)
    check(rerun.returncode == 0 and "UNREVIEWED-BRANCH-EDIT" in (claude / "scripts" / hook).read_text(
        encoding="utf-8"), "running the setup again takes the clone's current files")
    subprocess.run(git + ["checkout", "-q", "main"], check=True)
    # A worktree a session made inside the clone is a whole checkout: it stays out of the copy.
    (clone / ".claude" / "worktrees" / "some-session").mkdir(parents=True)
    (clone / ".claude" / "worktrees" / "some-session" / "big.txt").write_text("x\n", encoding="utf-8")
    run(home)
    check(not (pinned / ".claude" / "worktrees").exists(), "the clone's .claude/worktrees is not copied")

    for branch, warns in (("main", False), ("session-branch", True)):
        subprocess.run(["git", "-C", str(clone), "symbolic-ref", "HEAD", f"refs/heads/{branch}"],
                       check=True)
        on_branch = run(home)
        text = on_branch.stdout
        named = f"has branch {branch} checked out, not main" in text and "checkout main" in text
        check(on_branch.returncode == 0 and named is warns
              and (not warns or text.index("checked out, not main") < text.index("[cloud-setup] Done")),
              f"a dev-env clone on {branch} {'warns, naming it and the fix, before Done' if warns else 'does not warn'}")

    # Only the fork is attached: the message must name it as the reason.
    fork = run(home / "a-other")
    check(fork.returncode != 0 and "someone/dev-env" in fork.stderr and "Skipped" in fork.stderr,
          "a fork is refused, and the error names it and its origin")
    check("pa/ss" not in fork.stderr, "the skipped clone's credentials are not printed")

    # A path set by hand gets the same origin check as a found one.
    for name, value in (("DEV_ENV_REPO", home / "a-other" / "dev-env"),
                        ("DEV_ENV_JOURNAL_PATH", home / "a-other" / JOURNAL)):
        refused = run(home, **{name: str(value)})
        check(refused.returncode != 0 and f"{name}={value} is not a clone" in refused.stderr
              and "Nothing was changed." in refused.stderr,
              f"{name} naming someone else's clone is refused, saying nothing was changed")

    # The journal detached after an earlier run: the value left behind is named.
    shutil.rmtree(journal)
    stale = run(home)
    check(stale.returncode == 0 and f"still sets DEV_ENV_JOURNAL_PATH={journal}" in stale.stdout,
          "a journal gone since the last run is reported, with the stale value")
    check(stale.stdout.rstrip().splitlines()[-3].startswith("[cloud-setup] Done, but the journal is NOT set up"),
          "with no journal clone, the closing lines say the journal is not set up")

    # A home the sync refuses to rewrite: it holds the hooks back, and setup.sh carries on.
    clone_of(journal, f"https://github.com/brownm09/{JOURNAL}.git")
    held = run(Path(tmp) / "a&b", DEV_ENV_REPO=str(clone), DEV_ENV_JOURNAL_PATH=str(journal))
    check(held.returncode != 0 and "no dev-env hooks" in held.stderr,
          "hooks held back by the sync -> a loud failure, not a success line")

print(f"\nResults: {'FAIL' if FAIL else 'all passed'} ({FAIL} failed)")
sys.exit(1 if FAIL else 0)
