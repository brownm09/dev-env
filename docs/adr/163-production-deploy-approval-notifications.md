# ADR-163: A Windows Notification With a One-Click Approve Button for Production Deploys Waiting on Approval

**Date:** 2026-11-18
**Status:** Accepted
**Closes:** [dev-env#1380](https://github.com/brownm09/dev-env/issues/1380) (part of [dev-env#1379](https://github.com/brownm09/dev-env/issues/1379))
**Tags:** notifications, scheduled-task, windows, github-actions, deploy, url-scheme, ntfy, android, adr-041, adr-079
**Related:** [ADR-041](041-no-terminal-spawn-in-windows-scripts.md), [ADR-079](079-backup-restore-convention.md), [ADR-158](158-docker-lifecycle-outside-the-app-process-tree.md)

---

## Context

lifting-logbook's `Deploy` workflow pauses at `deploy-production` until a required reviewer approves the `production` environment ([reviewing deployments](https://docs.github.com/en/actions/managing-workflow-runs-and-deployments/managing-deployments/reviewing-deployments)). The owner learned about a waiting run from email or by opening Actions, so a release could sit at the gate for hours. They asked for a Windows notification that takes them straight to the approval, or approves it with a button.

## Decision

`claude/scripts/deploy-approval-notifier.py`, registered per machine by `register-deploy-approval-notifier.ps1`:

1. **Poll.** A hidden, non-elevated scheduled task runs `--tick` at sign-in and every 2 minutes. For each watched repo (default `merickvaughn/lifting-logbook`, overridable in `~/.claude/deploy-approval-notifier.json`) it lists runs with `status=waiting` and reads each one's [pending deployments](https://docs.github.com/en/rest/actions/workflow-runs#get-pending-deployments-for-a-workflow-run) over REST, never GraphQL, whose shared budget other sessions exhaust. The listing costs 30 calls an hour per repo; each waiting run not yet toasted (one on another environment, or one the user can't approve) adds 30 more an hour while it waits, up to about 900 an hour for a repo with 30 such runs, against the 5,000-an-hour core limit. In practice a repo has a run or two waiting at a time. After 5 failed polls in a row (`gh` missing, auth expired, network down) it shows one "can't reach GitHub" toast, since a silent poller would read as "nothing waiting".
2. **Notify once.** A run waiting on `production` that `current_user_can_approve` gets one toast, using the same PowerShell WinRT route and AUMID as `docker-watchdog.py`. It uses the `reminder` [scenario](https://learn.microsoft.com/en-us/windows/apps/design/shell/tiles-and-notifications/toast-schema) so it stays on screen until a button is pressed. The toast and its **Review** button open the run page through protocol activation. A run stops being remembered once it no longer waits.
3. **Approve in one click.** The **Approve** button opens `deploy-approve:<owner>/<repo>/<run-id>/<nonce>`, a URL scheme [registered](https://learn.microsoft.com/en-us/previous-versions/windows/internet-explorer/ie-developer/platform-apis/aa767914(v=vs.85)) under `HKCU\Software\Classes` whose handler is `--approve`. The handler [approves](https://docs.github.com/en/rest/actions/workflow-runs#review-pending-deployments-for-a-workflow-run) with the user's `gh` token only when the repo is watched, the nonce matches the one stored when that toast was shown, and a fresh read shows the run still waiting on `production`. A result toast says what happened.

The owner chose the Approve button knowing it approves without showing the `plan-production` summary, which lifting-logbook's `docs/deploy.md` says to read first, and which the API doesn't expose (2026-11-18). The Review button stays for releases that need that read.

### Why a nonce

Any web page can link to a custom URL scheme. Without a secret, a page could approve a waiting deploy on a click. The nonce exists only in the toast and the local state file (`~/.claude/deploy-approval-notifier/state.json`, outside `scratch/`, which sessions clean up freely), so only a button this script showed can approve. Each record is saved as soon as its toast shows, so the button works even if the rest of the tick fails.

### Registration runs outside the Claude app

A Claude desktop session's `HKCU` writes stay private to the app (global `CLAUDE.md`, Platform & Environment), so the URL scheme would exist only for the app. The register script is run from a normal terminal or a one-shot scheduled task. It backs up the task and the key before removing them, removes the key only when its handler is this notifier, and puts back any `deploy-approve` key another tool registered first ([ADR-079](079-backup-restore-convention.md)). It spawns no windows and doesn't self-elevate ([ADR-041](041-no-terminal-spawn-in-windows-scripts.md)).

## Alternatives considered

1. **Link only, no Approve button.** Keeps the plan-summary read in the path every time. Rejected by the owner in favour of one click; the Review button keeps this path available.
2. **Approve only when the release looks safe** (no `infra/terraform` or migration change since the last production deploy). Rejected by the owner as more than they asked for.
3. **GitHub's own notifications** (email, the web inbox, GitHub Mobile). They exist already and weren't reaching the owner on the desktop when it mattered, which is the problem this solves.
4. **A webhook.** Needs a public endpoint to receive it; polling every 2 minutes is enough for a gate that waits for minutes to hours.

## Consequences

- A waiting production deploy shows on the desktop within about 2 minutes, while the machine is signed in. Nothing notifies while it's off.
- One click can apply a production change without the plan read. That trade-off is the owner's, recorded here.
- The default `-ScriptPath` follows `~/.claude/scripts`, which tracks dev-env `main`, so a merged change reaches the task without re-registering.

## Addendum (2026-11-21): task priority and the Review button ([#1387](https://github.com/brownm09/dev-env/issues/1387))

**The task runs at priority 4, not Task Scheduler's default 7.** On LETHEON, the first `gh` call of a tick sometimes timed out at 20 s, and the toast's PowerShell sometimes timed out at 30 s. Priority 7 starts the action with [low I/O and low memory priority](https://learn.microsoft.com/en-us/windows/win32/taskschd/taskschedulerschema-priority-settingstype-element). On a machine short of memory (1 GB available of 15 GB, about 8,400 pages a second during the measurement), the pages of those programs are trimmed first and read back slowly. Over 8 rounds from one-time tasks, alternating 7 and 4, priority 7's slowest child process was slower than every priority-4 step in every round. It took 1.6 to 52 s at 7 (a `gh api` call took 52 s while the full test suite ran), and no step took longer than 1.4 s at 4. Priority 4 is what a process started from a terminal gets, and the documentation puts 4 to 6 in the range for interactive tasks. A tick lasts a second or two, so it takes little from other work. Rejected: a longer timeout or a retry. Either would hide a delay that has a cause and would bring a tick closer to the task's 5-minute limit. Unlike a script change, a change to the task's settings reaches a machine only when `register-deploy-approval-notifier.ps1` is run again there, from outside the Claude app.

**Review already brings Chrome forward.** A watcher logged the foreground window while each button was clicked from the notification centre: Chrome became the foreground window within about a second, whether Windows opened the link itself or a helper script opened it. It still looked as if nothing happened, because the Claude desktop window was [topmost](https://learn.microsoft.com/en-us/windows/win32/winmsg/window-features#topmost-windows) at the time, and a topmost window stays above every other window even when another one is active. So the Review button is unchanged. A helper script that calls [`AllowSetForegroundWindow`](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-allowsetforegroundwindow) changed nothing here.

## Addendum (2026-12-08): approving from the Android phone ([#1511](https://github.com/brownm09/dev-env/issues/1511))

Away from the desktop, the owner still had to open the GitHub app to approve, so they asked for an Approve button on a phone notification.

**The same notifier also pushes to the [ntfy](https://docs.ntfy.sh/) Android app when the config has an `ntfy` block.** `--ntfy-setup` adds one, with two topic names on the public `ntfy.sh` server. Each name is `secrets.token_urlsafe(16)` (128 random bits) behind a fixed prefix. Each waiting run the user can approve gets one push alongside its toast. The push carries an [`http` action](https://docs.ntfy.sh/publish/#send-http-request) labelled **Approve**, which publishes `approve <owner>/<repo>/<run-id>/<nonce>` to the second, reply topic, and a `view` action labelled **Review**. Every tick first [polls](https://docs.ntfy.sh/subscribe/api/#poll-for-messages) the reply topic from a stored message-ID cursor, handling at most 10 replies. Each well-formed reply is passed through the same handler as the toast's Approve button, so the repo, nonce and still-waiting checks are unchanged, and the outcome is pushed back to the phone as well as toasted. A reply that doesn't parse is only logged. The cursor advances before each reply is handled, so a reply that crashes the handler is dropped rather than retried every tick. Reply handling is also wrapped, so no failure on the phone path stops the GitHub poll. A tick spends at most 90 seconds on replies, leaving the GitHub poll room within the task's 5-minute limit. Replies past the 10-per-tick limit are skipped, not queued, because that many taps in 2 minutes is a flood, not a person. **A successful approval spends the run's nonce,** so neither a replayed reply nor a leaked push can approve that run a second time. Phone approvals post their own comment on the deployment review ("Approved from phone notification"), so GitHub's history shows which channel approved. `gh`'s error text stays in the toast and the log, and the phone only hears that GitHub refused. A push that fails is retried on later ticks, up to 5 attempts. A toast that fails is retried with the nonce already issued. With no `ntfy` block, the notifier makes no HTTP call.

The GitHub token never leaves the PC: the phone only publishes a message, and the PC approves with its own `gh` login. The cost is latency. The approval lands on the tick after the tap, up to about 2 minutes later, and the push says so. ntfy.sh can also take a moment to make a new message readable, so a tap just before a tick waits one tick more. As with the toast, nothing happens while the PC is off.

**Whoever can read the push topic can approve a waiting deploy,** because the Approve action carries the reply topic's address and the nonce. The owner chose the free public server on that basis (2026-12-07): the topic names act as passwords, `--ntfy-setup` prints only the push topic, and the deploy is one the owner already pushed to `main`. The repo name and commit subject pass through ntfy.sh.

Alternatives rejected:

1. **A push from the Claude app.** Its [Remote Control pushes](https://code.claude.com/docs/en/remote-control.md#mobile-push-notifications) document no action buttons. Tapping one opens the app, and it needs a live session.
2. **A cloud relay** (for example a small hosted function) that holds a GitHub token and approves on tap. It works with the PC off, but it puts a token that can approve production deploys in the cloud, and it's more infrastructure to run.
3. **ntfy.sh reserved topics with an access token** (a [paid tier](https://ntfy.sh/#pricing)). It closes the leaked-topic risk, and the owner declined it for now. Moving to it later only changes the config and adds an `Authorization` header.
4. **A self-hosted ntfy server.** The most control, but it means a public endpoint to run and Android delivery to configure.
5. **A long-running subscriber instead of polling on the tick.** It would approve within seconds, but it's another process to register and keep alive, for a gate that waits minutes to hours.

## Addendum (2026-12-14): held while a Remote Desktop window is in front ([#1679](https://github.com/brownm09/dev-env/issues/1679))

The `reminder` scenario chosen above also gets through Do Not Disturb, because Windows lets reminders through it by default ([Notifications and Do Not Disturb in Windows](https://support.microsoft.com/windows/8942c744-6198-fe56-4639-34320cf9444e)). On LETHEON the toasts from this notifier and from `signoff-notify.py` popped up over a Remote Desktop Connection window the user was working in.

**`_toast.show`, which both notifiers use, now holds a toast while the foreground window belongs to `mstsc.exe` or `msrdc.exe`.** It shows nothing and returns `(False, "held: ...")`. This notifier already retries a toast that wasn't shown on its next tick, with the nonce already issued, and `signoff-notify.py` repeats every 2 minutes, so the toast appears once the user switches away. The test is the foreground window, not whether a Remote Desktop client is running: the user keeps one open for days. **When [`SHQueryUserNotificationState`](https://learn.microsoft.com/windows/win32/api/shellapi/nf-shellapi-shquerynotificationstate) reports anything but `QUNS_ACCEPTS_NOTIFICATIONS`,** such as a full-screen app or quiet time, a toast goes out without the `reminder` scenario, so Do Not Disturb holds it in the notification center. Either check that fails shows the toast as before, because a missed approval costs more than one interruption.

Alternatives rejected:

1. **A watcher that turns all Windows notifications off while a Remote Desktop client runs.** Windows has no documented switch for Do Not Disturb, and the registry values people use for it are [reported not to work](https://techcommunity.microsoft.com/discussions/microsoft-intune/how-to-centrally-switch-off-focus-assist--do-not-disturb/4336507).
2. **Settings only:** the full-screen Do Not Disturb rule and unticking "Show reminders". That stops every reminder getting through Do Not Disturb, and does nothing for a windowed Remote Desktop session.
3. **Drop the `reminder` scenario everywhere.** The toast would then time out off the screen while a deploy waits, the failure the scenario was chosen to prevent.

## References

- GitHub Docs, [Reviewing deployments](https://docs.github.com/en/actions/managing-workflow-runs-and-deployments/managing-deployments/reviewing-deployments)
- GitHub REST API, [Workflow runs: pending deployments](https://docs.github.com/en/rest/actions/workflow-runs#get-pending-deployments-for-a-workflow-run)
- Microsoft Learn, [App notification content schema](https://learn.microsoft.com/en-us/windows/apps/design/shell/tiles-and-notifications/toast-schema)
- Microsoft Learn, [Registering an Application to a URI Scheme](https://learn.microsoft.com/en-us/previous-versions/windows/internet-explorer/ie-developer/platform-apis/aa767914(v=vs.85))
- ntfy docs, [Publishing: action buttons](https://docs.ntfy.sh/publish/#action-buttons) and [Subscribe API: polling](https://docs.ntfy.sh/subscribe/api/#poll-for-messages)
