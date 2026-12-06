#!/usr/bin/env python3
"""Windows notification that a PR is waiting on the user's design sign-off (ADR-170, dev-env#1459).

Purpose: run by the `/signoff` skill in the background while its approve/hold dialog is open. Shows
a notification at once, then repeats it about every 2 minutes while there was keyboard or mouse
input since the last one (the ADR-164 pattern: the app suppresses its own notifications while the
user is active in it). Stops when the stop file appears, or after --max-minutes.

  signoff-notify.py --url <readout URL> --title <text>   notify, then repeat until stopped

Clicking the notification, or its Open Claude button, opens the Claude app (`claude:`), where the
approve/hold dialog waits; Read on GitHub opens --url, the readout comment on the PR.

  signoff-notify.py --url <PR URL> --title <text> --once   notify once and exit
  signoff-notify.py --stop <PR URL>                  create the stop file (call after the answer)

Not Windows: prints a line and exits 0. Toasts are shown with deploy-approval-notifier.py's
`toast_xml`/`show_toast`, so a failed toast is logged in that notifier's notifier.log.
"""
import argparse
import contextlib
import importlib.util
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _winsubp  # noqa: E402,F401 -- no console flash

INTERVAL = 120           # Seconds between reminders (ADR-164: about every 2 minutes).
MAX_MINUTES = 30         # The dialog can sit unanswered; stop reminding after this.
POLL = 5                 # Seconds between stop-file checks.
DIR_OVERRIDE_ENV = "SIGNOFF_NOTIFY_DIR_OVERRIDE"
# The Claude desktop app registers the `claude:` URL scheme; opening it brings the app forward. No
# link to a specific session is known, so the toast's text names the PR instead.
CLAUDE_URI = "claude:"


def stop_dir() -> Path:
    override = os.environ.get(DIR_OVERRIDE_ENV)
    return Path(override) if override else Path.home() / ".claude" / "scratch" / "signoff-notify"


def stop_file(url: str) -> Path:
    return stop_dir() / (re.sub(r"[^A-Za-z0-9]+", "_", url).strip("_") + ".stop")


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


def _notifier():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy-approval-notifier.py")
    spec = importlib.util.spec_from_file_location("deploy_approval_notifier", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def toast_for(n, title: str, url: str) -> str:
    """The approval happens in the Claude session or on the readout, so clicking opens Claude."""
    return n.toast_xml(f"Sign-off waiting: {title}",
                       "Approve in the Claude session, or tick Approve merge in the readout on GitHub.",
                       launch=CLAUDE_URI, actions=[("Open Claude", CLAUDE_URI), ("Read on GitHub", url)],
                       reminder=True)


def default_toaster(title: str, url: str) -> bool:
    n = _notifier()
    return n.show_toast(toast_for(n, title, url))


def watch(url, title, toaster=default_toaster, idle=idle_seconds, sleep=time.sleep,
          clock=time.monotonic, interval=INTERVAL, max_minutes=MAX_MINUTES, once=False) -> int:
    """Notify, then repeat while the user is active. Returns the number of notifications shown."""
    stop = stop_file(url)
    shown = 1 if toaster(title, url) else 0
    if once:
        return shown
    start = last = clock()
    while clock() - start < max_minutes * 60:
        sleep(POLL)
        if stop.exists():
            break
        now = clock()
        if now - last >= interval:
            last = now
            secs = idle()
            if secs is not None and secs < interval:
                shown += 1 if toaster(title, url) else 0
    return shown


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url")
    p.add_argument("--title", default="design sign-off")
    p.add_argument("--once", action="store_true")
    p.add_argument("--stop", metavar="URL")
    a = p.parse_args(argv)
    if a.stop:
        stop_dir().mkdir(parents=True, exist_ok=True)
        stop_file(a.stop).write_text("stop\n", encoding="utf-8")
        print(f"[signoff-notify] stop requested for {a.stop}")
        return 0
    if not a.url:
        p.error("--url is required unless --stop is given")
    if sys.platform != "win32":
        print(f"[signoff-notify] not Windows; no notification for {a.url}")
        return 0
    with contextlib.suppress(OSError):
        stop_file(a.url).unlink()
    shown = watch(a.url, a.title, once=a.once)
    print(f"[signoff-notify] {shown} notification(s) shown for {a.url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
