#!/usr/bin/env python3
"""Windows notification for GitHub Actions runs waiting on a production
environment approval, with a one-click Approve button. See ADR-163 and
dev-env#1380.

Purpose: scheduled-task payload that shows one toast per run waiting on a
`production` environment the signed-in `gh` user can approve, and the handler
for that toast's Approve button.

  --tick          Poll each watched repo over REST, toast new waiting runs,
                  and forget runs that stopped waiting. After FAILED_POLL_ALERT
                  ticks in a row that couldn't reach GitHub, toast once to say so.
  --approve URI   Handle deploy-approve:<owner>/<repo>/<run-id>/<nonce>. Approves
                  only when the repo is watched, the nonce matches the toast this
                  script showed, and the run still waits on production.
  --status        Print watched repos, remembered runs, the last good poll,
                  whether phone pushes are on, and the recent log. Changes nothing.
  --test-toast    Toast the latest run of the first watched repo with a nonce
                  that matches nothing, so Approve exercises the URL scheme and
                  ends in a "refused" toast without approving anything.
  --ntfy-setup    Turn on phone pushes: generate two secret ntfy topic names,
                  add them to the config, and print the Android steps.
  --test-push     Push the latest run to the phone with a nonce that matches
                  nothing, so tapping Approve ends in a "not approved" push.

Phone pushes (dev-env#1511): when the config has an "ntfy" block, each
waiting run is also pushed to the ntfy Android app. Its Approve button
publishes "approve <owner>/<repo>/<run-id>/<nonce>" to the reply topic, which
the next --tick reads and passes through the same checks as --approve, pushing
the outcome back to the phone.

Registered by register-deploy-approval-notifier.ps1 (a scheduled task for
--tick and the `deploy-approve` URL scheme for --approve). Watched repos come
from ~/.claude/deploy-approval-notifier.json ({"repos": ["owner/name"]}),
defaulting to DEFAULT_REPOS. State and notifier.log live in
~/.claude/deploy-approval-notifier/, outside scratch, because the state holds
the nonce every Approve button needs.
"""
import argparse
import contextlib
import hmac
import http.client
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _winsubp  # noqa: E402,F401 -- no console flash, UTF-8 decoding for gh/powershell
import _toast  # noqa: E402
from _toast import toast_xml  # noqa: E402

DEFAULT_REPOS = ["merickvaughn/lifting-logbook"]
ENVIRONMENT = "production"
SCHEME = "deploy-approve"
APPROVE_COMMENT = "Approved from Windows notification (deploy-approval-notifier)"
APPROVE_COMMENT_PHONE = "Approved from phone notification (deploy-approval-notifier, ntfy)"
DIR_OVERRIDE_ENV = "DEPLOY_NOTIFIER_DIR_OVERRIDE"
CONFIG_OVERRIDE_ENV = "DEPLOY_NOTIFIER_CONFIG"
LOG_MAX_BYTES = 256 * 1024
GH_TIMEOUT = 20          # Seconds per gh call, so a tick stays well inside the task's 5-minute limit.
FAILED_POLL_ALERT = 5    # Ticks in a row (2 minutes apart) that couldn't reach GitHub before one toast says so.
RUN_FAILED = -1
NTFY_SERVER = "https://ntfy.sh"
NTFY_TIMEOUT = 15        # Seconds per ntfy request.
NTFY_REPLY_LIMIT = 10    # Replies handled per tick; any beyond it are skipped as a flood, not queued.
NTFY_REPLY_BUDGET = 90   # Seconds of reply handling per tick, leaving the GitHub poll most of the task's 5 minutes.
NTFY_PUSH_ATTEMPTS = 5   # Pushes tried per run (one per tick, about 10 minutes) before giving up on the phone.
NTFY_FIRST_SINCE = "10m" # How far back the first reply poll looks, before any cursor exists.
TEST_NONCE = "test-nonce-matches-nothing"

_URI = re.compile(
    r"^deploy-approve:([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/(\d+)/([A-Za-z0-9_-]+)/?$"
)
_TOPIC = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_REPLY = re.compile(r"^approve ([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/\d+/[A-Za-z0-9_-]+)$")
_MESSAGE_ID = re.compile(r"^[A-Za-z0-9]{1,32}$")



# --- Plumbing ---------------------------------------------------------------


def state_dir() -> Path:
    override = os.environ.get(DIR_OVERRIDE_ENV)
    return Path(override) if override else Path.home() / ".claude" / "deploy-approval-notifier"


def config_path() -> Path:
    override = os.environ.get(CONFIG_OVERRIDE_ENV)
    return Path(override) if override else Path.home() / ".claude" / "deploy-approval-notifier.json"


def log(message: str) -> None:
    """Best effort: a logging failure never changes what the notifier does."""
    with contextlib.suppress(OSError):
        state_dir().mkdir(parents=True, exist_ok=True)
        path = state_dir() / "notifier.log"
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            os.replace(path, str(path) + ".1")
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {message}\n")


def run(args: list, input_text: "str | None" = None, env: "dict | None" = None,
        timeout: float = GH_TIMEOUT) -> "tuple[int, str, str]":
    """Run a command. A timeout or a failure to launch returns RUN_FAILED."""
    try:
        proc = subprocess.run(args, input=input_text, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env,
                              timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return RUN_FAILED, "", str(exc)
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def watched_repos() -> "list[str]":
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return list(DEFAULT_REPOS)
    except (OSError, ValueError) as exc:
        log(f"config unreadable ({exc}); using defaults")
        return list(DEFAULT_REPOS)
    repos = data.get("repos") if isinstance(data, dict) else None
    if not isinstance(repos, list) or not all(isinstance(r, str) and "/" in r for r in repos):
        log("config has no valid 'repos' list; using defaults")
        return list(DEFAULT_REPOS)
    return repos


def load_state() -> dict:
    path = state_dir() / "state.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"runs": {}}
    except (OSError, ValueError) as exc:
        log(f"state.json unreadable ({exc}); starting empty, so open Approve buttons will be refused")
        return {"runs": {}}
    if not isinstance(data, dict) or not isinstance(data.get("runs"), dict):
        log("state.json has no 'runs' map; starting empty")
        return {"runs": {}}
    return data


def save_state(state: dict) -> bool:
    try:
        state_dir().mkdir(parents=True, exist_ok=True)
        path = state_dir() / "state.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        log(f"could not save state.json: {exc}")
        return False
    return True


def gh_json(runner, path: str) -> "tuple[object, str | None]":
    """GET a REST path through `gh api`. Returns (parsed JSON, None), or (None, error)."""
    code, out, err = runner(["gh", "api", path])
    if code != 0:
        error = f"gh api {path} failed rc={code}: {err.strip()[:300]}"
        log(error)
        return None, error
    try:
        return json.loads(out), None
    except ValueError:
        log(f"gh api {path} returned non-JSON")
        return None, f"gh api {path} returned non-JSON"


def run_key(repo: str, run_id: int) -> str:
    return f"{repo.lower()}#{run_id}"


def run_url(repo: str, run_id: int) -> str:
    return f"https://github.com/{repo}/actions/runs/{run_id}"


# --- Toasts -----------------------------------------------------------------


def show_toast(xml: str, runner=run) -> bool:
    ok, err = _toast.show(xml, runner=runner)
    if not ok:
        log(f"toast {err}" if err.startswith("held:") else f"toast failed: {err}")
    return ok


def waiting_text(repo: str, run: dict) -> "tuple[str, str]":
    title = f"Production deploy waiting: {repo}"
    message = ((run.get("head_commit") or {}).get("message") or run.get("display_title") or "").splitlines()
    first_line = message[0] if message else ""
    return title, f"{first_line} ({(run.get('head_sha') or '')[:7]})".strip()


def waiting_toast(repo: str, run: dict, nonce: str) -> str:
    run_id = run["id"]
    title, body = waiting_text(repo, run)
    url = run_url(repo, run_id)
    return toast_xml(title, body, launch=url, reminder=True,
                     actions=[("Review", url), ("Approve", f"{SCHEME}:{repo}/{run_id}/{nonce}")])


# --- Phone pushes (ntfy) ----------------------------------------------------


def http_request(method: str, url: str, body: "str | None" = None) -> "tuple[int, str]":
    """(HTTP status, response text). Status 0 when no response came back."""
    data = body.encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method,
                                     headers={"User-Agent": "deploy-approval-notifier"})
    try:
        with urllib.request.urlopen(request, timeout=NTFY_TIMEOUT) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, str(exc)
    except (OSError, ValueError, http.client.HTTPException) as exc:  # URLError and timeouts are OSErrors
        return 0, str(exc)


def ntfy_config() -> "dict | None":
    """The config's {"server", "topic", "reply_topic"} block, or None when phone pushes are off."""
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    block = data.get("ntfy") if isinstance(data, dict) else None
    if block is None:
        return None
    if not isinstance(block, dict):
        log("config 'ntfy' is not an object; phone pushes are off")
        return None
    server = str(block.get("server") or NTFY_SERVER).rstrip("/")
    topic, reply_topic = block.get("topic"), block.get("reply_topic")
    if not (isinstance(topic, str) and _TOPIC.match(topic) and isinstance(reply_topic, str)
            and _TOPIC.match(reply_topic) and topic != reply_topic and server.startswith("https://")):
        log("config 'ntfy' needs an https server and two different topics "
            "(letters, digits, - and _); phone pushes are off")
        return None
    return {"server": server, "topic": topic, "reply_topic": reply_topic}


def push(cfg: dict, title: str, body: str, url: "str | None", actions=(), fetch=http_request) -> bool:
    """Publish one notification to the phone topic. Logs and returns False on failure."""
    payload = {"topic": cfg["topic"], "title": title, "message": body, "priority": 4 if actions else 3}
    if url:
        payload["click"] = url
    if actions:
        payload["actions"] = list(actions)
    status, text = fetch("POST", cfg["server"], json.dumps(payload))
    if status != 200:
        log(f"ntfy push failed: HTTP {status} {text.strip()[:200]}")
        return False
    return True


def push_waiting(cfg: dict, repo: str, run: dict, nonce: str, fetch=http_request, test=False) -> bool:
    title, body = waiting_text(repo, run)
    url = run_url(repo, run["id"])
    approve_action = {"action": "http", "label": "Approve", "url": f"{cfg['server']}/{cfg['reply_topic']}",
                      "method": "POST", "body": f"approve {repo}/{run['id']}/{nonce}", "clear": True}
    review_action = {"action": "view", "label": "Review", "url": url}
    after_tap = ("This is a test: Approve here approves nothing, and a \"not approved\" notification "
                 "follows within about 2 minutes." if test else
                 "Approve takes effect within about 2 minutes, and a second notification confirms it.")
    return push(cfg, ("Test: " if test else "") + title, f"{body}\n{after_tap}",
                url, actions=[approve_action, review_action], fetch=fetch)


def handle_replies(cfg: dict, runner, toaster, fetch=http_request) -> None:
    """Approve, through the --approve checks, each Approve tap published to the reply topic since the last tick."""
    state = load_state()
    since = state.get("ntfy_since")
    if not (isinstance(since, str) and _MESSAGE_ID.match(since)):
        since = NTFY_FIRST_SINCE
    status, text = fetch("GET", f"{cfg['server']}/{cfg['reply_topic']}/json?poll=1&since={since}")
    if status != 200:
        log(f"ntfy reply poll failed: HTTP {status} {text.strip()[:200]}")
        return
    messages = []
    for line in text.splitlines():
        with contextlib.suppress(ValueError):
            message = json.loads(line)
            if (isinstance(message, dict) and message.get("event") == "message"
                    and isinstance(message.get("id"), str) and _MESSAGE_ID.match(message["id"])):
                messages.append(message)
    started = time.monotonic()
    for message in messages[:NTFY_REPLY_LIMIT]:
        if time.monotonic() - started > NTFY_REPLY_BUDGET:
            log("ntfy reply budget spent; the rest wait for the next tick")
            return
        # Advance the cursor first: a reply that crashes the handler is dropped, not retried forever.
        state = load_state()
        state["ntfy_since"] = message["id"]
        save_state(state)
        match = _REPLY.match(str(message.get("message", "")).strip())
        if not match:
            log(f"ignored ntfy reply {message['id']}: not an approve message")
            continue
        log(f"ntfy reply {message['id']}: {match.group(1).rsplit('/', 1)[0]}")
        approve(f"{SCHEME}:{match.group(1)}", runner=runner, toaster=toaster,
                pusher=lambda title, body, url: push(cfg, title, body, url, fetch=fetch))
    if len(messages) > NTFY_REPLY_LIMIT:
        # More taps than one person makes in 2 minutes: skip the rest rather than re-read them every tick.
        state = load_state()
        state["ntfy_since"] = messages[-1]["id"]
        save_state(state)
        log(f"skipped {len(messages) - NTFY_REPLY_LIMIT} ntfy replies over the per-tick limit")


# --- Tick -------------------------------------------------------------------


def approvable_environment(pending) -> "int | None":
    """The production environment ID the current user can approve, or None."""
    if not isinstance(pending, list):
        return None
    for entry in pending:
        environment = (entry or {}).get("environment") or {}
        if environment.get("name") == ENVIRONMENT and entry.get("current_user_can_approve"):
            return environment.get("id")
    return None


def record_poll_result(state: dict, error: "str | None", toaster, runner) -> None:
    """Track consecutive failed ticks, and toast once when GitHub has been unreachable a while."""
    if error is None:
        if state.get("failed_polls"):
            log(f"GitHub reachable again after {state['failed_polls']} failed tick(s)")
        state["failed_polls"] = 0
        state["alerted"] = False
        state["last_ok"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        return
    state["failed_polls"] = state.get("failed_polls", 0) + 1
    if state["failed_polls"] >= FAILED_POLL_ALERT and not state.get("alerted"):
        if toaster(toast_xml("Deploy notifier can't reach GitHub",
                             f"No waiting deploy will be shown until this clears. {error[:150]}"), runner):
            state["alerted"] = True


def retry_notifications(record: dict, key: str, repo: str, run_info: dict, cfg, state: dict,
                        runner, toaster, fetch) -> None:
    """Re-send whichever notification failed for a run on record, with the nonce already issued."""
    nonce = record.get("nonce")
    if not nonce:
        return  # Approved already: its buttons are spent.
    if not record.get("toasted", True) and toaster(waiting_toast(repo, run_info, nonce), runner):
        record["toasted"] = True
        save_state(state)
        log(f"toasted {key}")
    attempts = record.get("push_attempts", 0)
    if cfg and not record.get("pushed") and attempts < NTFY_PUSH_ATTEMPTS:
        record["push_attempts"] = attempts + 1
        record["pushed"] = push_waiting(cfg, repo, run_info, nonce, fetch)
        save_state(state)
        if record["pushed"]:
            log(f"pushed {key}")
        elif record["push_attempts"] >= NTFY_PUSH_ATTEMPTS:
            log(f"gave up pushing {key} after {NTFY_PUSH_ATTEMPTS} attempts")


def tick(runner=run, toaster=show_toast, fetch=http_request) -> int:
    cfg = ntfy_config()
    if cfg:
        try:
            handle_replies(cfg, runner, toaster, fetch)  # First, so a tap waits at most one tick.
        except Exception:  # The phone path must never stop the GitHub poll and the toasts below.
            log("ntfy reply handling crashed: " + traceback.format_exc().strip().replace("\n", " | "))
    state = load_state()
    runs = state["runs"]
    watched = watched_repos()
    watched_lower = {r.lower() for r in watched}
    for key in [k for k, v in runs.items() if str(v.get("repo", "")).lower() not in watched_lower]:
        del runs[key]
        log(f"forgot {key} (repo no longer watched)")
    tick_error = None
    for repo in watched:
        listing, error = gh_json(runner, f"repos/{repo}/actions/runs?status=waiting&per_page=30")
        if listing is None or not isinstance(listing, dict):
            tick_error = error or f"unexpected listing for {repo}"
            continue  # Keep what we know about this repo; next tick retries.
        waiting = set()
        for run_info in listing.get("workflow_runs") or []:
            run_id = run_info.get("id")
            if not isinstance(run_id, int):
                continue
            key = run_key(repo, run_id)
            waiting.add(key)
            if key in runs:
                retry_notifications(runs[key], key, repo, run_info, cfg, state, runner, toaster, fetch)
                continue
            pending, error = gh_json(runner, f"repos/{repo}/actions/runs/{run_id}/pending_deployments")
            if pending is None:
                tick_error = error
                continue
            env_id = approvable_environment(pending)
            if env_id is None:
                continue
            nonce = secrets.token_urlsafe(16)
            toasted = toaster(waiting_toast(repo, run_info, nonce), runner)
            pushed = bool(cfg) and push_waiting(cfg, repo, run_info, nonce, fetch)
            if toasted or pushed:
                runs[key] = {"repo": repo, "run_id": run_id, "environment_id": env_id, "nonce": nonce,
                             "notified_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "toasted": toasted,
                             "pushed": pushed, "push_attempts": 1 if cfg else 0}
                save_state(state)  # Now, so the Approve buttons work even if this tick dies later.
                if toasted:
                    log(f"toasted {key}")
                if pushed:
                    log(f"pushed {key}")
        for key in [k for k, v in runs.items() if str(v.get("repo", "")).lower() == repo.lower()]:
            if key not in waiting:
                del runs[key]
                log(f"forgot {key} (no longer waiting)")
    record_poll_result(state, tick_error, toaster, runner)
    save_state(state)
    return 0


# --- Approve ----------------------------------------------------------------


def tell(title: str, body: str, url: "str | None", toaster, runner, pusher=None,
         phone_body: "str | None" = None) -> None:
    """Report an Approve outcome as a toast, and to the phone when the tap came from there."""
    toaster(toast_xml(title, body, launch=url), runner)
    if pusher is not None:
        pusher(title, phone_body or body, url)


def refuse(reason: str, url: "str | None", toaster, runner, pusher=None) -> int:
    log(f"approve refused: {reason}")
    tell("Deploy not approved", reason, url, toaster, runner, pusher)
    return 1


def approve(uri: str, runner=run, toaster=show_toast, pusher=None) -> int:
    match = _URI.match(uri.strip())
    if not match:
        return refuse("The Approve link was malformed.", None, toaster, runner, pusher)
    owner, name, run_id_text, nonce = match.groups()
    run_id = int(run_id_text)
    watched = {r.lower(): r for r in watched_repos()}
    repo = watched.get(f"{owner}/{name}".lower())
    if repo is None:
        return refuse(f"{owner}/{name} isn't a watched repo.", None, toaster, runner, pusher)
    url = run_url(repo, run_id)
    state = load_state()
    key = run_key(repo, run_id)
    record = state["runs"].get(key)
    if record and record.get("approved_at"):
        return refuse("This deploy was already approved from a notification.", url, toaster, runner, pusher)
    if not record or not hmac.compare_digest(str(record.get("nonce", "")), nonce):
        return refuse("This button doesn't match a notification on record. Open the run to approve it.",
                      url, toaster, runner, pusher)
    pending, _ = gh_json(runner, f"repos/{repo}/actions/runs/{run_id}/pending_deployments")
    if pending is None:
        # Forget the run so the next tick shows a fresh notification if it's still waiting.
        del state["runs"][key]
        save_state(state)
        return refuse("Couldn't reach GitHub to check the run (see notifier.log). If it's still waiting, "
                      "a new notification follows within a few minutes, or open the run.",
                      url, toaster, runner, pusher)
    env_id = approvable_environment(pending)
    if env_id is None:
        return refuse("The run is no longer waiting on production, or you can't approve it.",
                      url, toaster, runner, pusher)
    # Only a reply from the phone passes a pusher, so it also marks where the approval came from.
    comment = APPROVE_COMMENT_PHONE if pusher is not None else APPROVE_COMMENT
    payload = json.dumps({"environment_ids": [env_id], "state": "approved", "comment": comment})
    code, _, err = runner(["gh", "api", "-X", "POST",
                           f"repos/{repo}/actions/runs/{run_id}/pending_deployments", "--input", "-"],
                          input_text=payload)
    if code != 0:
        log(f"approve POST failed for {repo}#{run_id} rc={code}: {err.strip()[:300]}")
        tell("Approval failed", f"GitHub refused the approval: {err.strip()[:150]}", url, toaster, runner, pusher,
             phone_body="GitHub refused the approval (details in notifier.log on the PC). Open the run to approve it.")
        return 1
    # Spend the nonce, so a replayed or leaked button can't approve this run again.
    record.pop("nonce", None)
    record["approved_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    save_state(state)
    log(f"approved {repo}#{run_id} environment {env_id}")
    tell("Production deploy approved", f"{repo} run {run_id} is deploying.", url, toaster, runner, pusher)
    return 0


# --- Status and test toast --------------------------------------------------


def status() -> int:
    print("Watched repos:", ", ".join(watched_repos()))
    print(f"Config: {config_path()}")
    state = load_state()
    print(f"Last good poll: {state.get('last_ok', 'never')}; failed ticks in a row: {state.get('failed_polls', 0)}")
    cfg = ntfy_config()
    if cfg:
        print(f"Phone pushes: on, topic {cfg['topic']} at {cfg['server']}; "
              f"last reply read: {state.get('ntfy_since', 'none yet')}")
    else:
        print("Phone pushes: off (turn on with --ntfy-setup)")
    runs = state["runs"]
    print(f"Remembered runs ({len(runs)}):")
    for key, record in sorted(runs.items()):
        print(f"  {key}  environment {record.get('environment_id')}  toasted {record.get('notified_at')}")
    log_path = state_dir() / "notifier.log"
    print(f"Log: {log_path}")
    with contextlib.suppress(OSError):
        for line in log_path.read_text(encoding="utf-8").splitlines()[-15:]:
            print("  " + line)
    return 0


def latest_run(runner) -> "tuple[str, dict | None]":
    """The first watched repo and its latest run, or None after printing why there isn't one."""
    repo = watched_repos()[0]
    listing, error = gh_json(runner, f"repos/{repo}/actions/runs?per_page=1")
    if error is not None:
        print(f"Couldn't list runs for {repo}: {error}")
        return repo, None
    latest = (listing or {}).get("workflow_runs") or [] if isinstance(listing, dict) else []
    if not latest:
        print(f"No runs found for {repo}.")
        return repo, None
    return repo, latest[0]


def test_toast(runner=run, toaster=show_toast) -> int:
    repo, latest = latest_run(runner)
    if latest is None:
        return 1
    ok = toaster(waiting_toast(repo, latest, TEST_NONCE), runner)
    print(f"Test toast for {run_url(repo, latest['id'])}: {'shown' if ok else 'FAILED (see log)'}")
    return 0 if ok else 1


def test_push(runner=run, fetch=http_request) -> int:
    cfg = ntfy_config()
    if not cfg:
        print("Phone pushes are off. Run --ntfy-setup first.")
        return 1
    repo, latest = latest_run(runner)
    if latest is None:
        return 1
    if not push_waiting(cfg, repo, latest, TEST_NONCE, fetch, test=True):
        print("Test push FAILED (see notifier.log).")
        return 1
    print(f"Test push sent to topic {cfg['topic']} for {run_url(repo, latest['id'])}.\n"
          "Tap Approve on the phone: within about 2 minutes a \"Deploy not approved\" push should follow, "
          "because the test button matches no waiting run.")
    return 0


def ntfy_setup() -> int:
    """Add two fresh secret topics to the config, keeping its other keys and a backup of the old file."""
    path = config_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as exc:
        print(f"Can't read {path} ({exc}). Fix or move it, then run --ntfy-setup again.")
        return 1
    if not isinstance(data, dict):
        print(f"{path} isn't a JSON object. Fix or move it, then run --ntfy-setup again.")
        return 1
    if "ntfy" in data:
        cfg = ntfy_config()
        print(f"Phone pushes are already set up in {path}"
              + (f" (topic {cfg['topic']})." if cfg else ", but the 'ntfy' block is invalid (see notifier.log).")
              + " To make new topics, delete the 'ntfy' block and run --ntfy-setup again.")
        return 0 if cfg else 1
    backup = path.with_name(path.name + ".bak")
    if path.exists() and not backup.exists():
        try:
            shutil.copy2(path, backup)
        except OSError as exc:
            print(f"Couldn't back up {path} to {backup} ({exc}); nothing changed.")
            return 1
    data["ntfy"] = {"server": NTFY_SERVER, "topic": "deploy-" + secrets.token_urlsafe(16),
                    "reply_topic": "deploy-reply-" + secrets.token_urlsafe(16)}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        print(f"Couldn't write {path} ({exc}).")
        return 1
    cfg = ntfy_config()
    if cfg is None or cfg["topic"] != data["ntfy"]["topic"]:
        print(f"Wrote {path} but couldn't read the topics back; check the file.")
        return 1
    log("phone pushes set up")
    print(f"Phone pushes are set up ({path}). To receive them on your Android phone:\n"
          "  1. Install ntfy: https://play.google.com/store/apps/details?id=io.heckel.ntfy\n"
          f"  2. Tap +, enter the topic {cfg['topic']} (server ntfy.sh, the default), and tap Subscribe.\n"
          "  3. Back here, run: py -3 ~/.claude/scripts/deploy-approval-notifier.py --test-push\n"
          "Keep both topic names secret: anyone who can read the topic can approve a waiting deploy.\n"
          f"To turn phone pushes off, delete the 'ntfy' block from {path}"
          + (f" (the previous file is kept at {backup})." if backup.exists() else "."))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--tick", action="store_true")
    group.add_argument("--approve", metavar="URI")
    group.add_argument("--status", action="store_true")
    group.add_argument("--test-toast", action="store_true")
    group.add_argument("--ntfy-setup", action="store_true")
    group.add_argument("--test-push", action="store_true")
    args = parser.parse_args(argv)
    if args.tick:
        return tick()
    if args.approve is not None:
        return approve(args.approve)
    if args.test_toast:
        return test_toast()
    if args.ntfy_setup:
        return ntfy_setup()
    if args.test_push:
        return test_push()
    return status()


def guarded_main(argv=None, entry=main, toaster=show_toast) -> int:
    """pyw has no console, so an uncaught error would vanish: log it, and tell an Approve click."""
    try:
        return entry(argv)
    except Exception:  # noqa: BLE001 -- last-resort report; there's no console to show it
        log("crash: " + traceback.format_exc().strip().replace("\n", " | "))
        if "--approve" in (argv if argv is not None else sys.argv):
            toaster(toast_xml("Deploy not approved", "The notifier hit an internal error (see notifier.log). "
                              "Open the run to approve it."))
        return 1


if __name__ == "__main__":
    sys.exit(guarded_main())
