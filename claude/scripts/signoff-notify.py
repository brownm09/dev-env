#!/usr/bin/env python3
"""Windows notification that a PR is waiting on the user's design sign-off (ADR-170, dev-env#1459).

Purpose: run by the `/signoff` skill in the background while its approve/hold dialog is open. Shows
a notification at once, then repeats it about every 2 minutes while there was keyboard or mouse
input since the last one (the ADR-164 pattern: the app suppresses its own notifications while the
user is active in it). Stops when the stop file appears, or after --max-minutes.

  signoff-notify.py --url <readout or PR URL> --title <text>          notify, repeat until stopped
  signoff-notify.py --url <readout or PR URL> --title <text> --once   notify once and exit
  signoff-notify.py --stop <readout or PR URL>                        stop, and clear the notification
  ... --delay <seconds>            wait before the first notification; a --stop meanwhile shows none
  ... --coordinator <session id>   show nothing: a coordinated session leaves the notification to its
                                   coordinator, which shows it once its own sign-off dialog is on
                                   screen (dev-env#1854); prints and logs the skip

This is the one entry point for the sign-off notification, whoever shows it (the asking session, or
a `/workstreams` manager relaying the sign-off), so a change to the notification lands once.

Either URL form names the same PR: the stop file and the notification's tag are keyed on the
owner, repo and PR number, so `--stop` with the PR URL stops a watcher started with the readout's.
Each repeat replaces the previous notification instead of stacking another.

Clicking the notification, or its Open Claude button, opens the Claude session that started this
script (`claude://code/continue?session=<CLAUDE_CODE_HOST_SESSION_ID>`), where the approve/hold
dialog waits, or just the app (`claude:`) when that variable holds no desktop session id; Read on
GitHub opens --url.

Approve merge button (dev-env#1863, ADR-170 Amendment 8; the owner, 2027-01-01: "signoff
notification should have an approve button like deploy notifications"). When the watcher starts
(not --once, not --coordinator), it reads the PR once. If the PR is open and the readout for its
head commit has an unticked box, it records the head commit, the readout's fingerprint and a
one-time nonce in `state.json`, and the notification gets Approve merge and Review buttons (Review
opens --url) beside Open Claude. Otherwise the notification keeps the buttons above.

  signoff-notify.py --approve signoff-approve:<owner>/<repo>/<N>/<head>/<nonce>
        The button's handler, run by the `signoff-approve:` URL scheme that
        register-deploy-approval-notifier.ps1 registers. Ticks the readout's box through
        signoff-queue.py's guarded tick, only when the nonce and head match the notification on
        record, the PR is still open at that commit, the box is unticked and the readout is
        unchanged. Otherwise it writes nothing and a "Merge not approved" notification says why.
        Success spends the nonce and stops the watcher. `--stop` spends it too.
  signoff-notify.py --test-toast --url <readout URL>
        Shows the real notification with a nonce that matches nothing: pressing Approve merge goes
        through the URL scheme and ends in a refusal, approving nothing.
  signoff-notify.py --test-push --url <readout URL>
        The same, on the phone, then listens for the tap for up to 3 minutes.

Phone (ntfy): when `~/.claude/deploy-approval-notifier.json` has an "ntfy" block (ADR-163,
dev-env#1511), the first notification is also pushed with the same two buttons. Approve merge
publishes "signoff-approve <owner>/<repo>/<N>/<head>/<nonce>" to the reply topic, which the
watcher reads about every 30 seconds while it runs, through the same --approve checks. The deploy
notifier ignores these replies, and this script ignores its replies.

Not Windows: prints a line and exits 0. Toasts go through `_toast.py`; a failed one, and every
approval or refusal, is logged in `~/.claude/scratch/signoff-notify/notify.log`. The nonces live in
`~/.claude/signoff-notify/state/<owner>_<repo>_<N>.json`, one file per PR, outside scratch.
"""
import argparse
import contextlib
import hashlib
import hmac
import importlib.util
import json
import os
import re
import secrets
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _winsubp  # noqa: E402,F401 -- no console flash
import _toast  # noqa: E402

INTERVAL = 120           # Seconds between reminders (ADR-164: about every 2 minutes).
MAX_MINUTES = 30         # The dialog can sit unanswered; stop reminding after this.
POLL = 5                 # Seconds between stop-file checks.
DIR_OVERRIDE_ENV = "SIGNOFF_NOTIFY_DIR_OVERRIDE"
GROUP = "signoff"
# The Claude desktop app registers the `claude:` URL scheme; opening it brings the app forward.
# `claude://code/continue?session=<id>` also opens one session, by the `local_` id the app gives
# every desktop session in CLAUDE_CODE_HOST_SESSION_ID (dev-env#1492). The link is undocumented
# (read from the app's URL handler, 18.19841.1), so anything else falls back to `claude:`.
CLAUDE_URI = "claude:"
SESSION_ENV = "CLAUDE_CODE_HOST_SESSION_ID"
_SESSION_RE = re.compile(r"^local_[A-Za-z0-9-]{1,64}$")  # The app's own check on ?session=.
_PR_RE = re.compile(r"github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)", re.IGNORECASE)
SCHEME = "signoff-approve"
REPLY_PREFIX = SCHEME + " "
REPLY_POLL = 30          # Seconds between reads of the phone's reply topic while the watcher runs.
REPLY_LIMIT = 10         # Replies handled per read; more than one person taps is a flood.
PUSH_ATTEMPTS = 3        # Phone pushes tried, one per notification shown, before giving up.
TEST_LISTEN = 180        # Seconds --test-push listens for the tap.
TEST_NONCE = "test-nonce-matches-nothing"
REPLY_BUDGET = 60        # Seconds of tap handling per read; the rest wait for the next read.
_PATH = (r"(?P<path>(?P<owner>[A-Za-z0-9_.-]+)/(?P<name>[A-Za-z0-9_.-]+)/(?P<number>\d{1,10})"
         r"/(?P<head>[0-9a-f]{40})/(?P<nonce>[A-Za-z0-9_-]{1,64}))")
_URI_RE = re.compile(r"^" + SCHEME + ":" + _PATH + r"/?$")
_REPLY_RE = re.compile(r"^" + REPLY_PREFIX + _PATH + r"$")
_MESSAGE_ID = re.compile(r"^[A-Za-z0-9]{1,32}$")


def stop_dir() -> Path:
    override = os.environ.get(DIR_OVERRIDE_ENV)
    return Path(override) if override else Path.home() / ".claude" / "scratch" / "signoff-notify"


def pr_key(url: str) -> str:
    """`owner_repo_N` from a PR or readout-comment URL, else the URL made filename-safe."""
    m = _PR_RE.search(url or "")
    raw = f"{m.group(1)}_{m.group(2)}_{m.group(3)}".lower() if m else (url or "")
    return re.sub(r"[^A-Za-z0-9]+", "_", raw).strip("_")


def stop_file(url: str) -> Path:
    return stop_dir() / (pr_key(url) + ".stop")


def tag_for(url: str) -> str:
    """A short, stable toast tag for the PR (Windows caps a tag at 64 characters)."""
    return hashlib.sha1(pr_key(url).encode("utf-8")).hexdigest()[:16]


def log(message: str) -> None:
    with contextlib.suppress(OSError):
        stop_dir().mkdir(parents=True, exist_ok=True)
        with open(stop_dir() / "notify.log", "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {message}\n")


# --- The Approve merge button's record (dev-env#1863) -------------------------------------------


def _module(name: str, filename: str):
    """A sibling script whose file name has a hyphen, loaded once."""
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, os.path.join(os.path.dirname(os.path.abspath(__file__)), filename))
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def _queue():
    """signoff-queue.py: its `load` reads a PR as the gate does, and its `approve` is the guarded tick."""
    return _module("signoff_queue", "signoff-queue.py")


def _deploy():
    """deploy-approval-notifier.py, for its ntfy config and push (ADR-163)."""
    return _module("deploy_approval_notifier", "deploy-approval-notifier.py")


def state_dir() -> Path:
    """Outside scratch, as ADR-163 keeps the deploy nonces; the test override keeps both together."""
    override = os.environ.get(DIR_OVERRIDE_ENV)
    return (Path(override) if override else Path.home() / ".claude" / "signoff-notify") / "state"


def record_path(url: str) -> Path:
    # One file per PR: the watchers, --stop and --approve for different PRs never write the same file.
    return state_dir() / (pr_key(url) + ".json")


def load_record(url: str) -> "dict | None":
    try:
        data = json.loads(record_path(url).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log(f"{record_path(url).name} unreadable ({exc}); its Approve merge button will be refused")
        return None
    return data if isinstance(data, dict) else None


def save_record(url: str, record: dict) -> bool:
    try:
        state_dir().mkdir(parents=True, exist_ok=True)
        tmp = record_path(url).with_name(f"{record_path(url).stem}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(record, indent=2), encoding="utf-8")
        os.replace(tmp, record_path(url))
    except OSError as exc:
        log(f"could not save {record_path(url).name}: {exc}")
        return False
    return True


def forget(url: str) -> None:
    """Spend the PR's nonce, so its Approve merge button stops working."""
    try:
        record_path(url).unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        log(f"could not spend the nonce in {record_path(url).name}: {exc}")


def read_pr(url: str, gh=None) -> "dict | None":
    """The PR as signoff-queue.py reads it, with the viewer's login, or None (logged) when unreadable."""
    m = _PR_RE.search(url or "")
    if not m:
        log(f"no Approve merge button for {url}: not a PR URL")
        return None
    sq = _queue()
    gh = gh or sq.run_gh
    try:
        viewer = (gh(["api", "user"]) or {}).get("login")
        if not viewer:
            raise sq.GhError("GitHub did not say which account gh runs as")
        item = sq.load(gh, viewer, f"{m.group(1)}/{m.group(2)}", int(m.group(3)))
    except sq.READ_ERRORS as exc:
        log(f"no Approve merge button for {url}: could not read the PR ({exc})")
        return None
    item["viewer"] = viewer
    return item


def read_readout(url: str, gh=None) -> "dict | None":
    """The PR's head and readout, when it is open and the readout for its head has an unticked box."""
    item = read_pr(url, gh)
    if item is None:
        return None
    if item["state"] != "open" or item["status"] != "ready":
        log(f"no Approve merge button for {url}: the PR is {item['state']}, readout {item['status']}")
        return None
    return {"repo": item["repo"], "number": item["number"], "head": item["head"], "viewer": item["viewer"],
            "digest": _queue().digest(item["readout"]["body"]), "readout": item["readout"]["url"] or url}


def prepare(url: str, gh=None) -> "dict | None":
    """Record a fresh nonce for the PR's readout, or None when it gets no Approve merge button."""
    record = read_readout(url, gh)
    if record is None:
        return None
    record.update(nonce=secrets.token_urlsafe(16), notified_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
    if not save_record(url, record):
        return None
    if stop_file(url).exists():
        # The dialog was answered while the PR was being read: the button must not outlive it.
        forget(url)
        return None
    return record


def approve_path(record: dict, nonce: "str | None" = None) -> str:
    return f"{record['repo']}/{record['number']}/{record['head']}/{nonce or record['nonce']}"


def approve_uri(record: dict, nonce: "str | None" = None) -> str:
    return f"{SCHEME}:{approve_path(record, nonce)}"


def idle_seconds():
    """Seconds since the last keyboard or mouse input in this session, or None off Windows."""
    if sys.platform != "win32":
        return None
    import ctypes

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(info)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return None
    return ((ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0


def session_uri(environ=None) -> str:
    """A link to the session that asked for sign-off, or `claude:` outside a desktop session."""
    sid = (os.environ if environ is None else environ).get(SESSION_ENV, "")
    return f"claude://code/continue?session={sid}" if _SESSION_RE.match(sid) else CLAUDE_URI


def toast_for(title: str, url: str, environ=None, approve: "str | None" = None) -> str:
    """Clicking opens the asking session. With an `approve` URI, Approve merge and Review (the
    readout) come first, in the deploy notification's order (ADR-163)."""
    target = session_uri(environ)
    if approve:
        return _toast.toast_xml(f"Sign-off waiting: {title}",
                                "Approve merge here, answer in the Claude session, or tick the box in the readout.",
                                launch=target, reminder=True,
                                actions=[("Approve merge", approve), ("Review", url), ("Open Claude", target)])
    return _toast.toast_xml(f"Sign-off waiting: {title}",
                            "Approve in the Claude session, or tick Approve merge in the readout on GitHub.",
                            launch=target, actions=[("Open Claude", target), ("Read on GitHub", url)],
                            reminder=True)


def default_toaster(title: str, url: str) -> bool:
    # The button appears only while the PR's nonce is on record, so a repeat after --stop or an
    # approval has none.
    record = load_record(url)
    xml = toast_for(title, url, approve=approve_uri(record) if record else None)
    ok, err = _toast.show(xml, tag=tag_for(url), group=GROUP)
    if not ok:
        log(f"toast {err} for {url}" if err.startswith("held:") else f"toast failed for {url}: {err}")
    return ok


def clear(url: str) -> None:
    """Remove the PR's notification from the screen and the notification history (Windows)."""
    if sys.platform == "win32":
        ok, err = _toast.remove(tag_for(url), GROUP)
        if not ok:
            log(f"could not clear the notification for {url}: {err}")


def watch(url, title, toaster=default_toaster, idle=idle_seconds, sleep=time.sleep,
          clock=time.monotonic, interval=INTERVAL, max_minutes=MAX_MINUTES, once=False,
          clearer=clear, delay=0, replies=None, reply_poll=REPLY_POLL) -> int:
    """Notify, then repeat while the user is active. Returns the number of notifications shown.

    With `delay`, the first notification waits that many seconds, and a stop file that appears
    meanwhile ends the watch with none shown: the manager's dialog was answered first. `replies`,
    when given, reads the phone's Approve merge taps every `reply_poll` seconds."""
    stop = stop_file(url)
    begin = clock()
    while clock() - begin < delay:
        sleep(min(POLL, delay - (clock() - begin)))
        if stop.exists():
            return 0
    shown = 1 if toaster(title, url) else 0
    if once:
        return shown
    start = last = last_reply = clock()
    while clock() - start < max_minutes * 60:
        sleep(POLL)
        if stop.exists():
            # A notification this loop was still showing when --stop cleared the last one would
            # outlive the answer, so clear again on the way out.
            clearer(url)
            break
        now = clock()
        if replies is not None and now - last_reply >= reply_poll:
            last_reply = now
            try:
                replies()  # An approval writes the stop file, which ends the loop next time round.
            except Exception:  # noqa: BLE001 -- the phone path must never stop the reminders
                log("reading phone replies crashed: " + traceback.format_exc().strip().replace("\n", " | "))
            if stop.exists():
                clearer(url)
                break
        if now - last >= interval:
            last = now
            secs = idle()
            if secs is not None and secs < interval:
                shown += 1 if toaster(title, url) else 0
    return shown


def stop(url: str) -> None:
    """Write the stop file, spend the nonce and clear the PR's notification, so an answered one
    doesn't linger and its Approve merge button stops working."""
    stop_dir().mkdir(parents=True, exist_ok=True)
    stop_file(url).write_text("stop\n", encoding="utf-8")
    forget(url)
    clear(url)


# --- The Approve merge handler (dev-env#1863) ---------------------------------------------------


def show_outcome(xml: str) -> bool:
    """An approval's outcome, untagged so clearing the reminder doesn't clear it."""
    ok, err = _toast.show(xml)
    if not ok:
        log(f"outcome toast {err}")
    return ok


def tell(title: str, body: str, link: "str | None", toaster, pusher=None) -> None:
    """Report an outcome as a toast, and to the phone when the tap came from there."""
    toaster(_toast.toast_xml(title, body, launch=link))
    if pusher is not None:
        pusher(title, body, link)


def refuse(reason: str, link: "str | None", toaster, pusher=None) -> int:
    log(f"approve refused: {reason}")
    tell("Merge not approved", reason, link, toaster, pusher)
    return 1


def approve(uri: str, gh=None, toaster=show_outcome, pusher=None) -> int:
    """Tick the readout's Approve merge box for a button this machine showed. 0 when ticked."""
    m = _URI_RE.match((uri or "").strip())
    if not m:
        return refuse("The Approve merge link was malformed.", None, toaster, pusher)
    number, head, nonce = m.group("number"), m.group("head"), m.group("nonce")
    url = f"https://github.com/{m.group('owner')}/{m.group('name')}/pull/{number}"
    record = load_record(url)
    if (not isinstance(record, dict) or not hmac.compare_digest(str(record.get("nonce", "")), nonce)
            or record.get("head") != head):
        return refuse("This button doesn't match a sign-off notification on record: it was answered, "
                      "stopped, replaced or timed out. Open the readout to approve.", url, toaster, pusher)
    link = record.get("readout") or url
    sq = _queue()
    gh = gh or sq.run_gh
    writes = []

    def tracked(cmd, payload=None):
        if "-X" in cmd:  # Counted before it runs: once a write starts, a failure can't say nothing was written.
            writes.append(cmd)
        return gh(cmd, payload=payload)

    try:
        viewer = record.get("viewer") or (tracked(["api", "user"]) or {}).get("login")
        if not viewer:
            raise sq.GhError("GitHub did not say which account gh runs as")
        item = sq.load(tracked, viewer, record["repo"], int(number))
        if item["state"] != "open":
            return refuse(f"{record['repo']}#{number} is {item['state']}, so there is no merge to approve.",
                          link, toaster, pusher)
        if item["head"] != head:
            return refuse(f"A commit was pushed after this notification, so its readout no longer covers the "
                          f"PR. Run /signoff {url} for the new commit.", link, toaster, pusher)
        if item["status"] == "approved":
            return refuse("The readout's Approve merge box is already ticked.", link, toaster, pusher)
        if item["status"] != "ready":
            return refuse("The readout for this commit has no Approve merge box to tick.", link, toaster, pusher)
        if sq.digest(item["readout"]["body"]) != record.get("digest"):
            return refuse("The readout changed on GitHub after this notification was shown, so nothing was "
                          "written. Open it to read it again.", link, toaster, pusher)
        # Re-reads the head and the readout just before the write, for a change in the last moment.
        sq.approve(tracked, viewer, item, record.get("digest"))
    except (sq.ActionError,) + sq.READ_ERRORS as exc:
        if writes:
            log(f"approve of {url} wrote to GitHub, then failed: {exc}")
            tell("Sign-off approval unconfirmed", f"{str(exc)[:200]} Check the readout.", link, toaster, pusher)
            return 1
        if isinstance(exc, sq.ActionError):
            return refuse(str(exc)[:240], link, toaster, pusher)
        log(f"approve of {url}: GitHub read failed: {exc}")
        return refuse("Couldn't reach GitHub to check the PR (see notify.log). Open the readout to approve.",
                      link, toaster, pusher)
    stop(url)  # Spends the nonce and ends the watcher, as answering the dialog would.
    log(f"approved {record['repo']}#{number} at {head[:7]} from the {'phone' if pusher else 'notification'}")
    tell("Sign-off approved", f"{record['repo']}#{number}: Approve merge is ticked for {head[:7]}. "
         "Answer the session's dialog to carry on.", link, toaster, pusher)
    return 0


# --- Phone (ntfy, ADR-163's topics) -------------------------------------------------------------


def push_waiting(cfg: dict, title: str, url: str, record: dict, fetch=None, test=False,
                 nonce: "str | None" = None) -> bool:
    dn = _deploy()
    approve_action = {"action": "http", "label": "Approve merge", "url": f"{cfg['server']}/{cfg['reply_topic']}",
                      "method": "POST", "body": REPLY_PREFIX + approve_path(record, nonce), "clear": True}
    review_action = {"action": "view", "label": "Review", "url": url}
    after = ("This is a test: Approve merge here approves nothing, and a \"Merge not approved\" "
             "notification follows." if test else
             f"Approve merge works while the reminders run (up to {MAX_MINUTES} minutes) and takes effect "
             "within about 30 seconds; a second notification confirms it.")
    ok = dn.push(cfg, ("Test: " if test else "") + f"Sign-off waiting: {title}", after, url,
                 actions=[approve_action, review_action], fetch=fetch or dn.http_request)
    if not ok:
        log(f"phone push failed for {url} (see deploy-approval-notifier's notifier.log)")
    return ok


def reply_reader(cfg: dict, handle, fetch=None, since: "str | None" = None, only: "str | None" = None,
                 clock=time.monotonic, budget: float = REPLY_BUDGET):
    """A function that passes each Approve merge tap published since the last call to `handle`.
    Other messages on the shared reply topic (the deploy notifier's) are skipped, and with `only`
    (a PR URL) so are other PRs' taps: each PR's own watcher answers them. Handling stops once
    `budget` seconds are spent, leaving the rest for the next read."""
    dn = _deploy()
    fetch = fetch or dn.http_request
    cursor = {"since": since or str(int(time.time()))}
    own = pr_key(only) if only else None

    def read() -> int:
        begin = clock()
        status, text = fetch("GET", f"{cfg['server']}/{cfg['reply_topic']}/json?poll=1&since={cursor['since']}")
        if status != 200:
            log(f"phone reply poll failed: HTTP {status} {text.strip()[:200]}")
            return 0
        handled = 0
        for line in text.splitlines():
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if not (isinstance(message, dict) and message.get("event") == "message"
                    and isinstance(message.get("id"), str) and _MESSAGE_ID.match(message["id"])):
                continue
            match = _REPLY_RE.match(str(message.get("message", "")).strip())
            url = (f"https://github.com/{match.group('owner')}/{match.group('name')}/pull/{match.group('number')}"
                   if match else None)
            if match and (own is None or pr_key(url) == own) and clock() - begin >= budget:
                break  # Before the cursor moves, so this tap is read again next time.
            cursor["since"] = message["id"]  # Before handling, so a reply that crashes the handler isn't retried.
            if not match or (own is not None and pr_key(url) != own):
                continue
            if handled >= REPLY_LIMIT:
                log("skipped a phone reply over the per-read limit")
                continue
            handled += 1
            log(f"phone reply {message['id']}: {match.group('owner')}/{match.group('name')}#{match.group('number')}")
            handle(f"{SCHEME}:{match.group('path')}")
        return handled
    return read


def phone_approver(cfg: dict, fetch=None):
    """`approve` for a tap from the phone, which also hears the outcome there."""
    dn = _deploy()
    return lambda uri: approve(uri, pusher=lambda title, body, link: dn.push(
        cfg, title, body, link, fetch=fetch or dn.http_request))


# --- Test modes -------------------------------------------------------------------------------


def test_toast(url: str, title: str) -> int:
    # The PR's head is enough: the test nonce matches nothing, so no readout is needed yet.
    record = read_pr(url)
    if record is None:
        print(f"Could not read {url} (see {stop_dir() / 'notify.log'}).")
        return 1
    ok = show_outcome(toast_for("Test: " + title, url, approve=approve_uri(record, TEST_NONCE)))
    print(f"Test notification for {url}: {'shown' if ok else 'FAILED (see notify.log)'}. Press Approve merge: "
          "a \"Merge not approved\" notification should follow, and the readout stays unticked.")
    return 0 if ok else 1


def test_push(url: str, title: str, sleep=time.sleep, clock=time.monotonic) -> int:
    cfg = _deploy().ntfy_config()
    if not cfg:
        print("Phone pushes are off. Run: py -3 ~/.claude/scripts/deploy-approval-notifier.py --ntfy-setup")
        return 1
    record = read_pr(url)
    if record is None:
        print(f"Could not read {url} (see {stop_dir() / 'notify.log'}).")
        return 1
    since = str(int(time.time()))
    if not push_waiting(cfg, title, url, record, test=True, nonce=TEST_NONCE):
        print("Test push FAILED (see deploy-approval-notifier's notifier.log).")
        return 1
    print(f"Test push sent to topic {cfg['topic']}. Tap Approve merge on the phone within "
          f"{TEST_LISTEN // 60} minutes: a \"Merge not approved\" push should follow.", flush=True)
    read = reply_reader(cfg, phone_approver(cfg), since=since, only=url)
    begin = clock()
    while clock() - begin < TEST_LISTEN:
        sleep(10)
        if read():
            return 0
    print("No tap heard.")
    return 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url")
    p.add_argument("--title", default="design sign-off")
    p.add_argument("--once", action="store_true")
    p.add_argument("--stop", metavar="URL")
    p.add_argument("--delay", type=float, default=0, metavar="SECONDS")
    p.add_argument("--coordinator", metavar="SESSION_ID")
    p.add_argument("--approve", metavar="URI")
    p.add_argument("--test-toast", action="store_true")
    p.add_argument("--test-push", action="store_true")
    a = p.parse_args(argv)
    if a.approve is not None:
        return approve(a.approve)
    if a.stop:
        stop(a.stop)
        print(f"[signoff-notify] stop requested for {a.stop}")
        return 0
    if not a.url:
        p.error("--url is required unless --stop or --approve is given")
    if a.coordinator:
        note = (f"coordinated by {a.coordinator}: no notification here for {a.url}; "
                "the coordinator shows it once its sign-off dialog is on screen")
        log(note)
        print(f"[signoff-notify] {note}")
        return 0
    if sys.platform != "win32":
        print(f"[signoff-notify] not Windows; no notification for {a.url}")
        return 0
    if a.test_toast:
        return test_toast(a.url, a.title)
    if a.test_push:
        return test_push(a.url, a.title)
    with contextlib.suppress(OSError):
        stop_file(a.url).unlink()
    if a.once:
        # The after-the-fact notice for a merged PR has no merge left to approve, so no record a
        # past watcher left may put an Approve merge button on it.
        forget(a.url)
        record = None
    else:
        record = prepare(a.url)
    cfg = _deploy().ntfy_config() if record else None
    toaster, replies, pushes = default_toaster, None, []
    if cfg:
        def push() -> None:
            # Tried with the first notification, then on each reply beat until one lands, so a
            # failed push is retried while the owner is away and no reminder repeats.
            if not any(pushes) and len(pushes) < PUSH_ATTEMPTS and load_record(a.url):
                pushes.append(push_waiting(cfg, a.title, record["readout"], record))

        def toaster(title, url):  # noqa: F811 -- the default, plus the phone push
            ok = default_toaster(title, url)
            push()
            return ok
        read = reply_reader(cfg, phone_approver(cfg), only=a.url)

        def replies():
            push()
            return read()
    shown = watch(a.url, a.title, toaster=toaster, once=a.once, delay=max(a.delay, 0), replies=replies)
    if record is not None and not stop_file(a.url).exists():
        # The reminders timed out unanswered: spend the nonce, as nothing reads the phone now.
        forget(a.url)
        if any(pushes):
            _deploy().push(cfg, f"Sign-off still waiting: {a.title}",
                           "The reminders stopped, so the Approve merge button no longer works. "
                           "Tick the box in the readout or answer the Claude session.", record["readout"])
    print(f"[signoff-notify] {shown} notification(s) shown for {a.url}")
    return 0


def guarded_main(argv=None, entry=main, toaster=show_outcome) -> int:
    """pyw has no console, so an uncaught error in the URL-scheme handler would vanish: log it, and
    tell the person who pressed Approve merge."""
    try:
        return entry(argv)
    except Exception:  # noqa: BLE001 -- last-resort report; there's no console to show it
        log("crash: " + traceback.format_exc().strip().replace("\n", " | "))
        if "--approve" in (argv if argv is not None else sys.argv):
            toaster(_toast.toast_xml("Merge not approved", "The sign-off notifier hit an internal error "
                                     "(see notify.log). Open the readout to approve it."))
        return 1


if __name__ == "__main__":
    sys.exit(guarded_main())
