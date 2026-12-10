#!/usr/bin/env python3
"""A gh pr merge that merged but exited non-zero still reaches the six merge hooks (dev-env#1436).

Required when changing which hooks `claude/settings.shared.json` wires for PostToolUseFailure,
or how any of the six merge-consequence hooks reads its payload.
Run: py -3 claude/scripts/tests/test_merge_hooks_on_failure.py

Claude Code runs PostToolUseFailure, not PostToolUse, for a shell call that exits
non-zero. Its payload carries `error` and no `tool_response`. A merge whose later
branch delete fails (`Reference does not exist`) is that shape: 7 of the 59 failed
`gh pr merge` results in 60 days of transcripts had really merged. Each case below
feeds one hook's real main() that payload, with the live merge check injected, and
checks the hook reaches its action. The last case checks the wiring itself.
"""
import importlib.util
import io
import json
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "tests"))

from _heartbeat_isolation import isolate_heartbeat  # noqa: E402

isolate_heartbeat()

HOOKS = ("post-pr-merge-pull", "post-pr-merge-reclaim", "post-pr-merge-project",
         "post-merge-tile-checkpoint", "usage-snapshot", "pr-merge-reminder")
PR, REPO = 2464, "o/r"
COMMAND = f"gh pr merge {PR} --repo {REPO} --squash --delete-branch"


def _load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(module, cwd, patches):
    """Run module.main() on a PostToolUseFailure payload; return (exit code, stderr, confirm calls)."""
    calls = []

    def fake_confirm(pr_number, repo, merge_dir):
        calls.append((pr_number, repo))
        return pr_number

    payload = {
        "hook_event_name": "PostToolUseFailure",
        "tool_name": "Bash",
        "tool_input": {"command": COMMAND},
        "tool_use_id": "toolu_test",
        "error": 'Exit code 1\n{"message":"Reference does not exist"}',
        "cwd": cwd,
    }
    saved = {key: getattr(module, key) for key in patches}
    if hasattr(module, "confirm_merge_via_gh"):
        saved.setdefault("confirm_merge_via_gh", module.confirm_merge_via_gh)
        module.confirm_merge_via_gh = fake_confirm
    if hasattr(module, "resolve_merge"):
        real_resolve = module.resolve_merge
        saved.setdefault("resolve_merge", real_resolve)
        module.resolve_merge = lambda c, o, d: real_resolve(c, o, d, confirm_fn=fake_confirm)
    for key, value in patches.items():
        setattr(module, key, value)
    real_stdin, real_stderr = sys.stdin, sys.stderr
    sys.stdin, sys.stderr = io.StringIO(json.dumps(payload)), io.StringIO()
    code = 0
    try:
        module.main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    finally:
        err = sys.stderr.getvalue()
        sys.stdin, sys.stderr = real_stdin, real_stderr
        for key, value in saved.items():
            setattr(module, key, value)
    return code, err, calls


def test_pull() -> str:
    module, pulled = _load("post-pr-merge-pull"), []
    with tempfile.TemporaryDirectory() as tmp:
        code, err, calls = _run(module, tmp, {
            "extract_repo": lambda c, d: REPO,
            "REPO_LOCAL_PATHS": {REPO: tmp},
            "list_worktrees": lambda p: [],
            "pull_main": lambda p, r, m: pulled.append(r) or "pulled",
            "park_worktree_off_main": lambda c, w: None,
        })
    assert calls == [(PR, REPO)], calls
    assert pulled == [REPO], (code, err)
    return "post-pr-merge-pull fast-forwards main after a failed-exit merge"


def test_reclaim() -> str:
    module, spawned = _load("post-pr-merge-reclaim"), []
    with tempfile.TemporaryDirectory() as tmp:
        code, err, calls = _run(module, tmp, {"_spawn_reclaim": lambda c: spawned.append(c) or False})
    assert calls == [(PR, REPO)], calls
    assert len(spawned) == 1, (code, err)
    return "post-pr-merge-reclaim spawns the reclaim after a failed-exit merge"


def test_project() -> str:
    module, bodies = _load("post-pr-merge-project"), []
    config = {"status_field_id": "s", "done_option_id": "d", "repo": REPO}
    with tempfile.TemporaryDirectory() as tmp:
        code, err, calls = _run(module, tmp, {
            "load_config": lambda d: config,
            "get_pr_body": lambda n, r: bodies.append((n, r)) or "",
        })
    assert calls == [(PR, REPO)], calls
    assert bodies == [(PR, REPO)], (code, err)
    return "post-pr-merge-project reads the merged PR's body for its board move"


def test_tile_checkpoint() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        code, err, calls = _run(_load("post-merge-tile-checkpoint"), tmp, {})
    assert calls == [(PR, REPO)], calls
    assert code == 2 and "[tile-checkpoint]" in err, (code, err)
    return "post-merge-tile-checkpoint emits its tile reminder"


def test_usage_snapshot() -> str:
    module, traces = _load("usage-snapshot"), []
    with tempfile.TemporaryDirectory() as tmp:
        # No credentials: stays offline and reaches the report step's first output.
        code, err, calls = _run(module, tmp, {"_log_merge_trace": traces.append,
                                              "load_credentials": lambda: None})
    assert calls == [(PR, REPO)], calls
    assert traces and traces[0]["confirmed"] is True and traces[0]["pr"] == PR, traces
    assert code == 2 and "[usage-snapshot] Skipped" in err, (code, err)
    return "usage-snapshot confirms the merge and reaches its report (Skipped line, offline)"


def test_reminder() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        code, err, calls = _run(_load("pr-merge-reminder"), tmp, {})
    assert calls == [(PR, REPO)], calls
    assert code == 2 and "gh pr merge detected" in err, (code, err)
    return "pr-merge-reminder emits its journal reminder"


def test_wired_for_post_tool_use_failure() -> str:
    settings = json.loads((REPO_ROOT / "claude" / "settings.shared.json").read_text(encoding="utf-8"))
    entries = settings["hooks"].get("PostToolUseFailure", [])
    for tool in ("Bash", "PowerShell"):
        commands = " ".join(h["command"] for e in entries if e.get("matcher") == tool for h in e["hooks"])
        missing = [name for name in HOOKS if f"/scripts/{name}.py" not in commands]
        assert not missing, f"{tool}: not wired for PostToolUseFailure: {missing}"
    return "all six merge hooks are wired for PostToolUseFailure on Bash and PowerShell"


def main() -> int:
    tests = [test_pull, test_reclaim, test_project, test_tile_checkpoint, test_usage_snapshot,
             test_reminder, test_wired_for_post_tool_use_failure]
    passed = failed = 0
    for fn in tests:
        try:
            print(f"PASS: {fn.__name__}\n      {fn()}")
            passed += 1
        except Exception as exc:  # noqa: BLE001 -- report every case
            print(f"FAIL: {fn.__name__}\n      {type(exc).__name__}: {exc}")
            failed += 1
    print(f"\nTests: {passed} passed, 0 skipped, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
