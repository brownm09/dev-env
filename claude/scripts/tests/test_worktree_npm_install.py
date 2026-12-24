#!/usr/bin/env python3
"""Unit tests for worktree-npm-install.py's pre-install free-space gate and its
node_modules-truncation audit.

`worktree-npm-install.py` runs `npm ci`/`npm install` unattended in Claude-managed
worktrees. Before dev-env#364 it ran with no free-space check — an install into a
near-full C: drive could silently truncate node_modules (npm reports exit 0, yet a
native binary is partially extracted), surfacing hours later as misleading
downstream errors.

The fix extracts the gate decision into the pure `install_decision()` helper so the
threshold/laddering logic can be exercised offline (no disk, no network, no npm),
matching the repo's fixture-only test convention (test_usage_snapshot.py). The
synchronous reclamation ladder and the real install are intentionally not run —
they shell out. Only the ladder's reclaim arguments are recorded, by the fake-home
relocation case (dev-env#1113).

Truncation audit (dev-env#970, ADR-142)
---------------------------------------
The same split applies: `classify_package_dir()`, `truncation_verdict()` and
`is_staging_name()` are pure and tested exhaustively, while `scan_node_modules()`
is exercised against real temp-directory fixtures — the precedent is
test_reclaim_worktree_disk.py, which builds a whole fake worktree the same way.

Several thresholds here are calibration constants rather than round numbers, so the
cases that pin them cite the measured figure they came from (48 real node_modules
trees, 2026-08-27). A test that merely re-asserted `0.50 == 0.50` would not notice
the thing worth noticing: that the worst confirmed-benign ratio observed was 15.0%,
and a future edit narrowing the margin toward it is the regression.

`test_benign_ceiling_is_not_sourced_from_a_known_bad_tree` guards a defect that was
real, not hypothetical: the first draft of ADR-142 set that ceiling to 0.213, which
was the *known-bad* reference tree's (empty + partial) / total. A known-good
reference taken from a known-bad measurement is precisely the contamination
ADR-115's calibration rule exists to prevent — in an ADR that cites ADR-115.

`_audit_existing_tree()` itself is not unit-tested — it shells out to `npm ci` and
writes sentinels under the real ~/.claude/scratch, the two things this suite's
convention keeps out. Its decision logic lives entirely in the pure helpers above,
and its live behaviour was verified end-to-end against known-good and known-bad
trees before merge (see ADR-142).

Usage:
    py -3 claude/scripts/tests/test_worktree_npm_install.py

Exit 0 = all pass.
"""

import importlib.util
import json
import os
import shutil
from _throwaway_repo import _rmtree  # clears read-only git files (dev-env#1749)
import subprocess
import sys
import tempfile
import time
from unittest import mock
from pathlib import Path

# tests/ -> scripts/ -> claude/ -> repo root
REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "claude" / "scripts" / "worktree-npm-install.py"

# The script imports _winsubp (a sibling in scripts/); make it resolvable.
sys.path.insert(0, str(SCRIPT.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _heartbeat_isolation import isolate_heartbeat  # noqa: E402

isolate_heartbeat()

# Hyphenated filename — import by path rather than `import`.
_spec = importlib.util.spec_from_file_location("worktree_npm_install", SCRIPT)
assert _spec and _spec.loader, f"cannot load module spec from {SCRIPT}"
wni = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wni)  # safe: main() is guarded by __main__
install_decision = wni.install_decision
classify_package_dir = wni.classify_package_dir
truncation_verdict = wni.truncation_verdict
is_staging_name = wni.is_staging_name
scan_node_modules = wni.scan_node_modules
audit_sentinel_key = wni.audit_sentinel_key
acquire_install_lock = wni.acquire_install_lock
release_install_lock = wni.release_install_lock

INSTALL_FLOOR = wni.INSTALL_FLOOR_GB  # 10.0
HARD_FLOOR = wni.HARD_FLOOR_GB        # 5.0
RATIO_FLOOR = wni.EMPTY_SHELL_RATIO_FLOOR  # 0.50

# Sourced from the module, never restated here — a second copy of a calibration
# constant is a second thing to drift. The worst *confirmed-benign* empty-shell ratio
# across the 48-tree corpus (2026-08-27): confident-mcnulty-ad4e52, 50 of 334 empty
# with zero partials, all optional platform deps npm skipped.
MEASURED_BENIGN_CEILING = wni.EMPTY_SHELL_BENIGN_CEILING  # 0.150

# The margin the ADR, README, docs/REFERENCE.md and docs/TESTING.md all state in
# prose. Asserted below so prose and code cannot drift apart silently.
DOCUMENTED_MARGIN = 3.3


class _Skip(Exception):
    """Raised by a test that cannot run here — reported and counted as a skip.

    A degraded run must not be indistinguishable from a full one: the repo's own
    Test Integrity Policy (Rule 2) requires skipped counts to be visible, and this
    file's summary line previously hardcoded `0 skipped`.
    """


class _Tree:
    """A throwaway node_modules fixture. Used as a context manager."""

    def __init__(self):
        self._tmp = None
        self.root = None

    def __enter__(self):
        self._tmp = tempfile.mkdtemp(prefix="wni_nm_")
        self.root = Path(self._tmp) / "node_modules"
        self.root.mkdir(parents=True)
        return self

    def __exit__(self, *_exc):
        _rmtree(self._tmp, ignore_errors=True)
        return False

    def package(self, name, *, package_json=True, contents=False):
        """Create a package dir: healthy, an empty shell, or a partial extraction."""
        d = self.root / name
        d.mkdir(parents=True, exist_ok=True)
        if package_json:
            (d / "package.json").write_text('{"name":"x"}', encoding="utf-8")
        if contents:
            (d / "lib").mkdir(exist_ok=True)
        return d

    def bare(self, name):
        """Create a non-package entry (npm bookkeeping, a stray file)."""
        d = self.root / name
        d.mkdir(parents=True, exist_ok=True)
        return d


def test_ample_space_proceeds() -> str:
    assert install_decision(50.0) == "proceed", "50 GB free must proceed"
    return "50 GB free -> proceed (today's behavior, no reclaim)"


def test_install_floor_boundary_is_proceed() -> str:
    # >= INSTALL_FLOOR proceeds (boundary inclusive); just under triggers reclaim.
    assert install_decision(INSTALL_FLOOR) == "proceed", "exactly the floor proceeds"
    assert install_decision(INSTALL_FLOOR - 0.1) == "reclaim-first", "just under -> reclaim"
    return f"free == {INSTALL_FLOOR:.0f} GB -> proceed; {INSTALL_FLOOR - 0.1:.1f} GB -> reclaim-first"


def test_low_space_reclaims_first() -> str:
    assert install_decision(8.0) == "reclaim-first", "8 GB free must reclaim before deciding"
    return "8 GB free, no reclaim figure yet -> reclaim-first"


def test_reclaim_recovered_proceeds() -> str:
    # Started low, ladder recovered to >= HARD_FLOOR -> proceed.
    assert install_decision(8.0, HARD_FLOOR + 1.0) == "proceed", "recovered above hard floor -> proceed"
    return f"8 GB -> reclaimed to {HARD_FLOOR + 1.0:.0f} GB -> proceed"


def test_hard_floor_boundary_proceeds() -> str:
    # Exactly the hard floor after reclaim is acceptable (>=, not >).
    assert install_decision(8.0, HARD_FLOOR) == "proceed", "exactly the hard floor proceeds"
    return f"reclaimed to exactly {HARD_FLOOR:.0f} GB -> proceed (boundary inclusive)"


def test_still_low_after_reclaim_aborts() -> str:
    # Ladder ran but space is still below the hard floor -> refuse the install.
    assert install_decision(8.0, HARD_FLOOR - 0.1) == "abort", "still below hard floor -> abort"
    return f"reclaimed to {HARD_FLOOR - 0.1:.1f} GB (< {HARD_FLOOR:.0f}) -> abort (refuse, do not truncate)"


def test_classify_covers_the_four_shapes() -> str:
    # A workspace link is classified before anything else is even looked at: it points
    # into the repo, so its contents say nothing about whether the install completed.
    assert classify_package_dir(True, False, True) == "link", "link wins over everything"
    assert classify_package_dir(True, True, False) == "link", "link wins over everything"
    assert classify_package_dir(False, True, False) == "ok", "has package.json -> ok"
    assert classify_package_dir(False, False, True) == "empty-shell", "nothing there"
    assert classify_package_dir(False, False, False) == "partial", "something, but no manifest"
    return "link / ok / empty-shell / partial all distinguished"


def test_partial_drives_repair() -> str:
    # One partial is enough — this is the signal with a measured 0/38 false-positive
    # rate, so it does not need corroboration from the ratio.
    assert truncation_verdict(300, 0, 1) == "repair", "a single partial must repair"
    assert truncation_verdict(300, 299, 1) == "repair", "partial outranks the ratio arm"
    return "partial >= 1 -> repair, regardless of the empty-shell ratio"


def test_measured_benign_ceiling_stays_ok() -> str:
    # The regression this pins is a future edit sliding RATIO_FLOOR down toward the
    # worst benign tree actually observed, not the arithmetic of the comparison.
    checked = 1000
    empties = int(MEASURED_BENIGN_CEILING * checked)
    assert truncation_verdict(checked, empties, 0) == "ok", (
        f"the measured benign ceiling ({MEASURED_BENIGN_CEILING:.1%}) must not fire; "
        f"RATIO_FLOOR is {RATIO_FLOOR:.2f}"
    )
    margin = RATIO_FLOOR / MEASURED_BENIGN_CEILING
    # Asserted, not merely printed: five documents state this multiplier in prose,
    # and without this the floor could be lowered to 0.30 with the suite still green
    # while every one of them kept claiming 3.3x.
    assert abs(margin - DOCUMENTED_MARGIN) < 0.05, (
        f"floor/ceiling margin is {margin:.2f}x but the docs state "
        f"{DOCUMENTED_MARGIN}x — update both, or neither"
    )
    return (
        f"{MEASURED_BENIGN_CEILING:.1%} empty (optional platform deps) -> ok; "
        f"floor {RATIO_FLOOR:.2f} keeps the documented {margin:.1f}x margin"
    )


def test_benign_ceiling_is_not_sourced_from_a_known_bad_tree() -> str:
    # This is a regression test for a defect in the ADR, not in the code. The first
    # draft set the ceiling to 0.213 — which was reverent-kowalevski-79b384's
    # (empty + partial) / total. That tree is the corpus's *known-bad* reference, so
    # the "known-good" ceiling was contaminated by a known-bad measurement, the exact
    # failure ADR-115's calibration rule exists to prevent, in an ADR citing ADR-115.
    # The true benign ceiling is confident-mcnulty-ad4e52's 50/334 = 0.150.
    assert abs(MEASURED_BENIGN_CEILING - 0.150) < 0.001, (
        f"benign ceiling is {MEASURED_BENIGN_CEILING}; expected 0.150 measured from a "
        "tree with zero partials. A ceiling taken from a tree that also had partials "
        "is a known-bad measurement wearing a known-good label."
    )
    # A tree with partials cannot supply a benign ceiling, by construction.
    assert truncation_verdict(334, 50, 21) == "repair", (
        "reverent-kowalevski's shape (50 empty, 21 partial) must classify as known-bad"
    )
    return "ceiling 0.150 from a zero-partial tree; the 0.213 known-bad shape verdicts repair"


def test_staging_outranks_every_other_signal() -> str:
    # The most consequential branch in the audit: a live install must never be read
    # as damage and reinstalled over. It outranks PARTIAL, which is otherwise the
    # only signal permitted to trigger the destructive arm.
    assert truncation_verdict(300, 0, 50, 1) == "defer", "staging must outrank partial"
    assert truncation_verdict(0, 0, 0, 1) == "defer", "staging must outrank the empty-tree arm"
    assert truncation_verdict(300, 300, 0, 1) == "defer", "staging must outrank the ratio arm"
    assert truncation_verdict(300, 0, 50, 0) == "repair", "no staging -> partial decides"
    return "staging > partial > empty-tree > ratio; a live install is never repaired over"


def test_empty_shell_ratio_boundary_advises() -> str:
    # >= the floor, not >, matching install_decision()'s inclusive-boundary style.
    assert truncation_verdict(100, int(RATIO_FLOOR * 100), 0) == "advise", "at the floor -> advise"
    assert truncation_verdict(100, int(RATIO_FLOOR * 100) - 1, 0) == "ok", "just under -> ok"
    return f"empty ratio == {RATIO_FLOOR:.2f} -> advise; one package under -> ok"


def test_ratio_arm_never_repairs() -> str:
    # The whole point of the split: an uncalibrated signal diagnoses, it never runs a
    # destructive reinstall. A 100%-empty tree with no partials still only advises.
    assert truncation_verdict(500, 500, 0) == "advise", "100% empty must advise, not repair"
    return "100% empty shells with no partial -> advise (uncalibrated arm cannot repair)"


def test_empty_tree_advises_without_dividing_by_zero() -> str:
    assert truncation_verdict(0, 0, 0) == "advise", "no packages at all is suspicious"
    return "checked == 0 -> advise (and no ZeroDivisionError)"


def test_staging_names_are_recognized() -> str:
    # Observed live on 2026-08-27 mid-install: `.core-YZEumUMX`, `.schematics-cli-SI9Wl1c1`.
    assert is_staging_name(".core-YZEumUMX"), "npm's observed staging shape"
    for benign in (".bin", ".cache", ".prisma", ".vite", ".vite-temp", ".package-lock.json"):
        assert not is_staging_name(benign), f"{benign} is npm bookkeeping, not staging"
    assert not is_staging_name("react"), "a real package is never staging"
    return "npm bookkeeping allowlisted; everything else dot-prefixed reads as staging"


def test_unknown_staging_shape_fails_toward_suppression() -> str:
    # The allowlist replaced a `-[A-Za-z0-9_-]{8}$` regex generalized from three
    # samples on one npm version. Under that regex a staging name of a different
    # length or alphabet would classify as PARTIAL — i.e. an npm change would point
    # the *destructive* arm at live installs. The allowlist inverts that: anything
    # unrecognized defers instead.
    for hypothetical in (".core-ABC", ".core-VeryLongSuffix12345", ".core+b64=="):
        assert is_staging_name(hypothetical), (
            f"{hypothetical} must read as staging — an unrecognized dot-entry has to "
            "fail toward suppression, never toward a reinstall over a live install"
        )
    return "an npm staging-name change defers rather than triggering the destructive arm"


def test_sentinel_key_without_session_id_is_date_bounded() -> str:
    # A bare shared constant would make every session-id-less session collide, so the
    # 30-day sweep would turn "once per session" into "once per month" for that
    # worktree. A unique fallback has the opposite failure — a full scan per prompt.
    key = audit_sentinel_key("C:/repo/.claude/worktrees/x", "")
    assert time.strftime("%Y%m%d") in key, f"no date in the fallback key: {key}"
    assert key != audit_sentinel_key("C:/repo/.claude/worktrees/y", ""), (
        "two different worktrees must not share a sentinel key"
    )
    assert audit_sentinel_key("C:/repo/x", "sess-a") != audit_sentinel_key("C:/repo/x", "sess-b"), (
        "two sessions in one worktree must not share a sentinel key"
    )
    return "no session_id -> date-bounded key; distinct per worktree and per session"


def test_install_lock_is_mutually_exclusive() -> str:
    # `npm ci` deletes node_modules before rebuilding, so without this lock a prompt
    # landing mid-repair takes main()'s absent-tree branch and starts a *second*
    # concurrent install in the same directory.
    with tempfile.TemporaryDirectory() as scratch_dir:
        scratch = Path(scratch_dir)
        wt = Path("C:/repo/.claude/worktrees/demo")
        assert acquire_install_lock(wt, scratch=scratch), "first claim must succeed"
        assert not acquire_install_lock(wt, scratch=scratch), "second claim must be refused"
        other = Path("C:/repo/.claude/worktrees/other")
        assert acquire_install_lock(other, scratch=scratch), "a different worktree is independent"
        release_install_lock(wt, scratch=scratch)
        assert acquire_install_lock(wt, scratch=scratch), "claim must succeed after release"
    return "one install per worktree; independent across worktrees; reclaimable after release"


def test_install_lock_reclaims_a_stale_lock() -> str:
    # A hook killed mid-install cannot release its own lock, so an unreclaimable lock
    # would disable installs in that worktree permanently.
    with tempfile.TemporaryDirectory() as scratch_dir:
        scratch = Path(scratch_dir)
        wt = Path("C:/repo/.claude/worktrees/demo")
        assert acquire_install_lock(wt, scratch=scratch), "first claim must succeed"
        lock = next(scratch.glob(wni.INSTALL_LOCK_PREFIX + "*.flag"))
        stale = time.time() - (wni.INSTALL_LOCK_STALE_SECONDS + 60)
        os.utime(lock, (stale, stale))
        assert acquire_install_lock(wt, scratch=scratch), "a stale lock must be reclaimed"
    return f"a lock older than {wni.INSTALL_LOCK_STALE_SECONDS}s is reclaimed, not honoured forever"


def test_install_timeout_is_inside_the_stale_window() -> str:
    # A lock older than the stale window is reclaimed. If an install could outlive
    # it, a second install could start over a live one (dev-env#1072).
    # The lock is held through the reclaim ladder, npm and the kill, not npm alone.
    total = (wni.RECLAIM_TIER1_SECONDS + wni.RECLAIM_TIER2_SECONDS
             + wni.INSTALL_TIMEOUT_SECONDS + wni.KILL_SECONDS)
    assert wni.LOCK_HOLD_MAX_SECONDS == total, "the hold bound must count every stage"
    assert wni.LOCK_HOLD_MAX_SECONDS < wni.INSTALL_LOCK_STALE_SECONDS, (
        f"the longest hold {wni.LOCK_HOLD_MAX_SECONDS}s must be below the lock's "
        f"stale window {wni.INSTALL_LOCK_STALE_SECONDS}s"
    )
    return f"reclaim + npm + kill ({wni.LOCK_HOLD_MAX_SECONDS}s) ends before the lock goes stale"


def test_sweep_removes_only_stale_locks() -> str:
    with tempfile.TemporaryDirectory() as scratch_dir:
        scratch = Path(scratch_dir)
        live = Path("C:/repo/.claude/worktrees/live")
        dead = Path("C:/repo/.claude/worktrees/dead")
        assert acquire_install_lock(live, scratch=scratch)
        assert acquire_install_lock(dead, scratch=scratch)
        dead_lock = wni._scratch_marker(
            wni.INSTALL_LOCK_PREFIX, wni._worktree_digest(str(dead)), scratch
        )
        stale = time.time() - (wni.INSTALL_LOCK_STALE_SECONDS + 60)
        os.utime(dead_lock, (stale, stale))
        removed = wni.sweep_stale_install_locks(scratch=scratch)
        assert removed == 1, f"expected 1 stale lock removed, got {removed}"
        assert not dead_lock.exists(), "the stale lock must be gone"
        assert wni.install_running(live, scratch=scratch), "the live lock must survive"
    return "stale locks are deleted; a live install's lock is kept"


def test_install_notice_tracks_install_state() -> str:
    with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as scratch_dir:
        scratch = Path(scratch_dir)
        wt = Path(root)
        absent = wni.install_notice(wt, scratch=scratch)
        assert absent and "absent" in absent, "no node_modules -> wait notice"
        (wt / "node_modules").mkdir()
        assert wni.install_notice(wt, scratch=scratch) is None, (
            "node_modules present and no install running -> silent"
        )
        assert acquire_install_lock(wt, scratch=scratch)
        running = wni.install_notice(wt, scratch=scratch)
        assert running and "installing" in running, "install running -> wait notice"
        assert f"--wait {wt.as_posix()}" in running, "the notice must give the --wait command"
        lock = wni._scratch_marker(wni.INSTALL_LOCK_PREFIX, wni._worktree_digest(str(wt)), scratch)
        stale = time.time() - (wni.INSTALL_LOCK_STALE_SECONDS + 60)
        os.utime(lock, (stale, stale))
        assert wni.install_notice(wt, scratch=scratch) is None, "a stale lock is not a running install"
    return "notice while absent or installing; silent once installed or the lock is stale"


def test_run_bounded_reports_exit_code() -> str:
    with tempfile.TemporaryDirectory() as d:
        log = Path(d) / "out.log"
        code, elapsed = wni.run_bounded('py -3 -c "print(42); raise SystemExit(3)"', d, log, 60)
        assert code == 3, f"expected exit 3, got {code}"
        assert "42" in log.read_text(encoding="utf-8"), "output must reach the log file"
        assert elapsed >= 0
    return "exit code returned; output captured to the log file, not a pipe"


def test_run_bounded_kills_the_whole_tree() -> str:
    # dev-env#1072 point 4: killing only cmd.exe left npm's node processes running.
    if os.name != "nt":
        raise _Skip("taskkill /T is Windows-only")
    with tempfile.TemporaryDirectory() as d:
        pid_file = Path(d) / "pid.txt"
        child = (
            'py -3 -c "import os,time,pathlib; '
            f"pathlib.Path(r'{pid_file}').write_text(str(os.getpid())); time.sleep(120)\""
        )
        # 20 s, not 5: on a loaded host the launcher and interpreter can take several
        # seconds to start, and the child must have written its PID before the kill.
        code, elapsed = wni.run_bounded(child, d, Path(d) / "out.log", 20)
        assert code is None, f"a timed-out run must report None, got {code}"
        assert elapsed < 80, f"the kill must not wait out the child ({elapsed:.0f}s)"
        assert pid_file.exists(), "the child never started inside 20 s; the host is too loaded to test the kill"
        pid = pid_file.read_text().strip()
        alive = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True
        ).stdout
        assert pid not in alive, f"grandchild {pid} survived the timeout kill"
    return "a timeout kills the shell and the process it started"


def test_install_entries_are_async_and_notices_are_not() -> str:
    import json as _json
    settings = _json.loads(
        (REPO_ROOT / "claude" / "settings.shared.json").read_text(encoding="utf-8")
    )
    seen = {}
    for event, groups in settings["hooks"].items():
        for group in groups:
            for h in group["hooks"]:
                # A script is wired as its own command, or as one handler of a
                # hook-dispatch.py command (dev-env#1179), which runs it in that entry.
                args = h.get("command", "").split()
                for script in ("worktree-npm-install.py", "worktree-npm-notice.py"):
                    if any(arg.endswith("/" + script) for arg in args):
                        seen[(event, script)] = bool(h.get("async"))
    for event in ("SessionStart", "UserPromptSubmit"):
        assert seen.get((event, "worktree-npm-install.py")) is True, (
            f"{event}: the install entry must be async"
        )
        assert seen.get((event, "worktree-npm-notice.py")) is False, (
            f"{event}: the notice entry must be synchronous, or its context arrives a turn late"
        )
    return "install async on SessionStart and UserPromptSubmit; notice synchronous on both"


def test_lock_held_by_a_dead_process_is_not_live() -> str:
    # A session closed mid-install leaves its lock behind; the PID inside it lets the
    # next session see that at once instead of waiting out the stale window.
    with tempfile.TemporaryDirectory() as scratch_dir:
        scratch = Path(scratch_dir)
        wt = Path("C:/repo/.claude/worktrees/demo")
        assert acquire_install_lock(wt, scratch=scratch)
        assert wni.install_running(wt, scratch=scratch), "our own live PID holds the lock"
        finished = subprocess.Popen([sys.executable, "-c", "pass"])
        finished.wait()
        lock = wni._scratch_marker(wni.INSTALL_LOCK_PREFIX, wni._worktree_digest(str(wt)), scratch)
        lock.write_text(f"{finished.pid} 0\n", encoding="utf-8")
        assert not wni.install_running(wt, scratch=scratch), "a dead holder's lock is not live"
        assert acquire_install_lock(wt, scratch=scratch), "a dead holder's lock can be taken over"
        lock.write_text("", encoding="utf-8")
        assert wni.install_running(wt, scratch=scratch), (
            "an empty lock younger than the write grace is being written: it holds"
        )
        old = time.time() - (wni.LOCK_WRITE_GRACE_SECONDS + 5)
        os.utime(lock, (old, old))
        assert not wni.install_running(wt, scratch=scratch), (
            "an older PID-less lock was left by the pre-#1072 hook, whose installs were all killed"
        )
        # A reused PID: a live process whose start time doesn't match the recorded one.
        lock.write_text(f"{os.getpid()} 12345\n", encoding="utf-8")
        if os.name == "nt":
            assert not wni.install_running(wt, scratch=scratch), (
                "a live process with a different start time is a reused PID, not the holder"
            )
    return "a dead holder, a reused PID or an old PID-less lock does not hold the worktree"


def test_eligible_worktree_shape() -> str:
    with tempfile.TemporaryDirectory() as root:
        wt = Path(root) / ".claude" / "worktrees" / "x"
        wt.mkdir(parents=True)
        assert not wni.is_eligible_worktree(wt), "no package.json -> not eligible"
        (wt / "package.json").write_text("{}", encoding="utf-8")
        assert wni.is_eligible_worktree(wt), "a worktree of an npm repo is eligible"
        plain = Path(root) / "repo"
        plain.mkdir()
        (plain / "package.json").write_text("{}", encoding="utf-8")
        assert not wni.is_eligible_worktree(plain), "a checkout outside .claude/worktrees is not"
    return "only .claude/worktrees/<name> of an npm repo"


def test_messages_print_as_one_json_object() -> str:
    import io
    import json as _json
    wni._MESSAGES.clear()
    wni._emit("first")
    wni._emit("second")
    buf = io.StringIO()
    with mock.patch.object(sys, "stdout", buf):
        wni._flush_messages()
    wni._MESSAGES.clear()
    lines = [l for l in buf.getvalue().splitlines() if l.strip()]
    assert len(lines) == 1, f"expected one JSON line, got {len(lines)}"
    assert _json.loads(lines[0])["systemMessage"] == "first\nsecond"
    return "several messages reach Claude Code as a single JSON object"


def test_lock_race_between_processes_has_one_winner() -> str:
    # SessionStart and UserPromptSubmit start the install moments apart (dev-env#1072),
    # so the lock must be exclusive across processes, not just within one. Every
    # child holds until the parent has all four results, so a child that starts late
    # still races a live winner rather than finding its lock dead.
    with tempfile.TemporaryDirectory() as scratch_dir:
        release = Path(scratch_dir) / "release.txt"
        go = time.time() + 5
        child = (
            "import importlib.util, sys, time\n"
            f"sys.path.insert(0, r'{SCRIPT.parent}')\n"
            "import _npm_install_state as m\n"
            "from pathlib import Path\n"
            f"time.sleep(max(0, {go} - time.time()))\n"
            "won = m.acquire_install_lock(Path('C:/repo/.claude/worktrees/race'),"
            f" scratch=Path(r'{scratch_dir}'))\n"
            "print('WON' if won else 'LOST', flush=True)\n"
            "end = time.time() + 120\n"
            f"while not Path(r'{release}').exists() and time.time() < end:\n"
            "    time.sleep(0.1)\n"
        )
        procs = [
            subprocess.Popen([sys.executable, "-c", child], stdout=subprocess.PIPE, text=True)
            for _ in range(4)
        ]
        results = [p.stdout.readline().strip() for p in procs]
        release.write_text("go", encoding="utf-8")
        for p in procs:
            p.communicate(timeout=60)
    assert results.count("WON") == 1, f"exactly one process must win the lock, got {results}"
    return "four processes race for one worktree's lock; exactly one wins"


def test_release_only_by_the_owner() -> str:
    with tempfile.TemporaryDirectory() as scratch_dir:
        scratch = Path(scratch_dir)
        wt = Path("C:/repo/.claude/worktrees/demo")
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            lock = wni._lock_path(wt, scratch)
            lock.write_text(wni._holder_line(other.pid), encoding="utf-8")
            release_install_lock(wt, scratch=scratch)
            assert lock.exists(), "another process's lock must not be deleted"
            assert wni.install_running(wt, scratch=scratch), "the other install still holds"
        finally:
            other.kill()
            other.wait()
    return "release leaves a lock this process doesn't own"


def test_install_shell_keeps_the_lock_live() -> str:
    # The hook process can die (session closed) while npm keeps running; the install
    # shell's own holder line keeps the lock live until npm ends.
    with tempfile.TemporaryDirectory() as scratch_dir:
        scratch = Path(scratch_dir)
        wt = Path("C:/repo/.claude/worktrees/demo")
        finished = subprocess.Popen([sys.executable, "-c", "pass"])
        finished.wait()
        shell = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            lock = wni._lock_path(wt, scratch)
            lock.write_text(f"{finished.pid} 0\n", encoding="utf-8")
            assert not wni.install_running(wt, scratch=scratch)
            wni.add_lock_holder(wt, shell.pid, scratch=scratch)
            assert wni.install_running(wt, scratch=scratch), "a live install shell holds the lock"
        finally:
            shell.kill()
            shell.wait()
        assert not wni.install_running(wt, scratch=scratch), "once npm ends, the lock is free"
    return "the lock stays live while the install shell runs, even after the hook dies"


def test_lock_key_survives_path_spelling() -> str:
    # The hook keys the lock on the payload cwd; reclaim-worktree-disk.py looks it up
    # with git's resolved path. Different slashes or case must find the same lock.
    with tempfile.TemporaryDirectory() as scratch_dir, tempfile.TemporaryDirectory() as root:
        scratch = Path(scratch_dir)
        wt = Path(root) / "Wt"
        wt.mkdir()
        assert acquire_install_lock(wt, scratch=scratch)
        other_spelling = Path(str(wt.resolve()).replace("/", "\\"))
        assert wni.install_running(other_spelling, scratch=scratch), "backslashes, resolved"
        if os.name == "nt":
            assert wni.install_running(Path(str(wt).upper()), scratch=scratch), "case-folded on Windows"
    return "one worktree, one lock key, however its path is spelled"


def _write_result(wt: Path, scratch: Path, age: float = 0, **fields) -> None:
    data = {"ok": False, "kind": "refused", "empty": False, "text": "",
            "at": time.time() - age, "inputs": wni._state._inputs(wt), "reported": False}
    data.update(fields)
    wni._result_path(wt, scratch).write_text(json.dumps(data), encoding="utf-8")


def test_notice_after_a_failed_or_empty_install() -> str:
    # dev-env#1072 review: the notice must not say an install is starting forever
    # when the last one was refused, failed, or made no node_modules.
    with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as scratch_dir:
        scratch = Path(scratch_dir)
        wt = Path(root)
        (wt / "package-lock.json").write_text("{}", encoding="utf-8")
        _write_result(wt, scratch, text="`npm ci` was refused: too little free disk space")
        first = wni.install_notice(wt, scratch=scratch)
        assert first and "refused" in first and "didn't complete" in first, first
        assert f"{wni.HARD_FLOOR_GB:.0f} GB" in first, "a refusal says how much space is needed"
        assert "or `npm install`" not in first, "only the command this worktree needs"
        assert wni.install_held_back(wt, scratch=scratch), "no retry inside the window"
        assert wni.install_notice(wt, scratch=scratch) is None, "a failure is reported once"
        kept = wni.read_install_result(wt, scratch)
        assert kept["reported"] and abs(kept["at"] - time.time()) < 60, (
            "reporting must not move the failure time, or each report restarts the hold"
        )
        _write_result(wt, scratch, age=wni.FAILED_RETRY_SECONDS + 60, reported=True)
        assert not wni.install_held_back(wt, scratch=scratch), "the window ends"
        retry = wni.install_notice(wt, scratch=scratch)
        assert retry and "starting now" in retry, "after the window the install retries"
        _write_result(wt, scratch, ok=True, kind="ok", empty=True, text="`npm ci` finished in 1 s")
        assert wni.install_notice(wt, scratch=scratch) is None, "nothing to install -> quiet"
        assert wni.install_held_back(wt, scratch=scratch), "and no install reruns"
        later = time.time() + 5
        os.utime(wt / "package-lock.json", (later, later))
        assert not wni.install_held_back(wt, scratch=scratch), "new dependencies end the hold"
        assert "starting now" in (wni.install_notice(wt, scratch=scratch) or ""), (
            "and the notice says an install is starting"
        )
    return "failure reported once, held an hour from when it happened; no-dependency hold ends when the inputs change"


def test_notice_warns_before_a_repair() -> str:
    # The async audit can start a repair `npm ci` while Claude acts on this turn, so
    # the synchronous notice warns when this session's audit will find a truncation.
    with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as scratch_dir:
        wt = Path(root)
        (wt / "package-lock.json").write_text("{}", encoding="utf-8")
        nm = wt / "node_modules"
        (nm / "react").mkdir(parents=True)
        (nm / "react" / "package.json").write_text("{}", encoding="utf-8")
        (nm / "zod").mkdir()
        (nm / "zod" / "index.js").write_text("x", encoding="utf-8")   # partial
        with mock.patch.object(wni._hookutil, "SCRATCH", Path(scratch_dir)):
            text = wni.install_notice(wt, "sess-1")
            assert text and "truncated" in text and "--wait" in text, text
            wni._hookutil.sentinel_path(
                wni.AUDIT_SENTINEL_PREFIX, wni.audit_sentinel_key(str(wt), "sess-1")
            ).write_text("", encoding="utf-8")
            assert wni.install_notice(wt, "sess-1") is None, "once the audit ran, no rescan"
            (nm / "zod" / "package.json").write_text("{}", encoding="utf-8")
            assert wni.install_notice(wt, "sess-2") is None, "a healthy tree -> silent"
    return "a pending repair is announced before Claude acts; silent once audited or healthy"


def test_wait_command_is_shell_safe() -> str:
    cmd = wni._wait_command(Path("C:/x/.claude/worktrees/a$(touch pwned)`id`"))
    assert "'C:/x/.claude/worktrees/a$(touch pwned)`id`'" in cmd, cmd
    return "a path with $() or backticks is single-quoted in the --wait command"


def test_wait_mode_returns_when_the_install_ends() -> str:
    import threading
    with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as scratch_dir:
        scratch = Path(scratch_dir)
        wt = Path(root)
        line = wni.wait_for_install(wt, scratch=scratch, poll=0.1, start_window=0.3)
        assert "no install ran" in line, line
        assert acquire_install_lock(wt, scratch=scratch)

        def finish() -> None:
            try:
                time.sleep(1)
                (wt / "node_modules").mkdir()
                wni._record_result(wt, True, "ok", "`npm ci` finished in 1 s", scratch=scratch)
            finally:
                release_install_lock(wt, scratch=scratch)

        t = threading.Thread(target=finish)
        start = time.monotonic()
        t.start()
        line = wni.wait_for_install(wt, scratch=scratch, poll=0.1, start_window=0.3)
        t.join()
        assert time.monotonic() - start >= 0.9, "it must wait while the lock is held"
        assert "node_modules is ready" in line, line
        shutil.rmtree(wt / "node_modules")
        _write_result(wt, scratch, kind="failed", text="`npm ci` failed (exit 1)")
        line = wni.wait_for_install(wt, scratch=scratch, poll=0.1, start_window=0.3)
        assert "didn't complete" in line and "exit 1" in line, line
        _write_result(wt, scratch, age=120, kind="failed", text="`npm ci` failed (exit 1)")
        (wt / "node_modules").mkdir()
        line = wni.wait_for_install(wt, scratch=scratch, poll=0.1, start_window=0.3)
        assert "node_modules is ready" in line, "a tree rebuilt after the failure is not called broken"
    return "--wait returns when the lock is released; reports ready, failed, or nothing ran"


def test_wait_cli_survives_a_cp1252_console() -> str:
    # The Bash tool reads --wait's line through a cp1252 pipe here. A recorded text
    # with a character cp1252 lacks must not crash it into a traceback.
    with tempfile.TemporaryDirectory() as home:
        wt = Path(home) / "wt"
        (wt / "node_modules").mkdir(parents=True)
        scratch = Path(home) / ".claude" / "scratch"
        scratch.mkdir(parents=True)
        data = {"ok": False, "kind": "failed", "empty": False, "text": "npm → failed ☃",
                "at": time.time() + 3600, "inputs": [None, None], "reported": True}
        wni._result_path(wt, scratch).write_text(json.dumps(data), encoding="utf-8")
        env = dict(os.environ, USERPROFILE=home, HOME=home, PYTHONIOENCODING="cp1252")
        out = subprocess.run(
            [sys.executable, str(SCRIPT), "--wait", str(wt)], capture_output=True,
            env=env, timeout=60,
        )
    assert out.returncode == 0, out.stderr.decode("cp1252", "replace")
    assert b"Traceback" not in out.stderr, out.stderr.decode("cp1252", "replace")
    assert b"didn't complete" in out.stdout, out.stdout
    return "--wait prints its line on a cp1252 console, replacing what it can't encode"


def _hook_run(script: Path, payload) -> "subprocess.CompletedProcess":
    return subprocess.run(
        [sys.executable, str(script)], input=json.dumps(payload),
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )


def test_notice_hook_emits_for_both_events() -> str:
    notice = SCRIPT.parent / "worktree-npm-notice.py"
    with tempfile.TemporaryDirectory() as root:
        wt = Path(root) / ".claude" / "worktrees" / "n1072"
        wt.mkdir(parents=True)
        (wt / "package.json").write_text("{}", encoding="utf-8")
        for event in ("SessionStart", "UserPromptSubmit"):
            out = _hook_run(notice, {"hook_event_name": event, "cwd": str(wt)})
            assert out.returncode == 0, f"{event}: exit {out.returncode}: {out.stderr}"
            data = json.loads(out.stdout)
            spec = data.get("hookSpecificOutput", {})
            assert spec.get("hookEventName") == event, f"{event}: wrong event in {data}"
            assert "absent" in spec.get("additionalContext", ""), f"{event}: {data}"
        (wt / "node_modules").mkdir()
        out = _hook_run(notice, {"hook_event_name": "UserPromptSubmit", "cwd": str(wt)})
        assert out.returncode == 0 and not out.stdout.strip(), "installed -> silent"
    return "SessionStart and UserPromptSubmit each get context under their own event name"


def test_hooks_exit_cleanly_on_bad_input() -> str:
    for script in (SCRIPT, SCRIPT.parent / "worktree-npm-notice.py"):
        out = _hook_run(script, {"hook_event_name": "UserPromptSubmit", "cwd": 123})
        assert out.returncode == 0, f"{script.name}: exit {out.returncode}"
        assert "Traceback" not in out.stderr, f"{script.name}: {out.stderr}"
        assert out.stdout.count("{") <= 1, f"{script.name}: more than one JSON object"
    return "a malformed payload exits 0 with no traceback and at most one JSON object"


def test_tier2_skips_npm_cache_clean_during_another_install() -> str:
    calls = []

    def record(args, *a, **k):
        calls.append(args if isinstance(args, str) else " ".join(map(str, args)))
        raise OSError("recorded, not run")

    with mock.patch.object(subprocess, "run", record), \
            mock.patch.object(wni, "_free_gb", return_value=1.0), \
            mock.patch.object(wni, "other_install_running", return_value=True):
        wni._run_reclaim_ladder("C:/repo/.claude/worktrees/me")
    assert not any("npm cache clean" in c for c in calls), f"cache cleared under an install: {calls}"
    calls.clear()
    with mock.patch.object(subprocess, "run", record), \
            mock.patch.object(wni, "_free_gb", return_value=1.0), \
            mock.patch.object(wni, "other_install_running", return_value=False):
        wni._run_reclaim_ladder("C:/repo/.claude/worktrees/me")
    assert any("npm cache clean" in c for c in calls), f"Tier 2 must still run otherwise: {calls}"
    return "npm cache clean is skipped while another worktree installs, run otherwise"


def test_reclaim_skips_a_worktree_mid_install() -> str:
    spec = importlib.util.spec_from_file_location(
        "reclaim_worktree_disk", SCRIPT.parent / "reclaim-worktree-disk.py"
    )
    rwd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rwd)
    with tempfile.TemporaryDirectory() as scratch_dir, tempfile.TemporaryDirectory() as root:
        wt = str(Path(root) / "busy")
        with mock.patch.object(wni._hookutil, "SCRATCH", Path(scratch_dir)):
            assert rwd.install_skip_reason(wt) is None, "no lock -> not skipped"
            assert acquire_install_lock(Path(wt))
            reason = rwd.install_skip_reason(str(Path(wt).resolve()))
            assert reason and "in progress" in reason, "a live lock -> skipped, not stripped"
            release_install_lock(Path(wt))
            assert rwd.install_skip_reason(wt) is None
        with mock.patch.object(wni._state, "install_running", side_effect=RuntimeError("boom")):
            reason = rwd.install_skip_reason(wt)
        assert reason and "unreadable" in reason and "boom" in reason, (
            "an unknown state skips, and says why instead of claiming an install"
        )
    src = (SCRIPT.parent / "reclaim-worktree-disk.py").read_text(encoding="utf-8")
    assert "npm_reason = install_skip_reason(path)" in src, "reclaim_one must check it before stripping"
    return "reclaim skips a worktree mid-install, and names the cause when it can't tell"


def test_scan_healthy_tree_is_clean() -> str:
    with _Tree() as t:
        t.package("react")
        t.package("@babel/core")
        t.bare(".bin")
        (t.root / ".package-lock.json").write_text("{}", encoding="utf-8")
        checked, empty, partials, staging = scan_node_modules(t.root)
    assert (checked, empty, partials, staging) == (2, 0, [], 0), (
        f"healthy tree scanned as {(checked, empty, partials, staging)}"
    )
    assert truncation_verdict(checked, empty, len(partials)) == "ok", "healthy -> ok"
    return "2 packages (one scoped), dot-entries ignored, verdict ok"


def test_scan_separates_partial_from_empty_shell() -> str:
    with _Tree() as t:
        t.package("react")
        t.package("zod", package_json=False, contents=True)          # the #945 shape
        t.package("@esbuild/linux-x64", package_json=False)          # skipped platform dep
        checked, empty, partials, staging = scan_node_modules(t.root)
    assert checked == 3, f"expected 3 packages, got {checked}"
    assert partials == ["zod"], f"expected only zod partial, got {partials}"
    assert empty == 1, f"expected 1 empty shell, got {empty}"
    assert staging == 0, "no staging dirs in this fixture"
    return "zod (contents, no manifest) -> partial; @esbuild stub -> empty shell"


def test_scan_counts_staging_instead_of_partials() -> str:
    with _Tree() as t:
        t.package("react")
        t.bare("@babel")
        t.package("@babel/.core-plYEPuLa", package_json=False, contents=True)
        checked, empty, partials, staging = scan_node_modules(t.root)
    assert staging == 1, f"expected 1 staging dir, got {staging}"
    assert partials == [], f"a live extraction must not be reported as partial: {partials}"
    assert checked == 1, f"staging dirs are not packages; checked={checked}"
    return "`@babel/.core-plYEPuLa` counted as staging, never as a partial"


def test_scan_ignores_a_stray_dot_file() -> str:
    # Regression: is_staging_name is a pure *name* test, so without an is_dir() guard
    # a stray `.DS_Store` file counted as staging. That deferred the audit — which
    # deliberately skips its sentinel — so a real partial went unrepaired *and* the
    # full scan re-ran on every prompt, forever. Reproduced live before the fix.
    with _Tree() as t:
        t.package("zod", package_json=False, contents=True)   # a genuine partial
        t.bare("@acme")
        (t.root / "@acme" / ".DS_Store").write_text("x", encoding="utf-8")
        (t.root / ".stray-AbCdEf12").write_text("x", encoding="utf-8")
        checked, empty, partials, staging = scan_node_modules(t.root)
    assert staging == 0, f"a dot-*file* is not an in-flight extraction; staging={staging}"
    assert partials == ["zod"], f"the real partial must survive: {partials}"
    assert truncation_verdict(checked, empty, len(partials), staging) == "repair", (
        "a stray dot-file must not suppress the whole audit"
    )
    return "stray `.DS_Store` / `.stray-AbCdEf12` files ignored; the real partial still repairs"


def test_scan_skips_workspace_junctions() -> str:
    # The load-bearing exclusion on Windows: npm workspace links are *junctions*, and
    # os.path.islink() returns False for those — which is why _ISJUNCTION exists.
    # `mklink /J` succeeds unelevated, so this is cheaply testable on Windows.
    if os.name != "nt":
        raise _Skip("junctions are Windows-only")
    with _Tree() as t:
        t.package("react")
        target = Path(t._tmp) / "packages" / "core"
        target.mkdir(parents=True)          # no package.json: a followed junction
        link = t.root / "linked-pkg"        # would register as an empty shell
        result = subprocess.run(
            f'mklink /J "{link}" "{target}"',
            shell=True, capture_output=True, text=True,
        )
        if result.returncode != 0:
            raise _Skip(f"mklink /J unavailable: {result.stderr.strip()[:80]}")
        assert os.path.isjunction(link), "fixture must actually be a junction"
        assert not os.path.islink(link), "a junction is not a symlink — the whole point"
        checked, empty, partials, staging = scan_node_modules(t.root)
    assert checked == 1, f"the junction must not be counted as a package: checked={checked}"
    assert empty == 0 and partials == [], f"junction leaked into the counts: {empty}, {partials}"
    return "real junction skipped; islink()=False confirmed, so _ISJUNCTION is load-bearing"


def test_scan_unreadable_tree_returns_none() -> str:
    # A measurement failure must be distinguishable from "measured, found nothing" —
    # otherwise an unreadable tree would advise via the checked == 0 arm.
    missing = Path(tempfile.gettempdir()) / "wni_definitely_not_here_970"
    assert scan_node_modules(missing) is None, "unreadable tree must return None, not (0,0,[],0)"
    return "unreadable node_modules -> None (fails open, never advises)"


def test_scan_skips_workspace_links() -> str:
    with _Tree() as t:
        t.package("react")
        target = Path(t._tmp) / "packages" / "core"
        target.mkdir(parents=True)
        # No package.json in the target: if the link were followed and counted it would
        # register as an empty shell, so a regression here is visible, not silent.
        try:
            os.symlink(target, t.root / "linked-pkg", target_is_directory=True)
        except (OSError, NotImplementedError, AttributeError) as exc:
            # Reported as a SKIP, not a pass. A degraded run that prints PASS is
            # indistinguishable from a full one — the thing the repo's own Test
            # Integrity Policy Rule 2 (visible skipped counts) exists to prevent.
            raise _Skip(
                f"symlink creation unavailable here ({type(exc).__name__}); "
                "junction coverage is in test_scan_skips_workspace_junctions"
            ) from exc
        checked, empty, partials, staging = scan_node_modules(t.root)
    assert checked == 1, f"the workspace link must not be counted as a package: checked={checked}"
    assert empty == 0 and partials == [], f"link leaked into the counts: {empty}, {partials}"
    return "symlinked workspace package skipped entirely (not counted, not flagged)"


def _load_relocated(fake_home: Path, scan_override: "str | None"):
    """Load a fresh copy of the script with Path.home() pointed at fake_home
    and DEV_ENV_SCAN_DIR set to scan_override (unset when None), since
    SCAN_DIR and TARGET_DRIVE are read once at import (dev-env#1113)."""
    env = {k: v for k, v in os.environ.items() if k != "DEV_ENV_SCAN_DIR"}
    if scan_override is not None:
        env["DEV_ENV_SCAN_DIR"] = scan_override
    spec = importlib.util.spec_from_file_location("worktree_npm_install_relocated", SCRIPT)
    assert spec and spec.loader, f"cannot load module spec from {SCRIPT}"
    mod = importlib.util.module_from_spec(spec)
    with mock.patch.object(Path, "home", return_value=fake_home), \
            mock.patch.dict(os.environ, env, clear=True):
        spec.loader.exec_module(mod)
    return mod


def _captured_scan_dir(mod) -> str:
    """Run the reclaim spawn with subprocess.run recorded and return the
    --scan-dir it passed to reclaim-worktree-disk.py."""
    calls = []

    def record(args, *a, **k):
        calls.append(list(args) if isinstance(args, list) else [args])
        raise OSError("recorded, not run")

    with mock.patch.object(subprocess, "run", record), \
            mock.patch.object(mod, "_free_gb", return_value=1000.0):
        mod._run_reclaim_ladder("")
    reclaim = [c for c in calls if str(mod.RECLAIM_SCRIPT) in c]
    assert reclaim, f"reclaim script never spawned: {calls}"
    args = reclaim[0]
    return args[args.index("--scan-dir") + 1]


def test_scan_dir_relocates_to_fake_home() -> str:
    fake_home = Path(tempfile.gettempdir()) / "relocated home" / "someone"
    mod = _load_relocated(fake_home, None)
    scan = _captured_scan_dir(mod)
    assert scan == (fake_home / "Git").as_posix(), (
        f"--scan-dir should be under the fake home {fake_home}, got {scan}"
    )
    want_drive = fake_home.anchor.replace("\\", "/") or "C:/"
    assert mod.TARGET_DRIVE == want_drive, (
        f"TARGET_DRIVE should be the fake home's anchor {want_drive}, got {mod.TARGET_DRIVE}"
    )
    override = (Path(tempfile.gettempdir()) / "elsewhere" / "repos").as_posix()
    mod = _load_relocated(fake_home, override)
    scan = _captured_scan_dir(mod)
    assert scan == override, f"DEV_ENV_SCAN_DIR should win, got {scan}"
    return "--scan-dir is <home>/Git under a fake home; DEV_ENV_SCAN_DIR wins when set"


def main() -> int:
    tests = [
        ("ample space proceeds", test_ample_space_proceeds),
        ("install-floor boundary is proceed", test_install_floor_boundary_is_proceed),
        ("low space reclaims first", test_low_space_reclaims_first),
        ("recovered above hard floor proceeds", test_reclaim_recovered_proceeds),
        ("hard-floor boundary proceeds", test_hard_floor_boundary_proceeds),
        ("still low after reclaim aborts", test_still_low_after_reclaim_aborts),
        ("classify covers the four shapes", test_classify_covers_the_four_shapes),
        ("partial drives repair", test_partial_drives_repair),
        ("measured benign ceiling stays ok", test_measured_benign_ceiling_stays_ok),
        ("benign ceiling not from a known-bad tree", test_benign_ceiling_is_not_sourced_from_a_known_bad_tree),
        ("staging outranks every other signal", test_staging_outranks_every_other_signal),
        ("empty-shell ratio boundary advises", test_empty_shell_ratio_boundary_advises),
        ("ratio arm never repairs", test_ratio_arm_never_repairs),
        ("empty tree advises safely", test_empty_tree_advises_without_dividing_by_zero),
        ("staging names are recognized", test_staging_names_are_recognized),
        ("unknown staging shape defers", test_unknown_staging_shape_fails_toward_suppression),
        ("sentinel key without session_id", test_sentinel_key_without_session_id_is_date_bounded),
        ("install lock is mutually exclusive", test_install_lock_is_mutually_exclusive),
        ("install lock reclaims a stale lock", test_install_lock_reclaims_a_stale_lock),
        ("install timeout inside the lock's stale window", test_install_timeout_is_inside_the_stale_window),
        ("stale lock sweep keeps live locks", test_sweep_removes_only_stale_locks),
        ("notice tracks install state", test_install_notice_tracks_install_state),
        ("run_bounded: exit code and log", test_run_bounded_reports_exit_code),
        ("run_bounded: timeout kills the tree", test_run_bounded_kills_the_whole_tree),
        ("wiring: install async, notice sync", test_install_entries_are_async_and_notices_are_not),
        ("messages print as one JSON object", test_messages_print_as_one_json_object),
        ("dead lock holder releases the lock", test_lock_held_by_a_dead_process_is_not_live),
        ("eligible worktree shape", test_eligible_worktree_shape),
        ("lock race between processes: one winner", test_lock_race_between_processes_has_one_winner),
        ("release only by the owner", test_release_only_by_the_owner),
        ("lock key survives path spelling", test_lock_key_survives_path_spelling),
        ("notice warns before a repair", test_notice_warns_before_a_repair),
        ("--wait command is shell-safe", test_wait_command_is_shell_safe),
        ("--wait survives a cp1252 console", test_wait_cli_survives_a_cp1252_console),
        ("install shell keeps the lock live", test_install_shell_keeps_the_lock_live),
        ("notice after a failed or empty install", test_notice_after_a_failed_or_empty_install),
        ("--wait returns when the install ends", test_wait_mode_returns_when_the_install_ends),
        ("notice hook emits for both events", test_notice_hook_emits_for_both_events),
        ("hooks exit cleanly on bad input", test_hooks_exit_cleanly_on_bad_input),
        ("Tier 2 skips npm cache clean during another install", test_tier2_skips_npm_cache_clean_during_another_install),
        ("reclaim skips a worktree mid-install", test_reclaim_skips_a_worktree_mid_install),
        ("scan: healthy tree is clean", test_scan_healthy_tree_is_clean),
        ("scan: partial vs empty shell", test_scan_separates_partial_from_empty_shell),
        ("scan: staging not partial", test_scan_counts_staging_instead_of_partials),
        ("scan: stray dot-file ignored", test_scan_ignores_a_stray_dot_file),
        ("scan: unreadable tree -> None", test_scan_unreadable_tree_returns_none),
        ("scan: workspace junctions skipped", test_scan_skips_workspace_junctions),
        ("scan: workspace symlinks skipped", test_scan_skips_workspace_links),
        ("SCAN_DIR relocates to a fake home; DEV_ENV_SCAN_DIR wins", test_scan_dir_relocates_to_fake_home),
    ]
    failed = 0
    skipped = 0
    for name, fn in tests:
        try:
            detail = fn()
            print(f"PASS: {name}")
            print(f"      {detail}")
        except _Skip as e:
            skipped += 1
            # Not "SKIP:" -- run-hook-tests.py reads a leading "SKIP:" line
            # as a whole-file skip.
            print(f"skipped: {name}")
            print(f"      {e}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL: {name}")
            for line in str(e).splitlines():
                print(f"      {line}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"ERROR: {name}: {type(e).__name__}: {e}")
    print()
    passed = len(tests) - failed - skipped
    print(f"Tests: {passed} passed, {skipped} skipped, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
