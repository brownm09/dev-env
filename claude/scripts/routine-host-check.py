#!/usr/bin/env python3
"""Say whether this machine is the routine host (dev-env#1110, ADR-178).

Purpose: the first step of every routine that changes state other machines share (the journal,
issues, project boards, career-playbook). Those routines run on one machine only, the routine host,
because their locks are local files and a second machine would run them again. This machine is the
host only when `~/.claude/machine.json` holds `{"routine_host": true}`. A missing file, a malformed
one, or any other value means it is not: a skipped run says so, while a double run is silent.

Usage:
    py -3 ~/.claude/scripts/routine-host-check.py [--config <path>]

Exit 0 and one line when this machine is the host. Exit 1 and the reason, with how to make this
machine the host, when it is not. `/journal-compose` run by hand treats exit 1 as a warning.
"""
import argparse
import json
import socket
import sys
from pathlib import Path

DEFAULT_CONFIG = Path.home() / ".claude" / "machine.json"


def check(config: Path) -> tuple[bool, str]:
    """Return (is_host, reason) for the machine.json at `config`."""
    try:
        raw = config.read_bytes()
    except FileNotFoundError:
        return False, f"{config} does not exist"
    except OSError as exc:
        return False, f"{config} could not be read ({exc})"
    # Windows PowerShell writes a byte-order mark (Set-Content -Encoding UTF8) or UTF-16 (Out-File, >).
    try:
        text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        return False, f"{config} is not UTF-8 or UTF-16 text ({exc})"
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return False, f"{config} is not valid JSON ({exc})"
    if not isinstance(data, dict):
        return False, f"{config} does not hold a JSON object"
    if "routine_host" not in data:
        return False, f"{config} has no routine_host key"
    value = data["routine_host"]
    if value is True:
        return True, f"{config} sets routine_host to true"
    return False, f"{config} sets routine_host to {json.dumps(value)}, not true"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG,
                        help="machine.json to read (default: ~/.claude/machine.json)")
    args = parser.parse_args(argv)
    host = socket.gethostname()
    is_host, reason = check(args.config)
    if is_host:
        print(f"routine-host-check: {host} is the routine host ({reason}).")
        return 0
    print(f"routine-host-check: {host} is not the routine host: {reason}. "
          "Routines that change shared state run only on the routine host (ADR-178). "
          f'To make {host} the host, write {{"routine_host": true}} to {args.config}, '
          "and set it to false on the old host first.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
