#!/usr/bin/env python3
"""Claude Code UserPromptSubmit hook — auto-installs npm packages in Claude-managed
worktrees when node_modules is absent, and repairs it when it is present but truncated.

Claude-managed worktrees share the git object store but have independent working
directories. node_modules is never present on first use, causing spurious test
failures unrelated to the current change. This hook detects that condition and
runs npm ci (or npm install if no lockfile) before Claude starts working.

Truncation gate (dev-env#970, ADR-142)
--------------------------------------
node_modules *presence* used to be the whole sentinel, so a tree that exists but is
incomplete passed as healthy — the recurring cross-repo hazard behind dev-env#945
(cover-letter-runtime, 4x), gas-lifting-logbook's ~90% empty shells, and
lifting-logbook#721. Each occurrence was re-diagnosed from scratch because the
failure surfaces as a confusing downstream error (ERR_UNSUPPORTED_DIR_IMPORT,
MODULE_NOT_FOUND deep in a load chain), never as "node_modules is truncated".

The tree is now classified into absent / truncated / fine. The discriminator is
measured, not assumed — see ADR-142 for the 48-tree calibration that rejected both
obvious alternatives (a full node_modules/.package-lock.json audit flagged 12/48,
essentially all false positives, at up to 2.6 s; "the install receipt is missing"
fired on 16/48 healthy trees):

  * PARTIAL — a package directory that is non-empty, is not a symlink/junction, and
    lacks its own package.json. Zero hits across 38 known-good trees; non-zero on
    exactly the suspicious ones, including the @langchain/core truncation dev-env#945
    named. This drives an automatic `npm ci` repair.
  * EMPTY-SHELL RATIO — the share of package dirs that are entirely empty. The worst
    confirmed-benign tree reaches 15.0% (npm leaves an empty dir for each optional
    platform dep it skips, e.g. @esbuild/linux-x64); genuinely broken trees measured
    100%. It has no confirmed positive of its own, so per the global Experimental
    Rigor rule an uncalibrated check diagnoses rather than decides: it only ever
    advises.

The benign classes are excluded by construction rather than by threshold — npm
workspace links are junctions, skipped optional platform deps are *empty* rather than
partial, and a tree with npm's `.<pkg>-XXXXXXXX` staging directories in it has an
install running *right now*, so the audit defers instead of reinstalling over it.

A repair goes through the same _gate_install() free-space ladder as a fresh install
(ADR-045), so a low-disk repair refuses instead of re-truncating. The audit runs once
per session per worktree behind a sentinel: it costs ~0.4 s on a large tree (worst
measured 1.65 s) and a truncation is created at install time, not between prompts.

Once installed and audited clean, the hook exits silently for all subsequent prompts
in the same worktree.

Pre-install free-space gate (dev-env#364)
------------------------------------------
An unattended install into a near-full C: drive is the corruption vector behind
dev-env#364: npm partially extracts packages, yet the run can still report exit 0,
so a *truncated* node_modules passes as success and surfaces hours later as
misleading downstream errors (a native binary truncated to a fraction of its size,
`MODULE_NOT_FOUND` deep in a load chain). disk-space-check.py (ADR-037) only
samples free space at prompt boundaries, so a long install that runs *between*
prompts is unguarded. This hook therefore gates its own install: when free space
is low it runs a synchronous reclamation ladder (idle-worktree reclaim, then npm
cache clean) and re-measures; only if space is still below a hard floor does it
*refuse* the install and emit a loud advisory — a one-prompt refusal in place of a
silent truncation that costs hours. Reclamation runs inline in the install's own
process, after the install lock is taken and before npm starts (not detached like
disk-space-check): a detached reclaim would race the install it is meant to protect.

Runs in the background (dev-env#1072)
------------------------------------
A large install takes minutes. The hook used to run it synchronously under a 30 s
hook timeout, so Claude Code killed it mid-extract, and on this machine npm's whole
process tree died with it: a lifting-logbook worktree was left with 860 of 1,189
package directories partial, and 200 install locks were never released. The install
entry is now wired with `"async": true`, which Claude Code runs in the background
without enforcing its `timeout` and whose `systemMessage` arrives on the next turn
(https://code.claude.com/docs/en/hooks#run-hooks-in-the-background). So the real
bound is INSTALL_TIMEOUT_SECONDS below, and when it expires the hook kills npm's
whole process tree rather than only the shell. It is wired on SessionStart
(startup), which fires before the first prompt, and on UserPromptSubmit as the
backstop; the install lock makes the second run a no-op.

An async hook's output can't reach Claude until the next turn, so a second,
synchronous companion hook, worktree-npm-notice.py, calls install_notice() here. It
only reads state: while an install is running here, or node_modules is absent, it
tells Claude (through additionalContext) to wait before running anything that needs
node_modules, by running this script as `--wait <worktree>` in the background. That
mode waits while the install lock has a live holder and then prints how it ended.

Each install records its outcome (INSTALL_RESULT_PREFIX), so a refused or failed
install is reported once and isn't retried for FAILED_RETRY_SECONDS, and a package
with no dependencies (a successful install that makes no node_modules) goes quiet.

Fires on session start and on every user prompt; exits silently when not applicable.

Stdin JSON shape (UserPromptSubmit):
  {
    "hook_event_name": "UserPromptSubmit",
    "cwd": "...",
    "session_id": "..."   # the truncation audit's once-per-session key depends on it
  }

Exit 0 always — advisory only, never blocks.
"""
import _winsubp  # noqa: F401  -- suppress console windows on Windows
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from _hookinput import load_hook_input
import _hookutil

# Drive whose free space gates reclamation, and the tree scanned for idle
# worktrees. Both derive from the profile so another machine's home works
# unmodified; DEV_ENV_SCAN_DIR overrides the scan tree (dev-env#1113).
TARGET_DRIVE = Path.home().anchor.replace("\\", "/") or "C:/"
SCAN_DIR = os.environ.get("DEV_ENV_SCAN_DIR") or (Path.home() / "Git").as_posix()
RECLAIM_SCRIPT = Path(__file__).resolve().parent / "reclaim-worktree-disk.py"

# Truncation audit (dev-env#970). One sentinel per session per worktree — see the
# module docstring for why the audit is not re-run on every prompt.
AUDIT_SENTINEL_PREFIX = "nm_truncation_audit_"

# Deferral marker, keyed by worktree only (not session): written when an install is
# found in flight, and re-checked before the scan. Without it a worktree that stays
# in the deferred state pays a full scan on *every* prompt forever, which is exactly
# the per-prompt cost the audit sentinel exists to avoid.
DEFER_MARKER_PREFIX = "nm_truncation_defer_"
DEFER_RECHECK_SECONDS = 600

# The advise arms describe a shape the user cannot act on, so they are emitted once
# per worktree rather than once per session — otherwise a benign-but-high empty-shell
# ratio would reprint identically at the start of every session, forever.
ADVISE_MARKER_PREFIX = "nm_truncation_advised_"

# Mutual exclusion around npm in one worktree. `npm ci` removes node_modules before
# installing, so a repair opens a window where the tree is absent; without this lock
# a prompt landing in that window takes main()'s absent-tree branch and starts a
# *second* concurrent install in the same directory — one of the very root causes
# ADR-142 lists for the truncation this hook exists to repair. Stale locks are
# reclaimed by age, since a hook killed mid-install cannot release its own.
INSTALL_LOCK_PREFIX = "nm_install_lock_"
INSTALL_LOCK_STALE_SECONDS = 1500

# Upper bound on one install. The hook runs async (dev-env#1072), so this, not the
# wired `timeout`, is what bounds it. It must stay below INSTALL_LOCK_STALE_SECONDS,
# or a live install's lock could be reclaimed by a second install. Measured
# 2026-12-09 on ANGSTROM-B: a full lifting-logbook `npm ci` with these flags took
# 495 s while other worktrees were installing; 1200 s leaves a 2.4x margin.
INSTALL_TIMEOUT_SECONDS = 1200

# --prefer-offline uses cached metadata instead of revalidating every package with
# the registry; --no-audit and --no-fund skip two network calls nobody reads here.
NPM_FLAGS = "--prefer-offline --no-audit --no-fund"
INSTALL_LOG_PREFIX = "nm_install_"
INSTALL_LOG_KEEP_SECONDS = 7 * 24 * 3600

# A lock is created empty and its holder line written a moment later. An empty lock
# younger than this is being written; an older one was left by the pre-#1072 hook.
LOCK_WRITE_GRACE_SECONDS = 10

# The last install's outcome per worktree, as JSON
# {"ok": bool, "empty": bool, "text": str, "reported": bool}. "empty" means it
# succeeded and made no node_modules (a package with no dependencies). The notice
# reads it so it never says an install is starting when the last one was refused or
# failed, and goes quiet when a successful install made no node_modules.
INSTALL_RESULT_PREFIX = "nm_install_result_"

# After a refused or failed install, the hook doesn't start another for this long,
# so a failing `npm ci` doesn't rerun in the background on every prompt.
FAILED_RETRY_SECONDS = 3600

# `--wait` mode: how long to wait for an install to take its lock (it takes the lock
# before anything else, so a few seconds is normal), and the margin past the
# install's own bound for its kill and cleanup.
WAIT_FOR_START_SECONDS = 60
WAIT_MARGIN_SECONDS = 120
WAIT_POLL_SECONDS = 5

# Share of package dirs that must be entirely empty before the backstop speaks up.
# Measured 2026-08-27 over 48 real trees: the worst *confirmed-benign* tree
# (confident-mcnulty-ad4e52 — 50 of 334 empty, zero partials, all optional platform
# deps npm skipped) sits at 15.0%; genuinely broken trees measured 100%. 0.50 keeps
# a 3.3x margin over that ceiling — deliberately wide, because this signal only
# advises (ADR-142). EMPTY_SHELL_BENIGN_CEILING is the measurement the floor is
# justified against; the test asserts the margin so the two cannot drift apart.
EMPTY_SHELL_BENIGN_CEILING = 0.150
EMPTY_SHELL_RATIO_FLOOR = 0.50

# os.path.isjunction is Python 3.12+; this machine is 3.12.10. Resolved once, with a
# fallback, so an older interpreter degrades to "not a junction" instead of raising.
_ISJUNCTION = getattr(os.path, "isjunction", None)

# npm's own bookkeeping entries inside node_modules. Everything else dot-prefixed is
# treated as an in-flight extraction directory — see is_staging_name() for why the
# allowlist runs this way round rather than matching npm's staging-name shape.
BENIGN_DOT_ENTRIES = frozenset({
    ".bin", ".cache", ".package-lock.json", ".prisma", ".vite", ".vite-temp",
    ".modules.yaml", ".yarn-integrity", ".yarn-state.yml", ".DS_Store",
})

# Free-space thresholds for the pre-install gate. Hardcoded named constants —
# single-machine global config, consistent with disk-space-check.py / ADR-037.
INSTALL_FLOOR_GB = 10.0   # below this: run the reclamation ladder before installing
HARD_FLOOR_GB = 5.0       # below this even after the full ladder: refuse to install


def install_decision(free_gb: float, reclaimed_free_gb: float | None = None) -> str:
    """Pure decision helper for the pre-install free-space gate.

    Returns one of:
      "proceed"       — enough free space; run the install.
      "reclaim-first" — low on space; run the reclamation ladder, then re-call this
                        with the post-reclaim free figure.
      "abort"         — still below the hard floor after reclamation; refuse to
                        install rather than risk a silently-truncated node_modules.
    """
    if free_gb >= INSTALL_FLOOR_GB:
        return "proceed"
    if reclaimed_free_gb is None:
        return "reclaim-first"
    return "proceed" if reclaimed_free_gb >= HARD_FLOOR_GB else "abort"


def classify_package_dir(is_link: bool, has_package_json: bool, is_empty: bool) -> str:
    """Classify one node_modules package directory. Pure.

    Returns one of:
      "link"        — an npm workspace junction/symlink, not an extracted tarball.
                      Never evidence of truncation: it points at a directory in the
                      repo, so its contents say nothing about the install.
      "ok"          — carries its own package.json, which is what makes npm consider
                      a package installed at all.
      "empty-shell" — no package.json and nothing else either. Ambiguous: this is
                      also exactly what npm leaves behind for an optional dependency
                      whose os/cpu does not match the current platform.
      "partial"     — no package.json but *something* is there. Unambiguous in the
                      measured corpus: nothing legitimate produces this shape.
    """
    if is_link:
        return "link"
    if has_package_json:
        return "ok"
    return "empty-shell" if is_empty else "partial"


def truncation_verdict(
    checked: int, empty_shells: int, partials: int, staging: int = 0
) -> str:
    """Decide what to do about a scanned node_modules tree. Pure.

    Returns one of:
      "defer"  — an install is extracting into this tree right now; touch nothing.
      "repair" — the measured-precise PARTIAL signal fired; reinstall.
      "advise" — a suspicious but uncalibrated shape; say so, change nothing.
      "ok"     — no evidence of truncation.

    `staging` outranks everything, including PARTIAL: a half-written package is
    indistinguishable from a truncated one, so a live install must never be read as
    damage and reinstalled over. This precedence lives here, in the pure layer,
    rather than as a short-circuit in the caller — it is the single most
    consequential branch in the audit and it is the one most worth a test.

    Below that, the asymmetry is the point: only PARTIAL has a measured
    false-positive rate (0 across 38 known-good trees) and a confirmed known-bad
    reference, so only PARTIAL may trigger a destructive reinstall. The two "advise"
    arms are diagnostics — an empty node_modules is unrepresented in the calibration
    corpus entirely, and the empty-shell ratio has no confirmed positive that PARTIAL
    did not already catch.
    """
    if staging > 0:
        return "defer"
    if partials > 0:
        return "repair"
    if checked == 0:
        return "advise"
    return "advise" if empty_shells / checked >= EMPTY_SHELL_RATIO_FLOOR else "ok"


def _is_link(entry: "os.DirEntry") -> bool:
    """True for a symlink or a Windows junction — npm's two workspace-link shapes.

    Both checks are needed: a junction is a reparse point but not a symlink, so
    is_symlink()/islink() report False for the npm workspace links this must skip.
    """
    try:
        if entry.is_symlink():
            return True
    except OSError:
        return True  # unreadable — treat as a link so it is skipped, never counted
    if _ISJUNCTION is None:
        return False
    try:
        return bool(_ISJUNCTION(entry.path))
    except OSError:
        return True


def _package_dir_shape(entry_path: str) -> "tuple[bool, bool]":
    """(has_package_json, is_empty) from a single scandir of the package directory.

    One pass rather than isfile() + listdir(): the scan visits ~250-1800 package
    dirs, so halving the syscalls per dir is the difference the sentinel is sized
    against. Breaking early is safe — seeing package.json already settles both
    answers.
    """
    is_empty = True
    with os.scandir(entry_path) as it:
        for child in it:
            is_empty = False
            if child.name == "package.json":
                try:
                    if child.is_file():
                        return True, False
                except OSError:
                    return True, False
    return False, is_empty


def is_staging_name(name: str) -> bool:
    """True for a dot-entry that is not known npm bookkeeping. Pure.

    npm extracts a package to a sibling `.<name>-XXXXXXXX` directory and renames it
    into place when the extraction completes, so a live install is *full* of
    directories that look exactly like the PARTIAL signal. This was observed live on
    2026-08-27, not theorised: a re-scan of a tree caught 42 of them mid-install.

    Matching npm's staging shape directly (`-[A-Za-z0-9_-]{8}$`) was the first
    attempt and is the wrong way round: that pattern was generalised from three
    samples on one npm version, so any change to the suffix length or alphabet would
    silently reclassify every in-flight extraction as PARTIAL — the one input that
    triggers the destructive arm. Inverting to an allowlist makes the failure
    direction safe: an unrecognised dot-entry defers (harmless), and only names
    npm is *known* to use for bookkeeping are ignored.

    Callers must still confirm the entry is a directory — a stray dot-*file* such as
    a `.DS_Store` is neither bookkeeping nor an extraction in progress, and counting
    one as staging would suppress the whole audit.
    """
    return name.startswith(".") and name not in BENIGN_DOT_ENTRIES


def scan_node_modules(nm_path: Path) -> "tuple[int, int, list[str], int] | None":
    """Scan a node_modules tree's package directories.

    Returns (checked, empty_shells, partial_names, staging), or None when the tree
    itself cannot be read — a measurement failure must fail open, never advise.

    Scope: the top-level tree only. A workspace's own nested node_modules
    (apps/api/node_modules/...) is not scanned — no calibration data covers that
    shape, and a root `npm ci` reinstalls the workspaces anyway (ADR-142).
    """
    checked = 0
    empty_shells = 0
    staging = 0
    partials: "list[str]" = []

    def is_dir(entry: "os.DirEntry") -> bool:
        try:
            return entry.is_dir()
        except OSError:
            return False

    def count_dot_entry(entry: "os.DirEntry") -> None:
        """Tally a dot-prefixed entry as staging, if it can be one at all.

        The is_dir() test is load-bearing, not defensive: a stray dot-*file* such as
        a .DS_Store is neither bookkeeping nor an extraction in progress, and one
        counted as staging would defer — and so suppress — the entire audit.
        """
        nonlocal staging
        if is_staging_name(entry.name) and is_dir(entry):
            staging += 1

    def visit(name: str, entry: "os.DirEntry") -> None:
        nonlocal checked, empty_shells
        # The link decision is routed through classify_package_dir rather than
        # short-circuited here, so the classifier's "link" arm is the one production
        # actually takes and a test of it means something.
        if classify_package_dir(_is_link(entry), False, False) == "link":
            return
        if not is_dir(entry):
            return
        try:
            has_package_json, is_empty = _package_dir_shape(entry.path)
        except OSError:
            return
        checked += 1
        kind = classify_package_dir(False, has_package_json, is_empty)
        if kind == "empty-shell":
            empty_shells += 1
        elif kind == "partial":
            partials.append(name)

    try:
        with os.scandir(nm_path) as top:
            for entry in top:
                if entry.name.startswith("."):
                    count_dot_entry(entry)
                    continue
                if entry.name.startswith("@"):
                    # A scope directory is not itself a package; its children are.
                    if _is_link(entry):
                        continue
                    try:
                        with os.scandir(entry.path) as scoped:
                            for child in scoped:
                                if child.name.startswith("."):
                                    count_dot_entry(child)
                                    continue
                                visit(entry.name + "/" + child.name, child)
                    except OSError:
                        continue
                else:
                    visit(entry.name, entry)
    except OSError:
        return None

    return checked, empty_shells, partials, staging


def _free_gb(path: str) -> float:
    return shutil.disk_usage(path).free / (1024 ** 3)


# Messages are collected and printed as ONE JSON object when main() ends: Claude Code
# parses a hook's stdout as a single JSON value, so the two objects this hook used to
# print (an opening line, then the outcome) could not both be read.
_MESSAGES: "list[str]" = []


def _emit(message: str) -> None:
    _MESSAGES.append(message)


def _flush_messages() -> None:
    try:
        if _MESSAGES:
            print(json.dumps({"systemMessage": "\n".join(_MESSAGES)}))
            sys.stdout.flush()
    except Exception:
        pass  # a closed stdout must not turn into a traceback
    finally:
        _MESSAGES.clear()


def _run_reclaim_ladder(protect_cwd: str) -> None:
    """Synchronously reclaim regenerable disk space before a low-space install.

    Each rung is best-effort: a failure or timeout falls through to the next,
    and the caller re-measures free space afterward to decide whether to proceed.
    `docker system prune` is deliberately NOT a rung — it deletes images/volumes
    the user may want and is not transparently regenerable; the abort advisory
    recommends it as a manual lever instead.
    """
    # Tier 1 — strip node_modules/.turbo from idle eligible worktrees.
    # timeout=300 mirrors the install's own ceiling: Windows rmtree over the many
    # small files of dozens of worktree node_modules trees (the dominant consumer,
    # dev-env#364) is slow, and the reclaim script early-exits the moment it reaches
    # --min-free-gb, so the cap only bites when the disk is genuinely deep underwater
    # — exactly when we want reclamation to keep going rather than abort prematurely.
    exe = sys.executable or "pythonw.exe"
    try:
        subprocess.run(
            [exe, str(RECLAIM_SCRIPT),
             "--scan-dir", SCAN_DIR,
             "--min-free-gb", str(INSTALL_FLOOR_GB),
             "--protect-cwd", protect_cwd],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=300,
        )
    except (subprocess.TimeoutExpired, OSError):
        pass

    # Tier 2 — npm cache (fully regenerable; safe to clear automatically).
    # The mid-ladder measurement fails open like the gate's other _free_gb calls:
    # a disk_usage error must never suppress the install via the safe-exit guard, so
    # on error we fall through to Tier 2 rather than let the exception propagate.
    try:
        if _free_gb(TARGET_DRIVE) >= HARD_FLOOR_GB:
            return
    except OSError:
        pass
    # Never clear the cache under another worktree's live install: npm reads from it
    # while extracting. Our own install hasn't started npm yet (the gate runs first).
    if other_install_running(Path(protect_cwd)):
        return
    try:
        subprocess.run(
            "npm cache clean --force",
            shell=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (subprocess.TimeoutExpired, OSError):
        pass


def _gate_install(cmd: str, cwd: str) -> bool:
    """Decide whether to run the install. Returns True to proceed, False to abort.

    Emits an advisory and returns False only when free space is still below the
    hard floor after the reclamation ladder. Any disk-usage error fails open
    (returns True) — the gate must never be the reason an install does not run.
    """
    try:
        free = _free_gb(TARGET_DRIVE)
    except OSError:
        return True  # fail open — never block an install on a measurement error.

    decision = install_decision(free)
    if decision == "proceed":
        return True

    # decision == "reclaim-first": try to free space, then re-decide.
    _emit(
        f"[worktree-npm-install] {free:.1f} GB free on {TARGET_DRIVE} "
        f"(below {INSTALL_FLOOR_GB:.0f} GB) — reclaiming regenerable space before "
        f"`{cmd}` to avoid a silently-truncated install (dev-env#364)…"
    )
    _run_reclaim_ladder(cwd)

    try:
        reclaimed = _free_gb(TARGET_DRIVE)
    except OSError:
        return True

    if install_decision(free, reclaimed) == "proceed":
        return True

    _emit(
        f"[worktree-npm-install] Only {reclaimed:.1f} GB free on {TARGET_DRIVE} "
        f"after reclaiming idle worktrees and the npm cache (below the "
        f"{HARD_FLOOR_GB:.0f} GB floor) — SKIPPING `{cmd}`. An install now risks "
        "silently truncating native binaries (ENOSPC). Free space manually, e.g. "
        "`docker system prune` (~6 GB) or prune stale worktrees, then re-run "
        f"`{cmd}` in this worktree. See docs/REFERENCE.md → Disk-Full (ENOSPC) Recovery."
    )
    return False


def _worktree_digest(cwd: str) -> str:
    """Short stable key for one worktree path.

    Hashed rather than sanitized so the key is a fixed length and free of path
    separators; collisions are not a security boundary here.
    """
    return hashlib.sha1(cwd.encode("utf-8", "replace")).hexdigest()[:12]


def _scratch_marker(prefix: str, key: str, scratch: "Path | None" = None) -> Path:
    root = scratch if scratch is not None else _hookutil.SCRATCH
    return root / f"{prefix}{key}.flag"


def _marker_age_seconds(path: Path) -> "float | None":
    """Age of a marker file, or None when it is absent or unreadable."""
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return None


def _write_marker(path: Path, content: str = "") -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return True
    except OSError:
        return False


def _lock_path(cwd_path: Path, scratch: "Path | None" = None) -> Path:
    return _scratch_marker(INSTALL_LOCK_PREFIX, _worktree_digest(str(cwd_path)), scratch)


def _process_start(pid: int) -> "int | None":
    """Start time of running process *pid*; None when it isn't running.

    Returns 0 when the process exists but its start time can't be read. The start
    time is what tells a live holder from an unrelated process that was given the
    same PID after the holder died: Windows reuses PIDs quickly.
    """
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        # use_last_error=True and declared types, per the ctypes docs: windll's
        # GetLastError can be overwritten between calls, and an undeclared HANDLE
        # return is truncated to a C int.
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetProcessTimes.restype = wintypes.BOOL
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            # 87 (invalid parameter) means no such process; anything else, such as
            # access denied, means it exists and we can't look inside.
            return None if ctypes.get_last_error() == 87 else 0
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return 0
            if code.value != 259:  # STILL_ACTIVE
                return None
            times = [wintypes.FILETIME() for _ in range(4)]
            if not k32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
                return 0
            return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except OSError:
        return 0
    return 0


def _holder_line(pid: int) -> str:
    return f"{pid} {_process_start(pid) or 0}\n"


def _holder_alive(pid: int, start: int) -> bool:
    now = _process_start(pid)
    if now is None:
        return False
    return now == 0 or start == 0 or now == start


def _lock_holders(text: str) -> "list[tuple[int, int]]":
    """Parse `<pid> <start>` lines; malformed lines (a write in progress) are skipped."""
    holders = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            holders.append((int(parts[0]), int(parts[1])))
    return holders


def _lock_is_live(lock: Path) -> bool:
    """A lock counts while it is younger than the stale window and a holder lives.

    The lock lists its holders, the hook process and then the install shell it
    started, each with its process start time. So a lock whose holders have died
    (a session closed mid-install) stops counting at once, a reused PID doesn't keep
    it alive, and the lock stays live while npm runs even if the hook process dies.

    A lock with no holder lines is either being written right now (an exclusive
    create followed by a write) or was left by the pre-dev-env#1072 hook, whose
    installs were all killed at 30 s. Its age tells the two apart.
    """
    age = _marker_age_seconds(lock)
    if age is None or age > INSTALL_LOCK_STALE_SECONDS:
        return False
    try:
        text = lock.read_text(encoding="utf-8")
    except OSError:
        return True
    holders = _lock_holders(text)
    if not holders:
        return age < LOCK_WRITE_GRACE_SECONDS
    return any(_holder_alive(pid, start) for pid, start in holders)


def acquire_install_lock(cwd_path: Path, scratch: "Path | None" = None) -> bool:
    """Claim the right to run npm in this worktree. True when claimed.

    `npm ci` deletes node_modules before installing, and since dev-env#1072 the
    install is started by two events (SessionStart and UserPromptSubmit) that fire
    moments apart, so two runs routinely race for this lock. It is created with
    O_CREAT | O_EXCL, which the filesystem grants to exactly one of them. A dead or
    stale lock is removed and the exclusive create retried, so of two runs that
    both find it dead, only one wins the create. One narrow race remains: a run that
    judged the old lock dead can remove a lock a faster run created in between. It
    needs a dead lock and two triggers within milliseconds of each other.

    Any error claiming the lock returns False: unable to coordinate means unable to
    install.
    """
    lock = _lock_path(cwd_path, scratch)
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    for _ in range(2):
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if _lock_is_live(lock):
                return False
            try:
                os.unlink(str(lock))
            except FileNotFoundError:
                pass
            except OSError:
                return False
            continue
        except OSError:
            return False
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(_holder_line(os.getpid()))
        return True
    return False


def add_lock_holder(cwd_path: Path, pid: int, scratch: "Path | None" = None) -> None:
    """Add the install shell to the lock, so the lock outlives a dead hook process."""
    try:
        with open(_lock_path(cwd_path, scratch), "a", encoding="utf-8") as f:
            f.write(_holder_line(pid))
    except OSError:
        pass


def release_install_lock(cwd_path: Path, scratch: "Path | None" = None) -> None:
    """Remove the lock, but only if this process is its first holder.

    Another run's lock is never deleted: that would make the notice report an
    install as finished while npm is still extracting.
    """
    lock = _lock_path(cwd_path, scratch)
    try:
        holders = _lock_holders(lock.read_text(encoding="utf-8"))
        if holders and holders[0][0] == os.getpid():
            lock.unlink()
    except OSError:
        pass


def install_running(cwd_path: Path, scratch: "Path | None" = None) -> bool:
    """True while a live install lock is held for this worktree."""
    return _lock_is_live(_lock_path(cwd_path, scratch))


def other_install_running(cwd_path: Path, scratch: "Path | None" = None) -> bool:
    """True when a live install lock is held for any worktree other than *cwd_path*."""
    root = scratch if scratch is not None else _hookutil.SCRATCH
    own = _lock_path(cwd_path, scratch).name
    try:
        locks = [p for p in root.glob(INSTALL_LOCK_PREFIX + "*.flag") if p.name != own]
    except OSError:
        return True  # can't tell: assume one is running, so nothing destructive runs
    return any(_lock_is_live(p) for p in locks)


def sweep_stale_install_locks(scratch: "Path | None" = None) -> int:
    """Delete stale install locks and old install logs. Returns how many went.

    Before dev-env#1072 every killed install left its lock behind, so scratch filled
    with them. A stale lock is already ignored by acquire_install_lock(); this only
    stops them piling up. Called just before an install, never on every prompt.
    """
    root = scratch if scratch is not None else _hookutil.SCRATCH
    removed = 0
    try:
        entries = [(p, INSTALL_LOCK_STALE_SECONDS) for p in root.glob(INSTALL_LOCK_PREFIX + "*.flag")]
        entries += [(p, INSTALL_LOG_KEEP_SECONDS) for p in root.glob(INSTALL_LOG_PREFIX + "*.log")]
    except OSError:
        return 0
    for path, max_age in entries:
        age = _marker_age_seconds(path)
        if age is not None and age > max_age:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def _kill_tree(proc: "subprocess.Popen") -> None:
    """Kill a shell=True child and everything under it.

    proc.kill() on Windows ends only cmd.exe and leaves npm's node processes running
    (dev-env#1072 point 4), so the whole tree goes through taskkill /T.
    """
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=30,
            )
        except (subprocess.TimeoutExpired, OSError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def run_bounded(
    cmd: str, cwd: str, log_path: Path, timeout: float, on_start=None
) -> "tuple[int | None, float]":
    """Run *cmd* with output to *log_path*, killing its whole tree after *timeout*.

    Returns (exit code, elapsed seconds); the exit code is None when it timed out.
    Output goes to a file, not a pipe: a pipe held open by an orphaned grandchild
    would block the read forever (dev-env#1072 point 4). *on_start* is called with
    the shell's PID once it starts; the install uses it to add the shell to its lock.
    """
    start = time.monotonic()
    with open(log_path, "w", encoding="utf-8", errors="replace") as log:
        proc = subprocess.Popen(
            cmd, cwd=cwd, shell=True, stdin=subprocess.DEVNULL,
            stdout=log, stderr=subprocess.STDOUT,
        )
        if on_start is not None:
            on_start(proc.pid)
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                pass
            code = None
    return code, time.monotonic() - start


def _log_tail(log_path: Path, limit: int = 300) -> str:
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return "(no output captured)"
    return text[-limit:] if text else "(no output)"


def _result_path(cwd_path: Path, scratch: "Path | None" = None) -> Path:
    return _scratch_marker(INSTALL_RESULT_PREFIX, _worktree_digest(str(cwd_path)), scratch)


def read_install_result(cwd_path: Path, scratch: "Path | None" = None) -> "dict | None":
    """The last install's recorded outcome here, or None when none is recorded."""
    try:
        data = json.loads(_result_path(cwd_path, scratch).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _record_result(cwd_path: Path, ok: bool, text: str, scratch: "Path | None" = None) -> None:
    empty = ok and not (cwd_path / "node_modules").exists()
    _write_marker(
        _result_path(cwd_path, scratch),
        json.dumps({"ok": ok, "empty": empty, "text": text, "reported": False}),
    )


def _clear_result(cwd_path: Path, scratch: "Path | None" = None) -> None:
    try:
        _result_path(cwd_path, scratch).unlink()
    except OSError:
        pass


def install_held_back(cwd_path: Path, scratch: "Path | None" = None) -> bool:
    """True when the last install means a new one shouldn't start yet.

    A success that made no node_modules holds back for good (nothing to install).
    A refusal or failure holds back for FAILED_RETRY_SECONDS.
    """
    result = read_install_result(cwd_path, scratch)
    if result is None:
        return False
    if result.get("ok"):
        return bool(result.get("empty"))
    age = _marker_age_seconds(_result_path(cwd_path, scratch))
    return age is not None and age <= FAILED_RETRY_SECONDS


def _run_install(cmd: str, cwd_path: Path, reason: str) -> None:
    """Run an install/repair command and report the outcome. Never raises.

    Shared by the absent-tree install and the truncation repair so the two report
    identically — the only difference a user should see is why it ran. The lock is
    taken first and held through the free-space gate and npm, so no second install,
    and no reclamation started by another worktree's install, overlaps this one.
    """
    sweep_stale_install_locks()
    if not acquire_install_lock(cwd_path):
        # Another install is already running in this worktree.
        return

    log_path = _scratch_marker(INSTALL_LOG_PREFIX, _worktree_digest(str(cwd_path))).with_suffix(".log")
    try:
        _clear_result(cwd_path)
        # Pre-install free-space gate (dev-env#364) — refuse rather than truncate.
        if not _gate_install(cmd, str(cwd_path)):
            _record_result(cwd_path, False, f"`{cmd}` was refused: too little free disk space")
            return
        try:
            code, elapsed = run_bounded(
                cmd, str(cwd_path), log_path, INSTALL_TIMEOUT_SECONDS,
                on_start=lambda pid: add_lock_holder(cwd_path, pid),
            )
        except OSError as e:
            text = f"{reason} `{cmd}` could not start: {e}"
            _record_result(cwd_path, False, text)
            _emit(f"[worktree-npm-install] {text}")
            return

        if code == 0:
            _record_result(cwd_path, True, f"`{cmd}` finished in {elapsed:.0f} s")
            _emit(
                f"[worktree-npm-install] {reason} `{cmd}` finished in {elapsed:.0f} s. "
                "node_modules is ready."
            )
        elif code is None:
            text = (
                f"`{cmd}` was still running after {INSTALL_TIMEOUT_SECONDS} s and was "
                f"stopped, so node_modules is incomplete. Log: {log_path}"
            )
            _record_result(cwd_path, False, text)
            _emit(f"[worktree-npm-install] {reason} {text} Run `npm ci` in this worktree before testing.")
        else:
            text = f"`{cmd}` failed (exit {code}) after {elapsed:.0f} s. Log: {log_path}"
            _record_result(cwd_path, False, text)
            _emit(
                f"[worktree-npm-install] {reason} {text} Run it manually before testing.\n"
                f"{_log_tail(log_path)}"
            )
    finally:
        release_install_lock(cwd_path)


def _wait_command(cwd_path: Path) -> str:
    script = Path(__file__).resolve().as_posix()
    return f'py -3 "{script}" --wait "{cwd_path.as_posix()}"'


def install_notice(cwd_path: Path, scratch: "Path | None" = None) -> "str | None":
    """The model-facing notice worktree-npm-notice.py emits, or None.

    Fires while an install is running here; while node_modules is absent and an
    install is about to start (the async install entry starts at the same moment and
    may not hold the lock yet); and once after an install that was refused or failed.
    """
    nm_present = (cwd_path / "node_modules").exists()
    wait = (
        "Before running tests, builds, lint, a dev server, `npx`, `npm install`, or "
        "`git commit` (its hook lints), wait for it: run "
        f"`{_wait_command(cwd_path)}` with run_in_background. It returns when the "
        "install ends and prints how it ended. Don't start your own install meanwhile."
    )
    if install_running(cwd_path, scratch):
        return (
            "[worktree-npm-install] npm is installing packages in this worktree in the "
            f"background. {wait}"
        )
    if nm_present:
        return None
    result = read_install_result(cwd_path, scratch)
    if result is not None and not result.get("ok"):
        if not install_held_back(cwd_path, scratch):
            result = None  # the retry window is over: an install starts on this event
        elif result.get("reported"):
            return None
        else:
            result["reported"] = True
            _write_marker(_result_path(cwd_path, scratch), json.dumps(result))
            return (
                "[worktree-npm-install] node_modules is absent here, and the last "
                f"background install didn't complete: {result.get('text', '')}. Check "
                "free disk space (`df -h /c`), then run `npm ci` (or `npm install` "
                "without a package-lock.json) in this worktree before testing."
            )
    if result is not None and result.get("empty"):
        return None
    return (
        "[worktree-npm-install] node_modules is absent here, and the background install "
        f"hook starts on this event. {wait}"
    )


def wait_for_install(cwd_path: Path, scratch: "Path | None" = None,
                     poll: float = WAIT_POLL_SECONDS,
                     start_window: float = WAIT_FOR_START_SECONDS) -> str:
    """`--wait` mode: block until this worktree's install ends; return a state line.

    Waits while the install lock has a live holder. Before any install is seen, it
    waits up to *start_window* for one to take the lock, unless node_modules is
    already there. It never waits past the install's own bound plus a margin.
    """
    begin = time.monotonic()
    deadline = begin + INSTALL_TIMEOUT_SECONDS + WAIT_MARGIN_SECONDS
    seen = False
    while time.monotonic() < deadline:
        if install_running(cwd_path, scratch):
            seen = True
        elif seen or (cwd_path / "node_modules").exists() or time.monotonic() - begin >= start_window:
            break
        time.sleep(poll)
    if install_running(cwd_path, scratch):
        return (
            "[worktree-npm-install] the install is still running after the wait limit. "
            "Check its log in ~/.claude/scratch (nm_install_*.log)."
        )
    result = read_install_result(cwd_path, scratch)
    if (cwd_path / "node_modules").exists() and (result is None or result.get("ok")):
        return "[worktree-npm-install] no install is running; node_modules is ready."
    if result is not None and result.get("ok"):
        return f"[worktree-npm-install] {result.get('text', 'install finished')}; there is no node_modules to wait for."
    if result is not None:
        return (
            f"[worktree-npm-install] the install didn't complete: {result.get('text', '')}. "
            "Check free disk space, then run `npm ci` in this worktree."
        )
    return (
        "[worktree-npm-install] no install ran and node_modules is absent. "
        "Run `npm ci` (or `npm install` without a package-lock.json) in this worktree."
    )


def audit_sentinel_key(cwd: str, session_id: str) -> str:
    """Sentinel key for one worktree in one session.

    The path is hashed rather than sanitized so the key is a fixed length and free
    of path separators; collisions across worktrees are not a concern the way they
    would be for a security boundary.

    The `session_id`-absent fallback carries the local date rather than a bare
    constant. A bare constant would make every session-id-less session share one
    key, so the 30-day `cleanup_stale_sentinels` sweep would turn "once per session"
    into "once per month" for that worktree — and a single failed repair would
    silently disable the gate for the whole window. A *unique* fallback has the
    opposite failure: the audit would re-scan on every prompt. The date bounds the
    blind window to a day without reintroducing the per-prompt cost.
    """
    session = session_id or "nosession-" + time.strftime("%Y%m%d")
    return f"{session}_{_worktree_digest(cwd)}"


def _node_modules_is_disposable(cwd_path: Path) -> bool:
    """True when git ignores node_modules — i.e. it is regenerable, not vendored.

    The whole premise that an automatic `npm ci` is safe (ADR-016/ADR-037) is that a
    worktree's node_modules is disposable. A repo that deliberately commits its
    dependency tree breaks that premise, and there the PARTIAL signal is not even
    evidence of damage — a vendored package may legitimately ship without its own
    package.json. Conservative on any error: no answer means no repair.
    """
    try:
        result = subprocess.run(
            ["git", "check-ignore", "-q", "node_modules"],
            cwd=str(cwd_path),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return result.returncode == 0


def _audit_existing_tree(cwd_path: Path, session_id: str) -> None:
    """Classify an existing node_modules, then repair it, flag it, or say nothing.

    Fails open at every step: an unreadable tree, a sentinel that cannot be written,
    or a low-disk refusal all leave the tree exactly as found.
    """
    marker = _hookutil.sentinel_path(
        AUDIT_SENTINEL_PREFIX, audit_sentinel_key(str(cwd_path), session_id)
    )
    if marker.exists():
        return

    # A worktree left in the deferred state must not pay a full scan on every
    # prompt — that is the very cost the audit sentinel exists to bound, and the
    # defer path cannot use that sentinel without also suppressing the re-audit it
    # is waiting for. This marker is keyed by worktree alone and re-checked by age.
    defer_marker = _scratch_marker(DEFER_MARKER_PREFIX, _worktree_digest(str(cwd_path)))
    defer_age = _marker_age_seconds(defer_marker)
    if defer_age is not None and defer_age <= DEFER_RECHECK_SECONDS:
        return

    # Swept only once the audit is actually going to run. Above the early returns it
    # would glob the whole scratch directory on every prompt for the life of every
    # worktree — measured at 20–24 ms against ~8,500 files — which is a real
    # regression against ADR-016's "three Path.exists() checks per prompt".
    _hookutil.cleanup_stale_sentinels(AUDIT_SENTINEL_PREFIX)
    _hookutil.cleanup_stale_sentinels(DEFER_MARKER_PREFIX)

    scanned = scan_node_modules(cwd_path / "node_modules")
    if scanned is None:
        return  # could not measure — never advise on a measurement failure
    checked, empty_shells, partials, staging = scanned

    verdict = truncation_verdict(checked, empty_shells, len(partials), staging)

    if verdict == "defer":
        # Somebody's `npm install` is extracting into this tree right now. Half-built
        # packages are indistinguishable from truncated ones, so defer rather than
        # run `npm ci` over a live install. The audit sentinel stays unset so the
        # next prompt re-audits once the install lands; the defer marker bounds how
        # often that costs a scan.
        _write_marker(defer_marker)
        return

    try:
        defer_marker.unlink()
    except OSError:
        pass

    if verdict == "ok":
        return

    # Written *before* acting, not after: a repair that fails must not retry on every
    # prompt for the rest of the session. If it cannot be written we do not act — for
    # a destructive repair, "fail open" has to mean "do not repair", not "repair
    # without a record". The write most plausibly fails on a full disk, which is
    # exactly when an unbounded repair loop would do the most damage.
    if not _write_marker(marker):
        return

    if verdict == "advise":
        # These arms cannot converge on their own: a benign-but-high empty-shell
        # ratio is not something the user can act on, so re-emitting every session
        # forever would be pure noise. Once per worktree (the 30-day sentinel sweep
        # is the outer bound) is enough to surface it.
        advised = _scratch_marker(
            ADVISE_MARKER_PREFIX, _worktree_digest(str(cwd_path))
        )
        if advised.exists():
            return
        _write_marker(advised)

        if checked == 0:
            detail = "it contains no package directories at all"
        else:
            pct = empty_shells / checked * 100
            detail = (
                f"{empty_shells} of {checked} package directories are empty ({pct:.0f}%)"
            )
        _emit(
            f"[worktree-npm-install] node_modules looks incomplete — {detail}. "
            "This shape is not distinctive enough to repair automatically (ADR-142), "
            "so nothing was changed. If tests fail on a missing or malformed module, "
            "run `npm ci` in this worktree. "
            "See docs/REFERENCE.md → Disk-Full (ENOSPC) Recovery."
        )
        return

    # verdict == "repair" — the PARTIAL signal, the one with a measured
    # false-positive rate and a confirmed known-bad reference (dev-env#945).
    shown = ", ".join(partials[:5])
    if len(partials) > 5:
        shown += f", and {len(partials) - 5} more"

    if not (cwd_path / "package-lock.json").exists():
        _emit(
            f"[worktree-npm-install] node_modules is truncated — {len(partials)} "
            f"package(s) present but missing their own package.json ({shown}). "
            "No package-lock.json here, so the clean-slate `npm ci` repair is not "
            "available — run `npm install` in this worktree before testing."
        )
        return

    if not _node_modules_is_disposable(cwd_path):
        _emit(
            f"[worktree-npm-install] node_modules looks truncated — {len(partials)} "
            f"package(s) present but missing their own package.json ({shown}) — but "
            "git does not ignore node_modules here, so this tree may be deliberately "
            "vendored. Not repairing automatically: `npm ci` would delete it. "
            "Run `npm ci` yourself if the tree really is disposable."
        )
        return

    # _run_install repairs through the same free-space ladder a fresh install uses
    # (ADR-045), inside the install lock: reinstalling onto a near-full disk is how
    # the truncation got here.
    _run_install(
        f"npm ci {NPM_FLAGS}",
        cwd_path,
        f"node_modules was truncated ({len(partials)} package(s) missing their own "
        f"package.json: {shown}); repair:",
    )


def main() -> None:
    _hookutil.record_heartbeat("worktree-npm-install")
    payload = load_hook_input() or {}
    cwd = payload.get("cwd", "") or ""
    session_id = payload.get("session_id", "") or ""

    if not cwd:
        return

    cwd_path = Path(cwd)
    if not is_eligible_worktree(cwd_path):
        return

    # While an install runs here its half-extracted tree is not something to audit
    # or reinstall over; the install reports for itself.
    if install_running(cwd_path):
        return

    # node_modules present is necessary but not sufficient — a tree that exists can
    # still be truncated (dev-env#970, ADR-142). Audit it, then stop either way.
    if (cwd_path / "node_modules").exists():
        _audit_existing_tree(cwd_path, session_id)
        return

    if install_held_back(cwd_path):
        return

    # Choose npm ci (reproducible) when a lockfile exists, otherwise npm install.
    has_lockfile = (cwd_path / "package-lock.json").exists()
    cmd = f"npm ci {NPM_FLAGS}" if has_lockfile else f"npm install {NPM_FLAGS}"
    _run_install(cmd, cwd_path, "node_modules was absent;")


def is_eligible_worktree(cwd_path: Path) -> bool:
    """A Claude-managed worktree (`.claude/worktrees/<name>`) of an npm repo."""
    parts = cwd_path.parts
    try:
        claude_idx = parts.index(".claude")
    except ValueError:
        return False
    if claude_idx + 1 >= len(parts) or parts[claude_idx + 1] != "worktrees":
        return False
    return (cwd_path / "package.json").exists()


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--wait":
        # Run by Claude on the notice's advice, not by Claude Code as a hook, so it
        # is not a hook run: no heartbeat, and its errors are shown.
        print(wait_for_install(Path(sys.argv[2])))
        sys.exit(0)
    try:
        main()
    except Exception:
        # Safe-exit guard: an advisory hook must never block a prompt.
        sys.exit(0)
    finally:
        # Exactly once, on success or error, so messages are never lost or doubled.
        _flush_messages()
