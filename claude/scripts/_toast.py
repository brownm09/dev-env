#!/usr/bin/env python3
"""Windows toast notifications shared by the notifiers (dev-env#1459).

Purpose: builds toast XML and shows or removes a toast through PowerShell's WinRT bindings, for
`deploy-approval-notifier.py` and `signoff-notify.py`. Import-only, no main(). Each caller logs a
failure in its own log; `show` and `remove` return (ok, error text).

A toast shown with a `tag` replaces the previous toast with the same tag and group, so a repeated
reminder doesn't stack, and `remove` clears it from the notification history once it's answered.

While a Remote Desktop window is in front, `show` holds the toast: it shows nothing and returns
(False, "held: ..."), which both callers already retry, so it appears once the user switches away
(dev-env#1679). While Windows says notifications aren't wanted (`SHQueryUserNotificationState`:
a full-screen app, presentation mode, quiet time), a reminder is shown as an ordinary toast, so
Do Not Disturb sends it to the notification center instead of letting it through. Either check
that fails shows the toast as before.
"""
import ctypes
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


# Remote Desktop clients: Remote Desktop Connection, and the Remote Desktop / Windows App client.
REMOTE_DESKTOP_CLIENTS = ("mstsc.exe", "msrdc.exe")
QUNS_ACCEPTS_NOTIFICATIONS = 5
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def foreground_process() -> "str | None":
    """Full image path of the process that owns the foreground window, or None if unreadable."""
    try:
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        # Declare the handle types: ctypes' default int return would truncate a 64-bit handle.
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        user32.GetWindowThreadProcessId.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.QueryFullProcessImageNameW.argtypes = (ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p,
                                                        ctypes.POINTER(ctypes.c_ulong))
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_ulong(len(buf))
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return None
            return buf.value
        finally:
            kernel32.CloseHandle(handle)
    except (AttributeError, OSError):  # Not Windows, or the call itself failed.
        return None


def held(foreground=foreground_process) -> "str | None":
    """Why a toast should wait now, or None to show it."""
    path = foreground()
    name = os.path.basename(path or "").lower()
    if name in REMOTE_DESKTOP_CLIENTS:
        return f"held: Remote Desktop window in front ({name})"
    return None


def notification_state() -> "int | None":
    """SHQueryUserNotificationState's QUNS value, or None if it can't be read."""
    try:
        state = ctypes.c_int(0)
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) != 0:
            return None
        return state.value
    except (AttributeError, OSError):
        return None


def _quiet(xml: str) -> str:
    """The same toast without the reminder scenario and the Dismiss button it adds."""
    xml = xml.replace(" scenario=\"reminder\"", "", 1)
    xml = xml.replace("<action content=\"Dismiss\" activationType=\"system\" arguments=\"dismiss\"/>", "", 1)
    return xml.replace("<actions></actions>", "")


def _powershell(script, env, runner):
    code, _, err = runner(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          env=dict(os.environ, TOAST_APP_ID=APP_ID, **env), timeout=30)
    return code == 0, err.strip()[:300]


def show(xml: str, tag: str = "", group: str = "", runner=_run,
         hold=held, state=notification_state) -> "tuple[bool, str]":
    """Show a toast; with a tag, replace the previous toast that has the same tag and group.
    Returns (False, "held: ...") without showing it while a Remote Desktop window is in front."""
    reason = hold()
    if reason:
        return False, reason
    current = state()
    if current is not None and current != QUNS_ACCEPTS_NOTIFICATIONS:
        xml = _quiet(xml)
    return _powershell(_SHOW_SCRIPT, {"TOAST_XML": xml, "TOAST_TAG": tag, "TOAST_GROUP": group}, runner)


def remove(tag: str, group: str, runner=_run) -> "tuple[bool, str]":
    """Remove a tagged toast from the notification history (and the screen)."""
    return _powershell(_REMOVE_SCRIPT, {"TOAST_TAG": tag, "TOAST_GROUP": group}, runner)
