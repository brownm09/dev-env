#!/usr/bin/env python3
"""Tests for prune-closed-tile-shards.py (dev-env#973, ADR-118 Amendment 8).

Required when changing `claude/scripts/prune-closed-tile-shards.py` or the
`claude/routines/prune-closed-tile-shards/SKILL.md` routine that runs it.
Run: py -3 claude/scripts/tests/test_prune_closed_tile_shards.py

Pins the deletion rule, which is destructive and so must stay narrow: only a shard whose own
issue lookup answers exactly CLOSED is deleted; an OPEN issue, a failed lookup, an invalid url
and a filename/embedded-issue mismatch all keep the shard; a bad url is never looked up; and
nothing is deleted without --apply. The `gh` boundary is replaced with a fake, per this repo's
fixture-only convention.
"""
from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
_spec = importlib.util.spec_from_file_location("prune_closed", SCRIPTS / "prune-closed-tile-shards.py")
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def _shard(root: Path, project: str, number: int, url: str | None, **extra) -> Path:
    tiles = root / "sessions" / project / "tiles"
    tiles.mkdir(parents=True, exist_ok=True)
    entry = {"issue": number, "url": url, "title": "t", "tldr": "t", "prompt": "p",
             "cwd": "C:/x", "spawned": "2026-08-01", **extra}
    path = tiles / f"{number}.json"
    path.write_text(json.dumps(entry), encoding="utf-8")
    return path


def _fixture(root: Path) -> dict:
    return {
        "closed": _shard(root, "dev-env", 10, "https://github.com/o/r/issues/10"),
        "open": _shard(root, "dev-env", 11, "https://github.com/o/r/issues/11"),
        "failed": _shard(root, "lifting-logbook", 12, "https://github.com/o/r/issues/12"),
        "badurl": _shard(root, "lifting-logbook", 13, "https://evil.com/o/r/issues/13"),
        "nourl": _shard(root, "career-playbook", 14, None),
        "mismatch": _shard(root, "career-playbook", 15, "https://github.com/o/r/issues/15", issue=99),
        "urlnum": _shard(root, "career-playbook", 16, "https://github.com/o/r/issues/17"),
        "noissue": _shard(root, "career-playbook", 18, "https://github.com/o/r/issues/18", issue=None),
        "corrupt": _corrupt(root, "dev-env", 19),
    }


def _corrupt(root: Path, project: str, number: int) -> Path:
    path = root / "sessions" / project / "tiles" / f"{number}.json"
    path.write_text("not json", encoding="utf-8")
    return path


STATES = {10: "CLOSED", 11: "OPEN", 12: None, 15: "CLOSED"}


def test_classify_deletes_only_confirmed_closed() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        paths = _fixture(root)
        asked = []

        def state_fn(n, repo):
            asked.append((n, repo))
            return STATES[n]
        closed, still_open, unverified, aborted = mod.classify(root, state_fn)
        assert not aborted
        assert closed == [paths["closed"]], closed
        assert still_open == [paths["open"]], still_open
        reasons = {p.stem: r for p, r in unverified}
        assert reasons == {
            "12": "lookup failed",
            "13": "url failed validation",
            "14": "url failed validation",
            "15": "embedded issue 99 != filename 15",
            "16": "url issue 17 != filename 16",
            "18": "embedded issue None != filename 18",
            "19": "unreadable or not a numeric shard",
        }, reasons
        assert sorted(n for n, _ in asked) == [10, 11, 12], \
            f"an invalid url or a mismatched shard is never looked up: {asked}"
        assert all(repo == "o/r" for _, repo in asked)
    return "only a confirmed CLOSED is pruned; open, failed, bad-url and mismatched shards are kept"


def test_lowercase_state_is_not_closed() -> str:
    # The shared is_closed contract is case-sensitive on purpose (REST answers "closed";
    # the transport upper-cases it). A raw lowercase answer must not delete anything.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _shard(root, "dev-env", 10, "https://github.com/o/r/issues/10")
        closed, _, _, _ = mod.classify(root, lambda n, r: "closed")
        assert closed == []
    return "a non-normalized 'closed' never deletes a shard"


def _run_main(root: Path, argv: list[str], states=None) -> tuple[int, str]:
    states = STATES if states is None else states
    real = mod.check_issue_state
    mod.check_issue_state = lambda n, repo, timeout=None: states.get(n)
    try:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = mod.main(["--journal", str(root), *argv])
    finally:
        mod.check_issue_state = real
    return code, buf.getvalue()


def test_all_lookups_failing_aborts_and_deletes_nothing() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        closed = [_shard(root, "dev-env", n, f"https://github.com/o/r/issues/{n}")
                  for n in range(1, mod.ABORT_AFTER_FAILURES + 6)]
        code, out = _run_main(root, ["--apply"], states={})
        assert code == 3, out
        assert all(p.exists() for p in closed)
        assert "aborted=yes" in out and "applied=no" in out, out
    return "when the first lookups all fail, the sweep stops, deletes nothing and exits 3"


def test_apply_without_journal_is_refused() -> str:
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            mod.main(["--apply"])
    except SystemExit as e:
        assert e.code == 2
        return "--apply without --journal exits 2 before touching the canonical checkout"
    raise AssertionError("--apply without --journal was accepted")


def test_routine_merge_names_no_shell_variable() -> str:
    # pre-merge-findings-gate.py refuses a `gh pr merge` whose target holds `$` (dev-env#1465),
    # which would block the routine's whole merge step every week.
    routine = SCRIPTS.parent / "routines" / "prune-closed-tile-shards" / "SKILL.md"
    lines = [ln for ln in routine.read_text(encoding="utf-8").splitlines() if "gh pr merge" in ln]
    assert lines, "the routine has no merge line"
    assert all("$" not in ln for ln in lines), lines
    return "the routine's merge line names the PR literally"


def test_dry_run_deletes_nothing_and_apply_deletes_closed() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        paths = _fixture(root)
        code, out = _run_main(root, [])
        assert code == 0
        assert all(p.exists() for p in paths.values()), "a dry run deletes nothing"
        assert "PRUNE sessions/dev-env/tiles/10.json" in out, out
        assert "SUMMARY pruned=1 open=1 unverified=7 total=9 applied=no aborted=no" in out, out
        assert "REASONS " in out and "lookup failed=1" in out, out
        code, out = _run_main(root, ["--apply"])
        assert code == 0
        assert not paths["closed"].exists(), "--apply deletes the closed shard"
        assert all(p.exists() for k, p in paths.items() if k != "closed"), "and nothing else"
        assert "applied=yes" in out
        assert "UNVERIFIED sessions/lifting-logbook/tiles/12.json (lookup failed)" in out, out
    return "a dry run deletes nothing; --apply deletes exactly the closed shard and reports the rest"


def test_missing_sessions_dir_exits_2() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        code, _ = _run_main(Path(tmp), [])
        assert code == 2
    return "a journal path with no sessions/ exits 2 instead of reporting an empty sweep"


def main() -> int:
    tests = [
        ("classify deletes only confirmed CLOSED", test_classify_deletes_only_confirmed_closed),
        ("lowercase state is not CLOSED", test_lowercase_state_is_not_closed),
        ("dry run vs --apply", test_dry_run_deletes_nothing_and_apply_deletes_closed),
        ("missing sessions/ exits 2", test_missing_sessions_dir_exits_2),
        ("all lookups failing aborts", test_all_lookups_failing_aborts_and_deletes_nothing),
        ("--apply needs --journal", test_apply_without_journal_is_refused),
        ("routine merge line is literal", test_routine_merge_names_no_shell_variable),
    ]
    passed = failed = 0
    for name, fn in tests:
        try:
            print(f"PASS: {name} -- {fn()}")
            passed += 1
        except AssertionError as e:
            print(f"FAIL: {name} -- {e}")
            failed += 1
    print(f"Tests: {passed} passed, 0 skipped, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
