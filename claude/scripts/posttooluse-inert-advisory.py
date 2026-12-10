#!/usr/bin/env python3
"""Claude Code Stop hook — reliable-event safety net for inert PostToolUse hooks.

In a rare inert session, *all* PostToolUse settings hooks are silent — no
project-board add after `gh issue create`/`gh pr create`, no Done-move / usage
snapshot after `gh pr merge` — while UserPromptSubmit, PreToolUse, and Stop hooks
from the same settings file still fire. This is an upstream Claude Code Desktop
limitation that no PostToolUse hook-code change can fix because the hooks never
dispatch (ADR-053, dev-env #381; anthropics/claude-code#42336, #53494).

Launch path doesn't decide this, and a firing here doesn't prove it: hooks can run
and print nothing, and a failed tool call runs none (ADR-053's 2026-11-07 amendment;
detection follow-up dev-env#1331). So the message states what was observed and how
to check, and names no cause.

This Stop hook converts that *silent* gap into a *visible* one. It scans the
just-ended session's transcript and, when a board-relevant `gh` command ran but
**no** PostToolUse hook fired all session, emits a one-line advisory pointing to
the documented manual fallback. Because a Stop hook's exit-0 stdout is invisible
to Claude (transcript-only), the advisory is delivered on **exit-2 stderr** — the
only Stop channel that reaches the model (ADR-091/103) — blocking the stop once so
the reminder is actually seen. It fires at most once (a `stop_hook_active` loop
guard plus a per-session sentinel), then exits 0.

Detection (no `gh` calls, no `project` scope — purely the transcript the Stop
payload points at):

  fire  ==  a dev-env (project #3) board action is present whose call either
            is marked `is_error` (whatever the rest of the session shows), or,
            when zero transcript `attachment` records carry
            `attachment.hookEvent == "PostToolUse"`, started after the session's
            `bash_state_<session-id>.json` was last written (or there is no file).

The harness writes an `attachment` record whenever a hook produces output; a
PostToolUse hook that ran emits either a `hook_success` (exit 0) or a
`hook_blocking_error` (exit 2, e.g. post-tool-use.py) attachment, and both carry
`hookEvent == "PostToolUse"`. But a hook that prints nothing leaves no attachment,
so zero attachments alone also matched sessions whose hooks ran silently. The
silent `post-tool-use-cwd-track.py` hook writes the `bash_state` file after every
successful shell call, so a write at or after the call's start shows dispatch.
A failed call runs no PostToolUse hook at all, so an `is_error` create that still
printed its URL is a real skipped board add (dev-env#1331).

False-positive guards:
  * Only **high-confidence dev-env actions** trigger: a `gh issue/pr create`
    whose output carries a `github.com/brownm09/dev-env/(issues|pull)/N` URL (a
    guaranteed post-tool-use.py exit-2 in a healthy session), or a `gh pr merge`
    for a dev-env PR with no hard-merge-failure in its output.
  * Because **any** PostToolUse attachment all session ⇒ stay silent for calls
    that did not error (dev-env#1349), the legitimate different-repo / no-config
    silent-skip paths (ADR-049) can never trip it: in a healthy session at least
    one PostToolUse hook leaves a record. Only an `is_error` call is judged
    despite an attachment, because PostToolUse never runs for one.
  * gh's "Squashed and merged" success marker is *not* preserved in the
    transcript (it goes to stderr), so merge detection keys off the command +
    dev-env PR scope + absence of a hard-merge-failure, treating the issue-#275
    worktree cleanup-failure tail as a successful merge.

Fires at most once per session; once it has advised, a scratch sentinel
short-circuits the transcript re-scan on later Stops. A session with nothing to
advise is re-scanned at every Stop, attachment or not (dev-env#1349); a cheap
byte scan for a create or merge command skips the full parse when the transcript
has none. The advisory blocks once (exit 2 + stderr); the
`stop_hook_active` loop guard prevents a re-block on the immediate continuation, and
`mark_resolved` runs *after* the stderr emission so a failed delivery leaves the
session unresolved to retry on the next Stop (dev-env#629). Every other path exits 0.

Stdin JSON shape (Stop):
  {"session_id": "uuid", "transcript_path": "/abs/path/to/session.jsonl",
   "stop_hook_active": false, ...}

See ADR-053 (the inert-PostToolUse limitation), ADR-055 (this safety net), and
ADR-091/103 (the exit-2 Stop delivery contract).
"""
from __future__ import annotations

import _winsubp  # noqa: F401  -- suppress console windows on Windows
import _bash_state
import _hookout
import _hookutil
import re
import sys

# Shared transcript-record readers (ADR-090). The module pairs calls through
# `iter_bash_call_details` (dev-env#1331). `iter_bash_calls` and `_result_text`
# are imported only so they stay reachable as module attributes for the test
# suite — the same module-attribute-indirection the tests rely on (ADR-073).
from _hookutil import iter_bash_calls, iter_bash_call_details, load_records, _result_text  # noqa: F401
from datetime import datetime
from pathlib import Path

# mask_prose_flag_values (dev-env#634, ADR-050 Amendment 17) masks
# --subject/--body decoys before the dev-env PR-URL check -- see
# _devenv_merge_pr. The --repo/-R flag, bare positional number, gh pr merge
# args-region bounding, and PR-URL extraction (all quote-aware) now come from
# the shared _repo_target module (ADR-111), one implementation across the five
# sibling hooks that each used to carry a near-copy.
from _hookio import (
    is_pr_merge_command,
    is_rest_merge_command,
    load_hook_input,
    mask_prose_flag_values,
    output_has_rest_merge_marker,
)
from _repo_target import (
    iter_pr_urls,
    merge_args,
    positional_number,
    pr_number_from_rest_merge_path,
    repo_from_flag,
    repo_from_rest_merge_path,
)

SENTINEL_PREFIX = "posttooluse-inert-resolved-"

# --- dev-env (project #3) scoping ----------------------------------------------
# A board action only counts when it is unambiguously dev-env's, so the advisory
# can never fire for a create/merge in some other (or unconfigured) repo whose
# PostToolUse silence is legitimate.
_ISSUE_CREATE_RE = re.compile(r"\bgh\s+issue\s+create\b")
_PR_CREATE_RE = re.compile(r"\bgh\s+pr\s+create\b")
_DEVENV_CREATE_URL_RE = re.compile(
    r"https://github\.com/brownm09/dev-env/(issues|pull)/(\d+)"
)
DEVENV_REPO = "brownm09/dev-env"
# The `gh pr merge` args-region bounding, the `--repo`/`-R` flag, the bare
# positional PR-number, and the PR-URL extraction (all with their quote-aware
# masking) now come from the shared `_repo_target` module (ADR-111) — one
# implementation across the five sibling hooks. Only the dev-env-specific
# scoping glue (`_devenv_*` helpers below, `_AUTO_FLAG_RE`) stays local.
# A queued `--auto` only *enables* auto-merge -- it is not a completed merge, and
# even a healthy session would not Done-move it yet (cf. post-pr-merge-project.py).
_AUTO_FLAG_RE = re.compile(r"(?<!\S)--auto(?:=\S+)?(?=\s|$)")
# A genuine merge *failure* (not the harmless issue-#275 worktree cleanup tail,
# which means the PR merged but the local branch could not be deleted).
_HARD_MERGE_FAIL_RE = re.compile(
    r"not mergeable|merge conflict|failed to merge|GraphQL:.*mergeable"
    # A rate-limited merge never reached GitHub's merge endpoint (dev-env#1331).
    r"|API rate limit (?:already )?exceeded",
    re.IGNORECASE,
)
# cwd inside the dev-env repo (canonical `.../Git/dev-env`, a Claude-managed
# worktree under it, or a sibling worktree `dev-env-<suffix>`).
_DEVENV_CWD_RE = re.compile(r"[/\\]dev-env(?:-[\w.-]+)?(?=[/\\]|$)", re.IGNORECASE)


# --- pure helpers (offline-testable) -------------------------------------------

def posttooluse_attachment_present(records: list[dict]) -> bool:
    """True iff any transcript `attachment` record is from a PostToolUse hook.

    Matches both exit-0 (`hook_success`) and exit-2 (`hook_blocking_error`)
    attachments via `attachment.hookEvent == "PostToolUse"`. Presence of any such
    record proves PostToolUse dispatch worked this session, so the gap (if any) is
    legitimate, not the inert limitation — the advisory must stay silent.
    """
    for rec in records:
        if rec.get("type") != "attachment":
            continue
        att = rec.get("attachment")
        if isinstance(att, dict) and att.get("hookEvent") == "PostToolUse":
            return True
    return False


def _is_devenv_cwd(cwd: str) -> bool:
    return bool(_DEVENV_CWD_RE.search(cwd or ""))


def _devenv_pr_url_number(masked_args: str) -> str | None:
    """The number (as a string) of the first `brownm09/dev-env` `/pull/N` URL in
    *masked_args*, or ``None``.

    Mirrors the pre-ADR-111 `_DEVENV_PR_URL_RE.search(...).group(1)`: the first
    URL whose owner/repo is dev-env *specifically* — a non-dev-env URL elsewhere
    in the args does not self-identify the merge as dev-env's. The caller masks
    `--subject`/`--body` decoy values via `mask_prose_flag_values` first
    (dev-env#634), so a URL-shaped decoy in a prose flag can't self-identify,
    while a bare (not-in-a-prose-flag) dev-env PR URL is untouched and still
    counts, exactly as before.
    """
    for repo, num in iter_pr_urls(masked_args):
        if repo == DEVENV_REPO:
            return str(num)
    return None


def _devenv_merge_pr(command: str, cwd: str) -> str | None:
    """Return the dev-env PR number a `gh pr merge` invocation targets, else None.

    Scoped to the merge invocation's own argument span (`_repo_target.merge_args`)
    so a `/pull/N` URL in an unrelated flag value or a chained sibling command
    can't hijack it. Returns None for a queued `--auto` (not a completed merge)
    or an explicit non-dev-env `--repo`. Repo identity: an explicit `--repo`/`-R`
    flag wins, else a dev-env `/pull/N` URL self-identifies, else a bare
    positional number is dev-env only from a dev-env cwd. PR number: positional
    token preferred, then the dev-env URL's own number.

    All quote-aware masking now lives in `_repo_target` (ADR-111), consolidating
    what were three complementary local fixes: `merge_args` bounds the args
    region against a `mask_quoted_spans` copy (dev-env#660, Amendment 20), so a
    `--subject "R&D tracking"` value can't truncate it early; `repo_from_flag`
    and `positional_number` each mask their input with `mask_quoted_spans`
    (dev-env#626/#650, Amendments 15/19), so a "-R other/repo" substring or a
    bare decoy number ("resolves 42 items") in a quoted value can't false-match;
    and the dev-env PR-URL check (`_devenv_pr_url_number`) runs against a
    `mask_prose_flag_values` copy (dev-env#634, Amendment 17), so a prose-flag
    URL decoy can't self-identify while a bare dev-env URL still does.

    Also recognizes the two-step REST merge fallback (`gh api -X PUT
    repos/<owner>/<repo>/pulls/<N>/merge`, dev-env#986, dev-env#991), used
    when `gh pr merge` itself is unavailable (e.g. a GitHub GraphQL
    rate-limit outage). `merge_args` returns None for that shape (no `gh pr
    merge` text is present), so this branch is checked FIRST and is
    independently gated on `is_rest_merge_command` — mirroring
    `post-pr-merge-project.py`'s `resolve_command_repo`/
    `resolve_command_pr_number` (ADR-050 Amendment 23) — so REST-path-shaped
    text elsewhere in an unrelated command (e.g. inside a decoy `--subject`
    value on an ordinary `gh pr merge`, which `merge_args` would still have
    matched and returned non-None for) can never reach this branch and
    hijack resolution. Repo identity: the REST path's own `repos/<owner>/<repo>/`
    segment self-identifies when it resolved to a real slug (not gh's
    unresolved `{owner}`/`{repo}` templating placeholder, which
    `repo_from_rest_merge_path` correctly returns `None` for — see that
    function's own docstring); otherwise falls back to `_is_devenv_cwd`, the
    same fallback the bare-positional-number `gh pr merge` case already
    uses. PR number: the REST path's own `.../pulls/<N>/merge` segment (no
    templating ambiguity there — always a literal digit).
    """
    args = merge_args(command)
    if args is None:
        if not is_rest_merge_command(command):
            return None
        rest_repo = repo_from_rest_merge_path(command)
        is_devenv = (rest_repo == DEVENV_REPO) if rest_repo is not None else _is_devenv_cwd(cwd)
        if not is_devenv:
            return None
        num = pr_number_from_rest_merge_path(command)
        return str(num) if num is not None else None
    if _AUTO_FLAG_RE.search(args):
        return None

    flag_repo = repo_from_flag(args)
    devenv_url_num = _devenv_pr_url_number(mask_prose_flag_values(args))
    if flag_repo is not None:
        is_devenv = flag_repo == DEVENV_REPO
    elif devenv_url_num is not None:
        is_devenv = True  # a dev-env /pull/N URL names the repo itself
    else:
        is_devenv = _is_devenv_cwd(cwd)
    if not is_devenv:
        return None

    num = positional_number(args)
    if num is not None:
        return str(num)
    return devenv_url_num


def detect_board_actions(calls: list[tuple[str, str, str]]) -> list[dict]:
    """Detect high-confidence dev-env board actions among paired Bash calls.

    A *create* counts when the command is `gh issue/pr create` and its output
    carries a dev-env issue/PR URL (a successful create → board add expected).
    A *merge* counts when the command is a completed `gh pr merge` naming a dev-env
    PR (see `_devenv_merge_pr`: not a queued `--auto`, not another `--repo`) and the
    output shows no hard merge failure (Done-move + usage snapshot expected). The
    two-step REST merge fallback (`gh api -X PUT .../pulls/<N>/merge`, dev-env#986,
    dev-env#991) counts too, gated on `output_has_rest_merge_marker` instead of the
    absence-of-hard-failure-text check the `gh pr merge` branch uses — REST's own
    `"merged":true` response field is a stronger positive-confirmation signal than
    hoping a REST-specific failure happens to match `_HARD_MERGE_FAIL_RE`'s
    `gh pr merge`-oriented phrasing ("not mergeable", "merge conflict"), and (unlike
    gh's own "Squashed and merged" success line, which lives on stderr and does not
    reliably survive to this transcript-derived `output` — see this module's own
    top-of-file comment) `gh api`'s JSON response body is ordinary stdout.
    """
    actions: list[dict] = []
    for command, output, cwd in calls:
        output = output or ""
        if _ISSUE_CREATE_RE.search(command) or _PR_CREATE_RE.search(command):
            m = _DEVENV_CREATE_URL_RE.search(output)
            if m:
                kind = "issue" if m.group(1) == "issues" else "PR"
                actions.append({"action": "create", "label": f"{kind} {m.group(0)}"})
        if is_pr_merge_command(command):
            pr = _devenv_merge_pr(command, cwd)
            if pr and not _HARD_MERGE_FAIL_RE.search(output):
                actions.append({"action": "merge", "label": f"PR #{pr}"})
        elif is_rest_merge_command(command) and output_has_rest_merge_marker(output):
            pr = _devenv_merge_pr(command, cwd)
            if pr:
                actions.append({"action": "merge", "label": f"PR #{pr}"})
    return actions


def _dispatched_since(started: str, bash_state_mtime: float | None) -> bool:
    """True when `post-tool-use-cwd-track.py` wrote the session's `bash_state` file
    at or after *started*, so PostToolUse dispatched after this call began (ADR-053's
    2026-11-07 amendment). No file, or a timestamp that won't parse, is False, which
    leaves the advisory as it was before the check existed."""
    if bash_state_mtime is None or not started:
        return False
    try:
        began = datetime.fromisoformat(started.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return False
    return bash_state_mtime >= began


def should_emit(records: list[dict], bash_state_mtime: float | None = None) -> list[dict] | None:
    """Return the dev-env board actions whose PostToolUse automation may be
    missing, else None.

    A PostToolUse attachment proves dispatch for the calls that succeeded, but not
    for a call marked ``is_error``: PostToolUse never runs for one (dev-env#1349), so
    with an attachment present only errored calls are considered. Otherwise a
    detected action is kept when (dev-env#1331):
      * its call is marked ``is_error``: PostToolUse never runs for a failed call,
        so a create that printed its URL inside a chain that exited non-zero
        really skipped its board add, whatever the rest of the session shows; or
      * the session's `bash_state` file (*bash_state_mtime*) is missing or older
        than the call's start, so nothing shows PostToolUse dispatching after it.
    A successful call followed by a `bash_state` write means the hooks ran and
    stayed silent, which is what most past firings were.
    """
    attached = posttooluse_attachment_present(records)
    actions: list[dict] = []
    for command, output, cwd, is_error, started in iter_bash_call_details(records):
        if attached and not is_error:
            continue
        found = detect_board_actions([(command, output, cwd)])
        if not found:
            continue
        if is_error:
            actions.extend(
                {**a, "label": f"{a['label']} (its call exited non-zero, so no PostToolUse hook ran for it)"}
                for a in found
            )
        elif not _dispatched_since(started, bash_state_mtime):
            actions.extend(found)
    return actions or None


def format_advisory(actions: list[dict]) -> str:
    # ASCII by construction: this text is emitted on exit-2 stderr, which Claude
    # Code pipes as cp1252 on Windows — a char outside it would raise at write time
    # and the whole advisory would vanish. main() routes it through
    # _hookout.ascii_sanitize as a wire-safety backstop, but keeping the source
    # ASCII (`->`, `-`, no emoji) keeps the sanitizer a no-op here.
    labels = "\n".join(f"    - {a['action']}: {a['label']}" for a in actions)
    return (
        "[posttooluse-inert] No PostToolUse hook output was recorded after the call(s) "
        "below, so GitHub Project #3 automation may have been skipped (ADR-053).\n"
        "  Board-relevant gh command(s) ran with no PostToolUse output:\n"
        f"{labels}\n"
        "  Possibly missing: board add (create) / Done-move + usage snapshot (merge).\n"
        "  This doesn't prove hooks didn't run. A tool call that exited non-zero runs "
        "none; for any other call listed, ~/.claude/scratch/bash_state_<session-id>.json "
        "was missing or older than the call, so nothing shows a hook running after it.\n"
        "  If an item is really missing, apply the manual fallback: dev-env CLAUDE.md -> "
        "'GitHub Project' section -> Fallback (gh project item-add / item-edit). "
        "Advisory only; nothing was blocked."
    )


# --- I/O (thin, untested per the pure-helper convention) -----------------------

# Drops the `gh` prefix and tolerates `gh.exe`, flags before the verb, any case, and
# JSON-escaped whitespace, so it is a superset of what detection recognizes.
_BOARD_COMMAND_MARKER = re.compile(
    rb"(?i)(?:pr|issue)(?:\s|\\[tnr])+create\b|pr(?:\s|\\[tnr])+merge\b|/merge\b"
)


def _has_board_command_marker(tpath) -> bool:
    """True when the raw transcript mentions a create or merge command.

    A superset of what `detect_board_actions` recognizes, so it never hides a
    real action. Fails open: an unreadable file returns True.
    """
    try:
        return _BOARD_COMMAND_MARKER.search(Path(tpath).read_bytes()) is not None
    except Exception:
        return True


def mark_resolved(session_id: str) -> None:
    """Record that this session needs no further checking on later Stops."""
    if not session_id:
        return
    try:
        _hookutil.SCRATCH.mkdir(exist_ok=True)
        _hookutil.sentinel_path(SENTINEL_PREFIX, session_id).write_text("")
    except Exception:
        pass


def main() -> None:
    # Defensive: degrade an unencodable char to a replacement instead of letting the
    # exit-2 stderr write raise. The advisory is ASCII by construction and is also
    # routed through _hookout.ascii_sanitize below; this protects future edits.
    _hookutil.record_heartbeat("posttooluse-inert-advisory")
    try:
        sys.stderr.reconfigure(errors="replace")
    except Exception:
        pass

    _hookutil.cleanup_stale_sentinels(SENTINEL_PREFIX)

    data = load_hook_input()
    if data is None:
        sys.exit(0)

    session_id = data.get("session_id") or ""
    stop_hook_active = bool(data.get("stop_hook_active"))

    # Resolved once per session — skip the transcript re-scan on later Stops. (Stop
    # fires at every turn-end, many times per session.)
    if session_id and _hookutil.sentinel_path(SENTINEL_PREFIX, session_id).exists():
        sys.exit(0)

    tpath = _hookutil.resolve_transcript(data.get("transcript_path") or "", session_id)
    if tpath is None:
        sys.exit(0)

    # Cheap pre-filter: the full JSON parse is paid at every Stop, so skip it when
    # the raw bytes carry no create or merge command at all (dev-env#1349 review).
    if not _has_board_command_marker(tpath):
        sys.exit(0)

    try:
        records = load_records(tpath)
    except Exception:
        sys.exit(0)

    try:
        bash_state_mtime = _bash_state.state_path(session_id).stat().st_mtime if session_id else None
    except OSError:
        bash_state_mtime = None

    actions = should_emit(records, bash_state_mtime)
    if actions:
        # The inert signature was detected. A Stop hook's exit-0 stdout is invisible
        # to Claude, so BLOCK (exit 2 + stderr) — the one Stop channel that reaches
        # the model (ADR-091/103). This mirrors ADR-100's stop-journal-stub-checkpoint
        # and journal-stop-check Check 1: a manual stderr write ascii_sanitize-d via
        # _hookout, then a literal `sys.exit(2)`. mark_resolved between the two writes
        # a NoReturn emit_block would forbid, and the literal exit code keeps the gate
        # able to see this stderr write is governed by exit 2 (a variable exit code
        # would read as gov-0 -> a false Check A). Gate the block on
        # `not stop_hook_active` so the continuation after our own block never
        # re-blocks (the loop guard); the per-session sentinel then suppresses later
        # fresh Stops. Require a truthy session_id: mark_resolved and the sentinel
        # short-circuit are both keyed on it (an empty session_id no-ops both), so
        # blocking without one would re-fire the exit-2 block on every genuine Stop
        # all session — un-dedupable, visible, disruptive spam. A payload we can't
        # dedupe we don't block (fall through to exit 0); Stop payloads reliably
        # carry session_id, so this only forgoes the advisory in an anomalous session.
        if session_id and not stop_hook_active:
            # Emit FIRST, mark_resolved AFTER — so a failed stderr write (caught by
            # the outer guard -> exit 0) leaves the session unresolved to retry on
            # the next Stop, rather than silencing an undelivered warning (dev-env#629).
            sys.stderr.write(_hookout.ascii_sanitize(format_advisory(actions)) + "\n")
            mark_resolved(session_id)
            sys.exit(2)
        # Reached only on a continuation Stop — but stop_hook_active is a GLOBAL
        # signal, true whenever ANY Stop hook blocked on the prior turn, not just
        # this one. Two ways to arrive here with no sentinel yet: (a) a sibling Stop
        # hook (tile gate / journal-stop-check Check 1 / stub-checkpoint) blocked
        # first and this session's inert board action only became detectable during
        # that forced continuation, so THIS hook never blocked and never wrote the
        # sentinel; or (b) our own prior block's sentinel write failed. Either way do
        # NOT re-block (the loop guard). In case (a) the advisory still fires on the
        # next fresh (stop_hook_active=false) Stop; only a session that ends
        # immediately after such a continuation loses it — a narrow window, and still
        # strictly better than the pre-migration always-invisible exit-0 print.
    # No resolve-on-attachment here: a PostToolUse attachment no longer proves the
    # session clean, because a failed create/merge later in it still skipped its hooks
    # (dev-env#1349). A session with no firing stays unresolved and is re-scanned.
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(0)
