#!/usr/bin/env python3
"""Check and order /workstreams priorities, and list the managers a skill change must reach (dev-env#1811).

Purpose: the priority helper behind /workstreams (claude/skills/workstreams/SKILL.md, Steps 1, 4, 6
and 7). Priority 0 is reserved for what the owner wants done at once: it is the only value that can
be shared, and items at 0 run first in, first out. Every other value is unique: among a manager's
streams that are not done (and Queue rows that set their own), and among managers in the registry.

    py -3 workstream-priority.py check <workstream file>
    py -3 workstream-priority.py order <workstream file> [--all [--list-file <list>]]
    py -3 workstream-priority.py register <slug> <priority>
    py -3 workstream-priority.py unregister <slug>
    py -3 workstream-priority.py managers [--list-file <list>]

`check` exits 1 and names each problem. `order` prints the Queue in start order, with a warning line
for each row whose priority it can't read; `--all` merges every registered manager's Queue, which is
how a manager sees whether it must yield, and with `--list-file` leaves out managers whose session
isn't open. A manager with no registry entry ranks after every registered one. `register` writes a
manager's global priority to the registry, `~/.claude/workstreams/managers.json`, under a lock,
refusing a non-zero value another manager holds (an entry whose file is gone holds nothing);
`unregister` removes an entry. `managers` lists the registry in priority order with each file's
current manager; with `--list-file` (a saved list_sessions result made with include_archived true)
it skips the archived ones and marks the ones the list doesn't show, which are still messaged.
`<list>` is always such a saved result. Exit 2 on a missing file or an unreadable registry. Every
command takes `--dir` to read another workstreams folder (tests).
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from housekeeping import load_list  # noqa: E402  (the one list_sessions parser)

WORKSTREAMS_DIR = Path.home() / ".claude" / "workstreams"
REGISTRY = "managers.json"
# A Queued cell holding one of these waits for a resource, not for its After condition (SKILL.md
# Step 6, *Priority when resources are short*; a test checks the skill names each one).
RESOURCE_WAITS = ("memory hold", "5 working")
NEVER = "9999-99-99 99:99"
UNREGISTERED = 10 ** 9  # ranks after every registered manager


class RegistryError(Exception):
    pass


def read_table(text: str, heading: str) -> list[dict]:
    """The rows of the markdown table under `## <heading>`, as dicts keyed by header cell. A cell
    split on an unescaped `|`; a row with more cells than the header (a brief holding a pipe) gives
    the extra ones to its Brief column, so the columns after it still line up."""
    m = re.search(rf"^## {re.escape(heading)}\s*$", text, re.M)
    if not m:
        return []
    lines = []
    for line in text[m.end():].splitlines():
        if line.startswith("## "):
            break
        if line.startswith("|"):
            lines.append(line)
        elif lines:
            break
    if len(lines) < 2:
        return []

    def cells(line: str) -> list[str]:
        return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]

    head = cells(lines[0])
    rows = []
    for line in lines[2:]:
        c = cells(line)
        if len(c) > len(head) and "Brief" in head:
            b = head.index("Brief")
            extra = len(c) - len(head)
            c = c[:b] + [" | ".join(c[b:b + extra + 1])] + c[b + extra + 1:]
        rows.append(dict(zip(head, c)))
    return rows


def parse_priority(cell: str | None) -> tuple[int | None, bool]:
    """(priority, mobile) from a Priority cell such as `0`, `3` or `1 mobile`; (None, False) if blank."""
    words = (cell or "").split()
    if not words:
        return None, False
    if not words[0].isdigit():
        raise ValueError(f"priority {cell!r} is not a whole number of 0 or more")
    return int(words[0]), "mobile" in words[1:]


def arrival(cell: str) -> str:
    m = re.search(r"\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2})?", cell or "")
    return m.group(0) if m else NEVER


def manager_id(text: str) -> str:
    m = re.search(r"^Manager: (\S+)", text, re.M)
    return m.group(1) if m else ""


def check(text: str) -> list[str]:
    """Every priority problem in one workstream file; empty when it is sound."""
    streams = read_table(text, "Streams")
    if streams and "Priority" not in streams[0]:
        return ["Streams has no Priority column: add one at the next write (Step 1)"]
    problems, holders, ranked, done = [], {}, [], set()
    stream_p, stream_mobile = {}, {}
    for s in streams:
        if s.get("State") == "done":
            done.add(s.get("#"))
            continue
        try:
            p, mobile = parse_priority(s.get("Priority"))
        except ValueError as e:
            problems.append(f"stream row {s.get('#')}: {e}")
            continue
        if p is None:
            problems.append(f"stream row {s.get('#')}: no priority")
            continue
        stream_p[s.get("#")], stream_mobile[s.get("#")] = p, mobile
        holders.setdefault(p, []).append(f"stream row {s.get('#')}")
        ranked.append((p, mobile, f"stream row {s.get('#')}"))
    for q in read_table(text, "Queue"):
        name, row = f"queue row {q.get('#')}", q.get("Stream row")
        try:
            p, _ = parse_priority(q.get("Priority"))
        except ValueError as e:
            problems.append(f"{name}: {e}")
            continue
        if p is None or p == stream_p.get(row):  # blank, or its stream's value written out: inherited
            if p is None and row in done:
                problems.append(f"{name}: its stream row {row} is done, so it has no priority: give it its own")
            continue
        holders.setdefault(p, []).append(name)
        ranked.append((p, stream_mobile.get(row, False), name))
    for p, who in sorted(holders.items()):
        if p and len(who) > 1:
            problems.append(f"priority {p} is held by {', '.join(who)}: only 0 can be shared")
    mobile = [(p, n) for p, m, n in ranked if p and m]
    other = [(p, n) for p, m, n in ranked if p and not m]
    if mobile and other and min(other)[0] < max(mobile)[0]:
        problems.append(f"{min(other)[1]} at {min(other)[0]} is ahead of mobile {max(mobile)[1]} at "
                        f"{max(mobile)[0]}: mobile work comes first after 0")
    return problems


def queue_items(text: str, slug: str, manager_priority: int) -> tuple[list[dict], list[str]]:
    """The file's Queue rows with the priority each starts at (its own, else its stream's), and a
    warning for each priority it couldn't read, which then ranks last."""
    stream_p, warnings = {}, []
    for s in read_table(text, "Streams"):
        try:
            stream_p[s.get("#")] = parse_priority(s.get("Priority"))[0]
        except ValueError as e:
            warnings.append(f"warning: {slug} stream row {s.get('#')}: {e}; its rows rank last")
    items = []
    for q in read_table(text, "Queue"):
        try:
            own = parse_priority(q.get("Priority"))[0]
            p = own if own is not None else stream_p.get(q.get("Stream row"))
        except ValueError as e:
            warnings.append(f"warning: {slug} queue row {q.get('#')}: {e}; it ranks last")
            p = None
        queued = q.get("Queued", "")
        items.append({"slug": slug, "manager_priority": manager_priority, "row": q.get("#"),
                      "title": q.get("Title", ""), "priority": p, "arrival": arrival(queued),
                      "waits_for_resources": any(w in queued for w in RESOURCE_WAITS)})
    return items, warnings


def start_key(item: dict) -> tuple:
    """0 first, first in first out across every manager; then by manager, priority and arrival.
    An item with no priority (an older file, or one unreadable) goes last."""
    p = item["priority"]
    if p == 0:
        return (0, item["arrival"])
    if p is None:
        return (2, item["manager_priority"], item["arrival"])
    return (1, item["manager_priority"], p, item["arrival"])


def load_registry(folder: Path) -> dict:
    """slug -> entry for every well-formed entry; raises RegistryError on a file it can't read."""
    path = folder / REGISTRY
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        managers = data["managers"]
        if not isinstance(managers, dict):
            raise TypeError("managers is not an object")
    except (ValueError, KeyError, TypeError) as e:
        raise RegistryError(f"{path} is unreadable ({e}): fix or delete it, then register again") from e
    return {s: m for s, m in managers.items()
            if isinstance(m, dict) and isinstance(m.get("priority"), int) and m["priority"] >= 0}


@contextlib.contextmanager
def _locked(folder: Path, timeout: float = 15.0):
    """One writer at a time: an exclusive lock file, taken over once older than a minute."""
    lock = folder / (REGISTRY + ".lock")
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            with contextlib.suppress(OSError):
                if time.time() - lock.stat().st_mtime > 60:
                    lock.unlink()
                    continue
            if time.monotonic() > deadline:
                raise RegistryError(f"{lock} is held by another writer; try again") from None
            time.sleep(0.1)
    try:
        yield
    finally:
        os.close(fd)
        with contextlib.suppress(OSError):
            lock.unlink()


def _save(folder: Path, managers: dict) -> None:
    tmp = folder / (REGISTRY + ".tmp")
    tmp.write_text(json.dumps({"managers": managers}, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, folder / REGISTRY)


def register(folder: Path, slug: str, priority: int) -> str | None:
    """Writes slug's priority; returns the reason it can't, or None."""
    if priority < 0:
        return "a priority is 0 or more"
    if not (folder / f"{slug}.md").exists():
        return f"no workstream file {folder / (slug + '.md')}"
    with _locked(folder):
        managers = load_registry(folder)
        taken = [s for s, m in managers.items() if s != slug and priority and m["priority"] == priority
                 and (folder / f"{s}.md").exists()]
        if taken:
            return f"priority {priority} is held by {taken[0]}: only 0 can be shared"
        old = managers.get(slug, {})
        since = old.get("since") if old.get("priority") == priority else None
        managers[slug] = {"priority": priority, "since": since or datetime.now().strftime("%Y-%m-%d %H:%M")}
        _save(folder, managers)
    return None


def unregister(folder: Path, slug: str) -> str | None:
    with _locked(folder):
        managers = load_registry(folder)
        if slug not in managers:
            return f"{slug} is not registered"
        del managers[slug]
        _save(folder, managers)
    return None


def managers_in_order(folder: Path) -> list[dict]:
    rows = []
    for slug, m in load_registry(folder).items():
        f = folder / f"{slug}.md"
        text = f.read_text(encoding="utf-8") if f.exists() else ""
        rows.append({"slug": slug, "priority": m["priority"], "since": m.get("since", ""),
                     "file": str(f), "manager": manager_id(text), "missing": not f.exists()})
    return sorted(rows, key=lambda r: (r["priority"] != 0, r["priority"], r["since"]))


def session_states(list_file: str) -> dict[str, bool]:
    """Session id (no `local_` prefix) -> archived, from a saved list_sessions result."""
    return {s["sessionId"].removeprefix("local_"): bool(s.get("isArchived")) for s in load_list(list_file)}


def _print_items(items: list[dict]) -> None:
    for n, i in enumerate(sorted(items, key=start_key), 1):
        p = "none" if i["priority"] is None else i["priority"]
        when = "no time" if i["arrival"] == NEVER else i["arrival"]
        mgr = " (unregistered)" if i["manager_priority"] == UNREGISTERED else ""
        wait = " · waits for resources" if i["waits_for_resources"] else ""
        print(f"{n}. priority {p} · {i['slug']}{mgr} queue row {i['row']} · {i['title']} · queued {when}{wait}")


def main(argv: list[str] | None = None) -> int:
    with contextlib.suppress(AttributeError, ValueError):
        sys.stdout.reconfigure(encoding="utf-8")  # titles are free text; cp1252 can't print them all
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", default=str(WORKSTREAMS_DIR))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check").add_argument("file")
    o = sub.add_parser("order")
    o.add_argument("file")
    o.add_argument("--all", action="store_true")
    o.add_argument("--list-file")
    r = sub.add_parser("register")
    r.add_argument("slug")
    r.add_argument("priority", type=int)
    sub.add_parser("unregister").add_argument("slug")
    m = sub.add_parser("managers")
    m.add_argument("--list-file")
    args = ap.parse_args(argv)
    folder = Path(args.dir)

    if args.cmd in ("check", "order") and not Path(args.file).exists():
        print(f"no workstream file {args.file}")
        return 2
    try:
        if args.cmd == "check":
            problems = check(Path(args.file).read_text(encoding="utf-8"))
            print("\n".join(problems) if problems else "priorities sound")
            return 1 if problems else 0
        if args.cmd == "order":
            return _order(folder, args)
        if args.cmd in ("register", "unregister"):
            reason = (register(folder, args.slug, args.priority) if args.cmd == "register"
                      else unregister(folder, args.slug))
            print(reason or f"{args.cmd}ed {args.slug}")
            return 1 if reason else 0
        states = session_states(args.list_file) if args.list_file else None
        for row in managers_in_order(folder):
            mid = row["manager"].removeprefix("local_")
            if row["missing"]:
                print(f"skip {row['slug']}: no workstream file {row['file']}")
            elif states is not None and states.get(mid):
                print(f"skip {row['slug']}: manager {row['manager']} is archived")
            else:
                note = "\t(not in the list: message it anyway)" if states is not None and mid not in states else ""
                print(f"{row['priority']}\t{row['slug']}\t{row['manager']}\t{row['file']}{note}")
        return 0
    except RegistryError as e:
        print(e)
        return 2


def _order(folder: Path, args) -> int:
    own = Path(args.file).resolve()
    registry = load_registry(folder)
    files = [own]
    if args.all:
        states = session_states(args.list_file) if args.list_file else None
        for slug in registry:
            f = (folder / f"{slug}.md").resolve()
            if f == own or not f.exists():
                continue
            mid = manager_id(f.read_text(encoding="utf-8")).removeprefix("local_")
            if states is not None and (mid not in states or states[mid]):
                continue  # its manager isn't open: nothing it queued will start
            files.append(f)
    items = []
    for f in files:
        mp = registry.get(f.stem, {}).get("priority", UNREGISTERED)
        found, warnings = queue_items(f.read_text(encoding="utf-8"), f.stem, mp)
        items += found
        for w in warnings:
            print(w)
    _print_items(items)
    return 0


if __name__ == "__main__":
    sys.exit(main())
