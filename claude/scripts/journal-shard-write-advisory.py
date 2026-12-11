#!/usr/bin/env python3
"""Claude Code PostToolUse hook — advisory reminder when a Write, Edit, or Bash call
touches an engineering-journal shard file that violates the required-field schema
(dev-env #423, #556; ADR-081).

`validate-manifest.py` gates manifest shards only at compose time — the *next day's*
`/journal-compose` run. A shard written (or re-created) after the morning compose
bypasses that gate for a full day; the gap surfaces only when a human hand-repairs it
during the next compose (observed 2026-07-02: 15 career-playbook shards missing
`topic`/`tokens`, 3 meta shards with `summary` instead of `topic`, 1 meta shard + an
open-PR shard written with a UTF-8 BOM that every JSON reader silently skips).

This hook converts that late, silent violation into an immediate, visible one — at the
moment the shard is written, in the writing session. It validates **on-disk bytes**, not
tool-call payload content: for Write/Edit the tool's own `file_path` is checked directly;
for Bash, candidate shard paths are harvested from the raw command text and each one that
resolves to a real file on disk is read and validated. Validating on-disk state (rather
than command intent) means the harvest is a plain regex scan over the whole command —
deliberately NOT anchored via `_hookio.scan_top_level` the way `pr-merge-reminder.py` /
`pre-merge-numbering-check.py` anchor their CLI-invocation detection. A path merely
mentioned inside a heredoc body, a quoted argument, or a `$()` subshell is validated
read-only if it happens to name a real file — over-matching is harmless here, unlike
those hooks where an unanchored match would misfire *action* on text that was never a
real command.

Three shard kinds are validated: manifest shards, open-PR shards, and — since ADR-118's
enforcement phase (dev-env#870) — **tile shards** `sessions/<project>/tiles/<issue>.json`.
The tile kind is the one whose write is otherwise wholly unverified: a manifest or open-PR
shard is written by a session that is also doing PR bookkeeping, while a tile shard is
written immediately after a tile proposal (`start_session`) whose payload it exists to preserve. If it is
malformed, the failure is silent *and* delayed — `iter_numeric_shards` skips an unparseable
shard without a word, so the loss surfaces only when someone needs the payload back after a
crash, which is exactly when it cannot be reconstructed.

For the tile kind, field *presence* alone turned out to be too weak a bar: `cwd` is the one
required field that is a filesystem path, and a Windows path written through a
double-quoted `node -e "..."` serializer crosses a JS string literal that eats its
backslashes (`C:\\Users\\brown\\...` -> `C:Users<U+0008>rown...`). The result names no
directory, so the exact re-spawn the shard exists to enable is already lost — while the file
exists, parses, and carries all seven fields, i.e. looks healthy to every other check here.
`malformed_tile_fields` closes that gap at the moment of the write (dev-env#904, ADR-081
Amendment 1).

Schema validation itself is shared with `validate-manifest.py` via `_journal_schema.py`
(never duplicated) — see that module's docstring; the tile kind uses its
`missing_tile_fields` / `malformed_tile_fields` / `TILE_REQUIRED_FIELDS`, not a third copy.
`_journal_shards.shard_number` supplies the numeric-filename check for **both** the open-PR
and tile kinds (it was `shard_pr_number` when open-PR was the only numeric kind; the generic
name is the honest one now that two kinds share it — the two are the same function).

One check is not about the schema: a **duplicate tile** (dev-env#1554, ADR-118 Amendment 9).
ADR-118 keys a tile shard by issue number, but two sessions on different days can each tile
the same issue on their own draft branches, and neither checkout sees the other's shard. When
a Write *creates* a tile shard (the Write tool's `type: "update"` means the session read an
existing file first, so it is skipped) in the journal checkout, `find_existing_tile_shards`
starts a `git fetch --prune` of `main` and `draft/*` (waited on, never killed), then runs one
`git cat-file --batch` over `origin/main` and the newest `MAX_DRAFT_REFS` unmerged
`origin/draft/*` refs, and the advisory names every branch that already carries that shard.
Plain git only, no GitHub API; every failure returns no finding.

The Bash trigger also fires for the PowerShell tool (dev-env#763): registered
under both the Bash and PowerShell PostToolUse matchers in settings.json (the
separate Write/Edit matchers are unaffected), since PowerShell is an equally
sanctioned way to run the git/journal commands this hook harvests candidate
shard paths from.

Stdin JSON shape (PostToolUse):
  Write/Edit: {"tool_name": "Write", "tool_input": {"file_path": "...", ...}, "cwd": "...", ...}
  Bash:       {"tool_name": "Bash", "tool_input": {"command": "..."}, "cwd": "...", ...}  # or "PowerShell"

Exit 0 — no candidate shard path had a problem (including: not a journal shard, no
         candidate paths found, or every found shard is healthy); silent.
Exit 2 — at least one candidate shard file violates the schema; advisory on stderr. The
         write already happened — this surfaces the problem, it does not block.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import _hookutil

try:
    # Own guard: losing it only brings back console flashes on the duplicate-tile check's
    # git calls; it must not silence the schema checks, which spawn nothing.
    import _winsubp  # noqa: F401  -- suppress console windows on Windows
except Exception:
    pass

try:
    from _journal_schema import (
        decode_shard_bytes,
        malformed_manifest_fields,
        malformed_tile_fields,
        missing_open_pr_fields,
        missing_required_fields,
        missing_tile_fields,
        parse_manifest_text,
    )
    from _journal_shards import shard_number
    import _journal_canon  # dev-env#1409: one journal-path resolver
except Exception:
    # Module-level import failure would otherwise crash before main()'s own
    # try/except is ever reached, escaping the safe-exit guard entirely (an
    # advisory hook must exit 0 on every code path, not just the ones inside
    # __main__ — see docs/REFERENCE.md -> Hooks -> Authoring rules #2).
    sys.exit(0)

MAX_CANDIDATES = 20
MAX_SHARD_BYTES = 1_048_576
MAX_FILES_SHOWN = 10
MAX_COMMAND_CHARS = 2_000
JOURNAL_FALLBACK = _journal_canon.home_journal_repo()

# Raw scans over the whole command text — see module docstring for why this is
# deliberately not `scan_top_level`-anchored. `re.ASCII` restricts `\w` to plain
# [A-Za-z0-9_] since journal paths are always ASCII.
_MANIFEST_TOKEN_RE = re.compile(r"[\w./\\:~-]+\.manifest\.jsonl\b", re.ASCII)
_OPEN_PR_TOKEN_RE = re.compile(r"[\w./\\:~-]*open-prs[/\\][\w.-]+\.json\b", re.ASCII)
# Tile shards (ADR-118). Same shape as the open-PR token regex, one directory name over.
_TILE_TOKEN_RE = re.compile(r"[\w./\\:~-]*tiles[/\\][\w.-]+\.json\b", re.ASCII)
_DIR_ARG_RE = re.compile(r"(?:\bcd\s+|\bgit\s+-C\s+|--git-dir[= ]\s*)(\"[^\"]+\"|'[^']+'|[^\s;&|]+)")


def normalize_path(token: str) -> str:
    """Normalize a path-like token for comparison and on-disk resolution: strip
    surrounding quotes, backslashes to forward slashes, a Git-Bash `/c/...` drive root
    to `C:/...`, and expand a leading `~`."""
    t = token.strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in ("'", '"'):
        t = t[1:-1]
    t = t.replace("\\", "/")
    m = re.match(r"^/([A-Za-z])/(.*)$", t)
    if m:
        t = f"{m.group(1).upper()}:/{m.group(2)}"
    if t.startswith("~"):
        t = os.path.expanduser(t).replace("\\", "/")
    return t


def classify_shard_path(path: str) -> str | None:
    """Classify a filesystem path as an engineering-journal shard kind, or ``None``.

    Requires an ``engineering-journal`` or ``engineering_journal`` path *component*
    followed later by a ``sessions`` component — not anchored to the canonical checkout
    root, so a shard under a Claude-managed worktree of the journal repo (e.g.
    ``engineering-journal/.claude/worktrees/<x>/sessions/...``) still classifies. A path
    missing that component pair (a non-journal repo, or a journal path with no
    ``sessions``) returns ``None`` regardless of its filename.
    """
    norm = path.replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return None

    journal_idx = None
    for i, part in enumerate(parts):
        if part in ("engineering-journal", "engineering_journal"):
            journal_idx = i
            break
    if journal_idx is None:
        return None
    if "sessions" not in parts[journal_idx + 1:]:
        return None

    if norm.endswith(".manifest.jsonl"):
        return "manifest"
    if len(parts) >= 2 and parts[-2] == "open-prs" and norm.endswith(".json"):
        return "open-pr"
    if len(parts) >= 2 and parts[-2] == "tiles" and norm.endswith(".json"):
        return "tile"
    return None


def extract_candidate_tokens(command: str) -> list[str]:
    """Harvest candidate shard-path tokens from a raw Bash command string, deduped
    (preserving first-seen order) and capped at ``MAX_CANDIDATES``.

    Commands longer than ``MAX_COMMAND_CHARS`` are skipped entirely (return ``[]``)
    before either regex runs. Both token regexes lead with an unbounded greedy
    character class followed by a required literal suffix — a shape that costs
    O(n^2) via `re.findall`'s per-start-position retries when the suffix never
    appears in a long run of matching characters (verified: ~10s for one regex
    against a 40,000-character run of plain word characters). Real journal-touching
    commands are always short (a handful of file paths), so this cap costs nothing
    for legitimate use while bounding the worst case to a few tens of milliseconds —
    this hook fires on every Bash call in every session, not just journal work.
    """
    if len(command) > MAX_COMMAND_CHARS:
        return []
    tokens = []
    seen = set()
    for pattern in (_MANIFEST_TOKEN_RE, _OPEN_PR_TOKEN_RE, _TILE_TOKEN_RE):
        for match in pattern.findall(command):
            if match not in seen:
                seen.add(match)
                tokens.append(match)
    return tokens[:MAX_CANDIDATES]


def extract_base_dirs(command: str, cwd: str) -> list[str]:
    """Base directories to resolve a relative shard token against, most-authoritative
    first: the payload `cwd`, then any `cd`/`git -C`/`--git-dir=` directory argument
    harvested from the command (the dominant real shape is `git -C <journal-repo> add
    sessions/...` run from a *different* project's cwd, so `cwd` alone is not enough),
    then the constant journal-repo fallback."""
    bases = []
    if cwd:
        bases.append(cwd)
    for match in _DIR_ARG_RE.finditer(command):
        raw = match.group(1)
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
            raw = raw[1:-1]
        bases.append(raw)
    bases.append(str(JOURNAL_FALLBACK))

    seen = set()
    result = []
    for b in bases:
        norm = normalize_path(b)
        if norm not in seen:
            seen.add(norm)
            result.append(norm)
    return result


def resolve_candidates(tokens: list[str], bases: list[str], isfile=os.path.isfile) -> list[str]:
    """Resolve each harvested token to an on-disk path. A token that normalizes to an
    absolute (drive-letter) path is used directly if it exists; a relative token is
    resolved against the first base directory where the joined path exists. A token
    that resolves against no base is dropped — fail-open, nothing to validate if no
    real file corresponds to it. ``isfile`` is injectable so callers can test fully
    offline."""
    resolved = []
    for raw in tokens:
        norm = normalize_path(raw)
        if re.match(r"^[A-Za-z]:/", norm):
            if isfile(norm):
                resolved.append(norm)
            continue
        for base in bases:
            candidate = normalize_path(base).rstrip("/") + "/" + norm
            if isfile(candidate):
                resolved.append(candidate)
                break
    return resolved


def candidate_paths(tool_name: str, tool_input: dict, cwd: str, isfile=os.path.isfile) -> list[str]:
    """Candidate shard paths touched by this tool call. Write/Edit: the exact
    `file_path` from the payload (existence is checked later, uniformly, in
    `collect_problems`). Bash/PowerShell: paths resolved from tokens harvested out of
    the command string (dev-env#763). Any other tool: none."""
    if tool_name in ("Write", "Edit"):
        file_path = tool_input.get("file_path", "")
        return [file_path] if file_path else []
    if tool_name in ("Bash", "PowerShell"):
        command = tool_input.get("command", "")
        if not command:
            return []
        tokens = extract_candidate_tokens(command)
        if not tokens:
            return []
        bases = extract_base_dirs(command, cwd)
        return resolve_candidates(tokens, bases, isfile)
    return []


def validate_shard_bytes(raw: bytes, kind: str, stem: str, num_from_name: int | None = None) -> list[str]:
    """Validate a shard file's raw bytes against its schema.

    ``kind`` is ``"manifest"``, ``"open-pr"``, or ``"tile"`` (from `classify_shard_path`).
    ``stem`` is the filename stem (no extension) used only for message text.
    ``num_from_name`` is the result of `_journal_shards.shard_number` against the real path
    — ``None`` means the filename stem is not a plain non-negative integer (not a valid
    numeric shard name); consulted for the two numeric kinds (``"open-pr"``, ``"tile"``) and
    ignored for ``"manifest"``, whose filename is a timestamp.

    Returns human-readable problem strings in the order found; empty when the shard is
    healthy. A decode problem (e.g. a BOM) does not short-circuit field validation — the
    text past the BOM is still checked, so both problems are reported together.
    """
    problems: list[str] = []
    text, encoding_problem = decode_shard_bytes(raw)
    if encoding_problem:
        problems.append(encoding_problem)
    if text is None:
        return problems

    # Checked before the empty/parse-failure returns below: the filename is invalid
    # regardless of whether the content is also empty or malformed, and it's the more
    # important diagnosis (every reader enumerates open-PR shards by filename) — an
    # empty-but-numeric-stem file shouldn't hide a non-numeric-stem problem or vice versa.
    if kind == "open-pr" and num_from_name is None:
        problems.append(
            f"non-numeric filename '{stem}.json' - invisible to every open-PR reader "
            "(reconcile/post-compact/compose)"
        )
    if kind == "tile" and num_from_name is None:
        problems.append(
            f"non-numeric filename '{stem}.json' - invisible to every tile reader "
            "(reconcile-pending-tiles/post-compact); the filename IS the issue key"
        )

    if not text.strip():
        problems.append("empty shard (no JSON object)")
        return problems

    if kind == "manifest":
        for lineno, entry in parse_manifest_text(text):
            if entry is None:
                problems.append(f"line {lineno}: not a JSON object")
                continue
            missing = missing_required_fields(entry)
            if missing:
                problems.append(f"missing {', '.join(missing)}")
            problems.extend(malformed_manifest_fields(entry))
        return problems

    # kind == "open-pr" or "tile" — both are a single JSON object in a <N>.json file.
    try:
        entry = json.loads(text.strip())
    except json.JSONDecodeError:
        problems.append("not a JSON object")
        return problems
    if not isinstance(entry, dict):
        problems.append("not a JSON object")
        return problems

    if kind == "tile":
        missing = missing_tile_fields(entry)
        if missing:
            problems.append(f"missing {', '.join(missing)}")
        # Presence is not enough for `cwd`: a shell/JS escaping layer can mangle a Windows
        # path into something that names no directory while the shard still parses and
        # carries all seven fields, so every other check here calls it healthy and the
        # payload is silently already lost (dev-env#904). See `malformed_tile_fields`.
        problems.extend(malformed_tile_fields(entry))
        # The filename is the authoritative issue key (ADR-118), so a disagreeing `issue`
        # field is not a cosmetic mismatch: reconcile-pending-tiles.py treats it as corrupt
        # and refuses to reconcile the shard at all, which silently exempts that tile from
        # pruning forever. Flag it at write time, where it is still one keystroke to fix.
        if num_from_name is not None and "issue" in entry and entry["issue"] != num_from_name:
            problems.append(
                f"filename stem '{stem}' does not match embedded issue={entry['issue']!r} "
                "- reconcile-pending-tiles skips this shard as corrupt"
            )
        return problems

    missing = missing_open_pr_fields(entry)
    if missing:
        problems.append(f"missing {', '.join(missing)}")
    if num_from_name is not None and "pr" in entry and entry["pr"] != num_from_name:
        problems.append(f"filename stem '{stem}' does not match embedded pr={entry['pr']!r}")
    return problems


def collect_problems(paths: list[str]) -> list[tuple[str, list[str]]]:
    """The one impure loop: classify -> exists-on-disk -> size cap -> read bytes ->
    `validate_shard_bytes`. A path that doesn't classify, doesn't exist, or exceeds the
    size cap is silently skipped (fail-open) rather than reported as a problem."""
    results: list[tuple[str, list[str]]] = []
    seen: set[str] = set()
    for path in paths:
        if path in seen:
            continue
        seen.add(path)

        kind = classify_shard_path(path)
        if kind is None:
            continue
        if not os.path.isfile(path):
            continue
        try:
            if os.path.getsize(path) > MAX_SHARD_BYTES:
                continue
            with open(path, "rb") as f:
                raw = f.read()
        except OSError:
            continue

        stem = Path(path).stem
        num_from_name = shard_number(Path(path)) if kind in ("open-pr", "tile") else None
        problems = validate_shard_bytes(raw, kind, stem, num_from_name)
        if problems:
            results.append((path, problems))
    return results


def format_advisory(problems: list[tuple[str, list[str]]]) -> str:
    """Build the exit-2 advisory text. Aggregates every file's problems into one
    message; caps the number of files shown (further files are summarized by count, not
    silently dropped) so a pathological batch write can't produce unbounded stderr."""
    # dev-env#907's own /review: candidate_paths' Bash harvest matches a shard merely
    # *referenced* by a command (e.g. the ADR-118 Amendment 5 anomaly-restore `git checkout`
    # recipe), not just one this session wrote -- and stub/task_id now match roughly 60% of
    # all existing tile shards (measured live at fix time), where cwd's equivalent check ever
    # matched only 3 shards, all long since fixed. "The write already happened, fix it now"
    # is a safe assumption at that rarity; it stops being one once a routine command merely
    # naming an old shard can trigger it. The caveat below is scoped to stub/task_id
    # specifically -- cwd/BOM/missing-field problems stay rare enough that the original,
    # more confident framing remains accurate for them.
    has_legacy_class = any(
        p.startswith("stub:") or p.startswith("task_id:")
        for _, file_problems in problems
        for p in file_problems
    )
    lines = [
        "[journal-shard] Journal shard file(s) violate the required-field schema "
        "(written or referenced by the last tool call):",
    ]
    shown = problems[:MAX_FILES_SHOWN]
    for path, file_problems in shown:
        lines.append(f"  - {path}: {'; '.join(file_problems)}")
    remaining = len(problems) - len(shown)
    if remaining > 0:
        noun = "file" if remaining == 1 else "files"
        lines.append(f"  ... and {remaining} more {noun} with problems (not shown)")
    lines.append(
        "Fix each file now, in this session - the write already happened; "
        "this notice does not block."
    )
    if has_legacy_class:
        lines.append(
            "A `stub`/`task_id` problem above may be PRE-EXISTING data this command only "
            "referenced (e.g. a restore naming an old shard), not necessarily written by "
            "this session -- dev-env#1064 tracks the bulk historical sweep. Fix it now only "
            "if this session's own write introduced it."
        )
    lines.append(
        '  manifest schema: {"stub":"sessions/<project>/YYYY-MM-DD_HHMMSS.stub.md",'
        '"topic":"<H2>","tokens":{"input":N,"output":N,"cost":N},'
        '"prs_opened":[],"prs_closed":[]}'
    )
    lines.append(
        '  open-pr schema:  {"pr":N,"url":"https://github.com/<owner>/<repo>/pull/N",'
        '"topic":"<H2>","stub":"YYYY-MM-DD_HHMMSS.stub.md","opened":"YYYY-MM-DD"}'
    )
    lines.append(
        '  tile schema:     {"issue":N,"url":"https://github.com/<owner>/<repo>/issues/N",'
        '"title":"<chip label>","tldr":"<tooltip>","prompt":"<full tile prompt>",'
        '"cwd":"C:/Users/brown/Git/<target-repo>","spawned":"YYYY-MM-DD"}  '
        '(stub optional, must start with "sessions/<project>/"; no task_id key)'
    )
    lines.append(
        "Rewrite the shard with the Write tool - never echo/a shell redirect/heredoc/serializer "
        "script, mechanically blocked for this path shape by pre-tool-use-journal-shell-write-guard.py "
        "(ADR-129). `prompt` is free prose, so interpolating it into a command line corrupts the "
        "shard or escapes into the shell; the Write tool's content parameter crosses no shell or "
        "string-literal boundary at all."
    )
    lines.append(
        "Write `cwd` with FORWARD slashes (C:/Users/.../repo) regardless: historically, a backslash "
        "path crossing a double-quoted `node -e` string literal silently became "
        "C:Users<U+0008>rown... (dev-env#904) -- a defense-in-depth pin now, not the primary fix, "
        "since the Write tool has removed the shell/serializer-string-literal mechanism that caused it."
    )
    if has_legacy_class:
        # Gated, unlike the other guidance paragraphs above: ADR-081 has picked up one more
        # ungated paragraph with each amendment, and the per-field guidance is now a
        # meaningful fraction of an advisory whose only value is the reader acting on it. A
        # manifest shard missing `topic` has no reason to also ship the tile stub/task_id
        # rules; print them only when a reported problem is actually one of these two.
        lines.append(
            "A tile shard's `stub` (dev-env#907, ADR-118) must be project-qualified "
            "(sessions/<project>/YYYY-MM-DD_HHMMSS.stub.md) if present at all -- a bare filename is the "
            "open-PR shard's convention, not a tile's, and does not resolve because a tile is filed under "
            "its target project, which may differ from the spawning session's own. Never write a "
            "`task_id` into a tile shard: a chip ID is dead after an app restart (ADR-118), so persisting "
            "one saves a value that is worthless precisely when the shard is needed."
        )
    lines.append(
        "A manifest re-created after a compose consumed the original must carry the "
        "FULL field set, not just the updated field."
    )
    lines.append(
        "Rewrite BOM'd files as UTF-8 without BOM. Schemas: docs/REFERENCE.md -> "
        "Engineering Journal Internals (dev-env ADR-081)."
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Duplicate tile shard across branches (dev-env#1554, ADR-118 Amendment 9)
# ---------------------------------------------------------------------------

# The Write hook's own timeout is 30 s (settings.shared.json; the floor for a hook that
# imports _winsubp). The git calls share a 20 s budget. Measured under load on ANGSTROM-B
# (2026-12-11): one local git call took 1-12 s, so a tighter budget would fail open whenever
# the machine is busy. The fetch is waited on for at most 8 s of it and is never killed (see
# `_start_fetch`); after that wait the lookup reads whatever refs are already fetched. If the
# budget runs out anyway the check gives no advisory, which is accepted (ADR-118 Amendment 9).
TOTAL_BUDGET_S = 20.0
FETCH_WAIT_S = 8.0
MAX_DRAFT_REFS = 30
_GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}


def tile_repo_and_relpath(path: str) -> tuple[str, str] | None:
    """Split a tile shard path into (journal repo root, ``sessions/<project>/tiles/<N>.json``).
    The root is everything before the first ``sessions`` component after the journal
    component, so a Claude-managed journal worktree resolves to the worktree."""
    norm = path.replace("\\", "/")
    parts = norm.split("/")
    seen_journal = False
    for i, part in enumerate(parts):
        if part in ("engineering-journal", "engineering_journal"):
            seen_journal = True
        elif seen_journal and part == "sessions":
            root = "/".join(parts[:i])
            rel = "/".join(parts[i:])
            return (root, rel) if root and rel else None
    return None


def is_journal_checkout(root: str) -> bool:
    """True only for the journal canonical (``JOURNAL_FALLBACK``) or one of its Claude
    worktrees. Git runs nowhere else: a folder that merely happens to be named
    ``engineering-journal`` (an extracted archive, a scratch copy) could carry a git config
    that runs commands on fetch, or sit inside an unrelated repo whose refs a fetch would
    overwrite."""
    canon = normalize_path(str(JOURNAL_FALLBACK)).rstrip("/").lower()
    r = normalize_path(root).rstrip("/").lower()
    return r == canon or r.startswith(canon + "/.claude/worktrees/")


def _git(repo: str, args: list[str], timeout: float, stdin: bytes | None = None):
    """Run a local git command in ``repo``; return CompletedProcess or ``None`` on any
    failure to run. Only for commands that start no helper process (not fetch): on
    Windows, a timed-out ``subprocess.run`` waits on its pipes, which a surviving helper
    would hold open."""
    env = dict(os.environ)
    env.update(_GIT_ENV)
    try:
        return subprocess.run(
            ["git", "-C", repo, *args], input=stdin, capture_output=True,
            timeout=timeout, env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _start_fetch(repo: str):
    """Start a fetch of origin's ``main`` and ``draft/*`` into remote-tracking refs and
    return the process, or ``None`` if it can't start. No pipes (so waiting can't block on
    a helper process that outlives git), no FETCH_HEAD, no prompt, no auto-gc, ``--prune``
    so deleted draft branches leave no stale ref. The caller waits a bounded time and never
    kills it: killing git mid-update can leave a ``*.lock`` file that breaks every later
    fetch in the shared journal checkout, so a slow fetch finishes on its own."""
    env = dict(os.environ)
    env.update(_GIT_ENV)
    try:
        return subprocess.Popen(
            ["git", "-C", repo, "-c", "gc.auto=0", "-c", "maintenance.auto=false",
             "fetch", "--quiet", "--prune", "--no-write-fetch-head", "origin",
             "+refs/heads/main:refs/remotes/origin/main",
             "+refs/heads/draft/*:refs/remotes/origin/draft/*"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def parse_cat_file_batch(out: bytes, names: list[str]) -> dict[str, tuple[str, bytes]]:
    """Parse ``git cat-file --batch`` output for ``names`` (one request each, in order).
    Returns ``{name: (blob_sha, content)}`` for the names that exist as blobs. Stops at
    the first malformed header rather than guessing."""
    found: dict[str, tuple[str, bytes]] = {}
    pos = 0
    for name in names:
        nl = out.find(b"\n", pos)
        if nl < 0:
            break
        header = out[pos:nl].decode("utf-8", "replace").split()
        pos = nl + 1
        if len(header) == 3 and header[1] == "blob" and header[2].isdigit():
            size = int(header[2])
            found[name] = (header[0], out[pos:pos + size])
            pos += size + 1  # content is followed by a newline
        elif len(header) >= 2 and header[-1] in ("missing", "ambiguous"):
            continue
        elif len(header) == 3 and header[2].isdigit():
            pos += int(header[2]) + 1  # a non-blob object: skip its content
        else:
            break
    return found


def find_existing_tile_shards(path: str) -> list[tuple[list[str], str, str]] | None:
    """Look for a tile shard at the same repo-relative path on ``origin/main`` and the
    newest ``origin/draft/*`` branches not yet merged into it (a merged draft's shards are
    whatever main now holds). Returns ``[(refs, spawned, title), ...]``, one entry per
    distinct blob, or ``None`` when git can't answer or the path is not in the journal
    checkout (fail open).

    Fetches first because the writing checkout usually hasn't fetched other days' draft
    branches; a fetch still running after ``FETCH_WAIT_S`` is left to finish, and the
    lookup reads the refs already present."""
    split = tile_repo_and_relpath(path)
    if split is None or not is_journal_checkout(split[0]):
        return None
    repo, rel = split
    deadline = time.monotonic() + TOTAL_BUDGET_S

    def remaining() -> float:
        return max(0.1, deadline - time.monotonic())

    fetch = _start_fetch(repo)
    if fetch is not None:
        try:
            fetch.wait(timeout=min(FETCH_WAIT_S, remaining()))
        except subprocess.TimeoutExpired:
            pass  # left running on purpose; see _start_fetch
    main_ref = "refs/remotes/origin/main"
    listed = _git(repo, ["for-each-ref", "--sort=-committerdate", f"--count={MAX_DRAFT_REFS}",
                         f"--no-merged={main_ref}", "--format=%(refname)",
                         "refs/remotes/origin/draft/"], remaining())
    if listed is None or listed.returncode != 0:
        return None
    # Full ref names, so a local branch named like "origin/main" can't shadow the remote one.
    refs = [main_ref] + [r for r in listed.stdout.decode("utf-8", "replace").split() if r]
    names = [f"{ref}:{rel}" for ref in refs]
    batch = _git(repo, ["cat-file", "--batch"], remaining(),
                 stdin=("\n".join(names) + "\n").encode("utf-8"))
    if batch is None or batch.returncode != 0:
        return None
    found = parse_cat_file_batch(batch.stdout, names)
    by_blob: dict[str, tuple[list[str], str, str]] = {}
    for ref, name in zip(refs, names):
        if name not in found:
            continue
        sha, content = found[name]
        if sha not in by_blob:
            spawned, title = "?", "?"
            try:
                entry = json.loads(content.decode("utf-8-sig"))
                if isinstance(entry, dict):
                    spawned = str(entry.get("spawned", "?"))
                    title = str(entry.get("title", "?"))
            except (ValueError, UnicodeDecodeError):
                pass
            by_blob[sha] = ([], spawned, title)
        by_blob[sha][0].append(ref.removeprefix("refs/remotes/"))
    return list(by_blob.values())


def format_duplicate_advisory(path: str, existing: list[tuple[list[str], str, str]]) -> str:
    """The exit-2 advisory for a tile shard created where another branch already has one."""
    lines = [
        f"[journal-shard] {path} was just created, but this issue already has a tile shard "
        "on another branch:",
    ]
    for refs, spawned, title in existing:
        where = (f"on {refs[0]}" if len(refs) == 1
                 else f"one shard, on {' and '.join(refs)}")
        lines.append(f'  - spawned {_plain(spawned)}, "{_plain(title)}" -- {where}')
    lines += [
        "One issue should have one tile: two shards mean two cards. At compose the shard with "
        "the later `spawned` date is kept and the other's prompt is dropped (ADR-118 "
        "Amendment 7), so no shard needs deleting from another branch.",
        "  - If the existing tile still stands: delete the file you just wrote, and withdraw "
        "the card you just proposed (dismiss_task with its task_id).",
        "  - If yours replaces it: keep your file, and tell the user the older card for this "
        "issue is out of date so they can dismiss it. A card another session proposed is not "
        "yours to dismiss, and it may already have expired (cards last 7 days).",
        "Notice only: nothing was blocked.",
    ]
    return "\n".join(lines)


_PUNCT = str.maketrans({"\N{EM DASH}": "-", "\N{EN DASH}": "-",
                        "\N{LEFT SINGLE QUOTATION MARK}": "'",
                        "\N{RIGHT SINGLE QUOTATION MARK}": "'",
                        "\N{LEFT DOUBLE QUOTATION MARK}": '"',
                        "\N{RIGHT DOUBLE QUOTATION MARK}": '"'})


def _plain(text: str) -> str:
    """ASCII for a cp1252 stderr: common punctuation mapped to its ASCII form, anything
    else non-ASCII shown as '?', so a title neither crashes the hook nor prints an escape."""
    return text.translate(_PUNCT).encode("ascii", "replace").decode("ascii")


def duplicate_tile_check(tool_name: str, tool_input: dict, tool_response) -> str | None:
    """Advisory text when a Write *created* a tile shard that another branch already has,
    else ``None``. Runs only when the Write's result says ``type: "create"``: an
    ``"update"`` overwrote a file the session had read (the Write tool requires that), so it
    is deliberate, and a result of any other shape is treated as "don't know", which gives
    no advisory."""
    if tool_name != "Write":
        return None
    if not isinstance(tool_response, dict) or tool_response.get("type") != "create":
        return None
    path = tool_input.get("file_path", "")
    if not path or classify_shard_path(path) != "tile":
        return None
    existing = find_existing_tile_shards(path)
    if not existing:
        return None
    return format_duplicate_advisory(path, existing)


def main() -> None:
    _hookutil.record_heartbeat("journal-shard-write-advisory")
    raw_stdin = sys.stdin.read().strip()
    if not raw_stdin:
        sys.exit(0)
    try:
        data = json.loads(raw_stdin)
    except json.JSONDecodeError:
        sys.exit(0)

    tool_name = data.get("tool_name", "")
    if tool_name not in ("Write", "Edit", "Bash", "PowerShell"):
        sys.exit(0)

    tool_input = data.get("tool_input", {}) or {}
    if not isinstance(tool_input, dict):
        # PostToolUse always sends tool_input as an object; guard explicitly
        # rather than relying on the outer safe-exit guard to catch the
        # AttributeError a non-dict payload would otherwise raise.
        sys.exit(0)
    cwd = data.get("cwd", "") or ""

    paths = candidate_paths(tool_name, tool_input, cwd)
    if not paths:
        sys.exit(0)

    messages = []
    problems = collect_problems(paths)
    if problems:
        messages.append(format_advisory(problems))
    try:
        duplicate = duplicate_tile_check(tool_name, tool_input, data.get("tool_response"))
    except Exception:  # fail open: the schema advisory above must still print
        duplicate = None
    if duplicate:
        messages.append(duplicate)
    if messages:
        print("\n\n".join(messages), file=sys.stderr)
        sys.exit(2)
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # safe-exit guard: never block or crash a Write/Edit/Bash
        sys.exit(0)
