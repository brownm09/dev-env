#!/usr/bin/env python3
"""Post-merge bookkeeping for PRs merged outside a session (dev-env#1727).

Purpose: finish the four post-merge steps for a PR that merged without a `gh pr merge` in a
session (a merge queue, another session, or a chained merge), which the PostToolUse merge hooks
never see. On demand; `reconcile-open-prs.py` names it at session start when it finds a merge.

Candidates are the open-PR shards in the journal canonical: present on disk, deleted but not yet
committed, or deleted in a commit that `origin/main` doesn't have yet, on the current branch or
any `origin/draft/*` branch (so a session or routine that committed the hook's deletions first,
on whichever day's branch, loses nothing; dev-env#1734). For each whose PR GitHub
reports MERGED and that is not yet booked, it:
  1. writes its own manifest shard and stub for the project, with `prs_closed` set to those PRs
     (never editing another session's shard, ADR-056);
  2. puts a `[usage-snapshot] Skipped:` line per PR in that stub, since a snapshot taken now
     would not show usage at the merge;
  3. moves each issue the PR body closes (negated mentions excluded, `_closing_negation`) to Done
     on the repo's board, with `post-pr-merge-project.py`'s own lookup and move;
  4. unlinks the shard;
then prints the explicit-pathspec commit-and-push command. It never commits.

**Booked** means a manifest lists the PR in `prs_closed` and was last written at or after the
merge: in the working tree (its modification time when uncommitted, else its last commit time),
or on `origin/main` or another `origin/draft/*` branch (that branch's last commit to it). The
time matters because `prs_closed` also records PRs a session only reviewed. Checking the other
draft branches stops a shard resurrected on a branch cut from `main` (ADR-119) from being booked
twice. So a second run, or a merge its session booked, changes nothing. A listing in another
project's manifest (a coordinator books merges in its own) counts only when that manifest or its
stub names the PR as `name#N` or `owner/name/pull/N`, since PR numbers repeat across repos.

A compose consumes a day's manifests. So a merge from a day whose draft branch is gone (not
today, no `origin/draft/<date>`) can't be checked, and is reported for a hand check, not booked;
`--book PROJECT#N` books one after that check.

The printed command also carries the uncommitted deletions of shards whose PR is settled (closed,
already booked, or composed), so it replaces the session-start hook's deletion command.

A PR whose board move fails is left unbooked, shard kept, so a rerun retries it; a repo with no
board config, or an issue not on its board, is reported and not retried, as the merge hook does.

Usage:
    py -3 post-merge-bookkeeping.py [--dry-run] [--book PROJECT#N ...]

Exit 0, or 2 for a malformed `--book`; failures are reported per PR or per project. ADR-018 Amendment 2.
"""
from __future__ import annotations

import _winsubp  # noqa: F401  -- suppress console windows on Windows
import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import _journal_canon
from _closing_negation import closing_mentions, same_repo
from _journal_shards import iter_pr_shards, project_dirs
from _repo_scan import find_git_repos

_HERE = Path(__file__).resolve().parent


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, _HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Hook modules with hyphenated names; their helpers are covered by this script's tests too.
rop = _load("reconcile_open_prs", "reconcile-open-prs.py")
ppm = _load("post_pr_merge_project", "post-pr-merge-project.py")

TOPIC = "Post-merge bookkeeping: PRs merged outside a session"
GIT_TIMEOUT = 10
_SAFE_PROJECT_RE = re.compile(r"^[A-Za-z0-9._-]+\Z")
_SAFE_NEW_FILE_RE = re.compile(r"^sessions/[A-Za-z0-9._-]+/[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{6}\.(stub\.md|manifest\.jsonl)\Z")


def git_root() -> str:
    """Where repo checkouts live, for finding each repo's board config: `DEV_ENV_SCAN_DIR`, as
    `disk-space-check.py` reads it, else `~/Git`."""
    return os.environ.get("DEV_ENV_SCAN_DIR") or (Path.home() / "Git").as_posix()


# --- candidates ---------------------------------------------------------------


def _candidate(project: str, pr: int, url: str, rel: str) -> dict | None:
    repo = rop.repo_from_url(url)
    if not repo or not _SAFE_PROJECT_RE.match(project):
        return None
    return {"project": project, "pr": pr, "repo": repo, "url": url, "path": rel}


def present_candidates(journal_repo: Path) -> list[dict]:
    """Open-PR shards on disk whose embedded `pr` matches the filename."""
    out = []
    for project_dir in project_dirs(journal_repo):
        for shard, entry in iter_pr_shards(project_dir / "open-prs"):
            repo, pr = rop.entry_repo_and_pr(entry)
            if not repo or pr != rop.shard_pr_number_from_path(shard.as_posix()):
                continue
            rel = f"sessions/{project_dir.name}/open-prs/{shard.name}"
            cand = _candidate(project_dir.name, pr, entry["url"], rel)
            if cand:
                out.append(cand)
    return out


def candidates_from_paths(paths: list[str], identity_fn) -> list[dict]:
    """Shards no longer on disk, identified by `identity_fn(path) -> (url, pr) | None` from git."""
    out = []
    for path in paths:
        pr = rop.shard_pr_number_from_path(path)
        if pr is None or not rop.SAFE_SHARD_PATH_RE.match(path):
            continue
        resolved = identity_fn(path)
        if not resolved or resolved[1] != pr:
            continue
        cand = _candidate(path.split("/")[1], pr, resolved[0], path)
        if cand:
            out.append(cand)
    return out


def deleted_candidates(status_lines: list[str], identity_fn) -> list[dict]:
    """Shards deleted in the working tree (` D`/`D `), identified from HEAD via identity_fn."""
    return candidates_from_paths(rop.classify_dirty_open_pr_paths(status_lines)["deleted"], identity_fn)


def parse_deletion_log(lines: list[str]) -> dict[str, str]:
    """`git log --diff-filter=D --name-only --format=commit:%H` output -> {shard path: the newest
    commit that deleted it}. Only open-PR shard paths are kept."""
    out: dict[str, str] = {}
    commit = None
    for line in lines:
        line = line.strip().replace("\\", "/")
        if line.startswith("commit:"):
            commit = line[len("commit:"):]
        elif line and commit and "/open-prs/" in line:
            out.setdefault(line, commit)
    return out


# --- booked or not ------------------------------------------------------------


def manifest_prs_closed(text: str) -> list[int]:
    """Every PR number in `prs_closed` across a manifest's lines (legacy multi-line form too)."""
    out = []
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        closed = entry.get("prs_closed") if isinstance(entry, dict) else None
        out += [pr for pr in (closed if isinstance(closed, list) else []) if isinstance(pr, int)]
    return out


def working_tree_listings(sessions_dir: Path, time_fn) -> list[tuple[str, int, datetime | None, str]]:
    """(project, pr, when the manifest was last written, the manifest's and its stub's text) for
    every working-tree manifest that lists a PR in `prs_closed`."""
    out = []
    for manifest in sorted(sessions_dir.glob("*/*.manifest.jsonl")):
        try:
            text = manifest.read_text(encoding="utf-8")
        except OSError:
            continue
        prs = manifest_prs_closed(text)
        if not prs:
            continue
        stub = manifest.with_name(manifest.name.replace(".manifest.jsonl", ".stub.md"))
        try:
            text += "\n" + stub.read_text(encoding="utf-8")
        except OSError:
            pass
        when = time_fn(manifest)
        out += [(manifest.parent.name, pr, when, text) for pr in prs]
    return out


def parse_grep_listings(lines: list[str]) -> list[tuple[str, str, list[int], str]]:
    """`git grep -n prs_closed <refs> -- <manifests>` lines (`ref:path:line:content`) ->
    (ref, path, the PRs that line lists, the line)."""
    out = []
    for line in lines:
        parts = line.split(":", 3)
        if len(parts) == 4:
            prs = manifest_prs_closed(parts[3])
            if prs:
                out.append((parts[0], parts[1], prs, parts[3]))
    return out


def names_pr(text: str, repo: str, pr: int) -> bool:
    """True when `text` names this repo's PR (`name#N` or `owner/name/pull/N`). PR numbers repeat
    across repos, so a listing in another project's manifest counts only with this."""
    short = re.escape(repo.split("/")[-1])
    return bool(re.search(rf"(?<![\w.-]){short}#{pr}\b|{re.escape(repo)}/pull/{pr}\b", text, re.IGNORECASE))


def parse_time(value: str | None) -> datetime | None:
    """An ISO 8601 time (GitHub's `Z` form included) as an aware datetime; None if unusable."""
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return when if when.tzinfo else when.astimezone()


def is_booked(cand: dict, listings: list[tuple[str, int, datetime | None, str]],
              merged_at: datetime | None) -> bool:
    """A listing written at or after the merge books it: in the PR's own project by number, in
    another project (a coordinator books merges in its own) only if it names the repo's PR. A
    listing with no known time counts only when the merge time is unknown too."""
    for project, listed, when, text in listings:
        if listed != cand["pr"]:
            continue
        if project != cand["project"] and not names_pr(text, cand["repo"], cand["pr"]):
            continue
        if merged_at is None or (when is not None and when >= merged_at):
            return True
    return False


# --- booking ------------------------------------------------------------------


def closed_issues(body: str, repo: str) -> list[int]:
    """Issues in this repo the body says it closes; a negated mention ("does not close #5") is
    left out, which the in-session merge gate would have caught and these merges never pass."""
    return sorted({n for target, n, negated in closing_mentions(body or "", repo)
                   if not negated and same_repo(target, repo)})


def _free_stem(project_dir: Path, now: datetime) -> str:
    stamp = now
    while True:
        stem = stamp.strftime("%Y-%m-%d_%H%M%S")
        if not (project_dir / f"{stem}.stub.md").exists() and not (project_dir / f"{stem}.manifest.jsonl").exists():
            return stem
        stamp += timedelta(seconds=1)


def _stub_text(rows: list[dict]) -> str:
    lines = [
        f"## {TOPIC}",
        "",
        "Written by `post-merge-bookkeeping.py` (dev-env#1727): these PRs merged without a",
        "`gh pr merge` in a session (a merge queue, another session, or a chained merge), so the",
        "post-merge hooks never ran for them.",
        "",
    ]
    for row in rows:
        lines.append(f"- #{row['pr']} ({row['url']}), merged {row['merged_at'] or 'at an unknown time'}.")
        for msg in row["board"]:
            lines.append(f"  - Board: {msg}")
    lines.append("")
    for row in rows:
        lines.append(
            f"[usage-snapshot] Skipped: PR #{row['pr']} merged at {row['merged_at'] or 'an unknown time'} "
            "outside a session, so no snapshot was taken at the merge; one taken now would not "
            "show usage then."
        )
    lines += ["", "<!-- tokens: input=0 output=0 cost≈$0 -->", ""]
    return "\n".join(lines)


def merge_day(merged_at: datetime | None) -> str | None:
    """The local calendar date of a merge, the date its session's stub and manifest would carry."""
    return merged_at.astimezone().strftime("%Y-%m-%d") if merged_at else None


def book_merged(journal_repo: Path, candidates: list[dict], pr_info_fn, board_fn, listings_fn,
                open_days: set[str], now: datetime, dry_run: bool = False, force=frozenset()) -> dict:
    """Book every unbooked merged candidate.

    `pr_info_fn(repo, pr) -> {state, merged_at, body} | None`; `board_fn(repo, issue) -> (ok, msg)`,
    where ok is False only for a move worth retrying; `listings_fn() -> [(project, pr, written_at, text)]`.
    `open_days` are the dates whose manifests can still be read (today, and any day whose draft
    branch is not yet composed). A compose consumes a day's manifests, so an unbooked-looking
    merge from a composed day may well have been booked: it is reported as `composed`, never
    booked unless its (project, pr) is in `force`, after a hand check. `settled` lists the shard
    paths whose PR is closed or merged and needs nothing more from this run, so the printed
    command can carry their deletions too. Returns what was done, for printing and tests."""
    report = {"booked": [], "written": [], "unlinked": [], "unresolved": [], "already": [],
              "composed": [], "merged_on": {}, "settled": [], "board": [], "retry": [], "errors": []}
    by_project: dict[str, list[dict]] = {}
    listings = None
    seen = set()
    for cand in candidates:
        key = (cand["project"], cand["pr"])
        if key in seen:
            continue
        seen.add(key)
        info = pr_info_fn(cand["repo"], cand["pr"])
        if not isinstance(info, dict) or not isinstance(info.get("state"), str):
            report["unresolved"].append(key)
            continue
        if info["state"] != "MERGED":
            if info["state"] == "CLOSED":
                report["settled"].append(cand["path"])
            continue
        if listings is None:
            listings = listings_fn()
        merged_at = parse_time(info.get("merged_at"))
        if is_booked(cand, listings, merged_at):
            report["already"].append(key)
            report["settled"].append(cand["path"])
            continue
        if merge_day(merged_at) not in open_days and key not in force:
            report["composed"].append(key)
            report["merged_on"][key] = (merge_day(merged_at) or "*", cand["repo"])
            report["settled"].append(cand["path"])
            continue
        by_project.setdefault(cand["project"], []).append({**cand, "merged_at": info.get("merged_at"),
                                                           "body": info.get("body") or "", "board": []})

    for project, rows in by_project.items():
        ready = []
        for row in rows:
            ok_all = True
            for issue in closed_issues(row["body"], row["repo"]):
                if dry_run:
                    ok, msg = True, f"would move issue #{issue} to Done"
                else:
                    ok, msg = board_fn(row["repo"], issue)
                row["board"].append(msg)
                report["board"].append(f"{project}#{row['pr']}: {msg}")
                ok_all = ok_all and ok
            if ok_all:
                ready.append(row)
            else:
                report["retry"].append((project, row["pr"]))
        if dry_run:
            report["booked"] += [(project, row["pr"]) for row in ready]
            continue
        if not ready:
            continue
        project_dir = journal_repo / "sessions" / project
        stem = _free_stem(project_dir, now)
        stub_rel = f"sessions/{project}/{stem}.stub.md"
        manifest_rel = f"sessions/{project}/{stem}.manifest.jsonl"
        manifest = {"stub": stub_rel, "topic": TOPIC, "tokens": {"input": 0, "output": 0, "cost": 0},
                    "prs_opened": [], "prs_closed": [row["pr"] for row in ready]}
        try:
            (journal_repo / stub_rel).write_text(_stub_text(ready), encoding="utf-8")
            report["written"].append(stub_rel)
            (journal_repo / manifest_rel).write_text(json.dumps(manifest) + "\n", encoding="utf-8")
            report["written"].append(manifest_rel)
        except OSError as exc:
            report["errors"].append(f"{project}: could not write the stub and manifest "
                                    f"({type(exc).__name__}: {exc}); its PRs are left for a rerun.")
            continue
        report["booked"] += [(project, row["pr"]) for row in ready]
        for row in ready:
            try:
                (journal_repo / row["path"]).unlink(missing_ok=True)
                report["unlinked"].append(row["path"])
            except OSError as exc:  # booked; the session-start hook unlinks it next time
                report["errors"].append(f"{project}: could not remove {row['path']}: {exc}")
    return report


def commit_command(journal_repo: Path, paths: list[str], branch: str) -> str | None:
    """The explicit-pathspec add/commit/push chain for today's draft branch `branch`, or None if
    any path is not a safe journal path. `push -u origin <branch>` works whether or not the branch
    already has an upstream, as the stub workflow's step 4 needs."""
    if not paths or not all(rop.SAFE_SHARD_PATH_RE.match(p) or _SAFE_NEW_FILE_RE.match(p) for p in paths):
        return None
    quoted = " ".join(f"'{p}'" for p in paths)
    where = f"git -C '{journal_repo.as_posix()}'"
    return (f"{where} add -- {quoted} && "
            f'{where} commit -m "journal: post-merge bookkeeping for PRs merged outside a session" -- {quoted}'
            f" && {where} push -u origin {branch}")


def branch_advice(current: str | None, today_branch: str) -> str:
    """The line before the commit command: run it as is on today's branch, else get there first."""
    if current == today_branch:
        return f"The journal canonical is on today's branch '{today_branch}'. Commit and push with:"
    return (f"The journal canonical is on '{rop._safe_branch_label(current)}', not today's "
            f"'{today_branch}'. Get on '{today_branch}' first, as the stub workflow's step 1 says "
            "(fetch and check it out, or cut it from origin/main if it doesn't exist yet); the "
            "files the command below names are uncommitted and carry across the switch. If the "
            "checkout refuses, stop and report it: don't stash or force. Then run:")


# --- network / git boundary (not unit-tested, the module convention) ----------

_PROJECTION = "{state, merged, merged_at, body}"


def _git(journal: Path, *args: str) -> list[str] | None:
    try:
        result = subprocess.run(["git", "-C", str(journal), *args], capture_output=True, text=True,
                                encoding="utf-8", timeout=GIT_TIMEOUT)
    except Exception:
        return None
    return result.stdout.splitlines() if result.returncode == 0 else None


def pr_info(repo: str, pr: int) -> dict | None:
    """REST `core` only, like reconcile-open-prs.py; None on any failure."""
    try:
        result = subprocess.run(["gh", "api", f"repos/{repo}/pulls/{pr}", "--jq", _PROJECTION],
                                capture_output=True, text=True, encoding="utf-8", timeout=20)
        if result.returncode != 0:
            return None
        row = json.loads(result.stdout)
        return {"state": rop.pr_state_from_row(row), "merged_at": row.get("merged_at"), "body": row.get("body")}
    except Exception:
        return None


def draft_refs(journal: Path) -> list[str]:
    """Every `origin/draft/*` branch: the days not yet composed."""
    return [r for r in (_git(journal, "for-each-ref", "--format=%(refname:short)",
                             "refs/remotes/origin/draft") or []) if r]


def committed_deletion_candidates(journal: Path) -> list[dict]:
    """Shards deleted by commits that origin/main doesn't have, on this branch or on any
    origin/draft/* branch, so what is found doesn't depend on the canonical's branch (dev-env#1734).
    Compose squash-merges a day's draft and deletes its branch, so a composed day drops out because
    its draft ref is gone, the same assumption main()'s open days rely on; `^origin/main` drops
    only what a draft was cut from."""
    log = _git(journal, "log", "HEAD", *draft_refs(journal), "^origin/main", "--diff-filter=D",
               "--name-only", "--format=commit:%H", "--", "sessions") or []
    commits = parse_deletion_log(log)

    def identity(path):
        shown = _git(journal, "show", f"{commits[path]}^:{path}")
        try:
            data = json.loads("\n".join(shown or []))
            return (data["url"], data.get("pr")) if isinstance(data, dict) and isinstance(data.get("url"), str) else None
        except (ValueError, KeyError):
            return None

    return candidates_from_paths(list(commits), identity)


def make_listings_fn(journal: Path):
    """Listings, every project, from the working tree (manifest and stub text) and from origin/main
    and every origin/draft/* branch (the manifest line only, so on another branch a cross-project
    listing counts only if its topic names the PR)."""
    def fn() -> list[tuple[str, int, datetime | None, str]]:
        dirty = {line[3:].strip().replace("\\", "/").split(" -> ")[-1]
                 for line in _git(journal, "status", "--porcelain", "--", "sessions") or [] if len(line) > 3}

        def when(manifest: Path):
            rel = f"sessions/{manifest.parent.name}/{manifest.name}"
            if rel in dirty:
                return datetime.fromtimestamp(manifest.stat().st_mtime, timezone.utc)
            return parse_time((_git(journal, "log", "-1", "--format=%cI", "--", rel) or [None])[0])

        out = working_tree_listings(journal / "sessions", when)
        refs = [r for r in (_git(journal, "for-each-ref", "--format=%(refname:short)",
                                 "refs/remotes/origin/draft", "refs/remotes/origin/main") or []) if r]
        if refs:
            lines = _git(journal, "grep", "-n", "prs_closed", *refs, "--",
                         "sessions/*/*.manifest.jsonl") or []
            for ref, path, prs, text in parse_grep_listings(lines):
                stamp = parse_time((_git(journal, "log", "-1", "--format=%cI", ref, "--", path) or [None])[0])
                project = path.split("/")[1] if path.count("/") >= 2 else ""
                out += [(project, pr, stamp, text) for pr in prs]
        return out

    return fn


def _configs_by_repo() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for path in find_git_repos(git_root()) or []:
        config = ppm.load_config(path)
        if isinstance(config, dict) and isinstance(config.get("repo"), str):
            out.setdefault(config["repo"].lower(), config)
    return out


def make_board_fn():
    configs = None
    needed = ("status_field_id", "done_option_id", "project_node_id", "project_number", "project_owner")

    def move(repo: str, issue: int) -> tuple[bool, str]:
        nonlocal configs
        if configs is None:
            configs = _configs_by_repo()
        config = configs.get(repo.lower())
        if not config or not all(config.get(k) for k in needed):
            return True, f"skipped issue #{issue}: no board config for {repo} under {git_root()}."
        item_id = ppm.find_project_item(issue, config)
        if item_id is None:
            return True, f"issue #{issue} not found on project {config['project_number']}; move it by hand if it belongs there."
        if ppm.move_to_done(item_id, config):
            return True, f"issue #{issue} moved to Done (item {item_id})."
        return False, (f"failed to move issue #{issue}; the PR is left for a rerun. By hand: gh project "
                       f"item-edit --project-id {config['project_node_id']} --id {item_id} --field-id "
                       f"{config['status_field_id']} --single-select-option-id {config['done_option_id']}")

    return move


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="report without writing or moving anything")
    parser.add_argument("--book", action="append", default=[], metavar="PROJECT#N",
                        help="book this merge even though its day is composed (after checking that "
                             "day's composed journal doesn't mention it); repeatable")
    args = parser.parse_args()
    force = set()
    for item in args.book:
        project, _, number = item.partition("#")
        if not project or not number.isdigit():
            parser.error(f"--book takes PROJECT#N, for example lifting-logbook#2630, not {item!r}")
        force.add((project, int(number)))
    journal = _journal_canon.home_journal_repo()

    if rop.merge_in_progress(journal):
        print("The journal canonical is mid-merge (MERGE_HEAD exists); finish or abort it first.")
        return 0
    status = rop.dirty_open_pr_status_lines(journal)
    candidates = (present_candidates(journal)
                  + deleted_candidates(status, lambda p: rop.committed_shard_identity(journal, p))
                  + committed_deletion_candidates(journal))
    now = datetime.now()
    open_days = {now.strftime("%Y-%m-%d")} | {r.rsplit("/", 1)[-1] for r in draft_refs(journal)}
    report = book_merged(journal, candidates, pr_info, make_board_fn(), make_listings_fn(journal),
                         open_days, now, dry_run=args.dry_run, force=force)

    def names(keys):
        return ", ".join(f"{p}#{n}" for p, n in keys)

    verb = "Would book" if args.dry_run else "Booked"
    print(f"{verb} {len(report['booked'])} PR(s) merged outside a session: {names(report['booked']) or 'none'}.")
    for line in report["board"]:
        print(f"  board: {line}")
    if report["retry"]:
        print(f"Left for a rerun after a failed board move (shard kept): {names(report['retry'])}.")
    if report["already"]:
        print("Already booked (a manifest written at or after the merge lists it in prs_closed), "
              f"nothing to do: {names(report['already'])}.")
    if report["composed"]:
        print("Merged on a day whose journal is already composed, so its manifests are gone and "
              "whether a session booked it can't be told; not booked:")
        for project, pr in report["composed"]:
            day, repo = report["merged_on"][(project, pr)]
            short = repo.split("/")[-1]
            print(f"  {project}#{pr}, merged {day}. Search that day's composed journals (any project: a "
                  f"coordinator records merges in its own): git -C '{journal.as_posix()}' grep -n -i -E "
                  f"'{short}#{pr}\\b|{repo}/pull/{pr}\\b' origin/main -- 'sessions/*/{day}-*.md'. "
                  f"No match: rerun with --book {project}#{pr}.")
    if report["unresolved"]:
        print(f"Could not read from GitHub (left for a rerun): {names(report['unresolved'])}.")
    for err in report["errors"]:
        print(f"Error: {err}")
    if args.dry_run:
        return 0

    # Commit what git sees changed: new files, and the uncommitted deletions of shards whose PR is
    # settled (booked here, already booked, composed, or closed), so this one command replaces the
    # session-start hook's deletion command instead of overlapping it.
    deleted = set(rop.classify_dirty_open_pr_paths(rop.dirty_open_pr_status_lines(journal))["deleted"])
    paths = report["written"] + sorted({p for p in report["unlinked"] + report["settled"] if p in deleted})
    if not paths:
        return 0
    today_branch = f"draft/{now:%Y-%m-%d}"
    cmd = commit_command(journal, paths, today_branch)
    print(branch_advice(rop.current_branch(journal), today_branch))
    print(cmd or "  (a path failed the safety check; commit these by hand: " + ", ".join(paths) + ")")
    return 0


if __name__ == "__main__":
    sys.exit(main())
