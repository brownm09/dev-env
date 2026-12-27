# ADR-183: Ping Desktop and Phone, Repeatedly, While a Step Needs the User at the Desk

**Date:** 2026-12-23
**Status:** Accepted
**Closes:** [dev-env#1752](https://github.com/brownm09/dev-env/issues/1752)
**Tags:** notifications, windows, phone, ntfy, idle-detection, scheduled-tasks, claude-md
**Related:** [ADR-163](163-production-deploy-approval-notifications.md), [ADR-164](164-notify-while-an-install-waits-on-a-dialog.md), [ADR-170](170-design-sign-off-before-merge.md), [ADR-079](079-backup-restore-convention.md)

---

## Context

Many sessions run at once on ANGSTROM-B and LETHEON, and some steps only work at the desk: a UAC prompt, an install dialog, a Terminal step needing the user's hands, a desktop-only sign-off. The user asked on 2026-12-23 to be "pinged repeatedly on desktop and mobile" when they need to come back to the desk.

What existed reached only one surface each. [ADR-164](164-notify-while-an-install-waits-on-a-dialog.md) repeats a desktop notification while the user is at the computer, for installers only. `signoff-notify.py` does the same for sign-offs. `PushNotification` reaches the phone only while Remote Control is connected and the user isn't active in the app, and a background script can't send it. [ADR-163](163-production-deploy-approval-notifications.md)'s ntfy push reaches the phone from any script, but only for production deploys.

## Decision

`claude/scripts/desk-ping.py`, run by the `ClaudeDeskPing` scheduled task every minute (`register-desk-ping.ps1`, listed in `claude/machine-installs.json`). The owner chose each of these on 2026-12-23:

1. **Trigger: declared waits plus stale questions.** A session or script runs `desk-ping.py start --key --reason` at a desk-only step and `stop` when it's done (a rule in `claude/CLAUDE.md`, replacing ADR-164's rule text). A session question recorded by `waiting-session-record.py` at least 15 minutes ago, whose session `claude agents --json` still lists as `waiting`, counts too.
2. **Two surfaces, chosen by desk input.** With no keyboard or mouse input for 2 minutes ([`GetLastInputInfo`](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getlastinputinfo)) the user is away: a [ntfy](https://docs.ntfy.sh/publish/) push to a secret topic, with a toast at the same time. With input, a toast every 2 minutes (ADR-164's pattern) and no push. The session also sends one `PushNotification` when it starts a wait.
3. **Cadence and stop.** The phone is pushed every 5 minutes for the first 30 minutes of pinging, then every 15. Nothing is pinged from 22:00 to 06:00 local time. A wait goes quiet after 4 hours of pinging time (quiet hours excluded), and its state and toast are cleared once it is resolved.

## Alternatives considered

1. **Declared waits only.** Rejected by the owner: a session that forgets the rule, or a question nobody answers, would never ping. The cost of the choice is extra pings for questions the phone could answer through Remote Control; 15 minutes unanswered suggests the user hasn't seen it either way.
2. **`PushNotification` alone for the phone.** Rejected: it misses unattended runs and any time Remote Control is off, and it can't repeat from a script.
3. **A background watcher per wait, as `signoff-notify.py` runs.** Rejected: it dies with the session that started it, and it can't see stale questions. One scheduled tick sees every wait.
4. **Reuse the deploy notifier's ntfy topic.** Rejected: that config carries a reply topic whose taps approve deploys. A separate topic in `~/.claude/desk-ping.json` keeps desk pings unable to act.
5. **Ping on a fixed schedule regardless of desk input.** Rejected: pushes while the user sits at the desk are noise, and toasts while they're away only pile up (ADR-164's reasoning).
6. **No quiet hours, or a wall-clock cap.** The owner asked for no pings from 22:00 to 06:00. A wall-clock cap would expire an evening wait overnight, so the cap counts pinging time only.

## Consequences

- One hidden `pyw` run a minute per machine. It reads a folder, and calls `claude agents --json` only when a question is 15 minutes old or more.
- A push goes through ntfy.sh, a public server that reads every message, so it carries only what the user may share there: a declared wait's reason (which the session writes), the machine and an https link, never a token. A stale question's push says only how long a session has waited; the question's text and the session's name stay in the local toast. Anyone holding the topic name can read the pings, so it is generated with `secrets.token_urlsafe`, kept in the user's profile, and shown in full only when `--ntfy-setup` creates it (`--status` masks it, since its output lands in transcripts).
- ADR-164's installer rule is now a case of this one. Its reasoning (repeat while active, a shell-shown notification) still holds and is reused here.
- A sign-off dialog can get both `signoff-notify.py`'s toast and, after 15 minutes, this one. They carry different tags, so at most two are on screen.
- Phone delivery needs a one-time ntfy setup per machine (`--ntfy-setup`); until then only the desktop is pinged. [dev-env#1698](https://github.com/brownm09/dev-env/issues/1698), the immediate sign-off push, stays separate.

## Amendment 1 (2026-12-27): every channel while waiting on a desktop-typed message

**Closes:** [dev-env#1808](https://github.com/brownm09/dev-env/issues/1808)

Decision 2 picks one surface by desk input. A wait on a message the owner must type in the desktop app (a workstreams manager's start refused over Remote Control, `/workstreams` Step 6 case 2) is different: the phone can't answer it, and the owner asked on 2026-12-27 to be pinged "using all channels" for it. They chose, on the issue, toast and phone together each time, whether or not the desk is idle, with the 22:00 to 06:00 quiet window kept.

`desk-ping.py start --all-channels` records `"all": true` in the wait's file; the tick treats such a wait as if the desk were idle, so it sends the toast with each phone push at the phone cadence (every 5 minutes for the first 30, then 15). The cap, quiet hours and `stop` are unchanged, and a wait without the flag behaves as before.

**Alternatives considered.** (1) The existing behaviour plus one `PushNotification`: rejected by the owner, since an at-desk owner who is away from the screen gets no phone ping. (2) Ignoring the quiet window too: offered and not chosen. (3) Toasts every 2 minutes plus phone pushes at their own cadence: rejected as noisier than the owner asked; one toast with each push keeps the two in step.

## References

- Microsoft Learn, [GetLastInputInfo function (winuser.h)](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getlastinputinfo)
- ntfy documentation, [Publishing](https://docs.ntfy.sh/publish/)
