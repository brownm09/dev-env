#!/usr/bin/env python3
"""Tests for journal-shard-write-advisory.py — the write-time PostToolUse hook that
validates engineering-journal shards touched by Write/Edit/Bash (dev-env #556, ADR-081).

Exercises every pure helper offline (no stdin plumbing, no real `~/Git/engineering-journal`
checkout — `isfile` is injected wherever the helper touches disk, except `collect_problems`,
which is exercised against real `tempfile.TemporaryDirectory()` fixtures per the repo's
established convention for hooks whose impure surface is filesystem-only, e.g.
`test_hookutil.py` / `test_prune_merged_worktrees.py`).

The duplicate-tile check (dev-env#1554) is the exception: its tests run real git against a
throwaway bare origin built once per run (git >= 2.28), patch the journal root and time
budget through `_patched`, and drive `main()` once end to end with `isolate_heartbeat()`
keeping the real heartbeat ledger clean. See the section header further down.

Cases pinned — see the module docstring of journal-shard-write-advisory.py for why the
Bash token harvest is a raw regex scan rather than `_hookio.scan_top_level`-anchored (it
validates on-disk data, not command intent, so over-matching a heredoc/quoted/subshell
mention is harmless — this also means `test_no_crude_command_substring_checks.py`'s AST
gate does not apply to this file's regex-based approach).
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

from _heartbeat_isolation import isolate_heartbeat

isolate_heartbeat()  # test_main_prints_duplicate_advisory_and_exits_2 runs the real main()

import importlib.util
from pathlib import Path

_SCRIPT = os.path.join(os.path.dirname(__file__), "..", "journal-shard-write-advisory.py")
_spec = importlib.util.spec_from_file_location("journal_shard_write_advisory", _SCRIPT)
assert _spec and _spec.loader, f"cannot load module spec from {_SCRIPT}"
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)  # safe: main() is guarded by __main__

classify_shard_path = mod.classify_shard_path
extract_candidate_tokens = mod.extract_candidate_tokens
extract_base_dirs = mod.extract_base_dirs
resolve_candidates = mod.resolve_candidates
candidate_paths = mod.candidate_paths
validate_shard_bytes = mod.validate_shard_bytes
collect_problems = mod.collect_problems
format_advisory = mod.format_advisory
normalize_path = mod.normalize_path
JOURNAL_FALLBACK = mod.JOURNAL_FALLBACK
MAX_SHARD_BYTES = mod.MAX_SHARD_BYTES


# ---------------------------------------------------------------------------
# classify_shard_path
# ---------------------------------------------------------------------------

def test_classify_canonical_manifest_path():
    p = "C:/Users/brown/Git/engineering-journal/sessions/dev-env/2026-07-03_170000.manifest.jsonl"
    assert classify_shard_path(p) == "manifest"

def test_classify_backslash_form():
    p = r"C:\Users\brown\Git\engineering-journal\sessions\dev-env\2026-07-03_170000.manifest.jsonl"
    assert classify_shard_path(p) == "manifest"

def test_classify_worktree_nested_journal_path():
    p = ("C:/Users/brown/Git/engineering-journal/.claude/worktrees/funny-agnesi-9a3219/"
         "sessions/meta/open-prs/147.json")
    assert classify_shard_path(p) == "open-pr"

def test_classify_underscore_spelling():
    p = "C:/Users/brown/Git/engineering_journal/sessions/dev-env/2026-07-03_170000.manifest.jsonl"
    assert classify_shard_path(p) == "manifest"

def test_classify_open_pr_shard():
    p = "C:/Users/brown/Git/engineering-journal/sessions/dev-env/open-prs/556.json"
    assert classify_shard_path(p) == "open-pr"

def test_classify_legacy_open_prs_jsonl_not_matched():
    p = "C:/Users/brown/Git/engineering-journal/sessions/dev-env/open-prs.jsonl"
    assert classify_shard_path(p) is None

def test_classify_non_journal_repo_with_manifest_suffix():
    p = "C:/Users/brown/Git/some-other-repo/sessions/dev-env/x.manifest.jsonl"
    assert classify_shard_path(p) is None

def test_classify_journal_path_missing_sessions_component():
    p = "C:/Users/brown/Git/engineering-journal/README.manifest.jsonl"
    assert classify_shard_path(p) is None

def test_classify_stub_file_not_matched():
    p = "C:/Users/brown/Git/engineering-journal/sessions/dev-env/2026-07-03_170000.stub.md"
    assert classify_shard_path(p) is None

def test_classify_reports_json_not_open_pr():
    p = "C:/Users/brown/Git/engineering-journal/sessions/dev-env/reports/2026-07-03-x.json"
    assert classify_shard_path(p) is None

def test_classify_git_bash_absolute_form():
    p = "/c/Users/brown/Git/engineering-journal/sessions/dev-env/open-prs/1.json"
    assert classify_shard_path(p) == "open-pr"

def test_classify_empty_string():
    assert classify_shard_path("") is None


# ---------------------------------------------------------------------------
# extract_candidate_tokens
# ---------------------------------------------------------------------------

def test_extract_redirect_target():
    cmd = ('echo \'{"pr":54}\' > '
           '"C:/Users/brown/Git/engineering-journal/sessions/dev-env/open-prs/54.json"')
    tokens = extract_candidate_tokens(cmd)
    assert "C:/Users/brown/Git/engineering-journal/sessions/dev-env/open-prs/54.json" in tokens

def test_extract_heredoc_target():
    cmd = ("cat > C:/Users/brown/Git/engineering-journal/sessions/dev-env/"
           "2026-07-03_170000.manifest.jsonl <<'EOF'\n{\"a\":1}\nEOF")
    tokens = extract_candidate_tokens(cmd)
    assert ("C:/Users/brown/Git/engineering-journal/sessions/dev-env/"
            "2026-07-03_170000.manifest.jsonl") in tokens

def test_extract_node_e_quoted_js_path():
    # The exact prs_closed-update recipe from docs/REFERENCE.md.
    cmd = (
        "node -e \"\n"
        "  const fs = require('fs');\n"
        "  const path = 'C:/Users/brown/Git/engineering-journal/sessions/dev-env/"
        "2026-07-03_170000.manifest.jsonl';\n"
        "  const o = JSON.parse(fs.readFileSync(path,'utf8'));\n"
        "  o.prs_closed = [556];\n"
        "  fs.writeFileSync(path, JSON.stringify(o) + '\\n');\n"
        "\""
    )
    tokens = extract_candidate_tokens(cmd)
    assert ("C:/Users/brown/Git/engineering-journal/sessions/dev-env/"
            "2026-07-03_170000.manifest.jsonl") in tokens

def test_extract_multi_path_git_add():
    cmd = "git add sessions/meta/x.manifest.jsonl sessions/meta/open-prs/147.json"
    tokens = extract_candidate_tokens(cmd)
    assert "sessions/meta/x.manifest.jsonl" in tokens
    assert "sessions/meta/open-prs/147.json" in tokens

def test_extract_rm_f():
    cmd = "rm -f sessions/meta/open-prs/54.json"
    assert extract_candidate_tokens(cmd) == ["sessions/meta/open-prs/54.json"]

def test_extract_legacy_open_prs_jsonl_not_matched():
    assert extract_candidate_tokens("cat sessions/meta/open-prs.jsonl") == []

def test_extract_no_tokens():
    assert extract_candidate_tokens("git status") == []

def test_extract_cap_at_20():
    cmd = " ".join(f"sessions/p/f{i}.manifest.jsonl" for i in range(30))
    assert len(extract_candidate_tokens(cmd)) == 20

def test_extract_skips_oversized_command():
    # dev-env#556 /review finding: the token regexes lead with an unbounded greedy
    # class followed by a required literal suffix -- O(n^2) via re.findall's
    # per-start-position retries when the suffix never appears (verified: ~10s for
    # one regex against a 40,000-char run of plain word characters). A command over
    # MAX_COMMAND_CHARS must be skipped entirely, before either regex runs.
    oversized = "a" * (mod.MAX_COMMAND_CHARS + 1)
    assert extract_candidate_tokens(oversized) == []

def test_extract_pathological_input_completes_quickly():
    # Regression proof for the fix above: a much larger pathological blob (no path
    # suffix anywhere) must still return promptly rather than hang for seconds.
    import time
    blob = "a" * 200_000
    start = time.time()
    result = extract_candidate_tokens(blob)
    elapsed = time.time() - start
    assert result == []
    assert elapsed < 1.0, f"took {elapsed:.2f}s -- cap did not bound the regex scan"


# ---------------------------------------------------------------------------
# extract_base_dirs / resolve_candidates
# ---------------------------------------------------------------------------

def test_base_dirs_cwd_first():
    bases = extract_base_dirs("git status", "C:/Users/brown/Git/dev-env")
    assert bases[0] == "C:/Users/brown/Git/dev-env"

def test_base_dirs_includes_git_dash_c_dir():
    cmd = "git -C C:/Users/brown/Git/engineering-journal add sessions/x.manifest.jsonl"
    bases = extract_base_dirs(cmd, "C:/Users/brown/Git/dev-env")
    assert "C:/Users/brown/Git/engineering-journal" in bases

def test_base_dirs_includes_journal_fallback_last():
    bases = extract_base_dirs("git status", "")
    assert bases[-1] == normalize_path(str(JOURNAL_FALLBACK))

def test_resolve_absolute_hit():
    target = "C:/Users/brown/Git/engineering-journal/sessions/dev-env/x.manifest.jsonl"
    result = resolve_candidates([target], [], isfile=lambda p: p == target)
    assert result == [target]

def test_resolve_absolute_miss():
    result = resolve_candidates(["C:/nope/x.manifest.jsonl"], [], isfile=lambda p: False)
    assert result == []

def test_resolve_relative_via_cwd_base():
    target = "C:/Users/brown/Git/engineering-journal/sessions/dev-env/x.manifest.jsonl"
    result = resolve_candidates(
        ["sessions/dev-env/x.manifest.jsonl"],
        ["C:/Users/brown/Git/engineering-journal"],
        isfile=lambda p: p == target,
    )
    assert result == [target]

def test_resolve_relative_via_git_dash_c_base_when_cwd_misses():
    target = "C:/Users/brown/Git/engineering-journal/sessions/dev-env/x.manifest.jsonl"
    result = resolve_candidates(
        ["sessions/dev-env/x.manifest.jsonl"],
        ["C:/Users/brown/Git/dev-env", "C:/Users/brown/Git/engineering-journal"],
        isfile=lambda p: p == target,
    )
    assert result == [target]

def test_resolve_relative_via_journal_fallback():
    target = normalize_path(str(JOURNAL_FALLBACK)) + "/sessions/dev-env/x.manifest.jsonl"
    result = resolve_candidates(
        ["sessions/dev-env/x.manifest.jsonl"],
        ["C:/Users/brown/Git/dev-env", normalize_path(str(JOURNAL_FALLBACK))],
        isfile=lambda p: p == target,
    )
    assert result == [target]

def test_resolve_drops_when_no_base_matches():
    result = resolve_candidates(
        ["sessions/dev-env/x.manifest.jsonl"], ["C:/Users/brown/Git/dev-env"], isfile=lambda p: False
    )
    assert result == []


# ---------------------------------------------------------------------------
# validate_shard_bytes
# ---------------------------------------------------------------------------

def _valid_manifest_entry(**overrides):
    base = {
        "stub": "sessions/dev-env/2026-07-03_170000.stub.md",
        "topic": "t",
        "tokens": {"input": 1, "output": 1, "cost": 0.0},
        "prs_opened": [],
        "prs_closed": [],
    }
    base.update(overrides)
    return base

def _valid_open_pr_entry(**overrides):
    base = {
        "pr": 147,
        "url": "https://github.com/brownm09/dev-env/pull/147",
        "topic": "t",
        "stub": "y.stub.md",
        "opened": "2026-07-02",
    }
    base.update(overrides)
    return base

def test_validate_healthy_manifest():
    raw = json.dumps(_valid_manifest_entry()).encode("utf-8")
    assert validate_shard_bytes(raw, "manifest", "2026-07-03_170000") == []

def test_validate_manifest_missing_topic_tokens():
    entry = _valid_manifest_entry()
    del entry["topic"]
    del entry["tokens"]
    raw = json.dumps(entry).encode("utf-8")
    assert validate_shard_bytes(raw, "manifest", "s") == ["missing topic, tokens"]

def test_validate_manifest_bom_and_missing_fields_both_reported():
    entry = _valid_manifest_entry()
    del entry["topic"]
    del entry["tokens"]
    raw = b"\xef\xbb\xbf" + json.dumps(entry).encode("utf-8")
    problems = validate_shard_bytes(raw, "manifest", "s")
    assert problems == ["UTF-8 BOM", "missing topic, tokens"]

def test_validate_open_pr_utf8_bom():
    raw = b"\xef\xbb\xbf" + json.dumps(_valid_open_pr_entry()).encode("utf-8")
    problems = validate_shard_bytes(raw, "open-pr", "147", num_from_name=147)
    assert problems == ["UTF-8 BOM"]

def test_validate_open_pr_summary_instead_of_topic():
    entry = _valid_open_pr_entry()
    del entry["topic"]
    entry["summary"] = "session text"
    raw = json.dumps(entry).encode("utf-8")
    problems = validate_shard_bytes(raw, "open-pr", "147", num_from_name=147)
    assert problems == ["missing topic"]

def test_validate_manifest_unparseable_line_with_lineno():
    problems = validate_shard_bytes(b"not json at all", "manifest", "x")
    assert problems == ["line 1: not a JSON object"]

def test_validate_manifest_legacy_multientry_one_bad_line():
    good = json.dumps(_valid_manifest_entry(stub="s1.stub.md"))
    raw = (good + "\nnot json\n").encode("utf-8")
    assert validate_shard_bytes(raw, "manifest", "x") == ["line 2: not a JSON object"]

def test_validate_empty_file_manifest():
    assert validate_shard_bytes(b"", "manifest", "x") == ["empty shard (no JSON object)"]

def test_validate_empty_file_open_pr():
    # Numeric stem/num_from_name isolates this from the non-numeric-filename path
    # (covered separately by test_validate_open_pr_non_numeric_stem_reported_even_when_empty).
    assert validate_shard_bytes(b"   \n  ", "open-pr", "1", num_from_name=1) == ["empty shard (no JSON object)"]

def test_validate_non_dict_json():
    raw = b'["not", "a", "dict"]'
    assert validate_shard_bytes(raw, "open-pr", "1", num_from_name=1) == ["not a JSON object"]

def test_validate_open_pr_non_numeric_stem():
    raw = json.dumps(_valid_open_pr_entry(pr=1)).encode("utf-8")
    problems = validate_shard_bytes(raw, "open-pr", "index", num_from_name=None)
    assert len(problems) == 1
    assert "non-numeric filename 'index.json'" in problems[0]
    assert "reconcile/post-compact/compose" in problems[0]

def test_validate_open_pr_stem_pr_mismatch():
    raw = json.dumps(_valid_open_pr_entry(pr=148)).encode("utf-8")
    problems = validate_shard_bytes(raw, "open-pr", "147", num_from_name=147)
    assert problems == ["filename stem '147' does not match embedded pr=148"]

def test_validate_open_pr_matching_stem_pr_silent():
    raw = json.dumps(_valid_open_pr_entry(pr=147)).encode("utf-8")
    assert validate_shard_bytes(raw, "open-pr", "147", num_from_name=147) == []

def test_validate_open_pr_non_numeric_stem_reported_even_when_empty():
    # dev-env#556 /review finding: the non-numeric-filename check must fire even when
    # the shard is ALSO empty/malformed -- previously the empty-shard early return
    # meant the (arguably more important) filename diagnosis never surfaced.
    problems = validate_shard_bytes(b"", "open-pr", "index", num_from_name=None)
    assert problems[0] == (
        "non-numeric filename 'index.json' - invisible to every open-PR reader "
        "(reconcile/post-compact/compose)"
    )
    assert "empty shard (no JSON object)" in problems

def test_validate_open_pr_non_numeric_stem_reported_even_when_not_json():
    problems = validate_shard_bytes(b"not json", "open-pr", "index", num_from_name=None)
    assert problems[0].startswith("non-numeric filename 'index.json'")
    assert "not a JSON object" in problems


# ---------------------------------------------------------------------------
# format_advisory
# ---------------------------------------------------------------------------

def test_format_advisory_multi_file_aggregation():
    problems = [
        ("C:/a/x.manifest.jsonl", ["missing topic, tokens"]),
        ("C:/a/open-prs/1.json", ["UTF-8 BOM"]),
    ]
    text = format_advisory(problems)
    assert "C:/a/x.manifest.jsonl: missing topic, tokens" in text
    assert "C:/a/open-prs/1.json: UTF-8 BOM" in text

def test_format_advisory_contains_schema_templates():
    text = format_advisory([("C:/a/x.manifest.jsonl", ["missing topic"])])
    assert '"stub":"sessions/<project>/YYYY-MM-DD_HHMMSS.stub.md"' in text
    assert '"pr":N,"url":"https://github.com/<owner>/<repo>/pull/N"' in text

def test_format_advisory_full_field_set_sentence_present():
    text = format_advisory([("C:/a/x.manifest.jsonl", ["missing topic"])])
    assert "FULL field set" in text

def test_format_advisory_is_ascii_and_cp1252_safe():
    problems = [("C:/a/x.manifest.jsonl", ["missing topic, tokens", "UTF-8 BOM"])]
    text = format_advisory(problems)
    assert text.isascii()
    text.encode("cp1252")  # must not raise

def test_format_advisory_caps_files_shown():
    problems = [(f"C:/a/f{i}.manifest.jsonl", ["missing topic"]) for i in range(15)]
    text = format_advisory(problems)
    assert "... and 5 more files with problems (not shown)" in text


# ---------------------------------------------------------------------------
# candidate_paths
# ---------------------------------------------------------------------------

def test_candidate_paths_write_passthrough():
    result = candidate_paths("Write", {"file_path": "C:/a/x.manifest.jsonl"}, "C:/cwd")
    assert result == ["C:/a/x.manifest.jsonl"]

def test_candidate_paths_edit_passthrough():
    result = candidate_paths("Edit", {"file_path": "C:/a/x.manifest.jsonl"}, "C:/cwd")
    assert result == ["C:/a/x.manifest.jsonl"]

def test_candidate_paths_bash_harvest():
    target = "C:/Users/brown/Git/engineering-journal/sessions/dev-env/x.manifest.jsonl"
    result = candidate_paths(
        "Bash",
        {"command": "git add sessions/dev-env/x.manifest.jsonl"},
        "C:/Users/brown/Git/engineering-journal",
        isfile=lambda p: p == target,
    )
    assert result == [target]

def test_candidate_paths_powershell_harvest():
    # dev-env#763 review: main()'s outer gate widened to accept "PowerShell", but
    # this function's own internal dispatch originally still checked
    # `tool_name == "Bash"` literally, so a PowerShell-run command silently
    # harvested nothing even after the outer gate accepted it. Mirrors
    # test_candidate_paths_bash_harvest with tool_name="PowerShell".
    target = "C:/Users/brown/Git/engineering-journal/sessions/dev-env/x.manifest.jsonl"
    result = candidate_paths(
        "PowerShell",
        {"command": "git add sessions/dev-env/x.manifest.jsonl"},
        "C:/Users/brown/Git/engineering-journal",
        isfile=lambda p: p == target,
    )
    assert result == [target]

def test_candidate_paths_other_tool_returns_empty():
    assert candidate_paths("Read", {"file_path": "x"}, "cwd") == []

def test_candidate_paths_missing_tool_input_returns_empty():
    assert candidate_paths("Write", {}, "cwd") == []
    assert candidate_paths("Bash", {}, "cwd") == []


# ---------------------------------------------------------------------------
# collect_problems (real tempfile fixtures — this hook's impure surface is
# filesystem-only, matching test_hookutil.py / test_prune_merged_worktrees.py)
# ---------------------------------------------------------------------------

def test_collect_problems_healthy_shard_reports_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        d = os.path.join(tmp, "engineering-journal", "sessions", "dev-env")
        os.makedirs(d)
        path = os.path.join(d, "2026-07-03_170000.manifest.jsonl").replace("\\", "/")
        with open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps(_valid_manifest_entry()))
        assert collect_problems([path]) == []

def test_collect_problems_broken_shard_reported():
    with tempfile.TemporaryDirectory() as tmp:
        d = os.path.join(tmp, "engineering-journal", "sessions", "dev-env")
        os.makedirs(d)
        path = os.path.join(d, "2026-07-03_170000.manifest.jsonl").replace("\\", "/")
        entry = _valid_manifest_entry()
        del entry["topic"]
        del entry["tokens"]
        with open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps(entry))
        result = collect_problems([path])
        assert result == [(path, ["missing topic, tokens"])]

def test_collect_problems_non_journal_path_skipped():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "x.manifest.jsonl").replace("\\", "/")
        with open(path, "w", encoding="utf-8") as f:
            f.write("not even json")
        assert collect_problems([path]) == []

def test_collect_problems_nonexistent_path_skipped():
    path = "C:/Users/brown/Git/engineering-journal/sessions/dev-env/does-not-exist.manifest.jsonl"
    assert collect_problems([path]) == []

def test_collect_problems_oversized_shard_skipped():
    with tempfile.TemporaryDirectory() as tmp:
        d = os.path.join(tmp, "engineering-journal", "sessions", "dev-env")
        os.makedirs(d)
        path = os.path.join(d, "2026-07-03_170000.manifest.jsonl").replace("\\", "/")
        with open(path, "wb") as f:
            f.write(b"x" * (MAX_SHARD_BYTES + 1))
        assert collect_problems([path]) == []


# ---------------------------------------------------------------------------
# Tile shards (ADR-118 enforcement, dev-env#870)
# ---------------------------------------------------------------------------

_TILE_OK = {
    "issue": 870,
    "url": "https://github.com/brownm09/dev-env/issues/870",
    "title": "Tile persistence PR3",
    "tldr": "enforce the shard write",
    "prompt": "the full self-contained tile prompt",
    "cwd": "C:/Users/brown/Git/dev-env",
    "spawned": "2026-07-22",
}


def _tile_bytes(**over):
    entry = dict(_TILE_OK)
    entry.update(over)
    return json.dumps(entry).encode("utf-8")


def test_classify_tile_shard():
    p = "C:/Users/brown/Git/engineering-journal/sessions/dev-env/tiles/870.json"
    assert classify_shard_path(p) == "tile"


def test_classify_tile_shard_backslash_form():
    p = r"C:\Users\brown\Git\engineering-journal\sessions\dev-env\tiles\870.json"
    assert classify_shard_path(p) == "tile"


def test_classify_tile_shard_in_journal_worktree():
    p = ("C:/Users/brown/Git/engineering-journal/.claude/worktrees/funny-agnesi-9a3219/"
         "sessions/meta/tiles/12.json")
    assert classify_shard_path(p) == "tile"


def test_classify_tile_outside_journal_is_none():
    # A `tiles/<N>.json` under any non-journal repo must not be validated as a shard --
    # the journal-component requirement is what keeps this hook off unrelated files.
    assert classify_shard_path("C:/Users/brown/Git/dev-env/sessions/x/tiles/1.json") is None


def test_validate_tile_healthy():
    assert validate_shard_bytes(_tile_bytes(), "tile", "870", num_from_name=870) == []


def test_validate_tile_missing_fields():
    raw = json.dumps({"issue": 870, "url": _TILE_OK["url"]}).encode("utf-8")
    problems = validate_shard_bytes(raw, "tile", "870", num_from_name=870)
    assert problems == ["missing title, tldr, prompt, cwd, spawned"], problems


def test_validate_tile_missing_prompt_only():
    # `prompt` is the field whose loss is total: the issue survives without it, but the
    # exact re-spawn -- the entire point of the shard -- does not.
    entry = dict(_TILE_OK)
    del entry["prompt"]
    problems = validate_shard_bytes(json.dumps(entry).encode("utf-8"), "tile", "870",
                                    num_from_name=870)
    assert problems == ["missing prompt"], problems


def test_validate_tile_issue_field_disagrees_with_filename():
    # reconcile-pending-tiles.py skips a disagreeing shard as corrupt, so it would never
    # be pruned -- flagging it at write time is the only cheap moment to fix it.
    problems = validate_shard_bytes(_tile_bytes(issue=999), "tile", "870", num_from_name=870)
    assert len(problems) == 1, problems
    assert "does not match embedded issue=999" in problems[0]
    assert "skips this shard as corrupt" in problems[0]


def test_validate_tile_non_numeric_filename():
    problems = validate_shard_bytes(_tile_bytes(), "tile", "index", num_from_name=None)
    assert any("non-numeric filename 'index.json'" in p for p in problems), problems
    assert any("the filename IS the issue key" in p for p in problems), problems


def test_validate_tile_stub_is_optional():
    # `stub` is deliberately NOT required (ADR-118): the tiling rule fires the moment a
    # follow-up is identified, while stub triggers are PR-open/PR-merge/report -- so a
    # session that tiles something in passing legitimately writes no stub.
    assert validate_shard_bytes(_tile_bytes(), "tile", "870", num_from_name=870) == []
    assert validate_shard_bytes(
        _tile_bytes(stub="sessions/dev-env/2026-07-22_143749.stub.md"),
        "tile", "870", num_from_name=870) == []


def test_validate_tile_utf8_bom_and_missing_field_both_reported():
    entry = dict(_TILE_OK)
    del entry["cwd"]
    raw = b"\xef\xbb\xbf" + json.dumps(entry).encode("utf-8")
    problems = validate_shard_bytes(raw, "tile", "870", num_from_name=870)
    assert len(problems) == 2, problems
    assert any("missing cwd" in p for p in problems), problems


def test_validate_tile_not_a_json_object():
    assert validate_shard_bytes(b"[1,2]", "tile", "870", num_from_name=870) == ["not a JSON object"]


def test_extract_candidate_tokens_finds_tile_paths():
    cmd = ('git add sessions/dev-env/tiles/870.json '
           'sessions/dev-env/2026-07-22_143749.manifest.jsonl '
           'sessions/dev-env/open-prs/884.json')
    tokens = extract_candidate_tokens(cmd)
    assert "sessions/dev-env/tiles/870.json" in tokens, tokens
    assert "sessions/dev-env/open-prs/884.json" in tokens, tokens
    assert any(t.endswith(".manifest.jsonl") for t in tokens), tokens


def test_collect_problems_flags_a_real_tile_shard_on_disk():
    with tempfile.TemporaryDirectory() as tmp:
        d = os.path.join(tmp, "engineering-journal", "sessions", "dev-env", "tiles")
        os.makedirs(d)
        path = os.path.join(d, "870.json").replace("\\", "/")
        with open(path, "wb") as f:
            f.write(_tile_bytes(issue=999))
        results = collect_problems([path])
        assert len(results) == 1, results
        assert "does not match embedded issue=999" in results[0][1][0]


# --- `cwd` plausibility (dev-env#904, ADR-081 Amendment 2) -----------------

# The exact value found live in sessions/dev-env/tiles/{898,899,900}.json: the path
# `C:\Users\brown\Git\dev-env` through a double-quoted `node -e` string literal, which eats
# `\U` and `\G` and turns `\b` into U+0008. Written as an escape, not pasted, so a reformat
# cannot silently "fix" the fixture out from under the tests.
_CORRUPT_CWD = "C:Users\brownGitdev-env"


def test_corrupt_cwd_fixture_is_the_real_shape():
    assert _CORRUPT_CWD == "C:Users" + chr(0x08) + "rownGitdev-env"


def test_validate_tile_corrupt_cwd_flagged():
    # The regression this whole change exists for: before it, this shard was reported
    # healthy -- it exists, parses, and carries all seven required fields -- while its
    # payload was already unusable.
    problems = validate_shard_bytes(_tile_bytes(cwd=_CORRUPT_CWD), "tile", "870",
                                    num_from_name=870)
    assert len(problems) == 1, problems
    assert "U+0008" in problems[0], problems
    assert "forward slashes" in problems[0], problems


def test_validate_tile_relative_cwd_flagged():
    problems = validate_shard_bytes(_tile_bytes(cwd="Git/dev-env"), "tile", "870",
                                    num_from_name=870)
    assert len(problems) == 1, problems
    assert "not an absolute path" in problems[0], problems


def test_validate_tile_backslash_cwd_stays_healthy():
    # A correctly-escaped Windows path is a correct value -- the advisory must not fire on
    # it, or every healthy backslash shard becomes noise on each command that names it.
    assert validate_shard_bytes(_tile_bytes(cwd=r"C:\Users\brown\Git\dev-env"), "tile",
                                "870", num_from_name=870) == []


def test_validate_tile_corrupt_cwd_and_missing_field_both_reported():
    # Independent defects must not mask each other: the presence check and the shape check
    # are separate passes over the same entry.
    entry = dict(_TILE_OK)
    entry["cwd"] = _CORRUPT_CWD
    del entry["prompt"]
    problems = validate_shard_bytes(json.dumps(entry).encode("utf-8"), "tile", "870",
                                    num_from_name=870)
    assert len(problems) == 2, problems
    assert any("missing prompt" in p for p in problems), problems
    assert any("U+0008" in p for p in problems), problems


def test_collect_problems_flags_a_real_corrupt_cwd_shard_on_disk():
    # End-to-end through the impure path, with the on-disk bytes a `node -e` write produces.
    with tempfile.TemporaryDirectory() as tmp:
        d = os.path.join(tmp, "engineering-journal", "sessions", "dev-env", "tiles")
        os.makedirs(d)
        path = os.path.join(d, "899.json").replace("\\", "/")
        with open(path, "wb") as f:
            f.write(_tile_bytes(issue=899, cwd=_CORRUPT_CWD))
        results = collect_problems([path])
        assert len(results) == 1, results
        assert "U+0008" in results[0][1][0], results


def test_open_pr_shard_is_not_subject_to_the_cwd_check():
    # `cwd` is a tile-only field. An open-PR shard that happens to carry one must not be
    # validated against a schema it does not belong to.
    raw = json.dumps(_valid_open_pr_entry(cwd=_CORRUPT_CWD)).encode("utf-8")
    assert validate_shard_bytes(raw, "open-pr", "147", num_from_name=147) == []


# --- `stub` / `task_id` (dev-env#907, ADR-081 Amendment 3) -----------------

def test_validate_tile_bare_filename_stub_flagged():
    problems = validate_shard_bytes(
        _tile_bytes(stub="2026-07-28_174500.stub.md"), "tile", "870", num_from_name=870
    )
    assert len(problems) == 1, problems
    assert "not project-qualified" in problems[0], problems


def test_validate_tile_qualified_stub_stays_healthy():
    assert validate_shard_bytes(
        _tile_bytes(stub="sessions/dev-env/2026-07-22_143749.stub.md"), "tile", "870",
        num_from_name=870) == []


def test_validate_tile_backslash_stub_stays_healthy():
    # Mirrors test_validate_tile_backslash_cwd_stays_healthy: a backslash-separated but
    # otherwise-qualified stub is a correct value, found by this PR's own /review.
    assert validate_shard_bytes(
        _tile_bytes(stub=r"sessions\dev-env\2026-07-22_143749.stub.md"), "tile", "870",
        num_from_name=870) == []


def test_validate_tile_stub_control_character_flagged():
    problems = validate_shard_bytes(
        _tile_bytes(stub="sessions/dev-env/2026-07-22_1" + chr(0x08) + "43749.stub.md"),
        "tile", "870", num_from_name=870
    )
    assert len(problems) == 1, problems
    assert "U+0008" in problems[0], problems


def test_validate_tile_task_id_flagged():
    problems = validate_shard_bytes(
        _tile_bytes(task_id="task_cdc4d05c"), "tile", "870", num_from_name=870
    )
    assert len(problems) == 1, problems
    assert "deliberately not stored" in problems[0], problems


def test_validate_tile_stub_and_task_id_and_missing_field_all_reported():
    # Three independent defects, one entry: none may mask another.
    entry = dict(_TILE_OK)
    entry["stub"] = "2026-07-23_021500.stub.md"
    entry["task_id"] = "task_cdc4d05c"
    del entry["prompt"]
    problems = validate_shard_bytes(json.dumps(entry).encode("utf-8"), "tile", "870",
                                    num_from_name=870)
    assert len(problems) == 3, problems
    assert any("missing prompt" in p for p in problems), problems
    assert any("not project-qualified" in p for p in problems), problems
    assert any("deliberately not stored" in p for p in problems), problems


def test_collect_problems_flags_a_real_task_id_and_bad_stub_shard_on_disk():
    # End-to-end through the impure path, reproducing dev-env#907's own motivating shard
    # shape (career-playbook/tiles/849.json: task_id + a bare-filename stub).
    with tempfile.TemporaryDirectory() as tmp:
        d = os.path.join(tmp, "engineering-journal", "sessions", "career-playbook", "tiles")
        os.makedirs(d)
        path = os.path.join(d, "849.json").replace("\\", "/")
        with open(path, "wb") as f:
            f.write(_tile_bytes(
                issue=849, stub="2026-07-23_021500.stub.md", task_id="task_cdc4d05c"
            ))
        results = collect_problems([path])
        assert len(results) == 1, results
        assert len(results[0][1]) == 2, results
        assert any("not project-qualified" in p for p in results[0][1]), results
        assert any("deliberately not stored" in p for p in results[0][1]), results


def test_open_pr_shard_is_not_subject_to_the_task_id_check():
    # task_id is a tile-only forbidden field. An open-PR shard is a different schema and
    # must not be validated against a rule that doesn't apply to it.
    raw = json.dumps(_valid_open_pr_entry(task_id="task_abc123")).encode("utf-8")
    assert validate_shard_bytes(raw, "open-pr", "147", num_from_name=147) == []


def test_format_advisory_prescribes_forward_slashes_for_cwd():
    text = format_advisory([("x/tiles/1.json", ["missing prompt"])])
    assert "FORWARD slashes" in text
    assert "node -e" in text
    assert text.isascii(), "advisory rides exit-2 stderr, which is cp1252-decoded on Windows"


def test_format_advisory_documents_the_tile_schema():
    text = format_advisory([("x/tiles/1.json", ["missing prompt"])])
    assert "tile schema:" in text
    assert '"prompt"' in text and '"spawned"' in text
    # The serializer warning is the one that prevents a silently-corrupt payload.
    assert "never echo" in text
    assert text.isascii(), "advisory rides exit-2 stderr, which is cp1252-decoded on Windows"


def test_format_advisory_documents_stub_and_task_id_rules():
    # The guidance paragraph is gated on a reported stub/task_id problem (see the gating
    # tests below) -- this input must actually carry one for the paragraph to appear.
    text = format_advisory([("x/tiles/1.json", ["task_id: present but deliberately not stored"])])
    assert "task_id" in text
    assert "project-qualified" in text
    assert text.isascii(), "advisory rides exit-2 stderr, which is cp1252-decoded on Windows"


def test_format_advisory_stub_task_id_guidance_gated_on_relevance():
    # Found by this PR's own /review: ADR-081 has picked up one more ungated guidance
    # paragraph with each amendment, and a manifest shard's missing-topic advisory has no
    # reason to also ship the tile stub/task_id rules. Absent when irrelevant...
    irrelevant = format_advisory([("x/dev-env/x.manifest.jsonl", ["missing topic"])])
    assert "must be project-qualified" not in irrelevant
    assert "Never write a `task_id`" not in irrelevant
    # ...present when a reported problem is actually stub/task_id-shaped.
    relevant = format_advisory([("x/tiles/1.json", ["stub: not project-qualified"])])
    assert "must be project-qualified" in relevant
    assert "Never write a `task_id`" in relevant


def test_format_advisory_pre_existing_data_caveat_gated_on_relevance():
    # dev-env#907's own /review: stub/task_id now match ~60% of all existing tile shards,
    # so a command merely *referencing* an old one (e.g. a restore) can trigger these two
    # checks without the current session having written the file -- the "fix it now, you
    # just wrote this" framing stops being a safe default for this class specifically.
    irrelevant = format_advisory([("x/tiles/1.json", ["missing prompt"])])
    assert "PRE-EXISTING data" not in irrelevant
    relevant = format_advisory([("x/tiles/1.json", ["task_id: present but deliberately not stored"])])
    assert "PRE-EXISTING data" in relevant
    assert "dev-env#1064" in relevant


# ---------------------------------------------------------------------------
# Duplicate tile shard across branches (dev-env#1554, ADR-118 Amendment 9)
#
# Real git, offline: a bare "origin", a seed clone that pushes main (tiles/5.json and
# open-prs/5.json) and, AFTER the journal clone is made, a draft branch carrying
# tiles/7.json. So the draft shard is visible only if the hook's own fetch runs -- the case
# it exists for. Needs git >= 2.28 (`init -b`).
# ---------------------------------------------------------------------------

import atexit
import contextlib
import io
import subprocess
import time

# core.hooksPath points nowhere so the machine's global pre-push/commit hooks don't run.
_GIT_ID = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
           "-c", "core.hooksPath=no-such-hooks-dir"]
_FIXTURE = {}
_DRAFT = "draft/2026-12-09"


def _g(cwd, *args):
    subprocess.run(["git", *_GIT_ID, *args], cwd=cwd, check=True, capture_output=True)


def _tile(issue, spawned, title):
    return json.dumps({"issue": issue, "url": f"https://github.com/o/r/issues/{issue}",
                       "title": title, "tldr": "t", "prompt": "p",
                       "cwd": "C:/Users/x/Git/r", "spawned": spawned})


@contextlib.contextmanager
def _patched(obj, **attrs):
    """Set attributes on ``obj`` for the duration, restoring them afterwards."""
    saved = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in saved.items():
            setattr(obj, k, v)


def _build_journal_fixture(tmp):
    origin = os.path.join(tmp, "origin.git")
    seed = os.path.join(tmp, "seed")
    journal = os.path.join(tmp, "engineering-journal")
    _g(tmp, "init", "--bare", "-b", "main", origin)
    _g(tmp, "clone", "-q", origin, seed)
    base = os.path.join(seed, "sessions", "dev-env")
    os.makedirs(os.path.join(base, "tiles"))
    os.makedirs(os.path.join(base, "open-prs"))
    Path(base, "tiles", "5.json").write_text(_tile(5, "2026-12-01", "main tile"), encoding="utf-8")
    Path(base, "open-prs", "5.json").write_text('{"pr":5}', encoding="utf-8")
    _g(seed, "add", "-A")
    _g(seed, "commit", "-q", "-m", "main")
    _g(seed, "push", "-q", "origin", "main")
    _g(tmp, "clone", "-q", origin, journal)  # before the draft exists
    _g(seed, "checkout", "-q", "-b", _DRAFT)
    # Non-ASCII title: the advisory must still be cp1252-printable.
    Path(base, "tiles", "7.json").write_text(
        _tile(7, "2026-12-09", "draft tile \N{EM DASH} older"), encoding="utf-8")
    _g(seed, "add", "-A")
    _g(seed, "commit", "-q", "-m", "draft")
    _g(seed, "push", "-q", "origin", _DRAFT)
    return {"tmp": tmp, "origin": origin, "seed": seed, "journal": journal}


@contextlib.contextmanager
def _journal_fixture():
    """Built once and shared (each git call can take seconds on a loaded machine). Inside,
    the temp clone counts as the journal checkout and the time budget is raised: these
    tests pin the lookup's logic; `test_slow_fetch_is_left_running_and_cached_refs_used`
    pins the real budget."""
    if "fx" not in _FIXTURE:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        atexit.register(tmp.cleanup)
        _FIXTURE["fx"] = _build_journal_fixture(tmp.name)
    fx = _FIXTURE["fx"]
    with _patched(mod, JOURNAL_FALLBACK=Path(fx["journal"]),
                  TOTAL_BUDGET_S=300.0, FETCH_WAIT_S=120.0):
        yield fx["journal"]


def _tile_path(journal, n, kind="tiles"):
    return os.path.join(journal, "sessions", "dev-env", kind, f"{n}.json").replace("\\", "/")


def _drop_ref(journal, ref):
    subprocess.run(["git", "-C", journal, "update-ref", "-d", ref], capture_output=True)


def test_tile_repo_and_relpath_splits_at_sessions():
    root, rel = mod.tile_repo_and_relpath(
        "C:/Users/b/Git/engineering-journal/.claude/worktrees/x/sessions/dev-env/tiles/9.json")
    assert root == "C:/Users/b/Git/engineering-journal/.claude/worktrees/x"
    assert rel == "sessions/dev-env/tiles/9.json"
    assert mod.tile_repo_and_relpath("C:/other/sessions/dev-env/tiles/9.json") is None


def test_is_journal_checkout_only_canonical_and_its_worktrees():
    with _patched(mod, JOURNAL_FALLBACK=Path("C:/Users/b/Git/engineering-journal")):
        assert mod.is_journal_checkout("C:/Users/b/Git/engineering-journal")
        assert mod.is_journal_checkout("c:\\Users\\b\\Git\\engineering-journal")
        assert mod.is_journal_checkout(
            "C:/Users/b/Git/engineering-journal/.claude/worktrees/x")
        assert not mod.is_journal_checkout("C:/Users/b/Downloads/engineering-journal")
        assert not mod.is_journal_checkout("C:/Users/b/Git/engineering-journal-old")


def test_parse_cat_file_batch_mixed():
    out = b"abc blob 3\nxyz\nref:p missing\ndef blob 2\nhi\n"
    found = mod.parse_cat_file_batch(out, ["a", "b", "c"])
    assert found == {"a": ("abc", b"xyz"), "c": ("def", b"hi")}


def test_duplicate_on_draft_branch_found_via_fetch():
    with _journal_fixture() as journal:
        # Only the hook's own fetch can make the draft shard visible.
        _drop_ref(journal, f"refs/remotes/origin/{_DRAFT}")
        msg = mod.duplicate_tile_check(
            "Write", {"file_path": _tile_path(journal, 7)}, {"type": "create"})
        assert msg is not None, f"expected an advisory for a shard on origin/{_DRAFT}"
        assert f"origin/{_DRAFT}" in msg
        assert "2026-12-09" in msg and "draft tile" in msg
        msg.encode("cp1252")  # must not raise
        assert '"draft tile - older"' in msg, msg  # em dash shown plainly, not as an escape


def test_duplicate_advisory_names_shared_blob_once_and_says_how_to_dismiss():
    msg = mod.format_duplicate_advisory("x/tiles/1.json", [
        (["origin/main", "origin/draft/2026-12-10"], "2026-11-30", "Old"),
        (["origin/draft/2026-12-09"], "2026-12-09", "New")])
    assert "one shard, on origin/main and origin/draft/2026-12-10" in msg
    assert "-- on origin/draft/2026-12-09" in msg
    assert "dismiss_task" in msg and "not yours to dismiss" in msg
    assert "no shard needs deleting" in msg


def test_duplicate_on_origin_main_found():
    with _journal_fixture() as journal:
        existing = mod.find_existing_tile_shards(_tile_path(journal, 5))
        # The draft branch was cut from main, so it carries the same blob: one entry,
        # both refs, not two entries.
        assert len(existing) == 1, existing
        assert existing[0][0] == ["origin/main", f"origin/{_DRAFT}"]
        assert existing[0][1] == "2026-12-01"


def test_absent_shard_gives_no_advisory():
    with _journal_fixture() as journal:
        assert mod.find_existing_tile_shards(_tile_path(journal, 8)) == []
        assert mod.duplicate_tile_check(
            "Write", {"file_path": _tile_path(journal, 8)}, {"type": "create"}) is None


def test_only_a_create_result_runs_the_check():
    with _journal_fixture() as journal:
        path = _tile_path(journal, 7)
        assert mod.duplicate_tile_check("Write", {"file_path": path}, {"type": "create"})
        assert mod.duplicate_tile_check("Write", {"file_path": path}, {"type": "update"}) is None
        assert mod.duplicate_tile_check("Write", {"file_path": path}, {}) is None
        assert mod.duplicate_tile_check("Write", {"file_path": path}, None) is None


def test_edit_and_non_tile_paths_skip_check():
    with _journal_fixture() as journal:
        create = {"type": "create"}
        assert mod.duplicate_tile_check("Edit", {"file_path": _tile_path(journal, 7)}, create) is None
        # open-prs/5.json exists on origin/main, so only the tile-kind gate keeps this silent.
        open_pr = _tile_path(journal, 5, kind="open-prs")
        assert mod.duplicate_tile_check("Write", {"file_path": open_pr}, create) is None


def test_merged_and_deleted_drafts_are_not_reported():
    with _journal_fixture() as journal:
        fx = _FIXTURE["fx"]
        # A draft merged into main is superseded by main.
        _g(fx["seed"], "checkout", "-q", "-b", "draft/2026-12-01", "main")
        _g(fx["seed"], "push", "-q", "origin", "draft/2026-12-01")
        existing = mod.find_existing_tile_shards(_tile_path(journal, 5))
        assert existing[0][0] == ["origin/main", f"origin/{_DRAFT}"], existing
        # A draft deleted on origin after it was fetched is pruned, not reported.
        _g(fx["seed"], "push", "-q", "origin", "--delete", _DRAFT)
        try:
            assert mod.find_existing_tile_shards(_tile_path(journal, 7)) == []
        finally:
            _g(fx["seed"], "push", "-q", "origin", _DRAFT)
            _g(fx["seed"], "push", "-q", "origin", "--delete", "draft/2026-12-01")


def test_slow_fetch_is_left_running_and_cached_refs_used():
    """At the real budget, a fetch that hangs is waited on for FETCH_WAIT_S, not killed,
    and the lookup still answers from refs already fetched."""
    with _journal_fixture() as journal:
        assert mod.find_existing_tile_shards(_tile_path(journal, 7))  # draft ref fetched
        origin = _FIXTURE["fx"]["origin"]
        subprocess.run(["git", "-C", journal, "config", "remote.origin.uploadpack",
                        "sleep 60; git-upload-pack"], check=True, capture_output=True)
        fetches, start_fetch = [], mod._start_fetch
        try:
            with _patched(mod, FETCH_WAIT_S=2.0, TOTAL_BUDGET_S=60.0,
                          _start_fetch=lambda repo: fetches.append(start_fetch(repo)) or fetches[-1]):
                start = time.monotonic()
                existing = mod.find_existing_tile_shards(_tile_path(journal, 7))
                elapsed = time.monotonic() - start
        finally:
            subprocess.run(["git", "-C", journal, "config", "--unset",
                            "remote.origin.uploadpack"], capture_output=True)
            # The hook leaves the hung fetch running; stop it and its `sleep`, which would
            # otherwise hold the fixture folder in TEMP for a minute (dev-env#1781).
            for fetch in filter(None, fetches):
                if fetch.poll() is None and os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(fetch.pid)], capture_output=True)
                elif fetch.poll() is None:
                    fetch.kill()
                fetch.wait(timeout=30)
        assert fetches and fetches[0] is not None, "the lookup started no fetch"
        assert existing and existing[0][0] == [f"origin/{_DRAFT}"], existing
        # Waited about FETCH_WAIT_S, not the 60 s the hung fetch takes.
        assert elapsed < 45, f"lookup took {elapsed:.1f}s; the fetch wait is not bounded"
        assert origin  # fixture sanity


def test_path_outside_the_journal_checkout_runs_no_git():
    calls = []
    with _patched(mod, _git=lambda *a, **k: calls.append(a),
                  _start_fetch=lambda *a, **k: calls.append(a)):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "engineering-journal", "sessions", "x", "tiles", "7.json")
            assert mod.find_existing_tile_shards(p) is None
            assert mod.duplicate_tile_check("Write", {"file_path": p}, {"type": "create"}) is None
    assert calls == [], "git must not run outside the journal checkout"


def test_fails_open_when_git_cannot_run():
    with _journal_fixture() as journal:
        with _patched(mod, _git=lambda *a, **k: None, _start_fetch=lambda *a, **k: None):
            assert mod.find_existing_tile_shards(_tile_path(journal, 7)) is None


def test_fails_open_when_git_times_out():
    def timeout(*a, **k):
        raise subprocess.TimeoutExpired(cmd="git", timeout=k.get("timeout", 0))

    with _journal_fixture() as journal:
        with _patched(mod.subprocess, run=timeout):
            assert mod.find_existing_tile_shards(_tile_path(journal, 7)) is None


def test_main_prints_duplicate_advisory_and_exits_2():
    with _journal_fixture() as journal:
        path = _tile_path(journal, 7)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(_tile(7, "2026-12-11", "new tile"), encoding="utf-8")
        payload = json.dumps({"tool_name": "Write", "tool_input": {"file_path": path},
                              "tool_response": {"type": "create"}, "cwd": journal})
        err = io.StringIO()
        try:
            with _patched(sys, stdin=io.StringIO(payload)), contextlib.redirect_stderr(err):
                try:
                    mod.main()
                    code = 0
                except SystemExit as e:
                    code = e.code
        finally:
            os.remove(path)
        assert code == 2, f"exit {code}, stderr: {err.getvalue()}"
        assert f"origin/{_DRAFT}" in err.getvalue()


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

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
