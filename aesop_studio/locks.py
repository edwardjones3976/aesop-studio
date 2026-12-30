"""Studio's locks. They count what each thread holds, so that nothing waits for room on a full disk while it keeps others
out: the page would then wait for that lock too, instead of saying that the disk is full. Every module takes its locks
from here (tests/test_real_use.py checks it)."""
from __future__ import annotations

import threading

_mine = threading.local()


def held() -> int:
    """How many of these locks the current thread holds."""
    return getattr(_mine, "n", 0)


class _Counted:
    def __enter__(self):
        self._lock.acquire()
        _mine.n = held() + 1
        return self

    def __exit__(self, *_):
        _mine.n -= 1
        self._lock.release()


class Lock(_Counted):
    def __init__(self):
        self._lock = threading.Lock()


class RLock(_Counted):
    def __init__(self):
        self._lock = threading.RLock()


class Condition(threading.Condition):
    def __enter__(self):
        entered = super().__enter__()
        _mine.n = held() + 1
        return entered

    def __exit__(self, *why):
        _mine.n -= 1
        return super().__exit__(*why)
