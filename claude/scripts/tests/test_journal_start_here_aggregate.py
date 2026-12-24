#!/usr/bin/env python3
"""Tests for journal-start-here-aggregate.js, the /journal-compose Step 8a priority list (dev-env#1101).

Required when changing journal-start-here-aggregate.js, a bash block in claude/skills/journal-compose/SKILL.md, or pre-tool-use-shell-content-write-guard.py.
Run: py -3 claude/scripts/tests/test_journal_start_here_aggregate.py

Two halves:

- **The skill regression.** Every ```bash block in the journal-compose skill is run through the real
  shell-content write guard's matcher (`find_content_writes`). Before dev-env#1101 one matched:
  Step 8a's inline `node -e` that wrote a file. `test_guard_matcher_flags_the_old_patterns` keeps
  the check able to fail by feeding it that form. Step 11's heredoc PR body is checked textually.
- **The script.** Fixture journal trees in temp directories; the script runs under real `node`.
  Source 3 is exercised with `gh` deliberately absent from PATH, so no test touches the network:
  the query fails and the script must report it and carry on. Source 2's live PR-state check
  (dev-env#891) runs against a fake `gh` (a copy of node that answers `gh pr view` from a table),
  which can also answer `gh issue list` to test Source 3's reserved places (dev-env#1059).
"""
import atexit
import importlib.util
import json
import os
import re
import shutil
from _throwaway_repo import _rmtree  # clears read-only git files (dev-env#1749)
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPTS_DIR.parents[1]
SCRIPT = SCRIPTS_DIR / "journal-start-here-aggregate.js"
SKILL = REPO_ROOT / "claude" / "skills" / "journal-compose" / "SKILL.md"
GUARD = SCRIPTS_DIR / "pre-tool-use-shell-content-write-guard.py"
DATE = "2026-12-10"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

NODE = shutil.which("node")


def _load_guard():
    spec = importlib.util.spec_from_file_location("shell_content_write_guard", GUARD)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _guard_matches(guard, cmd):
    segments = guard.segments_or_whole(cmd)
    return guard.find_content_writes(cmd, "Bash", segments=segments)


def _bash_blocks(text):
    return re.findall(r"^```bash\r?\n(.*?)^```", text, flags=re.M | re.S)


# ---------------------------------------------------------------------------
# Skill regression
# ---------------------------------------------------------------------------

def test_no_skill_bash_block_is_blocked_by_the_guard():
    guard = _load_guard()
    blocks = _bash_blocks(SKILL.read_text(encoding="utf-8"))
    assert len(blocks) > 20, f"expected the skill's many bash blocks, extracted {len(blocks)}"
    blocked = [(b.strip().splitlines()[0], m["mechanism"]) for b in blocks for m in _guard_matches(guard, b)]
    assert not blocked, f"skill bash blocks the guard would block: {blocked}"


def test_guard_matcher_flags_the_old_patterns():
    guard = _load_guard()
    old_8a = (
        'node -e "\n  const fs = require(\'fs\');\n'
        "  fs.writeFileSync('$TMPFILE', JSON.stringify([], null, 2));\n\"\n"
    )
    assert _guard_matches(guard, old_8a), "old Step 8a form no longer matched: the regression test is blind"


def test_skill_invokes_the_committed_script_and_a_body_file():
    # Step 11's old `--body "$(cat <<'EOF'` is no longer matched by the guard itself (it now blocks
    # only stdin routed into --body-file), but it is still PR-body content crossing a quoting
    # boundary, which the global "Authoring File Content" rule sends through a Write-authored file.
    text = SKILL.read_text(encoding="utf-8")
    assert "scripts/journal-start-here-aggregate.js" in text
    assert "--body-file \"$HOME/.claude/scratch/journal-compose-pr-body-" in text
    heredoc_bodies = [b for b in _bash_blocks(text) if re.search(r"--body\s+\"\$\(cat\s*<<", b)]
    assert not heredoc_bodies, "a heredoc PR body is back in a skill bash block"


# ---------------------------------------------------------------------------
# Script
# ---------------------------------------------------------------------------

def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


_TEMP_DIRS = []


def _tempdir():
    """A temp directory removed at exit, so a run leaves nothing in %TEMP%."""
    path = Path(tempfile.mkdtemp())
    _TEMP_DIRS.append(path)
    return path


atexit.register(lambda: [_rmtree(p, ignore_errors=True) for p in _TEMP_DIRS])


FAKE_PR_SCRIPT = """\
const states = JSON.parse(process.env.FAKE_PR_STATES || '{}');
const url = process.argv[3];
if (process.argv[2] !== 'view' || !(url in states)) process.exit(1);
console.log(states[url]);
"""


FAKE_ISSUE_SCRIPT = """\
const bySlug = JSON.parse(process.env.FAKE_ISSUES || '{}');
const args = process.argv.slice(2);
const slug = args[args.indexOf('--repo') + 1];
if (args[0] !== 'list' || !(slug in bySlug)) process.exit(1);
console.log(JSON.stringify(bySlug[slug]));
"""


def _fake_gh(work, states, issues=None):
    """Put a `gh` on PATH that answers `gh pr view <url> --json state --jq .state` from ``states``.

    It is a copy of node: run as `gh pr view ...` it executes the file `pr` in its working
    directory, so the test runs the script with ``cwd=work``. When ``issues`` is given, `gh issue
    list --repo <slug> ...` (Source 3) answers from it, keyed by slug; otherwise, and for a slug it
    does not name, the call fails, as an absent gh does.
    """
    shutil.copy(NODE, work / ("gh.exe" if os.name == "nt" else "gh"))
    (work / "pr").write_text(FAKE_PR_SCRIPT, encoding="utf-8")
    env = {"FAKE_PR_STATES": json.dumps(states)}
    if issues is not None:
        (work / "issue").write_text(FAKE_ISSUE_SCRIPT, encoding="utf-8")
        env["FAKE_ISSUES"] = json.dumps(issues)
    return env


def _run(root, map_payload=None, date=DATE, map_text=None, pr_states=None, issues=None):
    """Run the script with gh off PATH, or with a fake gh when ``pr_states`` is given.

    Returns (proc, items or None)."""
    assert NODE, "node is not on PATH; this test needs it"
    work = _tempdir()
    mapfile = work / "map.json"
    if map_text is not None:
        mapfile.write_text(map_text, encoding="utf-8")
    elif map_payload is not None:
        mapfile.write_text(json.dumps(map_payload), encoding="utf-8")
    outfile = work / "out.json"
    env = dict(os.environ)
    env["PATH"] = str(work)  # no gh executable in it: `gh` cannot be found
    if pr_states is not None:
        env.update(_fake_gh(work, pr_states, issues))
    proc = subprocess.run(
        [NODE, str(SCRIPT), str(root), date, str(mapfile), str(outfile)],
        capture_output=True, encoding="utf-8", env=env, cwd=str(work),
    )
    items = json.loads(outfile.read_text(encoding="utf-8")) if outfile.exists() else None
    return proc, items


def _journal():
    root = _tempdir()
    (root / "sessions").mkdir()
    return root


def _manifest(root, proj, name, priorities):
    _write(root / "sessions" / proj / name, json.dumps({"stub": "x", "priorities": priorities}) + "\n")


def _open_pr(root, proj, n, repo, topic):
    _write(root / "sessions" / proj / "open-prs" / f"{n}.json", json.dumps({
        "pr": n, "url": f"https://github.com/brownm09/{repo}/pull/{n}", "topic": topic, "opened": "2026-12-09",
    }))


EMPTY_MAP = {"query_order": []}


def test_manifest_priorities_from_shards_and_legacy_file_for_the_date_only():
    root = _journal()
    _manifest(root, "dev-env", f"{DATE}_090000.manifest.jsonl", [{"label": "A", "ref": "dev-env#1", "why": "w"}])
    _write(root / "sessions" / "dev-env" / f"{DATE}.manifest.jsonl",
           json.dumps({"priorities": [{"label": "B", "ref": "dev-env#2"}]}) + "\n")
    _manifest(root, "dev-env", "2026-12-09_090000.manifest.jsonl", [{"label": "OLD", "ref": "dev-env#3"}])
    proc, items = _run(root, EMPTY_MAP)
    assert proc.returncode == 0, proc.stderr
    assert [i["label"] for i in items] == ["A", "B"], items
    assert items[0] == {"source": "manifest", "project": "dev-env", "label": "A", "ref": "dev-env#1", "why": "w"}
    assert "PRIORITY_COUNT=2" in proc.stdout


def test_open_pr_dedupes_against_an_owner_less_manifest_ref():
    root = _journal()
    _manifest(root, "dev-env", f"{DATE}_090000.manifest.jsonl", [{"label": "M", "ref": "dev-env#7"}])
    _open_pr(root, "dev-env", 7, "dev-env", "same PR")
    _open_pr(root, "dev-env", 8, "dev-env", "other PR")
    proc, items = _run(root, EMPTY_MAP)
    assert proc.returncode == 0, proc.stderr
    assert [i["label"] for i in items] == ["M", "other PR"], items
    assert items[1]["ref"] == "brownm09/dev-env#8"
    assert items[1]["url"] == "https://github.com/brownm09/dev-env/pull/8"
    assert items[1]["why"] == "open since 2026-12-09"


def test_caps_at_five_and_skips_source_3():
    root = _journal()
    _manifest(root, "p", f"{DATE}_090000.manifest.jsonl",
              [{"label": f"L{n}", "ref": f"p#{n}"} for n in range(7)])
    proc, items = _run(root, {"query_order": [{"slug": "o/r", "project": "p"}]})
    assert proc.returncode == 0, proc.stderr
    assert len(items) == 5 and "PRIORITY_COUNT=5" in proc.stdout
    assert "SOURCE3" not in proc.stderr, "Source 3 ran although Sources 1-2 already filled 5"


def test_source_3_query_failure_is_reported_not_fatal():
    root = _journal()
    proc, items = _run(root, {"query_order": [{"slug": "o/r", "project": "p"}]})
    assert proc.returncode == 0, proc.stderr
    assert "SOURCE3_QUERY_FAILED o/r" in proc.stderr, proc.stderr
    assert items == [] and "PRIORITY_COUNT=0" in proc.stdout


def test_unreadable_map_is_reported_not_fatal():
    root = _journal()
    proc, items = _run(root, map_text="{not json")
    assert proc.returncode == 0, proc.stderr
    assert "SOURCE3_MAP_UNREADABLE" in proc.stderr
    assert items == []


def _pr_url(repo, n):
    return f"https://github.com/brownm09/{repo}/pull/{n}"


def test_issue_891_a_merged_or_closed_pr_is_left_out_and_named():
    # 2026-07-21: dev-env#879 was on the dashboard though it had merged; Step 9.5 removed its record
    # minutes later. win11-init-tools had no stubs that day, so Step 9.5 never looked at its records.
    root = _journal()
    _open_pr(root, "dev-env", 879, "dev-env", "merged already")
    _open_pr(root, "dev-env", 880, "dev-env", "still open")
    _open_pr(root, "win11-init-tools", 44, "win11-init-tools", "closed, other project")
    _open_pr(root, "win11-init-tools", 45, "win11-init-tools", "open, other project")
    states = {
        _pr_url("dev-env", 879): "MERGED",
        _pr_url("dev-env", 880): "OPEN",
        _pr_url("win11-init-tools", 44): "CLOSED",
        _pr_url("win11-init-tools", 45): "OPEN",
    }
    proc, items = _run(root, EMPTY_MAP, pr_states=states)
    assert proc.returncode == 0, proc.stderr
    assert sorted(i["label"] for i in items) == ["open, other project", "still open"], items
    assert "SOURCE2_SKIPPED_RESOLVED brownm09/dev-env#879 MERGED" in proc.stderr
    assert "SOURCE2_SKIPPED_RESOLVED brownm09/win11-init-tools#44 CLOSED" in proc.stderr
    assert "SOURCE2_STATE_UNKNOWN" not in proc.stderr


def test_a_pr_whose_state_gh_cannot_report_stays_listed_and_is_named():
    # Conservative like Step 9.5: no answer is not proof of a merge. Without gh at all, every record
    # is listed, as before this change.
    root = _journal()
    _open_pr(root, "dev-env", 7, "dev-env", "unknown to gh")
    _open_pr(root, "dev-env", 8, "dev-env", "known open")
    proc, items = _run(root, EMPTY_MAP, pr_states={_pr_url("dev-env", 8): "OPEN"})
    assert proc.returncode == 0, proc.stderr
    assert sorted(i["label"] for i in items) == ["known open", "unknown to gh"], items
    assert "SOURCE2_STATE_UNKNOWN brownm09/dev-env#7 -- listed as open" in proc.stderr
    proc, items = _run(root, EMPTY_MAP)  # gh absent
    assert len(items) == 2 and proc.stderr.count("SOURCE2_STATE_UNKNOWN") == 2
    assert proc.stderr.count("listed as open (gh not found)") == 2, proc.stderr


def test_a_record_already_listed_by_a_manifest_costs_no_gh_call():
    root = _journal()
    _manifest(root, "dev-env", f"{DATE}_090000.manifest.jsonl", [{"label": "M", "ref": "dev-env#7"}])
    _open_pr(root, "dev-env", 7, "dev-env", "same PR")
    proc, items = _run(root, EMPTY_MAP, pr_states={})  # any gh call for #7 would print UNKNOWN
    assert [i["label"] for i in items] == ["M"], items
    assert "SOURCE2_STATE_UNKNOWN" not in proc.stderr, proc.stderr


# dev-env#1059: Source 3 gets up to 2 reserved places, taken from Source 2 only.
ISSUE_MAP = {"query_order": [{"slug": "brownm09/r", "project": "p"}]}


def _issues(*numbers):
    return {"brownm09/r": [{"number": n, "title": f"I{n}", "url": f"https://github.com/brownm09/r/issues/{n}"}
                           for n in numbers]}


def _open_prs(root, count):
    states = {}
    for n in range(1, count + 1):
        _open_pr(root, "dev-env", n, "dev-env", f"PR{n}")
        states[_pr_url("dev-env", n)] = "OPEN"
    return states


def test_issue_1059_open_prs_no_longer_starve_start_here_issues():
    # 2026-08-25: 20 open-PR records filled all 5 places on every compose, so no labeled issue showed.
    root = _journal()
    states = _open_prs(root, 6)
    proc, items = _run(root, ISSUE_MAP, pr_states=states, issues=_issues(101, 102, 103))
    assert proc.returncode == 0, proc.stderr
    assert [i["source"] for i in items] == ["open-prs"] * 3 + ["issue"] * 2, items
    assert [i["label"] for i in items[3:]] == ["I101", "I102"], items
    assert items[3]["url"] == "https://github.com/brownm09/r/issues/101"


def test_the_reserve_never_displaces_a_flagged_priority():
    root = _journal()
    _manifest(root, "p", f"{DATE}_090000.manifest.jsonl", [{"label": f"L{n}", "ref": f"p#{n}"} for n in range(4)])
    states = _open_prs(root, 3)
    proc, items = _run(root, ISSUE_MAP, pr_states=states, issues=_issues(101, 102))
    assert [i["source"] for i in items] == ["manifest"] * 4 + ["issue"], items


def test_with_no_labeled_issues_open_prs_fill_every_place():
    root = _journal()
    states = _open_prs(root, 6)
    proc, items = _run(root, ISSUE_MAP, pr_states=states, issues={"brownm09/r": []})
    assert [i["source"] for i in items] == ["open-prs"] * 5, items


def test_places_open_prs_leave_go_back_to_source_3():
    root = _journal()
    states = _open_prs(root, 1)
    proc, items = _run(root, ISSUE_MAP, pr_states=states, issues=_issues(101, 102, 103))
    assert [i["label"] for i in items] == ["PR1", "I101", "I102", "I103"], items


def test_a_labeled_issue_already_flagged_is_listed_once_and_reserves_nothing():
    root = _journal()
    _manifest(root, "p", f"{DATE}_090000.manifest.jsonl", [{"label": "M", "ref": "r#101"}])
    states = _open_prs(root, 6)
    proc, items = _run(root, ISSUE_MAP, pr_states=states, issues=_issues(101))
    assert [i["label"] for i in items] == ["M", "PR1", "PR2", "PR3", "PR4"], items


def test_usage_errors_exit_2_and_write_nothing():
    root = _journal()
    proc, items = _run(root, EMPTY_MAP, date="YYYY-MM-DD")
    assert proc.returncode == 2 and items is None, (proc.returncode, proc.stderr)
    proc, items = _run(_tempdir(), EMPTY_MAP)
    assert proc.returncode == 2 and items is None, (proc.returncode, proc.stderr)
    assert "no sessions/" in proc.stderr


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = failed = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
            passed += 1
        except Exception as e:
            print(f"  FAIL  {t.__name__}: {e}")
            failed += 1
    print(f"\nTests: {passed} passed, 0 skipped, {failed} failed")
    sys.exit(1 if failed else 0)
