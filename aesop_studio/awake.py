"""Keeps Windows from going to sleep by itself while Studio works, and counts time without the time the PC slept.

A build can run for an hour without anyone touching the mouse or the keyboard, and that is all Windows looks at. While
at least one holding() is open, Studio asks Windows to stay up (SetThreadExecutionState). The screen may still turn off,
no power setting is changed, and Windows drops the request by itself when Studio ends in any way. Nobody can hold up a
sleep that the owner asks for (Start menu, power button), so work that did sleep must not lose that time either.
"""
from __future__ import annotations

import contextlib
import ctypes
import os
import threading
import time

from . import locks

ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
CHECK_S = 5  # how often a time limit looks at the clock

_changed = locks.Condition()
_open = 0
_keeper: threading.Thread | None = None
log = None  # set by the server; takes one line


def _request(flags: int) -> int:
    """The thread's previous state, or 0 when Windows refused. It holds for the calling thread only."""
    call = ctypes.WinDLL("kernel32").SetThreadExecutionState
    call.argtypes, call.restype = [ctypes.c_uint32], ctypes.c_uint32
    return call(flags)


def _keep() -> None:
    """The one thread that talks to Windows, because the request belongs to the thread that made it."""
    asked, told = False, False
    while True:
        with _changed:
            _changed.wait_for(lambda: bool(_open) != asked)
            asked = bool(_open)
        try:
            if asked:
                ok = _request(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            else:
                _request(ES_SYSTEM_REQUIRED)  # the owner's usual idle time starts now, not when the work began
                ok = _request(ES_CONTINUOUS)
        except (OSError, AttributeError):
            ok = 0
        if not ok and not told and log:
            told = True
            log("Windows refused Studio's request to stay awake during work, so the PC may go to sleep in the middle of a task.\n")


@contextlib.contextmanager
def holding():
    """The PC does not go to sleep by itself inside this block."""
    global _open, _keeper
    with _changed:
        _open += 1
        if os.name == "nt" and _keeper is None:
            _keeper = threading.Thread(target=_keep, daemon=True, name="stay-awake")
            _keeper.start()
        _changed.notify_all()
    try:
        yield
    finally:
        with _changed:
            _open -= 1
            _changed.notify_all()


def uptime() -> float:
    """Seconds since the PC started, with the time it slept."""
    if os.name == "nt":
        call = ctypes.WinDLL("kernel32").GetTickCount64
        call.restype = ctypes.c_uint64
        return call() / 1000
    return time.clock_gettime(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))


def now() -> float:
    """Seconds that the PC was awake. Python's own clocks go on during sleep on Windows."""
    if os.name == "nt":
        ticks = ctypes.c_uint64()
        if ctypes.WinDLL("kernel32").QueryUnbiasedInterruptTime(ctypes.byref(ticks)):
            return ticks.value / 1e7
    return time.monotonic()


class Limit:
    """A time limit that stands still while the PC sleeps."""

    def __init__(self, seconds: float):
        self.end, self.began, self.up = now() + seconds, now(), uptime()

    def left(self) -> float:
        return self.end - now()

    def slept(self) -> float:
        """Seconds the PC slept since this limit began."""
        return max(0.0, (uptime() - self.up) - (now() - self.began))

    def watch(self, on_end):
        """Calls on_end once when the time is up. Returns what stops the watching."""
        done = threading.Event()

        def go():
            while (left := self.left()) > 0:
                if done.wait(min(left, CHECK_S)):
                    return
            if not done.is_set():
                on_end()
        threading.Thread(target=go, daemon=True).start()
        return done.set
