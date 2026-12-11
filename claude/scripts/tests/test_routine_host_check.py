#!/usr/bin/env python3
"""routine-host-check.py passes only a machine.json that sets routine_host to true (dev-env#1110).

Required when changing claude/scripts/routine-host-check.py, or the routine-host step in a routine.
Run: py -3 claude/scripts/tests/test_routine_host_check.py

The check is a blocking gate for shared-state routines, so it is calibrated on both sides: the one
known-good input (an object with routine_host true) passes, and every known-bad one fails, including
values that look true (the string "true", 1) and a file that is absent or not JSON. The last case
checks the routines that change shared state call it, and the per-machine ones don't.
"""
import importlib.util
import io
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
ROUTINES = SCRIPTS.parent / "routines"
spec = importlib.util.spec_from_file_location("routine_host_check", SCRIPTS / "routine-host-check.py")
rhc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rhc)

HOST_ROUTINES = ("daily-journal-compose", "biweekly-retro", "weekly-memory-audit",
                 "retro-chain-backstop", "reconcile-project-board", "nightly-cover-letters",
                 "prune-closed-tile-shards")
EVERY_MACHINE = ("prune-stale-worktrees", "reclaim-worktree-disk", "pc-health-daily-check",
                 "pc-health-weekly-analysis", "nightly-research")


def _run(content):
    """Run main() against a machine.json holding `content` (None: no file). Return (code, out)."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "machine.json"
        if content is not None:
            path.write_text(content, encoding="utf-8")
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = rhc.main(["--config", str(path)])
        return code, buf.getvalue()


def test_true_is_host():
    code, out = _run('{"routine_host": true}')
    assert code == 0, (code, out)
    assert "is the routine host" in out, out
    return "routine_host true: exit 0"


def test_false_is_not_host():
    code, out = _run('{"routine_host": false}')
    assert code == 1 and "is not the routine host" in out and "false" in out, (code, out)
    return "routine_host false: exit 1, names the value"


def test_absent_is_not_host():
    code, out = _run(None)
    assert code == 1 and "does not exist" in out, (code, out)
    assert '{"routine_host": true}' in out, out
    return "no machine.json: exit 1, says how to make this machine the host"


def test_malformed_is_not_host():
    code, out = _run('{"routine_host": tru')
    assert code == 1 and "not valid JSON" in out, (code, out)
    return "malformed JSON: exit 1"


def test_lookalikes_are_not_host():
    for content in ('{"routine_host": "true"}', '{"routine_host": 1}', '{}', '[true]', 'true'):
        code, out = _run(content)
        assert code == 1, (content, code, out)
    return "string, number, missing key, array and bare true: all exit 1"


def test_every_routine_is_classified():
    routines = {p.parent.name for p in ROUTINES.glob("*/SKILL.md")}
    unlisted = sorted(routines - set(HOST_ROUTINES) - set(EVERY_MACHINE))
    assert not unlisted, (f"routines in neither list: {unlisted}. Add each to HOST_ROUTINES if it "
                          "changes state other machines share (and give it the check), else to EVERY_MACHINE")
    gone = sorted((set(HOST_ROUTINES) | set(EVERY_MACHINE)) - routines)
    assert not gone, f"listed routines with no SKILL.md: {gone}"
    return f"all {len(routines)} routines are classified host or every machine"


def test_routines_call_the_check():
    missing = [r for r in HOST_ROUTINES
               if "routine-host-check.py" not in (ROUTINES / r / "SKILL.md").read_text(encoding="utf-8")]
    assert not missing, f"host-only routines without the check: {missing}"
    extra = [r for r in EVERY_MACHINE
             if "routine-host-check.py" in (ROUTINES / r / "SKILL.md").read_text(encoding="utf-8")]
    assert not extra, f"every-machine routines that would stop off the host: {extra}"
    sync = (SCRIPTS.parent / "skills" / "sync-routine-worktree" / "SKILL.md").read_text(encoding="utf-8")
    assert "routine-host-check.py" not in sync, "sync-routine-worktree must not gate on the host"
    return f"{len(HOST_ROUTINES)} host-only routines call it; {len(EVERY_MACHINE)} others and sync-routine-worktree don't"


def main() -> int:
    tests = [test_true_is_host, test_false_is_not_host, test_absent_is_not_host,
             test_malformed_is_not_host, test_lookalikes_are_not_host, test_every_routine_is_classified,
             test_routines_call_the_check]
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
