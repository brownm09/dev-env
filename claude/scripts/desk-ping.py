#!/usr/bin/env python3
"""Ping the desktop and the phone, repeatedly, while a step needs the user at the desk (dev-env#1752).

Purpose: some steps only work at the desk (a UAC prompt, an install dialog, a Terminal step, a
desktop-only sign-off). The `ClaudeDeskPing` scheduled task runs `--tick` every minute and, for each
wait, pings:

  - the phone, through ntfy, while the desk has had no keyboard or mouse input for 2 minutes (the
    user is away): every 5 minutes for the first 30 minutes of the wait, then every 15 minutes, with a
    desktop toast at the same time so it is on screen when they get back;
  - the desktop, with a toast every 2 minutes, while there is input (at the desk but missed it, the
    ADR-164 pattern).

A wait started with `--all-channels` (one waiting on a message the user must type in the desktop
app, dev-env#1808) gets the toast and the phone push together at the phone cadence, whatever the
desk input. Nothing is pinged from 22:00 to 06:00 local time. A wait stops pinging after 4 hours of
pinging time (the quiet hours don't count), and stops at once when it is resolved.

A wait is either
  - declared: a session or script runs `start` when it hits a desk-only step and `stop` when done;
  - a stale question: a session's question dialog (as `waiting-session-record.py` records it) open
    for 15 minutes or more, whose session `claude agents --json` still lists as `waiting`.

  desk-ping.py start --key K --reason TEXT [--url URL] [--all-channels]
                                                          declare a wait and ping at once
  desk-ping.py stop --key K                               resolve it and clear its toast; exits 1,
                                                          listing the open keys, if K isn't open

A declared wait stays open until `stop`; one whose session ends without it pings until its 4-hour
cap, so stop it by key (`--status` lists the open ones). `start` with an open key updates it.
  desk-ping.py --tick                                     the scheduled task's payload
  desk-ping.py --status                                   phone pushes on or off, and the open waits
  desk-ping.py --ntfy-setup                               turn on phone pushes (prints phone steps)
  desk-ping.py --test                                     one toast and one phone push, now

Phone pushes go to a secret topic in `~/.claude/desk-ping.json` ({"ntfy": {"server", "topic"}});
without it only the desktop is pinged. A push carries a declared wait's reason, the machine and its
link, never a token; a stale question's push says only how long it has waited, since ntfy.sh reads
every message. State and log: `~/.claude/scratch/desk-ping/`. Not Windows: prints a line and exits 0.
Design record: https://github.com/brownm09/dev-env/issues/1752
"""
import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import secrets
import socket
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _winsubp  # noqa: E402,F401 -- no console flash
import _toast  # noqa: E402

DESK_ACTIVE = 120          # Seconds of no input after which the user counts as away.
TOAST_EVERY = 120          # Seconds between desktop toasts while at the desk (ADR-164).
PHONE_EARLY = 300          # Seconds between phone pings in a wait's first half hour...
PHONE_LATE = 900           # ...and after it.
EARLY_FOR = 1800           # Seconds of pinging time that count as "early".
CAP = 4 * 3600             # Seconds of pinging time after which a wait goes quiet.
SLACK = 30                 # The tick runs every minute, so a ping due within this is sent now.
MAX_STEP = 120             # A gap between ticks longer than this (sleep, shutdown) counts as this.
QUIET_FROM, QUIET_TO = 22, 6   # Local hours with no pings.
STALE_AFTER = 900          # Seconds a question waits before it counts as a desk wait.
NTFY_SERVER = "https://ntfy.sh"
NTFY_TIMEOUT = 15
CLEANUP_AFTER = 24 * 3600  # Seconds after its cap that a declared wait nobody stopped is deleted.
LOG_MAX_BYTES = 256 * 1024
LOCK_WAIT = 10             # Seconds to wait for the state lock.
GROUP = "deskping"
DIR_ENV = "DESK_PING_DIR_OVERRIDE"
CONFIG_ENV = "DESK_PING_CONFIG_OVERRIDE"
_KEY = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
_TOPIC = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_notify = _load("signoff_notify", "signoff-notify.py")  # idle_seconds, session_uri
_queue = None  # signoff-queue.py, loaded on first use: read_records, run_agents, AgentsError, WAITING_DIR


def signoff_queue():
    global _queue
    if _queue is None:
        _queue = _load("signoff_queue", "signoff-queue.py")
    return _queue


def state_dir() -> Path:
    override = os.environ.get(DIR_ENV)
    return Path(override) if override else Path.home() / ".claude" / "scratch" / "desk-ping"


def waits_dir() -> Path:
    return state_dir() / "waits"


def config_path() -> Path:
    override = os.environ.get(CONFIG_ENV)
    return Path(override) if override else Path.home() / ".claude" / "desk-ping.json"


def log(message: str) -> None:
    path = state_dir() / "desk-ping.log"
    with contextlib.suppress(OSError):  # a failed rotation must not lose the message
        if path.stat().st_size > LOG_MAX_BYTES:
            os.replace(path, str(path) + ".1")
    with contextlib.suppress(OSError):
        state_dir().mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {message}\n")


def note(name: str, bad: bool, message: str) -> None:
    """Log `message` when condition `name` turns bad, and once more when it clears, not every tick."""
    flag = state_dir() / f"{name}.flag"
    if bad and not flag.exists():
        log(message)
        with contextlib.suppress(OSError):
            flag.parent.mkdir(parents=True, exist_ok=True)
            flag.write_text(message, encoding="utf-8")
    elif not bad and flag.exists():
        log(f"cleared: {name}")
        with contextlib.suppress(OSError):
            flag.unlink()


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    for attempt in range(5):  # Windows refuses the replace while another process has the file open
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 4:
                with contextlib.suppress(OSError):
                    tmp.unlink()
                raise
            time.sleep(0.2)


def _try_lock(fd: int) -> None:
    """Lock byte 0 of `fd` without waiting; OSError if another handle holds it."""
    if sys.platform == "win32":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextlib.contextmanager
def state_lock():
    """Hold the state lock across a read-modify-write of state.json, so `start`, `stop` and the tick
    can't undo each other. It is an OS lock on a file that is never deleted, so the OS releases it when
    a killed process's handle closes, and no age rule can hand it to a second holder."""
    path = state_dir() / "state.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT)
    try:
        deadline = time.time() + LOCK_WAIT
        while True:
            try:
                _try_lock(fd)
                break
            except OSError:
                if time.time() > deadline:
                    raise TimeoutError(f"{path} is held by another desk-ping process") from None
                time.sleep(0.1)
        yield
    finally:
        os.close(fd)  # closing the handle releases the lock


def _read_state() -> dict:
    state = _read_json(state_dir() / "state.json", {})
    return state if isinstance(state, dict) else {}


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


# --- Waits ------------------------------------------------------------------


def declared_waits() -> "list[dict]":
    """Waits written by `start`, oldest first."""
    out = []
    for path in sorted(waits_dir().glob("*.json")):
        data = _read_json(path, None)
        if isinstance(data, dict) and isinstance(data.get("reason"), str):
            out.append({"id": "x:" + path.stem, "reason": data["reason"], "url": data.get("url") or "",
                        "session": data.get("session") or "", "all": data.get("all") is True})
    return out


def remove_wait(key: str) -> bool:
    """Delete a declared wait's file; True once it is gone."""
    path = waits_dir() / f"{key}.json"
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        log(f"could not delete {path}: {exc}")
        return False
    return True


def stale_questions(now: float, known=(), queue=None) -> "tuple[list[dict], set]":
    """(waits, keep): session questions open for STALE_AFTER seconds or more whose session
    `claude agents` still lists as waiting. When that can't be checked, only questions already in
    `known` (checked on an earlier tick) are pinged. `keep` names question waits whose state the
    tick keeps though they aren't in `waits`: those whose record still exists when the check failed,
    or every known one when a record couldn't be read. A question whose record is gone was answered."""
    queue = queue or signoff_queue()
    records, unreadable = queue.read_records(queue.WAITING_DIR)
    keep = {k for k in known if k.startswith("q:")} if unreadable else set()
    old = [r for r in records if now - r["askedAt"] >= STALE_AFTER]
    if not old:
        return [], keep
    try:
        live = {str(a.get("sessionId")): a for a in queue.run_agents() if isinstance(a, dict)}
        note("agents", False, "")
    except queue.AgentsError as exc:
        note("agents", True, f"could not check which questions still wait ({exc}); "
                              "pinging only questions already confirmed waiting")
        live = None
    out = []
    for r in old:
        agent = live.get(r["sessionId"]) if live is not None else None
        if live is None and "q:" + r["id"] not in known:
            continue
        if live is not None and (agent is None or agent.get("status") != "waiting"):
            continue
        name = str((agent or {}).get("name") or os.path.basename(r["cwd"].rstrip("\\/")) or r["id"])
        first = r["questions"][0]["question"]
        minutes = int((now - r["askedAt"]) // 60)
        out.append({"id": "q:" + r["id"], "reason": f"{name} is waiting on your answer: {first}",
                    # The phone push goes through ntfy.sh, so it never carries the question's text.
                    "phone": f"A Claude session has waited {minutes} minutes for your answer.",
                    "url": "", "session": r["id"]})
    if live is None:
        keep |= {"q:" + r["id"] for r in old}
    return out, keep


# --- Schedule ---------------------------------------------------------------


def quiet(now: float) -> bool:
    hour = time.localtime(now).tm_hour
    return hour >= QUIET_FROM or hour < QUIET_TO


def due(last, now: float, every: float) -> bool:
    return last is None or now - last >= every - SLACK


def plan(st: dict, now: float, idle, every_channel: bool = False) -> "tuple[bool, bool]":
    """(toast, phone) for one wait this tick, updating its state `st` in place. `every_channel`
    pings as if the user were away, so the toast and the phone go together whatever the idle state."""
    step = min(max(now - st.get("last_tick", now), 0), MAX_STEP)
    st["last_tick"] = now
    if quiet(now):
        return False, False
    st["awake"] = st.get("awake", 0) + step
    if st["awake"] > CAP:
        st.setdefault("capped_at", now)
        return False, False
    away = every_channel or (idle is not None and idle >= DESK_ACTIVE)
    if away:
        every = PHONE_EARLY if st["awake"] <= EARLY_FOR else PHONE_LATE
        if due(st.get("last_phone"), now, every):
            st["last_phone"] = st["last_toast"] = now
            return True, True
        return False, False
    if due(st.get("last_toast"), now, TOAST_EVERY):
        st["last_toast"] = now
        return True, False
    return False, False


# --- Surfaces ---------------------------------------------------------------


def tag_for(wait_id: str) -> str:
    return hashlib.sha1(wait_id.encode("utf-8")).hexdigest()[:16]


def toast(wait: dict) -> bool:
    target = _notify.session_uri({_notify.SESSION_ENV: wait.get("session") or ""})
    actions = [("Open Claude", target)]
    if wait.get("url", "").startswith("https://"):
        actions.append(("Open link", wait["url"]))
    xml = _toast.toast_xml(f"Needed at your desk: {wait['reason']}"[:200],
                           f"A step on {socket.gethostname()} needs your hands.",
                           launch=target, actions=actions, reminder=True)
    ok, err = _toast.show(xml, tag=tag_for(wait["id"]), group=GROUP)
    if not ok:
        log(f"toast {err} for {wait['id']}" if err.startswith("held:") else f"toast failed for {wait['id']}: {err}")
    return ok


def clear(wait_id: str) -> None:
    ok, err = _toast.remove(tag_for(wait_id), GROUP)
    if not ok:
        log(f"could not clear the toast for {wait_id}: {err}")


def http_post(url: str, body: str) -> "tuple[int, str]":
    request = urllib.request.Request(url, data=body.encode("utf-8"), method="POST",
                                     headers={"User-Agent": "desk-ping"})
    try:
        with urllib.request.urlopen(request, timeout=NTFY_TIMEOUT) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, str(exc)
    except (OSError, ValueError) as exc:  # URLError and timeouts are OSErrors
        return 0, str(exc)


def ntfy_config() -> "dict | None":
    data = _read_json(config_path(), None)
    block = data.get("ntfy") if isinstance(data, dict) else None
    if not isinstance(block, dict):  # no file, or no 'ntfy' block, is phone pushes turned off
        note("config", config_path().exists() and not isinstance(data, dict),
             f"{config_path()} isn't a readable JSON object; phone pushes are off")
        return None
    server = str(block.get("server") or NTFY_SERVER).rstrip("/")
    topic = block.get("topic")
    valid = isinstance(topic, str) and bool(_TOPIC.match(topic)) and server.startswith("https://")
    note("config", not valid, "config 'ntfy' needs an https server and a topic (letters, digits, - and _); "
                              "phone pushes are off")
    return {"server": server, "topic": topic} if valid else None


def masked(topic: str) -> str:
    """The topic is the only secret, so output that may land in a transcript shows only its ends."""
    return topic[:5] + "..." + topic[-3:]


def push(cfg: dict, wait: dict, post=http_post) -> bool:
    payload = {"topic": cfg["topic"], "title": "Needed at your desk", "priority": 4, "tags": ["computer"],
               "message": f"{wait.get('phone') or wait['reason']}\nOn {socket.gethostname()}."[:1000]}
    if wait.get("url", "").startswith("https://"):
        payload["click"] = wait["url"]
    try:
        status, text = post(cfg["server"], json.dumps(payload))
    except Exception as exc:  # a push must never stop the toast or the other waits
        status, text = 0, repr(exc)
    if status != 200:
        log(f"ntfy push failed for {wait['id']}: HTTP {status} {text.strip()[:200]}")
        return False
    return True


# --- Tick -------------------------------------------------------------------


def tick(now=None, idle=None, waits=None, toaster=toast, pusher=push, clearer=clear, cfg="read",
         prune=True, reset=()) -> dict:
    """Ping every open wait that is due, and with `prune` drop the state of waits no longer open.
    `reset` names waits whose state starts over (a `start` on an open key). State is saved before
    anything is sent, so a tick that Task Scheduler stops partway doesn't send the same pings again.
    Returns {wait id: (toast, phone)} for the waits pinged."""
    now = time.time() if now is None else now
    idle = _notify.idle_seconds() if idle is None else idle
    questions, keep = None, set()
    if waits is None:
        known = set(_read_state())
        try:  # outside the lock: `claude agents` can take 30 seconds
            questions, keep = stale_questions(now, known=known)
        except Exception:
            questions, keep = [], {k for k in known if k.startswith("q:")}
            log("reading stale questions crashed: " + traceback.format_exc().strip().replace("\n", " | "))
    cfg = ntfy_config() if cfg == "read" else cfg
    with state_lock():
        if questions is not None:  # declared waits are read under the lock, so a `start` or `stop`
            waits = declared_waits() + questions  # made while `claude agents` ran is seen
        state = _read_state()
        for wait_id in reset:
            state.pop(wait_id, None)
        open_ids = {w["id"] for w in waits}
        # A question the read couldn't settle may still be open, so its state is kept.
        gone = [k for k in state if prune and k not in open_ids and k not in keep]
        for wait_id in gone:
            del state[wait_id]
        sends = []
        for wait in waits:
            st = state.setdefault(wait["id"], {})
            show, phone = plan(st, now, idle, wait.get("all") is True)
            if wait["id"].startswith("x:") and now - st.get("capped_at", now) >= CLEANUP_AFTER:
                if remove_wait(wait["id"][2:]):  # else keep its state, so it stays capped, and retry
                    del state[wait["id"]]
                    gone.append(wait["id"])
                    log(f"deleted {wait['id']}: nobody stopped it a day after its 4-hour cap")
            elif show or phone:
                sends.append((wait, show, phone and bool(cfg)))
        _write_json(state_dir() / "state.json", state)
    for wait_id in gone:
        clearer(wait_id)
    pinged = {}
    for wait, show, phone in sends:
        if show:
            toaster(wait)
        if phone:
            pusher(cfg, wait)
        pinged[wait["id"]] = (show, phone)
        log(f"pinged {wait['id']}: toast{' and phone' if phone else ''}")
    return pinged


def start(key: str, reason: str, url: str, every_channel: bool = False, **surfaces) -> int:
    """`surfaces` (toaster, pusher, cfg, now, idle) pass through to `tick`, for tests."""
    if not _KEY.match(key):
        print("[desk-ping] --key takes letters, digits, '.', '-' and '_' (at most 80)")
        return 2
    path = waits_dir() / f"{key}.json"
    existed = path.exists()
    _write_json(path, {"reason": reason, "url": url, "session": os.environ.get(_notify.SESSION_ENV, ""),
                       "startedAt": time.time(), "all": every_channel})
    wait_id = "x:" + key
    try:  # A new step under an open key starts over, so an earlier wait's cap doesn't silence it.
        pinged = tick(waits=[w for w in declared_waits() if w["id"] == wait_id], prune=False,
                      reset=[wait_id], **surfaces)
    except TimeoutError as exc:
        print(f"[desk-ping] wait '{key}' recorded, but {exc}; the next tick, within a minute, pings it.")
        return 0
    shown, phone = pinged.get(wait_id, (False, False))
    now = ("quiet hours (22:00-06:00), nothing sent now" if quiet(surfaces.get("now") or time.time()) else
           "toast and phone push sent" if phone else "toast shown" if shown else "nothing due yet")
    print(f"[desk-ping] wait '{key}' {'updated (it was already open)' if existed else 'started'}: {now}. "
          f"It pings until `desk-ping.py stop --key {key}`, or for at most 4 hours.")
    return 0


def stop(key: str, clearer=None) -> int:
    path = waits_dir() / f"{key}.json"
    if not _KEY.match(key) or not path.exists():
        open_keys = ", ".join(w["id"][2:] for w in declared_waits()) or "none"
        print(f"[desk-ping] no open wait '{key}'; open waits: {open_keys}")
        return 1
    wait_id = "x:" + key
    try:
        with state_lock():
            with contextlib.suppress(OSError):
                path.unlink()
            state = _read_state()
            if wait_id in state:
                del state[wait_id]
                _write_json(state_dir() / "state.json", state)
    except TimeoutError as exc:
        print(f"[desk-ping] couldn't stop '{key}': {exc}. Run the same command again.")
        return 1
    if clearer:
        clearer(wait_id)
    elif sys.platform == "win32":
        clear(wait_id)
    print(f"[desk-ping] wait '{key}' stopped and its toast cleared")
    return 0


def status() -> int:
    cfg = ntfy_config()
    print("Phone pushes: " + ("on (topic " + masked(cfg["topic"]) + ")" if cfg else
                              "off, so waits show desktop toasts only (turn on with --ntfy-setup)"))
    waits = declared_waits()
    print(f"Declared waits ({len(waits)}):")
    for w in waits:
        print(f"  {w['id'][2:]}: {w['reason']}")
    questions = [k[2:] for k in _read_state() if k.startswith("q:")]
    print(f"Unanswered questions being pinged, as of the last tick ({len(questions)}):")
    for session in questions:
        print(f"  a question in session {session}")
    if quiet(time.time()):
        print("Quiet hours now (22:00-06:00): nothing is pinged until 06:00.")
    print(f"Log: {state_dir() / 'desk-ping.log'}")
    return 0


def ntfy_setup() -> int:
    path = config_path()
    try:  # not _read_json: a file that won't parse must stop setup, not be overwritten
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        print(f"{path} isn't a readable JSON object. Fix or move it, then run --ntfy-setup again.")
        return 1
    if "ntfy" in data:
        cfg = ntfy_config()
        print(f"Phone pushes are already set up in {path}"
              + (f" (topic {masked(cfg['topic'])}; the full name is in that file)." if cfg
                 else ", but the 'ntfy' block is invalid (see the log).")
              + " To make a new topic, delete the 'ntfy' block and run --ntfy-setup again.")
        return 0
    if path.exists():
        backup = path.with_suffix(".json.bak")
        if not backup.exists():
            backup.write_bytes(path.read_bytes())
    data["ntfy"] = {"server": NTFY_SERVER, "topic": "desk-" + secrets.token_urlsafe(16).replace("-", "_")}
    _write_json(path, data)
    cfg = ntfy_config()
    if cfg is None or cfg["topic"] != data["ntfy"]["topic"]:
        print(f"Wrote {path} but couldn't read the topic back.")
        return 1
    print(f"Wrote the phone topic to {path}. Pushes reach the phone only after these steps.\n"
          "The user, on the phone:\n"
          "  1. Install ntfy: https://play.google.com/store/apps/details?id=io.heckel.ntfy "
          "(iPhone: https://apps.apple.com/app/ntfy/id1625396347)\n"
          f"  2. Tap +, enter the topic {cfg['topic']}, leave 'Use another server' off (ntfy.sh), "
          "and tap Subscribe.\n"
          "Then, on this machine, whoever ran this (a session may):\n"
          f"  3. py -3 {os.path.abspath(__file__)} --test\n"
          "     It shows one toast and sends one push; the phone should show 'Needed at your desk'.\n"
          "     If it doesn't, re-check the topic.\n"
          "The topic name is the only secret: anyone who has it can read these pings. Show it to the user "
          "only, never in a PR, issue, journal or log. --status shows it masked. To turn phone pushes off, "
          f"delete the 'ntfy' block from {path}")
    return 0


def test() -> int:
    wait = {"id": "x:desk-ping-test", "reason": "test ping from desk-ping.py --test", "url": "",
            "session": os.environ.get(_notify.SESSION_ENV, "")}
    shown = toast(wait)
    cfg = ntfy_config()
    pushed = push(cfg, wait) if cfg else None
    print(f"[desk-ping] toast shown: {shown}; phone push: "
          f"{'off (run --ntfy-setup)' if pushed is None else pushed}")
    return 0 if shown and pushed is not False else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("action", nargs="?", choices=["start", "stop"])
    p.add_argument("--key")
    p.add_argument("--reason")
    p.add_argument("--url", default="")
    p.add_argument("--all-channels", action="store_true",
                   help="with start: toast and phone push together, whatever the desk input")
    group = p.add_mutually_exclusive_group()
    for flag in ("--tick", "--status", "--ntfy-setup", "--test"):
        group.add_argument(flag, action="store_true")
    a = p.parse_args(argv)
    if a.ntfy_setup:
        return ntfy_setup()
    if a.status:
        return status()
    if a.action == "stop":
        if not a.key:
            p.error("stop is missing --key; for example: stop --key myrepo-uac (--status lists the open keys)")
        return stop(a.key)
    if sys.platform != "win32":
        print("[desk-ping] not Windows; no ping")
        return 0
    if a.action == "start":
        if not (a.key and a.reason):
            missing = " and ".join(f for f, v in (("--key", a.key), ("--reason", a.reason)) if not v)
            p.error(f"start is missing {missing}; for example: "
                    "start --key myrepo-uac --reason \"UAC prompt for the installer on ANGSTROM-B\"")
        return start(a.key, a.reason, a.url, a.all_channels)
    if a.test:
        return test()
    if a.tick:
        try:
            tick()
        except Exception:
            log("tick crashed: " + traceback.format_exc().strip().replace("\n", " | "))
        return 0
    p.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
