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

Not Windows: prints a line and exits 0. Toasts go through `_toast.py`; a failed one is logged in
`~/.claude/scratch/signoff-notify/notify.log`.
"""
import argparse
import contextlib
import hashlib
import os
import re
import sys
import time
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


def toast_for(title: str, url: str, environ=None) -> str:
    """The approval happens in the Claude session or on the readout, so clicking opens that session."""
    target = session_uri(environ)
    return _toast.toast_xml(f"Sign-off waiting: {title}",
                            "Approve in the Claude session, or tick Approve merge in the readout on GitHub.",
                            launch=target, actions=[("Open Claude", target), ("Read on GitHub", url)],
                            reminder=True)


def default_toaster(title: str, url: str) -> bool:
    ok, err = _toast.show(toast_for(title, url), tag=tag_for(url), group=GROUP)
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
          clearer=clear, delay=0) -> int:
    """Notify, then repeat while the user is active. Returns the number of notifications shown.

    With `delay`, the first notification waits that many seconds, and a stop file that appears
    meanwhile ends the watch with none shown: the manager's dialog was answered first."""
    stop = stop_file(url)
    begin = clock()
    while clock() - begin < delay:
        sleep(min(POLL, delay - (clock() - begin)))
        if stop.exists():
            return 0
    shown = 1 if toaster(title, url) else 0
    if once:
        return shown
    start = last = clock()
    while clock() - start < max_minutes * 60:
        sleep(POLL)
        if stop.exists():
            # A notification this loop was still showing when --stop cleared the last one would
            # outlive the answer, so clear again on the way out.
            clearer(url)
            break
        now = clock()
        if now - last >= interval:
            last = now
            secs = idle()
            if secs is not None and secs < interval:
                shown += 1 if toaster(title, url) else 0
    return shown


def stop(url: str) -> None:
    """Write the stop file and clear the PR's notification, so an answered one doesn't linger."""
    stop_dir().mkdir(parents=True, exist_ok=True)
    stop_file(url).write_text("stop\n", encoding="utf-8")
    clear(url)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url")
    p.add_argument("--title", default="design sign-off")
    p.add_argument("--once", action="store_true")
    p.add_argument("--stop", metavar="URL")
    p.add_argument("--delay", type=float, default=0, metavar="SECONDS")
    p.add_argument("--coordinator", metavar="SESSION_ID")
    a = p.parse_args(argv)
    if a.stop:
        stop(a.stop)
        print(f"[signoff-notify] stop requested for {a.stop}")
        return 0
    if not a.url:
        p.error("--url is required unless --stop is given")
    if a.coordinator:
        note = (f"coordinated by {a.coordinator}: no notification here for {a.url}; "
                "the coordinator shows it once its sign-off dialog is on screen")
        log(note)
        print(f"[signoff-notify] {note}")
        return 0
    if sys.platform != "win32":
        print(f"[signoff-notify] not Windows; no notification for {a.url}")
        return 0
    with contextlib.suppress(OSError):
        stop_file(a.url).unlink()
    shown = watch(a.url, a.title, once=a.once, delay=max(a.delay, 0))
    print(f"[signoff-notify] {shown} notification(s) shown for {a.url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
