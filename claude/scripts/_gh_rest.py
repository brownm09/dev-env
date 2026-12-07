#!/usr/bin/env python3
"""Cloud-session REST replacements for `gh pr view` / `gh pr list` (dev-env#1410).

Purpose: In a cloud session (CLAUDE_CODE_REMOTE=true) gh's proxy rejects GraphQL subcommands
such as `gh pr` and `gh issue`; only `gh api` REST calls work. This module returns the same
fields the hooks read from `gh pr view --json`, via REST. Import-only, no main().
"""
from __future__ import annotations

import _winsubp  # noqa: F401  -- suppress console windows + default UTF-8 decoding on Windows
import json
import os
import re
import subprocess
import time
from urllib.parse import quote

CLOUD_SKIP_NOTE = "[cloud] skipped: CLAUDE_CODE_REMOTE=true (gh pr/issue are unavailable in cloud sessions)"
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_PR_URL_RE = re.compile(r"github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)/pull/(\d+)")
_REMOTE_RE = re.compile(r"github\.com[:/]([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?$")


def is_cloud() -> bool:
    return os.environ.get("CLAUDE_CODE_REMOTE", "").lower() == "true"


def _api(path: str, cwd: str | None, paginate: bool = False, deadline: float | None = None):
    """`gh api <path>`; with a `deadline` (a `time.monotonic()` value) it times out by then."""
    timeout = 20.0
    if deadline is not None:
        timeout = min(timeout, deadline - time.monotonic())
        if timeout <= 0:
            raise TimeoutError("read deadline passed")
    cmd = ["gh", "api"] + (["--paginate", "--slurp"] if paginate else []) + [path]
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "gh api failed")
    data = json.loads(r.stdout)
    if paginate:  # --slurp wraps each page in an outer array
        return [x for page in data for x in page]
    return data


def _git(args: list[str], cwd: str | None, deadline: float | None = None) -> str:
    timeout = 5.0
    if deadline is not None:
        timeout = min(timeout, deadline - time.monotonic())
        if timeout <= 0:
            raise TimeoutError("read deadline passed")
    r = subprocess.run(["git", *args], capture_output=True, text=True, cwd=cwd, timeout=timeout)
    return r.stdout.strip() if r.returncode == 0 else ""


def repo_from_cwd(cwd: str | None, deadline: float | None = None) -> str | None:
    m = _REMOTE_RE.search(_git(["remote", "get-url", "origin"], cwd, deadline))
    return m.group(1) if m else None


def resolve_pr(ref: str | None, repo: str | None, cwd: str | None,
               deadline: float | None = None) -> tuple[str, int] | None:
    """(owner/repo, number) for a PR number, PR URL, or (None) the cwd branch's open PR."""
    ref = (ref or "").strip()
    m = _PR_URL_RE.search(ref)
    if m:
        return m.group(1), int(m.group(2))
    repo = repo or repo_from_cwd(cwd, deadline)
    if not repo or not _REPO_RE.match(repo):
        return None
    if ref.isdigit():
        return repo, int(ref)
    branch = ref or _git(["branch", "--show-current"], cwd, deadline)
    if not branch:
        return None
    # Like `gh pr view <branch>`: prefer the open PR, so a reused branch name can't pick an old one.
    rows = (_pulls_for_head(repo, branch, "open", cwd, deadline)
            or _pulls_for_head(repo, branch, "all", cwd, deadline))
    return (repo, rows[0]["number"]) if rows else None


def _pulls_for_head(repo: str, branch: str, state: str, cwd: str | None,
                    deadline: float | None = None) -> list:
    # Git allows # & + % in branch names; unencoded, they would corrupt the query string.
    head = quote(f"{repo.split('/')[0]}:{branch}", safe=":")
    return _api(f"repos/{repo}/pulls?state={state}&head={head}&per_page=1", cwd, deadline=deadline)


def open_pr_for_branch(branch: str, cwd: str | None) -> dict | None:
    """REST form of `gh pr list --head <branch> --state open --limit 1` -> {number,url,title}."""
    repo = repo_from_cwd(cwd)
    if not repo:
        return None
    rows = _pulls_for_head(repo, branch, "open", cwd)
    return {"number": rows[0]["number"], "url": rows[0]["html_url"], "title": rows[0]["title"]} if rows else None


# GitHub's refusal for a token that may not read the endpoint (an app installation token, as cloud
# sessions use). A rate-limit 403, a 404 or a 401 is a failed read, not an answer.
_REFUSED_RE = re.compile(r"Resource not accessible", re.IGNORECASE)


def _viewer_login(cwd: str | None, deadline: float | None) -> str | None:
    """The account `gh` runs as, or None when the token may not read `GET /user`.

    Only that refusal means "unknown viewer"; a timeout, rate limit or any other failure
    propagates, so the read fails and the caller reports it rather than guessing.
    """
    try:
        return (_api("user", cwd, deadline=deadline) or {}).get("login") or None
    except RuntimeError as exc:
        if _REFUSED_RE.search(str(exc)):
            return None
        raise


def pr_view(ref: str | None, repo: str | None, cwd: str | None, fields: set[str],
            deadline: float | None = None) -> dict | None:
    """REST equivalent of `gh pr view --json <fields>`; None on any failure.

    Supports number, url, state, body, headRefOid, labels (name), comments
    (body/createdAt/viewerDidAuthor), commits (committedDate). If the token may not read the
    viewer, no comment counts as the viewer's, `viewerUnknown` is set, and the read still succeeds.
    """
    try:
        found = resolve_pr(ref, repo, cwd, deadline)
        if found is None:
            return None
        repo, num = found
        pr = _api(f"repos/{repo}/pulls/{num}", cwd, deadline=deadline)
        out: dict = {"number": pr["number"], "url": pr["html_url"], "body": pr.get("body") or "",
                     "state": "MERGED" if pr.get("merged_at") else pr["state"].upper()}
        if "headRefOid" in fields:
            out["headRefOid"] = (pr.get("head") or {}).get("sha") or ""
        if "labels" in fields:
            out["labels"] = [{"name": lb.get("name", "")} for lb in pr.get("labels") or []]
        if "comments" in fields:
            rows = _api(f"repos/{repo}/issues/{num}/comments?per_page=100", cwd, paginate=True,
                        deadline=deadline)
            viewer = _viewer_login(cwd, deadline)  # GraphQL's viewerDidAuthor, by login
            out["comments"] = [{"body": c.get("body") or "", "createdAt": c.get("created_at"),
                                "viewerDidAuthor": bool(viewer) and (c.get("user") or {}).get("login") == viewer}
                               for c in rows]
            if viewer is None:
                out["viewerUnknown"] = True
        if "commits" in fields:
            rows = _api(f"repos/{repo}/pulls/{num}/commits?per_page=100", cwd, paginate=True,
                        deadline=deadline)
            out["commits"] = [{"committedDate": (c.get("commit", {}).get("committer") or {}).get("date")}
                              for c in rows]
        return out
    except Exception:
        return None


def pr_view_from_cmd(view_cmd: list[str], cwd: str | None, deadline: float | None = None) -> dict | None:
    """Run a `["gh","pr","view",[ref],["--repo",R],"--json",F]` command via REST."""
    rest = view_cmd[3:]
    ref = rest[0] if rest and not rest[0].startswith("--") else None
    repo = rest[rest.index("--repo") + 1] if "--repo" in rest else None
    fields = set(rest[rest.index("--json") + 1].split(",")) if "--json" in rest else set()
    return pr_view(ref, repo, cwd, fields, deadline)
