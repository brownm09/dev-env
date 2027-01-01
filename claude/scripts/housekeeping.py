#!/usr/bin/env python3
"""Checks behind the /housekeeping skill (dev-env#1714).

Purpose: report which Claude Code sessions meet the archive criteria a script can check, and
sort the folders under ~/Git into keep or delete; delete only paths the user picked, after
checking each one again.

Usage:
  py -3 housekeeping.py sessions --list-file <list_sessions.json>
        [--all | --descendants-of ID [--exclude-subtree ID ...] | --session ID ...] [--journal PATH]
        [--pr-repo ID=OWNER/NAME ...] [--log ~/.claude/workstreams/archive-audit.jsonl]
  py -3 housekeeping.py folders --list-file <list_sessions.json> [--root C:/Users/brown/Git] [--sizes]
  py -3 housekeeping.py delete --list-file <list_sessions.json> [--root <dir>] PATH [PATH ...]
  py -3 housekeeping.py assets --list-file <open list> --archived-file <list with archived>
        --session ID [--session ID ...] [--sizes]
  py -3 housekeeping.py delete --list-file <open list> --archived-file <list with archived>
        --assets-of ID [--assets-of ID ...]
  py -3 housekeeping.py audit --record-file <run.json> [--log ~/.claude/workstreams/archive-audit.jsonl]
  py -3 housekeeping.py audit-history --session ID [--session ID ...] [--log ...]
  py -3 housekeeping.py verify-request --session ID --event UUID --date YYYY-MM-DD
  py -3 housekeeping.py verify-request --session ID --find "<the owner's words>"

`sessions` reads a saved list_sessions result (include_archived false). The six archive criteria
are in the global CLAUDE.md (Session Summaries & Tile Tracking). This script checks what it can:
1 (every PR merged, when the session's repo and branch or PR are known), 5 (a line naming the PR
was added to a stub after the merge), whether the session is busy, and whether a child session
already fails. `met` is true only for a check that ran and passed; anything it could not check,
including criteria 2 (deployed), 3 (follow-ups filed), 4 (cards started) and each child's own
transcript criteria, comes back as null "needs-transcript" for the skill to settle. Criterion 5
cannot tell which session wrote the stub; the skill confirms that from the transcript. A session's
listed PR (prNumber carries no repo) is looked up in the repo `--pr-repo` names; without it, one not
from the session's branch leaves criteria 1 and 5 null. Criterion 5 reads the journal project of
each PR's own repo, including a composed day's merge line.
An open PR the session handed to a named successor leaves criterion 1 null, not false, when the
audit log has a handed-off line naming it and a stub line naming it was added after that; the skill
then confirms the successor holds it. `unpushed` is a blocker, not a criterion: archiving deletes
a clean worktree, so it fails while the session's worktree has a commit that no remote and no
merged PR holds, on its HEAD or any branch it acted on. A merged PR is found by branch name, or
by commit for a branch pushed under another name. In a worktree the app reused, commits from
before the reuse are an earlier user's: listed as inherited, not blocking (dev-env#1827). It
fetches each clone first (within a shared time budget) and fails, "could not confirm", when it
cannot fetch or read the branches.

`folders` prints one row per entry of --root. `offer` is true only for an entry that can be deleted
without losing work: an empty folder, a stray .log file, a copy of a repo with no .git, a clean
worktree whose commits are pushed or merged, or a GitHub clone with nothing uncommitted, unpushed
(after a fetch), stashed, in worktrees of its own, or in ignored files a build doesn't recreate.
A canonical clone, a clone named in a Switchyard config, a junction or symlink, a folder it can't
read, and anything an open session is using are never offered. In use means an open session's
folder is in it, a transcript was written for it in the last hour, or an open session's recent
transcript has a `git worktree add` naming it. A worktree or clone whose HEAD reflog or any file
changed inside the 24-hour idle window is not offered either (dev-env#1746).

`delete` classifies each path again and refuses any that is not offered. A registered worktree is
removed with `git worktree remove`; everything else with shutil.rmtree.

`assets` lists what each archived session left on disk (dev-env#1793): its worktree, any
worktree tied to it (by folder, by its branch in its own clone, or by an absolute path in its own
transcript's `git worktree add`), the local branches of both, and scratch files named
`<its worktree>_*`. It reads two list_sessions results: --list-file (include_archived false) for
the open sessions it protects, --archived-file (include_archived true) to look the archived ones
up. Each asset gets `delete`, `keep` (with why) or `gone`. Kept: anything an open session works in
or names in a `git worktree add`; the session's own folder when a transcript entry or its HEAD
reflog is newer than the session's last activity, and any other tied worktree touched inside the
24-hour idle window; anything a hand-over note, workstream or briefs file or handed-off audit line
names; a link; a worktree with uncommitted work, or commits only its HEAD or reflog hold that are
on no remote, in no merged PR and not on origin/<default> by diff; the default branch; a branch
another worktree has checked out; a branch whose reflog holds commits reset away that nothing else
has; and a branch with commits on no remote whose changes aren't on origin/<default> by diff. A
session still open is refused. `delete --assets-of` assesses again, checks each worktree once more
just before removing it, and deletes what is marked delete.

`audit` appends one JSON line per session to the archive audit log (dev-env#1735), from a run's
record; the record format is defined once, in the /housekeeping skill's Step 1.7. It writes a
record's lines in one call under a lock file, and renames the log with a timestamp once it passes
5 MB. It never refuses to log an archive that lacks an agreement or a confirmed criterion: it
writes it with a warning. `all_met` is null on a line that carries no criteria (a result line).
`audit-history` prints, for each session (one JSON line each), how many lines of each action the log holds and the last
time, e.g. how often a stub was already requested. To trace a session: grep its id in the log;
`unarchive_session` restores an archived one.

`verify-request` traces a standing request's event to the session it names (dev-env#1847): it finds
the session's transcript through the app's own session record and accepts only the session's own
event on that local date, either a message the person typed (origin `human`, with the blocks the
app inserts cut out) or a person's answer to an `AskUserQuestion` call the same session made. It
prints the typed text, or each question with its answer, for the caller to judge. Anything it
can't read or match is `verified: false` with a `why`. With `--find`, it prints
`{"found": [...], "why": ...}`: every event of the session whose owner's words hold those words,
ignoring case and spacing, that verifies (exit 1 when none), so a manager can read the uuid to
record.

Output is JSON on stdout. Exit 0 on success, 1 when delete refused or failed for any path,
verify-request did not verify or --find found nothing, 2 on bad input.
"""
from __future__ import annotations

import argparse
import functools
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _winsubp  # noqa: F401,E402  (UTF-8 decoding and no console flash for git/gh)
from _journal_canon import resolve_journal_path  # noqa: E402
from _worktree_liveness import (  # noqa: E402
    default_projects_root, newest_jsonl_mtime, transcript_dirs_for, worktree_session_is_live)
from _worktree_topology import DETACHED, parse_worktree_porcelain  # noqa: E402

BUSY_STATES = {"working", "needs_input"}
TRANSCRIPT_CRITERIA = ("2_deployed", "3_followups_filed", "4_cards_started")
LIVE_WINDOW_SECONDS = 3600
# A checkout touched this recently is never offered, whoever made it: a session that ran
# `git worktree add` outside its own folder has no transcript keyed to that folder (dev-env#1746).
# A day covers a session waiting on CI, a test slot or its user; a dead checkout waits one more sweep.
IDLE_WINDOW_SECONDS = 24 * 3600
# Open sessions' transcripts written this recently are read for `git worktree add <folder>`. It
# bounds the read on a canonical cwd's transcript folder, which holds every session ever run there.
TRANSCRIPT_LOOKBACK_SECONDS = 7 * 24 * 3600
SWITCHYARD_CONFIGS = (
    Path.home() / ".switchyard",
)
# A folder with no .git is a copy of a repo when most of its top-level names are tracked there.
# 0.6 separates the lifting-logbook copies (10 of 11 names match a later layout) from Home
# (an Obsidian vault, 0 match) with room for a repo whose layout moved on since the copy.
COPY_MATCH_RATIO = 0.6
# Folders a build or install recreates: losing them loses no work.
REBUILDABLE = {"node_modules", ".git", ".turbo", "dist", ".next", "coverage", "__pycache__"}


def run(args: list[str], cwd: str | None = None, timeout: float | None = 120,
        env: dict | None = None, input_text: str | None = None) -> subprocess.CompletedProcess:
    """A timeout comes back as exit code 124, so every caller treats it as a failed read.

    On a timeout the whole process tree is killed: `git fetch` starts helpers (git-remote-https,
    a credential manager, ssh) that hold the output pipes open, and killing git alone would leave
    the wait for those pipes unbounded. stdin is closed, so nothing can wait on a prompt.
    """
    proc = subprocess.Popen(args, cwd=cwd, stdin=subprocess.DEVNULL if input_text is None else subprocess.PIPE,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=env, start_new_session=os.name != "nt")
    try:
        out, err = proc.communicate(input=input_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        return subprocess.CompletedProcess(args, 124, "", f"timed out after {timeout} s")
    return subprocess.CompletedProcess(args, proc.returncode, out, err)


def kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()


def git(path: str | Path, *args: str) -> subprocess.CompletedProcess:
    return run(["git", "-C", str(path), *args])


def norm(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def is_under(child: str | Path, parent: str | Path) -> bool:
    c, p = norm(child), norm(parent)
    return c == p or c.startswith(p.rstrip("\\/") + os.sep)


# ---------------------------------------------------------------- sessions

def repo_slug(clone: str | Path) -> str | None:
    """owner/name from a clone's origin URL, or None."""
    r = git(clone, "remote", "get-url", "origin")
    if r.returncode != 0:
        return None
    m = re.search(r"github\.com[:/]([^/]+)/([^/\s]+?)(?:\.git)?/?$", r.stdout.strip())
    return f"{m.group(1)}/{m.group(2)}" if m else None


def canonical_clone_for(cwd: str) -> Path | None:
    """The clone a session's cwd belongs to: <clone>/.claude/worktrees/<name> or the clone itself."""
    p = Path(cwd)
    parts = p.parts
    for i in range(len(parts) - 2):
        if parts[i] == ".claude" and parts[i + 1] == "worktrees":
            return Path(*parts[:i])
    return p if (p / ".git").exists() else None


def gh_json(path: str):
    r = run(["gh", "api", path])
    if r.returncode != 0:
        raise RuntimeError(f"gh api {path}: {r.stderr.strip()[:200]}")
    return json.loads(r.stdout)


def fetch_prs(slug: str, branch: str | None, pr_number: int | None) -> list[dict]:
    """Every PR from the session's branch, plus its listed prNumber. REST only."""
    owner = slug.split("/")[0]
    prs: dict[int, dict] = {}
    if branch:
        for pr in gh_json(f"repos/{slug}/pulls?head={owner}:{branch}&state=all&per_page=50"):
            prs[pr["number"]] = pr
    if pr_number and pr_number not in prs:
        prs[pr_number] = gh_json(f"repos/{slug}/pulls/{pr_number}")
    return [
        {"number": n, "state": p.get("state"), "merged_at": p.get("merged_at"), "url": p.get("html_url"),
         "head_sha": (p.get("head") or {}).get("sha")}
        for n, p in sorted(prs.items())
    ]


def fetch_commit_prs(slug: str, sha: str) -> list[dict]:
    """The PRs GitHub ties to one commit, whatever their head branch is called. REST only."""
    return [{"number": p["number"], "merged_at": p.get("merged_at"), "head_sha": (p.get("head") or {}).get("sha")}
            for p in gh_json(f"repos/{slug}/commits/{sha}/pulls")]


def iso_epoch(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


_JOURNAL_LOGS: dict[tuple[str, str], tuple[float, list[tuple[int, str, str]]]] = {}
# A composed day, sessions/<project>/YYYY-MM-DD-<slug>.md: once a day is composed, its stubs' draft
# commits are reachable only through a composed/* tag, which a canonical may not have (dev-env#1776).
COMPOSED_DAY = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]-*.md"


def journal_added_lines(journal: str | Path, project: str, since: float) -> list[tuple[int, str, str]]:
    """(commit time, stub path, added line) for every stub line added since `since`.

    One `git log` per project, kept for the run and re-read only when an earlier merge needs older
    history. `--all` reaches draft branches and the composed/* tags; `--diff-filter=AM` skips the
    commit that composes a stub away (docs/REFERENCE.md#detail-session-archive).
    """
    key = (str(journal), project)
    cached = _JOURNAL_LOGS.get(key)
    if cached and cached[0] <= since:
        return cached[1]
    r = git(journal, "log", "--all", f"--since={datetime.fromtimestamp(since).isoformat()}",
            "--diff-filter=AM", "--format=@%ct", "-p", "-U0", "--", f"sessions/{project}/*.stub.md",
            f"sessions/{project}/{COMPOSED_DAY}")
    if r.returncode != 0:
        return []
    entries: list[tuple[int, str, str]] = []
    epoch, path = 0, None
    for line in r.stdout.splitlines():
        if line.startswith("@") and line[1:].isdigit():
            epoch, path = int(line[1:]), None
        elif line.startswith("+++ b/"):
            path = line[6:]
        elif path and line.startswith("+") and not line.startswith("+++"):
            entries.append((epoch, path, line[1:]))
    _JOURNAL_LOGS[key] = (since, entries)
    return entries


def journal_stubs_after(journal: str | Path, project: str, pr: int, merged_epoch: float) -> list[str]:
    """Stubs with a line added after `merged_epoch` that names `pr`.

    Only added lines count: a stub written at PR open and later edited for something else still
    names the PR in its unchanged lines, and that edit is not a merge update. Whose stub it is
    can't be told from here; the skill confirms that.
    """
    since = merged_epoch - 60
    # A bare "#N" (the project's own PR in its own journal folder), "<project>#N" or the PR's URL;
    # "other-repo#N" and another repo's URL don't count.
    mentions = re.compile(rf"(?:(?<![\w.-])#|(?<![\w.-]){re.escape(project)}#|/{re.escape(project)}/pull/){pr}(?!\d)",
                          re.IGNORECASE)
    found: list[str] = []
    for epoch, path, text in journal_added_lines(journal, project, since):
        # Composing copies in every stub line, the PR-open ones too: a composed line counts only
        # when it records the merge.
        if not path.endswith(".stub.md") and not re.search(r"merg", text, re.IGNORECASE):
            continue
        if epoch >= since and path not in found and mentions.search(text):
            found.append(path)
    return found


def audit_log_entries(log: str | Path) -> list[dict]:
    """Every JSON object line of the audit log, the rotated files first (oldest name first)."""
    path = Path(log)
    files = sorted(path.parent.glob(f"{path.stem}-*{path.suffix}")) if path.parent.is_dir() else []
    entries = []
    for f in files + ([path] if path.exists() else []):
        # errors="replace": one bad byte in a rotated file, which never changes again, must not
        # stop every later run; the damaged line then fails to parse and is skipped.
        for raw in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if isinstance(line, dict):
                entries.append(line)
    return entries


def load_handoffs(log: str | Path) -> dict[str, list[dict]]:
    """The audit log's handed-off lines, keyed by the session that handed the work off.

    A line without a parseable `ts` or a list of string `items` is skipped with a warning: one bad
    line in a log several writers append to must not stop every session check.
    """
    out: dict[str, list[dict]] = {}
    for line in audit_log_entries(log):
        if line.get("action") != "handed-off":
            continue
        items = line.get("items")
        try:
            iso_epoch(line["ts"])
            ok = bool(line.get("successor")) and isinstance(items, list) and all(isinstance(i, str) for i in items)
        except (KeyError, TypeError, ValueError, AttributeError):
            ok = False
        if not ok:
            print(f"housekeeping: skipped a malformed handed-off line: {json.dumps(line)[:200]}", file=sys.stderr)
            continue
        out.setdefault(line.get("sessionId"), []).append(line)
    return out


# The app hands a reused worktree to a new session with this checkout (dev-env#1827).
REUSE_CHECKOUT = re.compile(r"checkout: moving from \S+ to [0-9a-f]{40}\^\{commit\}")


def reused_at(cwd: str, last_activity: str | None) -> float | None:
    """When the app handed this worktree to the session being checked: the newest reuse checkout
    in its HEAD reflog up to the session's last activity. None when there is none, or no last
    activity to tell this session's reuse from a later one's."""
    try:
        limit = iso_epoch(last_activity) + OWN_WRITE_SLACK_SECONDS if last_activity else None
    except ValueError:
        limit = None
    if limit is None:
        return None
    log = git(cwd, "log", "-g", "--date=unix", "--format=%gd%x09%gs", "HEAD")
    for line in log.stdout.splitlines() if log.returncode == 0 else []:  # newest first
        sel, _, subject = line.partition("\t")
        m = re.search(r"@\{(\d+)\}", sel)
        if m and int(m.group(1)) <= limit and REUSE_CHECKOUT.fullmatch(subject.strip()):
            return float(m.group(1))
    return None


def commit_times(cwd: str, shas: list[str]) -> dict[str, int] | None:
    """Each commit's committer time, or None when git can't read them."""
    r = run(["git", "-C", cwd, "log", "--stdin", "--no-walk=unsorted", "--format=%H %ct"],
            input_text="\n".join(shas) + "\n")
    if r.returncode != 0:
        return None
    return {h: int(t) for h, _, t in (line.partition(" ") for line in r.stdout.splitlines()) if t.isdigit()}


def unpushed_commits(cwd: str, slug: str | None, prs_for, commit_prs=None, last_activity: str | None = None,
                     inherited: list[str] | None = None) -> list[str] | str:
    """What archiving this session's worktree would lose: [] when nothing, a reason string when it
    could not be confirmed (a git or PR lookup failure, or a failed fetch).

    A branch tip whose PR has another head branch name is found by commit with `commit_prs`
    (dev-env#1827). In a worktree the app reused, commits made before it was handed to this
    session (committer time before the reuse checkout, `reused_at`) are an earlier user's: they go
    in `inherited`, not the result, and the folder's asset check keeps them. Without a reuse
    checkout or a last activity, nothing counts as inherited.

    Checks HEAD and, in a worktree, every branch the worktree acted on while it was checked out
    (its own HEAD reflog: a commit, reset, merge or rebase, not a checkout passing through), since
    `refs/heads` is shared with every other worktree. A main checkout checks only its current
    branch. Remote-tracking refs are fetched and pruned first, so a deleted remote branch doesn't
    count as a remote copy. A branch is safe when no commit on it is
    missing from every remote, or when a merged PR's head contains its tip (a squash merge leaves
    the branch's own commits on no remote).
    """
    dirs = git(cwd, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir")
    if dirs.returncode != 0:
        here = Path(cwd).resolve()
        if not any((d / ".git").exists() for d in (here, *here.parents)):
            return []  # a plain folder: archiving deletes no worktree
        # A .git that git can't read (a worktree whose registration was removed) still holds files.
        return "could not read the worktree: " + first_line(dirs.stderr)
    git_dir, common = (dirs.stdout.splitlines() + ["", ""])[:2]
    failed = fetch_remotes(cwd, common)
    if failed:
        return "fetch failed: " + failed
    current = git(cwd, "symbolic-ref", "-q", "--short", "HEAD").stdout.strip()
    names = {current} if current else set()
    detached: list[str] = []  # commits made with no branch checked out, which only the reflog keeps
    visited: set[str] = set()  # every branch the worktree had checked out, for merged-PR lookups
    if norm(git_dir) != norm(common):
        log = git(cwd, "reflog", "show", "--format=%H %gs", "HEAD")
        entries = [line.partition(" ")[::2] for line in reversed(log.stdout.splitlines())] if log.returncode == 0 else []
        moves = [re.match(r"checkout: moving from (\S+) to (\S+)$", subject) for _, subject in entries]
        first = next((m for m in moves if m), None)
        # A stretch between two checkouts was on a detached HEAD when the move that leaves it starts
        # from a full commit id: git writes the name typed when entering ("main", "origin/main",
        # "v1"), but always the id when leaving a detached HEAD. The last stretch is detached when
        # HEAD is now.
        on, stretch = (first.group(1) if first else current), []
        for (sha, _), m in zip(entries + [("", "")], moves + ["end"]):
            if m is None:
                stretch.append(sha)
                continue
            was_detached = (not current) if m == "end" else bool(re.fullmatch(r"[0-9a-f]{40}", m.group(1)))
            if was_detached:
                detached += stretch
            elif on:
                visited.add(on)
                if stretch:
                    names.add(on)
            if m != "end":
                on, stretch = m.group(2), []
    started = reused_at(cwd, last_activity) if norm(git_dir) != norm(common) else None

    def earlier_users(shas: list[str]) -> set[str] | str:
        """The commits among shas made before the reuse checkout."""
        if started is None or not shas:
            return set()
        times = commit_times(cwd, shas)
        if times is None:
            return "could not read the commit times"
        return {c for c in shas if c in times and times[c] < started}

    def in_merged_pr_by_commit(sha: str) -> bool | str:
        if not (slug and commit_prs):
            return False
        try:
            heads = [p["head_sha"] for p in commit_prs(slug, sha) if p.get("merged_at") and p.get("head_sha")]
        except RuntimeError as exc:
            return f"could not look up {sha[:7]}'s PRs: {exc}"
        return any(h == sha or git(cwd, "merge-base", "--is-ancestor", sha, h).returncode == 0 for h in heads)

    lost = []
    for ref in ["HEAD"] + sorted(f"refs/heads/{n}" for n in names):
        if ref == "HEAD" and current:
            continue  # HEAD is on a branch, which the loop checks by name
        tip = git(cwd, "rev-parse", "--verify", "-q", ref + "^{commit}")
        if tip.returncode != 0:
            continue  # a branch since deleted, or a commit id from a detached checkout
        count = git(cwd, "rev-list", "--count", ref, "--not", "--remotes")
        if count.returncode != 0:
            return f"could not count {ref}'s commits: " + first_line(count.stderr)
        if int(count.stdout.strip() or 0) == 0:
            continue
        branch = ref.removeprefix("refs/heads/")
        if ref != "HEAD" and slug:
            try:
                merged = [p["head_sha"] for p in prs_for(slug, branch, None) if p.get("merged_at") and p.get("head_sha")]
            except RuntimeError as exc:
                return f"could not look up {branch}'s PRs: {exc}"
            sha = tip.stdout.strip()
            if any(h == sha or git(cwd, "merge-base", "--is-ancestor", sha, h).returncode == 0 for h in merged):
                continue
        if started is not None:
            mine = git(cwd, "rev-list", ref, "--not", "--remotes")
            if mine.returncode != 0:
                return f"could not list {ref}'s commits: " + first_line(mine.stderr)
            shas = mine.stdout.split()
            old = earlier_users(shas)
            if isinstance(old, str):
                return old
            if shas and len(old) == len(shas):
                if inherited is not None:
                    inherited.append(f"{branch}: {len(shas)} commit(s) from before this session took over the worktree")
                continue
        found = in_merged_pr_by_commit(tip.stdout.strip())
        if isinstance(found, str):
            return found
        if found:
            continue
        lost.append(f"{branch}: {count.stdout.strip()} commit(s) on no remote")
    if detached:
        # --stdin: a long-lived worktree's reflog can hold more ids than a Windows command line.
        stdin = "\n".join(dict.fromkeys(detached)) + "\n--not\n--branches\n--remotes\n"
        left = run(["git", "-C", cwd, "rev-list", "--stdin"], input_text=stdin)
        if left.returncode != 0:
            return "could not list the detached commits: " + first_line(left.stderr)
        orphans = left.stdout.split()
        old = earlier_users(orphans)
        if isinstance(old, str):
            return old
        if old and inherited is not None:
            inherited.append(f"detached HEAD: {len(old)} commit(s) from before this session took over the worktree")
        orphans = [c for c in orphans if c not in old]
        if orphans and slug:
            # Commits carried onto a branch that was then squash-merged and deleted are in that PR.
            heads = []
            for b in sorted(visited):
                try:
                    heads += [p["head_sha"] for p in prs_for(slug, b, None) if p.get("merged_at") and p.get("head_sha")]
                except RuntimeError as exc:
                    return f"could not look up {b}'s PRs: {exc}"
            orphans = [c for c in orphans
                       if not any(git(cwd, "merge-base", "--is-ancestor", c, h).returncode == 0 for h in heads)]
        if orphans and slug and commit_prs:
            # Or pushed under a branch name this worktree never used: look the newest ones up by commit.
            # A tip is an orphan no other orphan names as a parent: every commit between a tip and an
            # older orphan is an orphan too. --stdin, as above, for a reflog longer than a command line.
            parents = run(["git", "-C", cwd, "log", "--stdin", "--no-walk=unsorted", "--format=%P"],
                          input_text="\n".join(orphans) + "\n")
            if parents.returncode != 0:
                return "could not list the detached commits' parents: " + first_line(parents.stderr)
            named = set(parents.stdout.split())
            for t in [c for c in orphans if c not in named]:
                found = in_merged_pr_by_commit(t)
                if isinstance(found, str):
                    return found
                if found:
                    orphans = [c for c in orphans if git(cwd, "merge-base", "--is-ancestor", c, t).returncode != 0]
        if orphans:
            lost.append(f"detached HEAD: {len(orphans)} commit(s) on no branch or remote")
    return lost


def first_line(text: str) -> str:
    return (text.strip().splitlines() or ["no detail"])[0][:200]


# Fetch results by clone: "" for a good fetch, else why it failed. One run fetches each clone once.
_FETCHED: dict[str, str] = {}
# The clones this run actually fetched (not passed over as fresh from the cache).
_FETCHED_LIVE: set[str] = set()
# A clone fetched successfully this recently, by any run, is not fetched again: the nightly routine
# runs the script once per manager, and every run would otherwise fetch every clone.
FETCH_CACHE = Path.home() / ".claude" / "scratch" / "housekeeping-fetch-times.json"
FETCH_FRESH_SECONDS = 600
# All fetches in one run share this budget, so a run stays under the Bash tool's 120 s default
# even when several clones are slow. A clone left unfetched is "could not confirm", never passed.
FETCH_BUDGET_SECONDS = 75
_FETCH_SPENT = [0.0]


def _fetch_times() -> dict:
    try:
        data = json.loads(FETCH_CACHE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def fetch_remotes(cwd: str, common_dir: str, fresh: bool = False) -> str:
    """Fetch and prune every remote once per clone, never prompting: "" on success, else why not.

    `--no-write-fetch-head` keeps this read-only check off the shared FETCH_HEAD of a canonical
    checkout. SSH runs in batch mode and HTTP gives up on a stalled transfer, and the whole tree is
    killed at the timeout (see run). `fresh` skips the cache of other runs' fetches: deleting a
    branch trusts its remote-tracking refs, which a remote branch deleted minutes ago leaves stale.
    """
    key = norm(common_dir)
    if key in _FETCHED and (not fresh or key in _FETCHED_LIVE):
        return _FETCHED[key]
    if not git(cwd, "remote").stdout.strip():
        _FETCHED[key] = ""
        _FETCHED_LIVE.add(key)
        return ""
    times = _fetch_times()
    if (not fresh and isinstance(times.get(key), (int, float))
            and time.time() - times[key] < FETCH_FRESH_SECONDS):
        _FETCHED[key] = ""
        return ""
    left = FETCH_BUDGET_SECONDS - _FETCH_SPENT[0]
    if left < 5:
        _FETCHED[key] = f"this run's {FETCH_BUDGET_SECONDS} s fetch budget was spent on other clones"
        return _FETCHED[key]
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never",
               GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=15")
    start = time.monotonic()
    done = run(["git", "-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=20", "-C", cwd, "fetch",
                "--all", "--prune", "--quiet", "--no-write-fetch-head"], timeout=min(60, left), env=env)
    _FETCH_SPENT[0] += time.monotonic() - start
    _FETCHED[key] = "" if done.returncode == 0 else first_line(done.stderr)
    _FETCHED_LIVE.add(key)
    if done.returncode == 0:
        times = dict(_fetch_times(), **{key: time.time()})
        try:
            FETCH_CACHE.parent.mkdir(parents=True, exist_ok=True)
            tmp = FETCH_CACHE.with_name(f"{FETCH_CACHE.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(times), encoding="utf-8")
            os.replace(tmp, FETCH_CACHE)
        except OSError:
            pass  # the cache only saves time
    return _FETCHED[key]


def assess_session(s: dict, by_parent: dict[str, list[dict]], *, journal: str, prs_for, journal_stubs,
                   handoffs: dict | None = None, commit_prs=None, _seen: set | None = None,
                   _memo: dict | None = None) -> dict:
    """Mechanical archive check for one session. prs_for/journal_stubs are injectable for tests.

    `met` is True only for a check that ran and passed; anything the script could not check is
    None (the skill settles it from the transcript), never True.
    """
    memo = _memo if _memo is not None else {}
    if s["sessionId"] in memo:
        return memo[s["sessionId"]]
    seen = _seen if _seen is not None else set()
    seen.add(s["sessionId"])
    crit: dict[str, dict] = {}

    state = s.get("state")
    crit["busy"] = ({"met": False, "why": f"session is {state}"} if state in BUSY_STATES
                    else {"met": None, "why": "needs-transcript: state unknown"} if not state
                    else {"met": True, "why": state})

    clone = canonical_clone_for(s.get("cwd") or "")
    slug = repo_slug(clone) if clone else None
    # The branch lives in the folder's repo. The listed prNumber carries no repo: a dev-env worktree
    # can list a switchyard PR, and dev-env has a PR of the same number. So it is looked up only in
    # the repo --pr-repo names (prRepo), or when it is one of the branch's own PRs (dev-env#1776).
    branch, number, pr_slug = s.get("branch"), s.get("prNumber"), s.get("prRepo")
    prs: list[dict] = []
    unplaced_why = f"PR #{number} is not from its branch, so its repo is unknown: run again with --pr-repo"
    if not (slug and branch) and not (pr_slug and number):
        if number:
            why = unplaced_why
        else:
            why = "no GitHub repo for its folder" if not slug else "no branch or PR to look up"
        crit["1_prs_merged"] = {"met": None, "why": "needs-transcript: " + why}
    else:
        try:
            prs = [dict(p, repo=slug) for p in prs_for(slug, branch, None)] if slug and branch else []
            if number and pr_slug and (pr_slug, number) not in {(p["repo"], p["number"]) for p in prs}:
                prs += [dict(p, repo=pr_slug) for p in prs_for(pr_slug, None, number)]
        except RuntimeError as exc:
            crit["1_prs_merged"] = {"met": False, "why": f"could not read PRs: {exc}"}
    unplaced = number if number and not pr_slug and number not in {p["number"] for p in prs} else None

    def ref(p):  # "#N" in the folder's repo, "owner/name#N" in another
        return f"#{p['number']}" if p["repo"] == slug else f"{p['repo']}#{p['number']}"

    if "1_prs_merged" not in crit:
        open_prs = [p for p in prs if p["state"] == "open"]
        # An open PR handed to a named successor counts when the audit log and a later stub line
        # both name it; whether the successor holds it is a transcript check (dev-env#1735).
        held, still_open = [], []
        for p in open_prs:
            pr_re = re.compile(rf"/{re.escape(p['repo'])}/pull/{p['number']}(?!\d)", re.IGNORECASE)
            h = next((h for h in (handoffs or {}).get(s["sessionId"], [])
                      if any(pr_re.search(str(i)) for i in h.get("items") or [])), None)
            stubs = journal_stubs(journal, p["repo"].split("/")[1], p["number"], iso_epoch(h["ts"])) if h else []
            if h and stubs:
                held.append(f"{ref(p)} to {h['successor']} ({h['ts']}; stubs {', '.join(stubs)})")
            else:
                still_open.append(ref(p) + ("" if not h else " (handed off, but no stub line after it)"))
        # A PR closed without merging may be abandoned work or a mistake: a person decides.
        closed = ", ".join(ref(p) for p in prs if p["state"] != "open" and not p["merged_at"])
        closed_why = f"closed without merging: {closed}; confirm the work was dropped on purpose" if closed else ""
        if still_open:
            crit["1_prs_merged"] = {"met": False, "why": "open: " + ", ".join(still_open)}
        elif held:
            crit["1_prs_merged"] = {"met": None, "why": "needs-transcript: confirm the successor holds "
                                    + "; ".join(held) + (f"; and {closed_why}" if closed else ""),
                                    "handed_off": held}
        elif closed:
            crit["1_prs_merged"] = {"met": None, "why": "needs-transcript: " + closed_why}
        elif prs:
            crit["1_prs_merged"] = {"met": True, "why": f"{len(prs)} merged"}
        else:
            crit["1_prs_merged"] = {"met": True, "why": "no PR from its branch"}
        if unplaced and crit["1_prs_merged"]["met"] is not False:
            c1 = crit["1_prs_merged"]
            c1["why"] = ("needs-transcript: " + unplaced_why if c1["met"]
                         else f"{c1['why']}; and {unplaced_why}")
            c1["met"] = None

    merged = [p for p in prs if p["merged_at"]]
    if not merged:
        crit["5_journaled"] = {"met": True, "why": "nothing merged"}
    else:
        missing, stubs = [], []
        for p in merged:
            # The journal project of the PR's own repo, not the folder's.
            found = journal_stubs(journal, p["repo"].split("/")[1], p["number"], iso_epoch(p["merged_at"]))
            stubs += [s_ for s_ in found if s_ not in stubs]
            if not found:
                missing.append(ref(p))
        crit["5_journaled"] = (
            {"met": False, "why": "no stub after merge of " + ", ".join(missing)} if missing
            else {"met": True, "why": "confirm one is this session's: " + ", ".join(stubs), "stubs": stubs})
    if unplaced and crit["5_journaled"]["met"]:
        crit["5_journaled"] = {"met": None, "why": "needs-transcript: " + unplaced_why}

    cwd = s.get("cwd") or ""
    if not cwd or not Path(cwd).is_dir():
        crit["unpushed"] = {"met": True, "why": "no folder to lose"}
    else:
        inherited: list[str] = []
        lost = unpushed_commits(cwd, slug, prs_for, commit_prs, s.get("lastActivityAt"), inherited)
        crit["unpushed"] = ({"met": False, "why": "could not confirm: " + lost} if isinstance(lost, str)
                            else {"met": False, "why": "push or delete on purpose: " + "; ".join(lost)} if lost
                            else {"met": True, "why": "every commit is on a remote or in a merged PR"})
        if inherited and not isinstance(lost, str):
            # An earlier user's commits: a branch outlives its worktree, and the asset check keeps a
            # worktree whose commits are on no branch.
            if not lost:
                crit["unpushed"]["why"] = "every commit this session made is on a remote or in a merged PR"
            crit["unpushed"]["why"] += (". Not blocking: an earlier session's commits in this reused worktree, "
                                        "which archiving keeps on disk (a branch outlives its worktree, and the "
                                        "asset check keeps a worktree whose commits are on no branch): "
                                        + "; ".join(inherited))
            crit["unpushed"]["inherited"] = inherited

    children = [c for c in by_parent.get(s["sessionId"], []) if c["sessionId"] not in seen]
    not_ready, to_check = [], []
    for c in children:
        sub = assess_session(c, by_parent, journal=journal, prs_for=prs_for, journal_stubs=journal_stubs,
                             handoffs=handoffs, commit_prs=commit_prs, _seen=seen, _memo=memo)
        (not_ready if sub["verdict"] == "not-ready" else to_check).append(c["sessionId"])
    if not_ready:
        crit["6_children"] = {"met": False, "why": "not ready: " + "; ".join(not_ready), "children": not_ready}
    elif to_check:
        # A child's own criteria 2 to 4 are transcript checks too, so the skill checks each child.
        crit["6_children"] = {"met": None, "why": "needs-transcript: check each child", "children": to_check}
    else:
        crit["6_children"] = {"met": True, "why": "no open children"}

    for name in TRANSCRIPT_CRITERIA:
        crit[name] = {"met": None, "why": "needs-transcript"}

    verdict = "not-ready" if any(v["met"] is False for v in crit.values()) else "check-transcript"
    memo[s["sessionId"]] = result = {
        "sessionId": s["sessionId"], "title": s.get("title"), "pinned": bool(s.get("pinned")),
        "state": state, "repo": slug, "branch": s.get("branch"), "prs": prs,
        "criteria": crit, "verdict": verdict,
    }
    return result


def cmd_sessions(args) -> int:
    sessions = load_list(args.list_file)
    by_parent: dict[str, list[dict]] = {}
    # --exclude-subtree drops a session and everything under it, e.g. the current manager's tree
    # from a previous manager's descendants and children (dev-env#1735).
    excluded = set(args.exclude_subtree or [])
    for s in sessions:
        if s.get("startedBy") and s["sessionId"] not in excluded:
            by_parent.setdefault(s["startedBy"], []).append(s)
    ids = {s["sessionId"] for s in sessions}
    # list_sessions leaves out the calling session, so a manager checking its own tree passes an id
    # the list lacks; its children's startedBy still names it (dev-env#1776).
    missing = [i for i in (args.session or []) if i not in ids]
    if args.descendants_of and args.descendants_of not in ids and args.descendants_of not in by_parent:
        missing.append(args.descendants_of)
    pr_repos = {}
    for item in args.pr_repo or []:
        sid, _, repo = item.partition("=")
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise ValueError(f"--pr-repo {item}: expected <session-id>=<owner>/<name>")
        if sid not in ids:
            missing.append(sid)
        pr_repos[sid] = repo
    for s in sessions:
        if s["sessionId"] in pr_repos:
            s["prRepo"] = pr_repos[s["sessionId"]]
    if missing:
        raise ValueError(f"not in the list file: {', '.join(missing)} (use the full list, not linked only)")
    targets: list[dict] = [s for s in sessions if s["sessionId"] in set(args.session or [])]
    if args.descendants_of:
        queue = [args.descendants_of]
        while queue:
            for c in by_parent.get(queue.pop(), []):
                if c not in targets and c["sessionId"] not in excluded:
                    targets.append(c)
                    queue.append(c["sessionId"])
    if not args.session and not args.descendants_of:
        targets = sessions if args.all else [s for s in sessions if s.get("pinned")]
    journal = args.journal or resolve_journal_path()
    memo: dict = {}
    handoffs = load_handoffs(args.log)
    by_branch = functools.lru_cache(maxsize=None)(lambda slug, branch: fetch_prs(slug, branch, None))
    by_number = functools.lru_cache(maxsize=None)(lambda slug, n: fetch_prs(slug, None, n))

    def prs_for(slug, branch, pr_number):
        """fetch_prs, with the branch listing and each single-PR lookup cached apart, so criterion 1
        and the unpushed check share the one branch listing."""
        listed = by_branch(slug, branch) if branch else []
        if pr_number and pr_number not in {p["number"] for p in listed}:
            listed = sorted(listed + by_number(slug, pr_number), key=lambda p: p["number"])
        return listed
    commit_prs = functools.lru_cache(maxsize=None)(fetch_commit_prs)
    out = [assess_session(s, by_parent, journal=journal, prs_for=prs_for, journal_stubs=journal_stubs_after,
                          handoffs=handoffs, commit_prs=commit_prs, _memo=memo) for s in targets]
    json.dump(out, sys.stdout, indent=1)
    print()
    return 0


# ----------------------------------------------------------------- folders

def protected_paths() -> set[str]:
    """Folders named in a Switchyard config: Switchyard runs its workers there."""
    found: set[str] = set()
    for base in SWITCHYARD_CONFIGS:
        files = list(base.glob("*.json")) if base.is_dir() else []
        for f in files:
            try:
                text = f.read_text(encoding="utf-8")
            except OSError:
                continue
            for m in re.finditer(r'"([A-Za-z]:[/\\][^"]+)"', text):
                found.add(norm(m.group(1).replace("\\\\", "\\")))
    return found


def top_names(path: Path) -> set[str] | None:
    """The entry's top-level names, or None when it can't be read (never mistaken for empty)."""
    try:
        return {p.name for p in path.iterdir()}
    except OSError:
        return None


def is_link(path: Path) -> bool:
    """A symlink or a Windows junction: deleting through it would reach its target."""
    isjunction = getattr(os.path, "isjunction", None)  # Python 3.12+
    return path.is_symlink() or bool(isjunction and isjunction(path))


def work_left(path: Path) -> list[str]:
    """What deleting this checkout would lose: uncommitted changes, or ignored files that no build
    recreates (a .env, a local database). Empty when nothing would be lost."""
    r = git(path, "status", "--porcelain", "--ignored")
    if r.returncode != 0:
        return ["could not read git status"]
    dirty, ignored = False, []
    for line in r.stdout.splitlines():
        name = line[3:].strip('"').rstrip("/")
        if not line.startswith("!!"):
            dirty = True
        elif not REBUILDABLE.intersection(Path(name).parts):
            ignored.append(name)
    problems = ["uncommitted changes"] if dirty else []
    if ignored:
        more = f" and {len(ignored) - 3} more" if len(ignored) > 3 else ""
        problems.append("ignored files that would be lost: " + ", ".join(ignored[:3]) + more)
    return problems


def fetch_origin(clone: Path) -> bool:
    """Bring the clone's tracking refs up to date, so a commit on a branch deleted from the remote
    no longer looks pushed. False when the fetch fails."""
    return git(clone, "fetch", "--prune", "--quiet", "origin").returncode == 0


def newest_mtime(path: Path) -> float | None:
    newest = None
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in REBUILDABLE]
        for f in files:
            try:
                m = os.stat(os.path.join(root, f)).st_mtime
            except OSError:
                continue
            newest = m if newest is None or m > newest else newest
    return newest


def recent_activity(path: Path, git_dir: Path) -> str | None:
    """Why this checkout counts as in use by its last activity, or None when it is idle.

    Its HEAD reflog changes on every commit, checkout, reset or `worktree add`; a file changes on
    any edit. The folder walk runs only when the reflog is old, and only for a row about to be
    offered. A future time (clock skew) counts as recent: the side that keeps the folder.
    """
    now = time.time()
    try:
        reflog = (git_dir / "logs" / "HEAD").stat().st_mtime
    except OSError:
        reflog = None
    if reflog is not None and now - reflog < IDLE_WINDOW_SECONDS:
        what, when = "its HEAD reflog", reflog
    else:
        when = newest_mtime(path)
        if when is None or now - when >= IDLE_WINDOW_SECONDS:
            return None
        what = "a file in it"
    hours = IDLE_WINDOW_SECONDS // 3600
    return (f"recent activity: {what} changed {datetime.fromtimestamp(when):%Y-%m-%d %H:%M}, inside the "
            f"{hours}-hour idle window; a session may be working in it")


# `git worktree add` and its arguments, up to the end of the shell command: a JSON string's quote,
# an escaped newline (not the `\\n` of an escaped Windows path such as `Git\\new-wt`), or a command
# separator. A backtick or `<` placeholder marks prose quoting the command (a rule, a brief), not a
# command that ran: calibrated on 318 open sessions' transcripts (dev-env#1746).
WORKTREE_ADD = re.compile(r'worktree\s+add\s+(?![<`])([^"`\r\n]*?)(?=["`\r\n]|(?<!\\)\\n|&&|\|\||;|$)')


def transcript_worktree_adds(sessions: list[dict], projects_root: Path | None = None) -> list[str]:
    """The arguments of every `git worktree add` in an open session's recent transcripts.

    A session working on another repo makes its worktree outside its own folder, so only its
    transcript ties the two together (dev-env#1746). Each session's transcript folders come from its
    cwd; subagent transcripts are included. Unreadable files are skipped: the idle window still
    holds back anything recently made.
    """
    root = Path(projects_root) if projects_root else default_projects_root()
    cutoff = time.time() - TRANSCRIPT_LOOKBACK_SECONDS
    dirs = {norm(d): d for s in sessions if s.get("cwd") for d in transcript_dirs_for(s["cwd"], root)}
    found: list[str] = []
    for d in dirs.values():
        try:
            files = [p for p in d.rglob("*.jsonl") if p.stat().st_mtime >= cutoff]
        except OSError:
            continue
        for f in files:
            # Line by line: a transcript can be tens of MB, and the command never spans lines.
            try:
                with f.open(encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if "worktree" in line:
                            found += [m.group(1) for m in WORKTREE_ADD.finditer(line)]
            except OSError:
                continue
    return found


def named_by_worktree_add(name: str, adds: list[str]) -> bool:
    """True when a `git worktree add` names a folder with this name as the last part of a path, by
    any path spelling, a trailing separator included (a clone's name inside a longer path doesn't
    count). A same-named folder under another root also matches: the side that keeps it."""
    pat = re.compile(rf"(?:^|[\s/\\']){re.escape(name)}(?![\w.-])(?![\\/]+[^\s'\\/])", re.IGNORECASE)
    return any(pat.search(a) for a in adds)


def folder_size(path: Path) -> int | None:
    if os.name != "nt":
        return None
    try:
        r = run(["robocopy", str(path), "C:\\none", "/L", "/E", "/XJ", "/BYTES", "/NFL", "/NDL", "/NJH", "/R:0", "/W:0"])
    except subprocess.TimeoutExpired:
        return None
    m = re.search(r"Bytes\s*:\s*(\d+)", r.stdout)
    return int(m.group(1)) if m else None


def merged_or_pushed(path: Path, slug: str | None, branch: str | None, prs_for) -> tuple[bool, str]:
    """True when losing this worktree loses no commit: HEAD is on a remote branch, or its PR merged."""
    r = git(path, "branch", "-r", "--contains", "HEAD")
    if r.returncode == 0 and r.stdout.strip():
        return True, "HEAD is on " + r.stdout.split()[0]
    if slug and branch:
        try:
            prs = prs_for(slug, branch, None)
        except RuntimeError as exc:
            return False, f"could not read PRs: {exc}"
        if prs and all(p["merged_at"] for p in prs):
            return True, "PR " + ", ".join(f"#{p['number']}" for p in prs) + " merged"
    return False, "commits not on any remote branch"


def classify(entry: Path, *, canonicals: dict[str, set[str]], protected: set[str], live_cwds: list[str],
             prs_for=None, live_check=None, describe: bool = True, worktree_adds: list[str] = (),
             slug_of=repo_slug) -> dict:
    """One row for one entry of the root folder. Apart from `git fetch` on an extra clone, it only
    reads. `describe` adds a stale copy's newest-file date, which walks the whole folder. `slug_of`
    is `repo_slug`, or scan's copy that reads each clone's origin once (dev-env#1777)."""
    row: dict = {"path": str(entry), "name": entry.name, "offer": False}
    if is_link(entry):
        row.update(category="link", why="a junction or symlink: deleting it could reach its target; check by hand")
        return row
    if entry.is_file():
        row["category"] = "stray-file"
        row["offer"] = entry.suffix.lower() == ".log"
        row["why"] = "log file" if row["offer"] else "not a log file: check by hand"
        return row
    dot_git = entry / ".git"
    slug = slug_of(entry) if dot_git.is_dir() else None
    if slug and slug.split("/")[1].lower() == entry.name.lower():
        row.update(category="canonical", repo=slug, why="the main clone of " + slug)
        return row
    if norm(entry) in protected:
        row.update(category="tool-clone", why="named in a Switchyard config")
        return row
    users = [c for c in live_cwds if is_under(c, entry)]
    live_check = live_check or (lambda p: worktree_session_is_live(p, window_seconds=LIVE_WINDOW_SECONDS))
    if users or live_check(entry):
        row.update(category="in-use", why="an open session works in it, or one wrote to it in the last hour")
        return row
    if named_by_worktree_add(entry.name, worktree_adds):
        row.update(category="in-use", why="an open session's transcript has a `git worktree add` naming it")
        return row
    names = top_names(entry)
    if names is None:
        row.update(category="unknown", why="could not read the folder: check by hand")
        return row
    if not names:
        row.update(category="empty", offer=True, why="empty folder")
        return row
    if dot_git.is_dir():
        if not slug:
            row.update(category="unknown", why="a clone whose origin isn't on GitHub: check by hand")
            return row
        row.update(category="extra-clone", repo=slug)
        problems = work_left(entry)
        worktrees = git(entry, "worktree", "list", "--porcelain")
        if worktrees.returncode != 0 or worktrees.stdout.count("worktree ") > 1:
            problems.append("it has worktrees of its own")
        if not fetch_origin(entry):
            problems.append("could not fetch origin to check what is pushed")
        unpushed = git(entry, "log", "--branches", "HEAD", "--not", "--remotes", "--oneline")
        stash = git(entry, "stash", "list")
        if unpushed.returncode != 0 or unpushed.stdout.strip():
            problems.append("unpushed commits")
        if stash.returncode != 0 or stash.stdout.strip():
            problems.append("stashes")
        recent = None if problems else recent_activity(entry, dot_git)
        row["offer"] = not problems and not recent
        row["why"] = "; ".join(problems) if problems else recent or "clean, everything pushed"
        return row
    if dot_git.is_file():
        gitdir = Path(dot_git.read_text(encoding="utf-8", errors="replace").replace("gitdir:", "").strip())
        gitdir = gitdir if gitdir.is_absolute() else (entry / gitdir).resolve()  # worktree.useRelativePaths
        if not gitdir.exists():
            row.update(category="broken-worktree", why="its .git points at a missing folder; check by hand")
            return row
        branch = git(entry, "branch", "--show-current").stdout.strip() or None
        main_clone = gitdir.parent.parent.parent
        slug = slug_of(main_clone)
        row.update(category="worktree", repo=slug, branch=branch, main_clone=str(main_clone))
        problems = work_left(entry)
        if problems:
            row["why"] = "; ".join(problems)
            return row
        ok, why = merged_or_pushed(entry, slug, branch, prs_for or fetch_prs)
        recent = recent_activity(entry, gitdir) if ok else None
        row.update(offer=ok and not recent, why=recent or why)
        return row
    best = max(canonicals.items(), key=lambda kv: len((names - {"node_modules"}) & kv[1]), default=None)
    if best:
        repo_name, repo_names = best
        own = names - {"node_modules"}
        shared = own & repo_names
        if len(shared) >= 3 and len(shared) >= COPY_MATCH_RATIO * len(own):
            mtime = newest_mtime(entry) if describe else None
            when = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d") if mtime else "unknown"
            row.update(category="stale-copy", copy_of=repo_name, offer=True,
                       why=f"copy of {repo_name} with no .git; edits can't be checked, newest file {when}")
            return row
    row.update(category="unknown", why="not a repo or a known copy: check by hand")
    return row


def scan(root: Path, live_cwds: list[str], *, sizes: bool, prs_for=None, live_check=None,
         describe: bool = True, worktree_adds: list[str] = ()) -> list[dict]:
    entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    slugs: dict[str, str | None] = {}

    def slug_of(clone: Path) -> str | None:
        # Each git call is a process start, about 0.1 s and far more on a loaded machine: read
        # each clone's origin once, not again for each entry or worktree of it (dev-env#1777).
        key = norm(clone)
        if key not in slugs:
            slugs[key] = repo_slug(clone)
        return slugs[key]

    canonicals = {}
    for e in entries:
        if (e / ".git").is_dir():
            slug = slug_of(e)
            if slug and slug.split("/")[1].lower() == e.name.lower():
                tracked = git(e, "ls-tree", "--name-only", "HEAD").stdout.split()
                canonicals[e.name] = set(tracked) | {".git"}
    protected = protected_paths()
    rows = [classify(e, canonicals=canonicals, protected=protected, live_cwds=live_cwds,
                     prs_for=prs_for, live_check=live_check, describe=describe, worktree_adds=worktree_adds,
                     slug_of=slug_of)
            for e in entries]
    if sizes:
        for row in rows:
            if not row["offer"]:
                continue  # only an offered row needs a size, and a whole clone can take minutes
            p = Path(row["path"])
            row["bytes"] = p.stat().st_size if p.is_file() else folder_size(p)
    return rows


def open_sessions(sessions: list[dict]) -> list[dict]:
    """The sessions not archived: a list made with include_archived also holds archived ones."""
    return [s for s in sessions if not s.get("isArchived")]


def live_session_cwds(list_file: str) -> list[str]:
    """Every open session's folder, idle ones included: deleting it would break that session.
    list_sessions leaves out the session calling it, whose folder is this process's cwd."""
    return [s["cwd"] for s in open_sessions(load_list(list_file)) if s.get("cwd")] + [os.getcwd()]


def cmd_folders(args) -> int:
    rows = scan(Path(args.root), live_session_cwds(args.list_file), sizes=args.sizes,
                worktree_adds=transcript_worktree_adds(open_sessions(load_list(args.list_file))))
    json.dump(rows, sys.stdout, indent=1)
    print()
    return 0


def _force_remove(func, path, _exc):
    """rmtree error handler. A junction whose target can't be reached (an npm workspace link,
    WinError 1920) is removed as a link: rmdir deletes the junction itself, never its target.
    Anything else is retried after clearing the read-only bit."""
    try:
        os.rmdir(path)
        return
    except OSError:
        pass
    os.chmod(path, stat.S_IWRITE)
    func(path)


def long_path(p: Path) -> str:
    """The path with Windows' long-path prefix. abspath, never resolve(): resolving a link would
    hand rmtree the link's target."""
    s = os.path.abspath(p)
    return "\\\\?\\" + s if os.name == "nt" and not s.startswith("\\\\?\\") else s


# rmtree's error handler is `onexc` from Python 3.12 (`onerror` is deprecated); both pass it three
# arguments, the last of which _force_remove ignores.
RMTREE_HANDLER = "onexc" if sys.version_info >= (3, 12) else "onerror"


def cmd_delete(args) -> int:
    if args.assets_of:
        if args.paths:
            raise ValueError("give either paths or --assets-of, not both")
        if not args.archived_file:
            raise ValueError("--assets-of needs --archived-file (a list made with include_archived true)")
        return delete_assets(args)
    if not args.paths:
        raise ValueError("give the paths to delete, or --assets-of")
    root = Path(args.root)
    # One fresh scan for the whole call: classifying an entry needs the whole root (which entries
    # are main clones), and a scan per path costs a minute each on a large ~/Git.
    current = {norm(r["path"]): r for r in scan(root, live_session_cwds(args.list_file), sizes=False,
                                                    describe=False,
                                                    worktree_adds=transcript_worktree_adds(
                                                        open_sessions(load_list(args.list_file))))}
    results, failed = [], False
    for raw in args.paths:
        p = Path(raw)
        if (not is_under(p, root) or norm(p) == norm(root)
                or not is_under(os.path.realpath(p), os.path.realpath(root))):
            results.append({"path": raw, "deleted": False, "why": "not inside --root"})
            failed = True
            continue
        rows = current.get(norm(p), {"offer": False, "why": "not an entry of --root"})
        if not rows["offer"]:
            results.append({"path": raw, "deleted": False, "why": "refused: " + rows.get("why", "")})
            failed = True
            continue
        try:
            if rows["category"] == "worktree":
                # No timeout: a worktree with a large node_modules takes minutes, and killing it
                # halfway leaves a half-removed worktree.
                r = run(["git", "-C", rows["main_clone"], "worktree", "remove", str(p)], timeout=None)
                if r.returncode != 0:
                    raise OSError(r.stderr.strip())
            elif p.is_file():
                p.unlink()
            else:
                shutil.rmtree(long_path(p), **{RMTREE_HANDLER: _force_remove})
            results.append({"path": raw, "deleted": not p.exists(), "category": rows["category"]})
            failed |= p.exists()
        except OSError as exc:
            results.append({"path": raw, "deleted": False, "why": str(exc)[:300]})
            failed = True
    json.dump(results, sys.stdout, indent=1)
    print()
    return 1 if failed else 0


# ------------------------------------------------------------------ assets

WORKSTREAMS_DIR = Path.home() / ".claude" / "workstreams"
SCRATCH_DIR = Path.home() / ".claude" / "scratch"
# A transcript written this long after an archived session's last activity is another session's.
OWN_WRITE_SLACK_SECONDS = 120


def notes_roots() -> list[Path]:
    """Every shared notes folder the desktop app keeps, where hand-over notes are written."""
    base = os.environ.get("LOCALAPPDATA")
    return sorted((Path(base) / "Claude-Data").glob("*/side-session-notes")) if base else []


def handover_texts() -> list[tuple[str, str]]:
    """(file, text) of every hand-over note, workstream file, briefs file and hand-over record."""
    files = sorted(WORKSTREAMS_DIR.glob("*.md")) + sorted((WORKSTREAMS_DIR / "handovers").rglob("*.md"))
    for root in notes_roots():
        files += sorted(root.rglob("*.md"))
    out = []
    for f in files:
        try:
            out.append((str(f), f.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            continue
    return out


def named_by(token: str, texts: list[tuple[str, str]], handed_off: list[str]) -> str | None:
    """Where a note, Queue row, brief or handed-off audit line names this folder or branch."""
    pat = re.compile(rf"(?<![\w.-]){re.escape(token)}(?![\w-])", re.IGNORECASE)
    if any(pat.search(i) for i in handed_off):
        return "a handed-off line in the archive audit log names it"
    hit = next((f for f, text in texts if pat.search(text)), None)
    return f"{hit} names it" if hit else None


def default_branch(clone: Path) -> str:
    ref = git(clone, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD").stdout.strip()
    return ref.removeprefix("refs/remotes/origin/") or "main"


def gitq(path: str | Path, *args: str) -> subprocess.CompletedProcess:
    """git with every path quoted in ASCII (`core.quotePath`), whatever the user's config: a
    non-ASCII name then never passes through the locale's decoding, and stays the same string in
    every command's output, so names from two commands compare equal."""
    return run(["git", "-c", "core.quotePath=true", "-C", str(path), *args])


def tree_blobs(clone: Path, ref: str) -> dict[str, str] | None:
    """Quoted path -> blob id for every file at the ref, or None when it can't be read."""
    r = gitq(clone, "ls-tree", "-r", "--full-tree", ref)
    if r.returncode != 0:
        return None
    out = {}
    for line in r.stdout.splitlines():
        meta, _, path = line.partition("\t")
        if path:
            out[path] = meta.split()[-1]
    return out


def patch_ids(clone: Path, *args: str) -> list[tuple[str, str]] | None:
    """(patch id, commit) for each commit of `git <args>` (a `diff` or `log -p`), or None. Bytes
    pass straight from git to `git patch-id`: a patch's content is in no known encoding."""
    try:
        src = subprocess.run(["git", "-C", str(clone), *args], capture_output=True, timeout=120)
        if src.returncode != 0:
            return None
        ids = subprocess.run(["git", "-C", str(clone), "patch-id", "--stable"], input=src.stdout,
                             capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        return None
    if ids.returncode != 0:
        return None
    lines = ids.stdout.decode("ascii", "replace").splitlines()
    return [(line.split()[0], line.split()[-1]) for line in lines if line.strip()]


# A file list longer than this is not passed to `git log` as pathspecs (Windows' command line).
PATHSPEC_LIMIT = 200


def content_on_main(clone: Path, ref: str, main: str) -> bool:
    """True when the ref's changes since it left origin/<main> are on main by diff, not ancestry,
    as a squash merge leaves them: every file it changed has the same blob on main as at the ref,
    or one commit on main since then has the same patch over those files (the squash commit, when
    main later changed the same files)."""
    base = git(clone, "merge-base", ref, f"origin/{main}")
    if base.returncode != 0:
        return False
    base = base.stdout.strip()
    changed = gitq(clone, "diff", "--name-only", "--no-renames", base, ref)
    if changed.returncode != 0:
        return False
    files = [f for f in changed.stdout.splitlines() if f]
    if not files:
        return True
    at_ref, on_main = tree_blobs(clone, ref), tree_blobs(clone, f"origin/{main}")
    if at_ref is not None and on_main is not None and all(at_ref.get(f) == on_main.get(f) for f in files):
        return True
    mine = patch_ids(clone, "diff", "--no-renames", base, ref)
    if not mine:
        return False
    # Restrict the log to those files when their names are plain (unquoted) and few.
    spec = (["--", *files] if len(files) <= PATHSPEC_LIMIT and not any(f.startswith('"') for f in files)
            else [])
    theirs = patch_ids(clone, "--literal-pathspecs", "log", "-p", "--no-renames", "--format=commit %H",
                       f"{base}..origin/{main}", *spec)
    return bool(theirs) and any(pid == mine[0][0] for pid, _ in theirs)


def head_in_merged_pr(path: Path, slug: str | None) -> bool:
    """True when GitHub lists a merged PR holding the worktree's HEAD commit. A squash-merged
    branch deleted after the merge leaves no branch to look the PR up by."""
    sha = git(path, "rev-parse", "HEAD").stdout.strip()
    if not slug or not sha:
        return False
    try:
        return any(p.get("merged_at") for p in gh_json(f"repos/{slug}/commits/{sha}/pulls"))
    except (RuntimeError, ValueError):
        return False


def detached_beyond_head(path: Path) -> bool:
    """True when the worktree's reflog holds a commit no branch, remote or its HEAD reaches."""
    log = git(path, "reflog", "show", "--format=%H", "HEAD")
    if log.returncode != 0:
        return True
    stdin = "\n".join(dict.fromkeys(log.stdout.split())) + "\n--not\nHEAD\n--branches\n--remotes\n"
    left = run(["git", "-C", str(path), "rev-list", "--stdin"], input_text=stdin)
    return left.returncode != 0 or bool(left.stdout.strip())


def branch_reflog_lost(clone: Path, name: str, main: str) -> str | None:
    """Why deleting the branch would lose commits its reflog alone holds, or None. `git branch -D`
    deletes the reflog too, so a commit reset or amended away, on no other branch or remote, would
    go with it. A commit whose patch is on the branch or on origin/<main> (a rebase's old copy, or
    one squashed in alone) is not counted."""
    log = git(clone, "reflog", "show", "--format=%H", f"refs/heads/{name}")
    if log.returncode != 0:
        return "could not confirm: could not read its reflog"
    shas = list(dict.fromkeys(log.stdout.split()))
    if not shas:
        return None
    left = run(["git", "-C", str(clone), "rev-list", "--no-merges", "--stdin"],
               input_text="\n".join(shas) + "\n--not\n--branches\n--remotes\n")
    if left.returncode != 0:
        return "could not confirm: could not read its reflog"
    orphans = left.stdout.split()
    if not orphans:
        return None
    if len(orphans) > PATHSPEC_LIMIT:
        return f"could not confirm: its reflog holds {len(orphans)} commits no branch or remote has"
    mine = patch_ids(clone, "log", "-p", "--no-walk=unsorted", "--format=commit %H", *orphans)
    dates = git(clone, "log", "--no-walk=unsorted", "--format=%ct", *orphans)
    if mine is None or dates.returncode != 0:
        return "could not confirm: could not read its reflog"
    since = min(int(d) for d in dates.stdout.split())
    known = patch_ids(clone, "log", "-p", "--no-merges", "--format=commit %H", f"--since={since}",
                      f"refs/heads/{name}", f"origin/{main}")
    if known is None:
        return "could not confirm: could not read its reflog"
    seen = {pid for pid, _ in known}
    lost = [sha for pid, sha in mine if pid not in seen]
    return (f"its reflog holds {len(lost)} commit(s) reset or amended away that no branch or remote has, "
            f"such as {lost[0][:9]}") if lost else None


def canonical_clones(root: Path, slug_of=repo_slug) -> list[Path]:
    out = []
    for e in sorted(root.iterdir(), key=lambda p: p.name.lower()) if root.is_dir() else []:
        if (e / ".git").is_dir() and not is_link(e):
            slug = slug_of(e)
            if slug and slug.split("/")[1].lower() == e.name.lower():
                out.append(e)
    return out


class AssetRun:
    """What one `assets` or `delete --assets-of` run reads once and shares across sessions: the
    clones under --root, each clone's worktree list, its GitHub slug and its default branch."""

    def __init__(self, root: Path):
        self._worktrees: dict[str, list[dict]] = {}
        self._slugs: dict[str, str | None] = {}
        self._mains: dict[str, str] = {}
        self.clones = {norm(c): c for c in canonical_clones(root, self.slug)}  # slugs read once (#1777)

    def add_clone(self, clone: Path) -> None:
        self.clones.setdefault(norm(clone), clone)

    def worktrees(self, clone: Path) -> list[dict]:
        """The clone's worktrees, the main checkout first, as `git worktree list` gives them."""
        key = norm(clone)
        if key not in self._worktrees:
            r = git(clone, "worktree", "list", "--porcelain")
            self._worktrees[key] = parse_worktree_porcelain(r.stdout) if r.returncode == 0 else []
        return self._worktrees[key]

    def slug(self, clone: Path) -> str | None:
        key = norm(clone)
        if key not in self._slugs:
            self._slugs[key] = repo_slug(clone)
        return self._slugs[key]

    def main(self, clone: Path) -> str:
        key = norm(clone)
        if key not in self._mains:
            self._mains[key] = default_branch(clone)
        return self._mains[key]


def clone_of(cwd: str) -> tuple[Path | None, bool]:
    """(the main clone a session's folder belongs to, whether the folder is a linked worktree).
    Read from git while the folder exists, so any layout counts; a removed folder falls back to
    the <clone>/.claude/worktrees/<name> layout."""
    p = Path(cwd)
    if (p / ".git").exists():
        r = git(p, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if r.returncode == 0:
            common = Path(r.stdout.strip())
            return (common.parent if common.name == ".git" else None), (p / ".git").is_file()
    clone = canonical_clone_for(cwd)
    return clone, bool(clone) and norm(clone) != norm(cwd)


def add_paths(adds: list[str]) -> set[str]:
    """The absolute folder paths `git worktree add` arguments name, normalised. A relative path
    can't be resolved without the folder the command ran in, so it ties nothing."""
    home = str(Path.home()).replace("\\", "/")
    out = set()
    for a in adds:
        for tok in re.findall(r"'[^']*'|\S+", a.replace("\\\\", "\\")):
            tok = re.sub(r"^(?:~|\$HOME|\$\{HOME\})(?=[/\\]|$)", lambda _m: home, tok.strip("'"))
            tok = re.sub(r"^/([a-zA-Z])(?=/|$)", r"\1:", tok)  # Git Bash's /c/... form
            if re.match(r"^[A-Za-z]:[/\\]", tok) or (os.name != "nt" and tok.startswith("/")):
                out.add(norm(tok))
    return out


def git_dir_of(path: str | Path) -> Path | None:
    r = git(path, "rev-parse", "--absolute-git-dir")
    return Path(r.stdout.strip()) if r.returncode == 0 else None


def reflog_after(path: str, last_activity: str | None) -> str | None:
    """Why the archived session's own folder counts as in use from its HEAD reflog, or None: a
    commit, checkout or reset there after the session's last activity was someone else's. An entry
    that neither moves HEAD nor carries a message is a tool touching the ref, not work: one landed
    in every worktree at once on 2026-12-26 and kept them all. With no last activity to compare,
    the idle window decides."""
    gd = git_dir_of(path)
    if gd is None:
        return "could not confirm: could not read its git folder"
    try:
        own = iso_epoch(last_activity) + OWN_WRITE_SLACK_SECONDS if last_activity else None
    except ValueError:
        own = None
    if own is None:
        return recent_activity(Path(path), gd)
    log = git(path, "log", "-g", "--date=unix", "--format=%gd%x09%H%x09%gs", "-n", "200", "HEAD")
    if log.returncode != 0:
        return None  # no reflog: nothing happened there
    entries = [line.split("\t", 2) for line in log.stdout.splitlines() if line.count("\t") >= 2]
    for i, (sel, sha, subject) in enumerate(entries):
        m = re.search(r"@\{(\d+)\}", sel)
        if not m or int(m.group(1)) <= own:
            break  # newest first: the rest are older
        older = entries[i + 1][1] if i + 1 < len(entries) else None
        if subject.strip() or sha != older:
            return "its HEAD reflog has an entry after this session's last activity"
    return None


def worktree_loses(path: Path, clone: Path, ctx: AssetRun) -> str | None:
    """What removing this worktree would lose, or None. Its branch stays in the clone's shared
    refs/heads (the branch's own row decides that), so what goes is its uncommitted and ignored
    files and the commits only its HEAD or HEAD reflog hold. HEAD's commits are safe when a merged
    PR holds them or their content is on origin/<default> by diff (a squash merge)."""
    problems = work_left(path)
    if problems:
        return "; ".join(problems)
    common = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    failed = fetch_remotes(str(path), common.stdout.strip() if common.returncode == 0 else str(clone / ".git"))
    if failed:
        return f"could not confirm: could not fetch: {failed}"
    only = git(path, "rev-list", "--count", "HEAD", "--not", "--remotes", "--branches")
    if only.returncode != 0:
        return "could not confirm: could not list its commits"
    n, main = only.stdout.strip(), ctx.main(clone)
    if n != "0" and not (head_in_merged_pr(path, ctx.slug(clone)) or content_on_main(path, "HEAD", main)):
        return f"{n} commit(s) only its HEAD holds, on no remote, in no merged PR and not on origin/{main}"
    if detached_beyond_head(path):
        return "its HEAD reflog holds commits no branch or remote has"
    return None


TRANSCRIPT_TIMESTAMP = re.compile(r'"timestamp"\s*:\s*"([^"]+)"')
TRANSCRIPT_TAIL_BYTES = 256 * 1024


def own_write_only(path: str, last_activity: str | None) -> str | None:
    """Why the folder counts as in use from its transcripts, or None. A transcript entry up to the
    archived session's own last activity is its own; a later one within the hour is someone
    else's. Entry times, not file times: archiving stops the session's process, which appends a
    closing summary line with no timestamp after its last activity."""
    try:
        own = iso_epoch(last_activity) + OWN_WRITE_SLACK_SECONDS if last_activity else 0
    except ValueError:
        own = 0
    since = max(own, time.time() - LIVE_WINDOW_SECONDS)
    for d in transcript_dirs_for(path, default_projects_root()):
        m = newest_jsonl_mtime(d)
        if m is None or m <= since:
            continue
        for f in Path(d).rglob("*.jsonl"):
            try:
                if f.stat().st_mtime <= since:
                    continue
                with f.open("rb") as fh:
                    fh.seek(max(0, f.stat().st_size - TRANSCRIPT_TAIL_BYTES))
                    tail = fh.read().decode("utf-8", errors="replace")
            except OSError:
                return "a transcript was written for it in the last hour and could not be read"
            for t in TRANSCRIPT_TIMESTAMP.findall(tail):
                try:
                    if iso_epoch(t) > since:
                        return "a transcript entry was written for it after this session's last activity"
                except ValueError:
                    continue
    return None


def assess_assets(s: dict, *, ctx: AssetRun, live_cwds: list[str], others_adds: list[str],
                  texts: list[tuple[str, str]], handed_off: list[str], prs_for, sizes: bool) -> list[dict]:
    """Every disk asset an archived session left, each with an action: delete, keep (with why)
    or gone. Assets: its worktree, worktrees tied to it (by its folder, by its branch in its own
    clone, or by an absolute path in its own transcript's `git worktree add`), the local branches
    of both, and scratch files named for its worktree. A worktree row carries `_recheck`, run again
    just before it is removed."""
    cwd = s.get("cwd") or ""
    last = s.get("lastActivityAt")
    own_clone, in_worktree = clone_of(cwd) if cwd else (None, False)
    if own_clone and own_clone.is_dir():
        ctx.add_clone(own_clone)
    # Its own transcripts only when its folder is a worktree: a main clone's transcript folder
    # holds every session ever run there.
    own_adds = add_paths(transcript_worktree_adds([s])) if in_worktree else set()
    live_real = [os.path.realpath(c) for c in live_cwds]

    def in_use(path: str) -> str | None:
        real = os.path.realpath(path)
        if any(is_under(c, real) for c in live_real):
            return "an open session works in it"
        if named_by_worktree_add(Path(path).name, others_adds):
            return "an open session's transcript has a `git worktree add` naming it"
        why = own_write_only(path, last)
        if why or not Path(path).exists():
            return why
        if norm(path) == norm(cwd):
            return reflog_after(path, last)
        # Tied some other way: nothing says when the session last used it, so the idle window does.
        gd = git_dir_of(path)
        return recent_activity(Path(path), gd) if gd else "could not confirm: could not read its git folder"

    # Candidate worktrees: (path, branch, clone)
    tied: dict[str, tuple[str, str, Path]] = {}
    checked_out: dict[tuple[str, str], list[str]] = {}
    for clone in list(ctx.clones.values()):
        same_clone = own_clone is not None and norm(clone) == norm(own_clone)
        for i, w in enumerate(ctx.worktrees(clone)):
            branch = w["branch"] if w["branch"] not in ("", DETACHED) else ""
            if branch:
                checked_out.setdefault((norm(clone), branch), []).append(w["path"])
            if i == 0:
                continue  # the main checkout
            by_branch = (in_worktree and same_clone and branch and branch == s.get("branch")
                         and branch != ctx.main(clone))
            if norm(w["path"]) == norm(cwd) or by_branch or norm(w["path"]) in own_adds:
                tied[norm(w["path"])] = (w["path"], branch, clone)
    if in_worktree and norm(cwd) not in tied and own_clone:
        tied[norm(cwd)] = (cwd, "", own_clone)  # its own worktree, already removed or unregistered

    rows: list[dict] = []
    deleting: set[str] = set()
    for key, (path, branch, clone) in tied.items():
        p = Path(path)
        row = {"kind": "worktree", "path": path, "repo": ctx.slug(clone), "branch": branch or None,
               "main_clone": str(clone)}
        rows.append(row)
        if not p.exists():
            row.update(action="gone", why="already removed")
            continue
        why = ("a junction or symlink" if is_link(p) else None) or in_use(path)
        why = why or named_by(p.name, texts, handed_off) or (named_by(branch, texts, handed_off) if branch else None)
        why = why or worktree_loses(p, clone, ctx)
        if why:
            row.update(action="keep", why=why)
            continue
        row.update(action="delete", why="clean, and every commit is on a remote, a branch or a merged PR")
        row["_recheck"] = (lambda p=p, path=path, clone=clone:
                           "; ".join(work_left(p)) or in_use(path) or worktree_loses(p, clone, ctx))
        if sizes:
            row["bytes"] = folder_size(p)
        deleting.add(key)

    branches = {(norm(c), b): (c, b) for _, b, c in tied.values() if b}
    if in_worktree and s.get("branch") and own_clone and own_clone.is_dir():
        branches.setdefault((norm(own_clone), s["branch"]), (own_clone, s["branch"]))
    for (ckey, name), (clone, _) in sorted(branches.items()):
        row = {"kind": "branch", "branch": name, "repo": ctx.slug(clone), "main_clone": str(clone)}
        rows.append(row)
        ref = f"refs/heads/{name}"
        tip = git(clone, "rev-parse", "--verify", "-q", ref)
        if tip.returncode != 0:
            row.update(action="gone", why="no such local branch")
            continue
        main = ctx.main(clone)
        users = [p for p in checked_out.get((ckey, name), []) if norm(p) not in deleting]
        why = ("the default branch" if name == main else
               f"checked out at {users[0]}" if users else named_by(name, texts, handed_off))
        if not why:
            failed = fetch_remotes(str(clone), str(clone / ".git"), fresh=True)
            why = f"could not confirm: could not fetch: {failed}" if failed else None
        why = why or branch_reflog_lost(clone, name, main)
        if why:
            row.update(action="keep", why=why)
            continue
        count = git(clone, "rev-list", "--count", ref, "--not", "--remotes")
        sha = tip.stdout.strip()
        slug = ctx.slug(clone)
        if count.returncode == 0 and count.stdout.strip() == "0":
            row.update(action="delete", why="every commit is on a remote")
            continue
        try:
            merged = [p for p in (prs_for(slug, name, None) if slug else []) if p.get("merged_at")]
        except RuntimeError as exc:
            row.update(action="keep", why=f"could not look up its PRs: {exc}")
            continue
        pr = next((p for p in merged if p.get("head_sha") and (
            p["head_sha"] == sha or git(clone, "merge-base", "--is-ancestor", sha, p["head_sha"]).returncode == 0)),
            None)
        if pr:
            row.update(action="delete", why=f"its tip is in merged PR #{pr['number']}")
        elif content_on_main(clone, ref, main):
            row.update(action="delete", why=f"its changes are on origin/{main} (by diff)")
        else:
            row.update(action="keep", why=f"{count.stdout.strip() or 'some'} commit(s) on no remote, "
                                          f"and its changes are not on origin/{main}")

    if in_worktree:
        name = Path(cwd).name
        own = next((r for r in rows if r["kind"] == "worktree" and norm(r["path"]) == norm(cwd)), None)
        held = in_use(cwd) or (own["why"] if own and own["action"] == "keep" else None)
        for f in sorted(SCRATCH_DIR.glob(f"{glob_escape(name)}_*")) if SCRATCH_DIR.is_dir() else []:
            if f.is_file() and not is_link(f):
                why = f"its worktree is kept: {held}" if held else named_by(f.name, texts, handed_off)
                rows.append({"kind": "scratch", "path": str(f), "bytes": f.stat().st_size,
                             "action": "keep" if why else "delete", "why": why or "named for its worktree"})
    return rows


def public(rows: list[dict]) -> list[dict]:
    """The rows without their internal `_` keys, for output."""
    return [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]


def glob_escape(name: str) -> str:
    return re.sub(r"([\[\]*?])", r"[\1]", name)


def assess_archived(args, sizes: bool) -> list[dict]:
    """Rows for each --session/--assets-of id; refuses a session that is still open.

    Two lists, because they answer different questions: --list-file (include_archived false) is
    the authority on which sessions are open and so protected, and --archived-file (include_archived
    true) only looks the archived sessions up. A list with archived sessions can be cut short by
    its limit, which must never leave an open session unprotected."""
    live = open_sessions(load_list(args.list_file))
    open_ids = {s["sessionId"] for s in live}
    by_id = {s["sessionId"]: s for s in load_list(args.archived_file)}
    ids = list(dict.fromkeys(args.session if args.cmd == "assets" else args.assets_of))
    missing = [i for i in ids if i not in by_id and i not in open_ids]
    if missing:
        raise ValueError(f"not in --archived-file: {', '.join(missing)} (list with include_archived true)")
    live_cwds = [s["cwd"] for s in live if s.get("cwd")] + [os.getcwd()]
    others_adds = transcript_worktree_adds(live + [{"cwd": os.getcwd()}])
    texts = handover_texts()
    handed_off = [i for lines in load_handoffs(AUDIT_LOG).values() for line in lines for i in line["items"]]
    cached = functools.lru_cache(maxsize=None)(lambda slug, branch: fetch_prs(slug, branch, None))
    ctx = AssetRun(Path(args.root))
    out = []
    for sid in ids:
        s = by_id.get(sid) or {}
        if sid in open_ids or not s.get("isArchived"):
            out.append({"sessionId": sid, "title": s.get("title"), "refused": "still open: archive it first",
                        "assets": []})
            continue
        rows = assess_assets(s, ctx=ctx, live_cwds=live_cwds, others_adds=others_adds, texts=texts,
                             handed_off=handed_off, prs_for=lambda slug, branch, _n: cached(slug, branch),
                             sizes=sizes)
        out.append({"sessionId": sid, "title": s.get("title"), "cwd": s.get("cwd"), "assets": rows})
    return out


def cmd_assets(args) -> int:
    out = assess_archived(args, sizes=args.sizes)
    total = sum(r.get("bytes") or 0 for o in out for r in o["assets"] if r["action"] == "delete")
    json.dump({"sessions": [dict(o, assets=public(o["assets"])) for o in out], "delete_bytes": total},
              sys.stdout, indent=1)
    print()
    return 0


def asset_key(r: dict) -> tuple:
    return (r["kind"], norm(r["path"]) if r.get("path") else "", norm(r["main_clone"]) if r.get("main_clone") else "",
            r.get("branch") if r["kind"] == "branch" else "")


def remove_worktree(r: dict) -> tuple[bool, str]:
    """`git worktree remove` without --force: it refuses a worktree with untracked or modified
    files. A failure may leave the folder half deleted (a file Windows holds open), so its
    report names the step to finish by hand."""
    done = run(["git", "-C", r["main_clone"], "worktree", "remove", r["path"]], timeout=None)
    if done.returncode == 0 and not Path(r["path"]).exists():
        return True, ""
    by_hand = (f"if any of it is left, delete the folder {r['path']} by hand once nothing holds it open, "
               f"then run git -C {r['main_clone']} worktree prune")
    return False, f"{first_line(done.stderr) if done.returncode else 'the folder is still there'}; {by_hand}"


def delete_assets(args) -> int:
    """Assess each archived session's assets again and delete those marked delete: worktrees
    first (so their branches are no longer checked out), then branches, then scratch files.
    Each worktree is checked once more, and measured, just before it is removed. `git branch -D`
    refuses a branch any worktree has checked out; neither command moves any checkout's HEAD
    (ADR-091 Amendment 14). Each result is also written to stderr as it happens, so a run cut
    short by a timeout still shows what it did."""
    results, failed = [], False
    out = assess_archived(args, sizes=False)
    rows, seen = [], set()
    for r in (r for o in out for r in o["assets"] if r["action"] == "delete"):
        if asset_key(r) not in seen:
            seen.add(asset_key(r))
            rows.append(r)
    order = {"worktree": 0, "branch": 1, "scratch": 2}
    kept = [{"kind": r["kind"], "target": r.get("path") or r["branch"], "why": r["why"]}
            for o in out for r in o["assets"] if r["action"] == "keep"]
    for r in sorted(rows, key=lambda r: order[r["kind"]]):
        target = r.get("path") or r["branch"]
        size = r.get("bytes")
        if r["kind"] == "worktree":
            why = r["_recheck"]()
            if why:
                kept.append({"kind": "worktree", "target": target, "why": f"changed since it was assessed: {why}"})
                print(json.dumps(kept[-1]), file=sys.stderr, flush=True)
                continue
            size = folder_size(Path(r["path"]))
            ok, why = remove_worktree(r)
        elif r["kind"] == "branch":
            done = git(r["main_clone"], "branch", "-D", r["branch"])
            ok, why = done.returncode == 0, first_line(done.stderr)
        else:
            try:
                Path(r["path"]).unlink()
                ok, why = True, ""
            except OSError as exc:
                ok, why = False, str(exc)[:300]
        results.append({"kind": r["kind"], "target": target, "deleted": ok, "bytes": size,
                        **({} if ok else {"why": why})})
        print(json.dumps(results[-1]), file=sys.stderr, flush=True)
        failed |= not ok
    refused = [{"sessionId": o["sessionId"], "why": o["refused"]} for o in out if o.get("refused")]
    json.dump({"deleted": results, "kept": kept, "refused": refused,
               "delete_bytes": sum(d.get("bytes") or 0 for d in results if d["deleted"])}, sys.stdout, indent=1)
    print()
    return 1 if failed or refused else 0


# ------------------------------------------------------------------- audit

AUDIT_LOG = Path.home() / ".claude" / "workstreams" / "archive-audit.jsonl"
AUDIT_SOURCES = {"nightly", "sweep", "handover", "housekeeping"}
AUDIT_ACTIONS = {"will-archive", "archived", "archive-refused", "kept", "stub-requested", "handed-off"}
ARCHIVING = {"will-archive", "archived"}
AUDIT_ROTATE_BYTES = 5 * 1024 * 1024  # above this the log is renamed with a timestamp and restarted
ALL_CRITERIA = ("busy", "unpushed", "1_prs_merged", "2_deployed", "3_followups_filed", "4_cards_started",
                "5_journaled", "6_children")


def audit_lines(record: dict, now: str) -> list[dict]:
    """One log line per session in a run's record. Raises ValueError on a malformed record.

    It never refuses to log: an archive without every criterion met or without an agreement is
    written with a warning, because the log exists to trace exactly such a mistake.
    """
    if not isinstance(record, dict):
        raise ValueError("audit record must be a JSON object")
    for key in ("run", "source", "actor"):
        if not isinstance(record.get(key), str) or not record[key]:
            raise ValueError(f"audit record needs a non-empty string {key!r}")
    if not isinstance(record.get("sessions"), list):
        raise ValueError("audit record needs a 'sessions' list (it may be empty)")
    if record["source"] not in AUDIT_SOURCES:
        raise ValueError(f"source must be one of {sorted(AUDIT_SOURCES)}")
    agreement = record.get("agreement") or ""
    lines = []
    for s in record["sessions"]:
        if (not isinstance(s, dict) or not isinstance(s.get("sessionId"), str) or not s["sessionId"]
                or not isinstance(s.get("action"), str) or s["action"] not in AUDIT_ACTIONS):
            raise ValueError(f"each session needs a sessionId and an action in {sorted(AUDIT_ACTIONS)}: {s!r}")
        criteria = s.get("criteria") or {}
        if not isinstance(criteria, dict) or not all(isinstance(v, dict) for v in criteria.values()):
            raise ValueError(f"{s['sessionId']}: criteria must map each criterion to an object")
        if not criteria and s["action"] in {"will-archive", "kept", "stub-requested"}:
            raise ValueError(f"{s['sessionId']}: {s['action']} needs the criteria it was decided on")
        items = s.get("items")
        if s["action"] == "handed-off" and not (s.get("successor") and isinstance(items, list) and items
                                                and all(isinstance(i, str) and i for i in items)):
            raise ValueError(f"{s['sessionId']}: handed-off needs a successor and a non-empty items list")
        # null, not false, when a line carries no criteria (a result line): nothing was checked here.
        all_met = all((criteria.get(k) or {}).get("met") is True for k in ALL_CRITERIA) if criteria else None
        warnings = []
        if s["action"] in ARCHIVING and all_met is False:
            warnings.append("archived without every criterion confirmed met")
        if s["action"] in ARCHIVING and not agreement:
            warnings.append("archived without a recorded agreement")
        lines.append({"ts": now, "run": record["run"], "source": record["source"], "actor": record["actor"],
                      "agreement": agreement, "sessionId": s["sessionId"], "title": s.get("title"),
                      "action": s["action"], "all_met": all_met, "criteria": criteria,
                      "detail": s.get("detail"), "warnings": warnings,
                      **({"successor": s["successor"], "items": items} if s["action"] == "handed-off" else {})})
    return lines


class _audit_lock:
    """An operating-system lock on a file beside the log; waits up to WAIT seconds.

    The system releases it when the holder's handle closes, even if the writer dies, so no stale
    lock is ever taken over and two writers never both hold it.
    """
    WAIT = 30

    def __init__(self, log: Path):
        self.path = log.with_name(log.name + ".lock")

    def _try(self) -> bool:
        try:
            if os.name == "nt":
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def __enter__(self):
        self.fh = open(self.path, "a+b")
        deadline = time.monotonic() + self.WAIT
        while not self._try():
            if time.monotonic() > deadline:
                self.fh.close()
                raise OSError(f"audit log is locked: {self.path}")
            time.sleep(0.2)
        return self

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            self.fh.close()


def cmd_audit_history(args) -> int:
    """For each --session, how many lines of each action the log holds and when the last was: one
    JSON line per session, from one read of the log."""
    out: dict[str, dict[str, dict]] = {sid: {} for sid in args.session}
    for line in audit_log_entries(args.log):
        if line.get("sessionId") in out:
            entry = out[line["sessionId"]].setdefault(str(line.get("action")), {"count": 0, "last": None})
            entry["count"] += 1
            entry["last"] = max(entry["last"] or "", str(line.get("ts") or "")) or None
            if line.get("action") == "handed-off" and line.get("successor"):
                entry.setdefault("successors", [])
                if line["successor"] not in entry["successors"]:
                    entry["successors"].append(line["successor"])
    for sid, actions in out.items():
        print(json.dumps({"session": sid, "actions": actions}))
    return 0


def cmd_audit(args) -> int:
    record = json.loads(Path(args.record_file).read_text(encoding="utf-8"))
    lines = audit_lines(record, datetime.now().astimezone().isoformat(timespec="seconds"))
    log = Path(args.log)
    log.parent.mkdir(parents=True, exist_ok=True)
    if lines:
        # The routine, /housekeeping and /workstreams can write at once: hold a lock file and write
        # the whole record in one call, so no two records interleave.
        with _audit_lock(log):
            if log.exists() and log.stat().st_size > AUDIT_ROTATE_BYTES:
                try:
                    log.rename(log.with_name(f"{log.stem}-{datetime.now():%Y%m%d-%H%M%S}{log.suffix}"))
                except OSError as exc:  # another process has it open (Windows): rotate next time
                    print(f"housekeeping audit: could not rotate {log}: {exc}; appending", file=sys.stderr)
            with log.open("a", encoding="utf-8") as fh:
                fh.write("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines))
    for line in lines:
        for w in line["warnings"]:
            print(f"housekeeping audit: {line['sessionId']}: {w}", file=sys.stderr)
    json.dump({"log": str(log), "written": len(lines),
               "warnings": sum(len(x["warnings"]) for x in lines)}, sys.stdout)
    print()
    return 0


# --- verify-request: trace a standing request to the owner's own event (dev-env#1847) ----------------
# list_events shows no event uuids or tool results, so a request is traced in the session's own
# transcript, found through the app's session record. Fails closed: anything not read or not matched
# is "not verified", and the sweep archives nothing on it.
SESSION_ID_RE = re.compile(r"^local_[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
EVENT_ID_RE = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def app_records(session_id: str, app_root: Path | None = None) -> list[dict]:
    """The app's own records (``local_<id>.json``) for a session: the MSIX install's layout."""
    root = app_root or Path(os.environ.get("LOCALAPPDATA", "")) / "Claude-Data"
    out = []
    for f in root.glob(f"*/claude-code-sessions/*/*/{session_id}.json"):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(j, dict) and j.get("sessionId") == session_id:
            out.append(j)
    return out


def session_transcripts(session_id: str, app_root: Path | None = None,
                        projects_root: Path | None = None) -> tuple[set[str], list[Path], str]:
    """The session's CLI ids and transcript files from its app record, or a reason there are none."""
    records = app_records(session_id, app_root)
    if not records:
        return set(), [], "no app record for this session"
    cli_ids = {r.get(k) for r in records for k in ("cliSessionId", "lastAssistantCliSessionId")}
    cli_ids = {c for c in cli_ids if isinstance(c, str) and EVENT_ID_RE.match(c)}
    if not cli_ids:
        return set(), [], "the app record names no transcript"
    projects = projects_root or default_projects_root()
    files = sorted({p for c in cli_ids for p in projects.glob(f"*/{c}.jsonl")})
    return cli_ids, files, "" if files else "transcript file not found"


# Blocks the app inserts into a person's turn, quoting hooks, the app or other sessions: never the
# owner's words, so they are cut before matching or judging. An unclosed one is cut to the end.
APP_BLOCK_RE = re.compile(
    r"<(system-reminder|ci-monitor-event|side-sessions-event|cross-session-message)\b[^>]*>"
    r"(?:.*?</\1>|.*\Z)", re.S)


def owner_words(text: str) -> str:
    """The text a person typed, with the app's inserted blocks cut out."""
    return APP_BLOCK_RE.sub("", text).strip()


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def event_texts(e: dict) -> list[str]:
    """The owner's words an event carries: typed text, or the answers in an AskUserQuestion result."""
    content = (e.get("message") or {}).get("content")
    out = [content] if isinstance(content, str) else [
        b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text"]
    out = [owner_words(t) for t in out]
    result = e.get("toolUseResult")
    if isinstance(result, dict) and isinstance(result.get("answers"), dict):
        out += [str(a) for a in result["answers"].values()]
    return [t for t in out if t]


def _lines(files: list[Path], *needles: str):
    """(file, event) for each transcript line holding every needle, case-insensitively.

    Lines are decoded one at a time, so one damaged line costs only itself; a file that can't be
    opened raises OSError.
    """
    low = [n.casefold() for n in needles]
    for path in files:
        with path.open("rb") as fh:
            for raw in fh:
                try:
                    line = raw.decode("utf-8")
                except UnicodeDecodeError:
                    continue
                folded = line.casefold()
                if not all(n in folded for n in low):
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict):
                    yield path, e


def _calls(files: list[Path], ids: set[str]) -> dict[tuple[Path, str], tuple[str, dict]]:
    """(file, tool_use id) -> (tool name, calling event), for the ids asked for only."""
    out: dict[tuple[Path, str], tuple[str, dict]] = {}
    if not ids:
        return out
    for path, e in _lines(files, '"tool_use"'):
        if e.get("type") != "assistant":
            continue
        for b in (e.get("message") or {}).get("content") or []:
            if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id") in ids:
                out[(path, b["id"])] = (b.get("name") or "", e)
    return out


def _result_id(e: dict) -> str | None:
    content = (e.get("message") or {}).get("content")
    for b in content if isinstance(content, list) else []:
        if isinstance(b, dict) and b.get("type") == "tool_result":
            return b.get("tool_use_id") or ""
    return None


def _local_date(e: dict, tz) -> str | None:
    try:
        return datetime.fromisoformat(str(e.get("timestamp")).replace("Z", "+00:00")).astimezone(tz).strftime("%Y-%m-%d")
    except ValueError:
        return None


def _check(res: dict, found: list[tuple[Path, dict]], calls: dict, cli_ids: set[str], tz) -> dict:
    """Fill ``res`` with the verdict on one event (all its copies in ``found``). Fails closed."""
    def no(why: str) -> dict:
        res["why"] = why
        return res

    if not found:
        return no("event not found in the session's transcript")
    if len({json.dumps(e, sort_keys=True) for _, e in found}) > 1:
        return no("event appears more than once with different content")
    path, e = found[0]
    res["transcript"] = str(path)
    res["timestamp"] = e.get("timestamp")
    if e.get("type") != "user":
        return no(f"event is a {e.get('type')} event, not the person's turn")
    if e.get("isSidechain"):
        return no("event is a subagent's (sidechain), not the session's own")
    if e.get("sessionId") not in cli_ids:
        return no("event was copied from another session's transcript")
    date = _local_date(e, tz)
    if date is None:
        return no("event has no readable timestamp")
    if date != res["date"]:
        return no(f"event is dated {date}, not {res['date']}")
    content = (e.get("message") or {}).get("content")
    blocks = content if isinstance(content, list) else []
    if _result_id(e) is not None:
        if len(blocks) != 1:
            return no("event holds more than one block")
        b = blocks[0]
        if b.get("is_error"):
            return no("the question was dismissed or failed (is_error)")
        name, call = calls.get((path, b.get("tool_use_id") or ""), ("", {}))
        if not call:
            return no("no tool call in this transcript matches the result")
        if name != "AskUserQuestion":
            return no(f"event is the result of {name or 'an unnamed tool'}, not AskUserQuestion")
        if call.get("isSidechain") or call.get("sessionId") not in cli_ids:
            return no("the AskUserQuestion call is not the session's own")
        source = e.get("sourceToolAssistantUUID")
        if source and source != call.get("uuid"):
            return no("the result names a different calling event")
        decision = e.get("permissionDecision")
        if not isinstance(decision, dict) or decision.get("source") != "user_temporary" \
                or decision.get("decision") != "accept":
            return no("the answer is not recorded as given by a person (permissionDecision)")
        result = e.get("toolUseResult")
        answers = result.get("answers") if isinstance(result, dict) else None
        if not isinstance(answers, dict) or not answers:
            return no("the result carries no answers")
        res.update(kind="answer", verified=True, why="",
                   answers=[{"question": q, "answer": a} for q, a in answers.items()])
        if isinstance(result.get("annotations"), dict) and result["annotations"]:
            res["annotations"] = result["annotations"]
        return res
    origin = e.get("origin")
    if e.get("isMeta") or e.get("isCompactSummary"):
        return no("event is a hook, skill or summary message, not typed")
    if not isinstance(origin, dict) or origin.get("kind") != "human":
        kind = origin.get("kind") if isinstance(origin, dict) else None
        return no(f"event origin is {kind or 'not recorded'}, not human")
    if isinstance(content, str):
        text = content
    elif blocks and all(isinstance(b, dict) and b.get("type") == "text" for b in blocks):
        text = "\n".join(b.get("text", "") for b in blocks)
    else:
        return no("event holds no text")
    text = owner_words(text)
    if not text:
        return no("event holds only text the app inserted, nothing typed")
    res.update(kind="typed", verified=True, why="", text=text)
    return res


def find_requests(session_id: str, words: str, *, app_root: Path | None = None,
                  projects_root: Path | None = None, tz=None) -> dict:
    """Every verified owner event in the session whose words hold ``words``, oldest first.

    Lets a manager find the uuid to record. Matching ignores case and runs of whitespace, and only
    the owner's words count (typed text without the app's inserted blocks, or the answers). Each
    candidate is checked as verify_request checks it. Two passes over the transcript at most.
    Returns ``{"found": [...], "why": ...}``; ``why`` is set when the transcript can't be read.
    """
    cli_ids, files, why = session_transcripts(session_id, app_root, projects_root)
    if why:
        return {"found": [], "why": why}
    want = _norm(words)
    key = max(re.findall(r"[a-z0-9]+", want) or [""], key=len)  # ASCII: JSON may escape the rest
    by_uuid: dict[str, list[tuple[Path, dict]]] = {}
    try:
        for path, e in _lines(files, key):
            if e.get("type") == "user" and any(want in _norm(t) for t in event_texts(e)):
                by_uuid.setdefault(str(e.get("uuid")), []).append((path, e))
        calls = _calls(files, {i for found in by_uuid.values() for _, e in found if (i := _result_id(e))})
    except OSError as exc:
        return {"found": [], "why": f"transcript unreadable: {exc}"}
    out = []
    for uuid, found in by_uuid.items():
        res = {"verified": False, "kind": None, "session": session_id, "event": uuid,
               "date": _local_date(found[0][1], tz)}
        if _check(res, found, calls, cli_ids, tz)["verified"]:
            out.append(res)
    return {"found": out, "why": ""}


def verify_request(session_id: str, event_id: str, date: str, *, app_root: Path | None = None,
                   projects_root: Path | None = None, tz=None) -> dict:
    """Whether ``event_id`` is the owner's own turn in ``session_id``'s transcript, dated ``date``.

    Two kinds count: a message the person typed (the app records its origin as ``human``; blocks
    the app inserted are cut from it), and a person's answer to an ``AskUserQuestion`` call the same
    session made. A peer, hook or system message, any other tool's result, a subagent's (sidechain)
    event, an errored answer and one not recorded as a person's do not. ``date`` is the event's
    local date on this machine.
    """
    res = {"verified": False, "kind": None, "session": session_id, "event": event_id, "date": date}
    cli_ids, files, why = session_transcripts(session_id, app_root, projects_root)
    if why:
        res["why"] = why
        return res
    try:
        found = list(_lines(files, event_id))
        found = [(p, e) for p, e in found if e.get("uuid") == event_id]
        ids = {i for _, e in found if (i := _result_id(e))}
        calls = _calls(files, ids)
    except OSError as exc:
        res["why"] = f"transcript unreadable: {exc}"
        return res
    return _check(res, found, calls, cli_ids, tz)


def cmd_verify_request(args) -> int:
    finding = args.find is not None
    if (finding and (args.event or args.date)) or (not finding and not (args.event and args.date)):
        print("housekeeping: verify-request takes --event and --date, or --find", file=sys.stderr)
        return 2
    checks = [("--session", args.session, SESSION_ID_RE)]
    if not finding:
        checks += [("--event", args.event, EVENT_ID_RE), ("--date", args.date, DATE_RE)]
    bad = [f"{flag} {v!r}" for flag, v, rx in checks if not rx.match(v)]
    if bad or args.find == "":
        print("housekeeping: malformed " + (", ".join(bad) or "--find ''"), file=sys.stderr)
        return 2
    if finding:
        res = find_requests(args.session, args.find)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res["found"] else 1
    res = verify_request(args.session, args.event, args.date)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["verified"] else 1


def load_list(path: str) -> list[dict]:
    return parse_list(Path(path).read_text(encoding="utf-8"))


def parse_list(text: str) -> list[dict]:
    start = text.find("[")
    data = json.loads(text[start:] if start > 0 else text)
    # A saved tool result can be content blocks wrapping the JSON text: unwrap it.
    if isinstance(data, list) and data and all(isinstance(b, dict) and b.get("type") == "text" for b in data):
        return parse_list("".join(b.get("text", "") for b in data))
    if not isinstance(data, list) or not all(isinstance(s, dict) and "sessionId" in s for s in data):
        raise ValueError("list file is not a list_sessions result (a JSON array of sessions with sessionId)")
    return data


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sessions")
    s.add_argument("--list-file", required=True)
    s.add_argument("--all", action="store_true", help="every session, not only pinned ones")
    s.add_argument("--journal")
    s.add_argument("--descendants-of", help="check every descendant of this session id instead; the id "
                                            "may be missing from the list, which leaves out its caller")
    s.add_argument("--session", action="append", help="check only this session id (repeatable)")
    s.add_argument("--exclude-subtree", action="append",
                   help="leave out this session and its descendants, from the targets and from every "
                        "session's children (repeatable)")
    s.add_argument("--pr-repo", action="append", metavar="ID=OWNER/NAME",
                   help="the repo this session's listed PR is in, when not its folder's (repeatable)")
    s.add_argument("--log", default=str(AUDIT_LOG), help="audit log read for handed-off PRs")
    # folders and delete need the session list: a folder an open session uses is never offered.
    f = sub.add_parser("folders")
    f.add_argument("--root", default=str(Path.home() / "Git"))
    f.add_argument("--list-file", required=True)
    f.add_argument("--sizes", action="store_true")
    d = sub.add_parser("delete")
    d.add_argument("--root", default=str(Path.home() / "Git"))
    d.add_argument("--list-file", required=True)
    d.add_argument("--assets-of", action="append", metavar="ID",
                   help="delete what `assets` marks delete for this archived session (repeatable)")
    d.add_argument("--archived-file", help="with --assets-of: a list made with include_archived true")
    d.add_argument("paths", nargs="*")
    # assets and delete --assets-of take two lists: --list-file (include_archived false) says which
    # sessions are open and protected; --archived-file (include_archived true) looks the archived
    # sessions up.
    e = sub.add_parser("assets")
    e.add_argument("--root", default=str(Path.home() / "Git"))
    e.add_argument("--list-file", required=True)
    e.add_argument("--archived-file", required=True)
    e.add_argument("--session", required=True, action="append", help="an archived session id (repeatable)")
    e.add_argument("--sizes", action="store_true")
    a = sub.add_parser("audit")
    a.add_argument("--record-file", required=True)
    a.add_argument("--log", default=str(AUDIT_LOG))
    h = sub.add_parser("audit-history")
    h.add_argument("--session", required=True, action="append", help="repeatable")
    h.add_argument("--log", default=str(AUDIT_LOG))
    v = sub.add_parser("verify-request")
    v.add_argument("--session", required=True, help="the manager session (local_<uuid>) the request is in")
    v.add_argument("--event", help="the event uuid the standing-request line names")
    v.add_argument("--date", help="the line's date, YYYY-MM-DD, local time")
    v.add_argument("--find", metavar="WORDS", help="instead: list the session's verified owner events "
                                                   "holding these words, to find the uuid to record")
    args = ap.parse_args(argv)
    try:
        return {"sessions": cmd_sessions, "folders": cmd_folders, "delete": cmd_delete, "assets": cmd_assets,
                "audit": cmd_audit, "audit-history": cmd_audit_history,
                "verify-request": cmd_verify_request}[args.cmd](args)
    except (OSError, ValueError) as exc:
        print(f"housekeeping: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
