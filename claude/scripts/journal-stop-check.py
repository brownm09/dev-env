#!/usr/bin/env python3
"""
Stop hook: after a stub push, block the stop so Claude archives the session;
and (non-blocking) remind the user of stale journal work at session end.

Check 0 — leftover journal edit (CLAUDE-facing, BLOCKING via exit 2 + stderr,
  dev-env#1699): when this session's own transcript shows it wrote a dated stub or
  manifest with Write/Edit (itself or through a subagent) that is still uncommitted in
  the canonical, with no later change by anyone else, block and say to commit it. It
  blocks once per content: a file unchanged since the last Stop doesn't block again. On
  every Stop, continuation included, record this session as that file's writer with its
  content hash (_journal_leftover.claim_own_edits), so commit_idle_edits can commit the
  file once the session is idle. Its message joins Check 1's in one exit 2.

Check 1 — stub-push sentinel (CLAUDE-facing, BLOCKING via exit 2 + stderr):
  If stub-push-archive-reminder.py wrote a sentinel flag (meaning a stub was
  pushed to engineering-journal THIS session -- the sentinel is scoped to the
  pushing session's own session_id, dev-env#980, ADR-091 Amendment 2), consume
  the flag and emit the archive instruction on STDERR with exit 2. Only a Stop
  event whose own session_id matches the sentinel's ever consumes it -- prior
  to the fix, a single global sentinel let any concurrent session's Stop
  consume it, producing both false-positive archive instructions (a session
  that never pushed) and missed reminders (the actual pushing session's own
  Stop losing the race). The reminder asks CLAUDE to call the
  ccd_session_mgmt__archive_session MCP tool — an action only Claude can
  take — so it must reach Claude's context. A Stop hook's exit-0 stdout does
  NOT (only UserPromptSubmit / UserPromptExpansion / SessionStart get exit-0
  stdout added to context), so the former stdout emission was invisible to
  Claude and the intended session-archiving silently never happened. Exit 2 +
  stderr is the channel that reaches Claude (ADR-091; same failure class
  ADR-088's tile gate fixed). Fires at most once per session (the sentinel is
  consumed on read) and honors the stop_hook_active loop guard.

  Before firing, the reminder is best-effort AUGMENTED (never suppressed,
  never re-fired) with an in-flight-work caveat when the session's own
  transcript still shows pending/in_progress tracked tasks (TaskCreate/
  TaskUpdate) or a backgrounded Agent call with no observed completion
  notification. archive_reminder_message() itself unconditionally states
  that ccd_session_mgmt__archive_session requires the user's explicit
  agreement and must never be called speculatively -- that invariant does
  not depend on the transcript scan, so it survives every detection-miss
  degrade path (dev-env#1002 review finding: gating it on detection meant it
  silently vanished whenever the scan missed, reverting to the exact
  unconditional-archive bug this fix exists to prevent). The transcript scan
  only contributes the count-derived half of the message (dev-env#1002,
  ADR-091 Amendment 3). This never changes whether or how often the reminder
  fires or touches the sentinel's one-shot consume-on-read logic, and
  degrades to the unconditional-invariant base reminder (no count-derived
  sentence) on any failure to resolve or parse the transcript — see
  in_flight_work_note().

Checks 2–3 (user-facing, NON-blocking — exit 0, systemMessage):
1. Stale *_draft.md / *.stub.md files from before today
2. Unmerged remote draft/* branches (read from the local remote-tracking
   refs, so a Stop makes no network call -- dev-env#628)
  These point at work for a LATER, dedicated session (journal composition is
  dedicated-session-only and must never be triggered proactively; stale-PR
  merges are separate work), so they must not block the stop. A Stop hook's
  exit-0 stdout is invisible (transcript-only), so these ride the _hookout
  systemMessage channel — the one exit-0 channel a Stop hook delivers to the
  user (ADR-103) — NOT plain stdout, which never surfaced them at all.

Never deletes a stale file. An untracked stub has never been committed and may
be a session's only copy of its work, so it is reported like any other stale
artifact (dev-env#1221).
"""

import _winsubp  # noqa: F401  -- suppress console windows on Windows
import _hookout
import _hookutil
import functools
import glob
import json
import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

# Bare-name import for these specific _hookutil record readers -- matches the
# established convention in sibling Stop hooks (stop-tile-enumeration-gate.py,
# stop-journal-stub-checkpoint.py), which import _user_message_texts and
# iter_tool_uses the same way while leaving sentinel_path /
# cleanup_stale_sentinels / record_heartbeat / resolve_transcript / _parse_records
# module-qualified (dev-env#1002, dev-env#1169). _content_items and _result_text
# serve pending_task_count()'s TaskCreate tool_result parsing.
from _hookutil import _content_items, _result_text, _user_message_texts, iter_tool_uses

import _journal_leftover  # dev-env#1699: leftover journal edits
import _journal_canon  # dev-env#1409: one journal-path resolver
JOURNAL_REPO = _journal_canon.home_journal_repo()
# Must match stub-push-archive-reminder.py's SENTINEL_PREFIX -- per-session
# sentinel (dev-env#980, ADR-091 Amendment 2), duplicated as a literal in
# both files rather than shared via import.
SENTINEL_PREFIX = "stub-pushed-"
# session_id is trusted harness-generated input (a UUID -- see token-tracker.py's
# comment on the same field) on every other _hookutil.sentinel_path caller, but
# this hook's operation is a DELETE (not the exists()/write_text("") every other
# caller performs), so an unsanitized session_id here would let a crafted value
# escape ~/.claude/scratch via embedded path separators (dev-env#980 review
# finding). Treat anything outside this class the same as a missing session_id.
_SAFE_SESSION_ID = re.compile(r"^[A-Za-z0-9_-]+$")
TODAY = date.today().strftime("%Y-%m-%d")


def archive_reminder_message() -> str:
    """The Claude-facing archive instruction, emitted on stderr with exit 2 so it
    reaches Claude's context (a Stop hook's exit-0 stdout does not — ADR-091).

    Includes the explicit-agreement/never-speculative invariant unconditionally
    (ADR-091 Amendment 3) -- that invariant doesn't depend on the transcript scan
    in_flight_work_note() runs, so stating it here means it survives every
    detection-miss degrade path instead of only appearing when the best-effort
    scan happens to find something (dev-env#1002 review finding: coupling it to
    the detector meant a detection miss reverted the message verbatim to the
    exact unconditional-archive bug this fix exists to prevent).

    ASCII-only: Claude Code pipes hook output as cp1252 on Windows, so a char
    outside it (an arrow, an em-dash) would raise UnicodeEncodeError and the whole
    reminder would vanish — mirrors stop-tile-enumeration-gate.py's constraint.
    """
    return (
        "Stub committed and pushed to engineering-journal. "
        "A pushed stub alone does not make this session archivable. Check the "
        "session archive criteria (claude/CLAUDE.md, Session Summaries & Tile "
        "Tracking; docs/REFERENCE.md#detail-session-archive): (1) every PR it "
        "opened is merged, (2) deployed where the project has a deploy "
        "pipeline, (3) every follow-up has a GitHub issue, (4) every follow-up "
        "card was started or handed off, (5) journaled: this session updated its "
        "journal stub after its last PR merged (no other test counts), (6) every child session "
        "meets the same criteria. If any fails, name the unmet criteria to the "
        "user and stop. If all hold, ask the user; only on their yes call "
        "ccd_session_mgmt__archive_session (use list_sessions to look up the "
        "current session_id if needed). ccd_session_mgmt__archive_session "
        "requires the user's explicit agreement and must never be called "
        "speculatively while approved work is unfinished."
    )


def consume_stub_pushed_sentinel(
    session_id: str = "", sentinel: Path | None = None, scratch: Path | None = None
) -> str | None:
    """Return the archive reminder if THIS session's stub-push sentinel exists, else None.

    Deletes the sentinel before returning so the reminder fires only once — this
    consume-on-read is the primary one-shot guard for the exit-2 archive block.
    Any I/O failure is swallowed — the sentinel check is best-effort.

    *sentinel*, when given (the tests' fixture-injection path), is used as-is.
    Otherwise the path is derived from *session_id* via
    `_hookutil.sentinel_path(SENTINEL_PREFIX, session_id, scratch=scratch)` --
    production always takes this branch with *scratch* left at its default
    (~/.claude/scratch); tests pass *scratch* directly instead of
    monkeypatching `_hookutil.SCRATCH`. A *session_id* that is falsy OR does
    not match `_SAFE_SESSION_ID` (see the module-level comment) returns None
    immediately without touching the filesystem, with no explicit *sentinel*
    override: computing a path from an empty or unsanitized id would degrade
    to a shared/attacker-influenced path, resurrecting the dev-env#980
    cross-session bug in miniature (ADR-091 Amendment 2).
    """
    try:
        if sentinel is not None:
            path = sentinel
        elif session_id and _SAFE_SESSION_ID.match(session_id):
            path = _hookutil.sentinel_path(SENTINEL_PREFIX, session_id, scratch=scratch)
        else:
            return None
        if path.exists():
            path.unlink()
            return archive_reminder_message()
    except Exception:
        pass
    return None


# A TaskCreate tool_use.input carries only subject/description/activeForm --
# never the assigned task id. The id is announced only in the paired
# tool_result's text, e.g. "Task #3 created successfully: <subject>"
# (confirmed live against real transcripts -- dev-env#1002 review finding).
_TASK_CREATE_RESULT_RE = re.compile(r"^Task #(\d+) created successfully")


def pending_task_count(records: list) -> int:
    """Return the count of pending/in_progress tasks tracked via TaskCreate/
    TaskUpdate tool_use calls in *records*, or 0 when none exist.

    This harness's task-list tool is TaskCreate/TaskUpdate -- NOT TodoWrite,
    which does not exist here at all (confirmed live: 0 TodoWrite calls
    across every transcript on this machine, versus thousands of
    TaskCreate/TaskUpdate calls; dev-env#1002 review finding corrected an
    earlier version of this function that scanned for TodoWrite and was
    therefore permanently dead code in production). Unlike TodoWrite's
    single-artifact "the last call replaces the whole list" model,
    TaskCreate ADDS one task and TaskUpdate mutates exactly one existing
    task's status by id -- so current state must be folded across the whole
    call sequence, not read off the last call alone.

    Pass 1 collects TaskCreate tool_use ids and TaskUpdate (taskId, status)
    pairs, both skipping isSidechain records so a subagent's own task
    activity is never attributed to the main session's in-flight work (40%
    of sampled Agent calls were isSidechain in the same review finding --
    the same scoping gap applies to TaskCreate/TaskUpdate). Pass 2 resolves
    each TaskCreate call's assigned task id via its paired tool_result (the
    id is not present in the tool_use itself -- see _TASK_CREATE_RESULT_RE).
    A newly created task defaults to "pending" until a TaskUpdate changes
    it; only "pending"/"in_progress" count -- "completed" and "deleted" (this
    harness's full observed status vocabulary) do not.

    Never raises: isinstance guards throughout, matching _content_items'
    own defensive contract -- safe on malformed/hand-built record lists.
    """
    create_tool_use_ids: list[str] = []
    updates: list[tuple[str, str]] = []
    for _i, rec, item in iter_tool_uses(records):
        if rec.get("isSidechain"):
            continue
        name = item.get("name")
        if name == "TaskCreate":
            tid = item.get("id")
            if isinstance(tid, str) and tid:
                create_tool_use_ids.append(tid)
        elif name == "TaskUpdate":
            inp = item.get("input")
            if not isinstance(inp, dict):
                continue
            task_id = inp.get("taskId")
            status = inp.get("status")
            if task_id is not None and isinstance(status, str):
                updates.append((str(task_id), status))
    if not create_tool_use_ids:
        return 0

    create_id_set = set(create_tool_use_ids)
    assigned_task_ids: set[str] = set()
    for rec in records:
        if not isinstance(rec, dict) or rec.get("type") != "user":
            continue
        for item in _content_items(rec):
            if not (
                isinstance(item, dict)
                and item.get("type") == "tool_result"
                and item.get("tool_use_id") in create_id_set
            ):
                continue
            match = _TASK_CREATE_RESULT_RE.match(_result_text(item, rec) or "")
            if match:
                assigned_task_ids.add(match.group(1))
    if not assigned_task_ids:
        return 0

    status_by_id = {tid: "pending" for tid in assigned_task_ids}
    for task_id, status in updates:
        if task_id in status_by_id:
            status_by_id[task_id] = status

    return sum(1 for s in status_by_id.values() if s in ("pending", "in_progress"))


def _notification_texts(rec: dict) -> list[str]:
    """Candidate text(s) from *rec* that might carry a <task-notification>
    completion marker, covering every record type observed to carry one --
    not only ``type=="user"``. Confirmed live: of every distinct tool-use-id
    with a completion notification somewhere in a 600-transcript sample,
    HALF never appear in a ``type=="user"`` record at all -- they exist only
    in a ``queue-operation`` record's ``content`` (a bare string) or an
    ``attachment`` record's ``attachment.prompt`` (also a bare string)
    (dev-env#1002 review finding -- the earlier ``type=="user"``-only scan
    missed roughly half of real completions).

    Never raises: isinstance guards throughout.
    """
    if not isinstance(rec, dict):
        return []
    t = rec.get("type")
    if t == "user":
        return _user_message_texts(rec)
    if t == "queue-operation":
        c = rec.get("content")
        return [c] if isinstance(c, str) else []
    if t == "attachment":
        att = rec.get("attachment")
        if isinstance(att, dict):
            p = att.get("prompt")
            if isinstance(p, str):
                return [p]
    return []


def open_background_agent_count(records: list) -> int:
    """Return the count of backgrounded Agent tool_use calls in *records*
    whose completion has not been observed anywhere in the transcript.

    Pass 1 collects the tool_use ``id`` of every non-sidechain assistant-
    record Agent call whose ``input.run_in_background`` is NOT explicitly
    ``False``. Per pre-tool-use-nested-agent-background-guard.py's own
    docstring, the Agent tool DEFAULTS to run_in_background: true, and an
    omitted flag on a TOP-LEVEL (main-session) spawn is "normal, harmless,
    and the documented default pattern" -- exactly this hook's scope, since
    a Stop hook only ever observes the main session. An earlier version of
    this function required the flag to be strictly ``True``, which missed
    roughly a third of real backgrounded calls (confirmed live: of 60
    sampled omitted-flag Agent calls, 34 later produced a completion
    notification, matching the explicit-``true`` population's behavior and
    never the explicit-``false`` population's; dev-env#1002 review finding).
    isSidechain records are skipped entirely in Pass 1 so a subagent's own
    child spawn is never attributed to the main session's in-flight work
    (40% of sampled Agent calls were isSidechain -- same review finding).

    Pass 2 checks, for each such id, whether the literal substring
    ``f"<tool-use-id>{tid}</tool-use-id>"`` occurs anywhere in the
    transcript via ``_notification_texts()``, which scans every record type
    confirmed to carry the marker, not only ``type=="user"`` (see its own
    docstring). A backgrounded call's own immediate tool_result only
    confirms the async LAUNCH ("Async agent launched successfully...") --
    never its completion -- so ``iter_bash_calls``'s tool_use/tool_result
    id-pairing pattern does not apply here.

    Deliberately a per-text-item containment check, never a joined/flattened
    haystack: checking each text independently means two unrelated messages
    can never coincidentally concatenate into a false substring match at
    their boundary.

    Never raises: isinstance guards throughout.
    """
    backgrounded_ids: set[str] = set()
    for _i, rec, item in iter_tool_uses(records):
        if rec.get("isSidechain") or item.get("name") != "Agent":
            continue
        inp = item.get("input")
        rib = inp.get("run_in_background") if isinstance(inp, dict) else None
        if rib is False:
            continue  # explicit opt-out -- genuinely foreground, blocks the turn
        tid = item.get("id")
        if isinstance(tid, str) and tid:
            backgrounded_ids.add(tid)
    if not backgrounded_ids:
        return 0

    all_texts: list[str] = []
    for rec in records:
        all_texts.extend(_notification_texts(rec))

    open_count = 0
    for tid in backgrounded_ids:
        needle = f"<tool-use-id>{tid}</tool-use-id>"
        if not any(needle in text for text in all_texts):
            open_count += 1
    return open_count


def format_in_flight_note(pending_tasks: int, open_agents: int) -> str:
    """Return an ASCII caveat naming *pending_tasks* pending/in-progress
    tracked tasks and/or *open_agents* still-open backgrounded Agent calls,
    or "" when both are zero.

    Appended to archive_reminder_message()'s text, which already states the
    explicit-agreement/never-speculative invariant unconditionally -- this
    function contributes only the count-derived, detection-dependent half
    (dev-env#1002 review finding: an earlier version put the invariant here
    instead, so it silently vanished on every detection miss).

    ASCII-only, like archive_reminder_message() -- Claude Code pipes hook
    output as cp1252 on Windows, so a non-cp1252 character here would raise
    UnicodeEncodeError and silently drop the WHOLE combined stderr message.
    """
    if not pending_tasks and not open_agents:
        return ""
    parts = []
    if pending_tasks:
        parts.append(f"{pending_tasks} pending/in-progress task item(s)")
    if open_agents:
        parts.append(f"{open_agents} still-running background agent(s)")
    joined = " and ".join(parts)
    return f"Caution: {joined} may still be in flight."


def in_flight_work_note(
    transcript_path_str: str, session_id: str, *, projects: Path | None = None
) -> str:
    """Best-effort in-flight-work caveat for the archive reminder (dev-env#1002).

    Resolves a transcript path via `_hookutil.resolve_transcript` --
    *transcript_path_str* if it names a real file, else
    `_hookutil.find_transcript(session_id, projects=projects)` when
    *session_id* is truthy, else gives up -- loads its records, and
    returns `format_in_flight_note()`'s caveat, or "" on ANY failure.

    *projects* overrides _hookutil.find_transcript's default search root --
    injectable for offline tests, mirroring find_transcript's own *projects*
    param and this file's *scratch*-param convention.

    Reads the transcript text once and runs a cheap guaranteed-superset
    substring pre-filter before the full parse, matching the pattern every
    sibling Stop hook already uses (stop-tile-enumeration-gate.py,
    stop-journal-stub-checkpoint.py, stop-experiment-verdict-gate.py) instead
    of `_hookutil.load_records`'s unconditional full parse: if neither
    "TaskCreate", "TaskUpdate", nor "Agent" appears anywhere in the raw text,
    both pending_task_count() and open_background_agent_count() are provably
    0 (JSON escaping never splits an ASCII key/tool name), so the full
    per-line json.loads pass is skipped entirely (dev-env#1002 review
    finding). Deliberately checks the tool NAME "Agent", not the
    "run_in_background" flag text -- an omitted flag (now a valid backgrounded
    signal, see open_background_agent_count()'s docstring) never appears as
    literal "run_in_background" text at all, so filtering on that flag name
    would silently re-introduce the exact omitted-flag miss this amendment
    fixes. "Agent" is a broader match (more often triggers a full parse for
    no reason), which is the safe failure direction for a pre-filter.

    Mirrors this file's other best-effort helpers: a missing or malformed
    transcript must never suppress or break the base archive reminder that
    is already firing.
    """
    try:
        path = _hookutil.resolve_transcript(transcript_path_str, session_id, projects=projects)
        if path is None:
            return ""
        text = path.read_text(encoding="utf-8")
        if not any(marker in text for marker in ("TaskCreate", "TaskUpdate", "Agent")):
            return ""
        records = _hookutil._parse_records(text)
        pending = pending_task_count(records)
        open_agents = open_background_agent_count(records)
        return format_in_flight_note(pending, open_agents)
    except Exception:
        return ""


# Memoized: stale_draft_artifacts() and unmerged_draft_branches() both call this
# reader with identical inputs; without the cache the same git ls-tree runs twice
# per Stop (dev-env#1165). Process-lifetime cache, so no staleness within a run.
@functools.lru_cache(maxsize=1)
def composed_project_dates_on_main() -> set[tuple[str, str]]:
    """Return (project, YYYY-MM-DD) pairs that have a composed file on origin/main.

    Finer-grained than composed_dates_on_main(): used to suppress false positives
    when stubs from a composed date are still present on disk because a new-day
    branch was cut from the previous day's draft branch instead of from main.

    Only a file directly in sessions/<project>/ counts. A report, retro or audit in a
    subdirectory can carry a date whose journal is not composed yet (dev-env#1209).

    Note: reads the local remote-tracking ref (origin/main) without fetching —
    results reflect the last fetch. A stale ref could miss composed dates, causing
    branch-lineage artifacts to appear stale. The next fetch will self-correct.
    """
    try:
        result = subprocess.run(
            ["git", "ls-tree", "-r", "--name-only", "origin/main", "sessions/"],
            cwd=JOURNAL_REPO,
            capture_output=True,
            text=True,
            timeout=10,
        )
        pairs: set[tuple[str, str]] = set()
        for line in result.stdout.splitlines():
            if line.count("/") != 2:
                continue
            parts = line.split("/")
            project = parts[1]
            fname = parts[-1]
            if fname.endswith(".stub.md") or not fname.endswith(".md"):
                continue
            if len(fname) >= 10 and fname[4] == "-" and fname[7] == "-":
                pairs.add((project, fname[:10]))
        return pairs
    except Exception:
        return set()


def stale_draft_artifacts() -> list[str]:
    """Return stub/draft paths whose (project, date) lacks a composed file on main.

    Stubs whose project+date already have a composed file on main are branch-lineage
    artifacts (carried forward because the new-day branch was cut from the previous
    day's draft instead of from main) — not genuine unComposed drafts.
    """
    composed = composed_project_dates_on_main()
    artifacts = []
    for pattern in (
        str(JOURNAL_REPO / "sessions" / "**" / "*_draft.md"),
        str(JOURNAL_REPO / "sessions" / "**" / "????-??-??_*.stub.md"),
    ):
        artifacts.extend(glob.glob(pattern, recursive=True))
    stale = []
    for f in artifacts:
        if os.path.basename(f).startswith(TODAY):
            continue
        date_prefix = os.path.basename(f)[:10]
        try:
            parts = Path(f).parts
            sessions_idx = next(i for i, p in enumerate(parts) if p == "sessions")
            project = parts[sessions_idx + 1]
        except (StopIteration, IndexError):
            project = None
        if project and (project, date_prefix) in composed:
            continue  # Already composed on main — branch-lineage artifact, not stale
        stale.append(f)
    stale.sort(key=lambda f: os.path.basename(f), reverse=True)
    return stale


def unmerged_draft_branches() -> list[str]:
    """Return remote draft/* branch names not yet merged into origin/main.

    Reads the local remote-tracking refs (refs/remotes/origin/draft/*), not a
    live `git ls-remote`: this hook fires on every Stop, and a network round-trip
    on every turn is the cost dev-env#628 removes. Same staleness model as
    composed_project_dates_on_main(), which already reads the local origin/main.
    A push from this machine updates the tracking ref immediately, and any
    fetch/pull refreshes the rest. A ref left behind after its remote branch was
    deleted is filtered out once its date is composed on origin/main. The one
    residual: the journal repo sets no fetch.prune, so a branch deleted remotely
    WITHOUT a composed file keeps being reported until `git fetch --prune` runs
    there (ADR-091 Amendment 4).
    """
    try:
        result = subprocess.run(
            ["git", "for-each-ref", "--format=%(refname)", "refs/remotes/origin/draft/"],
            cwd=JOURNAL_REPO,
            capture_output=True,
            text=True,
            timeout=10,
        )
        remote_dates = set()
        for line in result.stdout.splitlines():
            ref = line.strip()
            if ref.startswith("refs/remotes/origin/draft/"):
                remote_dates.add(ref.replace("refs/remotes/origin/draft/", ""))

        if not remote_dates:
            return []

        merged_pairs = composed_project_dates_on_main()
        merged = {d for _, d in merged_pairs}
        unmerged = sorted(
            [d for d in remote_dates if d != TODAY and d not in merged],
            reverse=True,
        )
        return unmerged
    except Exception:
        return []


def parse_stop_hook_active(raw: str) -> bool:
    """True iff the Stop payload's stop_hook_active flag is set. Tolerates empty
    or malformed stdin (returns False) so a parse hiccup never suppresses the
    archive block on a genuine first Stop.
    """
    if not raw:
        return False
    try:
        return bool(json.loads(raw).get("stop_hook_active"))
    except Exception:
        return False


def parse_session_id(raw: str) -> str:
    """Return the Stop payload's session_id, or "" on empty/malformed/non-dict
    stdin or a missing field. Never raises -- mirrors parse_stop_hook_active's
    tolerant-parsing shape as an independent sibling reader of the same raw
    string (dev-env#980, ADR-091 Amendment 2).
    """
    if not raw:
        return ""
    try:
        return str(json.loads(raw).get("session_id") or "")
    except Exception:
        return ""


def parse_transcript_path(raw: str) -> str:
    """Return the Stop payload's transcript_path, or "" on empty/malformed/
    non-dict stdin or a missing field. Never raises -- mirrors
    parse_session_id's tolerant-parsing shape (dev-env#1002).
    """
    if not raw:
        return ""
    try:
        return str(json.loads(raw).get("transcript_path") or "")
    except Exception:
        return ""


def own_leftover_edits(transcript_path_str: str, session_id: str) -> tuple[list[str], bool]:
    """(Dated journal files this session wrote that are still uncommitted in the canonical,
    whether any is new or changed since its last Stop), recording this session as each one's
    writer (dev-env#1699, _journal_leftover.claim_own_edits). Empty on any failure: the
    check fails open."""
    try:
        path = _hookutil.resolve_transcript(transcript_path_str, session_id)
        if path is None or not session_id:
            return [], False
        return _journal_leftover.claim_own_edits(path, session_id, JOURNAL_REPO)
    except Exception:
        return [], False


def current_journal_branch() -> str | None:
    try:
        r = subprocess.run(["git", "symbolic-ref", "--short", "-q", "HEAD"], cwd=JOURNAL_REPO,
                           capture_output=True, text=True, timeout=10)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


def leftover_message(paths: list[str], branch: str | None) -> str:
    """The Claude-facing instruction to commit this session's own leftover journal edits,
    one set of commands per date, since each date's files belong on draft/<that date>."""
    ej = JOURNAL_REPO.as_posix()
    by_date: dict[str, list[str]] = {}
    for p in paths:
        by_date.setdefault(_journal_leftover.file_date(p), []).append(p)
    one = len(paths) == 1
    parts = [
        f"This session wrote {'a journal file that is' if one else 'journal files that are'} "
        f"still uncommitted in the shared engineering-journal checkout ({ej}): "
        f"{', '.join(paths)}. Until {'it is' if one else 'they are'} committed, git can't move "
        f"that shared checkout to another day's branch, so other sessions can't commit their "
        f"stubs and the daily compose stops (dev-env#1699). Commit and push now, on the draft "
        f"branch matching the date in the filename:"
    ]
    for date, files in sorted(by_date.items()):
        target = f"draft/{date}"
        quoted = " ".join(files)
        commit = (f"git -C {ej} add -- {quoted} && git -C {ej} commit -m \"draft: {date} "
                  f"update\" -- {quoted}, then, as its own command (also when commit says "
                  f"nothing to commit), git -C {ej} push origin {target}")
        rejected = (f"If the push is rejected, run git -C {ej} fetch origin {target} && "
                    f"git -C {ej} merge --no-edit origin/{target} && git -C {ej} push origin "
                    f"{target}, once. On a merge conflict, run git -C {ej} merge --abort: your commit "
                    f"then stays local and unpushed on {target}, so tell the user that, with the "
                    f"file path and the conflict.")
        if branch == target:
            parts.append(
                f"For {target}, the branch the checkout is on (confirm with git -C {ej} branch "
                f"--show-current; if it has moved, check out {target} first and go back after): "
                f"{commit}. {rejected} If this turn ends "
                f"with it uncommitted, a hook commits and pushes it for you "
                f"{_journal_leftover.LEFTOVER_IDLE_MINUTES} minutes after the turn ends, if the "
                f"checkout is still on {target} and this session hasn't started working again; "
                f"don't rely on that, commit now."
            )
        else:
            back = f"git -C {ej} checkout {branch}" if branch else "check out the branch it was on"
            parts.append(
                f"For {target}: the checkout is on {branch or 'no branch'}, not {target}. Run "
                f"git -C {ej} checkout {target} (git carries the uncommitted edit across; if it "
                f"fails, stay where you are and tell the user the file path and git's error), "
                f"then {commit}. {rejected} Then {back}, and always finish there, even if a step "
                f"failed; if that last checkout fails, report git's error and don't force it. Do these steps back to back: other sessions share this checkout. This "
                f"file will NOT be committed automatically while the checkout is on another "
                f"branch, and you won't be reminded again, so do it now or tell the user."
            )
    return " ".join(parts)


def main() -> None:
    _hookutil.record_heartbeat("journal-stop-check")
    try:
        raw = sys.stdin.read().strip()
    except Exception:
        raw = ""
    stop_hook_active = parse_stop_hook_active(raw)
    session_id = parse_session_id(raw)
    transcript_path_str = parse_transcript_path(raw)

    # Garbage-collect stale per-session sentinels (dev-env#980, ADR-091 Amendment
    # 2 review finding). stub-push-archive-reminder.py only sweeps on its own
    # (rare) success path -- this hook fires on every Stop, so it's the more
    # reliable backstop for orphaned sentinels from a crashed/never-Stopped
    # session. Best-effort; swallows its own errors, never raises.
    _hookutil.cleanup_stale_sentinels(SENTINEL_PREFIX)

    # Check 0 — leftover journal edit (dev-env#1699, BLOCKING on a first Stop, once per
    # content). Runs on every Stop, continuation included, so the writer record always holds
    # this session's latest turn end: that record is what lets commit_idle_edits act once the
    # session is idle. It blocks only when a claimed file is new or changed since the last
    # Stop, so a session that leaves a file uncommitted isn't stopped at every turn end.
    leftover, changed = own_leftover_edits(transcript_path_str, session_id)
    blocks = []
    if leftover and changed and not stop_hook_active:
        blocks.append(leftover_message(leftover, current_journal_branch()))

    # Check 1 — stub-push sentinel (CLAUDE-facing archive instruction, BLOCKING).
    # A stub was pushed this session, so Claude must archive it by calling the
    # ccd_session_mgmt__archive_session MCP tool. Because this reminder asks
    # CLAUDE to act, it must reach Claude's context — and for a Stop hook that
    # means exit 2 + stderr: exit-0 stdout is NOT added to Claude's context for
    # Stop (only UserPromptSubmit / UserPromptExpansion / SessionStart get that),
    # so the former stdout emission was invisible to Claude (ADR-091; same failure
    # class ADR-088's tile gate fixed). Gate the consume on stop_hook_active so a
    # continuation from a prior block never consumes the flag without delivering
    # it; the consume-on-read then makes the block one-shot (no Stop-loop risk).
    #
    # Before delivery, the reminder is best-effort augmented (never suppressed,
    # never re-fired) with an in-flight-work caveat naming any pending
    # TodoWrite items or open backgrounded Agent calls (dev-env#1002, ADR-091
    # Amendment 3) -- see in_flight_work_note().
    if not stop_hook_active:
        reminder = consume_stub_pushed_sentinel(session_id)
        if reminder:
            note = in_flight_work_note(transcript_path_str, session_id)
            if note:
                reminder = f"{reminder} {note}"
            blocks.append(reminder)
    if blocks:
        sys.stderr.write("".join(f"[journal-stop-hook] {b}\n" for b in blocks))
        sys.exit(2)

    # Checks 2–3 — genuinely user-facing advisories (NON-blocking: exit 0,
    # systemMessage via _hookout). These point at work for a LATER, dedicated
    # session (composition is dedicated-session-only and must never be triggered
    # proactively; stale PRs are separate work), so they must not block the stop.
    # A Stop hook's exit-0 stdout is transcript-only (invisible), so the former
    # print() here surfaced nothing; the _hookout systemMessage channel is the one
    # exit-0 channel a Stop hook delivers to the user (ADR-103).
    #
    # Note: only Check 1 (the block) is gated on stop_hook_active — unlike
    # stop-tile-enumeration-gate.py, which exits 0 for the WHOLE hook when
    # stop_hook_active is set. These advisories are an independent, non-blocking
    # responsibility and must still surface on a continuation Stop, so do NOT add
    # a top-level `if stop_hook_active: sys.exit(0)` early-return here.
    messages = []

    stale = stale_draft_artifacts()

    if stale:
        artifact_path = Path(stale[0]).as_posix()
        artifact_date = os.path.basename(stale[0])[:10]
        messages.append(
            f"[journal-stop-hook] Stale draft artifact: {artifact_path}\n"
            f"The engineering journal draft from {artifact_date} was never composed.\n"
            f"Run /journal-compose in a new session to close it out."
        )

    unmerged = unmerged_draft_branches()
    if unmerged:
        dates_str = ", ".join(unmerged)
        messages.append(
            f"[journal-stop-hook] Unmerged draft branch(es): {dates_str}\n"
            f"These branches still need a PR merged to main."
        )

    if messages:
        # systemMessage (exit 0) — the one exit-0 channel a Stop hook delivers to
        # the user. emit_advisory exits 0, so these advisories never block the stop.
        _hookout.emit_advisory("Stop", "\n".join(messages), audience="user")

    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(0)
