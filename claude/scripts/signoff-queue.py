#!/usr/bin/env python3
"""Sign-off queue: read and approve design sign-off readouts one after another (dev-env#1462).

Purpose: lists every PR awaiting the user's design sign-off (ADR-170) across their repos and serves a
local page that shows each PR's readout and records Approve merge / Request changes / Hold the way
`/signoff` does, then moves on to the next.

Usage:
    py -3 ~/.claude/scripts/signoff-queue.py              # build the queue, open the page
    py -3 ~/.claude/scripts/signoff-queue.py --list       # print the queue and exit
    py -3 ~/.claude/scripts/signoff-queue.py --no-browser # print the page URL, don't open it

The sign-off queue mod (`claude/mods/signoff-queue/`, dev-env#1477) draws the same queue beside the
chat and calls these modes, each printing one JSON object on stdout (exit 1 when refused or failed):
    --json                                       the queue, with each readout and its fingerprint
    --sessions                                   only the waiting Claude sessions, without GitHub
    --approve OWNER/REPO#N --head SHA --shown FINGERPRINT
                                                 Approve merge, as the page's button
    --request-changes OWNER/REPO#N --head SHA    posts the text on stdin as the user's reply
They are the mod's backend, run on the user's press; a session never runs `--approve` itself.

What waits, across owner brownm09 and repo merickvaughn/lifting-logbook: an open PR whose body says
`Required: yes` under `## Design sign-off`, and any open or merged PR labelled `signoff-pending`,
unless the user's readout for its head commit is ticked and the label is gone. Closed, unmerged PRs
are left out. "Ticked" and "the user's" are decided by the merge gate's own parser, `_signoff_gate`,
so the queue and the gate can't disagree.

What each action writes, as `/signoff` Step 6 does:
  Approve merge   re-reads the PR and the readout first, and writes nothing if a new commit was
                  pushed, the readout was edited since the page showed it, or the box was
                  unticked on GitHub, and leaves the comment alone if the box is already ticked
                  there; otherwise ticks the exact
                  `- [ ] **Approve merge** for `<head7>`` line in the user's readout for the head
                  commit. Then removes the `signoff-pending` label if the PR still carries it, and
                  re-reads the PR to check the gate's parser sees the approval.
  Request changes posts the user's words as a reply on the PR.
  Hold            writes nothing.
A PR with no readout for its head commit can only be skipped: `/signoff <url>` posts one.

Switchyard's waits on the user are listed too (dev-env#1656), shown and never acted on: open PRs
opened by its worker account `brownm09-switchyard` (merge waits, found on GitHub), and from
`switchyard waits --json` (every run) its open escalations, a capacity wait and plans awaiting approval, each
with its question, options, URLs and the commands to paste. The queue runs only Switchyard's read
commands (`waits`, `item`, `plan`); when `switchyard` is missing or fails, the sign-off entries
still build and the Switchyard section says why. `--json` carries them under `switchyard`.

Claude sessions waiting on the user's answer are listed too (dev-env#1655), shown only: each desktop
session's open AskUserQuestion dialog, as `waiting-session-record.py` records it in
`~/.claude/scratch/waiting-sessions/`, with its `#local_<id>` link and its questions and options as
asked. `claude agents --json` says which sessions still wait: one it doesn't list as `waiting` has
moved on and is left out. `--json` carries them under `sessions`.

The page can write to GitHub with the user's `gh` token, so it is guarded against other web pages
driving it: it listens on 127.0.0.1 only, every URL carries a per-run secret, a request whose Host is
not the loopback address (DNS rebinding) or a POST from another Origin is refused, it runs no
JavaScript and sends a Content-Security-Policy with no script source, and `Referrer-Policy:
same-origin` keeps the secret out of links to GitHub. It stops after 30 idle minutes, or from the
summary page. Design record: dev-env#1462.
"""
import _winsubp  # noqa: F401  -- suppress console windows on Windows
import argparse
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import _signoff_gate as sg

DEFAULT_OWNERS = ("brownm09",)
DEFAULT_REPOS = ("merickvaughn/lifting-logbook",)
IDLE_SECONDS = 30 * 60
MAX_TEXT = 10000
GATE_TEXT_RE = re.compile(r"design-signoff|\*\*Approve merge\*\*", re.IGNORECASE)
MAX_FORM = 64 * 1024
SEARCH_LIMIT = 1000  # GitHub search returns at most 1,000 results
SEARCH_FIELDS = "number,repository,title,url,body,labels,state"
FULL_JSON = "Accept: application/vnd.github.full+json"  # adds body_html: GitHub's own rendering

STATUS_TEXT = {
    "ready": "readout posted, waiting for your answer",
    "approved": "approved on GitHub; the signoff-pending label is still on",
    "no-readout": "no readout for the head commit yet",
    "no-box": "the readout has no Approve merge box",
    "error": "could not be read",
}


class GhError(RuntimeError):
    pass


class ActionError(RuntimeError):
    pass


# What reading a PR can raise: a failed or non-JSON `gh` call, or a partial response.
READ_ERRORS = (GhError, KeyError, TypeError, ValueError)


def run_gh(args, payload=None):
    """Run `gh <args>`, sending `payload` as JSON on stdin, and return the parsed JSON output (None
    when there is none). Bytes are encoded and decoded as UTF-8 here, never by the locale."""
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    try:
        r = subprocess.run(["gh", *args], input=data, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GhError(f"gh {' '.join(args[:2])}: {exc}") from exc
    if r.returncode != 0:
        raise GhError(r.stderr.decode("utf-8", "replace").strip() or f"gh {' '.join(args[:2])} failed")
    out = r.stdout.decode("utf-8", "replace")
    try:
        return json.loads(out) if out.strip() else None
    except ValueError as exc:
        raise GhError(f"gh {' '.join(args[:2])} printed something that isn't JSON: {exc}") from exc


# ---------------------------------------------------------------------------------------------
# Building the queue


def search(gh, owners, repos, log=lambda msg: None):
    """Candidate PRs, in each scope: open PRs whose body says `Required: yes`, and open or merged PRs
    labelled signoff-pending (a closed, unmerged one never waits). `is_candidate` then applies the
    exact check."""
    found = {}
    scopes = [["--owner", o] for o in owners] + [["--repo", r] for r in repos]
    for scope in scopes:
        for extra in (["--state", "open", "--match", "body", "Required: yes"],
                      ["--label", sg.PENDING_LABEL, "--state", "open"],
                      ["--label", sg.PENDING_LABEL, "--merged"]):
            rows = gh(["search", "prs", *scope, *extra, "--limit", str(SEARCH_LIMIT),
                       "--json", SEARCH_FIELDS]) or []
            if len(rows) >= SEARCH_LIMIT:
                log(f"warning: `gh search prs {' '.join(scope + extra)}` hit the {SEARCH_LIMIT}-result "
                    "cap, so some waiting PRs may be missing")
            for row in rows:
                found[row["url"]] = row
    return list(found.values())


def is_candidate(row):
    """Worth a closer read: labelled signoff-pending, or open and classified `Required: yes`."""
    if sg.PENDING_LABEL in {(lb or {}).get("name") for lb in row.get("labels") or []}:
        return True
    return row.get("state") == "open" and sg.required(row.get("body")) is True


def gate_view(item):
    """The PR as `_signoff_gate.decide` reads it."""
    return {"body": item["body"], "headRefOid": item["head"],
            "labels": [{"name": n} for n in item["labels"]], "comments": item["comments"]}


def _approves(body, head):
    """True when this readout body, as the user's comment, approves `head` for the gate."""
    return sg.approved_in([{"body": body, "viewerDidAuthor": True}], head)


def classify(item):
    # The readout that approves, when one does (an older one may be ticked while a newer one isn't),
    # so the page shows it and Approve re-checks it; otherwise the latest readout for the head.
    approving = [c for c in item["comments"] if sg.approved_in([c], item["head"])]
    item["readout"] = approving[-1] if approving else sg.readout_comment(item["comments"], item["head"])
    if approving or sg.carried_in(item["comments"], item["head"]):
        # An approval of an earlier commit that `/signoff` carried forward (dev-env#1494).
        status = "approved"
    elif item["readout"] is None:
        status = "no-readout"
    elif tick(item["readout"]["body"], item["head"]) is None:
        status = "no-box"
    else:
        status = "ready"
    item["status"] = status
    item["allow"], item["gate"] = sg.decide(gate_view(item))
    return item


def load(gh, viewer, repo, number):
    """Read one PR and its comments over REST and classify it."""
    pr = gh(["api", f"repos/{repo}/pulls/{number}"]) or {}
    pages = gh(["api", "--paginate", "--slurp", "-H", FULL_JSON,
                f"repos/{repo}/issues/{number}/comments?per_page=100"]) or []
    comments = [{"id": c["id"], "url": c.get("html_url") or "", "body": c.get("body") or "",
                 "html": c.get("body_html") or "",
                 "viewerDidAuthor": (c.get("user") or {}).get("login") == viewer}
                for page in pages for c in page]
    item = {"repo": repo, "number": int(number), "url": pr["html_url"], "title": pr.get("title") or "",
            "state": "merged" if pr.get("merged_at") else pr.get("state") or "",
            "head": (pr.get("head") or {}).get("sha") or "",
            "labels": sorted((lb or {}).get("name", "") for lb in pr.get("labels") or []),
            "body": pr.get("body") or "", "comments": comments}
    return classify(item)


def waiting(item):
    if item["status"] == "error":
        return True
    if item["state"] not in ("open", "merged"):
        return False
    return item["status"] != "approved" or sg.PENDING_LABEL in item["labels"]


def build_queue(gh, owners, repos, log=lambda msg: None):
    """Return (viewer login, list of waiting items), oldest repo/number order."""
    viewer = (gh(["api", "user"]) or {}).get("login")
    if not viewer:
        raise GhError("GitHub did not say which account gh runs as, so no comment can be shown to be yours")
    rows = search(gh, owners, repos, log)
    candidates = sorted((r for r in rows if is_candidate(r)),
                        key=lambda r: (r["repository"]["nameWithOwner"].lower(), r["number"]))
    log(f"{len(rows)} PRs searched, {len(candidates)} to read")
    items = []
    for row in candidates:
        repo = row["repository"]["nameWithOwner"]
        try:
            item = load(gh, viewer, repo, row["number"])
        except READ_ERRORS as exc:
            item = {"repo": repo, "number": row["number"], "url": row.get("url", ""),
                    "title": row.get("title", ""), "state": row.get("state", ""), "head": "",
                    "labels": [], "body": "", "comments": [], "readout": None, "status": "error",
                    "error": str(exc), "allow": False, "gate": ""}
            log(f"{repo}#{row['number']}: {exc}")
        if waiting(item):
            items.append(item)
    return viewer, items


# ---------------------------------------------------------------------------------------------
# Switchyard's waits on the user (dev-env#1656)
#
# Shown, never acted on: each entry carries its question, its options, the commands to paste and
# its URLs, and the queue runs only Switchyard's read commands. Answering or approving spends the
# user's decision, and `approve-fallback` their money (https://github.com/brownm09/switchyard).

SWITCHYARD_LOGIN = "brownm09-switchyard"  # Switchyard's worker account, which opens its PRs
SWITCHYARD_READS = ("waits", "item", "plan")  # the only subcommands the queue may run
SWITCHYARD_CLIP = 200  # Switchyard clips an escalation's message to this many characters
WAIT_KINDS = {"merge": "Merge wait", "escalation": "Escalation", "capacity": "Capacity",
              "plan": "Plan approval"}
ITEM_ISSUE_RE = re.compile(r"([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)#([0-9]{1,10})")
GITHUB_URL_RE = re.compile(r"https://github\.com/[A-Za-z0-9_.#/-]+")
# A value the queue passes to `switchyard`, or prints bare in a command to paste: a run id, an item
# id (`owner/repo#N`), an escalation id, an option. On Windows `switchyard` is npm's `.cmd` shim,
# which runs through cmd.exe, so a space, quote, `&`, `|`, `%`, `,` or `;` must never reach it.
SAFE_ARG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@#-]*")
SWITCHYARD_FLAGS = ("--run", "--offset")
SWITCHYARD_TIMEOUT = 30  # seconds for one call
SWITCHYARD_BUDGET = 60  # seconds for all of a build's calls, well inside the mod's 3-minute build
NO_SWITCHYARD = "switchyard is not on PATH. To list them, run `npm link` in your switchyard clone."
UNSAFE_COMMAND = ("a command is not shown: Switchyard's text for it has characters that are not "
                  "safe to paste, so read it with `switchyard waits` and answer by hand")


class SwitchyardError(RuntimeError):
    def __init__(self, message, code=""):
        super().__init__(message)
        self.code = code  # Switchyard's own error code, such as `no_run`, when it printed one


def _kill_tree(p):
    """Stop `p` and its children. On Windows `switchyard` is npm's `.cmd` shim, whose `node` child
    outlives a plain kill and keeps the output pipes open, so waiting on them would hang; elsewhere
    `p` leads its own process group (see run_switchyard)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=10)
        else:
            os.killpg(p.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        p.kill()
        p.communicate(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass


def run_switchyard(args):
    """Run a read-only `switchyard <args> --json` and return its JSON. Refuses any other subcommand,
    and any argument cmd.exe could read as more than one word, before running anything. Raises
    SwitchyardError, carrying Switchyard's own message and code when it printed them."""
    if not args or args[0] not in SWITCHYARD_READS:
        raise SwitchyardError(f"the queue only reads Switchyard; refused `switchyard {' '.join(args[:1])}`")
    bad = [a for a in args[1:] if a not in SWITCHYARD_FLAGS and not SAFE_ARG_RE.fullmatch(a)]
    if bad:
        raise SwitchyardError(f"refused `switchyard {args[0]}`: Switchyard gave a value the queue "
                              f"won't pass to a command, {flat(repr(bad[0]))}")
    exe = shutil.which("switchyard")
    if not exe:
        raise SwitchyardError(NO_SWITCHYARD)
    try:
        p = subprocess.Popen([exe, *args, "--json"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             start_new_session=os.name != "nt")
    except OSError as exc:
        raise SwitchyardError(f"`switchyard {args[0]}` did not start: {exc}") from exc
    try:
        stdout, stderr = p.communicate(timeout=SWITCHYARD_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        _kill_tree(p)
        raise SwitchyardError(f"`switchyard {args[0]}` did not finish in {SWITCHYARD_TIMEOUT} s") from exc
    out = stdout.decode("utf-8", "replace")
    try:
        data = json.loads(out) if out.strip() else None
    except ValueError:
        data = None
    if isinstance(data, dict) and data.get("error"):
        code, msg = str(data["error"]), flat(data.get("message"))
        raise SwitchyardError(f"{code}: {msg}" if msg else code, code)
    if p.returncode != 0 or not isinstance(data, dict):
        why = stderr.decode("utf-8", "replace").strip() or out.strip() or f"exit code {p.returncode}"
        raise SwitchyardError(f"`switchyard {args[0]}` failed: {why[-300:]}")
    return data


def flat(text):
    """Switchyard's text on one line, so a line break in a question can't draw a fake command."""
    return " ".join(str(text or "").split())


def shell_arg(text):
    """An argument as the user pastes it into Bash or PowerShell: bare when plain, else in single
    quotes, which neither shell expands. None when no quoting makes it safe: a single quote, a
    control or non-ASCII character, or a leading `-` that would read as a flag."""
    text = str(text)
    if SAFE_ARG_RE.fullmatch(text):
        return text
    return f"'{text}'" if re.fullmatch(r"[ -&(-~]+", text) and not text.startswith(("-", " ")) else None


def paste(verb, *values, tail=""):
    """`switchyard <verb> <values><tail>` to paste, or None when a value can't be pasted safely."""
    args = [shell_arg(v) for v in values]
    return None if None in args else f"switchyard {verb} {' '.join(args)}{tail}"


def url_label(url):
    """What a wait's URL is, said beside it: a PR and an issue can both be listed (dev-env#1656)."""
    return "Pull request" if "/pull/" in url else "Issue" if "/issues/" in url else "Link"


def links(urls):
    return [{"label": url_label(u), "url": u} for u in urls]


def issue_url(item_id):
    m = ITEM_ISSUE_RE.fullmatch(str(item_id or ""))
    return f"https://github.com/{m.group(1)}/issues/{m.group(2)}" if m else ""


def wait(kind, title, question, options=(), commands=(), urls=(), notes=()):
    """One wait as `--json` prints it. Commands a value made unsafe to paste are left out, saying so."""
    shown = [c for c in commands if c]
    notes = [*notes, *([UNSAFE_COMMAND] if len(shown) < len(commands) else [])]
    return {"kind": kind, "label": WAIT_KINDS[kind], "title": flat(title), "question": flat(question),
            "options": [flat(o) for o in options], "commands": shown, "links": links(urls),
            "note": " ".join(notes)}


def merge_waits(gh, owners, repos, skip):
    """Open PRs opened by Switchyard's worker account: its gate passed them, so they wait for the
    user's review and merge. A PR in `skip` (already in the sign-off list) isn't listed twice."""
    found = {}
    for scope in [["--owner", o] for o in owners] + [["--repo", r] for r in repos]:
        for row in gh(["search", "prs", *scope, "--author", SWITCHYARD_LOGIN, "--state", "open",
                       "--limit", str(SEARCH_LIMIT), "--json", "number,repository,title,url"]) or []:
            if row["url"] not in skip:
                found[row["url"]] = row
    rows = sorted(found.values(), key=lambda r: (r["repository"]["nameWithOwner"].lower(), r["number"]))
    return [wait("merge", f"{r['repository']['nameWithOwner']}#{r['number']}: {r.get('title') or ''}",
                 "Switchyard opened this PR and its gate passed it: review it, then merge or close it.",
                 urls=[r["url"]]) for r in rows]


def answer_commands(esc):
    eid = esc.get("id") or ""
    cmds = [paste("answer", eid, opt, tail=' --note "<why>"' if opt == "other" else "")
            for opt in esc.get("options") or []]
    return cmds or [paste("answer", eid, tail=' "<your answer>"')]


def escalation_entry(sy, run, esc, kind="escalation"):
    item = str(esc.get("item") or "")
    urls, notes = [], []
    if item:
        try:
            pr = (sy(["item", item, "--run", run]) or {}).get("pr_url")
            if pr and GITHUB_URL_RE.fullmatch(str(pr)):
                urls.append(pr)
            elif pr:
                notes.append("its PR link is not a GitHub URL, so it is not shown")
        except SwitchyardError as exc:
            notes.append(f"its PR could not be read: {exc}")
    if issue_url(item):
        urls.append(issue_url(item))
    message = str(esc.get("message") or "")
    if len(message) >= SWITCHYARD_CLIP and message.endswith("\N{HORIZONTAL ELLIPSIS}"):
        full = paste("events --run", run, tail=" --type escalated --raw")
        notes.append(f"Switchyard clipped the question; the full text: `{full}`" if full
                     else "Switchyard clipped the question")
    if kind == "capacity":
        cmds = [paste("approve-fallback", run, tail="   # spends money; run it in your own terminal, "
                      "which asks you to type the run id"),
                paste("wait", run, tail="   # spends nothing")]
    else:
        cmds = answer_commands(esc)
    # A capacity wait's options are Switchyard's internal names (`approve_fallback`); its two
    # commands, each saying what it spends, are the options the user has.
    return wait(kind, f"run {run}" + (f", item {item}" if item else ""), message,
                [] if kind == "capacity" else esc.get("options") or [], cmds, urls, notes)


def plan_entry(sy, run):
    try:
        plan = sy(["plan", run]) or {}
    except SwitchyardError as exc:
        return wait("plan", f"run {run}", "This run's plan waits for your approval.",
                    commands=[paste("plan", run)], notes=[f"its plan could not be read: {exc}"])
    items = [it for lane in plan.get("lanes") or [] for it in lane.get("items") or []]
    plan_hash = shell_arg(plan.get("plan_hash") or "")
    return wait("plan", f"run {run}",
                f"This run's plan waits for your approval: {len(items)} item"
                f"{'' if len(items) == 1 else 's'}. Read all of it first.",
                commands=[paste("plan", run, tail=" --raw"),
                          paste("approve", run, tail=f" --plan-hash {plan_hash}") if plan_hash else None],
                urls=[u for u in (issue_url(it.get("id")) for it in items) if u])


def switchyard_entries(sy):
    """(entries, note) from `switchyard waits`, which covers every run: plans awaiting approval and
    open escalations, a capacity wait among them. Pages with --offset until a page has none."""
    plans, escalations, offset = [], [], 0
    try:
        while True:
            page = sy(["waits", "--offset", str(offset)] if offset else ["waits"])
            if offset == 0:
                plans = page.get("plans") or []
            batch = page.get("escalations") or []
            escalations += batch
            offset += len(batch)
            total = page.get("escalations_total")
            if not batch or (isinstance(total, int) and offset >= total):
                break
    except SwitchyardError as exc:
        if exc.code == "no_run":
            return [], ""
        return [], f"Switchyard's escalations and plan approvals are not listed: {exc}"
    entries = [plan_entry(sy, str(plan.get("run") or "")) for plan in plans]
    for esc in escalations:
        entries.append(escalation_entry(sy, str(esc.get("run") or ""), esc,
                                        "capacity" if esc.get("kind") == "capacity" else "escalation"))
    return entries, ""


def budgeted(sy):
    """`sy` with one deadline for all of a build's calls, so a slow Switchyard can't outlast the mod's
    3-minute build, and each call made once (two escalations on one item read it once)."""
    deadline, seen = time.monotonic() + SWITCHYARD_BUDGET, {}

    def call(args):
        key = tuple(args)
        if key not in seen:
            if time.monotonic() > deadline:
                raise SwitchyardError(f"Switchyard took over {SWITCHYARD_BUDGET} s, so "
                                      f"`switchyard {args[0]}` was skipped")
            seen[key] = sy(args)
        return seen[key]
    return call


def build_waits(gh, sy, owners, repos, skip, log=lambda msg: None):
    """Switchyard's waits on the user: {"entries": [...], "note": why any are missing}. Never raises,
    so the sign-off queue builds whatever Switchyard does."""
    notes = []
    try:
        entries = merge_waits(gh, owners, repos, skip)
    except READ_ERRORS as exc:
        entries = []
        notes.append(f"Switchyard's merge waits are not listed: the GitHub search failed: {exc}")
    try:
        more, note = switchyard_entries(budgeted(sy))
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        # Switchyard's JSON in a shape this code doesn't expect: its format is its own to change.
        more, note = [], (f"Switchyard's escalations and plan approvals are not listed: its waits "
                          f"had an unexpected shape ({type(exc).__name__}: {flat(exc)})")
    entries += more
    # A worker PR is open while its gate's question waits too: it isn't ready to merge yet.
    asked = {link["url"] for w in more for link in w["links"]}
    for w in entries:
        if w["kind"] == "merge" and w["links"][0]["url"] in asked:
            w["question"] = ("Switchyard opened this PR and has a question about it, listed below: "
                             "answer that first, then review it and merge or close it.")
    if note:
        notes.append(note)
    for n in notes:
        log(n)
    return {"entries": entries, "note": " ".join(notes)}


def waits_text(waits):
    """The Switchyard section of `--list`, and of the terminal when nothing awaits sign-off."""
    lines = [f"\nSwitchyard waits on you ({len(waits['entries'])}):"]
    for i, w in enumerate(waits["entries"], 1):
        lines.append(f"{i:>3}  {w['label']}, {w['title']}")
        if w["question"]:
            lines.append(f"     {w['question']}")
        if w["options"]:
            lines.append(f"     Options: {', '.join(w['options'])}")
        lines += [f"     {link['label']}: {link['url']}" for link in w["links"]]
        lines += [f"     $ {c}" for c in w["commands"]]
        if w["note"]:
            lines.append(f"     ({w['note']})")
    if not waits["entries"]:
        lines.append("     None.")
    if waits["note"]:
        lines.append(f"     Note: {waits['note']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------
# Claude sessions waiting on the user's answer (dev-env#1655)
#
# `waiting-session-record.py` keeps one record per desktop session while its AskUserQuestion dialog
# is open; `claude agents --json`, the CLI's list of live sessions, says which of them are still
# live and gives each its name. Shown only: the user answers in the session itself.

WAITING_DIR = os.path.join(os.path.expanduser("~"), ".claude", "scratch", "waiting-sessions")
HOST_ID_RE = re.compile(r"local_[A-Za-z0-9-]{1,80}")
MAX_RECORD = 256 * 1024  # bytes; a record holds a few questions, so anything larger isn't one
AGENTS_TIMEOUT = 30  # seconds for `claude agents --json`
RECORD_MAX_AGE = 7 * 24 * 3600  # seconds; waiting-session-record.py prunes records older than this
NO_CLAUDE = "claude is not on PATH"


class AgentsError(RuntimeError):
    pass


def run_agents():
    """The live sessions `claude agents --json` lists: [{sessionId, name, status, ...}]. Raises
    AgentsError when `claude` is missing, fails, hangs or prints something else."""
    exe = os.environ.get("CLAUDE_CODE_EXECPATH") or ""
    exe = exe if os.path.isfile(exe) else shutil.which("claude")
    if not exe:
        raise AgentsError(NO_CLAUDE)
    try:
        p = subprocess.Popen([exe, "agents", "--json"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             start_new_session=os.name != "nt")
    except OSError as exc:
        raise AgentsError(f"`claude agents` did not start: {exc}") from exc
    try:
        stdout, stderr = p.communicate(timeout=AGENTS_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        _kill_tree(p)
        raise AgentsError(f"`claude agents` did not finish in {AGENTS_TIMEOUT} s") from exc
    try:
        data = json.loads(stdout.decode("utf-8", "replace"))
    except ValueError:
        data = None
    if p.returncode != 0 or not isinstance(data, list):
        why = stderr.decode("utf-8", "replace").strip() or f"exit code {p.returncode}"
        raise AgentsError(f"`claude agents --json` failed: {flat(why)[-300:]}")
    return data


def _text(value):
    if not isinstance(value, str):
        raise ValueError("not text")
    return value


def parse_record(record):
    """A record as `waiting-session-record.py` writes it, checked, or ValueError. The question text
    and options are kept as written: the user answers them verbatim."""
    if not isinstance(record, dict) or not HOST_ID_RE.fullmatch(str(record.get("hostSessionId"))):
        raise ValueError("no app session id")
    questions = []
    for q in record.get("questions") or []:
        options = [{"label": _text(o.get("label")), "description": _text(o.get("description") or "")}
                   for o in q.get("options") or []]
        questions.append({"header": _text(q.get("header") or ""), "question": _text(q.get("question")),
                          "multiSelect": bool(q.get("multiSelect")), "options": options})
    if not questions:
        raise ValueError("no question")
    asked = record.get("askedAt")
    if not isinstance(asked, (int, float)) or isinstance(asked, bool) or not 0 < asked < 4e9:
        raise ValueError("no time")  # NaN, infinity and out-of-range times would crash localtime()
    return {"sessionId": _text(record.get("sessionId")), "id": record["hostSessionId"],
            "cwd": _text(record.get("cwd") or ""), "askedAt": float(asked), "questions": questions}


def read_records(folder):
    """(records, unreadable count) from `folder`; none when it doesn't exist."""
    try:
        names = sorted(n for n in os.listdir(folder) if n.endswith(".json"))
    except FileNotFoundError:
        return [], 0
    records, bad = [], 0
    for name in names:
        try:
            with open(os.path.join(folder, name), "rb") as f:
                raw = f.read(MAX_RECORD + 1)
            if len(raw) > MAX_RECORD:
                raise ValueError("too large")
            records.append(parse_record(json.loads(raw.decode("utf-8"))))
        except (OSError, ValueError, AttributeError, TypeError, RecursionError):
            bad += 1
    return records, bad


def session_entry(record, agent):
    """One waiting session as `--json` prints it. `link` is the app's own session link."""
    name = flat((agent or {}).get("name")) or os.path.basename(record["cwd"].rstrip("\\/")) or record["id"]
    return {"id": record["id"], "link": f"#{record['id']}", "title": name, "cwd": record["cwd"],
            "askedAt": time.strftime("%Y-%m-%d %H:%M", time.localtime(record["askedAt"])),
            "questions": record["questions"]}


def build_sessions(agents, folder=None, log=lambda msg: None):
    """Claude sessions waiting on the user's answer: {"entries": [...], "note": why any may be
    missing or out of date, "readAt": when they were read, in milliseconds}. A record whose session `claude agents` doesn't list as `waiting` has
    stopped waiting and is left out; when that can't be checked, a record over a week old is.
    Never raises."""
    folder = folder or WAITING_DIR
    # Before the read, so of two lists the one with the later `readAt` saw the later state.
    read_at = int(time.time() * 1000)
    notes = []
    try:
        records, bad = read_records(folder)
    except OSError as exc:
        records, bad = [], 0
        notes.append(f"Waiting sessions are not listed: {folder} could not be read ({flat(exc)}).")
    if bad:
        notes.append(f"{bad} record{'' if bad == 1 else 's'} in {folder} could not be read, so "
                     f"{'that session is' if bad == 1 else 'those sessions are'} not listed.")
    live = None
    if records:  # `claude agents` only when there is something to check
        try:
            live = {str(a.get("sessionId")): a for a in agents() if isinstance(a, dict)}
        except AgentsError as exc:
            notes.append(f"Whether these sessions still wait was not checked ({exc}), so one may "
                         f"have been answered or closed since.")
    entries = []
    oldest = time.time() - RECORD_MAX_AGE
    for r in sorted(records, key=lambda r: r["askedAt"]):
        agent = live.get(r["sessionId"]) if live is not None else None
        if live is not None and (agent is None or agent.get("status") != "waiting"):
            continue  # an open AskUserQuestion dialog shows as `waiting` ("input needed")
        if live is None and r["askedAt"] < oldest:
            continue
        entries.append(session_entry(r, agent))
    for n in notes:
        log(n)
    return {"entries": entries, "note": " ".join(notes), "readAt": read_at}


def sessions_text(sessions):
    """The waiting-sessions section of `--list`."""
    lines = [f"\nClaude sessions waiting on you ({len(sessions['entries'])}):"]
    for i, s in enumerate(sessions["entries"], 1):
        lines.append(f"{i:>3}  {s['title']} (asked {s['askedAt']})")
        lines.append(f"     Session: [{s['title']}]({s['link']})  {s['cwd']}")
        for q in s["questions"]:
            lines.append(f"     {q['header'] + ': ' if q['header'] else ''}{q['question']}"
                         f"{' (choose one or more)' if q['multiSelect'] else ''}")
            lines += [f"       - {o['label']}{': ' + o['description'] if o['description'] else ''}"
                      for o in q["options"]]
    if not sessions["entries"]:
        lines.append("     None.")
    if sessions["note"]:
        lines.append(f"     Note: {sessions['note']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------
# Actions


def digest(body):
    """Fingerprint of a readout body, carried in the page's form so Approve can tell whether the
    readout on GitHub is still the one that page showed."""
    return hashlib.sha256((body or "").encode("utf-8")).hexdigest()


def tick(body, head):
    """`body` with the head commit's Approve merge box ticked, or None when it already approves or
    no unticked box would then count. Each unticked line is tried in turn and kept only if the
    gate's parser reads the result as approved, so a quoted example (in a code fence or HTML
    comment) is never the one ticked."""
    if _approves(body, head):
        return None
    for m in sg.UNTICKED_BOX_RE.finditer(body):
        new = body[:m.start()] + "- [x]" + body[m.start() + 5:]
        if _approves(new, head):
            return new
    return None


def approve(gh, viewer, item, shown_digest=None):
    """Tick the readout's box (unless already ticked), drop the label, and confirm. Returns
    (fresh item, notes). Re-reads the PR and the readout before any write, so nothing is written for
    a commit that is no longer the head, for a readout edited since the page showed it (`shown_digest`,
    from the page's form; else the body the queue read), or after the box was unticked on GitHub; a
    tick made on GitHub meanwhile is left alone, and the label is still removed."""
    repo, num = item["repo"], item["number"]
    if item["status"] not in ("ready", "approved"):
        raise ActionError(f"There is no readout box for the head commit. Run /signoff {item['url']} first.")
    pr = gh(["api", f"repos/{repo}/pulls/{num}"]) or {}
    if (pr.get("head") or {}).get("sha") != item["head"]:
        raise ActionError(f"A new commit was pushed after the queue read this PR, so this readout is "
                          f"out of date. Run /signoff {item['url']} for a readout of the new commit.")
    notes = []
    shown = item["readout"]
    live = (gh(["api", f"repos/{repo}/issues/comments/{shown['id']}"]) or {}).get("body") or ""
    if item["status"] == "approved":
        if not _approves(live, item["head"]):
            raise ActionError("The Approve merge box was unticked on GitHub after the queue read this "
                              "PR, so nothing was written. The page now shows the readout as it is.")
    else:
        if _approves(live, item["head"]):
            notes.append("the box was already ticked on GitHub")
        elif digest(live) != (shown_digest or digest(shown["body"])):
            raise ActionError("The readout changed on GitHub after this page showed it (edited, or its box "
                              "ticked or unticked), so nothing "
                              "was written. Read it again below, then answer.")
        else:
            new = tick(live, item["head"])
            if new is None:
                raise ActionError("The readout's Approve merge box has changed since the queue read it. "
                                  f"Run /signoff {item['url']} for a fresh readout.")
            gh(["api", "-X", "PATCH", f"repos/{repo}/issues/comments/{shown['id']}", "--input", "-"],
               payload={"body": new})
            notes.append("ticked Approve merge in the readout")
    # Labels as they are now: a session may have removed it since the queue was built.
    if sg.PENDING_LABEL in {(lb or {}).get("name") for lb in pr.get("labels") or []}:
        gh(["api", "-X", "DELETE", f"repos/{repo}/issues/{num}/labels/{sg.PENDING_LABEL}"])
        notes.append(f"removed the {sg.PENDING_LABEL} label")
    fresh = load(gh, viewer, repo, num)
    if fresh["status"] != "approved":
        raise ActionError("Wrote the approval, but reading the PR back doesn't show it. Check the "
                          f"readout on GitHub: {item['readout']['url'] if item['readout'] else item['url']}")
    return fresh, notes


def request_changes(gh, item, text):
    """Post the user's words as a reply. Returns the comment URL."""
    text = (text or "").strip()
    if not text:
        raise ActionError("Say what to change, then press Post request.")
    if len(text) > MAX_TEXT:
        raise ActionError(f"Keep the request under {MAX_TEXT} characters.")
    # The gate counts any comment of the user's with a readout marker and a ticked box as approval.
    if GATE_TEXT_RE.search(text):
        raise ActionError("Leave out the readout's marker and its Approve merge box line: the merge "
                          "gate would read your request as a readout.")
    msg = f"**Changes requested** on `{item['head'][:7]}`, from the sign-off queue:\n\n{text}\n"
    if item["state"] == "merged":
        msg += ("\nThis PR has already merged, so the change needs a follow-up issue: run "
                f"`/signoff {item['url']}` in a session to file it.\n")
    else:
        msg += f"\nAfter the changes, run `/signoff {item['url']}` for a readout of the new commit.\n"
    posted = gh(["api", f"repos/{item['repo']}/issues/{item['number']}/comments", "--input", "-"],
                payload={"body": msg}) or {}
    return posted.get("html_url") or item["url"]


# ---------------------------------------------------------------------------------------------
# The page


# Answers that wrote nothing, so the PR can be reopened and answered again in the same run.
UNWRITTEN = ("Held", "Skipped")


class Queue:
    def __init__(self, gh, viewer, items, token=None, waits=None, sessions=None):
        self.gh, self.viewer, self.items = gh, viewer, items
        self.waits = waits or {"entries": [], "note": ""}  # Switchyard's, shown only (dev-env#1656)
        self.sessions = sessions or {"entries": [], "note": ""}  # Claude sessions', shown only (dev-env#1655)
        self.token = token or secrets.token_urlsafe(24)
        self.done = {}  # index -> (decision, notes, link)
        self.words = {}  # index -> the change request posted, shown when the PR is reopened
        self.flash = None  # (index, text, is_error), shown once
        self.lock = threading.Lock()
        self.last = time.monotonic()

    def next_index(self):
        return next((i for i in range(len(self.items)) if i not in self.done), None)

    def act(self, i, action, text, shown=None):
        """Run one action on item i. Returns True when the queue moves on. A PR held or skipped earlier
        in this run can be answered again; one approved or with changes requested can't (dev-env#1501)."""
        with self.lock:
            if i in self.done and self.done[i][0] not in UNWRITTEN:
                return True
            item = self.items[i]
            name = f"{item['repo']}#{item['number']}"
            try:
                if action == "approve":
                    fresh, notes = approve(self.gh, self.viewer, item, shown)
                    self.items[i] = fresh
                    self.done[i] = ("Approved", notes, (fresh["readout"] or {}).get("url") or fresh["url"])
                elif action == "changes":
                    link = request_changes(self.gh, item, text)
                    self.done[i] = ("Changes requested", ["posted your words as a reply"], link)
                    self.words[i] = text.strip()
                elif action == "hold":
                    self.done[i] = ("Held" if item["status"] in ("ready", "approved") else "Skipped",
                                    ["nothing written"], item["url"])
                else:
                    raise ActionError("Unknown action.")
            except (ActionError,) + READ_ERRORS as exc:
                self.flash = (i, str(exc) or type(exc).__name__, True)
                try:  # so a retry starts from GitHub as it is now, not as the queue first read it
                    self.items[i] = load(self.gh, self.viewer, item["repo"], item["number"])
                except READ_ERRORS:
                    pass
                return False
            decision, notes, _ = self.done[i]
            self.flash = (self.next_index(), f"{decision}: {name} ({'; '.join(notes)}).", False)
            return True


CSS = """
:root{color-scheme:light dark;--fg:#1f2328;--bg:#fff;--muted:#59636e;--line:#d1d9e0;--accent:#0969da;
--ok:#1a7f37;--bad:#cf222e;--panel:#f6f8fa}
@media (prefers-color-scheme:dark){:root{--fg:#f0f6fc;--bg:#0d1117;--muted:#9198a1;--line:#3d444d;
--accent:#4493f8;--ok:#3fb950;--bad:#f85149;--panel:#151b23}}
body{margin:0;font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;color:var(--fg);background:var(--bg)}
header{position:sticky;top:0;background:var(--panel);border-bottom:1px solid var(--line);padding:.6rem 1.2rem}
nav{font-size:.875rem;color:var(--muted)} nav a{margin-right:.6rem}
h1{font-size:1.25rem;margin:.3rem 0} a{color:var(--accent)} p{margin:.3rem 0}
.state{color:var(--muted);font-size:.875rem}
.actions{display:flex;flex-wrap:wrap;gap:.5rem;align-items:flex-start;margin:.4rem 0}
button{font:inherit;padding:.35rem .9rem;border-radius:6px;border:1px solid var(--line);background:var(--bg);color:var(--fg);cursor:pointer}
button.primary{background:var(--ok);border-color:var(--ok);color:#fff}
button:focus-visible,textarea:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
.act{display:flex;flex-direction:column;gap:.2rem}
.what{font-size:.875rem;max-width:24rem}
.changes{display:flex;flex-wrap:wrap;gap:.5rem;align-items:center}
textarea{width:min(28rem,70vw);height:2.4rem;font:inherit;resize:vertical}
.msg{padding:.4rem .7rem;border-left:4px solid var(--ok);background:var(--bg)}
.msg.error{border-color:var(--bad)}
.help{font-size:.8rem;color:var(--muted)}
main{padding:1rem 1.2rem;max-width:60rem}
table{border-collapse:collapse} td,th{border:1px solid var(--line);padding:.3rem .6rem;text-align:left}
pre,.question{white-space:pre-wrap;overflow-x:auto} img{max-width:100%}
section{overflow-wrap:anywhere}
"""


def _e(text):
    return html.escape(str(text), quote=True)


def _page(title, header, main):
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{_e(title)}</title>'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<style>{CSS}</style></head><body><header>{header}</header><main>{main}</main></body></html>')


def _link(url, text):
    return f'<a href="{_e(url)}" target="_blank" rel="noreferrer noopener">{_e(text)}</a>'


def _nav(q, current):
    links = []
    for i, it in enumerate(q.items):
        mark = q.done[i][0] if i in q.done else ("current" if i == current else "waiting")
        label = f"{i + 1}. {it['repo'].split('/')[-1]}#{it['number']} ({mark})"
        links.append(f"<strong>{_e(label)}</strong>" if i == current
                     else f'<a href="/{q.token}/item/{i}">{_e(label)}</a>')
    sy_label = f"Switchyard waits ({len(q.waits['entries'])})"
    sy_link = (f"<strong>{_e(sy_label)} (current)</strong>" if current == "switchyard"
               else f'<a href="/{q.token}/switchyard">{_e(sy_label)}</a>')
    se_label = f"Claude sessions waiting ({len(q.sessions['entries'])})"
    se_link = (f"<strong>{_e(se_label)} (current)</strong>" if current == "sessions"
               else f'<a href="/{q.token}/sessions">{_e(se_label)}</a>')
    return f'<nav aria-label="Sign-off queue">Sign-off queue: {" ".join(links)} · {sy_link} · {se_link}</nav>'


def _flash(q, i):
    if not q.flash or q.flash[0] != i:
        return ""
    _, text, is_error = q.flash
    q.flash = None
    role = "alert" if is_error else "status"
    return f'<p class="msg{" error" if is_error else ""}" role="{role}">{_e(text)}</p>'


GATE_TEXT = {
    sg.NO_APPROVAL_REASON: "the merge is blocked until you approve",
    sg.PENDING_REASON: "the merge gate allows it on a pending sign-off; approve to clear it",
    sg.SIGNED_OFF_REASON: "signed off; the merge gate allows it",
    sg.HIDDEN_YES_REASON: ("the merge gate blocks it: the body hides `Required: yes` where GitHub may "
                           "not show it. Edit the PR body so the visible Design sign-off section says "
                           "`Required: yes`, or remove the hidden one"),
}


def state_line(it):
    """The PR's state in the merge gate's own words (`sg.decide`'s reason), so the page can't
    contradict the gate."""
    if it["state"] == "merged":  # in plain words: no gate reason applies after a merge (dev-env#1493)
        signed = "then signed off by you" if it.get("status") == "approved" else "not yet signed off by you"
        label = (f"labelled {sg.PENDING_LABEL}" if sg.PENDING_LABEL in it["labels"]
                 else f"no {sg.PENDING_LABEL} label")
        return f"Merged, {signed} ({label})"
    if it["state"] != "open":
        return it["state"]
    reason = it.get("gate") or ""
    text = GATE_TEXT.get(reason) or f"the merge gate {'allows' if it.get('allow') else 'blocks'} it: {reason}"
    return f"Open: {text}"


def approve_wording(it):
    """(button label, what pressing it writes), said beside the button (dev-env#1479)."""
    label_too = f" and removes the {sg.PENDING_LABEL} label" if sg.PENDING_LABEL in it["labels"] else ""
    if it["status"] == "approved":
        return (f"Remove the {sg.PENDING_LABEL} label",
                "Your readout's box is already ticked on GitHub, so this removes the label and writes "
                "nothing else.")
    if it["state"] == "merged":
        return ("Approve (already merged)",
                "The PR has merged, so this records your sign-off: it ticks the Approve merge box in "
                f"your readout on GitHub{label_too}.")
    return ("Approve merge", "Ticks the Approve merge box in your readout on GitHub, the record the "
                             f"merge gate reads{label_too}.")


def changes_wording(it):
    """What Post request writes, said beside it; on a merged PR, that it can't stop the merge
    (dev-env#1505)."""
    if it["state"] == "merged":
        return ("Posts your words as a reply on the PR. The PR has already merged, so this can't "
                "stop or undo the merge: the reply asks for a follow-up issue.")
    return "Posts your words as a reply on the PR."


# The readout is written for the PR page (`/signoff` Step 3). Here the answers are the controls above
# it, so its directions for GitHub are reworded, and its own Approve merge box, which only the
# Approve button ticks here, is not drawn (dev-env#1479). The test pins the first two to /signoff's
# template, and the mod's pane rewords the same sentences (dev-env#1493).
READOUT_REWORD = {
    "Tick the box to approve on GitHub, or answer in the Claude session; either one records the approval.":
        "On this page, answer with the controls above.",
    "To request changes, reply below.": "To request changes, use the Request changes box above.",
    # The same directions in readouts posted before dev-env#1494 changed the template.
    "Tick the box to approve on GitHub, or answer in the Claude session.":
        "On this page, answer with the controls above.",
    "Request changes: reply below.": "To request changes, use the Request changes box above.",
}
# Only the first box: the gate reads the readout's first box line, and /signoff puts it at the top.
CHECKBOX_RE = re.compile(r"<input\b[^>]*\btype=[\"']?checkbox\b[^>]*>", re.IGNORECASE)
BOX_LINE_RE = re.compile(r"^- \[[ xX]\] \*\*Approve merge\*\* for .*(\r?\n)?", re.MULTILINE)


def readout_html(readout):
    """The readout as GitHub renders it, worded for this page."""
    readout = readout or {}
    if readout.get("html"):
        body = readout["html"]
        box = CHECKBOX_RE.search(body)
        if box:  # the whole list item, so no bare "Approve merge for <sha>" is left (dev-env#1505)
            item = re.search(r"<li\b[^>]*>\s*$", body[:box.start()])
            end = body.find("</li>", box.end())
            if item and end != -1:
                before, after = body[:item.start()], body[end + len("</li>"):]
                # A list left with no items goes too, so no empty list is drawn.
                opened, closed = re.search(r"<ul\b[^>]*>\s*$", before), re.match(r"\s*</ul>", after)
                if opened and closed:
                    before, after = before[:opened.start()], after[closed.end():]
                body = before + after
            else:
                body = body[:box.start()] + body[box.end():]
    else:  # no rendering from GitHub: the raw text, less the same box line
        body = f"<pre>{_e(BOX_LINE_RE.sub('', readout.get('body', ''), count=1))}</pre>"
    for old, new in READOUT_REWORD.items():
        body = body.replace(old, new)
    return body


def tally(done, total):
    """What the answers came to, counting the decisions apart from Holds and Skips, which write
    nothing (dev-env#1479): "Of 3: 2 decided, 1 held. Nothing was written for it, ..."."""
    held = sum(1 for d in done.values() if d[0] == "Held")
    skipped = sum(1 for d in done.values() if d[0] == "Skipped")
    parts = ([f"{len(done) - held - skipped} decided"] + ([f"{held} held"] if held else [])
             + ([f"{skipped} skipped"] if skipped else []))
    text = f"Of {total}: {', '.join(parts)}."
    if held + skipped:
        them, stay = ("it", "it stays") if held + skipped == 1 else ("them", "they stay")
        text += f" Nothing was written for {them}, and {stay} in the queue for next time."
    return text


def render_item(q, i):
    it = q.items[i]
    n = len(q.items)
    name = f"{it['repo']}#{it['number']}"
    state = state_line(it)
    readout = it.get("readout")
    head7 = it["head"][:7]
    facts = [state, f"head commit {head7}" if head7 else "",
             _link(readout["url"], "readout on GitHub") if readout else _link(it["url"], "PR on GitHub")]
    form = f'<form method="post" action="/{q.token}/item/{i}" class="actions">'
    done = q.done.get(i)
    # Said before the first answer, so moving on is expected and the way back is known (dev-env#1501).
    moves_on = ('<p class="help">After you answer, the next PR opens. To come back to this one, pick it '
                'in the list at the top.</p>')
    if done and done[0] == "Skipped":
        # No readout yet, so only Skip is offered: no "Answer it now".
        moves_on = ('<p class="msg" role="status">You skipped this PR earlier in this run, so nothing was '
                    'written for it. It can be answered once its readout is posted.</p>')
    elif done and done[0] in UNWRITTEN:
        verb = done[0].lower()
        moves_on = (f'<p class="msg" role="status">You {verb} this PR earlier in this run, so nothing was '
                    f'written for it. Answer it now, or leave it {verb}: it stays in the queue for next '
                    'time.</p>')
    if done and done[0] not in UNWRITTEN:
        decision, notes, link = done
        # Named for what it opens: the readout link above may sit beside it (a tester mixed them up).
        written = "your reply on GitHub" if decision == "Changes requested" else "your approved readout on GitHub"
        actions = (f'<p>{_e(decision)} ({_e("; ".join(notes))}). See {_link(link, written)}.</p>'
                   '<p class="what">This page writes nothing more for this PR. To change your answer, '
                   'edit or reply on GitHub.</p>')
        if decision == "Changes requested":
            body = f'<p class="what">What you posted:</p><pre>{_e(q.words.get(i, ""))}</pre>'
        else:
            body = ('<p class="what">The readout you approved, as posted on GitHub:</p>'
                    + (readout_html(readout) if readout else ""))
    elif it["status"] in ("ready", "approved"):
        approve_label, approve_what = approve_wording(it)
        actions = (moves_on + form + f'<input type="hidden" name="shown" value="{digest(readout["body"])}">'
                   '<div class="act"><button class="primary" name="action" value="approve" '
                   f'aria-describedby="what-approve" accesskey="a">{_e(approve_label)}</button>'
                   f'<span class="what" id="what-approve">{_e(approve_what)}</span></div>'
                   '<div class="act"><button name="action" value="hold" aria-describedby="what-hold" '
                   'accesskey="h">Hold</button><span class="what" id="what-hold">Writes nothing: the PR '
                   'stays in the queue for next time.</span></div>'
                   '<div class="act"><span class="changes"><label for="text">Request changes:</label>'
                   f'<textarea id="text" name="text" maxlength="{MAX_TEXT}" accesskey="r" '
                   'placeholder="What should change? Posted on the PR as your reply."></textarea>'
                   '<button name="action" aria-describedby="what-changes" value="changes">Post request</button>'
                   f'</span><span class="what" id="what-changes">{_e(changes_wording(it))}</span>'
                   '</div></form>'
                   '<p class="help">Keys: Alt+A approve, Alt+H hold, Alt+R to type a change request '
                   '(Alt+Shift in Firefox).</p>')
        box = ("it is already ticked" if it["status"] == "approved"
               else "the Approve button above ticks it")
        body = (f'<p class="what">Below is the readout as posted on GitHub. Its Approve merge checkbox is left out '
                f'here: {box}.</p>'
                + readout_html(readout))
    else:
        why = {"no-readout": f"There is no readout for the head commit {head7} yet.",
               "no-box": "The readout for the head commit has no unticked Approve merge box.",
               "error": f"The queue could not read this PR: {it.get('error', '')}"}[it["status"]]
        fix = ("Fix the PR body first (see above)." if it.get("gate") == sg.HIDDEN_YES_REASON else
               f'Run <code>/signoff {_e(it["url"])}</code> in a session to post one; it will be in the '
               'queue next time.')
        actions = (f'<p>{_e(why)} {fix}</p>' + moves_on + form +
                   '<button name="action" value="hold" accesskey="s">Skip</button></form>')
        body = ""
    header = (_nav(q, i) + _flash(q, i) +
              f'<h1>{_e(f"{i + 1} of {n}:")} {_link(it["url"], name)} {_e(it["title"])}</h1>'
              f'<p class="state">{" · ".join(f for f in facts if f)}</p>' + actions)
    return _page(f"Sign-off {i + 1} of {n}: {name}", header, f'<article aria-label="Readout">{body}</article>')


def render_summary(q):
    rows = []
    for i, it in enumerate(q.items):
        decision, notes, link = q.done.get(i, ("Not decided", [], it["url"]))
        name = f"{it['repo']}#{it['number']}"
        # A Hold, a Skip or no answer wrote nothing, so there is nothing on GitHub to link to (dev-env#1505).
        written = (_e("Nothing written") if decision in ("Held", "Skipped", "Not decided")
                   else _link(link, "; ".join(notes) or "open"))
        rows.append(f"<tr><td>{i + 1}</td><td>{_link(it['url'], name)}</td><td>{_e(it['title'])}</td>"
                    f"<td>{_e(decision)}</td><td>{written}</td></tr>")
    n_sy = len(q.waits["entries"])
    sy_line = (f'<p>Switchyard also waits on you for {n_sy} thing{"" if n_sy == 1 else "s"}: '
               f'<a href="/{q.token}/switchyard">see what, and the commands to answer them</a>.</p>'
               if n_sy else "")
    n_se = len(q.sessions["entries"])
    se_line = (f'<p>{n_se} Claude session{" waits" if n_se == 1 else "s wait"} for your answer: '
               f'<a href="/{q.token}/sessions">see which, and their questions</a>.</p>' if n_se else "")
    header = (_nav(q, None) + _flash(q, None) + "<h1>Sign-off queue: done</h1>"
              f'<p>{_e(tally(q.done, len(q.items)))}</p>' + sy_line + se_line +
              f'<form method="post" action="/{q.token}/quit" class="actions"><div class="act">'
              '<button name="action" value="quit" aria-describedby="what-quit" accesskey="q">Stop the queue'
              '</button><span class="what" id="what-quit">What your answers wrote is already on GitHub; '
              f'this only stops this page. {RESTART_TEXT}.</span></div></form>')
    main = ('<table><caption>What was recorded</caption><thead><tr><th>#</th><th>PR</th><th>Title</th>'
            f'<th>Answer</th><th>Written</th></tr></thead><tbody>{"".join(rows)}</tbody></table>')
    return _page("Sign-off queue: done", header, main)


def waits_html(waits):
    """Switchyard's waits as a list: each one's kind, question, options, URLs and the commands to
    paste. Nothing here acts: Switchyard is answered from a terminal (dev-env#1656)."""
    rows = []
    for i, w in enumerate(waits["entries"], 1):
        parts = [f"<h2>{i}. {_e(w['label'])}: {_e(w['title'])}</h2>"]
        if w["question"]:
            parts.append(f"<p>{_e(w['question'])}</p>")
        if w["options"]:
            parts.append(f"<p>Options: {_e(', '.join(w['options']))}</p>")
        parts += [f"<p>{_e(link['label'])}: {_link(link['url'], link['url'])}</p>" for link in w["links"]]
        if w["commands"]:
            parts.append(f"<pre>{_e(chr(10).join(w['commands']))}</pre>")
        if w["note"]:
            parts.append(f'<p class="help">{_e(w["note"])}</p>')
        rows.append(f"<section>{''.join(parts)}</section>")
    if not rows:
        rows.append("<p>Nothing from Switchyard waits on you.</p>")
    if waits["note"]:
        rows.append(f'<p class="help">Note: {_e(waits["note"])}</p>')
    return "".join(rows)


def render_waits(q):
    # The directions sit in the page, not the sticky header, which would cover a phone's screen.
    intro = ('<p class="what">Not sign-offs: answer each in a terminal with the command shown, or '
             'review and merge the PR on GitHub. This page runs no Switchyard command.</p>')
    return _page("Switchyard waits", _nav(q, "switchyard") + "<h1>Switchyard waits on you</h1>",
                 intro + waits_html(q.waits))


def sessions_html(sessions):
    """Claude sessions waiting on the user's answer: each one's name, link, folder and questions
    with their options, as the session asked them. Nothing here acts: the user answers in the
    session (dev-env#1655)."""
    rows = []
    for i, s in enumerate(sessions["entries"], 1):
        parts = [f"<h2>{i}. {_e(s['title'])}</h2>",
                 f'<p class="state">Asked {_e(s["askedAt"])} · {_e(s["cwd"])}</p>',
                 f"<p>Session link, to paste whole, brackets included, into a message in the Claude app: <code>[{_e(s['title'])}]({_e(s['link'])})</code></p>"]
        for q in s["questions"]:
            head = f"<strong>{_e(q['header'])}:</strong> " if q["header"] else ""
            parts.append(f'<p class="question">{head}{_e(q["question"])}'
                         f'{" (choose one or more)" if q["multiSelect"] else ""}</p>')
            opts = "".join(f"<li><strong>{_e(o['label'])}</strong>"
                           f"{': ' + _e(o['description']) if o['description'] else ''}</li>" for o in q["options"])
            if opts:
                parts.append(f"<ul>{opts}</ul>")
        rows.append(f"<section>{''.join(parts)}</section>")
    if not rows:
        rows.append("<p>No Claude session is waiting for your answer.</p>")
    if sessions["note"]:
        rows.append(f'<p class="help">Note: {_e(sessions["note"])}</p>')
    return "".join(rows)


def render_sessions(q):
    intro = ('<p class="what">Not sign-offs: each session waits on a question it asked you. Answer it '
             'in that session: find it by name in the Claude app\'s sidebar. Its questions and options, '
             'a "(Recommended)" included, are the session\'s own words. This page answers nothing.</p>')
    return _page("Waiting sessions", _nav(q, "sessions") + "<h1>Claude sessions waiting on you</h1>",
                 intro + sessions_html(q.sessions))


RESTART_TEXT = ("To see what still waits, run the queue again from a terminal: "
                "<code>py -3 ~/.claude/scripts/signoff-queue.py</code>")


SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; style-src 'unsafe-inline'; img-src https: data:; "
                                "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"),
    # `same-origin`, not `no-referrer`: under `no-referrer` a browser sends `Origin: null` even on
    # this page's own form posts, which the Origin check below must refuse. Links to GitHub still
    # carry no referrer, so the secret in the URL stays here.
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}


def make_handler(q):
    class Handler(BaseHTTPRequestHandler):
        host = None  # "127.0.0.1:<port>", set once the server is bound

        def log_message(self, fmt, *args):  # keep the terminal quiet
            pass

        def _send(self, code, body, location=None):
            data = body.encode("utf-8")
            self.send_response(code)
            for k, v in SECURITY_HEADERS.items():
                self.send_header(k, v)
            if location:
                self.send_header("Location", location)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _route(self):
            """Path parts after the secret, or None once a refusal has been sent."""
            if self.headers.get("Host") != self.host:
                self._send(403, "Refused: wrong Host.")
                return None
            parts = self.path.split("?", 1)[0].strip("/").split("/")
            if not secrets.compare_digest(parts[0].encode(), q.token.encode()):
                self._send(404, "Not found.")
                return None
            q.last = time.monotonic()
            return [p for p in parts[1:] if p]

        def _index(self, rest):
            if len(rest) == 2 and rest[0] == "item" and rest[1].isdigit() and int(rest[1]) < len(q.items):
                return int(rest[1])
            return None

        def do_GET(self):
            rest = self._route()
            if rest is None:
                return
            # Render under the lock: an action on another request thread changes the same state.
            with q.lock:
                if not rest:
                    i = q.next_index()
                    page = render_item(q, i) if i is not None else render_summary(q)
                elif rest == ["switchyard"]:
                    page = render_waits(q)
                elif rest == ["sessions"]:
                    page = render_sessions(q)
                else:
                    i = self._index(rest)
                    page = None if i is None else render_item(q, i)
            if page is None:
                self._send(404, "Not found.")
            else:
                self._send(200, page)

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if not 0 <= length <= MAX_FORM:
                self.close_connection = True
                self._send(413, "Refused: form too large.")
                return
            # Read the body before any refusal: replying with it unread can reset the connection.
            raw = self.rfile.read(length)
            rest = self._route()
            if rest is None:
                return
            # A browser always sends Origin on a cross-site POST; `null` comes from sandboxed frames
            # on any site, so only this page's own origin (or none, from a non-browser) is allowed.
            if self.headers.get("Origin") not in (None, f"http://{self.host}") or \
                    self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
                self._send(403, "Refused: the request came from another site.")
                return
            form = parse_qs(raw.decode("utf-8", "replace"))
            action = (form.get("action") or [""])[0]
            if rest == ["quit"]:
                self._send(200, _page("Sign-off queue stopped", "<h1>The sign-off queue has stopped.</h1>",
                                      f"<p>Close this tab. {RESTART_TEXT}.</p>"))
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            i = self._index(rest)
            if i is None:
                self._send(404, "Not found.")
                return
            moved = q.act(i, action, (form.get("text") or [""])[0], (form.get("shown") or [None])[0])
            self._send(303, "", location=f"/{q.token}/" if moved else f"/{q.token}/item/{i}")

    return Handler


def start_server(q):
    """Bind on 127.0.0.1 and return (server, url); the caller runs `serve_forever`."""
    handler = make_handler(q)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    handler.host = f"127.0.0.1:{server.server_address[1]}"
    return server, f"http://{handler.host}/{q.token}/"


def _idle_watch(q, server, idle):
    while True:
        time.sleep(min(60, idle))
        if time.monotonic() - q.last > idle:
            server.shutdown()
            return


# ---------------------------------------------------------------------------------------------
# Command line


# GitHub's names: an owner of letters, digits and hyphens; a repo that is not `.` or `..`.
PR_REF_RE = re.compile(r"([A-Za-z0-9-]+/(?!\.\.?#)[A-Za-z0-9_.-]+)#([0-9]{1,9})")
SHA_RE = re.compile(r"[0-9a-f]{40}")
DIGEST_RE = re.compile(r"[0-9a-f]{64}")


def as_json(it):
    """One queue item as the mod reads it: what it draws, and the readout with its fingerprint, which
    the mod hands back with Approve as the page's form does."""
    r = it.get("readout")
    return {"repo": it["repo"], "number": it["number"], "url": it["url"], "title": it["title"],
            "state": it["state"], "head": it["head"], "labels": it["labels"], "status": it["status"],
            "statusText": STATUS_TEXT[it["status"]], "stateLine": state_line(it),
            "error": it.get("error", ""), "waiting": waiting(it),
            "readout": r and {"url": r["url"], "body": r["body"], "digest": digest(r["body"])}}


def answer(gh, action, ref, head, shown=None, text="", seen=None):
    """One action on one PR, for the mod: re-reads the PR, then writes exactly what the page's button
    would. `head` is the commit the user read; `shown` the fingerprint of the readout they read.
    Returns the reply; raises ActionError or a read error when refused. `seen` receives the viewer
    and the PR as loaded, so a refusal can show the PR without reading it again."""
    seen = {} if seen is None else seen
    m = PR_REF_RE.fullmatch(ref or "")
    if not m or not SHA_RE.fullmatch(head or ""):
        raise ActionError("Name the PR as OWNER/REPO#N and its head commit as a full SHA.")
    viewer = (gh(["api", "user"]) or {}).get("login")
    if not viewer:
        raise GhError("GitHub did not say which account gh runs as, so no comment can be shown to be yours")
    seen["viewer"] = viewer
    item = seen["item"] = load(gh, viewer, m.group(1), int(m.group(2)))
    if action == "approve":
        if not DIGEST_RE.fullmatch(shown or ""):
            raise ActionError("Approve needs the fingerprint of the readout that was shown.")
        if item["head"] != head:
            raise ActionError(f"A new commit was pushed after the queue read this PR, so this readout is "
                              f"out of date. Run /signoff {item['url']} for a readout of the new commit.")
        fresh, notes = approve(gh, viewer, item, shown)
        return {"decision": "Approved", "notes": notes,
                "link": (fresh["readout"] or {}).get("url") or fresh["url"], "item": as_json(fresh)}
    # The reply names the commit the user read, even if one was pushed since.
    link = request_changes(gh, dict(item, head=head), text)
    return {"decision": "Changes requested", "notes": ["posted your words as a reply"], "link": link}


def table(items):
    lines = [f"{'#':>3}  {'PR':<36} {'state':<7} status"]
    for i, it in enumerate(items, 1):
        lines.append(f"{i:>3}  {it['repo'] + '#' + str(it['number']):<36} {it['state']:<7} "
                     f"{STATUS_TEXT[it['status']]}: {it['title']}")
    return "\n".join(lines)


def main(argv=None, gh=run_gh, sy=None, agents=None):
    ap = argparse.ArgumentParser(description="Read and approve design sign-off readouts in succession.")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="print the queue and exit")
    mode.add_argument("--json", action="store_true", help="print the queue as JSON, for the sign-off queue mod")
    mode.add_argument("--sessions", action="store_true",
                      help="print only the waiting Claude sessions as JSON, for the mod; reads nothing from GitHub")
    mode.add_argument("--approve", metavar="OWNER/REPO#N",
                      help="the mod's Approve merge, on the user's press; needs --head and --shown")
    mode.add_argument("--request-changes", metavar="OWNER/REPO#N",
                      help="the mod's Request changes: posts stdin as the user's reply; needs --head")
    ap.add_argument("--head", help="the head commit the user read (with --approve, --request-changes)")
    ap.add_argument("--shown", help="the fingerprint of the readout the user read (with --approve)")
    ap.add_argument("--no-browser", action="store_true",
                    help="print the page URL without opening it, e.g. for the app's own browser pane")
    args = ap.parse_args(argv)

    def log(msg):
        print(f"[signoff-queue] {msg}", file=sys.stderr)

    def reply(obj):
        print(json.dumps(obj))  # ASCII only, so no locale can garble it on the way to the mod

    if args.sessions:
        reply({"ok": True, "sessions": build_sessions(agents or run_agents, log=log)})
        return 0

    ref = args.approve or args.request_changes
    if ref:
        text = "" if args.approve else sys.stdin.buffer.read().decode("utf-8", "replace")
        writes, seen = [], {}

        def tracked(cmd, payload=None):
            # A PATCH, DELETE or POST (`--input` sends a body), counted before it runs: once one
            # starts, a failure can no longer say nothing was written.
            if "-X" in cmd or "--input" in cmd:
                writes.append(cmd[1:4])
            return gh(cmd, payload=payload)

        try:
            reply({"ok": True, **answer(tracked, "approve" if args.approve else "changes", ref, args.head,
                                         args.shown, text, seen)})
            return 0
        except (ActionError,) + READ_ERRORS as exc:
            msg = str(exc) or type(exc).__name__
            log(f"{ref}: {msg}")
            m = PR_REF_RE.fullmatch(ref)
            # So the mod shows the PR as GitHub has it now, as the page does after a refusal: as
            # loaded when nothing was written since, else read again.
            fresh = seen.get("item")
            if writes or fresh is None:
                try:
                    viewer = seen.get("viewer") or (gh(["api", "user"]) or {}).get("login")
                    fresh = load(gh, viewer, m.group(1), int(m.group(2))) if m and viewer else None
                except READ_ERRORS:
                    fresh = None
            reply({"ok": False, "error": msg, "written": bool(writes), "item": fresh and as_json(fresh)})
            return 1

    try:
        viewer, items = build_queue(gh, DEFAULT_OWNERS, DEFAULT_REPOS, log)
    except GhError as exc:
        log(f"could not build the queue: {exc}")
        if args.json:
            reply({"ok": False, "error": str(exc)})
        return 1
    waits = build_waits(gh, sy or run_switchyard, DEFAULT_OWNERS, DEFAULT_REPOS,
                        {it["url"] for it in items}, log)
    sessions = build_sessions(agents or run_agents, log=log)
    if args.json:
        reply({"ok": True, "items": [as_json(it) for it in items], "switchyard": waits, "sessions": sessions})
        return 0
    if not items:
        print("Nothing awaits your sign-off.")
        print(waits_text(waits))
        print(sessions_text(sessions))
        return 0
    print(table(items))
    print(waits_text(waits))
    print(sessions_text(sessions))
    if args.list:
        return 0
    q = Queue(gh, viewer, items, waits=waits, sessions=sessions)
    server, url = start_server(q)
    threading.Thread(target=_idle_watch, args=(q, server, IDLE_SECONDS), daemon=True).start()
    # Flushed: under a background task stdout is a buffered pipe, and `serve_forever` blocks (#1653).
    print(f"\nSign-off queue: {url}\nStops after {IDLE_SECONDS // 60} idle minutes, from the page, or Ctrl+C.",
          flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    print(f"Stopped. {tally(q.done, len(items))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
