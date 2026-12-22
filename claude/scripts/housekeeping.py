#!/usr/bin/env python3
"""Checks behind the /housekeeping skill (dev-env#1714).

Purpose: report which Claude Code sessions meet the archive criteria a script can check, and
sort the folders under ~/Git into keep or delete; delete only paths the user picked, after
checking each one again.

Usage:
  py -3 housekeeping.py sessions --list-file <list_sessions.json> [--all] [--journal PATH]
  py -3 housekeeping.py folders [--root C:/Users/brown/Git] [--list-file <list_sessions.json>] [--sizes]
  py -3 housekeeping.py delete --root <dir> [--list-file <list_sessions.json>] PATH [PATH ...]

`sessions` reads a saved list_sessions result (include_archived false). The six archive criteria
are in the global CLAUDE.md (Session Summaries & Tile Tracking). This script settles three of
them: 1 (every PR merged), 5 (a stub added or changed after the merge names the PR) and 6 (every
child session is ready too), plus whether the session is busy. Criteria 2
(deployed), 3 (follow-ups filed) and 4 (cards started) need the transcript, so they come back as
"needs-transcript" for the skill to settle. Criterion 5 cannot tell which session wrote the stub;
the skill confirms that from the transcript.

`folders` prints one row per entry of --root. `offer` is true only for an entry that can be deleted
without losing work: an empty folder, a stray .log file, a copy of a repo with no .git, a clean
worktree whose commits are pushed or merged, or an extra clone with nothing unpushed. A canonical
clone, a clone named in a Switchyard config, anything dirty, and anything a live session is using
are never offered.

`delete` classifies each path again and refuses any that is not offered. A registered worktree is
removed with `git worktree remove`; everything else with shutil.rmtree.

Output is JSON on stdout. Exit 0 on success, 1 when delete refused or failed for any path, 2 on bad
input.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _winsubp  # noqa: F401,E402  (UTF-8 decoding and no console flash for git/gh)
from _journal_canon import resolve_journal_path  # noqa: E402
from _worktree_liveness import worktree_session_is_live  # noqa: E402

BUSY_STATES = {"working", "needs_input"}
STUB_CONTEXT_LINES = 2000  # longer than any stub, so a patch shows the whole file
TRANSCRIPT_CRITERIA = ("2_deployed", "3_followups_filed", "4_cards_started")
LIVE_WINDOW_SECONDS = 3600
SWITCHYARD_CONFIGS = (
    Path.home() / ".switchyard",
)
# A folder with no .git is a copy of a repo when most of its top-level names are tracked there.
# 0.6 separates the lifting-logbook copies (10 of 11 names match a later layout) from Home
# (an Obsidian vault, 0 match) with room for a repo whose layout moved on since the copy.
COPY_MATCH_RATIO = 0.6
SKIP_WALK = {"node_modules", ".git", ".turbo", "dist", ".next", "coverage"}


def run(args: list[str], cwd: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=120)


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
        {"number": n, "state": p.get("state"), "merged_at": p.get("merged_at"), "url": p.get("html_url")}
        for n, p in sorted(prs.items())
    ]


def iso_epoch(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def journal_stubs_after(journal: str | Path, project: str, pr: int, merged_epoch: float) -> list[str]:
    """Stubs written or changed after `merged_epoch` whose text names `pr`.

    The check docs/REFERENCE.md#detail-session-archive gives for criterion 5: `--all` reaches draft
    branches and the composed/* tags, and `--diff-filter=AM` skips the commit that composes a
    stub away. Whose stub it is can't be told from here; the skill confirms that.
    """
    # One call: each commit's patch with enough context to hold a whole stub, so a stub that
    # already named the PR before this edit still shows the mention.
    since = datetime.fromtimestamp(merged_epoch - 60).isoformat()
    r = git(journal, "log", "--all", f"--since={since}", "--diff-filter=AM", "--format=@%ct",
            "-p", f"-U{STUB_CONTEXT_LINES}", "--", f"sessions/{project}/*.stub.md")
    if r.returncode != 0:
        return []
    mentions = re.compile(rf"(?:#|/pull/){pr}(?!\d)")
    found: list[str] = []
    ok, path = False, None
    for line in r.stdout.splitlines():
        if line.startswith("@") and line[1:].isdigit():
            ok, path = int(line[1:]) >= merged_epoch - 60, None
        elif line.startswith("+++ b/"):
            path = line[6:]
        elif ok and path and path not in found and line[:1] in (" ", "+") and mentions.search(line):
            found.append(path)
    return found


def assess_session(s: dict, by_parent: dict[str, list[dict]], *, journal: str, prs_for, journal_stubs,
                   _seen: set | None = None) -> dict:
    """Mechanical archive check for one session. prs_for/journal_stubs are injectable for tests."""
    seen = _seen if _seen is not None else set()
    seen.add(s["sessionId"])
    crit: dict[str, dict] = {}

    state = s.get("state")
    crit["busy"] = ({"met": False, "why": f"session is {state}"} if state in BUSY_STATES
                    else {"met": True, "why": state or "state unknown"})

    clone = canonical_clone_for(s.get("cwd") or "")
    slug = repo_slug(clone) if clone else None
    prs: list[dict] = []
    if slug and (s.get("branch") or s.get("prNumber")):
        try:
            prs = prs_for(slug, s.get("branch"), s.get("prNumber"))
        except RuntimeError as exc:
            crit["1_prs_merged"] = {"met": False, "why": f"could not read PRs: {exc}"}
    if "1_prs_merged" not in crit:
        open_prs = [p for p in prs if p["state"] == "open"]
        if open_prs:
            crit["1_prs_merged"] = {"met": False, "why": "open: " + ", ".join(f"#{p['number']}" for p in open_prs)}
        elif prs:
            closed = [p for p in prs if not p["merged_at"]]
            why = f"{len(prs) - len(closed)} merged" + (f", {len(closed)} closed unmerged" if closed else "")
            crit["1_prs_merged"] = {"met": True, "why": why}
        else:
            crit["1_prs_merged"] = {"met": True, "why": "no PR" if slug else "no repo"}

    merged = [p for p in prs if p["merged_at"]]
    if not merged:
        crit["5_journaled"] = {"met": True, "why": "nothing merged"}
    else:
        project = slug.split("/")[1]
        missing, stubs = [], []
        for p in merged:
            found = journal_stubs(journal, project, p["number"], iso_epoch(p["merged_at"]))
            stubs += [s_ for s_ in found if s_ not in stubs]
            if not found:
                missing.append(p["number"])
        crit["5_journaled"] = (
            {"met": False, "why": "no stub after merge of " + ", ".join(f"#{n}" for n in missing)} if missing
            else {"met": True, "why": "confirm one is this session's: " + ", ".join(stubs), "stubs": stubs})

    children = [c for c in by_parent.get(s["sessionId"], []) if c["sessionId"] not in seen]
    not_ready = []
    for c in children:
        sub = assess_session(c, by_parent, journal=journal, prs_for=prs_for, journal_stubs=journal_stubs, _seen=seen)
        if sub["verdict"] == "not-ready":
            not_ready.append(c.get("title") or c["sessionId"])
    crit["6_children"] = ({"met": False, "why": "not ready: " + "; ".join(not_ready)} if not_ready
                          else {"met": True, "why": f"{len(children)} open children ready" if children else "no open children"})

    for name in TRANSCRIPT_CRITERIA:
        crit[name] = {"met": None, "why": "needs-transcript"}

    verdict = "not-ready" if any(v["met"] is False for v in crit.values()) else "check-transcript"
    return {
        "sessionId": s["sessionId"], "title": s.get("title"), "pinned": bool(s.get("pinned")),
        "state": state, "repo": slug, "branch": s.get("branch"), "prs": prs,
        "criteria": crit, "verdict": verdict,
    }


def cmd_sessions(args) -> int:
    sessions = load_list(args.list_file)
    by_parent: dict[str, list[dict]] = {}
    for s in sessions:
        if s.get("startedBy"):
            by_parent.setdefault(s["startedBy"], []).append(s)
    targets = sessions if args.all else [s for s in sessions if s.get("pinned")]
    journal = args.journal or resolve_journal_path()
    out = [assess_session(s, by_parent, journal=journal, prs_for=fetch_prs, journal_stubs=journal_stubs_after)
           for s in targets]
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


def top_names(path: Path) -> set[str]:
    try:
        return {p.name for p in path.iterdir()}
    except OSError:
        return set()


def newest_mtime(path: Path) -> float | None:
    newest = None
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in SKIP_WALK]
        for f in files:
            try:
                m = os.stat(os.path.join(root, f)).st_mtime
            except OSError:
                continue
            newest = m if newest is None or m > newest else newest
    return newest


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
             prs_for=None, live_check=None) -> dict:
    """One row for one entry of the root folder. Pure apart from git/gh/filesystem reads."""
    row: dict = {"path": str(entry), "name": entry.name, "offer": False}
    if entry.is_file():
        row["category"] = "stray-file"
        row["offer"] = entry.suffix.lower() == ".log"
        row["why"] = "log file" if row["offer"] else "not a log file: check by hand"
        return row
    dot_git = entry / ".git"
    slug = repo_slug(entry) if dot_git.is_dir() else None
    if slug and slug.split("/")[1].lower() == entry.name.lower():
        row.update(category="canonical", repo=slug, why="the main clone of " + slug)
        return row
    if norm(entry) in protected:
        row.update(category="tool-clone", why="named in a Switchyard config")
        return row
    users = [c for c in live_cwds if is_under(c, entry)]
    live_check = live_check or (lambda p: worktree_session_is_live(p, window_seconds=LIVE_WINDOW_SECONDS))
    if users or live_check(entry):
        row.update(category="in-use", why="a live session is using it")
        return row
    names = top_names(entry)
    if not names:
        row.update(category="empty", offer=True, why="empty folder")
        return row
    if dot_git.is_dir():
        dirty = git(entry, "status", "--porcelain").stdout.strip()
        unpushed = git(entry, "log", "--branches", "--not", "--remotes", "--oneline").stdout.strip()
        stash = git(entry, "stash", "list").stdout.strip()
        row.update(category="extra-clone", repo=slug)
        problems = [w for w, bad in (("uncommitted changes", dirty), ("unpushed commits", unpushed),
                                     ("stashes", stash)) if bad]
        row["offer"] = not problems
        row["why"] = "; ".join(problems) if problems else "clean, everything pushed"
        return row
    if dot_git.is_file():
        gitdir = dot_git.read_text(encoding="utf-8", errors="replace").replace("gitdir:", "").strip()
        if not Path(gitdir).exists():
            row.update(category="broken-worktree", why="its .git points at a missing folder; check by hand")
            return row
        branch = git(entry, "branch", "--show-current").stdout.strip() or None
        main_clone = Path(gitdir).parent.parent.parent
        slug = repo_slug(main_clone)
        row.update(category="worktree", repo=slug, branch=branch, main_clone=str(main_clone))
        if git(entry, "status", "--porcelain").stdout.strip():
            row["why"] = "uncommitted changes"
            return row
        ok, why = merged_or_pushed(entry, slug, branch, prs_for or fetch_prs)
        row.update(offer=ok, why=why)
        return row
    best = max(canonicals.items(), key=lambda kv: len((names - {"node_modules"}) & kv[1]), default=None)
    if best:
        repo_name, repo_names = best
        own = names - {"node_modules"}
        shared = own & repo_names
        if len(shared) >= 3 and len(shared) >= COPY_MATCH_RATIO * len(own):
            mtime = newest_mtime(entry)
            when = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d") if mtime else "unknown"
            row.update(category="stale-copy", copy_of=repo_name, offer=True,
                       why=f"copy of {repo_name} with no .git; edits can't be checked, newest file {when}")
            return row
    row.update(category="unknown", why="not a repo or a known copy: check by hand")
    return row


def scan(root: Path, live_cwds: list[str], *, sizes: bool, prs_for=None, live_check=None) -> list[dict]:
    entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    canonicals = {}
    for e in entries:
        if (e / ".git").is_dir():
            slug = repo_slug(e)
            if slug and slug.split("/")[1].lower() == e.name.lower():
                tracked = git(e, "ls-tree", "--name-only", "HEAD").stdout.split()
                canonicals[e.name] = set(tracked) | {".git"}
    protected = protected_paths()
    rows = [classify(e, canonicals=canonicals, protected=protected, live_cwds=live_cwds,
                     prs_for=prs_for, live_check=live_check) for e in entries]
    if sizes:
        for row in rows:
            if not row["offer"]:
                continue  # only an offered row needs a size, and a whole clone can take minutes
            p = Path(row["path"])
            row["bytes"] = p.stat().st_size if p.is_file() else folder_size(p)
    return rows


def live_session_cwds(list_file: str | None) -> list[str]:
    if not list_file:
        return []
    return [s["cwd"] for s in load_list(list_file)
            if s.get("cwd") and (s.get("live") or s.get("state") in BUSY_STATES)]


def cmd_folders(args) -> int:
    rows = scan(Path(args.root), live_session_cwds(args.list_file), sizes=args.sizes)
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
    s = str(p.resolve())
    return "\\\\?\\" + s if os.name == "nt" and not s.startswith("\\\\?\\") else s


def cmd_delete(args) -> int:
    root = Path(args.root)
    # One fresh scan for the whole call: classifying an entry needs the whole root (which entries
    # are main clones), and a scan per path costs a minute each on a large ~/Git.
    current = {norm(r["path"]): r for r in scan(root, live_session_cwds(args.list_file), sizes=False)}
    results, failed = [], False
    for raw in args.paths:
        p = Path(raw)
        if not is_under(p, root) or norm(p) == norm(root):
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
                r = git(rows["main_clone"], "worktree", "remove", str(p))
                if r.returncode != 0:
                    raise OSError(r.stderr.strip())
            elif p.is_file():
                p.unlink()
            else:
                shutil.rmtree(long_path(p), onerror=_force_remove)
            results.append({"path": raw, "deleted": not p.exists(), "category": rows["category"]})
            failed |= p.exists()
        except OSError as exc:
            results.append({"path": raw, "deleted": False, "why": str(exc)[:300]})
            failed = True
    json.dump(results, sys.stdout, indent=1)
    print()
    return 1 if failed else 0


def load_list(path: str) -> list[dict]:
    text = Path(path).read_text(encoding="utf-8")
    start = text.find("[")
    data = json.loads(text[start:] if start > 0 else text)
    if not isinstance(data, list):
        raise ValueError("list file is not a JSON array")
    return data


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sessions")
    s.add_argument("--list-file", required=True)
    s.add_argument("--all", action="store_true", help="every session, not only pinned ones")
    s.add_argument("--journal")
    f = sub.add_parser("folders")
    f.add_argument("--root", default=str(Path.home() / "Git"))
    f.add_argument("--list-file")
    f.add_argument("--sizes", action="store_true")
    d = sub.add_parser("delete")
    d.add_argument("--root", default=str(Path.home() / "Git"))
    d.add_argument("--list-file")
    d.add_argument("paths", nargs="+")
    args = ap.parse_args(argv)
    try:
        return {"sessions": cmd_sessions, "folders": cmd_folders, "delete": cmd_delete}[args.cmd](args)
    except (OSError, ValueError) as exc:
        print(f"housekeeping: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
