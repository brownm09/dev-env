#!/usr/bin/env python3
"""Claude Code SessionStart / UserPromptSubmit hook -- tells Claude to wait while the
background npm install in this worktree is still running (dev-env#1072).

Purpose: synchronous companion to the async worktree-npm-install.py hook; while that
install runs, or node_modules is absent, it adds context telling Claude to wait.

worktree-npm-install.py is wired with `"async": true`, so its output reaches Claude
only on the next turn. This hook is synchronous and nearly read-only: a path check,
the installer's lock, and its recorded result (which it marks once reported). The
cheap path checks run before the installer module is loaded, so a prompt outside a
worktree costs nothing more. All the logic lives in
worktree-npm-install.py's install_notice(); this file only wires it to an event,
because a hook command may not carry arguments (ADR-148).

Exit 0 always -- advisory only, never blocks.
"""
import importlib.util
import sys
from pathlib import Path

from _hookinput import load_hook_input
import _hookout
import _hookutil


def _installer():
    path = Path(__file__).resolve().parent / "worktree-npm-install.py"
    spec = importlib.util.spec_from_file_location("worktree_npm_install", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # main() is guarded by __main__
    return module


def main() -> None:
    _hookutil.record_heartbeat("worktree-npm-notice")
    payload = load_hook_input() or {}
    cwd = payload.get("cwd", "") or ""
    if not cwd:
        return
    cwd_path = Path(cwd)
    parts = cwd_path.parts
    if ".claude" not in parts or not (cwd_path / "package.json").exists():
        return  # cheap pre-check; the installer's own test follows
    installer = _installer()
    if not installer.is_eligible_worktree(cwd_path):
        return
    text = installer.install_notice(cwd_path, payload.get("session_id", "") or "")
    if text is None:
        return
    # Literal events only (see _hookout.emit_advisory's migration note).
    if payload.get("hook_event_name") == "SessionStart":
        _hookout.emit_advisory("SessionStart", text)
    else:
        _hookout.emit_advisory("UserPromptSubmit", text)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(0)  # Safe-exit guard: an advisory hook must never block a prompt.
