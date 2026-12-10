#!/usr/bin/env python3
"""Unit tests for idle-refresher.py's pure helpers.

`idle-refresher.py` is a UserPromptSubmit hook that injects a "give the user a
refresher" cue when the user returns after a long idle gap (dev-env#655,
ADR-095). This suite exercises the pure, offline helpers extracted for exactly
this purpose — ISO-timestamp parsing, the last-assistant idle anchor (including
the reverse-scan falling back to the nearest earlier valid timestamp when the
trailing assistant record's own timestamp is corrupted -- a `/review` finding
that also motivated removing the file-mtime fallback entirely, since the same
premise that anchors the design on assistant records over "the last record"
means mtime is ~now at hook-fire time too and can never usefully fire), gap
calculation, the threshold decision (including the non-positive-value ->
default fallback, another `/review` finding), config load + default, the
automated-prompt skip, and the ASCII/cp1252-safety of the injected text —
matching the repo's fixture-only test convention (test_disk_space_check.py).

last_activity_epoch's contract changed under dev-env#679 (ADR-090 Amendment 1):
it now takes an already most-recent-first iterable (a plain `for` loop, no
internal `reversed()`) instead of a forward-chronological list, so a live
caller can feed it a lazy, bounded generator (_hookutil.iter_records_reverse)
without first materializing the whole transcript. The three
last_activity_epoch fixtures below are written newest-first accordingly, and
test_last_activity_epoch_consumes_lazily proves the generator contract itself
(a hand-rolled generator that raises if pulled past the match).

Since dev-env#1217 the cue states the context size the return re-caches and
suggests /clear with a hand-off. last_context_tokens and the cue text are pinned
below, and subprocess tests run main() against real stdin and a real transcript
file, because "the size reaches the emitted text" and "the hook still exits 0"
are that issue's criteria. Before that, main() was left to a manual smoke run.

Usage:
    py -3 claude/scripts/tests/test_idle_refresher.py

Exit 0 = all pass.
"""

import datetime
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from _heartbeat_isolation import isolate_heartbeat

isolate_heartbeat()

# tests/ -> scripts/ -> claude/ -> repo root
REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "claude" / "scripts" / "idle-refresher.py"

# The script imports _hookutil (a sibling in scripts/); make it resolvable
# before exec_module runs the module-level import.
sys.path.insert(0, str(SCRIPT.parent))

# Hyphenated filename — import by path rather than `import`.
_spec = importlib.util.spec_from_file_location("idle_refresher", SCRIPT)
assert _spec and _spec.loader, f"cannot load module spec from {SCRIPT}"
ir = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ir)  # safe: main() is guarded by __main__

DEFAULT_MINUTES = ir.DEFAULT_MINUTES  # 60


def test_parse_iso_z_and_offset_agree() -> str:
    z = ir.parse_iso_to_epoch("2026-07-09T17:53:30Z")
    off = ir.parse_iso_to_epoch("2026-07-09T17:53:30+00:00")
    assert z is not None and off is not None, "both forms must parse"
    assert z == off, f"Z and +00:00 must give the same epoch ({z} != {off})"
    # A one-hour-later stamp is exactly 3600s further along.
    later = ir.parse_iso_to_epoch("2026-07-09T18:53:30Z")
    assert later - z == 3600.0, f"one hour apart must be 3600s, got {later - z}"
    return "Z / +00:00 agree; +1h == +3600s"


def test_parse_iso_microseconds_and_naive() -> str:
    frac = ir.parse_iso_to_epoch("2026-07-09T17:53:30.670Z")
    assert frac is not None, "microsecond form must parse"
    # A naive (no-zone) stamp is treated as UTC, so it matches the Z form.
    naive = ir.parse_iso_to_epoch("2026-07-09T17:53:30")
    zed = ir.parse_iso_to_epoch("2026-07-09T17:53:30Z")
    assert naive == zed, f"naive stamp must be read as UTC ({naive} != {zed})"
    return "microseconds parse; naive stamp assumed UTC"


def test_parse_iso_bad_input_is_none() -> str:
    for bad in (None, "", "   ", "not-a-timestamp", 1720000000, "2026-13-40T99:99:99Z"):
        assert ir.parse_iso_to_epoch(bad) is None, f"{bad!r} must parse to None"
    return "None/empty/garbage/non-str -> None"


def test_last_activity_picks_last_assistant() -> str:
    # records_reverse is most-recent-first (the newest record comes first).
    records_reverse = [
        {"type": "assistant", "timestamp": "2026-07-09T10:03:00Z"},  # end of last turn
        {"type": "user", "timestamp": "2026-07-09T10:02:00Z"},  # tool_result — must be ignored
        {"type": "assistant", "timestamp": "2026-07-09T10:01:00Z"},
        {"type": "user", "timestamp": "2026-07-09T10:00:00Z"},
    ]
    got = ir.last_activity_epoch(records_reverse)
    expected = ir.parse_iso_to_epoch("2026-07-09T10:03:00Z")
    assert got == expected, f"must anchor on the LAST (first-in-reverse) assistant record ({got} != {expected})"
    return "the most-recent assistant record's timestamp is the anchor (user records ignored)"


def test_last_activity_none_without_assistant() -> str:
    # First prompt of a session: only the user's prompt (and meta) exist, no assistant turn.
    records_reverse = [
        {"type": "queue-operation", "timestamp": "2026-07-09T10:00:01Z"},
        {"type": "user", "timestamp": "2026-07-09T10:00:00Z"},
    ]
    assert ir.last_activity_epoch(records_reverse) is None, "no assistant record -> None"
    assert ir.last_activity_epoch([]) is None, "empty transcript -> None"
    return "no assistant record -> None (first-prompt / empty-transcript skip)"


def test_last_activity_skips_corrupted_trailing_timestamp() -> str:
    # The most-recent assistant record (first in reverse order) has an
    # unparseable timestamp; scanning must not stop there -- it should fall
    # back to the next EARLIER assistant record that does have a valid one,
    # not return None.
    records_reverse = [
        {"type": "assistant", "timestamp": "not-a-timestamp"},
        {"type": "assistant", "timestamp": "2026-07-09T10:01:00Z"},
    ]
    got = ir.last_activity_epoch(records_reverse)
    expected = ir.parse_iso_to_epoch("2026-07-09T10:01:00Z")
    assert got == expected, f"must fall back to the nearest valid earlier timestamp ({got} != {expected})"
    return "corrupted trailing (most-recent) timestamp -> falls back to nearest valid earlier one"


def test_last_activity_epoch_consumes_lazily() -> str:
    # The whole point of dev-env#679 is that last_activity_epoch must stop
    # pulling from its generator argument as soon as it finds a match, rather
    # than requiring the caller to first materialize a full list. Prove it
    # with a hand-rolled generator that raises if pulled past the match.
    match_ts = "2026-07-09T10:03:00Z"

    def records_reverse():
        yield {"type": "assistant", "timestamp": match_ts}
        raise AssertionError("last_activity_epoch pulled past its first match -- not lazy")

    got = ir.last_activity_epoch(records_reverse())
    expected = ir.parse_iso_to_epoch(match_ts)
    assert got == expected, f"got {got}, expected {expected}"
    return "last_activity_epoch stops consuming its generator argument at the first match"


def test_compute_gap_seconds() -> str:
    assert ir.compute_gap_seconds(1000.0, 400.0) == 600.0, "gap is now - last"
    assert ir.compute_gap_seconds(1000.0, None) is None, "unknown last -> None gap"
    return "gap = now - last; None last -> None"


def test_should_refresh_boundary() -> str:
    thresh = 60 * 60  # 3600s == 60 min
    assert ir.should_refresh(thresh, thresh) is False, "exactly at threshold must NOT fire (strict >)"
    assert ir.should_refresh(thresh + 1, thresh) is True, "just over threshold fires"
    assert ir.should_refresh(thresh - 1, thresh) is False, "just under threshold does not fire"
    assert ir.should_refresh(None, thresh) is False, "None gap never fires"
    return "boundary: ==thresh -> no; >thresh -> yes; <thresh -> no; None -> no"


def test_load_threshold_configured() -> str:
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, ".claude"))
        with open(os.path.join(d, ".claude", "hook-config.json"), "w", encoding="utf-8") as f:
            json.dump({"idle_refresher_minutes": 30}, f)
        assert ir.load_threshold_minutes(d) == 30, "configured override must be honored"
    return "idle_refresher_minutes override honored (30)"


def test_load_threshold_defaults() -> str:
    # No config directory at all.
    with tempfile.TemporaryDirectory() as d:
        assert ir.load_threshold_minutes(d) == DEFAULT_MINUTES, "missing config -> default 60"
    # Config present but no key.
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, ".claude"))
        with open(os.path.join(d, ".claude", "hook-config.json"), "w", encoding="utf-8") as f:
            json.dump({"turn_threshold": 12}, f)
        assert ir.load_threshold_minutes(d) == DEFAULT_MINUTES, "absent key -> default 60"
    # Malformed JSON.
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, ".claude"))
        with open(os.path.join(d, ".claude", "hook-config.json"), "w", encoding="utf-8") as f:
            f.write("{not valid json")
        assert ir.load_threshold_minutes(d) == DEFAULT_MINUTES, "malformed JSON -> default 60"
    return "missing / absent-key / malformed all -> default 60"


def test_load_threshold_nonpositive_falls_back_to_default() -> str:
    # A configured 0 or negative value must not slip through: should_refresh's
    # strict gap > threshold check would otherwise fire on nearly every prompt.
    for bad_value in (0, -5):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, ".claude"))
            with open(os.path.join(d, ".claude", "hook-config.json"), "w", encoding="utf-8") as f:
                json.dump({"idle_refresher_minutes": bad_value}, f)
            assert ir.load_threshold_minutes(d) == DEFAULT_MINUTES, f"{bad_value} must fall back to default"
    return "configured 0 / negative idle_refresher_minutes -> falls back to default 60"


def test_is_automated_prompt() -> str:
    assert ir.is_automated_prompt("<scheduled-task>run</scheduled-task>") is True, "XML tag -> automated"
    assert ir.is_automated_prompt("   <ci-monitor-event>") is True, "leading whitespace still matches"
    assert ir.is_automated_prompt("Please continue the refactor") is False, "human prose -> not automated"
    assert ir.is_automated_prompt("") is False, "empty -> not automated"
    assert ir.is_automated_prompt("<UPPER>") is False, "uppercase tag not matched (lowercase-initial only)"
    return "XML-tagged (with leading ws) -> automated; prose/empty/UPPER -> not"


def test_humanize_gap() -> str:
    assert ir.humanize_gap(72 * 60) == "72 minutes", "under 120 min -> minutes"
    assert ir.humanize_gap(119 * 60) == "119 minutes", "119 min stays minutes"
    assert ir.humanize_gap(120 * 60) == "2 hours", "120 min -> hours"
    assert ir.humanize_gap(3 * 3600 + 5) == "3 hours", "3h+ -> hours (floored)"
    return "minutes under 120; hours at/after 120 min"


def test_refresher_context_is_cp1252_safe() -> str:
    # Claude Code pipes hook stdout as cp1252; a char outside it (an arrow, an
    # em-dash) makes the write raise and the cue vanish through the exit-0 guard.
    # Pin the injected text ASCII/cp1252-encodable so that can't regress.
    for gap in (61 * 60, 3 * 3600):
        for tokens in (None, 167_000):
            msg = ir.build_refresher_context(gap, tokens)
            msg.encode("cp1252")  # raises UnicodeEncodeError on a non-cp1252 char
            assert msg.isascii(), f"cue must be ASCII, got non-ASCII: {msg!r}"
            assert "refresher" in msg.lower(), "cue must actually mention a refresher"
    return "injected cue is ASCII / cp1252-encodable (won't vanish under cp1252 stdout)"


def _assistant(tokens, timestamp="2026-07-09T10:00:00Z", **extra):
    return {
        "type": "assistant",
        "timestamp": timestamp,
        "message": {
            "usage": {
                "input_tokens": 10,
                "cache_read_input_tokens": tokens - 15,
                "cache_creation_input_tokens": 5,
            },
        },
        **extra,
    }


def test_last_context_tokens_main_thread() -> str:
    synthetic = {"type": "assistant", "message": {"usage": {"input_tokens": 0, "cache_read_input_tokens": 0}}}
    malformed = {"type": "assistant", "message": {"usage": {"input_tokens": "12"}}}
    records_reverse = [
        {"type": "user", "message": {"content": "new prompt"}},
        synthetic,
        malformed,
        _assistant(20_000, isSidechain=True),
        _assistant(167_000),
        _assistant(150_000),
    ]
    got = ir.last_context_tokens(records_reverse)
    assert got == 167_000, got
    return "newest main-thread turn with real usage; prompt, synthetic, malformed, sidechain skipped"


def test_last_context_tokens_none() -> str:
    assert ir.last_context_tokens([]) is None, "empty"
    assert ir.last_context_tokens([{"type": "assistant", "message": "x"}, "junk"]) is None, "no usage"
    return "no assistant turn with usable usage -> None"


_COMPACT_BOUNDARY = {"type": "system", "subtype": "compact_boundary"}
_COMPACT_SUMMARY = {"type": "user", "isCompactSummary": True, "message": {"content": "summary"}}


def test_last_context_tokens_stops_at_compaction() -> str:
    idle_after_compaction = [
        {"type": "user", "message": {"content": "new prompt"}},
        _COMPACT_SUMMARY,
        _COMPACT_BOUNDARY,
        _assistant(928_000),
    ]
    assert ir.last_context_tokens(idle_after_compaction) is None, "the pre-compaction size must not be reported"
    worked_after_compaction = [_assistant(180_000), *idle_after_compaction]
    assert ir.last_context_tokens(worked_after_compaction) == 180_000, "a turn after it reports the real size"
    return "a compaction with no turn after it -> None; a turn after it -> that turn's size"


def test_context_tokens_from_path_fails_open() -> str:
    with tempfile.TemporaryDirectory() as d:
        missing = Path(d) / "gone.jsonl"
        assert ir._context_tokens_from_path(missing) is None, "a failed read must not raise"
    return "a read that raises -> None, which drops only the size sentence"


def test_refresher_context_states_size() -> str:
    msg = ir.build_refresher_context(2 * 3600, 167_000)
    assert "167,000 tokens" in msg, msg
    assert "/clear" in msg and "hand-off" in msg, msg
    return "the cue names the re-cached size and suggests /clear with a hand-off"


def test_refresher_context_without_size() -> str:
    msg = ir.build_refresher_context(2 * 3600, None)
    assert "tokens" not in msg, f"no size to state: {msg!r}"
    assert "/clear" in msg and "refresher" in msg.lower(), msg
    return "an unknown size drops only the size sentence"


def _run_hook(stdin_text):
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=stdin_text.encode("utf-8"), capture_output=True, timeout=60,
    )


def test_main_end_to_end() -> str:
    with tempfile.TemporaryDirectory() as d:
        transcript = Path(d) / "t.jsonl"
        transcript.write_text(json.dumps(_assistant(167_000)) + "\n", encoding="utf-8")
        payload = {"prompt": "back again", "cwd": d, "transcript_path": str(transcript)}
        fired = _run_hook(json.dumps(payload))
        automated = _run_hook(json.dumps(dict(payload, prompt="<scheduled-task>run</scheduled-task>")))
        garbage = _run_hook("{not json")
    assert fired.returncode == 0, fired.returncode
    assert fired.stderr == b"", fired.stderr
    output = json.loads(fired.stdout.decode("utf-8"))["hookSpecificOutput"]
    assert output["hookEventName"] == "UserPromptSubmit", output
    assert "167,000 tokens" in output["additionalContext"], output
    assert automated.returncode == 0 and automated.stdout == b"", automated.stdout
    assert garbage.returncode == 0 and garbage.stdout == b"", garbage.stdout
    return "the size reaches stdout JSON with exit 0; automated prompt and garbage stdin stay silent"


def _iso(epoch):
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def test_last_activity_anchors_on_compaction() -> str:
    # dev-env#1125: /compact re-appends older records (with their original,
    # earlier timestamps) and then writes the boundary. Reading backwards, the
    # boundary comes first; it is when the compaction ran, so it is the anchor.
    boundary_ts = "2026-10-01T17:35:59Z"
    records_reverse = [
        _COMPACT_SUMMARY,
        dict(_COMPACT_BOUNDARY, timestamp=boundary_ts),
        {"type": "assistant", "timestamp": "2026-09-30T23:59:13Z"},  # re-appended, stale
        {"type": "assistant", "timestamp": "2026-09-30T21:43:00Z"},  # re-appended, stale
        {"type": "assistant", "timestamp": "2026-10-01T16:14:23Z"},  # the real last turn
    ]
    got = ir.last_activity_epoch(iter(records_reverse))
    assert got == ir.parse_iso_to_epoch(boundary_ts), f"must anchor on the boundary, got {got}"
    # A turn after the compaction is newer than the boundary and wins.
    later = [{"type": "assistant", "timestamp": "2026-10-01T18:00:00Z"}, *records_reverse]
    assert ir.last_activity_epoch(later) == ir.parse_iso_to_epoch("2026-10-01T18:00:00Z")
    # A boundary with no parseable timestamp is skipped like any other record.
    untimed = [_COMPACT_BOUNDARY, {"type": "assistant", "timestamp": "2026-10-01T16:14:23Z"}]
    assert ir.last_activity_epoch(untimed) == ir.parse_iso_to_epoch("2026-10-01T16:14:23Z")
    return "a compact_boundary before any assistant record anchors the gap; a later turn wins"


def test_main_no_cue_right_after_compaction() -> str:
    # The issue's regression fixture, end to end: real last turn, a block of
    # older-stamped re-appended records, the boundary a minute ago, the summary.
    now = time.time()
    records = [
        _assistant(150_000, timestamp=_iso(now - 2 * 3600)),
        *[_assistant(150_000, timestamp=_iso(now - 18 * 3600 + i)) for i in range(50)],
        dict(_COMPACT_BOUNDARY, timestamp=_iso(now - 60)),
        _COMPACT_SUMMARY,
    ]
    with tempfile.TemporaryDirectory() as d:
        transcript = Path(d) / "t.jsonl"
        transcript.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        payload = {"prompt": "/review", "cwd": d, "transcript_path": str(transcript)}
        proc = _run_hook(json.dumps(payload))
    assert proc.returncode == 0, proc.returncode
    assert proc.stdout == b"", f"no idle gap right after /compact, got {proc.stdout!r}"
    return "a prompt a minute after /compact gets no cue, despite re-appended 18-hour-old records"


def test_main_cue_survives_unknown_size() -> str:
    no_usage = {"type": "assistant", "timestamp": "2026-07-09T10:00:00Z", "message": {"content": []}}
    for name, records in (
        ("no usage", [no_usage]),
        ("compacted", [_assistant(928_000), _COMPACT_BOUNDARY, _COMPACT_SUMMARY]),
    ):
        with tempfile.TemporaryDirectory() as d:
            transcript = Path(d) / "t.jsonl"
            transcript.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
            payload = {"prompt": "back again", "cwd": d, "transcript_path": str(transcript)}
            proc = _run_hook(json.dumps(payload))
        assert proc.returncode == 0, (name, proc.returncode)
        cue = json.loads(proc.stdout.decode("utf-8"))["hookSpecificOutput"]["additionalContext"]
        assert "[idle-refresher]" in cue and "/clear" in cue, (name, cue)
        assert "tokens" not in cue, (name, cue)
    return "with no usage, or a compaction just before the gap, the cue still fires without a size"


def main() -> int:
    tests = [
        ("parse ISO: Z and offset agree", test_parse_iso_z_and_offset_agree),
        ("parse ISO: microseconds + naive-as-UTC", test_parse_iso_microseconds_and_naive),
        ("parse ISO: bad input -> None", test_parse_iso_bad_input_is_none),
        ("last_activity picks last assistant", test_last_activity_picks_last_assistant),
        ("last_activity None without assistant", test_last_activity_none_without_assistant),
        ("last_activity skips corrupted trailing timestamp", test_last_activity_skips_corrupted_trailing_timestamp),
        ("last_activity_epoch consumes its generator lazily", test_last_activity_epoch_consumes_lazily),
        ("compute_gap_seconds", test_compute_gap_seconds),
        ("should_refresh boundary (strict >)", test_should_refresh_boundary),
        ("load_threshold configured override", test_load_threshold_configured),
        ("load_threshold defaults to 60", test_load_threshold_defaults),
        ("load_threshold nonpositive -> default", test_load_threshold_nonpositive_falls_back_to_default),
        ("is_automated_prompt", test_is_automated_prompt),
        ("humanize_gap minutes/hours", test_humanize_gap),
        ("refresher cue is cp1252-safe", test_refresher_context_is_cp1252_safe),
        ("last_context_tokens newest main-thread usage", test_last_context_tokens_main_thread),
        ("last_context_tokens None without usage", test_last_context_tokens_none),
        ("last_context_tokens stops at a compaction", test_last_context_tokens_stops_at_compaction),
        ("_context_tokens_from_path fails open", test_context_tokens_from_path_fails_open),
        ("refresher cue states the size", test_refresher_context_states_size),
        ("refresher cue without a size", test_refresher_context_without_size),
        ("main() end to end", test_main_end_to_end),
        ("main() cue survives an unknown size", test_main_cue_survives_unknown_size),
        ("last_activity anchors on a compaction (#1125)", test_last_activity_anchors_on_compaction),
        ("main() no cue right after /compact (#1125)", test_main_no_cue_right_after_compaction),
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
