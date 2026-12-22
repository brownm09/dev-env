#!/usr/bin/env python3
"""Settings-wiring lint: every claude/settings.json hook entry points at a real
script and carries an explicit timeout at or above its per-hook budget
(dev-env#720, ADR-103; authoring rules 1 & 4, docs/REFERENCE.md).

A hook entry that references a script not on the branch blocks the matched tool
call silently (authoring rule 1: `settings.json` + script land in the same commit).
A missing / too-tight `timeout` is the flip side of the invisibility this
initiative fixes: Claude Code's default hook timeout kills a slow hook mid-run,
so a hook doing real subprocess work (git/gh) under a tight bound is silently
truncated (gotcha #5). This gate enforces, for EVERY (event, matcher, hook) entry:

  1. the command resolves to a `<name>.py` that exists in claude/scripts/, and runs
     through the hook launcher (`pyw -3 <home>/.claude/hook-launch.py <script>`), which
     fails open when the script is missing (dev-env#1146, ADR-148);
  2. an explicit integer `timeout` (seconds) >= the script's budget floor:
       usage-snapshot.py           -> 90  (sized for a refresh removed by dev-env#1299; see ADR-044)
       a hook importing _winsubp    -> 30  (spawns git/gh subprocesses)
       pure-Python (no _winsubp)    -> 10
     `_winsubp` import is the objective subprocess signal (authoring rule 4: any
     subprocess-using hook must import it). Budget is a FLOOR (>=), not an equality:
     a hook may declare a longer timeout, never a shorter one.

The `pyw -3` invocation invariant (authoring rule 3) is deliberately NOT re-checked
here -- `test_hook_static_scans.py`'s `test_all_settings_hooks_use_pyw_and_resolve_to_repo`
already gates it statically (`test_pyw_stdio.py` exercises the real `pyw` stdio behavior). The
resolution check below overlaps that test's resolution half by design: resolving a
script is the precondition for computing its `_winsubp`-based budget, and the plan
names resolution as a wiring-lint requirement.

change here beyond any new script's budget classification. PR9 (dev-env#620)
additionally added `test_pretooluse_bash_and_powershell_matchers_are_mirrored`
below, and this file's dev-env#763 follow-up added the PostToolUse-family
sibling `test_posttooluse_bash_and_powershell_matchers_are_mirrored`:
resolution/timeout well-formedness alone doesn't catch a FUTURE hook added to
one matcher (PreToolUse or PostToolUse) and forgotten on the other, so these
dedicated sync checks exist on top of the generic per-entry gates above.

Usage:
    py -3 claude/scripts/tests/test_settings_hook_wiring.py

Exit 0 = all pass.
"""

import importlib.util
import os
import re
import sys

sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

import _hook_wiring as wiring  # noqa: E402

_dispatch_spec = importlib.util.spec_from_file_location("hook_dispatch", wiring.SCRIPTS_DIR / wiring.DISPATCHER_NAME)
dispatch = importlib.util.module_from_spec(_dispatch_spec)
_dispatch_spec.loader.exec_module(dispatch)

# Claude Code's timeout runs from process spawn, the dispatcher's budgets from its own
# start, and a start costs up to about 4.3 s under AV here (ADR-151).
DISPATCH_START_MARGIN = 10
# A PreToolUse dispatcher carries every gate's verdict, and output goes out only after the
# slowest handler: if Claude Code kills it at its timeout, a deny already reached is lost.
# So it gets twice the margin, over four times that worst start (dev-env#1180).
PRE_TOOL_START_MARGIN = 20


def start_margin(event: str) -> int:
    return PRE_TOOL_START_MARGIN if event == "PreToolUse" else DISPATCH_START_MARGIN

# Per-hook timeout budget (seconds). See the module docstring.
_PURE_PYTHON_BUDGET = 10
_SUBPROCESS_BUDGET = 30
_USAGE_SNAPSHOT_BUDGET = 90
_USAGE_SNAPSHOT = "usage-snapshot.py"

# Line-anchored `import _winsubp` / `from _winsubp import ...` detector (matches the
# form in test_pyw_stdio.py). Anchored to line-start (after leading whitespace) so a
# commented-out `# import _winsubp` is not matched, and it catches the `from _winsubp
# import X` form a raw `"import _winsubp" in text` substring would miss (dev-env#726
# review).
_WINSUBP_IMPORT_RE = re.compile(r"^\s*(?:import\s+_winsubp\b|from\s+_winsubp\b)", re.MULTILINE)


def _imports_winsubp(script: str) -> bool:
    """True if *script* imports _winsubp (the subprocess-hook marker, rule 4)."""
    path = wiring.SCRIPTS_DIR / script
    if not path.exists():
        return False
    return bool(_WINSUBP_IMPORT_RE.search(path.read_text(encoding="utf-8")))


def min_timeout(script: str) -> int:
    """The timeout floor (seconds) a wired entry for *script* must declare."""
    if script == _USAGE_SNAPSHOT:
        return _USAGE_SNAPSHOT_BUDGET
    if _imports_winsubp(script):
        return _SUBPROCESS_BUDGET
    return _PURE_PYTHON_BUDGET


# ---------------------------------------------------------------------------
# self-tests
# ---------------------------------------------------------------------------

def test_script_from_command_extracts_basename() -> str:
    cmd = "pyw -3 C:/Users/brown/.claude/scripts/pre-commit-branch-check.py"
    assert wiring.script_from_command(cmd) == "pre-commit-branch-check.py"
    return "pyw -3 <path>/foo.py -> foo.py"


def test_script_from_command_none_when_not_py() -> str:
    assert wiring.script_from_command("echo hello") is None
    return "a command not ending in .py -> None"


def test_min_timeout_usage_snapshot_is_90() -> str:
    assert min_timeout(_USAGE_SNAPSHOT) == 90
    return "usage-snapshot.py budget floor is 90s"


def test_min_timeout_subprocess_is_30() -> str:
    # post-tool-use.py imports _winsubp (git/gh subprocess hook).
    assert min_timeout("post-tool-use.py") == 30, min_timeout("post-tool-use.py")
    return "a _winsubp-importing hook (post-tool-use.py) budget floor is 30s"


def test_min_timeout_pure_python_is_10() -> str:
    # turn-count-hook.py does no subprocess work (no _winsubp import).
    assert min_timeout("turn-count-hook.py") == 10, min_timeout("turn-count-hook.py")
    return "a pure-Python hook (turn-count-hook.py) budget floor is 10s"


def test_winsubp_import_regex() -> str:
    assert _WINSUBP_IMPORT_RE.search("import _winsubp")
    assert _WINSUBP_IMPORT_RE.search("import _winsubp  # noqa: F401")
    assert _WINSUBP_IMPORT_RE.search("from _winsubp import apply")  # the form a substring check missed
    assert _WINSUBP_IMPORT_RE.search("    import _winsubp")         # indented
    assert not _WINSUBP_IMPORT_RE.search("# import _winsubp")       # commented out
    assert not _WINSUBP_IMPORT_RE.search("import _winsubp_other")   # word boundary
    return "anchored regex matches import/from _winsubp, ignores commented lines + _winsubp_other"


# ---------------------------------------------------------------------------
# repo-wide gates
# ---------------------------------------------------------------------------

def test_every_command_resolves_to_existing_script() -> str:
    settings = wiring.load_settings()
    entries = wiring.hook_entries(settings)
    bad = []
    for e in entries:
        if e.script is None:
            bad.append(f"{e.event}/{e.matcher}: command resolves to no .py -> {e.command!r}")
        for script in e.scripts:  # a dispatcher and every handler it runs (dev-env#851)
            if not (wiring.SCRIPTS_DIR / script).exists():
                bad.append(f"{e.event}/{e.matcher}: {script} not found in claude/scripts/")
    assert not bad, "Hook commands not resolving to an existing script:\n  " + "\n  ".join(bad)
    return f"all {len(entries)} hook entries resolve to an existing claude/scripts/*.py"


_SCRIPT_TOKEN = re.escape(wiring.SCRIPTS_PREFIX) + r"[\w.-]+\.py"
# The launcher runs one hook script, or the dispatcher followed by one or more
# handler scripts it runs in-process (dev-env#851, ADR-151).
LAUNCHED_COMMAND_RE = re.compile(
    r"^pyw -3 " + re.escape(wiring.LAUNCHER_PATH) + " "
    + r"(?:(?!" + re.escape(wiring.SCRIPTS_PREFIX + wiring.DISPATCHER_NAME) + r"$)" + _SCRIPT_TOKEN
    + r"|" + re.escape(wiring.SCRIPTS_PREFIX + wiring.DISPATCHER_NAME)
    + r"(?: --event (?:UserPromptSubmit|Stop|PreToolUse))?(?: " + _SCRIPT_TOKEN + r")+)$"
)
# The event a dispatcher command combines for (dev-env#1179); none means PostToolUse.
_DISPATCH_EVENT_RE = re.compile(r" --event (\S+)")


def test_every_command_goes_through_launcher() -> str:
    """Every hook runs through the hook launcher, which fails open when the script is
    missing (dev-env#1146, ADR-148). A command naming the script directly would make
    pyw exit 2 -- a machine-wide block -- the moment that script is absent."""
    settings = wiring.load_settings()
    entries = wiring.hook_entries(settings)
    assert entries, "no hook entries parsed from the shared settings -- a vacuous pass"
    bad = [
        f"{e.event}/{e.matcher}: {e.command!r}"
        for e in entries
        if not LAUNCHED_COMMAND_RE.match(e.command)
    ]
    assert not bad, (
        "Hook commands not in the `pyw -3 <launcher> <script>` form (ADR-148):\n  " + "\n  ".join(bad)
    )
    launcher_src = wiring.SCRIPTS_DIR / "_hook_launch.py"
    assert launcher_src.is_file(), f"the launcher source {launcher_src} is missing"
    return f"all {len(entries)} hook entries run through hook-launch.py"


def test_launcher_form_rejects_direct_command() -> str:
    """Known-bad reference for the form check above: the pre-ADR-148 direct form."""
    assert not LAUNCHED_COMMAND_RE.match(f"pyw -3 {wiring.SCRIPTS_PREFIX}foo.py")
    assert LAUNCHED_COMMAND_RE.match(f"pyw -3 {wiring.LAUNCHER_PATH} {wiring.SCRIPTS_PREFIX}foo.py")
    assert LAUNCHED_COMMAND_RE.match(
        "pyw -3 C:/Users/brown/.claude/hook-launch.py C:/Users/brown/.claude/scripts/foo.py"
    ), "the derived regex must still match the literal shipped form"
    dispatch = wiring.SCRIPTS_PREFIX + wiring.DISPATCHER_NAME
    assert LAUNCHED_COMMAND_RE.match(
        f"pyw -3 {wiring.LAUNCHER_PATH} {dispatch} {wiring.SCRIPTS_PREFIX}a.py {wiring.SCRIPTS_PREFIX}b.py"
    ), "the dispatcher form must be accepted"
    assert not LAUNCHED_COMMAND_RE.match(f"pyw -3 {wiring.LAUNCHER_PATH} {dispatch}"), \
        "a dispatcher with no handlers is a mistake, not a hook"
    assert not LAUNCHED_COMMAND_RE.match(
        f"pyw -3 {wiring.LAUNCHER_PATH} {wiring.SCRIPTS_PREFIX}a.py {wiring.SCRIPTS_PREFIX}b.py"
    ), "two scripts without the dispatcher would run only the first"
    return "direct form rejected, launcher and dispatcher forms accepted, malformed dispatcher forms rejected"


def test_every_entry_has_timeout_at_or_above_budget() -> str:
    settings = wiring.load_settings()
    entries = wiring.hook_entries(settings)
    bad = []
    for e in entries:
        if e.script is None:
            continue  # already reported by the resolution gate
        # A dispatcher runs its handlers concurrently, so its floor is the largest of their
        # budgets plus the start margin (test_dispatcher_commands_are_well_formed).
        floor = min_timeout(e.script)
        if e.script == wiring.DISPATCHER_NAME:
            floor = max(dispatch.budget_for(s[:-3]) for s in e.scripts[1:]) + start_margin(e.event)
        t = e.timeout
        if not isinstance(t, int) or isinstance(t, bool):
            bad.append(f"{e.event}/{e.matcher}:{e.script}: timeout is {t!r}, expected an int >= {floor}")
        elif t < floor:
            bad.append(f"{e.event}/{e.matcher}:{e.script}: timeout {t}s < budget floor {floor}s")
    assert not bad, "Hook entries with a missing / too-tight timeout:\n  " + "\n  ".join(bad)
    return f"all {len(entries)} hook entries declare an explicit timeout >= their budget floor"


def dispatcher_problems(entry) -> list:
    """What is wrong with a dispatcher *entry*'s handler list and budgets (ADR-151)."""
    handlers = list(entry.scripts[1:])
    problems = []
    if not handlers:
        problems.append("no handlers")
    for bad in (wiring.DISPATCHER_NAME, "_hook_launch.py", wiring.LAUNCHER_NAME):
        if bad in handlers:
            problems.append(f"{bad} listed as a handler")
    repeats = sorted({h for h in handlers if handlers.count(h) > 1})
    if repeats:
        problems.append(f"repeated handlers {repeats}")
    # With no --event it combines as PostToolUse, which also serves PostToolUseFailure (stage 1).
    named = _DISPATCH_EVENT_RE.search(entry.command)
    if named and named.group(1) != entry.event:
        problems.append(f"combines output for {named.group(1)}, but is wired to {entry.event}")
    # dev-env#1180: PreToolUse needs its own contract, or a deny would go out as PostToolUse JSON.
    if not named and entry.event in ("UserPromptSubmit", "Stop", "PreToolUse"):
        problems.append(f"wired to {entry.event} without --event {entry.event}")
    for h in handlers:
        if (wiring.SCRIPTS_DIR / h).exists() and dispatch.budget_for(h[:-3]) < min_timeout(h):
            problems.append(f"{h}: dispatcher budget {dispatch.budget_for(h[:-3])}s < its floor {min_timeout(h)}s")
    if handlers:
        margin = start_margin(entry.event)
        need = max(dispatch.budget_for(h[:-3]) for h in handlers) + margin
        if not isinstance(entry.timeout, int) or entry.timeout < need:
            problems.append(f"timeout {entry.timeout!r} < largest budget + {margin}s = {need}s")
    return problems


def test_dispatcher_commands_are_well_formed() -> str:
    """Each dispatcher entry runs distinct real handlers, never itself or the launcher,
    each budget at or above that handler's floor, and its timeout clears the largest
    budget by the start margin (a dispatcher killed at its timeout loses every handler)."""
    entries = [e for e in wiring.hook_entries(wiring.load_settings()) if e.script == wiring.DISPATCHER_NAME]
    assert entries, "expected the PostToolUse dispatcher entries (ADR-151) -- found none"
    bad = [f"{e.event}/{e.matcher}: {p}" for e in entries for p in dispatcher_problems(e)]
    assert not bad, "Malformed dispatcher entries:\n  " + "\n  ".join(bad)
    return f"{len(entries)} dispatcher entries: distinct handlers, budgets at or above floors, timeouts with margin"


def test_dispatcher_check_flags_known_bad() -> str:
    """Known-bad references, so the check above cannot pass vacuously."""
    def entry(scripts, timeout=100, event="PostToolUse", command=""):
        return wiring.HookEntry(event, "Bash", command, scripts[0], timeout, tuple(scripts))

    d = wiring.DISPATCHER_NAME
    assert dispatcher_problems(entry([d, "usage-snapshot.py", "post-tool-use.py"])) == []
    assert dispatcher_problems(entry([d])), "no handlers"
    assert dispatcher_problems(entry([d, d, "post-tool-use.py"])), "the dispatcher as its own handler"
    assert dispatcher_problems(entry([d, "post-tool-use.py", "post-tool-use.py"])), "a repeated handler"
    assert dispatcher_problems(entry([d, "usage-snapshot.py"], timeout=90)), "no start margin"
    # dev-env#1179: the --event a dispatcher combines for must be the event it is wired to.
    stop = [d, "token-tracker.py"]
    assert dispatcher_problems(entry(stop, 40, "Stop", f"{d} --event Stop token-tracker.py")) == []
    assert dispatcher_problems(entry(stop, 40, "Stop", f"{d} token-tracker.py")), "Stop wired with no --event"
    assert dispatcher_problems(entry(stop, 40, "UserPromptSubmit", f"{d} --event Stop token-tracker.py")), \
        "--event naming another event"
    assert not LAUNCHED_COMMAND_RE.match(
        f"pyw -3 {wiring.LAUNCHER_PATH} {wiring.SCRIPTS_PREFIX}{d} --event Bogus {wiring.SCRIPTS_PREFIX}a.py"
    ), "an unknown --event"
    # dev-env#1180: PreToolUse dispatchers, and the docker-start budget that sets their timeout.
    pre = [d, "pre-tool-use-docker-start.py", "pre-auto-merge-checkpoint-gate.py"]
    assert dispatcher_problems(entry(pre, 190, "PreToolUse", f"{d} --event PreToolUse x.py")) == []
    assert dispatcher_problems(entry(pre, 190, "PreToolUse", f"{d} x.py")), "PreToolUse wired with no --event"
    assert dispatcher_problems(entry(pre, 189, "PreToolUse", f"{d} --event PreToolUse x.py")), \
        "a timeout under docker-start's 170 s budget plus the 20 s PreToolUse margin"
    assert dispatcher_problems(entry(pre, 180, "PostToolUse", f"{d} x.py")) == [], \
        "other events keep the 10 s margin"
    assert LAUNCHED_COMMAND_RE.match(
        f"pyw -3 {wiring.LAUNCHER_PATH} {wiring.SCRIPTS_PREFIX}{d} --event PreToolUse {wiring.SCRIPTS_PREFIX}a.py"
    ), "--event PreToolUse is a known event"
    return ("no handlers, self-dispatch, a repeat, a missing margin, a missing or wrong --event and an "
            "unknown one are all flagged; good entries are not")


# PreToolUse hooks exempt from the Bash/PowerShell mirror below. The mirror
# exists so a *safety* check can't be bypassed by running the same command via
# the other tool. An approve-only hook carries no safety check: it can only emit
# `permissionDecision: "allow"` or no decision, never deny/ask/block. Leaving one
# off a matcher therefore removes nothing but an approval -- the command there
# just gets the normal permission prompt -- so mirroring it would only add a
# guaranteed no-op spawn to every call on the other matcher. An entry here must
# be Bash-only (asserted below), and must be a hook that never blocks; adding a
# hook that can deny or block here would reopen dev-env#620's bypass.
APPROVE_ONLY_PRETOOLUSE_HOOKS = frozenset({
    # ADR-147: lexer models POSIX shell only, so it makes no decision for a
    # PowerShell command; wiring it there was a no-op paid on every call
    # (PR #1135 review finding 4).
    "pre-tool-use-scratch-rm-allow.py",
})


def test_pretooluse_bash_and_powershell_matchers_are_mirrored() -> str:
    """dev-env#620 (ADR-071 Amendment 4): PowerShell is a fully sanctioned way
    to run the same git/gh commands Bash can, so every PreToolUse safety hook
    wired under the `Bash` matcher must also be wired under `PowerShell` --
    otherwise a hook silently stops applying the instant the same command is
    run via the other tool. Nothing before this test asserted the two matcher
    groups stay in sync; a future PR adding a 13th hook to one matcher and
    forgetting the other would otherwise pass every other check in this file
    (each entry it DOES have is still well-formed) while silently reopening
    the exact bypass dev-env#620 closed.

    Approve-only hooks (`APPROVE_ONLY_PRETOOLUSE_HOOKS`) are exempt: they carry
    no safety check, so there is nothing to bypass. The exemption is explicit
    and by name, and an exempt hook must not be wired under PowerShell at all,
    so a stale entry can't silently widen it.
    """
    settings = wiring.load_settings()
    entries = wiring.hook_entries(settings)
    bash_scripts = {s for e in entries if e.event == "PreToolUse" and e.matcher == "Bash" for s in e.scripts}
    powershell_scripts = {s for e in entries if e.event == "PreToolUse" and e.matcher == "PowerShell" for s in e.scripts}
    assert bash_scripts, "expected at least one PreToolUse/Bash hook entry -- found none"
    assert powershell_scripts, "expected at least one PreToolUse/PowerShell hook entry -- found none"
    exempt_wired = APPROVE_ONLY_PRETOOLUSE_HOOKS & bash_scripts
    assert exempt_wired == APPROVE_ONLY_PRETOOLUSE_HOOKS, (
        "APPROVE_ONLY_PRETOOLUSE_HOOKS names a hook not wired under PreToolUse/Bash "
        f"(stale exemption): {sorted(APPROVE_ONLY_PRETOOLUSE_HOOKS - bash_scripts)}"
    )
    exempt_on_powershell = APPROVE_ONLY_PRETOOLUSE_HOOKS & powershell_scripts
    assert not exempt_on_powershell, (
        f"approve-only hook(s) wired under PreToolUse/PowerShell, where they are a no-op: {sorted(exempt_on_powershell)}"
    )
    for name in sorted(APPROVE_ONLY_PRETOOLUSE_HOOKS):
        # Cheap structural check that the exempt hook really can't block: it
        # never reaches the blocking emitter or an exit-2.
        source = (wiring.SCRIPTS_DIR / name).read_text(encoding="utf-8")
        for marker in ("emit_block(", "exit(2)"):
            assert marker not in source, f"approve-only hook {name} contains {marker!r} -- it can block, so it must be mirrored"
    mirrored = bash_scripts - APPROVE_ONLY_PRETOOLUSE_HOOKS
    only_bash = mirrored - powershell_scripts
    only_powershell = powershell_scripts - mirrored
    assert not only_bash, f"wired under PreToolUse/Bash but missing from PreToolUse/PowerShell: {sorted(only_bash)}"
    assert not only_powershell, f"wired under PreToolUse/PowerShell but missing from PreToolUse/Bash: {sorted(only_powershell)}"
    return (
        f"PreToolUse Bash and PowerShell matchers wire the identical {len(mirrored)}-script safety set "
        f"({len(APPROVE_ONLY_PRETOOLUSE_HOOKS)} approve-only hook(s) Bash-only by design)"
    )


def test_posttooluse_bash_and_powershell_matchers_are_mirrored() -> str:
    """dev-env#763: PowerShell is a fully sanctioned way to run the same
    git/gh commands Bash can, so every PostToolUse safety/advisory hook wired
    under the `Bash` matcher must also be wired under `PowerShell` -- otherwise
    a hook silently stops applying the instant the same command is run via the
    other tool. Mirrors the PreToolUse family's identical guarantee
    (`test_pretooluse_bash_and_powershell_matchers_are_mirrored`, dev-env#620).
    Nothing before this test asserted the two PostToolUse matcher groups stay
    in sync; a future PR adding an 11th hook to one matcher and forgetting the
    other would otherwise pass every other check in this file (each entry it
    DOES have is still well-formed) while silently reopening the exact bypass
    dev-env#763 closed.
    """
    settings = wiring.load_settings()
    entries = wiring.hook_entries(settings)
    bash_scripts = {s for e in entries if e.event == "PostToolUse" and e.matcher == "Bash" for s in e.scripts}
    powershell_scripts = {s for e in entries if e.event == "PostToolUse" and e.matcher == "PowerShell" for s in e.scripts}
    assert bash_scripts, "expected at least one PostToolUse/Bash hook entry -- found none"
    assert powershell_scripts, "expected at least one PostToolUse/PowerShell hook entry -- found none"
    only_bash = bash_scripts - powershell_scripts
    only_powershell = powershell_scripts - bash_scripts
    assert not only_bash, f"wired under PostToolUse/Bash but missing from PostToolUse/PowerShell: {sorted(only_bash)}"
    assert not only_powershell, f"wired under PostToolUse/PowerShell but missing from PostToolUse/Bash: {sorted(only_powershell)}"
    return f"PostToolUse Bash and PowerShell matchers wire the identical {len(bash_scripts)}-script set"


def main() -> int:
    tests = [
        ("script_from_command extracts basename", test_script_from_command_extracts_basename),
        ("script_from_command None when not .py", test_script_from_command_none_when_not_py),
        ("min_timeout usage-snapshot = 90", test_min_timeout_usage_snapshot_is_90),
        ("min_timeout subprocess = 30", test_min_timeout_subprocess_is_30),
        ("min_timeout pure-Python = 10", test_min_timeout_pure_python_is_10),
        ("_winsubp import regex (anchored)", test_winsubp_import_regex),
        ("every command resolves to an existing script", test_every_command_resolves_to_existing_script),
        ("every command goes through hook-launch.py (ADR-148)", test_every_command_goes_through_launcher),
        ("launcher form check rejects the direct form", test_launcher_form_rejects_direct_command),
        ("every entry timeout >= budget", test_every_entry_has_timeout_at_or_above_budget),
        ("dispatcher commands well-formed (ADR-151)", test_dispatcher_commands_are_well_formed),
        ("dispatcher check flags known-bad commands", test_dispatcher_check_flags_known_bad),
        ("PreToolUse Bash/PowerShell matchers mirrored (dev-env#620)", test_pretooluse_bash_and_powershell_matchers_are_mirrored),
        ("PostToolUse Bash/PowerShell matchers mirrored (dev-env#763)", test_posttooluse_bash_and_powershell_matchers_are_mirrored),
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
