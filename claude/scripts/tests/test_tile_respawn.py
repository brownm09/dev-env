#!/usr/bin/env python3
"""Tests for tile-respawn.py, re-proposing a tile shard on either machine (dev-env#1112).

Required when changing claude/scripts/tile-respawn.py, or the label parsing or
TILE_STARTED_LABEL in _gh_issue_state.py (then also run test_gh_issue_state.py).
Run: py -3 claude/scripts/tests/test_tile_respawn.py

Offline: the gh and git boundary is injected. Covers cwd resolution (exists, worktree,
relocated home, clone found by origin, the usual clone tried first, clone missing, empty cwd),
prompt relocation, the claim and release steps at the top of the card prompt, PR matching, the
verdicts and exit codes (including an unreadable or full PR list), and that the shard is never
written.
"""
import importlib.util
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS_DIR))
_spec = importlib.util.spec_from_file_location("tile_respawn", SCRIPTS_DIR / "tile-respawn.py")
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

REPO = "brownm09/dev-env"
OTHER_HOME = "C:/Users/jane"
# Every folder a test makes goes under this one, which main() removes (dev-env#1781).
_ROOT = tempfile.mkdtemp(prefix="tile_respawn_")


def _never(_path):
    return False


def _no_clones():
    return []


def _no_origin(_path):
    return None


def test_cwd_that_exists_is_kept() -> str:
    got = mod.resolve_cwd("C:/Users/brown/Git/dev-env", REPO, OTHER_HOME,
                          lambda p: p == "C:/Users/brown/Git/dev-env", _no_clones, _no_origin)
    assert got == {"path": "C:/Users/brown/Git/dev-env", "how": "as-is", "clone": None}, got
    return "an existing cwd is used as written"


def test_worktree_path_maps_to_repo_root() -> str:
    wt = "C:/Users/brown/Git/dev-env/.claude/worktrees/eager-fox-1a2b"
    seen = []
    got = mod.resolve_cwd(wt, REPO, mod.AUTHOR_HOME, lambda p: seen.append(p) or True, _no_clones, _no_origin)
    assert got["path"] == "C:/Users/brown/Git/dev-env", got
    assert "worktree" in got["how"] and seen == ["C:/Users/brown/Git/dev-env"], (got, seen)
    back = "C:\\Users\\brown\\Git\\dev-env\\.claude\\worktrees\\x\\"
    assert mod.worktree_root(back) == "C:\\Users\\brown\\Git\\dev-env"
    assert mod.worktree_root("C:/Users/brown/Git/dev-env") is None
    return "a worktree path, in either slash direction, becomes its repo root even if it exists"


def test_author_home_is_relocated() -> str:
    got = mod.resolve_cwd("C:/Users/brown/Git/dev-env", REPO, OTHER_HOME,
                          lambda p: p == "C:/Users/jane/Git/dev-env", _no_clones, _no_origin)
    assert got["path"] == "C:/Users/jane/Git/dev-env" and "moved" in got["how"], got
    return "the author's home is moved to this machine's when the original is absent"


def test_clone_found_by_origin() -> str:
    clones = ["C:/Users/jane/Git/devenv-old", "C:/Users/jane/Git/my-dev-env"]
    origins = {"C:/Users/jane/Git/devenv-old": "https://github.com/someone/else.git",
               "C:/Users/jane/Git/my-dev-env": "git@github.com:BrownM09/dev-env.git"}
    got = mod.resolve_cwd("C:/Users/brown/Git/dev-env", REPO, OTHER_HOME, _never,
                          lambda: clones, origins.get)
    assert got["path"] == "C:/Users/jane/Git/my-dev-env" and got["clone"] is None, got
    assert mod.repo_from_remote("https://github.com/brownm09/dev-env") == REPO
    assert mod.repo_from_remote("ssh://git@github.com/brownm09/dev-env.git/") == REPO
    assert mod.repo_from_remote("https://gitlab.com/brownm09/dev-env") is None
    return "a differently named clone is found by its origin (https or ssh, any case)"


def test_usual_clone_tried_before_scan() -> str:
    guess = "C:/Users/jane/Git/dev-env"
    def no_scan():
        raise AssertionError("the scan must not run when the usual clone matches")
    got = mod.resolve_cwd("D:/elsewhere/dev-env", REPO, OTHER_HOME, lambda p: p == guess, no_scan,
                          lambda p: "https://github.com/brownm09/dev-env.git" if p == guess else None)
    assert got["path"] == guess and "origin" in got["how"], got
    return "~/Git/<repo name> is checked by origin before scanning every clone"


def test_empty_or_relative_cwd_is_not_a_folder() -> str:
    for bad in ("", "dev-env", "./x"):
        got = mod.resolve_cwd(bad, REPO, OTHER_HOME, lambda p: True if p in ("", "dev-env", "./x") else False,
                              _no_clones, _no_origin)
        assert got["path"] is None and got["clone"], (bad, got)
    return "an empty or relative cwd is never taken as-is; the clone lookup decides"


def test_clone_missing_says_how_to_clone() -> str:
    got = mod.resolve_cwd("C:/Users/brown/Git/dev-env", REPO, OTHER_HOME, _never, _no_clones, _no_origin)
    assert got["path"] is None, got
    assert got["clone"] == "gh repo clone brownm09/dev-env C:/Users/jane/Git/dev-env", got
    return "no clone -> null path and the clone command"


def test_prompt_relocation() -> str:
    text = "See C:/Users/brown/Git/x and C:\\Users\\brown\\.claude\\scratch and c:/users/BROWN/y; not C:/Users/browning/z"
    got = mod.relocate_home(text, OTHER_HOME)
    assert got == ("See C:/Users/jane/Git/x and C:/Users/jane\\.claude\\scratch and C:/Users/jane/y; "
                   "not C:/Users/browning/z"), got
    assert mod.relocate_home(text, mod.AUTHOR_HOME) == text, "unchanged on the author's own home"
    assert mod.relocate_home(text, "c:/users/brown") == text, "home compared case-insensitively"
    return "the author's home is rewritten in both slash directions and any case, nowhere else"


def test_card_prompt_opens_with_repo_and_claim() -> str:
    cwd = {"path": "C:/Users/jane/Git/dev-env", "how": "x", "clone": None}
    got = mod.card_prompt("Do C:/Users/brown/Git/dev-env work.", REPO, 7, cwd, OTHER_HOME)
    first, second = got.splitlines()[:2]
    assert first == "Repo: brownm09/dev-env, clone at C:/Users/jane/Git/dev-env.", first
    assert "tile-started" in second and "gh api repos/brownm09/dev-env/issues/7 --jq" in second
    for cmd in mod.claim_commands(REPO, 7):
        assert cmd in second, cmd
    assert mod.release_command(REPO, 7) in second and "without opening a PR" in second, second
    assert got.endswith("Do C:/Users/jane/Git/dev-env work."), got
    dup = mod.card_prompt("Repo: brownm09/dev-env, clone at C:/Users/brown/Git/dev-env.\nDo it.",
                          REPO, 7, cwd, OTHER_HOME)
    assert dup.count("Repo:") == 1 and dup.endswith("\n\nDo it."), dup
    one_line = mod.card_prompt("Repo: brownm09/dev-env, clone at C:/Users/brown/Git/dev-env. Work in a "
                               "worktree off origin/main. Implement it.", REPO, 7, cwd, OTHER_HOME)
    assert one_line.count("Repo:") == 1, one_line
    assert one_line.endswith("\n\nWork in a worktree off origin/main. Implement it."), \
        "a one-line shard prompt keeps everything after its Repo: sentence"
    no_repo = mod.card_prompt("Do the work.", REPO, 7, cwd, OTHER_HOME)
    assert no_repo.endswith("\n\nDo the work."), no_repo
    missing = mod.card_prompt("p", REPO, 7, {"path": None, "how": "x", "clone": "gh repo clone a b"}, OTHER_HOME)
    assert missing.startswith("Repo: brownm09/dev-env, not cloned on this machine yet: gh repo clone a b")
    claim = mod.claim_commands(REPO, 7)
    assert "--force" in claim[0] and claim[1].startswith("gh api -X POST repos/brownm09/dev-env/issues/7/labels")
    return "the card prompt starts with the repo, then the check-then-claim step, then the relocated prompt"


def test_references_issue() -> str:
    r = mod.references_issue
    assert r({"title": "feat(x): thing (#1112)"}, REPO, 1112)
    assert r({"title": "x", "head": "feat/1112-tile-respawn"}, REPO, 1112)
    assert r({"title": "x", "body": "Closes #1112"}, REPO, 1112)
    assert r({"title": "x", "body": "Fixes https://github.com/brownm09/dev-env/issues/1112"}, REPO, 1112)
    assert not r({"title": "x", "body": "filed #1112 as a follow-up"}, REPO, 1112), "plain mention"
    assert not r({"title": "x", "body": "This does not close #1112"}, REPO, 1112), "negated close"
    assert not r({"title": "fix (#11120)", "head": "feat/11120-x"}, REPO, 1112), "longer number"
    assert not r({"title": "x", "body": "Closes other/repo#1112"}, REPO, 1112), "another repo"
    for head, n in (("draft/2026-12-22", 12), ("draft/2026-12-22", 22), ("draft/2026-12-22", 2026),
                    ("chore/bump-node-20", 20)):
        assert not r({"title": "x", "head": head}, REPO, n), (head, n)
    return "title #N, branch segment, and non-negated closing keywords count; mentions don't"


def test_verdicts() -> str:
    v = mod.verdict
    assert v("CLOSED", ["tile-started"], [{}]) == "closed"
    assert v("OPEN", ["tile-started"], [{}]) == "claimed"
    assert v("OPEN", [], [{}]) == "pr-open"
    assert v(None, None, []) == "unverified"
    assert v("OPEN", [], []) == "ready"
    assert v("OPEN", [], [], prs_complete=False) == "unverified"
    return "closed > claimed > pr-open > unverified > ready"


def _journal(entry, issue=1112, project="dev-env"):
    tmp = Path(tempfile.mkdtemp(prefix="tile_respawn_", dir=_ROOT))
    shard = tmp / "sessions" / project / "tiles" / f"{issue}.json"
    shard.parent.mkdir(parents=True)
    shard.write_text(json.dumps(entry), encoding="utf-8")
    return tmp, shard


def _entry(**over):
    entry = {"issue": 1112, "url": "https://github.com/brownm09/dev-env/issues/1112",
             "title": "Tile respawn", "tldr": "Short.", "prompt": "Work in C:/Users/brown/Git/dev-env.",
             "cwd": "C:/Users/brown/Git/dev-env", "spawned": "2026-12-22"}
    entry.update(over)
    return entry


def _run(journal, state="OPEN", labels=(), prs=(), fetch_prs=None):
    out, err = io.StringIO(), io.StringIO()
    code = mod.main(["dev-env", "1112", "--journal-repo", str(journal)],
                    fetch_issue=lambda repo, n: (state, list(labels) if state else None),
                    fetch_prs=fetch_prs or (lambda repo: list(prs)), origin_of=_no_origin,
                    exists=_never, clones=_no_clones, home=OTHER_HOME, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_main_ready_payload_and_shard_untouched() -> str:
    journal, shard = _journal(_entry())
    before = shard.read_bytes()
    code, out, err = _run(journal)
    assert code == 0 and not err, (code, err)
    report = json.loads(out)
    assert report["verdict"] == "ready" and report["issue"]["claimed"] is False
    ss = report["start_session"]
    assert set(ss) == {"initiation", "title", "prompt", "background", "model"}, ss
    assert ss["initiation"] == "own_initiative" and ss["title"] == "Tile respawn"
    assert len(ss["background"]) >= 80, ss["background"]
    assert "C:/Users/jane/Git/dev-env." in ss["prompt"] and "C:/Users/brown" not in ss["prompt"]
    assert report["cwd"]["resolved"] is None and report["cwd"]["clone"], report["cwd"]
    started = report["for_the_started_session"]
    assert started["claim"] == mod.claim_commands(REPO, 1112)
    assert started["release"] == mod.release_command(REPO, 1112) and report["open_prs_read"] == "all"
    assert shard.read_bytes() == before, "the helper must never write the shard"
    return "a ready shard prints the full payload, exit 0, and the shard bytes are unchanged"


def test_main_blocking_verdicts_exit_1() -> str:
    journal, _ = _journal(_entry())
    assert _run(journal, state="CLOSED")[0] == 1
    code, out, _ = _run(journal, labels=["tile-started"])
    assert code == 1 and json.loads(out)["verdict"] == "claimed"
    code, out, _ = _run(journal, prs=[{"number": 9, "title": "x (#1112)", "url": "u"}])
    assert code == 1 and json.loads(out)["open_prs"] == [{"number": 9, "url": "u"}]
    code, out, _ = _run(journal, state=None)
    assert code == 0 and json.loads(out)["verdict"] == "unverified"
    def no_prs(_repo):
        raise AssertionError("a closed or claimed issue must not read the PR list")
    assert _run(journal, state="CLOSED", fetch_prs=no_prs)[0] == 1
    code, out, _ = _run(journal, labels=["tile-started"], fetch_prs=no_prs)
    assert code == 1 and json.loads(out)["open_prs_read"] == "not needed"
    code, out, _ = _run(journal, fetch_prs=lambda repo: None)
    assert code == 0 and json.loads(out)["verdict"] == "unverified", "a failed PR read is not 'none'"
    assert json.loads(out)["open_prs_read"] == "failed"
    full = [{"number": i, "title": "x", "url": "u"} for i in range(mod.PR_PAGE)]
    code, out, _ = _run(journal, prs=full)
    assert json.loads(out)["verdict"] == "unverified" and json.loads(out)["open_prs_read"].startswith("first")
    return ("closed, claimed and pr-open exit 1; an unreadable state or PR list, or a full PR "
            "page, is unverified, exit 0")


def test_main_bad_shards_exit_2() -> str:
    empty = Path(tempfile.mkdtemp(prefix="tile_respawn_", dir=_ROOT))
    code, out, err = _run(empty)
    assert code == 2 and not out and "no tile shard" in err, (code, err)
    for bad, words in ((_entry(url="https://evil.example/a/b/issues/1112"), "fails validation"),
                       (_entry(issue=7), "says issue 7"),
                       ({k: v for k, v in _entry().items() if k != "cwd"}, "lacks cwd")):
        journal, _ = _journal(bad)
        code, out, err = _run(journal)
        assert code == 2 and not out and words in err, (bad, code, err)
    code = mod.main(["../x", "1112", "--journal-repo", str(empty)], err=io.StringIO(), out=io.StringIO())
    assert code == 2, "a project name with a path separator is refused"
    return "missing, invalid-url, mismatched-issue, incomplete shards and bad project names exit 2"


def main() -> int:
    tests = [
        ("existing cwd kept", test_cwd_that_exists_is_kept),
        ("worktree path -> repo root", test_worktree_path_maps_to_repo_root),
        ("author home relocated", test_author_home_is_relocated),
        ("clone found by origin", test_clone_found_by_origin),
        ("usual clone tried first", test_usual_clone_tried_before_scan),
        ("empty or relative cwd", test_empty_or_relative_cwd_is_not_a_folder),
        ("clone missing -> clone command", test_clone_missing_says_how_to_clone),
        ("prompt relocation", test_prompt_relocation),
        ("card prompt: repo, then claim", test_card_prompt_opens_with_repo_and_claim),
        ("open PR matching", test_references_issue),
        ("verdict order", test_verdicts),
        ("main: ready payload, shard untouched", test_main_ready_payload_and_shard_untouched),
        ("main: blocking verdicts exit 1", test_main_blocking_verdicts_exit_1),
        ("main: bad shards exit 2", test_main_bad_shards_exit_2),
    ]
    failed = 0
    try:
        for name, fn in tests:
            try:
                detail = fn()
                print(f"PASS: {name}\n      {detail}")
            except AssertionError as e:
                failed += 1
                print(f"FAIL: {name}\n      {e}")
            except Exception as e:  # noqa: BLE001
                failed += 1
                print(f"ERROR: {name}: {type(e).__name__}: {e}")
    finally:
        shutil.rmtree(_ROOT)
    print(f"\nTests: {len(tests) - failed} passed, 0 skipped, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
