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
import re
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
                 "prune-closed-tile-shards", "flaky-test-check")
EVERY_MACHINE = ("prune-stale-worktrees", "reclaim-worktree-disk", "pc-health-daily-check",
                 "pc-health-weekly-analysis", "nightly-research",
                 # Workstream files and sessions are machine-local (dev-env#1735).
                 "workstreams-archive-sweep")
COMMAND = "py -3 ~/.claude/scripts/routine-host-check.py"
# The first line that starts the routine's own work: a step heading, a Steps label or a numbered step.
FIRST_STEP = re.compile(r"^(#+ Step|\*\*Steps:?\*\*|\d+\. )", re.MULTILINE)
# A README Routines row: | schedule | `name` | runs on | purpose |
README_ROW = re.compile(r"^\| [^|\n]+ \| `([a-z0-9-]+)` \| ([^|\n]+) \|", re.MULTILINE)


def _run(content):
    """Run main() against a machine.json holding `content` (None: no file). Return (code, out)."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "machine.json"
        if isinstance(content, bytes):
            path.write_bytes(content)
        elif content is not None:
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


def test_windows_encodings_are_read():
    good = '{"routine_host": true}'
    for label, content in (("UTF-8 with byte-order mark", b"\xef\xbb\xbf" + good.encode("utf-8")),
                           ("UTF-16", good.encode("utf-16"))):
        code, out = _run(content)
        assert code == 0, (label, code, out)
    code, out = _run(b"\xff\xfe\x00\xd8")  # a UTF-16 byte-order mark then an unpaired surrogate
    assert code == 1 and "not UTF-8 or UTF-16" in out, (code, out)
    return "byte-order-mark UTF-8 and UTF-16 files are read; undecodable bytes exit 1 with a reason"


def test_missing_key_is_named():
    code, out = _run("{}")
    assert code == 1 and "has no routine_host key" in out, (code, out)
    return "missing key: says so, not 'null'"


def test_every_routine_is_classified():
    routines = {p.parent.name for p in ROUTINES.glob("*/SKILL.md")}
    unlisted = sorted(routines - set(HOST_ROUTINES) - set(EVERY_MACHINE))
    assert not unlisted, (f"routines in neither list: {unlisted}. Add each to HOST_ROUTINES if it "
                          "changes state other machines share (and give it the check), else to EVERY_MACHINE")
    gone = sorted((set(HOST_ROUTINES) | set(EVERY_MACHINE)) - routines)
    assert not gone, f"listed routines with no SKILL.md: {gone}"
    return f"all {len(routines)} routines are classified host or every machine"


def test_routines_call_the_check():
    missing, late = [], []
    for r in HOST_ROUTINES:
        text = (ROUTINES / r / "SKILL.md").read_text(encoding="utf-8")
        at = text.find(COMMAND)
        if at < 0:
            missing.append(r)
            continue
        first_step = FIRST_STEP.search(text)
        if first_step and first_step.start() < at:
            late.append(r)
    assert not missing, f"host-only routines without `{COMMAND}`: {missing}"
    assert not late, f"host-only routines that run a step before the check: {late}"
    extra = [r for r in EVERY_MACHINE
             if "routine-host-check.py" in (ROUTINES / r / "SKILL.md").read_text(encoding="utf-8")]
    assert not extra, f"every-machine routines that would stop off the host: {extra}"
    sync = (SCRIPTS.parent / "skills" / "sync-routine-worktree" / "SKILL.md").read_text(encoding="utf-8")
    assert "routine-host-check.py" not in sync, "sync-routine-worktree must not gate on the host"
    return f"{len(HOST_ROUTINES)} host-only routines call it before any step; {len(EVERY_MACHINE)} others and sync-routine-worktree don't"


def test_readme_runs_on_matches():
    readme = (SCRIPTS.parents[1] / "README.md").read_text(encoding="utf-8")
    cells = dict(README_ROW.findall(readme))
    host = {name for name, runs_on in cells.items() if runs_on.strip() == "host"}
    every = {name for name, runs_on in cells.items() if runs_on.strip().startswith("every machine")}
    assert host == set(HOST_ROUTINES), f"README host rows {sorted(host)} != {sorted(HOST_ROUTINES)}"
    assert every == set(EVERY_MACHINE), f"README every-machine rows {sorted(every)} != {sorted(EVERY_MACHINE)}"
    return "the README Runs on column matches both lists"


def main() -> int:
    tests = [test_true_is_host, test_false_is_not_host, test_absent_is_not_host,
             test_malformed_is_not_host, test_lookalikes_are_not_host, test_windows_encodings_are_read,
             test_missing_key_is_named, test_every_routine_is_classified, test_routines_call_the_check,
             test_readme_runs_on_matches]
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
