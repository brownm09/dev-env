#!/usr/bin/env python3
"""Check and order /workstreams priorities, and list the managers a skill change must reach (dev-env#1811).

Purpose: the priority helper behind /workstreams (claude/skills/workstreams/SKILL.md, Steps 1, 4, 6
and 7). Priority 0 is reserved for what the owner wants done at once: it is the only value that can
be shared, and items at 0 run first in, first out. Every other value is unique: among a manager's
streams that are not done (and Queue rows that set their own), and among managers in the registry.

    py -3 workstream-priority.py check <workstream file>
    py -3 workstream-priority.py order <workstream file> [--all]
    py -3 workstream-priority.py register <slug> <priority>
    py -3 workstream-priority.py managers [--list-file <saved list_sessions result>]

`check` exits 1 and names each problem. `order` prints the Queue in start order; `--all` merges every
registered manager's Queue, which is how a manager sees whether it must yield. `register` writes this
manager's global priority to the registry, `~/.claude/workstreams/managers.json`, refusing a non-zero
priority another manager holds. `managers` lists the registry in priority order with each file's
current manager; with `--list-file` (list_sessions, include_archived false) it keeps only the managers
whose session is open, the list a change to the workstreams skill is sent to. Every command takes
`--dir` to read another workstreams folder (tests).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

WORKSTREAMS_DIR = Path.home() / ".claude" / "workstreams"
REGISTRY = "managers.json"
# A Queued cell holding one of these waits for resources, not for its After condition (Step 6).
RESOURCE_WAITS = ("memory hold", "5 working", "yields to")
NEVER = "9999-99-99 99:99"


def read_table(text: str, heading: str) -> list[dict]:
    """The rows of the markdown table under `## <heading>`, as dicts keyed by header cell."""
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
        return [c.strip() for c in line.strip().strip("|").split("|")]

    head = cells(lines[0])
    return [dict(zip(head, cells(line))) for line in lines[2:]]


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
    problems, holders, mobile_worst, other_best = [], {}, None, None
    for s in streams:
        if s.get("State") == "done":
            continue
        try:
            p, mobile = parse_priority(s.get("Priority"))
        except ValueError as e:
            problems.append(f"stream row {s.get('#')}: {e}")
            continue
        if p is None:
            problems.append(f"stream row {s.get('#')}: no priority")
            continue
        holders.setdefault(p, []).append(f"stream row {s.get('#')}")
        if p and mobile:
            mobile_worst = max(mobile_worst or 0, p)
        elif p:
            other_best = min(other_best or p, p)
    for q in read_table(text, "Queue"):
        try:
            p, _ = parse_priority(q.get("Priority"))
        except ValueError as e:
            problems.append(f"queue row {q.get('#')}: {e}")
            continue
        if p is not None:
            holders.setdefault(p, []).append(f"queue row {q.get('#')}")
    for p, who in sorted(holders.items()):
        if p and len(who) > 1:
            problems.append(f"priority {p} is held by {', '.join(who)}: only 0 can be shared")
    if mobile_worst and other_best and other_best < mobile_worst:
        problems.append(f"a stream at {other_best} is ahead of a mobile stream at {mobile_worst}: "
                        "mobile streams come first after 0")
    return problems


def queue_items(text: str, slug: str, manager_priority: int) -> list[dict]:
    """The file's Queue rows with the priority each starts at: its own, else its stream's."""
    stream_p = {}
    for s in read_table(text, "Streams"):
        try:
            stream_p[s.get("#")] = parse_priority(s.get("Priority"))[0]
        except ValueError:
            pass
    items = []
    for q in read_table(text, "Queue"):
        try:
            own = parse_priority(q.get("Priority"))[0]
        except ValueError:
            own = None
        p = own if own is not None else stream_p.get(q.get("Stream row"))
        queued = q.get("Queued", "")
        items.append({"slug": slug, "manager_priority": manager_priority, "row": q.get("#"),
                      "title": q.get("Title", ""), "priority": p, "arrival": arrival(queued),
                      "waits_for_resources": any(w in queued for w in RESOURCE_WAITS)})
    return items


def start_key(item: dict) -> tuple:
    """0 first, first in first out across every manager; then by manager, priority and arrival.
    An item with no priority (an older file) goes last."""
    p = item["priority"]
    if p == 0:
        return (0, item["arrival"])
    if p is None:
        return (2, item["manager_priority"], item["arrival"])
    return (1, item["manager_priority"], p, item["arrival"])


def load_registry(folder: Path) -> dict:
    path = folder / REGISTRY
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("managers", {})


def register(folder: Path, slug: str, priority: int) -> str | None:
    """Writes slug's priority; returns the reason it can't, or None."""
    if priority < 0:
        return "a priority is 0 or more"
    if not (folder / f"{slug}.md").exists():
        return f"no workstream file {folder / (slug + '.md')}"
    managers = load_registry(folder)
    taken = [s for s, m in managers.items() if s != slug and priority and m.get("priority") == priority]
    if taken:
        return f"priority {priority} is held by {taken[0]}: only 0 can be shared"
    managers[slug] = {"priority": priority, "since": datetime.now().strftime("%Y-%m-%d %H:%M")}
    (folder / REGISTRY).write_text(json.dumps({"managers": managers}, indent=2) + "\n", encoding="utf-8")
    return None


def managers_in_order(folder: Path) -> list[dict]:
    rows = []
    for slug, m in load_registry(folder).items():
        f = folder / f"{slug}.md"
        text = f.read_text(encoding="utf-8") if f.exists() else ""
        rows.append({"slug": slug, "priority": m.get("priority"), "since": m.get("since", ""),
                     "file": str(f), "manager": manager_id(text), "missing": not f.exists()})
    return sorted(rows, key=lambda r: (r["priority"] != 0, r["priority"], r["since"]))


def open_ids(list_file: str) -> set[str]:
    text = Path(list_file).read_text(encoding="utf-8")
    data = json.loads(text[text.find("["):] if text.find("[") > 0 else text)
    if isinstance(data, list) and data and all(isinstance(b, dict) and b.get("type") == "text" for b in data):
        data = json.loads("".join(b.get("text", "") for b in data))
    return {s["sessionId"].removeprefix("local_") for s in data if not s.get("isArchived")}


def _print_items(items: list[dict]) -> None:
    for n, i in enumerate(sorted(items, key=start_key), 1):
        p = "none" if i["priority"] is None else i["priority"]
        when = "no time" if i["arrival"] == NEVER else i["arrival"]
        wait = " · waits for resources" if i["waits_for_resources"] else ""
        print(f"{n}. priority {p} · {i['slug']} queue row {i['row']} · {i['title']} · queued {when}{wait}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", default=str(WORKSTREAMS_DIR))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check").add_argument("file")
    o = sub.add_parser("order")
    o.add_argument("file")
    o.add_argument("--all", action="store_true")
    r = sub.add_parser("register")
    r.add_argument("slug")
    r.add_argument("priority", type=int)
    m = sub.add_parser("managers")
    m.add_argument("--list-file")
    args = ap.parse_args(argv)
    folder = Path(args.dir)

    if args.cmd == "check":
        problems = check(Path(args.file).read_text(encoding="utf-8"))
        for p in problems:
            print(p)
        if not problems:
            print("priorities sound")
        return 1 if problems else 0
    if args.cmd == "order":
        own = Path(args.file)
        registry = load_registry(folder)
        files = [own] if not args.all else [folder / f"{s}.md" for s in registry]
        if own not in files and own.resolve() not in [f.resolve() for f in files]:
            files.insert(0, own)
        items = []
        for f in files:
            if f.exists():
                mp = registry.get(f.stem, {}).get("priority", 0)
                items += queue_items(f.read_text(encoding="utf-8"), f.stem, mp)
        _print_items(items)
        return 0
    if args.cmd == "register":
        reason = register(folder, args.slug, args.priority)
        print(reason or f"registered {args.slug} at priority {args.priority}")
        return 1 if reason else 0
    alive = open_ids(args.list_file) if args.list_file else None
    for row in managers_in_order(folder):
        if row["missing"]:
            print(f"skip {row['slug']}: no workstream file {row['file']}")
        elif alive is not None and row["manager"].removeprefix("local_") not in alive:
            print(f"skip {row['slug']}: manager {row['manager'] or 'unnamed'} is archived or not listed")
        else:
            print(f"{row['priority']}\t{row['slug']}\t{row['manager']}\t{row['file']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
