#!/usr/bin/env python3
"""Claude Code PostToolUse hook — detects 'gh pr create', 'gh pr merge', or
'git push' (when the pushed branch has an open PR) in Bash commands and emits
journal-update reminders via stderr (exit code 2) so Claude sees them.

Matches only actual CLI invocations, not the string appearing inside commit
messages, heredocs, or other quoted arguments.

Also fires for the PowerShell tool (dev-env#763): registered under both the
Bash and PowerShell PostToolUse matchers in settings.json, since PowerShell is
an equally sanctioned way to run `gh pr create`/`gh pr merge`/`git push` in
this environment.

Stdin JSON shape (PostToolUse):
  {
    "hook_event_name": "PostToolUse",
    "tool_name": "Bash",  # or "PowerShell"
    "tool_input": {"command": "...", "description": "..."},
    "tool_response": {"stdout": "...", "stderr": "..."},  # no exitCode key (ADR-050 Amendment 31)
    "session_id": "...",
    "cwd": "..."
  }

Output is read via _hookio.read_command_output (stdout+stderr, legacy output fallback)
per ADR-049/ADR-050 — do NOT read tool_response.output directly.

Exit 0  — no relevant command detected, or a detected command with nothing to
          remind about (a gh pr create that printed no URL); no action
Exit 2  — a created PR, a confirmed merge, or a git push to an open PR;
          reminder(s) emitted via stderr
"""
import _winsubp  # noqa: F401  -- suppress console windows on Windows
import json
import os
import re
import subprocess
import sys

from _hookio import (
    confirm_merge_via_gh,
    created_item_url,
    effective_merge_dir,
    is_absolute_path,
    is_merge_help_only,
    is_pr_merge_command,
    is_rest_merge_command,
    load_hook_input,
    output_has_merge_marker,
    output_has_rest_merge_marker,
    read_command,
    read_command_output,
    read_cwd,
    scan_top_level,
    SHELL_TOOLS,
)
import _gh_rest
import _hookutil
from _repo_target import create_args, merge_args, merge_target, repo_from_flag

# Matches the start of a statement token against `gh pr create` or `git push`
# (`gh pr merge` is `_hookio.is_pr_merge_command`, dev-env#1168).
_CREATE_RE = re.compile(r"(?:cd\s+\S+\s+&&\s+)?gh\s+pr\s+create\b")
_PUSH_RE = re.compile(r"(?:cd\s+\S+\s+&&\s+)?git\s+push\b")

# Path fragment that identifies the engineering-journal repo — push events
# there are handled by stub-push-archive-reminder.py, not this script.
_EJ_REPO_FRAGMENT = "engineering-journal"

# A `cd <path> &&` (or `;`) prefix chains a later `git push` into <path>'s repo,
# not cwd's.  Captures the directory token (quoted or bare) so the open-PR lookup
# can be scoped to the repo the push actually targets — the cross-repo
# false-positive fixed in issue #442 / ADR-065.
_CD_CHAIN_RE = re.compile(r"""cd\s+("[^"]+"|'[^']+'|[^\s;&|]+)\s*(?:&&|;)""")
# Bare `git push` locator — bounds the cd search to the region *before* the push.
# Distinct from _PUSH_RE (which optionally eats a cd prefix and would hide it).
_BARE_PUSH_RE = re.compile(r"\bgit\s+push\b")


def _check_create_stmt(token: str) -> bool:
    return bool(_CREATE_RE.match(token.lstrip()))


def _check_push_stmt(token: str) -> bool:
    return bool(_PUSH_RE.match(token.lstrip()))


def is_pr_create_command(command: str) -> bool:
    """Return True only when *command* contains a top-level `gh pr create`."""
    return scan_top_level(command, _check_create_stmt)


def is_git_push_command(command: str) -> bool:
    """Return True only when *command* contains a top-level `git push`."""
    return scan_top_level(command, _check_push_stmt)


def _open_pr_for_cwd(cwd: str) -> dict | None:
    """Return the first open PR for the current branch in *cwd*, or None.

    Returns a dict with keys ``number``, ``url``, and ``title``.
    Returns None when *cwd* is the engineering-journal repo (handled by
    stub-push-archive-reminder.py) or when no open PR exists.

    Note: uses ``git branch --show-current`` (the checked-out branch), not the
    push refspec.  Correct for the common case of ``git push`` with no explicit
    refspec; may miss or mismatch on ``git push origin other:target`` patterns.
    """
    if _EJ_REPO_FRAGMENT in cwd.replace("\\", "/"):
        return None
    try:
        branch_result = subprocess.run(
            ["git", "branch", "--show-current"],
            capture_output=True, text=True, timeout=5, cwd=cwd,
        )
        branch = branch_result.stdout.strip()
        if not branch:
            return None
        if _gh_rest.is_cloud():  # gh pr is rejected in cloud (dev-env#1410)
            return _gh_rest.open_pr_for_branch(branch, cwd)
        pr_result = subprocess.run(
            ["gh", "pr", "list", "--head", branch,
             "--json", "number,url,title", "--state", "open", "--limit", "1"],
            capture_output=True, text=True, timeout=10, cwd=cwd,
        )
        if pr_result.returncode != 0:
            return None
        prs = json.loads(pr_result.stdout or "[]")
        return prs[0] if prs else None
    except Exception:
        return None


def _effective_push_dir(command: str, cwd: str) -> str:
    """Best-effort directory a top-level ``git push`` in *command* runs in.

    When a ``cd <path> &&`` (or ``;``) prefix chains into the push — e.g.
    ``cd /other/repo && git push`` — return <path> (resolved against *cwd* when
    relative), so the open-PR lookup is scoped to the repo the push actually
    targets rather than the session cwd.  A bare ``git push`` returns *cwd*.

    Conservative by design: any shape it cannot parse confidently (no governing
    ``cd``, the push hidden behind quoting, etc.) falls back to *cwd*, so the
    worst case is the pre-#442 behavior — never a wrong-repo positive — and a
    mis-resolved directory simply yields no open PR downstream (a silent no-op).
    """
    push = _BARE_PUSH_RE.search(command)
    region = command[: push.start()] if push else command
    target = None
    for m in _CD_CHAIN_RE.finditer(region):
        target = m.group(1)  # the last cd before the push is the one that governs it
    if not target:
        return cwd
    path = target.strip("\"'")
    if not is_absolute_path(path):
        # A relative target resolves against cwd, not against any earlier `cd` in
        # the same chain (`cd /a && cd b && git push` -> cwd/b, not /a/b).  That
        # mis-resolve is a downstream silent no-op (no such dir -> no open PR),
        # never a wrong-repo positive — a documented ADR-065 limit.
        path = os.path.normpath(os.path.join(cwd, path))
    return path


def _effective_merge_repo(command: str, cwd: str) -> str:
    """Best-effort repo label for a top-level ``gh pr merge`` in *command*.

    An explicit ``--repo``/``-R owner/repo`` flag takes precedence over cwd and
    any ``cd``-chain prefix — e.g. ``gh pr merge 110 --repo other/repo`` run
    from an unrelated cwd reports ``other/repo``, not the session directory
    (dev-env#470; ``-R`` shorthand added in dev-env#616). Falls back to
    ``effective_merge_dir(command, cwd)`` (the cd-chain / cwd resolution,
    ADR-067) when no ``--repo``/``-R`` flag is present.

    The flag search is scoped to the ``gh pr merge`` invocation's own args
    (``merge_args``) — the shared, statement-scoped resolver (ADR-111) — so a
    chained sibling ``gh pr create --repo X`` statement's flag can no longer
    cross-contaminate this one (dev-env#667/#482 Gap 1: whichever ``--repo``
    appeared textually first in the whole masked command previously won for
    both functions, regardless of which statement it belonged to).
    ``repo_from_flag`` masks the args with ``mask_quoted_spans`` internally
    (dev-env#626, ADR-050 Amendment 15), so a ``--subject``/``--body`` decoy
    can't false-match.
    """
    args = merge_args(command)
    if args is not None:
        flag_repo = repo_from_flag(args)
        if flag_repo:
            return flag_repo
    elif is_rest_merge_command(command):
        # No established cd-chain convention for the two-step REST merge
        # fallback shape (`gh api -X PUT .../pulls/<N>/merge`, dev-env#986,
        # ADR-050 Amendment 23): effective_merge_dir only knows how to bound
        # its cd-chain search at a literal `gh pr merge` token, so for a
        # REST-only command it finds none and falls back to searching the
        # ENTIRE command -- a `cd` occurring AFTER the REST call would be
        # wrongly read as governing it. Use cwd directly instead of risking
        # that misresolution (mirrors post-pr-merge-project.py's identical
        # guard for this exact shape).
        return cwd
    # Only a label for the reminder, so the session directory will do when the `cd` can't be
    # followed (dev-env#1467).
    return effective_merge_dir(command, cwd) or cwd


def _effective_create_repo(command: str, cwd: str) -> str:
    """Best-effort repo label for a top-level ``gh pr create`` in *command*.

    An explicit ``--repo``/``-R owner/repo`` flag takes precedence over cwd —
    e.g. ``gh pr create --repo other/repo`` run from an unrelated cwd reports
    ``other/repo``, not the session directory (dev-env#646). Falls back to
    *cwd* when no ``--repo``/``-R`` flag is present — mirroring
    ``_effective_merge_repo``'s flag-first precedence (dev-env#470/#616), but
    unlike that function there is no cd-chain-aware dir to fall back to here:
    the ``is_create`` message branch has only ever reported cwd, so an
    unflagged create command's reminder is unchanged by this addition.

    The flag search is scoped to the ``gh pr create`` invocation's own args
    (``create_args``, ADR-111), so a chained sibling ``gh pr merge --repo Y``
    statement's flag can no longer cross-contaminate this one (dev-env#667).
    """
    args = create_args(command)
    if args is not None:
        flag_repo = repo_from_flag(args)
        if flag_repo:
            return flag_repo
    return cwd


def _create_shard_step(output: str) -> str:
    """Return the shard-writing instruction lines for a gh pr create reminder.

    When *output* contains the PR URL printed by gh pr create, includes the
    parsed PR number and URL so the session doesn't have to look them up.

    Instructs the Write tool, never a shell echo/redirect: ADR-129
    (pre-tool-use-journal-shell-write-guard.py) mechanically blocks a
    shell-based write to this exact path shape, and an echo'd instruction
    here would tell Claude to do the very thing that hook exists to stop.
    """
    pr_url = created_item_url(output, "pull")
    if pr_url:
        pr_number = pr_url.rsplit("/", 1)[1]
        return (
            f"\n  3a. Write the open-PR shard with the Write tool (never echo/a redirect --"
            f" ADR-129) for PR #{pr_number}:\n"
            f"       Path: sessions/<project>/open-prs/{pr_number}.json\n"
            f'       Content: {{"pr":{pr_number},"url":"{pr_url}",'
            '"topic":"<H2 heading from stub>","stub":"YYYY-MM-DD_HHMMSS.stub.md",'
            '"opened":"YYYY-MM-DD"}'
            "\n  3b. Stage it alongside the stub: git add sessions/<project>/open-prs/"
        )
    return (
        "\n  3a. Write the open-PR shard with the Write tool (never echo/a redirect --"
        " ADR-129): sessions/<project>/open-prs/<N>.json\n"
        "       Fields: pr (int), url, topic (H2 from stub), stub (filename),"
        " opened (YYYY-MM-DD)\n"
        "  3b. Stage it alongside the stub: git add sessions/<project>/open-prs/"
    )


def _is_successful_merge_call(output: str) -> bool:
    """Return True iff a gh pr merge call completed the remote merge.

    Gated on gh's success marker alone, not the exit code: a worktree merge
    exits non-zero on local cleanup ('main is already checked out') even when
    the remote merge succeeded (issue #275), while a clean exit 0 is also true
    for non-merge invocations like `gh pr merge --help` or a queued `--auto` —
    neither of which the caller's `is_pr_merge_command` command-shape check
    filters out. Mirrors merge_succeeded() in post-pr-merge-project.py and
    merge_confirmed() in usage-snapshot.py (dev-env#485).

    No exit code is available here in any case: the payload never carries one,
    and a call that exits non-zero runs no PostToolUse hook (dev-env#1251,
    ADR-053). So a worktree merge whose local cleanup fails reaches this hook
    only when a pipe such as ``| tail`` masks that exit code.
    """
    return output_has_merge_marker(output)


def _build_messages(
    command: str,
    cwd: str,
    output: str,
    is_create: bool,
    is_merge: bool,
    is_push: bool,
    live_confirmed: bool | None = None,
) -> list[str]:
    """Build the reminder message(s) for a detected create/merge/push command.

    Each message is gated on its own success condition rather than a shared
    early exit, so a chained command matching more than one of is_create /
    is_merge / is_push (e.g. `gh pr create --fill && gh pr merge --auto`)
    still gets the reminder for whichever half actually succeeded — an
    incomplete merge sub-check (no success marker: a queued --auto, or
    --help) must not suppress an otherwise-legitimate create reminder in the
    same command (dev-env#494).

    gh pr merge is confirmed via the output marker alone, not the exit code —
    a worktree exits non-zero on local cleanup despite a real merge (#275),
    while a clean exit 0 does NOT mean a merge happened (--help, a queued
    --auto).

    No exit code is available here in any case: the payload never carries one,
    and a call that exits non-zero runs no PostToolUse hook (dev-env#1251,
    ADR-053). So a worktree merge whose local cleanup fails reaches this hook
    only when a pipe such as ``| tail`` masks that exit code.

    *live_confirmed* — dev-env#504: gh's marker does not always survive to
    this hook's captured output (dev-env#489); it reached 0 of 519 recorded
    merge results in dev-env#1251's replay. `main()` resolves the
    live `gh pr view` fallback (a subprocess call) itself, BEFORE calling this
    function, and passes the result here — this function never shells out.
    `None` (the default) means main() never attempted the live check (marker
    already found, a help-only call, or not a `gh pr merge`) and `merge_ok` keeps
    its marker-only value, so every existing caller/test that omits this
    parameter is unaffected. `True`/`False` means main() did attempt it and
    authoritatively overrides `merge_ok`.

    Also recognizes the two-step REST merge fallback (`gh api -X PUT
    .../pulls/<N>/merge`, dev-env#986, dev-env#991) as an independent path to
    `merge_ok` — a `gh pr merge` outage (e.g. a GitHub GraphQL rate-limit
    exhaustion) never satisfies `is_merge`, so without this OR branch a merge
    completed via the REST fallback would silently skip the journal reminder
    below. Deliberately NOT wired into the `live_confirmed` fallback above —
    that live `gh pr view` check stays scoped to the original `gh pr merge`
    command shape only (ADR-050 Amendment 23's scope decision: a REST call
    that fails to print a clean `"merged":true` falls through to the same
    silent no-op an unrecognized command already gets, rather than paying a
    GraphQL-backed confirmation during the exact outage that motivates the
    REST path).

    The create reminder also needs the URL gh prints on success. The real Bash
    payload has no exitCode key (ADR-049, dev-env#1251), so only the output can
    show that a create in a chain failed (dev-env#1243). A confirmed merge doesn't stand in for that URL: `gh pr create;
    gh pr merge 5` can merge a different PR. Empty output shows nothing either way,
    as with `run_in_background`, so it keeps the generic reminder. A failed create
    no longer suppresses the push reminder either: `git push; gh pr create` on a
    branch that already has a PR still pushed to that PR.
    """
    merge_ok = is_merge and _is_successful_merge_call(output)
    if not merge_ok:
        merge_ok = is_rest_merge_command(command) and output_has_rest_merge_marker(output)
    if live_confirmed is not None:
        merge_ok = live_confirmed
    create_ok = is_create and (
        not output.strip() or bool(created_item_url(output, "pull"))
    )
    messages = []

    if create_ok:
        shard_step = _create_shard_step(output)
        create_repo = _effective_create_repo(command, cwd)
        messages.append(
            "[journal-reminder] gh pr create detected — write the journal stub AND"
            " open-PR shard NOW:\n"
            f"  cwd: {cwd}\n"
            f"  repo: {create_repo}\n"
            "  Rationale: the stub captures session context while it's intact;\n"
            "  compaction or session corruption after this point loses it permanently.\n"
            "  1. Identify the project journal path from the repo above.\n"
            "  2. Check out or create the draft branch in engineering-journal.\n"
            "  3. Write the session block for this session — start directly with a"
            " `## Session: YYYY-MM-DD HH:MM — <topic>` heading (no header marker needed)."
            + shard_step + "\n"
            "  4. Add token comment and <!-- next-session-context --> paragraph.\n"
            "  5. git add the stub, manifest shard, and open-PR shard written above.\n"
            '  6. git commit -m "draft: YYYY-MM-DD session N" -- <those same files>'
            " && git push"
        )

    if merge_ok:
        merge_dir = _effective_merge_repo(command, cwd)
        messages.append(
            "[journal-reminder] gh pr merge detected — update the engineering journal now:\n"
            f"  cwd: {cwd}\n"
            f"  repo: {merge_dir}\n"
            "  1. Identify the project journal path from the repo above.\n"
            "  2. Check out or create the draft branch in engineering-journal.\n"
            "  3. Update this session's stub with the merge details (or write a new"
            " stub if this is a fresh session).\n"
            "  4. Add token comment and <!-- next-session-context --> paragraph.\n"
            "  5. git add the updated stub (and manifest shard, if this session's own).\n"
            '  6. git commit -m "draft: YYYY-MM-DD session N" -- <those same files>'
            " && git push"
        )

    if is_push and not (create_ok or is_merge or is_rest_merge_command(command)):
        # Scope the open-PR lookup to the repo the push actually targets: a
        # `cd <other-repo> && git push` must not fire the session cwd's reminder
        # (issue #442 / ADR-065).  Engineering-journal pushes route into the
        # _open_pr_for_cwd EJ skip once their real target dir is used.  The
        # reminder fires on every qualifying push (each carries new journalable
        # content); scoping — not dedup — is what removes the #442 cross-repo noise.
        #
        # `is_rest_merge_command(command)` (dev-env#986, dev-env#991) is
        # included alongside create_ok/is_merge for the identical reason: a
        # chained `gh api -X PUT .../pulls/<N>/merge && git push` is BOTH a
        # REST merge and a push in one command -- without this, merge_ok
        # (fired via the REST OR-branch above) would produce the merge
        # reminder while this suppression missed it (is_merge stays False
        # for the REST shape), producing a duplicate push reminder for the
        # same event. Checked unconditionally on command shape (like
        # is_merge itself), not gated on the marker -- a REST call attempted
        # but not yet confirmed should suppress the push reminder the same
        # way an unconfirmed `gh pr merge` already does via is_merge alone.
        push_dir = _effective_push_dir(command, cwd)
        pr = _open_pr_for_cwd(push_dir)
        if pr:
            messages.append(
                f"[journal-reminder] git push detected for PR #{pr['number']} — "
                f"update the engineering journal NOW:\n"
                f"  PR: {pr['url']} — {pr['title']}\n"
                f"  repo: {push_dir}\n"
                "  Check whether a stub already exists for this session:\n"
                "  - If YES: update it in place (append new content to the session block).\n"
                "  - If NO: create a new stub for this push session.\n"
                "  Document what changed and why (review findings addressed,\n"
                "  approach decisions, what was pushed).\n"
                "  1. Identify the project journal path from the repo above.\n"
                "  2. Check out the draft branch in engineering-journal.\n"
                "  3. Find today's stub for this session, or create one if absent.\n"
                "  4. Add/update token comment and <!-- next-session-context --> paragraph.\n"
                "  5. git add the stub (and manifest shard, if this session's own).\n"
                '  6. git commit -m "draft: YYYY-MM-DD session N" -- <those same files>'
                " && git push"
            )

    return messages


def main() -> None:
    _hookutil.record_heartbeat("pr-merge-reminder")
    data = load_hook_input(SHELL_TOOLS)
    if data is None:
        sys.exit(0)

    # dev-env#1031/#1033: read_command() never raises on a present-but-non-dict
    # tool_input (dev-env#1028's payload shape) -- the pre-fix unguarded chains
    # crashed here, silently caught by the __main__ safe-exit guard below (see
    # ADR-050 Amendment 27).
    #
    # cwd keeps its own `read_cwd(data) or "<unknown>"` form rather than the
    # bare `read_cwd(data)` every other sibling hook uses: this file's pre-fix
    # default was the literal string "<unknown>" (not ""), and that value is
    # displayed verbatim in this hook's own reminder text (`f"  cwd: {cwd}\n"`
    # below) -- falling back to "" instead would silently change what a user
    # reading the reminder sees for a missing/malformed cwd.
    command = read_command(data)
    cwd = read_cwd(data) or "<unknown>"

    is_merge = is_pr_merge_command(command)
    # dev-env#1436: this hook also runs on PostToolUseFailure, so a merge that
    # merged before its branch delete failed is still seen. A failed create or
    # push made nothing, and the failure payload's missing output would read as
    # a created PR, so only the merge check runs for that event.
    failed_call = data.get("hook_event_name") == "PostToolUseFailure"
    is_create = not failed_call and is_pr_create_command(command)
    is_push = not failed_call and is_git_push_command(command)

    # is_rest_merge_command (dev-env#986, dev-env#991) admits the two-step
    # REST merge fallback shape too -- a REST-only command matches none of
    # is_create/is_merge/is_push, so without this the gate below would exit
    # before _build_messages ever gets a chance to fire the merge reminder.
    if not (is_create or is_merge or is_push or is_rest_merge_command(command)):
        sys.exit(0)

    output = read_command_output(data)

    # dev-env#504: when the marker-based check fails for a genuine gh pr
    # merge, fall back to a live `gh pr view` confirmation (dev-env#489)
    # before conceding no merge happened. Resolved here, not inside
    # _build_messages, so that function's existing direct-call test suite
    # can never trigger a live subprocess.
    #
    # gh's marker reached 0 of 519 recorded merge results (dev-env#1251),
    # so this is how a gh pr merge is confirmed in practice. Until
    # dev-env#1251 this also required a non-zero exit code, which the
    # payload never carries, so the fallback never ran.
    #
    # `gh pr merge --help` (or any other non-mutating gh pr merge invocation
    # that prints no marker) can categorically never attempt a real merge —
    # excluded here so it is treated exactly like "not a merge command at
    # all" rather than paying a live gh pr view confirmation that resolves
    # against cwd's current branch and can misattribute an unrelated
    # already-merged PR (dev-env#557).
    live_confirmed = None
    if (
        is_merge
        and not _is_successful_merge_call(output)
        and not is_merge_help_only(command)
    ):
        live_confirmed = (
            confirm_merge_via_gh(*merge_target(command), effective_merge_dir(command, cwd)) is not None
        )

    messages = _build_messages(
        command, cwd, output, is_create, is_merge, is_push,
        live_confirmed=live_confirmed,
    )

    if not messages:
        sys.exit(0)

    print("\n\n".join(messages), file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    # Never crash the user's push/PR flow — any unexpected error exits 0.
    # SystemExit (raised by the intentional sys.exit(2) reminder path) is a
    # BaseException, not Exception, so it still propagates and exit 2 is honored.
    try:
        main()
    except Exception:
        sys.exit(0)
