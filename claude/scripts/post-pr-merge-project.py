#!/usr/bin/env python3
"""Claude Code PostToolUse hook — detects 'gh pr merge' and automatically
moves the linked issue's GitHub Project item to Done.

Project opt-in: add .claude/hook-config.json to the project root with
'status_field_id' and 'done_option_id' fields (in addition to the existing
project fields). Projects without these fields are silently skipped.

hook-config.json schema (fields used by this hook):
  {
    "repo":            "owner/repo-name",
    "project_number":  "3",
    "project_owner":   "brownm09",
    "project_node_id": "PVT_kwHOAjEKvM4BWKFe",
    "status_field_id": "PVTSSF_...",
    "done_option_id":  "98236657"
  }

Also fires for the PowerShell tool (dev-env#763): registered under both the
Bash and PowerShell PostToolUse matchers in settings.json, since PowerShell is
an equally sanctioned way to run `gh pr merge` in this environment.

Stdin JSON shape (PostToolUse):
  {
    "hook_event_name": "PostToolUse",
    "tool_name": "Bash",  # or "PowerShell"
    "tool_input": {"command": "...", "description": "..."},
    "tool_response": {"stdout": "...", "stderr": "..."},  # NOT "output" — ADR-049
    "session_id": "...",
    "cwd": "..."
  }

Exit 0  — no confirmed merge, no config, or no Closes ref; silent
Exit 2  — item moved to Done (success) or move failed (fallback command shown)
"""
import _winsubp  # noqa: F401  -- suppress console windows on Windows
import json
import os
import re
import subprocess
import sys

from _gh_project import evict_item_cache_entry, lookup_cached_item_id, write_item_cache_entry
from _hookio import (
    confirm_merge_via_gh,
    effective_merge_dir,
    is_merge_help_only,
    is_pr_merge_command,
    is_rest_merge_command,
    load_hook_input,
    mask_prose_flag_values,
    merge_pr_number_from_output,
    output_has_merge_marker,
    output_has_rest_merge_marker,
    read_command,
    read_command_output,
    read_cwd,
    SHELL_TOOLS,
)
import _gh_rest
import _hookutil
from _repo_target import (
    merge_args,
    positional_number,
    pr_number_from_pr_url,
    pr_number_from_rest_merge_path,
    repo_from_flag,
    repo_from_pr_url,
    repo_from_rest_merge_path,
)

CONFIG_FILE = ".claude/hook-config.json"

# One issue or PR's own board items: 1 GraphQL point, against about 1,011 for a full
# `gh project item-list` of the 900-item board (dev-env#1246). Keep in step with
# get-project-item.sh's copy. includeArchived is false, against GitHub's default of
# true, because an archived item isn't one a caller should be moving.
_ITEM_LOOKUP_QUERY = """query($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) {
    issueOrPullRequest(number: $number) {
      ... on Issue { projectItems(first: 20, includeArchived: false) { nodes { id project { number owner { ... on User { login } ... on Organization { login } } } } } }
      ... on PullRequest { projectItems(first: 20, includeArchived: false) { nodes { id project { number owner { ... on User { login } ... on Organization { login } } } } } }
    }
  }
}"""

_CLOSES_RE = re.compile(r"(?:closes|fixes|resolves)\s+#(\d+)", re.IGNORECASE)
# The `--repo`/`-R` flag, PR-URL, positional-number, and `gh pr merge`
# args-region extraction (with their quote-aware masking) now live in the
# shared `_repo_target` module — one implementation across the five sibling
# hooks that used to each carry a near-copy (ADR-111). `merge_succeeded` /
# `extract_pr_number`'s output-marker read still come from `_hookio`.


def load_config(cwd: str) -> dict | None:
    path = os.path.join(cwd, CONFIG_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def merge_succeeded(command: str, output: str) -> bool:
    """Return True only if the output confirms a completed merge.

    Gated on gh's merge success markers (not the exit code): a queued `--auto`
    exits 0 but prints no merge marker, and a worktree merge exits non-zero yet
    prints the marker to stderr before its local-cleanup tail fails (issue #275).
    Marker-only is deliberately stricter than the exit-0-OR-marker check in
    post-pr-merge-{pull,reclaim}.py — moving an issue to Done on a not-yet-merged
    `--auto` would be wrong, whereas a premature pull/reclaim is harmless. (#380)

    No exit code is available here in any case: the payload never carries one,
    and a call that exits non-zero runs no PostToolUse hook (dev-env#1251,
    ADR-053). So a worktree merge whose local cleanup fails reaches this hook
    only when a pipe such as ``| tail`` masks that exit code.

    Also recognizes the two-step REST merge fallback (`gh api -X PUT
    .../pulls/<N>/merge`, dev-env#986): a `gh pr merge` outage (e.g. a GitHub
    GraphQL rate-limit exhaustion) has a documented REST-only merge path that
    bypasses `gh pr merge` entirely and never prints gh's own success marker,
    so it needs its own success signal (the REST response body's
    `"merged":true`) — same marker-only strictness as above, just for a
    different command shape.

    The first branch requires the `gh pr merge` command shape too (not
    `output_has_merge_marker` alone) — a review finding (dev-env#986)
    caught the omission: without it, a compound command satisfying only
    the *REST*-command-shape half of `main()`'s widened gate could have
    an unrelated chained invocation's own gh-pr-merge marker text in its
    combined output wrongly attributed to this call. Matches the same
    `scan_top_level(...) and output_has_merge_marker(...)` pairing already
    used by the four sibling hooks' own OR-extension (`usage-snapshot.py`,
    `post-pr-merge-pull.py`, `post-pr-merge-reclaim.py`,
    `post-merge-tile-checkpoint.py`).
    """
    if is_pr_merge_command(command) and output_has_merge_marker(output):
        return True
    return is_rest_merge_command(command) and output_has_rest_merge_marker(output)


def extract_pr_number_from_command(command: str) -> int | None:
    """Derive the merged PR number from the `gh pr merge` invocation.

    `gh pr merge` output carries no `/pull/N` URL, so the command is the reliable
    source when the PR is named. Extraction is scoped to the merge invocation's
    own arguments (`_MERGE_ARGS_RE`), not the whole command, so a `/pull/N` URL in
    a `--subject`/`--body` value or a chained sibling command cannot hijack it.
    The positional number is preferred over a URL argument:
        gh pr merge 380 --squash             -> 380
        gh pr merge --squash 380             -> 380  (flag-before-arg)
        gh pr merge <url>/pull/380 --squash  -> 380
    A bare `gh pr merge --squash --delete-branch` (the current branch's PR) names
    no number; the caller then falls back to the output success marker. (#380)

    Args-region bounding is quote-aware (`_merge_args`, dev-env#660, ADR-050
    Amendment 20): a positional number placed AFTER a --subject/--body value
    containing a bare separator character (e.g. `--subject "part1 && part2"
    42 --repo o/r`) is no longer silently missed.

    The positional-number match itself also runs against a `mask_quoted_spans`-
    masked copy of `args` (dev-env#650, ADR-050 Amendment 19), so a
    `--subject`/`--body` value containing a space-separated bare number
    ("resolves 42 items") cannot be mistaken for the real merged PR number —
    the same quoted-value blind spot Amendment 15 closed for the repo-flag
    regex family, just for a bare-digit token instead of a `--repo`/`-R` flag.
    These two fixes are complementary, not overlapping: Amendment 20 ensures
    `args` itself is not prematurely truncated before this search ever runs;
    Amendment 19 ensures the search WITHIN `args` isn't hijacked by a decoy.

    The `_PR_URL_RE` fallback below runs against a `mask_prose_flag_values`-
    masked copy of `args` instead (dev-env#664, ADR-050 Amendment 21), so a
    `--subject`/`--body` value containing a URL-shaped decoy (e.g. "see
    https://github.com/other/repo/pull/99 for context") can't false-match
    either — mirrors `extract_repo_from_command`'s own `_PR_URL_REPO_RE` fix
    (dev-env#634, Amendment 17), just for the PR-number extraction path
    instead of the repo-name one. A bare quoted PR-URL positional argument
    (`gh pr merge "https://github.com/o/r/pull/380"`, never preceded by
    `--subject`/`--body`, see `test_cmd_url`) is a legitimate, already-
    supported shape that `mask_prose_flag_values` leaves untouched, unlike
    blanket `mask_quoted_spans`.
    """
    args = merge_args(command)
    if args is None:
        return None
    # Positional number token (`380`), tolerant of flags before it; a digit run
    # inside a flag value (`--foo=12`) or a branch name (`my-branch-2`) is not a
    # standalone token and is correctly ignored. `positional_number` masks the
    # args (dev-env#650) so a bare decoy number in a --subject/--body value is
    # ignored; the URL fallback masks --subject/--body values (dev-env#664) so a
    # URL-shaped decoy there can't false-match either.
    num = positional_number(args)
    if num is not None:
        return num
    return pr_number_from_pr_url(mask_prose_flag_values(args))


def extract_repo_from_command(command: str) -> str | None:
    """Derive the owner/repo a `gh pr merge` invocation explicitly targets.

    Mirrors `extract_pr_number_from_command`: scoped to the merge invocation's
    own arguments (`_MERGE_ARGS_RE`) so a `/pull/N` URL in a `--subject`/`--body`
    value or a chained sibling command cannot hijack it. An explicit `--repo`
    flag is checked first — the highest-confidence signal, mirroring
    `_effective_merge_repo`'s resolution order in `pr-merge-reminder.py`
    (dev-env#470) — so a `--subject`/`--body` value that happens to mention an
    unrelated PR URL cannot override an explicitly-named `--repo` (review
    finding on dev-env#559 / PR #572: without this check, `gh pr merge --repo
    a/b 380 --subject "see https://github.com/c/d/pull/1"` would extract "c/d"
    instead of "a/b", falsely mismatching a legitimate same-repo merge and
    silently skipping its Done-move). Only a `--repo` flag or a PR URL names a
    repo explicitly — `gh pr merge 380 --squash` (bare number) and
    `gh pr merge --squash --delete-branch` (the current branch's own PR) both
    return None; the caller then falls back to cwd's own config.

    This is what `get_pr_body`/`confirm_merge_via_gh` should query — the merge
    command's actual target repo, not necessarily the one named in cwd's
    config (dev-env#559: a `gh pr merge <cross-repo URL>` run from an unrelated
    cwd silently resolved to cwd's own repo and fetched the wrong PR's body).

    The `--repo`/`-R` flag check runs against a `mask_quoted_spans`-masked copy
    of `args` (dev-env#626, ADR-050 Amendment 15), so a `--subject`/`--body`
    value containing a space-separated "-R other/repo" substring cannot be
    mistaken for a real flag. The URL fallback runs against a
    `mask_prose_flag_values`-masked copy of `args` instead (dev-env#634, ADR-050
    Amendment 17), so a `--subject`/`--body` value containing a URL-shaped
    decoy can't false-match either — while a *bare* quoted `/pull/N` URL
    positional argument (e.g. `gh pr merge "https://github.com/o/r/pull/1"`,
    never preceded by `--subject`/`--body`) is a legitimate, already-supported
    shape (see `test_repo_from_cross_repo_url`) that `mask_prose_flag_values`
    leaves untouched, unlike blanket `mask_quoted_spans`.

    Args-region bounding is quote-aware (`_merge_args`, dev-env#660, ADR-050
    Amendment 20): a `--repo` flag placed AFTER a --subject/--body value
    containing a bare separator character (e.g. `--subject "part1 && part2"
    --repo o/r`, or even an ordinary subject like `--subject "R&D tracking"`)
    is no longer silently dropped.
    """
    args = merge_args(command)
    if args is None:
        return None
    flag_repo = repo_from_flag(args)
    if flag_repo:
        return flag_repo
    return repo_from_pr_url(mask_prose_flag_values(args))


def extract_pr_number(output: str) -> int | None:
    """Find the merged PR number in command output.

    Prefers a legacy `/pull/N` URL (most recent line); otherwise reads gh's
    success marker "Squashed and merged pull request #N" — including the
    cross-repo "owner/repo#N" variant — via the shared `_hookio` helper.
    """
    for line in reversed(output.strip().splitlines()):
        n = pr_number_from_pr_url(line)
        if n is not None:
            return n
    return merge_pr_number_from_output(output)


def resolve_command_repo(command: str) -> str | None:
    """The explicit repo target named in *command*, or ``None``.

    Prefers `extract_repo_from_command`'s `gh pr merge` resolution (--repo
    flag, then a PR URL); falls back to the two-step REST merge fallback's
    own `repos/<owner>/<repo>/pulls/<N>/merge` path (dev-env#986), which
    always names its target repo explicitly. Split out from main() so this
    combination is independently testable (mirrors post-pr-merge-pull.py's
    format_pull_message/plan_advisory extraction pattern).

    The REST-path fallback is gated behind `is_rest_merge_command(command)` —
    a review finding (dev-env#986) caught that calling
    `repo_from_rest_merge_path` unconditionally on the raw command (with no
    `is_rest_merge_command` gate, unlike `merge_succeeded`'s own REST branch)
    let a `--subject`/`--body` decoy shaped like a REST merge path hijack
    resolution even on an ordinary `gh pr merge` command that named no repo
    of its own — e.g. `gh pr merge 42 --squash --subject "fix:
    repos/other/repo/pulls/9/merge"` would have silently resolved to
    "other/repo" instead of falling back to cwd's own config.
    """
    repo = extract_repo_from_command(command)
    if repo is not None:
        return repo
    if not is_rest_merge_command(command):
        return None
    return repo_from_rest_merge_path(command)


def resolve_command_pr_number(command: str, output: str) -> int | None:
    """The merged PR number, or ``None``.

    Prefers the command's own explicit number (`extract_pr_number_from_command`
    — a positional number or PR URL), then the REST merge fallback's own
    `.../pulls/<N>/merge` path (dev-env#986, gated behind
    `is_rest_merge_command(command)` for the identical decoy-hijack reason
    documented on `resolve_command_repo` above), then falls back to the
    output's success marker (`extract_pr_number`). Split out from main() for
    the same testability reason as `resolve_command_repo`.
    """
    num = extract_pr_number_from_command(command)
    if num is not None:
        return num
    if is_rest_merge_command(command):
        num = pr_number_from_rest_merge_path(command)
        if num is not None:
            return num
    return extract_pr_number(output)


def get_pr_body(pr_number: int, repo: str) -> str | None:
    if _gh_rest.is_cloud():  # gh pr is rejected in cloud (dev-env#1410)
        pr = _gh_rest.pr_view(str(pr_number), repo, None, set())
        return None if pr is None else pr["body"]
    try:
        result = subprocess.run(
            ["gh", "pr", "view", str(pr_number), "--json", "body", "--repo", repo],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if result.returncode != 0:
            return None
        data = json.loads(result.stdout)
        return data.get("body", "")
    except Exception:
        return None


def parse_closes_numbers(body: str) -> list[int]:
    return [int(n) for n in _CLOSES_RE.findall(body)]


def _match_project_item(response: dict, project_number: str, project_owner: str) -> str | None:
    """Pure scan of an `_ITEM_LOOKUP_QUERY` response for the item on the board named
    by `project_number` AND `project_owner`. None if no item matches both. Extracted
    so the board filter is unit-testable without a live `gh` call.

    The query is already scoped to one repo and number, but an issue can sit on
    several boards, and a board number alone is ambiguous (brownm09 and merickvaughn
    each have a board 2). Accepting any other board's item here could move the wrong
    item to Done and write it into the shared cache, where get-project-item.sh and
    every later merge would read it back as if it were correct."""
    data = response.get("data") or {}
    target = (data.get("repository") or {}).get("issueOrPullRequest") or {}
    for node in (target.get("projectItems") or {}).get("nodes") or []:
        project = (node or {}).get("project") or {}
        owner = (project.get("owner") or {}).get("login") or ""
        if str(project.get("number")) == str(project_number) and owner.lower() == project_owner.lower():
            return node.get("id")
    return None


def find_project_item(issue_number: int, config: dict) -> str | None:
    """Resolve the project item ID for `issue_number`. Checks the shared item-ID
    cache first (dev-env#1057, ADR-141) -- a hit costs zero `gh` calls, which
    matters here since this runs on EVERY PR merge. On a miss, asks GitHub for that
    one issue or PR's own board items (1 GraphQL point, dev-env#1246), matched via
    `_match_project_item`, and populates the cache on a successful match so a
    repeat lookup (e.g. a second `Closes #N` in the same merge) hits."""
    repo = config.get("repo", "")
    project_owner = config.get("project_owner", "")
    project_number = config.get("project_number", "")
    cached = (
        lookup_cached_item_id(project_owner, project_number, repo, issue_number)
        if repo and project_owner and project_number else None
    )
    if cached:
        return cached

    try:
        repo_owner, repo_name = repo.split("/", 1)
        result = subprocess.run(
            [
                "gh", "api", "graphql",
                "-f", f"query={_ITEM_LOOKUP_QUERY}",
                "-f", f"owner={repo_owner}",
                "-f", f"repo={repo_name}",
                "-F", f"number={issue_number}",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        # No returncode check: gh exits 1 on any GraphQL error but still prints the
        # response, which can hold the wanted item alongside an error about another
        # board the token can't read. Output with no JSON raises, caught below.
        item_id = _match_project_item(
            json.loads(result.stdout), config["project_number"], config["project_owner"]
        )
        if item_id and repo and project_owner and project_number:
            write_item_cache_entry(project_owner, project_number, repo, issue_number, item_id)
        return item_id
    except Exception:
        return None


def move_to_done(item_id: str, config: dict) -> bool:
    try:
        result = subprocess.run(
            [
                "gh", "project", "item-edit",
                "--project-id", config["project_node_id"],
                "--id", item_id,
                "--field-id", config["status_field_id"],
                "--single-select-option-id", config["done_option_id"],
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        return result.returncode == 0
    except Exception:
        return False


def main() -> None:
    _hookutil.record_heartbeat("post-pr-merge-project")
    data = load_hook_input(SHELL_TOOLS)
    if data is None:
        sys.exit(0)

    # dev-env#1031/#1033: read_command()/read_cwd() never raise on a
    # present-but-non-dict tool_input/cwd (dev-env#1028's payload shape) --
    # the pre-fix unguarded chains crashed here, silently caught by the
    # __main__ safe-exit guard below (which loses only this board-Done move,
    # an advisory side effect with other backstops -- see ADR-050 Amendment 27
    # for why pre-merge-findings-gate.py, a blocking merge gate, was fixed
    # first and separately on fail-open severity grounds).
    command = read_command(data)
    # Widened to also admit the two-step REST merge fallback's own command
    # shape (`gh api -X PUT .../pulls/<N>/merge`, dev-env#986) — the original
    # gate only recognized `gh pr merge`, so a REST-only merge exited here
    # before ever reaching the marker check below.
    if not (is_pr_merge_command(command) or is_rest_merge_command(command)):
        sys.exit(0)

    output = read_command_output(data)
    cwd = read_cwd(data)
    # Scope config resolution to the repo the merge actually targets, not the
    # session cwd — a `cd <other-repo> && gh pr merge` (no --repo flag, no PR
    # URL) otherwise loads cwd's own project-board config and risks moving an
    # unrelated same-numbered issue on the wrong repo's board (dev-env#569,
    # extending the dev-env#559 URL-case guard below to the cd-chain case).
    # Reuses `_hookio.effective_merge_dir` (ADR-067), as its two sibling
    # merge-triggered hooks already do.
    #
    # `effective_merge_dir` only knows how to bound a cd-chain search at a
    # literal `gh pr merge` token (ADR-067); for a REST-only command it finds
    # no such token and falls back to treating the ENTIRE command as the
    # search region — so a `cd` occurring AFTER the REST merge (e.g. `gh api
    # ... && cd other-repo && npm test`) would be wrongly read as governing
    # the merge, resolving to the wrong repo's config (dev-env#986 review
    # finding). No established cd-chain convention exists for the REST shape,
    # so skip the resolver entirely there and use cwd directly rather than
    # risk a wrong-repo config resolution.
    if is_pr_merge_command(command):
        merge_dir = effective_merge_dir(command, cwd)
        if merge_dir is None:
            sys.exit(0)  # a `cd` it can't follow: don't guess the board (dev-env#1467)
    else:
        merge_dir = cwd

    config = load_config(merge_dir)
    if config is None:
        sys.exit(0)

    if not config.get("status_field_id") or not config.get("done_option_id"):
        sys.exit(0)

    repo = config.get("repo", "")
    if not repo:
        sys.exit(0)

    # Prefer the repo named in an explicit PR URL over cwd's own config — the
    # merge's actual target, not necessarily the session's pinned directory
    # (dev-env#559: a bare cross-repo PR URL, with no cd-chain and no --repo
    # flag, silently resolved to cwd's repo and fetched the wrong PR's body).
    # A bare `gh pr merge --squash --delete-branch` names no repo — keep
    # config's, unchanged from pre-#559 behavior.
    command_repo = resolve_command_repo(command)
    if command_repo is not None and command_repo.lower() != repo.lower():
        # cwd's config (project_number/project_node_id/status_field_id/
        # done_option_id below) is scoped to `repo`, not the repo actually
        # named in the command — those fields don't apply cross-repo, and
        # proceeding risks moving an unrelated, same-numbered issue on the
        # WRONG repo's board (the #559 incident: a dev-env merge, resolved
        # against a lifting-logbook-pinned cwd, moved a same-numbered
        # lifting-logbook issue to Done). Skip the whole operation rather
        # than guess.
        sys.exit(0)
    if command_repo is not None:
        repo = command_repo

    # Prefer the PR number named in the command; fall back to gh's success marker
    # for the bare `gh pr merge --squash --delete-branch` form (#380).
    pr_number = resolve_command_pr_number(command, output)

    # Confirm an actual merge (not a queued --auto or a failed merge). The
    # success marker is printed even from a worktree, where gh exits non-zero on
    # local-checkout cleanup (issue #275) — so gate on the marker first. gh's
    # already-printed success marker does not always survive to this hook's
    # captured output when it exits abruptly right after that same local-cleanup
    # failure (dev-env#489) — a missed move-to-Done has no other backstop, so
    # confirm via a live `gh pr view` call rather than silently giving up.
    if not merge_succeeded(command, output):
        # The live `gh pr view` confirmation fallback below is scoped to the
        # `gh pr merge` command shape only — matching the four sibling hooks'
        # identical re-check inside their own "not confirmed" branch. A REST
        # merge that failed to print a clean "merged":true (dev-env#986) falls
        # through here rather than reaching that fallback: it is GraphQL-backed
        # and would be a guaranteed-failing subprocess during the exact outage
        # that motivates the REST path in the first place, and (per dev-env#557
        # below) risks misattributing an unrelated already-merged PR when no PR
        # number could be resolved from the REST path (a review finding —
        # without this re-check the widened top-level gate above let a failed
        # REST command reach this fallback, contradicting this hook's own
        # documented scope decision in ADR-050 Amendment 23).
        if not is_pr_merge_command(command):
            sys.exit(0)
        # `gh pr merge --help` (or any other non-mutating gh pr merge invocation
        # that prints no marker) can categorically never attempt a real merge —
        # treat it exactly like "not a merge command at all" rather than paying
        # a live gh pr view confirmation that resolves against cwd's current
        # branch and can misattribute an unrelated already-merged PR (dev-env#557).
        if is_merge_help_only(command):
            sys.exit(0)
        confirmed_number = confirm_merge_via_gh(pr_number, repo, merge_dir)
        if confirmed_number is None:
            sys.exit(0)
        pr_number = confirmed_number

    if pr_number is None:
        sys.exit(0)

    body = get_pr_body(pr_number, repo)
    if not body:
        sys.exit(0)

    issue_numbers = parse_closes_numbers(body)
    if not issue_numbers:
        sys.exit(0)

    messages = []
    for issue_number in issue_numbers:
        item_id = find_project_item(issue_number, config)
        if item_id is None:
            messages.append(
                f"[project-hook] Issue #{issue_number} not found in project "
                f"(project {config['project_number']}, owner {config['project_owner']}).\n"
                f"  Move manually:\n"
                f"    gh project item-edit --project-id {config['project_node_id']} "
                f"--id <item-id> --field-id {config['status_field_id']} "
                f"--single-select-option-id {config['done_option_id']}"
            )
            continue

        if move_to_done(item_id, config):
            messages.append(
                f"[project-hook] Issue #{issue_number} moved to Done "
                f"(item {item_id})."
            )
        else:
            # Evict rather than leave a possibly-dead ID cached (dev-env#1057,
            # ADR-141): a failed item-edit can mean the item was removed from the
            # board since it was cached, in which case the printed manual command
            # below would tell the user to retry with an ID that no longer exists.
            # Evicting means the NEXT lookup for this issue is a fresh fetch instead
            # of a repeat of the same stale answer -- a /review finding on this PR.
            repo = config.get("repo", "")
            project_owner = config.get("project_owner", "")
            project_number = config.get("project_number", "")
            if repo and project_owner and project_number:
                evict_item_cache_entry(project_owner, project_number, repo, issue_number)
            messages.append(
                f"[project-hook] Failed to move Issue #{issue_number} to Done.\n"
                f"  Move manually:\n"
                f"    gh project item-edit --project-id {config['project_node_id']} "
                f"--id {item_id} --field-id {config['status_field_id']} "
                f"--single-select-option-id {config['done_option_id']}"
            )

    if messages:
        print("\n\n".join(messages), file=sys.stderr)
        sys.exit(2)

    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(0)
