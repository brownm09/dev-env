#!/usr/bin/env python3
"""
UserPromptSubmit hook: keep the local dev-env repo in sync with origin/main.

Runs on every prompt (ADR-006) and fast-forward-pulls the canonical checkout so that CLAUDE.md
and the junctioned tooling always reflect the latest merged changes. Silent when already up to
date; reports the commits it pulled; warns when the repo has diverged, cannot fast-forward, or
is off `main`.

When the canonical worktree is off `main` (so `~/.claude/` symlinks would serve
that branch's stale files) — including a *detached* HEAD, routed into the same path via
`resolve_current_branch` (dev-env#619) — diagnoses the worktree-on-main topology and either:
  - auto-returns a *clean* canonical to `main`, then continues the fast-forward pull;
  - warns, naming a non-canonical worktree squatting `main` plus its park command,
    when one is blocking the canonical's return (dev-env#396, ADR-058); or
  - warns without switching when the canonical has uncommitted drift (preserved).

All advisories print to STDOUT, never stderr (dev-env#694, ADR-098). This hook always exits 0,
and per the Claude Code hooks reference, a `UserPromptSubmit` hook's exit-0 stdout is added to
Claude's context — stderr is not. A prior version routed warnings to stderr, which made a
fast-forward failure (e.g. a dirty working-tree file conflicting with an incoming commit)
invisible for 36+ hours and 21+ commits of drift, confirmed live during the dev-env#694
investigation: the hook fired every prompt, `git pull --ff-only` failed every time, and the
stderr warning never once reached the model or the user. Every warning now also states local/
remote short SHAs and the commit-behind count so a future occurrence is self-diagnosing without
a manual `git log`/`git fetch` comparison.

When a fast-forward pull keeps failing across prompts/sessions (a dirty tracked file conflicting
with an incoming commit — dev-env#697, #795), the failure is tracked in a single repo-level
scratch state file and, once it has persisted across several prompts or a couple of hours,
escalated to a distinct, louder advisory naming the commits-behind count, the blocking file
path(s), and how long it has been failing — so a genuinely stuck canonical can't silently drift
many commits behind (leaving every merged dev-env fix inert, since `~/.claude/` is junctioned to
this checkout's working tree) the way it has twice before (dev-env#797, ADR-110).

The off-main states (a dirty canonical, a worktree squatting `main`, an unreadable worktree list,
a failed auto-return) get the same treatment (dev-env#1140, ADR-110 Amendment 1). Each warning
states how far behind `origin/main` the checkout is and how long ago its HEAD last moved, using
local git only. Once the checkout has been stuck long enough or far enough behind, the warning
escalates to a distinct STALE CANONICAL advisory. The canonical once sat off `main` for 108 days
because a June-era copy of this hook printed that warning to stderr, which nobody sees. So both
escalations now also reach the USER, as a one-line `systemMessage`, not only the model. A model
busy with an unrelated task can miss a context line it sees every prompt; a line shown to the
user cannot be missed that way. All output is collected and emitted once per run, under one
shared time limit for every git call.

Before any of that, it applies dev-env's shared settings into `~/.claude/settings.json` via
`_settings_sync` (dev-env#1049, ADR-139). That file used to be a *symlink* into this repo, which
made it both the version-controlled source of the shipped hooks/permissions and the live file the
app itself rewrites (`/config` theme, `tui`, `autoMode`) — so the app dirtied a tracked file and
the fast-forward pull below could never succeed again. It is now a real, machine-local file;
`claude/settings.shared.json` is the tracked source, and the sync replaces the keys dev-env owns
while leaving the app-written ones alone.

Exit 0 always — never block the user's prompt.
"""

import _winsubp  # noqa: F401  -- suppress console windows on Windows
import json
import importlib
import os
import subprocess
import sys
import time
from pathlib import Path

import _bash_state
import _hookout
import _hookutil
import _settings_sync
from _worktree_topology import (
    canonical_sync_action,
    diagnose_main_topology,
    parse_worktree_porcelain,
)

DEV_ENV_REPO = Path.home() / "Git" / "dev-env"
SCRATCH = Path.home() / ".claude" / "scratch"

# Persistent fast-forward-failure escalation (dev-env#797). A single, repo-level (NOT
# per-session) scratch state file records how long / how many consecutive prompts the
# canonical's fast-forward pull has been failing, so a genuinely stuck canonical (a dirty
# tracked file conflicting with an incoming commit — dev-env#697, #795) escalates to a
# distinct, louder advisory instead of the same-severity per-prompt warning that let it drift
# 21 commits / ~41h unnoticed. Per-session state would reset every session and defeat the
# multi-session persistence detection that is the whole point of the issue. See ADR-110.
FAILURE_STATE_PREFIX = "dev_env_sync_ff_failure"
ESCALATE_AFTER_CONSECUTIVE_FAILURES = 3
ESCALATE_AFTER_HOURS = 2.0

# Off-main escalation (dev-env#1140, ADR-110 Amendment 1). Stateless: the duration comes from the
# canonical's own HEAD reflog (time since HEAD last moved, a lower bound on time off main) and the
# gap from `rev-list --count HEAD..origin/main`, so concurrent sessions need no shared state file.
# Either arm escalates. The 108-day incident would have tripped both on its first day.
OFF_MAIN_ESCALATE_AFTER_HOURS = ESCALATE_AFTER_HOURS
OFF_MAIN_ESCALATE_AFTER_BEHIND = 10

# The network fetch is the bulk of this hook's per-prompt cost (2.5 s at the median, 6.3 s at
# the 90th percentile on this machine, dev-env#849 baseline), so it runs at most once per
# interval, keyed on .git/FETCH_HEAD's mtime. That file is rewritten by every fetch of the
# checkout, whoever ran it, so no state file of our own is needed. A merge made from this
# machine is pulled by post-pr-merge-pull at once; another machine's merge waits at most this.
FETCH_MIN_INTERVAL_SECONDS = 15 * 60

HOOK_EVENT = "UserPromptSubmit"
FALLBACK_MESSAGE = "[dev-env-sync] WARNING: sync check failed unexpectedly and was skipped this prompt."

# One time limit for the whole run, not just per call (the session-start-sync.py pattern,
# dev-env#966). Output is emitted once, at the end, so a run the harness kills at its
# `"timeout": 30` (claude/settings.shared.json) loses everything it collected. Up to ~8 git
# calls at 15s each could otherwise add up to far more than that (PR #1145 review).
# HOOK_TIMEOUT_SECONDS must stay <= that settings value.
HOOK_TIMEOUT_SECONDS = 30
DEADLINE_SAFETY_MARGIN_SECONDS = 5
PER_CALL_TIMEOUT_SECONDS = 15
MIN_CALL_BUDGET_SECONDS = 0.5
_deadline: "float | None" = None

# A network call must never wait on a prompt nobody can answer: the Git Credential Manager GUI
# (ADR-047) or a terminal password prompt would hold the pipe past any timeout.
NONINTERACTIVE_GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}


class Output:
    """Collects this run's advisories so they leave in ONE emission.

    Plain text and a JSON systemMessage cannot share stdout: Claude Code parses stdout as JSON
    only when the whole of it is JSON. So nothing prints until the run ends. ``alert`` marks the
    run as escalated and records a one-line summary for the user (see render_output).
    ``delivered`` is set once a write has been attempted, so the crash fallback never writes a
    second time.
    """

    def __init__(self) -> None:
        self.lines: "list[str]" = []
        self.summaries: "list[str]" = []
        self.delivered = False

    @property
    def escalated(self) -> bool:
        return bool(self.summaries)

    def say(self, text: str) -> None:
        self.lines.append(text)

    def alert(self, text: str, summary: str) -> None:
        self.lines.append(text)
        self.summaries.append(summary)


def render_output(out: Output) -> "str | None":
    """Pure: the exact stdout this run emits, or None when there is nothing to say.

    The channel is chosen per run, not per advisory. When nothing escalated, every advisory goes
    out as plain text, which an exit-0 UserPromptSubmit hook delivers to the model only
    (ADR-098). It is ascii_sanitized, because the hook's stdout is cp1252 and one stray character
    (a commit subject with an arrow, say) would otherwise raise and lose the whole batch. Once
    anything escalated, the run emits one JSON object: the full text as ``additionalContext`` for
    the model, and only the one-line escalation summaries as ``systemMessage`` for the user, so
    the notification shown on every prompt stays short enough to keep being read.
    """
    if not out.lines:
        return None
    text = "\n".join(out.lines)
    if not out.escalated:
        return _hookout.ascii_sanitize(text)
    payload = json.loads(_hookout.plan_emission(HOOK_EVENT, text, audience="model").stdout)
    payload["systemMessage"] = "\n".join(out.summaries)
    return json.dumps(payload, ensure_ascii=True)


def run(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    """Run git in the canonical, bounded by the per-call ceiling AND the shared run deadline.

    Once the budget is spent, returns a synthetic failure (returncode 124), which every caller
    already handles as "could not measure", rather than starting a call the harness would kill.
    """
    timeout = PER_CALL_TIMEOUT_SECONDS
    if _deadline is not None:
        remaining = _deadline - time.monotonic()
        if remaining <= MIN_CALL_BUDGET_SECONDS:
            return subprocess.CompletedProcess(args=args, returncode=124, stdout="", stderr="")
        timeout = min(timeout, remaining)
    return subprocess.run(
        args,
        cwd=DEV_ENV_REPO,
        capture_output=True,
        text=True,
        timeout=timeout,
        **kwargs,
    )


def _plural(count: int) -> str:
    return "" if count == 1 else "s"


def _count_from(result: subprocess.CompletedProcess) -> int:
    """Parse a `git rev-list --count` result; 0 on any failure (advisory-only diagnostic).

    The on-main formatters treat 0 as "unmeasured" (a real count there is always >= 1). The
    off-main path needs the two kept apart, so it uses parse_behind directly.
    """
    count = parse_behind(result)
    return 0 if count is None else count


def format_sync_note(local: str, remote: str, behind: int) -> str:
    """Short diagnostic clause: short SHAs + commits-behind count.

    Appended to every fast-forward-related warning so a future occurrence is self-diagnosing
    without a manual `git log`/`git fetch` comparison (dev-env#694's suggested follow-up).
    """
    return f"local {local[:8]} is {behind} commit{_plural(behind)} behind origin/main {remote[:8]}"


def format_pull_failure_message(local: str, remote: str, behind: int, git_stderr: str) -> str:
    # git's stderr is echoed verbatim, but it can carry non-cp1252 bytes (a non-Western
    # LC_MESSAGES locale, or a U+FFFD from _winsubp's errors="replace" on invalid UTF-8) that
    # would raise UnicodeEncodeError at print() on Claude Code's Windows hook-output pipe and
    # lose the whole advisory. ascii_sanitize guarantees a cp1252-safe rendering (review
    # finding, PR #800; same root cause as ADR-098's cp1252 fix).
    return (
        "[dev-env-sync] WARNING: fast-forward pull failed — "
        + format_sync_note(local, remote, behind)
        + " and could not be applied.\n"
        + _hookout.ascii_sanitize(git_stderr).strip()
    )


def format_diverged_message(local: str, remote: str, behind: int, ahead: int) -> str:
    """Warning for local `main` not being a fast-forward ancestor of `origin/main`.

    Covers two distinct states the caller does not distinguish: a true fork (``behind`` and
    ``ahead`` both > 0) versus local merely being ahead with nothing new on origin (``behind
    == 0``, e.g. a commit landed directly on the canonical). Calling the latter "diverged"
    would be internally contradictory ("0 commits behind ... has diverged") — review finding,
    PR #701.
    """
    if behind == 0:
        return (
            "[dev-env-sync] WARNING: local dev-env repo is ahead of origin/main "
            f"(local {local[:8]} has {ahead} commit{_plural(ahead)} not on origin/main "
            f"{remote[:8]} — did something commit directly to the canonical?).\n"
            "CLAUDE.md and symlinked tooling may be stale. Run `git -C ~/Git/dev-env "
            "status` to investigate before proceeding."
        )
    return (
        "[dev-env-sync] WARNING: local dev-env repo has diverged from origin/main "
        f"(local {local[:8]} is {ahead} commit{_plural(ahead)} ahead and {behind} "
        f"commit{_plural(behind)} behind origin/main {remote[:8]}).\n"
        "CLAUDE.md and symlinked tooling may be stale. Run `git -C ~/Git/dev-env "
        "status` to investigate before proceeding."
    )


def format_pulled_message(local: str, remote: str, behind_count: int, pulled_lines: "list[str]") -> str:
    """Success message for a completed fast-forward pull.

    ``behind_count`` is measured BEFORE the pull; ``pulled_lines`` is the ``git log --oneline``
    output measured AFTER. They should agree — a mismatch means the ref moved between the two
    measurements (most likely a concurrent session's own sync hook racing this one against the
    same shared canonical checkout), which is exactly the ambiguity that made dev-env#694 hard
    to root-cause after the fact. Surfacing it here means a future recurrence explains itself.

    A mismatch note is only printed when ``behind_count`` reflects a real measurement. At the
    call site, ``base == local`` and ``local != remote`` are already established, so a
    successful ``rev-list --count`` is always >= 1 here — ``behind_count == 0`` can only mean
    the measurement itself failed (``_count_from``'s fail-open sentinel), not a genuine "0
    commits behind". Blaming that on a concurrent process would misattribute a measurement
    failure as a race — review finding, PR #701.
    """
    count = len(pulled_lines)
    shown = pulled_lines[:5]
    trailer = f"  ... and {count - 5} more" if count > 5 else ""
    if behind_count == 0:
        note = "\n  (pre-pull commit-behind count could not be measured)"
    elif count != behind_count:
        note = (
            f"\n  (measured {behind_count} commit{_plural(behind_count)} behind before "
            "pulling — a concurrent process likely moved origin/main mid-pull)"
        )
    else:
        note = ""
    return (
        f"[dev-env-sync] Pulled {count} commit{_plural(count)} from origin/main "
        f"(local {local[:8]} -> origin/main {remote[:8]}) — CLAUDE.md and tooling are now "
        "current.\n"
        + "\n".join(f"  {line}" for line in shown)
        + (f"\n{trailer}" if trailer else "")
        + note
    )


# --- persistent fast-forward-failure escalation (dev-env#797) --------------------
# Pure helpers (unit-tested offline) plus best-effort scratch-state I/O. The read path mirrors
# _bash_state.read_state (None on malformed/missing, scratch= injection); the atomic tmp-file +
# os.replace write mirrors _hookutil.record_heartbeat (NOT _bash_state, whose write_state is a
# direct non-atomic write_text). State is a single repo-level file (not per-session) so a
# failure that spans sessions accumulates rather than resetting; see the module-level constants
# above and ADR-110.


def parse_blocking_files(git_stderr: str) -> "list[str]":
    """Extract the file paths git names as blocking a `--ff-only` pull, from its stderr.

    `git merge --ff-only` aborts with either of two shapes, both listing the offending paths
    one per line, tab-indented, between a header and a "Please ..." / "Aborting" line:

        error: Your local changes to the following files would be overwritten by merge:
        \tclaude/skills/sources.md
        Please commit your changes or stash them before you merge.
        Aborting

        error: The following untracked working tree files would be overwritten by merge:
        \tsomefile
        Please move or remove them before you merge.
        Aborting

    Returning every tab-indented line captures the path list from either variant while
    ignoring the surrounding prose (never tab-indented). Returns `[]` when git's failure
    names no files (a different failure mode) — the escalated message degrades gracefully.
    """
    files = []
    for line in git_stderr.splitlines():
        if line.startswith("\t"):
            stripped = line.strip()
            if stripped:
                files.append(stripped)
    return files


def format_duration(seconds: float) -> str:
    """Human-readable elapsed-time clause for the escalated failure message.

    ``< 60s`` -> "under a minute" (an escalation triggered by the consecutive-count arm
    rather than elapsed time can fire within seconds, and "0m" would read as broken);
    otherwise "Xh Ym" / "Xh" / "Ym". A negative input (a skewed/future first-failure
    timestamp) is clamped to 0 so the message never shows a nonsensical negative duration.
    """
    seconds = max(0.0, seconds)
    if seconds < 60:
        return "under a minute"
    total_minutes = int(seconds // 60)
    hours, minutes = divmod(total_minutes, 60)
    if hours and minutes:
        return f"{hours}h {minutes}m"
    if hours:
        return f"{hours}h"
    return f"{minutes}m"


def record_failure(prev: "dict | None", now: float) -> dict:
    """Return the updated failure-state dict after one more consecutive ff-pull failure.

    Pure — the caller persists the result via ``write_failure_state``. A fresh run (``prev``
    is ``None``, or its ``first_failure_at`` is missing/non-numeric) starts the clock at
    ``now`` with a count of 1; a genuine ongoing run preserves the original
    ``first_failure_at`` and increments the count. ``last_failure_at`` always advances to
    ``now``. A valid timestamp with a corrupt count keeps the (trustworthy) timestamp but
    conservatively restarts the count at 1 — the time-based escalation arm still fires off
    the real ``first_failure_at`` regardless.
    """
    first = None
    count = 0
    if isinstance(prev, dict):
        raw_first = prev.get("first_failure_at")
        if isinstance(raw_first, (int, float)) and not isinstance(raw_first, bool):
            first = float(raw_first)
        raw_count = prev.get("consecutive_count")
        if isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count > 0:
            count = raw_count
    if first is None:
        first = now
        count = 0  # no trustworthy start time -> treat as a fresh run
    return {
        "first_failure_at": first,
        "consecutive_count": count + 1,
        "last_failure_at": now,
    }


def should_escalate(
    state: dict,
    now: float,
    max_failures: int = ESCALATE_AFTER_CONSECUTIVE_FAILURES,
    max_hours: float = ESCALATE_AFTER_HOURS,
) -> bool:
    """Whether a persistent ff-pull failure warrants the escalated (louder) advisory.

    Escalate when the failure has recurred on ``>= max_failures`` consecutive prompts OR has
    persisted ``>= max_hours`` hours (OR semantics, per dev-env#797). The time arm is the
    robust one under concurrency: multiple sessions' hooks racing the shared state file can
    lose a count increment, but ``first_failure_at`` is set once and elapsed time accumulates
    regardless, so escalation still fires on schedule.
    """
    count = state.get("consecutive_count")
    if isinstance(count, int) and not isinstance(count, bool) and count >= max_failures:
        return True
    first = state.get("first_failure_at")
    if isinstance(first, (int, float)) and not isinstance(first, bool) and (now - first) >= max_hours * 3600:
        return True
    return False


def format_escalated_pull_failure_message(
    local: str,
    remote: str,
    behind: int,
    blocking_files: "list[str]",
    consecutive_count: int,
    seconds_failing: float,
    git_stderr: str,
) -> str:
    """Distinct, louder advisory for a *persistent* fast-forward-pull failure (dev-env#797).

    Unlike the one-off ``format_pull_failure_message``, this leads with the persistence
    (consecutive-prompt count + duration), states the STALE-tooling blast radius explicitly
    (``~/.claude/`` is junctioned to this checkout's working tree), lists the blocking file
    path(s) prominently, and points at the remediation precedent — then still echoes git's
    own diagnostic. Plain ASCII so it survives Claude Code's cp1252 hook-output pipe on
    Windows (ADR-098); delivered on stdout at exit 0, the model-visible channel for a
    UserPromptSubmit hook.
    """
    if blocking_files:
        files_block = "\n".join(f"    {f}" for f in blocking_files)
    else:
        files_block = "    (none named by git; see its diagnostic below)"
    # behind == 0 on this path can only mean the `git rev-list --count` measurement itself
    # failed (_count_from's fail-open sentinel) — a genuine count is always >= 1 here, since
    # `local != remote` and `base == local` are already established at the call site. Rendering
    # a literal "0 commits behind ... serving STALE tooling" would be self-contradictory, the
    # exact case PR #701 fixed in the two sibling formatters (review finding, PR #800).
    if behind == 0:
        behind_clause = "behind origin/main by an unmeasured number of commits"
    else:
        behind_clause = f"{behind} commit{_plural(behind)} behind origin/main"
    # "consecutive failing pulls" (not "prompts"): consecutive_count counts fast-forward-pull
    # failures, which is not literally every prompt — intervening fetch-failure / off-main
    # prompts don't reach the pull (review finding, PR #800). git's stderr is ascii_sanitized
    # before echoing for the same cp1252 reason as format_pull_failure_message above.
    return (
        "[dev-env-sync] PERSISTENT FAILURE: the canonical dev-env checkout has failed to "
        f"fast-forward on {consecutive_count} consecutive failing pull{_plural(consecutive_count)} "
        f"(failing for {format_duration(seconds_failing)}).\n"
        f"  It is {behind_clause} "
        f"(local {local[:8]} -> remote {remote[:8]}), so ~/.claude/ CLAUDE.md, hooks, and "
        "scripts are serving STALE tooling on this machine until this is resolved.\n"
        "  Blocked by uncommitted local change(s) to:\n"
        f"{files_block}\n"
        "  Resolve the listed file(s) so auto-fast-forward can resume - commit or stash them "
        "(dev-env#697 / #795 are the precedent for legitimate uncommitted sources.md / "
        "SKILL.md content). The next prompt then fast-forwards automatically.\n"
        "  Git's own diagnostic:\n"
        + _hookout.ascii_sanitize(git_stderr).strip()
    )


def build_failure_response(
    prev_state: "dict | None",
    now: float,
    local: str,
    remote: str,
    behind_count: int,
    git_stderr: str,
) -> "tuple[dict, str, str | None]":
    """Pure core of the ff-pull-failure branch: return ``(new_state, message, summary)``.

    Given the prior on-disk state (``None`` on a first failure) and this failure's context,
    records one more failure, decides escalated-vs-plain, and returns the state to persist, the
    advisory, and the one-line user summary (``None`` when not escalated). The summary IS the
    escalation decision, so main() never re-derives it (PR #1145 review). ``main()`` does the
    read / write / emit I/O around it. Extracted so the escalate-vs-plain decision is
    unit-testable without git (review finding, PR #800).
    """
    state = record_failure(prev_state, now)
    if should_escalate(state, now):
        seconds_failing = now - state["first_failure_at"]
        blocking_files = parse_blocking_files(git_stderr)
        message = format_escalated_pull_failure_message(
            local,
            remote,
            behind_count,
            blocking_files,
            state["consecutive_count"],
            seconds_failing,
            git_stderr,
        )
        files = ", ".join(blocking_files) if blocking_files else "see details in context"
        summary = (
            "[dev-env-sync] PERSISTENT FAILURE: the canonical dev-env checkout has not fast-forwarded "
            f"for {format_duration(seconds_failing)}, so ~/.claude/ tooling is stale. "
            f"Blocked by: {files}."
        )
        return state, message, summary
    return state, format_pull_failure_message(local, remote, behind_count, git_stderr), None


def failure_state_path(scratch: "Path | None" = None) -> Path:
    """Path to the single repo-level ff-failure state file. *scratch* overrides SCRATCH (tests)."""
    root = scratch if scratch is not None else SCRATCH
    return root / f"{FAILURE_STATE_PREFIX}.json"


def read_failure_state(scratch: "Path | None" = None) -> "dict | None":
    """Best-effort read of the persisted ff-failure state.

    Returns ``None`` on a missing / unreadable file (``OSError``), non-UTF-8 bytes
    (``UnicodeDecodeError``), or malformed / non-dict JSON (``json.JSONDecodeError``) — a first
    failure, a cleared file, or an externally-corrupted one is not an error; the caller starts
    a fresh run. Both decode failures are ``ValueError`` subclasses, so one
    ``except (OSError, ValueError)`` covers all three. (``_bash_state.read_state`` has the same
    shape but a narrower ``OSError``-only catch that a non-UTF-8 file would escape — review
    finding, PR #800.) *scratch* overrides SCRATCH (tests).
    """
    try:
        raw = failure_state_path(scratch).read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_failure_state(state: dict, scratch: "Path | None" = None) -> None:
    """Best-effort atomic write of the ff-failure state (tmp file + os.replace).

    The atomic swap keeps a concurrent session's racing read from ever seeing a torn file,
    and a per-PID tmp name keeps two racing writers from clobbering each other's tmp (mirrors
    ``_hookutil.record_heartbeat``). Swallows all I/O errors — the state is an advisory
    side-channel, never a hard dependency. *scratch* overrides SCRATCH (tests).
    """
    root = scratch if scratch is not None else SCRATCH
    try:
        root.mkdir(parents=True, exist_ok=True)
        target = failure_state_path(root)
        tmp = root / f"{FAILURE_STATE_PREFIX}.json.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        pass


def clear_failure_state(scratch: "Path | None" = None) -> None:
    """Delete the ff-failure state file (a resolved pull -> fresh start on the next failure).

    Called on every up-to-date / successful-pull outcome. Best-effort; a missing file is a
    no-op. *scratch* overrides SCRATCH (tests).
    """
    try:
        failure_state_path(scratch).unlink(missing_ok=True)
    except OSError:
        pass


# --- off-main escalation (dev-env#1140) -------------------------------------------
# Pure helpers (unit-tested offline). main()'s _report_off_main does the git calls around them.


def parse_reflog_unix(stdout: str) -> "float | None":
    """Unix time of HEAD's newest reflog entry, or None when it can't be read.

    Parses `git reflog show -1 --date=unix --format=%gd HEAD`, which prints `HEAD@{1791601809}`.
    An empty reflog (core.logAllRefUpdates off, a fresh clone with no moves) prints nothing.
    """
    text = stdout.strip()
    if not text.endswith("}") or "@{" not in text:
        return None
    raw = text[text.rindex("@{") + 2 : -1]
    return float(raw) if raw.isdigit() else None


def parse_behind(result: subprocess.CompletedProcess) -> "int | None":
    """`git rev-list --count` -> int, or None on failure.

    Unlike _count_from, this keeps "unmeasured" (None) apart from a genuine 0, because here a
    real 0 is possible (a branch cut from the current origin/main) and must not read as a failure.
    """
    text = result.stdout.strip()
    return int(text) if result.returncode == 0 and text.isdigit() else None


def should_escalate_off_main(
    seconds_since_move: "float | None",
    behind: "int | None",
    max_hours: float = OFF_MAIN_ESCALATE_AFTER_HOURS,
    max_behind: int = OFF_MAIN_ESCALATE_AFTER_BEHIND,
) -> bool:
    """Whether a stuck-off-main canonical warrants the STALE CANONICAL advisory.

    Either arm escalates (OR, like should_escalate). Boundaries escalate. An unmeasured arm never
    escalates by itself; if both are unmeasured, the plain model-visible warning still goes out.

    One exception to the time arm: a *measured* 0 behind. A canonical sitting on a branch cut
    from the current origin/main serves current tooling, so a STALE CANONICAL alarm there would
    contradict its own "0 commits behind" (PR #1145 review; same class as PR #701/#800). It
    stays a plain warning until origin/main moves on, and then the time arm (already past its
    threshold) fires on the very next prompt. An unmeasured count (None) keeps the time arm,
    since staleness can't be ruled out.
    """
    if behind is not None and behind >= max_behind:
        return True
    if behind == 0:
        return False
    return seconds_since_move is not None and seconds_since_move >= max_hours * 3600


def _behind_clause(behind: "int | None") -> str:
    if behind is None:
        return "behind origin/main by an unmeasured number of commits"
    return f"{behind} commit{_plural(behind)} behind origin/main"


def _moved_clause(seconds_since_move: "float | None") -> str:
    if seconds_since_move is None:
        return "its HEAD's last move could not be read from the reflog"
    return f"its HEAD last moved {format_duration(seconds_since_move)} ago"


def format_off_main_note(seconds_since_move: "float | None", behind: "int | None") -> str:
    """Diagnostic line appended to a plain (not yet escalated) off-main warning."""
    return f"\n  (Canonical is {_behind_clause(behind)}; {_moved_clause(seconds_since_move)}.)"


def format_off_main_escalation(
    branch: str,
    base_warning: str,
    seconds_since_move: "float | None",
    behind: "int | None",
) -> str:
    """Distinct, louder advisory for a canonical stuck off main (dev-env#1140).

    It leads with the blast radius (stale machine-wide tooling) and asks the model to tell the
    user now. It goes out as a systemMessage as well, so the user sees it even if the model
    doesn't relay it. Then it repeats *base_warning*, the existing state-specific remediation.
    Plain ASCII, like the ff-failure escalation.
    """
    return (
        f"[dev-env-sync] STALE CANONICAL: {DEV_ENV_REPO} is on '{branch}', not main. It is "
        f"{_behind_clause(behind)}, and {_moved_clause(seconds_since_move)}.\n"
        "  ~/.claude/ CLAUDE.md, hooks, skills and scripts are junctioned to that working tree, "
        "so this machine is serving STALE tooling until the canonical is back on main.\n"
        "  Tell the user now, even if the current task is unrelated: this exact state once went "
        "unnoticed for 108 days (dev-env#1140).\n"
        + base_warning
    )


def format_off_main_summary(
    branch: str, seconds_since_move: "float | None", behind: "int | None"
) -> str:
    """The one-line systemMessage the user sees on every prompt while the canonical is stuck.

    Kept to one line on purpose: a multi-line notification repeated on every prompt trains the
    reader to skip it. The full remediation goes to the model as additionalContext.
    """
    return (
        f"[dev-env-sync] STALE CANONICAL: dev-env is on '{branch}', not main - "
        f"{_behind_clause(behind)}; {_moved_clause(seconds_since_move)}. "
        "~/.claude/ tooling is stale until it is back on main (dev-env#1140)."
    )


def _report_off_main(out: Output, branch: str, base_warning: str) -> None:
    """Emit an off-main warning, measured and, when warranted, escalated (dev-env#1140).

    Local git only, never the network. A fetch here could hang on a credential prompt or a
    grandchild holding the pipe, past the hook's timeout, and lose the very warning this path
    exists to deliver (PR #1145 review). The count uses whatever origin/main the shared
    `.git` already has. Every worktree session's fetches keep that ref current, and a stale
    one can only under-count, never invent staleness. Each measurement fails on its own:
    a failure degrades only that number to "unmeasured", and the base warning always goes out.
    """
    seconds_since_move = None
    behind = None
    try:
        moved = run(["git", "reflog", "show", "-1", "--date=unix", "--format=%gd", "HEAD"])
        if moved.returncode == 0:
            last_move = parse_reflog_unix(moved.stdout)
            if last_move is not None:
                seconds_since_move = max(0.0, time.time() - last_move)
    except Exception:
        pass
    try:
        behind = parse_behind(run(["git", "rev-list", "--count", "HEAD..origin/main"]))
    except Exception:
        pass
    if should_escalate_off_main(seconds_since_move, behind):
        out.alert(
            format_off_main_escalation(branch, base_warning, seconds_since_move, behind),
            format_off_main_summary(branch, seconds_since_move, behind),
        )
    else:
        out.say(base_warning + format_off_main_note(seconds_since_move, behind))


def fetched_recently(fetch_head: Path, now: float, interval: float = FETCH_MIN_INTERVAL_SECONDS) -> bool:
    """True when *fetch_head* was written less than *interval* seconds before *now*.

    False when the file is missing or unreadable, or its mtime is in the future (a clock
    change), so a doubtful case fetches rather than trusting a possibly stale ref.
    """
    try:
        age = now - fetch_head.stat().st_mtime
    except OSError:
        return False
    return 0 <= age < interval


def _start_deadline() -> None:
    """Start the shared run deadline that bounds every ``run()`` call this firing."""
    global _deadline
    _deadline = time.monotonic() + HOOK_TIMEOUT_SECONDS - DEADLINE_SAFETY_MARGIN_SECONDS


# main() collects this run's advisories into *out*; the caller delivers it (see deliver()).
# *out* is required on purpose: a default Output created here would never be delivered, so a
# bare main() would silently drop every advisory (PR #1145 review). No docstring, because
# the heartbeat must be main()'s literal first statement (ADR-106 gate, Testing item 68).
def main(out: Output) -> None:
    _hookutil.record_heartbeat("dev-env-sync")
    _start_deadline()
    try:
        sys.stdin.read()
    except Exception:
        pass

    # Best-effort backstop sweep of any stale ff-failure state file (dev-env#797). The state
    # file self-clears on the next up-to-date/successful pull, so the .json sweep only matters
    # for a machine abandoned mid-failure and never prompted again for 30+ days. The second
    # sweep reaps an orphaned atomic-write tmp (dev_env_sync_ff_failure.json.<pid>.tmp) left by
    # a rare os.replace failure (a Windows sharing violation when a concurrent session is
    # mid-read), which the .json glob cannot match; 30 days is safely longer than any in-flight
    # write, so a concurrent writer's live tmp is never swept (review finding, PR #800).
    _hookutil.cleanup_stale_sentinels(FAILURE_STATE_PREFIX, ext=".json")
    _hookutil.cleanup_stale_sentinels(FAILURE_STATE_PREFIX, ext=".tmp")

    # Guard: repo must exist at the expected path.
    if not DEV_ENV_REPO.is_dir():
        return

    # Keep ~/.claude/settings.json -- a real, MACHINE-LOCAL file -- carrying the hooks and
    # permissions dev-env ships, and migrate it off the old repo symlink on first run
    # (dev-env#1049, ADR-139).
    #
    # This runs BEFORE the fast-forward pull below, and the ordering is load-bearing in both
    # directions. Before: the pull is what removes claude/settings.json from the working tree,
    # and a still-symlinked live file would then resolve to nothing -- every hook, including
    # this one, would stop firing, leaving nothing able to self-heal. After the migration the
    # live file is independent of the repo, so the pull is safe. It also fixes the bug this
    # whole change exists for: while the live file WAS the tracked file, the app's own writes
    # dirtied it and git refused to fast-forward over it, forever.
    try:
        settings = _settings_sync.sync()
        if settings.error:
            out.say(f"[dev-env-sync] WARNING: settings sync skipped - {settings.error}")
        if settings.note:
            out.say(settings.note)
    except Exception:
        # Same fail-open contract as the outer handler: a settings-sync failure must never
        # block a prompt, and must never stop the fast-forward pull below from running.
        out.say("[dev-env-sync] WARNING: settings sync failed unexpectedly and was skipped this prompt.")

    # Seed dev-env's own .claude/hook-config.json from its tracked source when absent, so
    # post-tool-use.py can add dev-env issues and PRs to project #3 (dev-env#669).
    try:
        seeded, seed_error = _settings_sync.seed_hook_config()
        if seed_error:
            out.say(f"[dev-env-sync] WARNING: hook-config seed skipped - {seed_error}")
        if seeded:
            out.say("[dev-env-sync] Seeded .claude/hook-config.json from claude/hook-config.shared.json (dev-env#669).")
    except Exception:
        out.say("[dev-env-sync] WARNING: hook-config seed failed unexpectedly and was skipped this prompt.")

    # The canonical must stay on main — ~/.claude/ symlinks serve its working tree, so a
    # feature branch there hides newly-merged hooks/scripts. When it's off main we diagnose
    # the worktree topology below and auto-correct (clean canonical -> back to main) or warn
    # precisely (squatter holding main, or dirty drift to preserve); see ADR-058.
    #
    # A non-zero returncode means detached HEAD, not "command failed" — resolve_current_branch
    # routes it to the "<detached>" sentinel so it falls into the SAME diagnostic block below
    # instead of exiting silently here. diagnose_main_topology/canonical_sync_action already
    # handle "<detached>" correctly (main_squatter's bare/detached guard); the gap was purely
    # that nothing used to route a detached canonical into them (dev-env#619).
    # The HEAD file answers without a process in the common case (dev-env#849).
    current_branch = _bash_state.read_branch(DEV_ENV_REPO, run)
    if current_branch != "main":
        # Off main is a determinate not-actively-ff-pull-failing state (a different problem, or
        # a topological one that pauses the pull) — end any in-progress ff-failure run so a
        # later, unrelated failure doesn't inherit a stale first_failure_at/count and escalate
        # with a bogus multi-hour duration (review finding, PR #800). A genuinely still-dirty
        # file re-accumulates a fresh run once the canonical is back on main and the pull fails
        # again; a conservative under-report is the right bias for an escalation signal.
        clear_failure_state()
        # The canonical is off main — diagnose the worktree topology so we can either
        # auto-return a clean canonical to main (restoring the ~/.claude symlinks) or warn
        # precisely. A non-canonical worktree may be squatting main (gh's --delete-branch
        # checked it out there), which blocks the canonical's return entirely (dev-env#396,
        # ADR-058). This is the rare/broken path, so the extra git calls are cheap.
        wt = run(["git", "worktree", "list", "--porcelain"])
        if wt.returncode != 0:
            # Topology undeterminable — don't auto-correct on incomplete data (a silent []
            # would misdiagnose as "dirty drift", review finding). Emit the plain off-main
            # warning and let the user switch back manually.
            _report_off_main(
                out,
                current_branch,
                f"[dev-env-sync] WARNING: Canonical worktree is on '{current_branch}' and its worktree "
                "list could not be read - ~/.claude/ symlinks may serve stale hooks/scripts.\n"
                f"Switch it back manually: git -C {DEV_ENV_REPO} checkout main",
            )
            return
        worktrees = parse_worktree_porcelain(wt.stdout)
        topo = diagnose_main_topology(worktrees)
        status = run(["git", "status", "--porcelain"])
        canonical_clean = status.returncode == 0 and not status.stdout.strip()
        action = canonical_sync_action(topo, canonical_clean)

        if action.kind == "warn-squatter":
            _report_off_main(
                out,
                current_branch,
                f"[dev-env-sync] WARNING: Canonical worktree is on '{current_branch}' and worktree\n"
                f"  {action.squatter_path}\n"
                "is squatting 'main' - the canonical cannot return until that worktree is parked\n"
                "off main. Free the ref (non-destructive - changes no files):\n"
                f"  git -C {action.squatter_path} checkout -b {action.park_branch}\n"
                "then the next prompt returns the canonical to main automatically (or run\n"
                f"  git -C {DEV_ENV_REPO} checkout main\n"
                "). Until then ~/.claude/ symlinks may serve stale hooks/scripts.",
            )
            return

        if action.kind == "warn-dirty":
            _report_off_main(
                out,
                current_branch,
                f"[dev-env-sync] WARNING: Canonical worktree is on '{current_branch}' with uncommitted\n"
                "changes - ~/.claude/ symlinks may serve stale hooks/scripts. Not auto-switching to\n"
                "preserve your drift; commit or stash, then:\n"
                f"  git -C {DEV_ENV_REPO} checkout main",
            )
            return

        if action.kind == "return-canonical":
            checkout = run(["git", "checkout", "main"])
            if checkout.returncode != 0:
                # git's stderr is sanitized for the same cp1252 reason as the pull-failure path.
                _report_off_main(
                    out,
                    current_branch,
                    f"[dev-env-sync] WARNING: Canonical worktree is on '{current_branch}'; auto-return to\n"
                    f"main failed:\n{_hookout.ascii_sanitize(checkout.stderr).strip()}\n"
                    "Switch it back manually so symlinked tooling is current.",
                )
                return
            out.say(
                f"[dev-env-sync] Returned canonical worktree to main (was on '{current_branch}') - "
                "symlinked tooling restored."
            )
            _resync_settings(out)
            current_branch = "main"
        # "on-main" cannot occur on this path (current_branch != "main"); fall through to pull.

    # Fetch quietly so the local remote-tracking ref is current, unless any fetch of this
    # checkout (this hook's, session-start-sync's, a merge hook's, a manual one) ran within
    # FETCH_MIN_INTERVAL_SECONDS (dev-env#849). Everything else below still runs every prompt
    # against the last-fetched ref, so a canonical behind that ref is still pulled, and a
    # failing pull still counts toward escalation each prompt (dev-env#697/#795).
    if not fetched_recently(DEV_ENV_REPO / ".git" / "FETCH_HEAD", time.time()):
        fetch = run(["git", "fetch", "origin", "main", "--quiet"], env=NONINTERACTIVE_GIT_ENV)
        if fetch.returncode != 0:
            # Network issue — don't block, don't spam on every turn.
            return

    # Compare local main to origin/main (one git call for both).
    revs = run(["git", "rev-parse", "refs/heads/main", "origin/main"])
    rev_lines = revs.stdout.split()
    if revs.returncode != 0 or len(rev_lines) != 2:
        return

    local, remote = rev_lines

    if local == remote:
        # Already up-to-date — clear any persisted failure run (dev-env#797).
        clear_failure_state()
        return

    # Check if local main is an ancestor of origin/main (fast-forward possible).
    merge_base = run(["git", "merge-base", "refs/heads/main", "origin/main"])
    if merge_base.returncode != 0:
        return

    base = merge_base.stdout.strip()

    # How far behind local is right now, measured once up front so it's available to every
    # downstream message (success, diverged, or failed-pull) without repeating the git call in
    # three different branches, and so a failed pull still names the gap it couldn't close
    # (dev-env#694).
    behind_count = _count_from(run(["git", "rev-list", "--count", f"{local}..{remote}"]))

    if base != local:
        # Local main has commits not on origin/main — diverged. A determinate non-ff-failure
        # state, so end any in-progress ff-failure run (review finding, PR #800).
        clear_failure_state()
        ahead_count = _count_from(run(["git", "rev-list", "--count", f"{remote}..{local}"]))
        out.say(format_diverged_message(local, remote, behind_count, ahead_count))
        return

    # Fast-forward is safe.
    _fast_forward(out, local, remote, behind_count)


def _resync_settings(out: Output, reload=importlib.reload) -> None:
    """Re-apply the settings sync with the module the tree now holds (dev-env#1148).

    main() syncs BEFORE the pull (ADR-139), so after a pull or a return to main the live
    settings still carry the old tree's wiring. The in-memory ``_settings_sync`` is the old
    code too; reloading re-executes the file ``~/.claude/scripts`` now serves from the updated
    canonical, so the new module's missing-script guard (ADR-148) decides the write. Helpers it
    imports are not reloaded: a failure here is reported, and the next prompt's sync applies it.
    """
    try:
        settings = reload(_settings_sync).sync()
        if settings.error:
            out.say(f"[dev-env-sync] WARNING: settings re-sync skipped - {settings.error}")
        if settings.note:
            out.say(settings.note)
    except Exception:
        out.say(
            "[dev-env-sync] WARNING: settings re-sync after the update failed; "
            "the next prompt's sync applies it."
        )


def _fast_forward(out: Output, local: str, remote: str, behind_count: int) -> None:
    """Fast-forward the canonical's ``main`` to ``origin/main`` and report the outcome.

    Merges the remote-tracking ref, never ``git pull``. A pull reads its merge target back out
    of ``.git/FETCH_HEAD``, which every session's copy of this hook shares in the canonical, so
    another session's fetch can rewrite it between this session's fetch and merge (dev-env#1174,
    ADR-056 Addendum 2026-10-31). ``origin/main`` is updated atomically by each fetch, and it is
    the ref the comparison above measured. Local git only: the fetch already ran in main().
    """
    merge = run(["git", "merge", "--ff-only", "origin/main"])
    if merge.returncode == 0:
        # Count how many commits were pulled.
        log = run(["git", "log", "--oneline", f"{local}..HEAD"])
        lines = [line for line in log.stdout.strip().splitlines() if line]
        out.say(format_pulled_message(local, remote, behind_count, lines))
        clear_failure_state()  # resolved — reset the persistence counter (dev-env#797)
        _resync_settings(out)
    else:
        # A failed fast-forward is almost always a dirty tracked file conflicting with an
        # incoming commit — a condition that NEVER self-heals (unlike a transient concurrent
        # pull, which resolves to up-to-date on the next prompt and clears the state above).
        # Track it across prompts/sessions and escalate a persistent one to a distinct, louder
        # advisory, instead of the same-severity per-prompt warning that let the canonical drift
        # 21 commits / ~41h unnoticed (dev-env#697, #795, #797, ADR-110). The escalate-vs-plain
        # decision lives in the pure build_failure_response helper; main() only does the
        # read/write/emit glue around it. An escalated message also reaches the user as its
        # one-line summary (dev-env#1140); the summary is None when it did not escalate.
        state, message, summary = build_failure_response(
            read_failure_state(), time.time(), local, remote, behind_count, merge.stderr
        )
        write_failure_state(state)
        if summary is None:
            out.say(message)
        else:
            out.alert(message, summary)


def deliver(out: Output) -> None:
    """Write this run's collected advisories in one emission (see render_output).

    ``delivered`` is set before the write, so after any write attempt, even one that raised
    partway, the crash fallback stays out. A second write would put two JSON objects on stdout,
    which Claude Code would not parse (PR #1145 review).
    """
    text = render_output(out)
    if text:
        out.delivered = True
        sys.stdout.write(text + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    _out = Output()
    try:
        main(_out)
        deliver(_out)
    except Exception:
        # Honor the "Exit 0 always" docstring contract even against an unexpected subprocess
        # failure (timeout, git missing from PATH, etc.) — matches the established fail-open
        # convention for UserPromptSubmit hooks touching this canonical
        # (journal-canonical-guard.py, new-day-journal-check.py; review finding, PR #661).
        # Unlike those two, this hook's whole purpose is eliminating invisible failures, so
        # emit a minimal pure-ASCII notice rather than fail open in total silence — review
        # finding, PR #701. The notice goes out on its own, in a fresh Output, never re-sending
        # the batch that just failed (it would fail the same way), and only if nothing has been
        # written yet.
        try:
            if not _out.delivered:
                _fallback = Output()
                _fallback.say(FALLBACK_MESSAGE)
                deliver(_fallback)
        except Exception:
            pass
        sys.exit(0)
    sys.exit(0)
