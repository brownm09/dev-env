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

Nothing is pinged from 22:00 to 06:00 local time. A wait stops pinging after 4 hours of pinging
time (the quiet hours don't count), and stops at once when it is resolved.

A wait is either
  - declared: a session or script runs `start` when it hits a desk-only step and `stop` when done;
  - a stale question: a session's question dialog (as `waiting-session-record.py` records it) open
    for 15 minutes or more, whose session `claude agents --json` still lists as `waiting`.

  desk-ping.py start --key K --reason TEXT [--url URL]   declare a wait and ping at once
  desk-ping.py stop --key K                               resolve it and clear its toast

A declared wait stays open until `stop`; one whose session ends without it pings until its 4-hour
cap, so stop it by key (`--status` lists the open ones). `start` with an open key updates it.
  desk-ping.py --tick                                     the scheduled task's payload
  desk-ping.py --status                                   phone pushes on or off, and the open waits
  desk-ping.py --ntfy-setup                               turn on phone pushes (prints phone steps)
  desk-ping.py --test                                     one toast and one phone push, now

Phone pushes go to a secret topic in `~/.claude/desk-ping.json` ({"ntfy": {"server", "topic"}});
without it only the desktop is pinged. A push carries the reason, the machine and the wait's link,
never a token. State and log: `~/.claude/scratch/desk-ping/`. Not Windows: prints a line and exits 0.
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


def state_dir() -> Path:
    override = os.environ.get(DIR_ENV)
    return Path(override) if override else Path.home() / ".claude" / "scratch" / "desk-ping"


def waits_dir() -> Path:
    return state_dir() / "waits"


def config_path() -> Path:
    override = os.environ.get(CONFIG_ENV)
    return Path(override) if override else Path.home() / ".claude" / "desk-ping.json"


def log(message: str) -> None:
    with contextlib.suppress(OSError):
        state_dir().mkdir(parents=True, exist_ok=True)
        with open(state_dir() / "desk-ping.log", "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {message}\n")


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, path)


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
                        "session": data.get("session") or ""})
    return out


def stale_questions(now: float, queue=None) -> "list[dict]":
    """Session questions open for STALE_AFTER seconds or more whose session still waits."""
    queue = queue or _load("signoff_queue", "signoff-queue.py")
    records, _ = queue.read_records(queue.WAITING_DIR)
    old = [r for r in records if now - r["askedAt"] >= STALE_AFTER]
    if not old:
        return []
    try:
        live = {str(a.get("sessionId")): a for a in queue.run_agents() if isinstance(a, dict)}
    except queue.AgentsError as exc:
        log(f"could not check which questions still wait ({exc}); pinging for every stale record")
        live = None
    out = []
    for r in old:
        agent = live.get(r["sessionId"]) if live is not None else None
        if live is not None and (agent is None or agent.get("status") != "waiting"):
            continue
        name = str((agent or {}).get("name") or os.path.basename(r["cwd"].rstrip("\\/")) or r["id"])
        first = r["questions"][0]["question"]
        out.append({"id": "q:" + r["id"], "reason": f"{name} is waiting on your answer: {first}",
                    "url": "", "session": r["id"]})
    return out


# --- Schedule ---------------------------------------------------------------


def quiet(now: float) -> bool:
    hour = time.localtime(now).tm_hour
    return hour >= QUIET_FROM or hour < QUIET_TO


def due(last, now: float, every: float) -> bool:
    return last is None or now - last >= every - SLACK


def plan(st: dict, now: float, idle) -> "tuple[bool, bool]":
    """(toast, phone) for one wait this tick, updating its state `st` in place."""
    step = min(max(now - st.get("last_tick", now), 0), MAX_STEP)
    st["last_tick"] = now
    if quiet(now):
        return False, False
    st["awake"] = st.get("awake", 0) + step
    if st["awake"] > CAP:
        return False, False
    away = idle is not None and idle >= DESK_ACTIVE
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
    if not isinstance(block, dict):
        return None
    server = str(block.get("server") or NTFY_SERVER).rstrip("/")
    topic = block.get("topic")
    if not (isinstance(topic, str) and _TOPIC.match(topic) and server.startswith("https://")):
        log("config 'ntfy' needs an https server and a topic (letters, digits, - and _); phone pushes are off")
        return None
    return {"server": server, "topic": topic}


def push(cfg: dict, wait: dict, post=http_post) -> bool:
    payload = {"topic": cfg["topic"], "title": "Needed at your desk", "priority": 4, "tags": ["computer"],
               "message": f"{wait['reason']}\nOn {socket.gethostname()}."[:1000]}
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
         prune=True) -> dict:
    """Ping every open wait that is due, and with `prune` drop the state of waits no longer open.
    Returns {wait id: (toast, phone)} for the waits pinged."""
    now = time.time() if now is None else now
    idle = _notify.idle_seconds() if idle is None else idle
    if waits is None:
        waits = declared_waits()
        try:
            waits += stale_questions(now)
        except Exception:
            log("reading stale questions crashed: " + traceback.format_exc().strip().replace("\n", " | "))
    cfg = ntfy_config() if cfg == "read" else cfg
    path = state_dir() / "state.json"
    state = _read_json(path, {})
    state = state if isinstance(state, dict) else {}
    open_ids = {w["id"] for w in waits}
    for gone in [k for k in state if prune and k not in open_ids]:
        clearer(gone)
        del state[gone]
    pinged = {}
    for wait in waits:
        st = state.setdefault(wait["id"], {})
        show, phone = plan(st, now, idle)
        if show:
            toaster(wait)
        if phone and cfg:
            pusher(cfg, wait)
        if show or phone:
            pinged[wait["id"]] = (show, phone and bool(cfg))
            log(f"pinged {wait['id']}: toast{' and phone' if phone and cfg else ''}")
    _write_json(path, state)
    return pinged


def start(key: str, reason: str, url: str) -> int:
    if not _KEY.match(key):
        print("[desk-ping] --key takes letters, digits, '.', '-' and '_' (at most 80)")
        return 2
    path = waits_dir() / f"{key}.json"
    existed = path.exists()
    _write_json(path, {"reason": reason, "url": url, "session": os.environ.get(_notify.SESSION_ENV, ""),
                       "startedAt": time.time()})
    pinged = tick(waits=[w for w in declared_waits() if w["id"] == "x:" + key], prune=False)
    shown, phone = pinged.get("x:" + key, (False, False))
    now = ("quiet hours (22:00-06:00), nothing sent now" if quiet(time.time()) else
           "toast and phone push sent" if phone else "toast shown" if shown else "nothing due yet")
    print(f"[desk-ping] wait '{key}' {'updated (it was already open)' if existed else 'started'}: {now}. "
          f"It pings until `desk-ping.py stop --key {key}`, or for at most 4 hours.")
    return 0


def stop(key: str) -> int:
    path = waits_dir() / f"{key}.json"
    if not _KEY.match(key) or not path.exists():
        open_keys = ", ".join(w["id"][2:] for w in declared_waits()) or "none"
        print(f"[desk-ping] no open wait '{key}'; open waits: {open_keys}")
        return 1
    with contextlib.suppress(OSError):
        path.unlink()
    wait_id = "x:" + key
    path = state_dir() / "state.json"
    state = _read_json(path, {})
    if isinstance(state, dict) and wait_id in state:
        del state[wait_id]
        _write_json(path, state)
    if sys.platform == "win32":
        clear(wait_id)
    print(f"[desk-ping] wait '{key}' stopped")
    return 0


def status() -> int:
    cfg = ntfy_config()
    print(f"Phone pushes: {'on (topic ' + cfg['topic'] + ')' if cfg else 'off (turn on with --ntfy-setup)'}")
    waits = declared_waits()
    print(f"Declared waits ({len(waits)}):")
    for w in waits:
        print(f"  {w['id'][2:]}: {w['reason']}")
    state = _read_json(state_dir() / "state.json", {})
    state = state if isinstance(state, dict) else {}
    print(f"Waits pinged at the last tick, declared and stale questions ({len(state)}):")
    for wait_id in state:
        print(f"  {'question in session ' + wait_id[2:] if wait_id.startswith('q:') else wait_id[2:]}")
    if quiet(time.time()):
        print("Quiet hours now (22:00-06:00): nothing is pinged until 06:00.")
    print(f"Log: {state_dir() / 'desk-ping.log'}")
    return 0


def ntfy_setup() -> int:
    path = config_path()
    data = _read_json(path, {}) if path.exists() else {}
    if not isinstance(data, dict):
        print(f"{path} isn't a JSON object. Fix or move it, then run --ntfy-setup again.")
        return 1
    if "ntfy" in data:
        cfg = ntfy_config()
        print(f"Phone pushes are already set up in {path}"
              + (f" (topic {cfg['topic']})." if cfg else ", but the 'ntfy' block is invalid (see the log).")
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
    print(f"Wrote the phone topic to {path}. Pushes reach the phone only after these steps on it:\n"
          "  1. Install ntfy: https://play.google.com/store/apps/details?id=io.heckel.ntfy\n"
          f"  2. Tap +, enter the topic {cfg['topic']}, leave 'Use another server' off (ntfy.sh), "
          "and tap Subscribe.\n"
          f"  3. Run: py -3 {os.path.abspath(__file__)} --test\n"
          "     The phone should show 'Needed at your desk'. If it doesn't, re-check the topic.\n"
          f"The topic name is the only secret: anyone who has it can read these pings. To turn phone "
          f"pushes off, delete the 'ntfy' block from {path}")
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
            p.error("stop needs --key")
        return stop(a.key)
    if sys.platform != "win32":
        print("[desk-ping] not Windows; no ping")
        return 0
    if a.action == "start":
        if not (a.key and a.reason):
            p.error("start needs --key and --reason")
        return start(a.key, a.reason, a.url)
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
