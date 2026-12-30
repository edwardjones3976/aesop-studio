"""Windows Job Objects: contain a task's whole process tree, including detached descendants.

A job created with KILL_ON_JOB_CLOSE terminates every member when it is terminated or its
last handle closes, so even grandchildren whose parent already exited are cleaned up.
On other platforms every function is a no-op returning None/False.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
from ctypes import wintypes

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JobObjectExtendedLimitInformation = 9
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001
PROCESS_SUSPEND_RESUME = 0x0800
CREATE_SUSPENDED = 0x0004


class _IO(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rt", "wt", "ot")]


class _Basic(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]


class _Extended(ctypes.Structure):
    _fields_ = [("Basic", _Basic), ("Io", _IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


if os.name == "nt":
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    _k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    _k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _k32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _nt = ctypes.WinDLL("ntdll")
    _nt.NtResumeProcess.restype = ctypes.c_long
    _nt.NtResumeProcess.argtypes = (wintypes.HANDLE,)
    _k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4


def process_running(pid: int) -> bool | None:
    """A signaled process is finished even if its handle has not yet closed."""
    handle = _k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False if ctypes.get_last_error() == 87 else None
    try:
        state = _k32.WaitForSingleObject(handle, 0)
        return {0: False, 258: True}.get(state)  # WAIT_OBJECT_0 or WAIT_TIMEOUT
    finally:
        _k32.CloseHandle(handle)


def process_identity(pid: int) -> str | None:
    """When this process started. The PID and this value together name one process; a PID alone gets reused.

    None means it could not be read, which proves nothing."""
    if os.name != "nt":
        try:
            with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as f:
                boot = f.read().strip()
            with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
                return f"{boot}:{f.read().rpartition(')')[2].split()[19]}"  # starttime, field 22
        except (OSError, IndexError):
            return None
    handle = _k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        t = [wintypes.FILETIME() for _ in range(4)]
        if not _k32.GetProcessTimes(handle, *(ctypes.byref(x) for x in t)):
            return None
        return str(t[0].dwHighDateTime << 32 | t[0].dwLowDateTime)
    finally:
        _k32.CloseHandle(handle)


def contain(pid: int):
    """Create a kill-on-close job and put pid in it. Returns the job handle, or None if unavailable."""
    if os.name != "nt":
        return None
    job = _k32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _Extended()
    info.Basic.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not _k32.SetInformationJobObject(job, JobObjectExtendedLimitInformation, ctypes.byref(info),
                                        ctypes.sizeof(info)):
        _k32.CloseHandle(job)
        return None
    ph = _k32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
    ok = bool(ph) and bool(_k32.AssignProcessToJobObject(job, ph))
    if ph:
        _k32.CloseHandle(ph)
    if not ok:
        _k32.CloseHandle(job)
        return None
    return job


def start(argv: list[str], creationflags: int = 0, **more):
    """(process, job). On Windows it runs nothing before it is in its job, so nothing that it starts can stay outside.

    The job is None where there is none to have; the process runs all the same, because work matters more than that."""
    if os.name != "nt":
        return subprocess.Popen(argv, creationflags=creationflags, **more), None
    p = subprocess.Popen(argv, creationflags=creationflags | CREATE_SUSPENDED, **more)
    job = contain(p.pid)
    if _resume(p.pid):
        return p, job
    try:  # it has run nothing yet, so it can simply be ended and started once more, the ordinary way
        if not terminate(job):
            p.kill()
        p.wait(10)
    except subprocess.TimeoutExpired:
        raise OSError("Windows did not end the paused program") from None  # to every caller a start that failed
    finally:  # also when Windows refuses to end it: closing its job ends it then
        for pipe in (p.stdin, p.stdout, p.stderr):
            if pipe:
                pipe.close()
        close(job)
    p = subprocess.Popen(argv, creationflags=creationflags, **more)
    return p, contain(p.pid)


def _resume(pid: int) -> bool:
    handle = _k32.OpenProcess(PROCESS_SUSPEND_RESUME, False, pid)
    if not handle:
        return False
    try:
        return _nt.NtResumeProcess(handle) >= 0  # an NTSTATUS: negative is an error
    finally:
        _k32.CloseHandle(handle)


def terminate(job) -> bool:
    return bool(job) and os.name == "nt" and bool(_k32.TerminateJobObject(job, 1))


def close(job) -> None:
    if job and os.name == "nt":
        _k32.CloseHandle(job)
