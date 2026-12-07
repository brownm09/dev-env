#!/usr/bin/env python3
"""Windows toast notifications shared by the notifiers (dev-env#1459).

Purpose: builds toast XML and shows or removes a toast through PowerShell's WinRT bindings, for
`deploy-approval-notifier.py` and `signoff-notify.py`. Import-only, no main(). Each caller logs a
failure in its own log; `show` and `remove` return (ok, error text).

A toast shown with a `tag` replaces the previous toast with the same tag and group, so a repeated
reminder doesn't stack, and `remove` clears it from the notification history once it's answered.
"""
import os
import re
import subprocess
from xml.sax.saxutils import escape, quoteattr

import _winsubp  # noqa: F401 -- no console flash when PowerShell starts

# PowerShell's AUMID, as docker-watchdog.py uses: an unpackaged script has none of its own.
APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
# Characters XML 1.0 forbids; LoadXml rejects a toast containing any of them.
_XML_INVALID = re.compile("[^\x09\x0a\x0d\x20-퟿-�\U00010000-\U0010ffff]")

_SHOW_SCRIPT = r"""
$null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]
$null = [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime]
$xml = [Windows.Data.Xml.Dom.XmlDocument]::new()
$xml.LoadXml($env:TOAST_XML)
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
if ($env:TOAST_TAG) { $toast.Tag = $env:TOAST_TAG; $toast.Group = $env:TOAST_GROUP }
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:TOAST_APP_ID).Show($toast)
"""

_REMOVE_SCRIPT = r"""
$null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]
[Windows.UI.Notifications.ToastNotificationManager]::History.Remove($env:TOAST_TAG, $env:TOAST_GROUP, $env:TOAST_APP_ID)
"""


def _run(args, env, timeout=30):
    try:
        proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env=env, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, "", str(exc)
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _text(value: str) -> str:
    return escape(_XML_INVALID.sub("", value))


def toast_xml(title: str, body: str, launch: "str | None" = None,
              actions: "list[tuple[str, str]] | None" = None, reminder: bool = False) -> str:
    """Build toast XML. `actions` are (label, protocol URI) buttons."""
    attrs = ""
    if launch:
        attrs += f" activationType=\"protocol\" launch={quoteattr(launch)}"
    if reminder:
        attrs += " scenario=\"reminder\""
    parts = [f"<toast{attrs}>", "<visual><binding template=\"ToastGeneric\">",
             f"<text>{_text(title)}</text>", f"<text>{_text(body)}</text>",
             "</binding></visual>"]
    if actions or reminder:
        parts.append("<actions>")
        for label, uri in actions or []:
            parts.append(f"<action content={quoteattr(label)} activationType=\"protocol\" "
                         f"arguments={quoteattr(uri)}/>")
        if reminder:
            # A reminder stays on screen until a button is pressed, so give it a way out.
            parts.append("<action content=\"Dismiss\" activationType=\"system\" arguments=\"dismiss\"/>")
        parts.append("</actions>")
    parts.append("</toast>")
    return "".join(parts)


def _powershell(script, env, runner):
    code, _, err = runner(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          env=dict(os.environ, TOAST_APP_ID=APP_ID, **env), timeout=30)
    return code == 0, err.strip()[:300]


def show(xml: str, tag: str = "", group: str = "", runner=_run) -> "tuple[bool, str]":
    """Show a toast; with a tag, replace the previous toast that has the same tag and group."""
    return _powershell(_SHOW_SCRIPT, {"TOAST_XML": xml, "TOAST_TAG": tag, "TOAST_GROUP": group}, runner)


def remove(tag: str, group: str, runner=_run) -> "tuple[bool, str]":
    """Remove a tagged toast from the notification history (and the screen)."""
    return _powershell(_REMOVE_SCRIPT, {"TOAST_TAG": tag, "TOAST_GROUP": group}, runner)
