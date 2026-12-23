#!/usr/bin/env python3
"""Tests for post-merge-bookkeeping.py (dev-env#1727).

Required when changing claude/scripts/post-merge-bookkeeping.py, or the bookkeeping advisory in
claude/scripts/reconcile-open-prs.py, or any reconcile-open-prs.py helper the script imports.
Run: py -3 claude/scripts/tests/test_post_merge_bookkeeping.py

A PR merged without a `gh pr merge` in a session (a merge queue, another session, a chained
merge) gets none of the post-merge hooks. These tests run the script's pure core against a
throwaway journal tree with the GitHub lookup and the board move faked, and check all four
steps happen once: the `[usage-snapshot] Skipped:` line, `prs_closed`, the shard deletion and
board Done; and that a second run changes nothing.
"""
import importlib.util
import json
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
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
# Days whose manifests are still readable (not yet composed); MERGED_AT is on 2026-12-20 in
# any timezone from UTC-14 to UTC+8.
OPEN = {"2026-12-20", "2026-12-21", "2026-12-22"}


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
        return True, f"Issue #{issue} moved to Done."


def _stem_time(manifest: Path):
    """A manifest's write time, read from its `YYYY-MM-DD_HHMMSS` stem, so tests don't depend
    on file mtimes. The real script reads mtimes and commit times."""
    stem = manifest.name.split(".")[0]
    return datetime.strptime(stem, "%Y-%m-%d_%H%M%S").replace(tzinfo=timezone.utc)


def _listings(root: Path):
    return lambda: mod.working_tree_listings(root / "sessions", _stem_time)


def _write_manifest(root: Path, stem: str, prs_closed):
    (root / "sessions" / PROJECT / f"{stem}.manifest.jsonl").write_text(
        json.dumps({"stub": "x", "topic": "t", "tokens": {}, "prs_opened": [], "prs_closed": prs_closed}),
        encoding="utf-8",
    )


def _snapshot(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _manifests(root: Path) -> list[Path]:
    return sorted((root / "sessions" / PROJECT).glob("*.manifest.jsonl"))


def test_merge_outside_a_session_gets_all_four_steps():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d))
        board = Board()
        cands = mod.present_candidates(root)
        report = mod.book_merged(root, cands, _info(), board, _listings(root), OPEN, NOW)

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
        mod.book_merged(root, cands, _info(), Board(), _listings(root), OPEN, NOW)
        before = _snapshot(root)
        board = Board()
        report = mod.book_merged(root, cands, _info(), board, _listings(root), OPEN, NOW.replace(minute=45))
        assert _snapshot(root) == before, "second run changed the journal tree"
        assert board.calls == [], f"second run moved board items: {board.calls}"
        assert report["booked"] == [] and report["written"] == [], report
        assert report["already"] == [(PROJECT, 12)], report
        return "same files and bytes, no board call"


def test_deleted_shard_is_booked_from_its_committed_identity():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d), shards=())
        status = [f" D sessions/{PROJECT}/open-prs/12.json", f"?? sessions/{PROJECT}/open-prs/99.json"]
        cands = mod.deleted_candidates(status, lambda p: (URL_12, 12))
        assert [(c["project"], c["pr"]) for c in cands] == [(PROJECT, 12)], cands
        board = Board()
        report = mod.book_merged(root, cands, _info(), board, _listings(root), OPEN, NOW)
        assert report["booked"] == [(PROJECT, 12)] and board.calls, report
        return "a ` D` shard is a candidate; an untracked one is not"


def test_deleted_shard_with_mismatched_identity_is_skipped():
    cands = mod.deleted_candidates([f" D sessions/{PROJECT}/open-prs/12.json"], lambda p: (URL_13, 13))
    assert cands == [], cands
    return "filename 12 vs embedded 13: not trusted"


def test_merge_already_booked_by_its_session_is_skipped():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d))
        _write_manifest(root, "2026-12-21_090000", [12])
        board = Board()
        report = mod.book_merged(root, mod.present_candidates(root), _info(), board, _listings(root), OPEN, NOW)
        assert report["booked"] == [] and report["written"] == [] and board.calls == [], report
        return "a manifest dated on or after the merge already lists #12"


def test_earlier_review_listing_does_not_count_as_booked():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d))
        # prs_closed also means "reviewed": a listing from before the merge is not bookkeeping.
        _write_manifest(root, "2026-12-18_090000", [12])
        report = mod.book_merged(root, mod.present_candidates(root), _info(), Board(), _listings(root), OPEN, NOW)
        assert report["booked"] == [(PROJECT, 12)], report
        return "a listing dated before the merge is ignored"


def test_same_day_review_before_the_merge_does_not_count():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d))
        _write_manifest(root, "2026-12-20_090000", [12])  # 09:00 that day; the merge was 15:00
        report = mod.book_merged(root, mod.present_candidates(root), _info(), Board(), _listings(root), OPEN, NOW)
        assert report["booked"] == [(PROJECT, 12)], report
        return "the comparison is by time, not by date"


def test_another_projects_listing_counts_only_if_it_names_the_pr():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d))
        coord = root / "sessions" / "career-playbook"
        coord.mkdir(parents=True)
        # A coordinator in another project lists #12 after the merge. Without naming the repo the
        # number could be career-playbook's own #12, so it doesn't count.
        (coord / "2026-12-21_090000.manifest.jsonl").write_text(
            json.dumps({"stub": "x", "topic": "t", "tokens": {}, "prs_opened": [], "prs_closed": [12]}),
            encoding="utf-8")
        report = mod.book_merged(root, mod.present_candidates(root), _info(), Board(), _listings(root),
                                 OPEN, NOW, dry_run=True)
        assert report["booked"] == [(PROJECT, 12)], report
        # Its stub names the PR: now it counts.
        (coord / "2026-12-21_090000.stub.md").write_text(f"Merged {URL_12}.\n", encoding="utf-8")
        report = mod.book_merged(root, mod.present_candidates(root), _info(), Board(), _listings(root),
                                 OPEN, NOW, dry_run=True)
        assert report["already"] == [(PROJECT, 12)] and report["booked"] == [], report
        assert mod.names_pr("merged lifting-logbook#12.", "merickvaughn/lifting-logbook", 12)
        assert not mod.names_pr("lifting-logbook#123", "merickvaughn/lifting-logbook", 12)
        assert not mod.names_pr("old-lifting-logbook#12", "merickvaughn/lifting-logbook", 12)
        return "a bare number elsewhere is ambiguous; a named PR is not"


def test_merge_on_a_composed_day_is_reported_not_booked():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d))
        before = _snapshot(root)
        board = Board()
        # 2026-12-20's draft branch is gone: a compose consumed its manifests, so a session's
        # booking of this merge would be invisible. Booking it again risks a false double.
        report = mod.book_merged(root, mod.present_candidates(root), _info(), board, _listings(root),
                                 {"2026-12-22"}, NOW)
        assert report["composed"] == [(PROJECT, 12)] and report["booked"] == [], report
        assert _snapshot(root) == before and board.calls == [], "a composed-day merge was booked"
        return "reported for a hand check; nothing written, no board move"


def test_book_flag_books_a_composed_day_merge():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d))
        board = Board()
        report = mod.book_merged(root, mod.present_candidates(root), _info(), board, _listings(root),
                                 {"2026-12-22"}, NOW, force={(PROJECT, 12)})
        assert report["booked"] == [(PROJECT, 12)] and report["composed"] == [], report
        assert board.calls and len(_manifests(root)) == 1, report
        return "--book lifting-logbook#12 overrides the composed-day hold after a hand check"


def test_settled_paths_cover_every_finished_shard():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d), shards=((12, URL_12), (13, URL_13), (14, URL_12.replace("12", "14"))))
        _write_manifest(root, "2026-12-21_090000", [14])
        info = {12: "OPEN", 13: "CLOSED", 14: "MERGED"}
        report = mod.book_merged(
            root, mod.present_candidates(root),
            lambda repo, pr: {"state": info[pr], "merged_at": MERGED_AT if info[pr] == "MERGED" else None,
                              "body": ""}, Board(), _listings(root), OPEN, NOW)
        settled = sorted(report["settled"])
        assert settled == [f"sessions/{PROJECT}/open-prs/13.json", f"sessions/{PROJECT}/open-prs/14.json"], settled
        return "closed and already-booked shards are settled, so the printed command carries their deletions; open is not"


def test_negated_closing_mention_is_not_moved():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d))
        board = Board()
        mod.book_merged(root, mod.present_candidates(root), _info(body="Closes #5. Does not close #7."),
                        board, _listings(root), OPEN, NOW)
        assert board.calls == [("merickvaughn/lifting-logbook", 5)], board.calls
        return "#7 is named only to say it stays open"


def test_failed_board_move_is_left_for_a_rerun():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d))
        before = _snapshot(root)
        report = mod.book_merged(root, mod.present_candidates(root), _info(),
                                 lambda repo, issue: (False, "move failed"), _listings(root), OPEN, NOW)
        assert report["retry"] == [(PROJECT, 12)] and report["booked"] == [], report
        assert _snapshot(root) == before, "a failed move still wrote or unlinked something"
        return "nothing written, shard kept, so a rerun retries the move"


def test_parse_deletion_log_keeps_the_newest_deleting_commit():
    lines = ["commit:bbb", "", "sessions/x/open-prs/3.json", "sessions/x/2026-12-22_1.stub.md",
             "commit:aaa", "sessions/x/open-prs/3.json", "sessions/y/open-prs/4.json"]
    assert mod.parse_deletion_log(lines) == {"sessions/x/open-prs/3.json": "bbb",
                                              "sessions/y/open-prs/4.json": "aaa"}
    return "log is newest first; non-shard paths dropped"


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t",
                             "-c", "commit.gpgsign=false", *args],
                            capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, f"git {' '.join(args)}: {result.stderr}"
    return result.stdout.strip()


def _commit(root: Path, message: str) -> str:
    _git(root, "add", "-A", "--", "sessions")
    _git(root, "commit", "--no-verify", "-q", "-m", message)
    return _git(root, "rev-parse", "HEAD")


def test_deletion_on_a_draft_branch_the_canonical_is_not_on_is_found():
    """dev-env#1734: a shard deletion committed only on an uncomposed origin/draft/<day> branch is
    a candidate though the canonical is on main; one already on origin/main (composed) is not.
    Compose squash-merges a draft and deletes its branch, so that is what this repo models."""
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d), shards=((12, URL_12), (13, URL_13)))
        _git(root, "init", "-q", "-b", "main")
        _commit(root, "open both shards")
        # draft/2026-12-21 deleted #13's shard; compose squash-merged it into main and deleted
        # the draft branch, so the only deletion of #13 left is main's squash commit.
        _git(root, "checkout", "-q", "-b", "draft/2026-12-21")
        (root / "sessions" / PROJECT / "open-prs" / "13.json").unlink()
        _commit(root, "close #13")
        _git(root, "checkout", "-q", "main")
        _git(root, "merge", "-q", "--squash", "draft/2026-12-21")
        composed = _commit(root, "compose 2026-12-21 (squash)")
        _git(root, "branch", "-q", "-D", "draft/2026-12-21")
        _git(root, "update-ref", "refs/remotes/origin/main", composed)
        # draft/2026-12-22, cut from main, deleted #12's shard and is not composed yet.
        _git(root, "checkout", "-q", "-b", "draft/2026-12-22", composed)
        (root / "sessions" / PROJECT / "open-prs" / "12.json").unlink()
        _git(root, "update-ref", "refs/remotes/origin/draft/2026-12-22", _commit(root, "close #12"))
        # The canonical sits on main, where neither deletion is on HEAD's own history.
        _git(root, "checkout", "-q", "-B", "main", composed)
        found = mod.committed_deletion_candidates(root)
    assert [(c["pr"], c["url"]) for c in found] == [(12, URL_12)], found
    assert found[0]["path"] == f"sessions/{PROJECT}/open-prs/12.json", found
    return "draft-branch deletion found from main; composed deletion not a candidate"


def test_parse_grep_listings_reads_other_branches():
    lines = ['origin/main:sessions/x/2026-12-21_1.manifest.jsonl:1:{"prs_closed": [12, 13]}',
             'origin/draft/2026-12-22:sessions/x/a.manifest.jsonl:1:{"prs_closed": []}',
             "garbage"]
    assert mod.parse_grep_listings(lines) == [("origin/main", "sessions/x/2026-12-21_1.manifest.jsonl", [12, 13],
                                               '{"prs_closed": [12, 13]}')]
    return "ref, path and the PRs a listing names"


def test_open_and_closed_prs_are_not_booked():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d), shards=((12, URL_12), (13, URL_13)))
        states = {12: "OPEN", 13: "CLOSED"}
        board = Board()
        report = mod.book_merged(
            root, mod.present_candidates(root),
            lambda repo, pr: {"state": states[pr], "merged_at": None, "body": "Closes #5"}, board, _listings(root), OPEN, NOW,
        )
        assert report["booked"] == [] and report["written"] == [] and board.calls == [], report
        assert (root / "sessions" / PROJECT / "open-prs" / "12.json").exists(), "open PR's shard removed"
        return "OPEN kept, CLOSED-unmerged gets no bookkeeping"


def test_failed_lookup_is_reported_and_left_for_a_rerun():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d))
        report = mod.book_merged(root, mod.present_candidates(root), lambda r, p: None, Board(), _listings(root), OPEN, NOW)
        assert report["unresolved"] == [(PROJECT, 12)] and report["written"] == [], report
        assert (root / "sessions" / PROJECT / "open-prs" / "12.json").exists()
        return "unresolved, shard kept"


def test_two_prs_share_one_stub_and_manifest():
    with tempfile.TemporaryDirectory() as d:
        root = _journal(Path(d), shards=((12, URL_12), (13, URL_13)))
        board = Board()
        mod.book_merged(root, mod.present_candidates(root), _info(body="Fixes #5, closes #6"), board, _listings(root), OPEN, NOW)
        manifests = _manifests(root)
        assert len(manifests) == 1, manifests
        assert json.loads(manifests[0].read_text(encoding="utf-8"))["prs_closed"] == [12, 13]
        assert sorted(i for _, i in board.calls) == [5, 5, 6, 6], board.calls
        return "one shard pair per project per run"


def test_commit_command_names_exact_paths():
    cmd = mod.commit_command(Path("C:/j"), ["sessions/lifting-logbook/2026-12-22_163005.stub.md",
                                            "sessions/lifting-logbook/open-prs/12.json"], "draft/2026-12-22")
    add_part, commit_part, push_part = cmd.split(" && ")
    assert add_part.endswith("add -- 'sessions/lifting-logbook/2026-12-22_163005.stub.md' "
                             "'sessions/lifting-logbook/open-prs/12.json'"), cmd
    assert "commit -m" in commit_part and commit_part.endswith(
        "-- 'sessions/lifting-logbook/2026-12-22_163005.stub.md' 'sessions/lifting-logbook/open-prs/12.json'"
    ), cmd
    assert push_part == "git -C 'C:/j' push -u origin draft/2026-12-22", cmd
    assert mod.commit_command(Path("C:/j"), ["sessions/x;rm/open-prs/1.json"], "draft/2026-12-22") is None
    return "explicit pathspec, then push to today's branch; an unsafe path yields no command"


def test_branch_advice_sends_a_wrong_branch_to_today_first():
    ok = mod.branch_advice("draft/2026-12-22", "draft/2026-12-22")
    assert "today's branch 'draft/2026-12-22'" in ok and "first" not in ok, ok
    wrong = mod.branch_advice("draft/2026-12-21", "draft/2026-12-22")
    assert "not today's 'draft/2026-12-22'" in wrong and "first" in wrong, wrong
    assert "DETACHED" in mod.branch_advice(None, "draft/2026-12-22")
    return "on today's branch: run it; elsewhere: switch first"


def test_reconcile_open_prs_points_at_the_script_after_a_merge():
    msg = rop.bookkeeping_advisory([({"pr": 12}, "MERGED")], [])
    assert msg and "post-merge-bookkeeping.py" in msg, msg
    assert rop.bookkeeping_advisory([], ["MERGED"])
    assert rop.bookkeeping_advisory([], ["CLOSED", None]) is None
    assert rop.bookkeeping_advisory([({"pr": 12}, "CLOSED")], []) is None
    seen = {}
    wrapped = rop.recording_state_fn(lambda pr, repo: "MERGED" if pr == 3 else "CLOSED", seen)
    assert wrapped(3, "o/r") == "MERGED" and wrapped(4, "o/r") == "CLOSED"
    assert seen == {3: "MERGED", 4: "CLOSED"}, seen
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
        ("same-day review before the merge does not count", test_same_day_review_before_the_merge_does_not_count),
        ("another project's listing needs the PR named", test_another_projects_listing_counts_only_if_it_names_the_pr),
        ("composed-day merge reported, not booked", test_merge_on_a_composed_day_is_reported_not_booked),
        ("--book books a composed-day merge", test_book_flag_books_a_composed_day_merge),
        ("settled paths cover every finished shard", test_settled_paths_cover_every_finished_shard),
        ("negated closing mention not moved", test_negated_closing_mention_is_not_moved),
        ("failed board move left for a rerun", test_failed_board_move_is_left_for_a_rerun),
        ("deletion log keeps newest deleting commit", test_parse_deletion_log_keeps_the_newest_deleting_commit),
        ("deletion on another draft branch found from main", test_deletion_on_a_draft_branch_the_canonical_is_not_on_is_found),
        ("grep listings from other branches parsed", test_parse_grep_listings_reads_other_branches),
        ("OPEN and CLOSED PRs not booked", test_open_and_closed_prs_are_not_booked),
        ("failed lookup reported, left for a rerun", test_failed_lookup_is_reported_and_left_for_a_rerun),
        ("two PRs share one stub and manifest", test_two_prs_share_one_stub_and_manifest),
        ("commit command names exact paths", test_commit_command_names_exact_paths),
        ("wrong branch is sent to today's first", test_branch_advice_sends_a_wrong_branch_to_today_first),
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
