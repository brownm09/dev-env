#!/usr/bin/env python3
"""Claude Code PreToolUse hook — All-Findings Merge Gate enforcement (ADR-028/ADR-039).

Detects `gh pr merge` in a Bash command and blocks the merge when the PR has a
`/review` comment reporting unresolved findings and the PR body does not record
their disposition. This converts ADR-028 ("all findings — blocking and
non-blocking — must be addressed before merge") from a prose rule into a
mechanical gate, so a session cannot silently merge while leaving findings
"as-is".

How it decides (mechanical, not a content judgment):
  1. Find the merge target PR (positional ref / --repo, else current branch).
  2. `gh pr view --json comments,body`.
  3. Among comments the user's own account wrote (`viewerDidAuthor`, dev-env#1464: on a public
     repo anyone can comment, so a stranger's clean marker must not clear a real review), take
     the LAST one carrying the machine marker the /review skill emits:
         <!-- review-findings: blocking=N non_blocking=M -->
     When GitHub refuses to say which account `gh` runs as (`viewerUnknown`, over REST), every
     comment's marker counts and the one with the most findings decides, so nobody can hide one.
  4. If no such marker → exit 0 (PR not reviewed by /review; out of scope here).
     If N+M == 0 → exit 0 (clean review).
     If N+M > 0 and the PR body records a disposition (a "Review findings
     disposition" section, or a <!-- findings-disposed --> sentinel) → exit 0.
     Otherwise → exit 2 (BLOCK) with the counts and the fix-or-file instruction.

Also runs the design sign-off check (ADR-170, `_signoff_gate.decide`) on the same read: a PR whose
body says `Required: yes` under `## Design sign-off` is blocked until the user's readout for the head
commit has its Approve merge box ticked. Both checks report in one block when both fail. One process
and one fetch serve both, since every shell call starts each wired hook (dev-env#851).

Merges covered: a top-level `gh pr merge`, and the REST merge fallback
`gh api -X PUT repos/<o>/<r>/pulls/<N>/merge` (`is_rest_merge_command`, dev-env#986), which is read
over REST; one whose PR number is a variable is blocked with the fix (write the number), since the
hook can't tell which PR it merges (dev-env#1465), and so is a command holding two merges, since
only one PR is read (dev-env#1474). A merge inside `( ... )` or an `if` block, or after a background
`&`, counts (dev-env#1468, #1474). A top-level `cd <path>` before the merge is followed (`_merge_dir`, over the shared
`_hookio.resolve_merge_dir`, Git Bash `~` and `/c/` forms included). When the merge names no repo
(no PR URL, `--repo`/`-R`, `GH_REPO=`, or literal REST owner/repo) and follows a `cd` the hook
can't resolve, the merge is blocked with the fix (name the PR by URL): reading the session repo
instead could check an unrelated PR with the same number.
A failed `gh pr view` is retried over REST before the gate gives up, since GraphQL exhaustion is
the routine failure; a timed-out one isn't, and the whole read ends within READ_BUDGET_SECONDS,
under the hook's 30 s timeout.

Design limitation (documented in ADR-039): the gate verifies that a conscious
disposition step happened, not that each individual finding was genuinely fixed
or filed. It removes the silent-merge autopilot; it is not a proof of closure.

Fails OPEN: any error resolving or fetching the PR exits 0 with an advisory
systemMessage, so a transient `gh`/network problem never wedges a legitimate
merge. The gate is one layer; CLAUDE.md and the reviewer remain responsible.

Also fails OPEN on a malformed payload (dev-env#1031/#1032): a non-dict top-level
`data`, or a present-but-non-dict `tool_input` (dev-env#1028's payload shape),
exits 0 via `read_command`'s "never raises" contract rather than crashing into
the `except Exception: sys.exit(0)` safe-exit guard below. Unlike the gh/network
case above, this is a documented, accepted residual gap, not a design choice with
an easy alternative: once `tool_input` is destroyed there is no way to recover
merge intent (this hook runs *before* the command executes, so there is no
`tool_response` to fall back on the way `usage-snapshot.py`'s PostToolUse hook
can) — see the inline comment at `command = read_command(data)` in `main()` and
ADR-050 Amendment 27 for the full reasoning, including why failing CLOSED here
instead was considered and rejected.

Also warns, without blocking, when the body says it doesn't close an issue in a form GitHub reads as
closing it (dev-env#1300, `_closing_negation.py`). It lives here because this is the last read of the
body before merge, so an edit made after the PR opened is covered, and it needs no extra `gh` call.

Merge detection is `_hookio.is_pr_merge_command` (dev-env#1168), the predicate
every merge hook shares: top-level statements only, so a `gh pr merge` mentioned
inside a heredoc body or `$()` subshell (dev-env#499) never pays this hook's live
`gh pr view` call.

`_parse_merge_target`, `_MARKER_RE`, `_DISPOSED_RE`, `_fetch_pr_json`, `_merge_dir`,
`_own_comments`, `UNRESOLVED_DIR` and `unresolved_dir_message` are also imported by `pre-auto-merge-checkpoint-gate.py` (ADR-083) via a dynamic
`importlib.util.spec_from_file_location` load, despite their leading underscore —
do not rename, remove, or change the signature/regex-group shape of any of these
without updating that file too.

Also fires for the PowerShell tool (dev-env#620): registered under both the
Bash and PowerShell PreToolUse matchers in settings.json, since PowerShell is
an equally sanctioned way to run `gh pr merge` in this environment.

Stdin JSON shape (PreToolUse): {"tool_name":"Bash" (or "PowerShell"),"tool_input":{"command":...},"cwd":...}

Exit 2 — block the merge (stderr shown to Claude).
Exit 0 — allow (clean review, no review marker, disposition present, or hook error).
"""
import _winsubp  # noqa: F401  -- suppress console windows on Windows
import _gh_rest
import json
import os
import re
import subprocess
import sys
import time

from _closing_negation import accidental_closes
import _hookout
from _hookio import (
    BACKGROUND_AMP_RE,
    GH_PR_MERGE,
    is_merge_help_only,
    is_pr_merge_command,
    is_rest_merge_command,
    load_hook_input,
    mask_quoted_spans,
    read_command,
    read_cwd,
    resolve_merge_dir,
    rest_merge_endpoints,
    rest_merge_pr_number,
    SHELL_TOOLS,
    split_top_level,
    strip_line_continuations,
    UNRESOLVED_DIR,
)
import _hookutil
from _repo_target import repo_from_gh_repo_prefix, repo_from_rest_merge_path
import _signoff_gate

_MARKER_RE = re.compile(
    r"<!--\s*review-findings:\s*blocking\s*=\s*(\d+)\s+non_blocking\s*=\s*(\d+)\s*-->"
)
# A recorded disposition in the PR body: the sentinel comment, or a heading/line
# mentioning "findings disposition" / "findings-disposed" (case-insensitive).
_DISPOSED_RE = re.compile(r"findings[\s\-]dispos", re.IGNORECASE)

# Flags to `gh pr merge` that consume the following token as their value.
_VALUE_FLAGS = {"--repo", "-R", "-b", "--body", "-F", "--body-file", "-t", "--subject",
                "--match-head-commit", "-A", "--author-email"}


def _parse_merge_target(command):
    """Return (ref, repo) parsed from the `gh pr merge ...` invocation.

    ref is the positional PR number/URL/branch, or None (→ current branch).
    repo is the --repo/-R value (`-Ro/r` included), else a `GH_REPO=` prefix's value, or None.

    Tokenizes a `mask_quoted_spans`-masked copy of the tail (dev-env#634, ADR-050
    Amendment 17), not the raw text: a naive `.split()` over unmasked text treats
    a --subject/--body value like `"see -R other/repo for context"` as several
    separate whitespace tokens, so the decoy `-R` and `other/repo` inside it are
    indistinguishable from a real `--repo`/`-R` flag followed by its value
    (dev-env#626's own hijack, reached here via whitespace tokenization instead
    of an unanchored regex match). Masking first collapses the entire quoted
    span into a single contiguous run of `#` (no internal whitespace survives to
    split on), so it becomes exactly one token -- consumed whole as `--subject`'s
    own value by the `_VALUE_FLAGS` handling below, never mistaken for a
    fresh flag.

    The tail's own END boundary (the "stop at a shell separator" split below)
    is ALSO bounded against a `mask_quoted_spans`-masked copy first (dev-env#660,
    ADR-050 Amendment 20) -- Amendment 17 fixed the WITHIN-boundary tokenization
    hijack above but left this boundary-finding step itself searching raw,
    unmasked text. A `&&`/`||`/`;`/`\n` that only appears inside a quoted
    --subject/--body value (e.g. `--subject "part1 && part2" --repo o/r`) was
    mistaken for the real end of the invocation, silently dropping a REAL
    trailing flag like `--repo` that comes after it -- confirmed live, not
    speculative: `_parse_merge_target('gh pr merge 42 --subject "a && b" --repo
    o/r')` returned `('42', None)`, losing the repo entirely. Opposite failure
    direction from Amendment 17's decoy-hijack (a fake flag being matched) --
    here a REAL flag is silently lost. mask_quoted_spans is length-preserving,
    so the masked split's length slices the correct, UNMASKED prefix back out
    of the real tail before the (unchanged) tokenization step above runs.
    """
    # Found on a masked copy, so `echo "gh pr merge 99"; gh pr merge 5` reads 5, not 99.
    m = re.search(GH_PR_MERGE + r"(.*)", mask_quoted_spans(command), re.DOTALL | re.IGNORECASE)
    if not m:
        return None, None
    tail = strip_line_continuations(command[m.start(1):])  # join line-continuations (dev-env#831)
    # Stop at a shell separator, or the `)` closing a subshell, so we don't swallow a chained command.
    boundary = len(re.split(r"&&|\|\||;|\n|\)|" + BACKGROUND_AMP_RE.pattern, mask_quoted_spans(tail))[0])
    tail = tail[:boundary]
    # Token boundaries from the masked copy, so a quoted value is one token; text from the real
    # tail with its quotes removed, so `"$N"` reads as `$N` and `--repo "o/r"` as `o/r`.
    tokens = [tail[t.start():t.end()].replace('"', "").replace("'", "")
              for t in re.finditer(r"\S+", mask_quoted_spans(tail))]
    # `GH_REPO=o/r gh pr merge 5` names the repo too; gh lets `--repo` override it (dev-env#1468).
    ref, repo = None, repo_from_gh_repo_prefix(command)
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.startswith("--repo=") or tok.startswith("-R="):
            repo = tok.split("=", 1)[1]
            i += 1
            continue
        if tok.startswith("-R") and len(tok) > 2:  # the attached form, `-Ro/r`
            repo = tok[2:]
            i += 1
            continue
        if tok in ("--repo", "-R") and i + 1 < len(tokens):
            repo = tokens[i + 1]
            i += 2
            continue
        if tok in _VALUE_FLAGS and i + 1 < len(tokens):
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        if ref is None:
            ref = tok
        i += 1
    return ref, repo


def _advisory(msg):
    print(json.dumps({"systemMessage": msg}))
    sys.exit(0)


# Seconds the PR read may take in all, under the 30 s hook timeout in settings.shared.json, leaving
# room for interpreter start-up and the decision.
READ_BUDGET_SECONDS = 24


_PR_URL_REF_RE = re.compile(r"github\.com/[^/\s]+/[^/\s]+/pull/\d+")


def _names_its_repo(command, rest_merge):
    """True when the merge names its repo (a PR URL, `--repo`, or a REST path with a literal
    owner/repo), so the directory it runs in doesn't decide which PR is merged."""
    if rest_merge:
        endpoints = rest_merge_endpoints(command)
        return bool(endpoints) and repo_from_rest_merge_path(endpoints[0]) is not None
    ref, repo = _parse_merge_target(command)
    return bool(repo) or bool(ref and _PR_URL_REF_RE.search(ref))


def _merge_dir(command, session_cwd, rest_merge):
    """The directory the merge runs in: `cd <repo> && gh pr merge 5` merges <repo>'s PR 5.

    When the merge names its repo, the directory doesn't matter and the session directory is
    returned. Otherwise the shared `_hookio.resolve_merge_dir` follows the directory changes before
    it, returning UNRESOLVED_DIR for one it can't follow: reading the session repo instead could
    check an unrelated PR with the same number.
    """
    if _names_its_repo(command, rest_merge):
        return session_cwd
    is_merge = is_rest_merge_command if rest_merge else is_pr_merge_command
    return resolve_merge_dir(command, session_cwd, is_merge)


def unresolved_dir_message():
    """Block text for UNRESOLVED_DIR, shared with the `--auto` gate."""
    return (
        "[merge-gate] BLOCKED: this merge runs after a directory change this hook can't follow (a "
        "variable, `cd -`, `popd`, a path it can't find, a `cd` that may not run, after `||` or "
        "inside `if`/`while`/`for`, or a form it doesn't parse), and it doesn't name its repo, "
        "so the hook can't tell which PR it merges or check its /review findings (ADR-028) and "
        "design sign-off (ADR-170).\n\n"
        "To proceed: name the PR by URL, `gh pr merge https://github.com/<owner>/<repo>/pull/<N> "
        "...`, or add `--repo <owner>/<repo>`. Then re-run the merge."
    )


# A REST merge endpoint the gate can read: a literal PR number and a literal repo, or gh's own
# `{owner}/{repo}` placeholders, which name the current directory's repo (dev-env#1465).
_READABLE_REST_ENDPOINT_RE = re.compile(
    r"^/?repos/(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+|\{owner\}/\{repo\})/pulls/\d+/merge/?(?:[?#]\S*)?$")
# A Bash or PowerShell variable or substitution in a `gh pr merge` PR number or repo. Not `%`:
# neither shell expands cmd.exe's `%N%`, and a branch name may contain one.
_VARIABLE_RE = re.compile(r"[$`]")


def unreadable_target_message():
    """Block text for a merge whose PR number or repo is a variable or command substitution, or a
    command holding more than one merge."""
    return (
        "[merge-gate] BLOCKED: this merge gives its PR number or repo as a variable or command "
        "substitution (`$N`, `$(...)`), or as a REST path not of the form "
        "`repos/<owner>/<repo>/pulls/<N>/merge`, which this hook can't read, or the command holds "
        "more than one merge, of which this hook checks one, so it can't tell which PR it merges "
        "or check its /review findings (ADR-028) and design sign-off (ADR-170).\n\n"
        "To proceed: write them literally, `gh pr merge <N> --repo <owner>/<repo> ...` or "
        "`gh api -X PUT repos/<owner>/<repo>/pulls/<N>/merge ...`, one merge per command, and "
        "re-run the merge."
    )


def _fetch_pr_json(view_cmd, cwd, rest=False):
    """Return the PR's JSON dict, or None on any failure (→ fail open).

    Reads with `gh pr view` (GraphQL), and retries over REST (`_gh_rest`) when that fails, since
    GraphQL is the budget sessions exhaust while REST stays healthy. `rest=True` (a REST merge,
    the GraphQL-outage fallback) and cloud sessions go straight to REST.

    Test seam: when MERGE_GATE_TEST_JSON is set it bypasses `gh` entirely —
    the value "FAIL" simulates a gh error; any other value is read as a path to
    a JSON file. Never set in production; lets the behavioral self-test exercise
    every decision path without a cross-platform `gh` stub.
    """
    seam = os.environ.get("MERGE_GATE_TEST_JSON")
    if seam is not None:
        if seam == "FAIL":
            return None
        try:
            with open(seam, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None
    # The whole read, retry included, must end before the hook's 30 s timeout: a killed hook is a
    # non-blocking error, so the merge would go ahead without this gate's message, and the
    # `--auto` gate, which reuses this read and fails closed, would fail open.
    deadline = time.monotonic() + READ_BUDGET_SECONDS
    if rest or _gh_rest.is_cloud():
        # gh pr is rejected in cloud (dev-env#1410)
        return _gh_rest.pr_view_from_cmd(view_cmd, cwd, deadline=deadline)
    try:
        result = subprocess.run(
            view_cmd, capture_output=True, text=True, cwd=cwd, timeout=20
        )
        if result.returncode == 0:
            return json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        return None  # GitHub is slow, not refusing: a retry would only run out the clock
    except Exception:
        pass
    return _gh_rest.pr_view_from_cmd(view_cmd, cwd, deadline=deadline)


def main() -> None:
    _hookutil.record_heartbeat("pre-merge-findings-gate")
    data = load_hook_input(SHELL_TOOLS)
    if data is None:
        sys.exit(0)
    # dev-env#1031: read_command() never raises on a present-but-non-dict
    # tool_input (dev-env#1028's payload shape) -- the pre-fix
    # `data.get("tool_input", {}).get("command", "")` chain crashed here,
    # silently converted by the outer `except Exception: sys.exit(0)` guard
    # into "gate passed" for what could have been a genuine `gh pr merge`.
    #
    # Migrating to read_command() makes that exit deterministic and testable
    # instead of an accident of exception propagation, but does NOT by
    # itself recover merge-intent detection for a genuinely-destroyed
    # command: a malformed tool_input still yields command="", which
    # is_pr_merge_command("") correctly (if unhelpfully) classifies as "not a
    # merge" -- the same fail-open OUTCOME as the pre-fix crash, just reached
    # via explicit business logic. Unlike usage-snapshot.py's PostToolUse
    # hook (which has tool_response.stdout/stderr as an independent
    # post-execution confirmation signal even when tool_input is destroyed),
    # this is a PreToolUse hook: the command has not run yet, so there is no
    # alternative signal to fall back on once its own text is gone. Widening
    # this gate to fail CLOSED on any malformed-tool_input Bash/PowerShell
    # call was considered and rejected: without readable command text there
    # is no way to scope a block to merge commands specifically, so failing
    # closed here would block ALL Bash/PowerShell calls on the same rare
    # payload glitch -- a materially worse regression than the narrow,
    # documented gap this leaves open. Accepted, documented residual gap.
    command = read_command(data)
    rest_merge = is_rest_merge_command(command, any_number=True)
    if not rest_merge and not is_pr_merge_command(command):
        sys.exit(0)
    # `gh pr merge --help` (or any other non-mutating gh pr merge invocation)
    # can categorically never attempt a real merge, so it must never be
    # evaluated against — or blocked on — an unrelated PR's review findings
    # (dev-env#557).
    if not rest_merge and is_merge_help_only(command):
        sys.exit(0)
    # One PR is read below, so a command with two merges would merge the other unchecked
    # (dev-env#1474).
    merges = len(rest_merge_endpoints(command)) + sum(
        1 for seg in split_top_level(command) if is_pr_merge_command(seg) and not is_merge_help_only(seg))
    if merges > 1:
        _hookout.emit_block(unreadable_target_message())
    if rest_merge:
        # The documented REST merge (`gh api -X PUT repos/<o>/<r>/pulls/<N>/merge`, dev-env#986),
        # used when GraphQL is exhausted, so read the PR over REST too.
        endpoints = rest_merge_endpoints(command)
        # No endpoint parsed: a merge path outside quotes in a form the parser doesn't follow.
        if not endpoints or not all(_READABLE_REST_ENDPOINT_RE.match(e) for e in endpoints):
            _hookout.emit_block(unreadable_target_message())
        ref, repo = str(rest_merge_pr_number(endpoints[0])), repo_from_rest_merge_path(endpoints[0])
    else:
        ref, repo = _parse_merge_target(command)
        if any(v and _VARIABLE_RE.search(v) for v in (ref, repo)):
            _hookout.emit_block(unreadable_target_message())

    cwd = _merge_dir(command, read_cwd(data) or None, rest_merge)
    if cwd is UNRESOLVED_DIR:
        _hookout.emit_block(unresolved_dir_message())

    view_cmd = ["gh", "pr", "view"]
    if ref:
        view_cmd.append(ref)
    if repo:
        view_cmd += ["--repo", repo]
    view_cmd += ["--json", "comments,body,number,url,headRefOid,labels"]

    pr = _fetch_pr_json(view_cmd, cwd, rest=rest_merge)
    if pr is None:
        _advisory("[merge-gate] Could not read the PR (gh/network error or unparseable "
                  "output). Merge allowed — manually confirm all /review findings are "
                  "fixed-or-filed per ADR-028, and, if its body says `Required: yes` under "
                  "Design sign-off, that the user signed off (ADR-170).")

    body = pr.get("body", "") or ""
    notes = []
    # Report-only until calibrated (dev-env#1300). A block below shows only stderr, and the next
    # merge attempt repeats this.
    accidental = accidental_closes(body, repo or "/".join((pr.get("url") or "").split("/")[3:5]))
    if accidental:
        notes.append(
            f"[merge-gate] The PR body says it doesn't close {', '.join(accidental)}, but GitHub honors a closing "
            f"keyword wherever it appears, and this merge is going ahead, so it will close. If the issue "
            f"should stay open, reopen it after the merge."
        )

    blocks = []
    findings = _findings_block(pr, ref)
    if findings:
        blocks.append(findings)
    # Design sign-off (ADR-170), on the same read. Its own failure allows, with a note.
    try:
        allow, reason = _signoff_gate.decide(pr)
        url = pr.get("url") or ref or "this PR"
        if not allow:
            blocks.append(_signoff_gate.block_message(url, reason))
        elif reason == _signoff_gate.PENDING_REASON and blocks:
            blocks.append(_signoff_gate.stale_pending_message(url))
    except Exception as exc:
        notes.append(f"[signoff-gate] Internal error ({type(exc).__name__}); merge not checked for "
                     f"design sign-off. Confirm the user signed off if the body says `Required: yes`.")

    if notes:
        print(json.dumps({"systemMessage": "\n\n".join(notes)}))
    if blocks:
        _hookout.emit_block("\n\n---\n\n".join(blocks))
    sys.exit(0)


def _own_comments(pr):
    """The PR's comments written by the account `gh` runs as, which is the user's (dev-env#1464).

    On a public repo anyone can comment, so only these may carry a marker the merge gates trust.
    `viewerDidAuthor` comes from `gh pr view --json comments`, or from `_gh_rest.pr_view`, which
    compares each author's login with `GET /user`. Shared with the `--auto` gate.
    """
    return [c for c in pr.get("comments", []) or [] if c.get("viewerDidAuthor") is True]


def _findings_block(pr, ref):
    """The block message when the PR's latest /review has findings and no disposition, else None."""
    unknown = bool(pr.get("viewerUnknown"))
    counts = []
    for c in (pr.get("comments", []) or []) if unknown else _own_comments(pr):
        mk = _MARKER_RE.search(c.get("body", "") or "")
        if mk:
            counts.append((int(mk.group(1)), int(mk.group(2))))
    if not counts:
        return None  # no /review marker of the user's — not in scope for this check
    # The user's last marker wins (handles re-reviews). When GitHub won't say which account `gh`
    # runs as, any marker may be a stranger's, so the one with the most findings decides: a
    # stranger can then add findings, which a disposition clears, but never hide them.
    blocking, non_blocking = max(counts, key=sum) if unknown else counts[-1]
    if blocking + non_blocking == 0:
        return None  # clean review
    if _DISPOSED_RE.search(pr.get("body", "") or ""):
        return None  # author recorded a disposition section

    num = pr.get("number", ref or "current branch")
    why_this_review = (
        "GitHub wouldn't say which account `gh` runs as, so any comment may be a stranger's and "
        "the review with the most findings counts, even if a later one is clean.\n\n"
        if unknown else "")
    return (
        f"[merge-gate] BLOCKED: PR #{num} has an open /review with "
        f"{blocking} blocking + {non_blocking} non-blocking finding(s), and the PR "
        f"body records no disposition.\n\n"
        f"{why_this_review}"
        f"Per ADR-028, every finding must be either FIXED in this PR or FILED as a "
        f"tracked issue and linked - none may be left \"as-is\".\n\n"
        f"To proceed:\n"
        f"  1. For each finding in the review comment, fix it (commit) or file a "
        f"follow-up issue.\n"
        f"  2. Add a \"Review findings disposition\" section to the PR body listing "
        f"each finding's disposition (fixed in <sha> | filed #N), or add the "
        f"sentinel <!-- findings-disposed --> once all are genuinely closed.\n"
        f"  3. Re-run `gh pr merge`."
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Fails open, but says so: a silent allow would hide a regression that disables the gate.
        print(json.dumps({"systemMessage": (
            f"[merge-gate] Internal error ({type(exc).__name__}); merge allowed unchecked. Confirm "
            f"the /review findings are disposed and, for a `Required: yes` PR, the user's sign-off.")}))
        sys.exit(0)
