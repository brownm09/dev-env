#!/usr/bin/env python3
"""Post-merge bookkeeping for PRs merged outside a session (dev-env#1727).

Purpose: finish the four post-merge steps for a PR that merged without a `gh pr merge` in a
session (a merge queue, another session, or a chained merge), which the PostToolUse merge hooks
never see. On demand; `reconcile-open-prs.py` names it at session start when it finds a merge.

For every open-PR shard in the journal canonical, present on disk or already unlinked but not yet
committed, whose PR GitHub reports MERGED and which no manifest dated on or after the merge lists
in `prs_closed`, it:
  1. writes its own manifest shard and stub for the project, with `prs_closed` set to those PRs
     (never editing another session's shard, ADR-056);
  2. puts a `[usage-snapshot] Skipped:` line per PR in that stub, since a snapshot taken now
     would not show usage at the merge;
  3. moves each `Closes #N` issue to Done on the repo's board, with `post-pr-merge-project.py`'s
     own lookup and move;
  4. unlinks the shard;
then prints the explicit-pathspec commit command. It never commits. A manifest listing the PR is
the idempotency key, so a second run, or a merge its session already booked, changes nothing.
`prs_closed` also means "reviewed", so only a manifest dated on or after the merge counts.

Usage:
    py -3 post-merge-bookkeeping.py [--dry-run]

Exit 0 always; failures are reported per PR and left for a rerun. ADR-018 Amendment 2.
"""
from __future__ import annotations

import _winsubp  # noqa: F401  -- suppress console windows on Windows
import argparse
import importlib.util
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import _journal_canon
from _journal_shards import iter_pr_shards, project_dirs
from _repo_scan import find_git_repos

_HERE = Path(__file__).resolve().parent


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, _HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rop = _load("reconcile_open_prs", "reconcile-open-prs.py")
ppm = _load("post_pr_merge_project", "post-pr-merge-project.py")

GIT_ROOT = "C:/Users/brown/Git"
TOPIC = "Post-merge bookkeeping: PRs merged outside a session"
_SAFE_PROJECT_RE = re.compile(r"^[A-Za-z0-9._-]+\Z")
_SAFE_NEW_FILE_RE = re.compile(r"^sessions/[A-Za-z0-9._-]+/[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{6}\.(stub\.md|manifest\.jsonl)\Z")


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


def deleted_candidates(status_lines: list[str], identity_fn) -> list[dict]:
    """Shards deleted in the working tree (` D`/`D `), identified from HEAD via identity_fn."""
    out = []
    for path in rop.classify_dirty_open_pr_paths(status_lines)["deleted"]:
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


# --- booking ------------------------------------------------------------------


def booked_dates(project_dir: Path) -> dict[int, str]:
    """PR number -> latest manifest date (YYYY-MM-DD) listing it in `prs_closed`."""
    out: dict[int, str] = {}
    for manifest in project_dir.glob("*.manifest.jsonl"):
        date = manifest.name[:10]
        try:
            lines = manifest.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            closed = entry.get("prs_closed") if isinstance(entry, dict) else None
            for pr in closed if isinstance(closed, list) else []:
                if isinstance(pr, int) and date > out.get(pr, ""):
                    out[pr] = date
    return out


def merged_local_date(merged_at: str | None) -> str:
    """The merge's local calendar date; "" when unknown (then any listing counts as booked)."""
    try:
        return datetime.fromisoformat(merged_at.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d")
    except (AttributeError, ValueError):
        return ""


def _free_stem(project_dir: Path, now: datetime) -> str:
    stamp = now
    while True:
        stem = stamp.strftime("%Y-%m-%d_%H%M%S")
        if not (project_dir / f"{stem}.stub.md").exists() and not (project_dir / f"{stem}.manifest.jsonl").exists():
            return stem
        stamp = stamp.replace(second=(stamp.second + 1) % 60)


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


def book_merged(journal_repo: Path, candidates: list[dict], pr_info_fn, board_fn, now: datetime,
                dry_run: bool = False) -> dict:
    """Book every unbooked merged candidate. `pr_info_fn(repo, pr) -> {state, merged_at, body}`
    or None; `board_fn(repo, issue) -> message`. Returns what was done, for printing and tests."""
    report = {"booked": [], "written": [], "unlinked": [], "unresolved": [], "already": [], "board": []}
    by_project: dict[str, list[dict]] = {}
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
            continue
        project_dir = journal_repo / "sessions" / cand["project"]
        dates = booked_dates(project_dir)
        if cand["pr"] in dates and dates[cand["pr"]] >= merged_local_date(info.get("merged_at")):
            report["already"].append(key)
            continue
        by_project.setdefault(cand["project"], []).append({**cand, "merged_at": info.get("merged_at"),
                                                           "body": info.get("body") or "", "board": []})

    for project, rows in by_project.items():
        for row in rows:
            for issue in ppm.parse_closes_numbers(row["body"]):
                msg = f"would move issue #{issue} to Done" if dry_run else board_fn(row["repo"], issue)
                row["board"].append(msg)
                report["board"].append(f"{project}#{row['pr']}: {msg}")
            report["booked"].append((project, row["pr"]))
        if dry_run:
            continue
        project_dir = journal_repo / "sessions" / project
        stem = _free_stem(project_dir, now)
        stub_rel = f"sessions/{project}/{stem}.stub.md"
        manifest_rel = f"sessions/{project}/{stem}.manifest.jsonl"
        (journal_repo / stub_rel).write_text(_stub_text(rows), encoding="utf-8")
        manifest = {"stub": stub_rel, "topic": TOPIC, "tokens": {"input": 0, "output": 0, "cost": 0},
                    "prs_opened": [], "prs_closed": [row["pr"] for row in rows]}
        (journal_repo / manifest_rel).write_text(json.dumps(manifest) + "\n", encoding="utf-8")
        report["written"] += [stub_rel, manifest_rel]
        for row in rows:
            shard = journal_repo / row["path"]
            if shard.exists():
                shard.unlink()
            report["unlinked"].append(row["path"])
    return report


def commit_command(journal_repo: Path, paths: list[str]) -> str | None:
    """The explicit-pathspec add/commit pair, or None if any path is not a safe journal path."""
    if not paths or not all(rop.SAFE_SHARD_PATH_RE.match(p) or _SAFE_NEW_FILE_RE.match(p) for p in paths):
        return None
    quoted = " ".join(f"'{p}'" for p in paths)
    where = f"git -C '{journal_repo.as_posix()}'"
    return (f"{where} add -- {quoted} && "
            f'{where} commit -m "journal: post-merge bookkeeping for PRs merged outside a session" -- {quoted}')


# --- network / git boundary (not unit-tested, the module convention) ----------

_PROJECTION = "{state, merged, merged_at, body}"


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


def _configs_by_repo() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for path in find_git_repos(GIT_ROOT) or []:
        config = ppm.load_config(path)
        if isinstance(config, dict) and isinstance(config.get("repo"), str):
            out.setdefault(config["repo"].lower(), config)
    return out


def make_board_fn():
    configs = None

    def move(repo: str, issue: int) -> str:
        nonlocal configs
        if configs is None:
            configs = _configs_by_repo()
        config = configs.get(repo.lower())
        if not config or not config.get("status_field_id") or not config.get("done_option_id"):
            return f"skipped issue #{issue}: no board config for {repo} under {GIT_ROOT}."
        item_id = ppm.find_project_item(issue, config)
        if item_id is None:
            return f"issue #{issue} not found on project {config.get('project_number')}; move it by hand."
        if ppm.move_to_done(item_id, config):
            return f"issue #{issue} moved to Done (item {item_id})."
        return (f"failed to move issue #{issue}; run: gh project item-edit --project-id "
                f"{config['project_node_id']} --id {item_id} --field-id {config['status_field_id']} "
                f"--single-select-option-id {config['done_option_id']}")

    return move


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="report without writing or moving anything")
    args = parser.parse_args()
    journal = _journal_canon.home_journal_repo()

    if rop.merge_in_progress(journal):
        print("The journal canonical is mid-merge (MERGE_HEAD exists); finish or abort it first.")
        return 0
    status = rop.dirty_open_pr_status_lines(journal)
    candidates = present_candidates(journal) + deleted_candidates(
        status, lambda p: rop.committed_shard_identity(journal, p))
    report = book_merged(journal, candidates, pr_info, make_board_fn(), datetime.now(), dry_run=args.dry_run)

    verb = "Would book" if args.dry_run else "Booked"
    print(f"{verb} {len(report['booked'])} PR(s) merged outside a session: "
          + (", ".join(f"{p}#{n}" for p, n in report["booked"]) or "none") + ".")
    for line in report["board"]:
        print(f"  board: {line}")
    if report["already"]:
        print("Already booked by a session: " + ", ".join(f"{p}#{n}" for p, n in report["already"]) + ".")
    if report["unresolved"]:
        print("Could not read from GitHub (left for a rerun): "
              + ", ".join(f"{p}#{n}" for p, n in report["unresolved"]) + ".")
    if args.dry_run or not report["written"]:
        return 0

    # Only shards git tracks need committing; a never-committed shard just disappears.
    deleted = set(rop.classify_dirty_open_pr_paths(rop.dirty_open_pr_status_lines(journal))["deleted"])
    paths = report["written"] + [p for p in report["unlinked"] if p in deleted]
    cmd = commit_command(journal, paths)
    branch = rop._safe_branch_label(rop.current_branch(journal))
    print(f"The canonical is on '{branch}'; commit only on today's draft branch, then push:")
    print(cmd or "  (a path failed the safety check; commit these by hand: " + ", ".join(paths) + ")")
    return 0


if __name__ == "__main__":
    sys.exit(main())
