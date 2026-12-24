#!/usr/bin/env python3
"""Tests for the wait-link calibration scorer, experiments/2026-12-waiting-link-calibration/score.py.
Required when changing that score.py, or the wait_without_link() entry point it calls in stop-waiting-link-check.py.
Run: py -3 claude/scripts/tests/test_waiting_link_score.py

Runs the real scorer on a small fixture corpus (dev-env#1651, ADR-184). Pins that a check which
flags exactly the known-bad messages meets the bar (exit 0), that one flagging everything misses
it (exit 1, too many false positives) and one flagging nothing misses it (exit 1, too few hits),
that the 2aaf6dc copy's one-argument entry point still scores, that `bad` of kind `other` is
reported apart and not scored, that a missing text is counted, not scored, and that the halves
split by id % 4. The real hook is scored on the fixture as well, so the scorer's path into it is
exercised; message texts here are synthetic.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent
sys.path.insert(0, str(HERE))

from _heartbeat_isolation import isolate_heartbeat  # noqa: E402

isolate_heartbeat()
SCORE = ROOT / "experiments" / "2026-12-waiting-link-calibration" / "score.py"
HOOK = ROOT / "claude" / "scripts" / "stop-waiting-link-check.py"
OLD = ROOT / "experiments" / "2026-12-waiting-link-calibration" / "check_at_2aaf6dc.py"

# (id, label, kind, surface, text). Ids 0-7 fall in the design half (id % 4 in {0, 1}) and the
# held-out half alike; each half gets two bad, two good and the rest not-a-wait.
ROWS = [
    (0, "bad", "session", "text", "The grouping session needs your answer."),
    (1, "bad", "pr", "text", "PRs 12 and 13 wait for your sign-off."),
    (2, "bad", "session", "text", "The child session is waiting on you."),
    (3, "bad", "switchyard", "text", "Switchyard is waiting on you for run 9f5e819a."),
    (4, "good", "session", "text", "[Grouping](#local_0123abcd-0000) needs your answer."),
    (5, "good", "pr", "text", "https://github.com/o/r/pull/3 waits for your sign-off."),
    (6, "good", "session", "text", "[Child](#local_0123abcd-0001) is waiting on you."),
    (7, "good", "terminal", "text", "Type the token in [tab](#terminal/c1)."),
    (8, "not-a-wait", "other", "text", "Nothing waits on you."),
    (9, "not-a-wait", "other", "text", "The tests pass."),
    (10, "not-a-wait", "other", "text", "No session is waiting."),
    (11, "not-a-wait", "other", "text", "Done."),
    (12, "bad", "other", "text", "The deploy waits for your approval."),
    (13, "bad", "other", "text", "Sign in on the page."),
]
FAKE = """
BAD = {bad!r}
def wait_without_link(text, surface="text"):
    return {body}
"""


def _fixture(tmp, drop=()):
    import hashlib
    corpus, texts = Path(tmp) / "corpus.jsonl", Path(tmp) / "texts.jsonl"
    with open(corpus, "w", encoding="utf-8") as c, open(texts, "w", encoding="utf-8") as t:
        for i, label, kind, surface, text in ROWS:
            h = hashlib.sha256(text.encode("utf-8")).hexdigest()
            c.write(json.dumps({"id": i, "sha256": h, "surface": surface, "label": label, "kind": kind}) + "\n")
            if i not in drop:
                t.write(json.dumps({"sha256": h, "text": text}) + "\n")
    return corpus, texts


def _fake(tmp, body):
    bad = [text for _i, label, kind, _s, text in ROWS if label == "bad" and kind != "other"]
    p = Path(tmp) / "fake_check.py"
    p.write_text(FAKE.format(bad=bad, body=body), encoding="utf-8")
    return p


def _score(hook, corpus, texts, half="all"):
    r = subprocess.run([sys.executable, str(SCORE), "--hook", str(hook), "--half", half,
                        "--corpus", str(corpus), "--texts", str(texts)],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    return r.returncode, r.stdout + r.stderr


def test_exact_check_meets_bar():
    with tempfile.TemporaryDirectory() as tmp:
        corpus, texts = _fixture(tmp)
        rc, out = _score(_fake(tmp, '"x" if text in BAD else None'), corpus, texts)
        assert rc == 0 and "hits 4/4" in out and "false positives 0/8" in out and "bar met" in out, out
        assert "bad-other: flagged 0/2" in out, out


def test_flag_everything_misses_bar():
    with tempfile.TemporaryDirectory() as tmp:
        corpus, texts = _fixture(tmp)
        rc, out = _score(_fake(tmp, '"x"'), corpus, texts)
        assert rc == 1 and "false positives 8/8" in out and "bar missed" in out, out


def test_flag_nothing_misses_bar():
    with tempfile.TemporaryDirectory() as tmp:
        corpus, texts = _fixture(tmp)
        rc, out = _score(_fake(tmp, "None"), corpus, texts)
        assert rc == 1 and "hits 0/4" in out, out


def test_halves_split_by_id():
    with tempfile.TemporaryDirectory() as tmp:
        corpus, texts = _fixture(tmp)
        hook = _fake(tmp, '"x" if text in BAD else None')
        _rc, design = _score(hook, corpus, texts, "design")
        _rc, held = _score(hook, corpus, texts, "heldout")
        assert "hits 2/2" in design and "false positives 0/4" in design, design
        assert "hits 2/2" in held and "false positives 0/4" in held, held


def test_missing_text_counted_not_scored():
    with tempfile.TemporaryDirectory() as tmp:
        corpus, texts = _fixture(tmp, drop=(0,))
        rc, out = _score(_fake(tmp, '"x" if text in BAD else None'), corpus, texts)
        assert "missing texts 1" in out and "hits 3/3" in out and rc == 0, out


def test_real_hook_and_old_copy_score():
    with tempfile.TemporaryDirectory() as tmp:
        corpus, texts = _fixture(tmp)
        rc, out = _score(HOOK, corpus, texts)
        assert rc == 0 and "hits 4/4" in out and "false positives 0/8" in out, out
        _rc, out = _score(OLD, corpus, texts)
        assert "false positives" in out and "Traceback" not in out, out


def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception as e:  # noqa: BLE001 -- report every failure, keep going
            failed += 1
            print(f"FAIL {name}: {e!r}")
    print(f"Tests: {len(tests) - failed} passed, 0 skipped, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
