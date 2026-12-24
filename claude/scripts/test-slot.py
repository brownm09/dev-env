#!/usr/bin/env python3
"""test-slot.py -- run a test command once a machine-wide test slot is free.

Purpose: wrap a full test-suite command so at most N suites run at once across every Claude session on this machine (dev-env#1452, ADR-169).

    py -3 ~/.claude/scripts/test-slot.py -- npm test

The exit code is the command's. While it waits, one status line on stderr every
60 s says how many runs are ahead and for how long it has waited. The slot logic,
configuration and defaults are in ``_test_slot.py``.

This script deliberately does not import ``_winsubp``: the command it wraps must
run in the caller's console. ``_winsubp`` adds ``CREATE_NO_WINDOW``, which gives the
child a hidden console of its own, and in a real console its output vanished even
with the caller's handles passed explicitly (measured 2026-12-05 in a Terminal
tab). It is the one named exemption in ``test_hook_static_scans.py``.

On Windows this process puts itself in a job object that kills everything in it
when its last handle closes, so the command and its children die with the wrapper
however the wrapper ends. Without it, killing the wrapper alone freed its slot
while the command ran on (measured 2026-12-05), and two suites then shared a slot.
"""
import ctypes
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from _test_slot import _warn_once, hold_slot, record_exit

USAGE = """usage: test-slot.py [--] COMMAND [ARGS...]

Run COMMAND once a machine-wide test slot is free, and return its exit code.
N is CLAUDE_TEST_SLOTS, else max_slots in ~/.claude/test-slots/config.json, else
a default from core count and free memory; 0 turns the limit off."""

# Characters cmd.exe acts on inside a .cmd or .bat file's arguments; Python's
# argument quoting does not escape them.
CMD_METACHARACTERS = re.compile(r'[&|^%<>]')


def _kill_children_with_me():
    """Windows: join a job that is killed when this process's handle to it closes.

    Children inherit the job, so the command and everything it starts die when
    this wrapper exits for any reason, including ``taskkill /F`` on the wrapper
    alone. Best effort: a failure here only loses that guarantee."""
    if os.name != "nt":
        return None

    class _Basic(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _Extended(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _Basic),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        _warn_once(f"no job object (error {ctypes.get_last_error()}); the command may outlive this wrapper")
        return None
    info = _Extended()
    # KILL_ON_JOB_CLOSE (0x2000): the job's processes die when the wrapper's handle
    # closes. BREAKAWAY_OK (0x800): a process created with CREATE_BREAKAWAY_FROM_JOB
    # may still leave, so a tool that asks to outlive its parent keeps working.
    info.BasicLimitInformation.LimitFlags = 0x2000 | 0x800
    # 9 = JobObjectExtendedLimitInformation
    if not (kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
            and kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess())):
        _warn_once(f"no job object (error {ctypes.get_last_error()}); the command may outlive this wrapper")
        kernel32.CloseHandle(job)
        return None
    return job  # kept open for this process's lifetime


def _wait(proc):
    """``proc.wait()`` in short steps: on Windows an untimed wait blocks in
    ``WaitForSingleObject``, and Ctrl-C reaches Python only after the child exits."""
    while True:
        try:
            return proc.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            pass


def _run(argv):
    """Run ``argv`` and return its exit code. On Ctrl-C the console has signalled
    the command too, so let it clean up and exit; a second Ctrl-C kills it."""
    proc = subprocess.Popen(argv)
    try:
        return _wait(proc)
    except KeyboardInterrupt:
        try:
            _wait(proc)
        except KeyboardInterrupt:
            proc.kill()
            proc.wait()
        return 130


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--"]:
        argv = argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        print(USAGE, file=sys.stderr)
        return 0 if argv else 2
    # Other sessions see this label in their status lines, so it names the
    # directory and program only: arguments can carry a token or a password.
    label = f"{Path.cwd().name}: {Path(argv[0]).name}"[:100]
    # CreateProcess does not search PATHEXT, so `npm` must resolve to npm.cmd here.
    argv[0] = shutil.which(argv[0]) or argv[0]
    if argv[0].lower().endswith((".cmd", ".bat")) and any(CMD_METACHARACTERS.search(a) for a in argv[1:]):
        print(
            f"[test-slot] warning: {Path(argv[0]).name} runs through cmd.exe, which acts on "
            "& | ^ % < > in its arguments; wrap the command as  bash -c '...'  to pass them unchanged",
            file=sys.stderr, flush=True,
        )
    _kill_children_with_me()
    try:
        with hold_slot(label):
            try:
                code = _run(argv)
            except FileNotFoundError:
                print(f"[test-slot] command not found: {argv[0]}", file=sys.stderr)
                code = 127
            record_exit(code)
            return code
    except KeyboardInterrupt:  # Ctrl-C while queued
        return 130


if __name__ == "__main__":
    sys.exit(main())
