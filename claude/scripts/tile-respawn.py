#!/usr/bin/env python3
"""Re-propose a tile from its shard on this machine (dev-env#1112, ADR-118 Amendment 10).

Purpose: print a ready `start_session` payload for one tile shard, with its folder resolved for
this machine and a start claim, after checking the issue is open, unclaimed and has no open PR.

Usage: py -3 ~/.claude/scripts/tile-respawn.py <project> <issue> [--journal-repo PATH]

A tile shard (`sessions/<project>/tiles/<issue>.json`) is written on one machine and read on
either. Its `cwd`, and often its prompt, name that machine's paths, and the usual "already
running?" check (`list_sessions`) sees only this machine's sessions. This helper:

  - resolves `cwd` here: a `.claude/worktrees/<name>` path becomes its repo root (a new
    session takes its own worktree); a path that exists is kept; the author's home is moved
    to this machine's home; failing those, the clone under `~/Git` whose `origin` is the
    shard's repo; failing that, `null` plus the `gh repo clone` command;
  - moves `C:/Users/brown` paths inside the prompt to this machine's home;
  - checks over REST that the issue is open, carries no `tile-started` label, and that no
    open PR names it;
  - prints one JSON object on stdout: the `start_session` payload (its prompt opens with the
    repo path and the claim step, so the claim happens when the work starts, on whichever
    machine, and says to release the claim if the session stops without a PR), the checks, a
    verdict, and the claim and release commands for the started session, not the caller.

It never writes the shard and never runs the claim. Exit 0: `ready` or `unverified` (the
issue or its open PRs could not be fully read); 1: `closed`, `claimed` or `pr-open`; 2:
missing or invalid shard.
"""
from __future__ import annotations

import _winsubp  # noqa: F401  -- suppress console windows + default UTF-8 decoding on Windows
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

import _journal_canon
from _closing_negation import closing_mentions, same_repo
from _gh_issue_state import TILE_STARTED_LABEL, check_issue_state, repo_from_issue_url
from _journal_schema import missing_tile_fields
from _repo_scan import find_git_repos
from _settings_sync import AUTHOR_HOME

PR_LIST_TIMEOUT = 10
PR_PAGE = 100
GIT_TIMEOUT = 5
CLAIM_LABEL_COLOR = "FBCA04"
CLAIM_LABEL_DESCRIPTION = "A session has started this tile's work (dev-env#1112)"

# The author's home in either slash direction, any case, not followed by more of a name
# (so `C:/Users/browning` is left alone). Looser than `_settings_sync._AUTHOR_HOME_RE`, which
# rewrites files dev-env writes itself in one exact form; a tile prompt is free text a session
# wrote, where backslashes and other casings occur.
_AUTHOR_HOME_ANY_RE = re.compile(
    "".join(r"[/\\]" if c == "/" else re.escape(c) for c in AUTHOR_HOME) + r"(?![\w.-])",
    re.IGNORECASE,
)
_WORKTREE_RE = re.compile(r"^(.*?)[/\\]\.claude[/\\]worktrees[/\\][^/\\]+[/\\]?$")
_ABSOLUTE_RE = re.compile(r"^(?:[A-Za-z]:[/\\]|/)")
# The shard prompt's own leading `Repo: ...` sentence only (to its first period followed by
# whitespace or the end), never the rest of a one-line prompt.
_REPO_LINE_RE = re.compile(r"^Repo:[^\n]*?\.(?:[ \t]+|\n|$)")
_REMOTE_RE = re.compile(r"github\.com[/:]([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?$", re.IGNORECASE)


# --- pure helpers (unit-tested in tests/test_tile_respawn.py) ------------------


def this_home() -> str:
    return Path.home().as_posix().rstrip("/")


def relocate_home(text: str, home: str) -> str:
    """`text` with the author's home moved to `home`; unchanged on the author's own home."""
    if not isinstance(text, str) or home.lower() == AUTHOR_HOME.lower():
        return text
    return _AUTHOR_HOME_ANY_RE.sub(lambda _m: home, text)


def worktree_root(path: str) -> str | None:
    """The repo root of a `<root>/.claude/worktrees/<name>` path, else None."""
    m = _WORKTREE_RE.match(path)
    return m.group(1) if m else None


def repo_from_remote(url: str) -> str | None:
    """`owner/repo`, lower-cased, from a GitHub https or ssh remote URL, else None."""
    m = _REMOTE_RE.search(url.strip()) if isinstance(url, str) else None
    return f"{m.group(1)}/{m.group(2)}".lower() if m else None


def resolve_cwd(shard_cwd: str, repo: str, home: str, exists, clones, origin_of) -> dict:
    """Where this tile's work lives on this machine.

    `exists(path)`, `clones()` (the clone paths under `~/Git`) and `origin_of(path)` are
    injected so every branch tests offline. Returns `{"path", "how", "clone"}`: `path` is
    None only when no clone of `repo` is found, and then `clone` is the command to make one.
    """
    root = worktree_root(shard_cwd) or shard_cwd
    how_suffix = " (worktree mapped to its repo root)" if root != shard_cwd else ""
    # An empty or relative cwd names no folder: `Path("")` is the current directory.
    if _ABSOLUTE_RE.match(root):
        if exists(root):
            return {"path": root, "how": "as-is" + how_suffix, "clone": None}
        moved = relocate_home(root, home)
        if moved != root and exists(moved):
            return {"path": moved, "how": "author home moved to this machine's" + how_suffix, "clone": None}
    want = repo.lower()
    name = repo.split("/", 1)[1]
    guess = f"{home}/Git/{name}"
    # The usual place first, so the scan (one git call per clone) runs only when it misses.
    def candidates():
        if exists(guess):
            yield guess
        yield from (p for p in clones() if Path(p).as_posix() != guess)

    for path in candidates():
        if repo_from_remote(origin_of(path) or "") == want:
            return {"path": Path(path).as_posix(), "how": "clone under ~/Git whose origin is " + repo,
                    "clone": None}
    return {"path": None, "how": "no clone of " + repo + " on this machine",
            "clone": f"gh repo clone {repo} {home}/Git/{name}"}


def references_issue(pr: dict, repo: str, issue: int) -> bool:
    """True when an open PR is working on the issue: its title names `#<issue>` (this repo's
    `fix(x): ... (#N)` convention), its branch starts with the number after the prefix
    (`feat/N-slug`), or its body has a closing keyword for it that isn't negated. A plain
    mention in the body ("filed #N") is not counted: a PR often names the follow-ups it filed.
    Numbers elsewhere in a branch name are not counted either: dates and versions
    (`draft/2026-12-22`, `chore/bump-node-20`) would name issues they aren't about."""
    n = str(issue)
    if re.search(rf"(?<![\w/&])#{n}\b", str(pr.get("title") or "")):
        return True
    head = str(pr.get("head") or "")
    if re.match(rf"^[^/]+/{n}(?:-|$)", head) and not re.match(r"^[^/]+/\d{4}-\d{2}-\d{2}(?:\D|$)", head):
        return True
    return any(
        number == issue and same_repo(target, repo) and not negated
        for target, number, negated in closing_mentions(str(pr.get("body") or ""), repo)
    )


def claim_commands(repo: str, issue: int) -> list[str]:
    """Create the label (idempotent), then add it over REST (not GraphQL `gh issue edit`)."""
    return [
        f'gh label create {TILE_STARTED_LABEL} --repo {repo} --color {CLAIM_LABEL_COLOR} '
        f'--description "{CLAIM_LABEL_DESCRIPTION}" --force',
        f'gh api -X POST repos/{repo}/issues/{issue}/labels -f "labels[]={TILE_STARTED_LABEL}"',
    ]


def release_command(repo: str, issue: int) -> str:
    return f"gh api -X DELETE repos/{repo}/issues/{issue}/labels/{TILE_STARTED_LABEL}"


def card_prompt(prompt: str, repo: str, issue: int, cwd: dict, home: str) -> str:
    """The shard's prompt, moved to this home, behind a repo line and the claim step. A
    `Repo:` first line of the shard's own is replaced, not repeated."""
    if cwd["path"]:
        where = f"Repo: {repo}, clone at {cwd['path']}."
    else:
        where = f"Repo: {repo}, not cloned on this machine yet: {cwd['clone']}"
    claim = " then ".join(f"`{c}`" for c in claim_commands(repo, issue))
    check = f'gh api repos/{repo}/issues/{issue} --jq "[.labels[].name]"'
    return (
        f"{where}\n"
        f"Before anything else, check the tile is not started elsewhere: `{check}`. If it lists "
        f"{TILE_STARTED_LABEL}, stop and report that another session has started this work. "
        f"Otherwise claim it: {claim}. If you stop without opening a PR for it, release the "
        f"claim so the tile can be re-proposed: `{release_command(repo, issue)}`.\n\n"
        f"{_REPO_LINE_RE.sub('', relocate_home(prompt, home), count=1)}"
    )


def background(tldr: str, shard_rel: str, url: str) -> str:
    """`start_session` wants at least 80 characters; the shard path and issue URL alone
    supply them, so a short or empty `tldr` still yields a valid background."""
    return f"{tldr} (Re-proposed from the tile shard {shard_rel}; issue {url}.)".strip()


def verdict(state, labels, prs, prs_complete: bool = True) -> str:
    """`prs_complete` is False when the open-PR list could not be read, or was one full page
    that may not hold every open PR: no match is then no evidence."""
    if state == "CLOSED":
        return "closed"
    if TILE_STARTED_LABEL in (labels or []):
        return "claimed"
    if prs:
        return "pr-open"
    if state is None or not prs_complete:
        return "unverified"
    return "ready"


def build_report(project: str, issue: int, entry: dict, home: str, *, exists, clones, origin_of,
                 fetch_issue, fetch_prs) -> dict:
    repo = repo_from_issue_url(entry.get("url"))
    shard_rel = f"sessions/{project}/tiles/{issue}.json"
    state, labels = fetch_issue(repo, issue)
    # A closed or claimed issue is decided whatever its PRs, so their list isn't read.
    decided = state == "CLOSED" or TILE_STARTED_LABEL in (labels or [])
    rows = None if decided else fetch_prs(repo)
    if decided:
        prs_read = "not needed"
    elif rows is None:
        prs_read = "failed"
    elif len(rows) >= PR_PAGE:
        prs_read = f"first {PR_PAGE} only"
    else:
        prs_read = "all"
    prs = [p for p in (rows or []) if references_issue(p, repo, issue)]
    cwd = resolve_cwd(str(entry["cwd"]), repo, home, exists, clones, origin_of)
    return {
        "verdict": verdict(state, labels, prs, prs_complete=prs_read in ("all", "not needed")),
        "shard": shard_rel,
        "issue": {"repo": repo, "number": issue, "url": entry["url"], "state": state,
                  "labels": labels, "claimed": TILE_STARTED_LABEL in (labels or [])},
        "open_prs": [{"number": p.get("number"), "url": p.get("url")} for p in prs],
        "open_prs_read": prs_read,
        "cwd": {"shard": entry["cwd"], "resolved": cwd["path"], "how": cwd["how"], "clone": cwd["clone"]},
        "start_session": {
            "initiation": "own_initiative",
            "title": entry["title"],
            "prompt": card_prompt(str(entry["prompt"]), repo, issue, cwd, home),
            "background": background(str(entry["tldr"]), shard_rel, entry["url"]),
            "model": "claude-opus-5-5",
        },
        "for_the_started_session": {
            "note": "Already in the prompt; the started session runs these, not the caller.",
            "claim": claim_commands(repo, issue),
            "release": release_command(repo, issue),
        },
    }


def load_shard(journal_repo: Path, project: str, issue: int) -> tuple[dict | None, str | None]:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", project) or project in (".", ".."):
        return None, f"invalid project name: {project!r}"
    path = journal_repo / "sessions" / project / "tiles" / f"{issue}.json"
    try:
        entry = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, f"no tile shard at {path.as_posix()}"
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"unreadable tile shard {path.as_posix()}: {exc}"
    if not isinstance(entry, dict):
        return None, f"tile shard {path.as_posix()} is not a JSON object"
    missing = missing_tile_fields(entry)
    if missing:
        return None, f"tile shard {path.as_posix()} lacks {', '.join(missing)}"
    if isinstance(entry.get("issue"), int) and entry["issue"] != issue:
        return None, f"tile shard {path.as_posix()} says issue {entry['issue']}, not {issue}"
    if repo_from_issue_url(entry.get("url")) is None:
        return None, f"tile shard {path.as_posix()} has a url that fails validation"
    return entry, None


# --- subprocess boundary (not unit-tested, matching _gh_issue_state's convention) ---


def gh_fetch_issue(repo: str, issue: int) -> tuple[str | None, list[str] | None]:
    labels: dict = {}
    state = check_issue_state(issue, repo, labels_out=labels)
    return state, labels.get(issue)


def gh_fetch_prs(repo: str) -> list[dict] | None:
    """One page of open PRs (`PR_PAGE`), or None when it can't be read: a failed read must
    not look like "no open PRs"."""
    try:
        r = subprocess.run(
            ["gh", "api", f"repos/{repo}/pulls?state=open&per_page={PR_PAGE}",
             "--jq", "[.[] | {number, title, body, head: .head.ref, url: .html_url}]"],
            capture_output=True, text=True, timeout=PR_LIST_TIMEOUT)
        rows = json.loads(r.stdout) if r.returncode == 0 else None
    except Exception:
        rows = None
    return rows if isinstance(rows, list) else None


def git_origin(path: str) -> str | None:
    try:
        r = subprocess.run(["git", "-C", path, "remote", "get-url", "origin"],
                           capture_output=True, text=True, timeout=GIT_TIMEOUT)
    except Exception:
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def main(argv=None, *, fetch_issue=gh_fetch_issue, fetch_prs=gh_fetch_prs, origin_of=git_origin,
         exists=None, clones=None, home: str | None = None, out=sys.stdout, err=sys.stderr) -> int:
    parser = argparse.ArgumentParser(description="Re-propose a tile from its shard on this machine.")
    parser.add_argument("project")
    parser.add_argument("issue", type=int)
    parser.add_argument("--journal-repo", default=None)
    args = parser.parse_args(argv)
    home = home or this_home()
    journal = Path(args.journal_repo) if args.journal_repo else _journal_canon.home_journal_repo()
    entry, problem = load_shard(journal, args.project, args.issue)
    if problem:
        print(f"tile-respawn: {problem}", file=err)
        return 2
    report = build_report(
        args.project, args.issue, entry, home,
        exists=exists or (lambda p: Path(p).is_dir()),
        clones=clones or (lambda: find_git_repos(f"{home}/Git") or []),
        origin_of=origin_of, fetch_issue=fetch_issue, fetch_prs=fetch_prs,
    )
    # ASCII escapes: a Windows console's cp1252 stdout can't encode every prompt character.
    print(json.dumps(report, indent=2, ensure_ascii=True), file=out)
    return 1 if report["verdict"] in ("closed", "claimed", "pr-open") else 0


if __name__ == "__main__":
    sys.exit(main())
