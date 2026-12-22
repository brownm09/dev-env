#!/usr/bin/env python3
"""Tests for post-merge-bookkeeping.py (dev-env#1727).

Required when changing claude/scripts/post-merge-bookkeeping.py, or the bookkeeping advisory in
claude/scripts/reconcile-open-prs.py.
Run: py -3 claude/scripts/tests/test_post_merge_bookkeeping.py

A PR merged without a `gh pr merge` in a session (a merge queue, another session, a chained
merge) gets none of the post-merge hooks. These tests run the script's pure core against a
throwaway journal tree with the GitHub lookup and the board move faked, and check all four
steps happen once: the `[usage-snapshot] Skipped:` line, `prs_closed`, the shard deletion and
board Done; and that a second run changes nothing.
"""
import importlib.util
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "claude" / "scripts" / "post-merge-bookkeeping.py"
sys.path.insert(0, str(SCRIPT.parent))

_spec = importlib.util.spec_from_file_location("post_merge_bookkeeping", SCRIPT)
assert _spec and _spec.loader, f"cannot load module spec from {SCRIPT}"
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)  # safe: main() is guarded by __main__

import _journal_schema  # noqa: E402

_ROP = SCRIPT.parent / "reconcile-open-prs.py"
_rspec = importlib.util.spec_from_file_location("reconcile_open_prs_for_pmb", _ROP)
rop = importlib.util.module_from_spec(_rspec)
_rspec.loader.exec_module(rop)

PROJECT = "lifting-logbook"
URL_12 = "https://github.com/merickvaughn/lifting-logbook/pull/12"
URL_13 = "https://github.com/merickvaughn/lifting-logbook/pull/13"
NOW = datetime(2026, 12, 22, 16, 30, 5)
MERGED_AT = "2026-12-20T15:00:00Z"


def _journal(tmp: Path, shards=((12, URL_12),)) -> Path:
    shard_dir = tmp / "sessions" / PROJECT / "open-prs"
    shard_dir.mkdir(parents=True)
    for pr, url in shards:
        (shard_dir / f"{pr}.json").write_text(
            json.dumps({"pr": pr, "url": url, "topic": "t", "opened": "2026-12-19"}),
            encoding="utf-8",
        )
    return tmp


def _info(state="MERGED", body="Closes #5", merged_at=MERGED_AT):
    return lambda repo, pr: {"state": state, "merged_at": merged_at if state == "MERGED" else None,
                             "body": body}


class Board:
    def __init__(self):
        self.calls = []

    def __call__(self, repo, issue):
        self.calls.append((repo, issue))
        return f"Issue #{issue} moved to Done."


def _snapshot(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _manifests(root: Path) -> list[Path]:
    return sorted((root / "sessions" / PROJECT).glob("*.manifest.jsonl"))


def test_merge_outside_a_session_gets_all_four_steps():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d))
        board = Board()
        cands = mod.present_candidates(root)
        report = mod.book_merged(root, cands, _info(), board, NOW)

        manifests = _manifests(root)
        assert len(manifests) == 1, f"expected one new manifest, got {manifests}"
        entry = json.loads(manifests[0].read_text(encoding="utf-8"))
        assert entry["prs_closed"] == [12], entry
        missing = [f for f in _journal_schema.REQUIRED_FIELDS if f not in entry]
        assert not missing, f"manifest misses required fields {missing}"

        stub = root / entry["stub"]
        assert stub.is_file(), f"stub {entry['stub']} not written"
        text = stub.read_text(encoding="utf-8")
        assert "[usage-snapshot] Skipped:" in text and "#12" in text, text

        assert not (root / "sessions" / PROJECT / "open-prs" / "12.json").exists(), "shard kept"
        assert board.calls == [("merickvaughn/lifting-logbook", 5)], board.calls
        assert report["booked"] == [(PROJECT, 12)], report
        return f"wrote {manifests[0].name} and its stub, unlinked the shard, moved #5 to Done"


def test_second_run_changes_nothing():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d))
        cands = mod.present_candidates(root)  # the run-2 candidate is the same shard, now deleted
        mod.book_merged(root, cands, _info(), Board(), NOW)
        before = _snapshot(root)
        board = Board()
        report = mod.book_merged(root, cands, _info(), board, NOW.replace(minute=45))
        assert _snapshot(root) == before, "second run changed the journal tree"
        assert board.calls == [], f"second run moved board items: {board.calls}"
        assert report["booked"] == [] and report["written"] == [], report
        return "same files and bytes, no board call"


def test_deleted_shard_is_booked_from_its_committed_identity():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d), shards=())
        status = [f" D sessions/{PROJECT}/open-prs/12.json", f"?? sessions/{PROJECT}/open-prs/99.json"]
        cands = mod.deleted_candidates(status, lambda p: (URL_12, 12))
        assert [(c["project"], c["pr"]) for c in cands] == [(PROJECT, 12)], cands
        board = Board()
        report = mod.book_merged(root, cands, _info(), board, NOW)
        assert report["booked"] == [(PROJECT, 12)] and board.calls, report
        return "a ` D` shard is a candidate; an untracked one is not"


def test_deleted_shard_with_mismatched_identity_is_skipped():
    cands = mod.deleted_candidates([f" D sessions/{PROJECT}/open-prs/12.json"], lambda p: (URL_13, 13))
    assert cands == [], cands
    return "filename 12 vs embedded 13: not trusted"


def test_merge_already_booked_by_its_session_is_skipped():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d))
        (root / "sessions" / PROJECT / "2026-12-21_090000.manifest.jsonl").write_text(
            json.dumps({"stub": "x", "topic": "t", "tokens": {}, "prs_opened": [], "prs_closed": [12]}),
            encoding="utf-8",
        )
        board = Board()
        report = mod.book_merged(root, mod.present_candidates(root), _info(), board, NOW)
        assert report["booked"] == [] and report["written"] == [] and board.calls == [], report
        return "a manifest dated on or after the merge already lists #12"


def test_earlier_review_listing_does_not_count_as_booked():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d))
        # prs_closed also means "reviewed": a listing from before the merge is not bookkeeping.
        (root / "sessions" / PROJECT / "2026-12-18_090000.manifest.jsonl").write_text(
            json.dumps({"stub": "x", "topic": "t", "tokens": {}, "prs_opened": [], "prs_closed": [12]}),
            encoding="utf-8",
        )
        report = mod.book_merged(root, mod.present_candidates(root), _info(), Board(), NOW)
        assert report["booked"] == [(PROJECT, 12)], report
        return "a listing dated before the merge is ignored"


def test_open_and_closed_prs_are_not_booked():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d), shards=((12, URL_12), (13, URL_13)))
        states = {12: "OPEN", 13: "CLOSED"}
        board = Board()
        report = mod.book_merged(
            root, mod.present_candidates(root),
            lambda repo, pr: {"state": states[pr], "merged_at": None, "body": "Closes #5"}, board, NOW,
        )
        assert report["booked"] == [] and report["written"] == [] and board.calls == [], report
        assert (root / "sessions" / PROJECT / "open-prs" / "12.json").exists(), "open PR's shard removed"
        return "OPEN kept, CLOSED-unmerged gets no bookkeeping"


def test_failed_lookup_is_reported_and_left_for_a_rerun():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d))
        report = mod.book_merged(root, mod.present_candidates(root), lambda r, p: None, Board(), NOW)
        assert report["unresolved"] == [(PROJECT, 12)] and report["written"] == [], report
        assert (root / "sessions" / PROJECT / "open-prs" / "12.json").exists()
        return "unresolved, shard kept"


def test_two_prs_share_one_stub_and_manifest():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d), shards=((12, URL_12), (13, URL_13)))
        board = Board()
        mod.book_merged(root, mod.present_candidates(root), _info(body="Fixes #5, closes #6"), board, NOW)
        manifests = _manifests(root)
        assert len(manifests) == 1, manifests
        assert json.loads(manifests[0].read_text(encoding="utf-8"))["prs_closed"] == [12, 13]
        assert sorted(i for _, i in board.calls) == [5, 5, 6, 6], board.calls
        return "one shard pair per project per run"


def test_commit_command_names_exact_paths():
    cmd = mod.commit_command(Path("C:/j"), ["sessions/lifting-logbook/2026-12-22_163005.stub.md",
                                            "sessions/lifting-logbook/open-prs/12.json"])
    assert "add -- 'sessions/lifting-logbook/2026-12-22_163005.stub.md'" in cmd, cmd
    commit_part = cmd.split(" && ", 1)[1]
    assert "commit -m" in commit_part and commit_part.endswith(
        "-- 'sessions/lifting-logbook/2026-12-22_163005.stub.md' 'sessions/lifting-logbook/open-prs/12.json'"
    ), cmd
    assert mod.commit_command(Path("C:/j"), ["sessions/x;rm/open-prs/1.json"]) is None
    return "explicit pathspec; an unsafe path yields no command"


def test_reconcile_open_prs_points_at_the_script_after_a_merge():
    msg = rop.bookkeeping_advisory([({"pr": 12}, "MERGED")], [])
    assert msg and "post-merge-bookkeeping.py" in msg, msg
    assert rop.bookkeeping_advisory([], ["sessions/x/open-prs/3.json"])
    assert rop.bookkeeping_advisory([({"pr": 12}, "CLOSED")], []) is None
    assert rop.bookkeeping_advisory([], []) is None
    return "advisory only when a merge was seen"


def main() -> int:
    tests = [
        ("merge outside a session gets all four steps", test_merge_outside_a_session_gets_all_four_steps),
        ("second run changes nothing", test_second_run_changes_nothing),
        ("deleted shard booked from committed identity", test_deleted_shard_is_booked_from_its_committed_identity),
        ("deleted shard with mismatched identity skipped", test_deleted_shard_with_mismatched_identity_is_skipped),
        ("merge already booked by its session skipped", test_merge_already_booked_by_its_session_is_skipped),
        ("earlier review listing is not bookkeeping", test_earlier_review_listing_does_not_count_as_booked),
        ("OPEN and CLOSED PRs not booked", test_open_and_closed_prs_are_not_booked),
        ("failed lookup reported, left for a rerun", test_failed_lookup_is_reported_and_left_for_a_rerun),
        ("two PRs share one stub and manifest", test_two_prs_share_one_stub_and_manifest),
        ("commit command names exact paths", test_commit_command_names_exact_paths),
        ("reconcile-open-prs points at the script", test_reconcile_open_prs_points_at_the_script_after_a_merge),
    ]
    failed = 0
    for name, fn in tests:
        try:
            detail = fn()
            print(f"PASS: {name}")
            print(f"      {detail}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL: {name}")
            for line in str(e).splitlines():
                print(f"      {line}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"ERROR: {name}: {type(e).__name__}: {e}")
    print()
    print(f"Tests: {len(tests) - failed} passed, 0 skipped, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
