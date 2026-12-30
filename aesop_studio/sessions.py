"""Persistent browser sessions for the loopback Studio server.

A session survives server restarts and browser restarts for SESSION_DAYS (sliding: every use renews it).
Only SHA-256 fingerprints of the session cookie and the origin key are written to disk, so the file alone
cannot be replayed as a login. The CSRF token is kept as-is (it is useless without the cookie and key).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path
from contextlib import contextmanager

from . import locks
from .security import atomic_write, profile_user

SESSION_DAYS = 30
_SAVE_EVERY_S = 300  # renewals are written at most this often (each new login is written immediately)


def _h(v: str) -> str:
    return hashlib.sha256(v.encode("utf-8")).hexdigest()


class Sessions:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "sessions.json"
        directory = self.path.parent.resolve(strict=True)
        self.principal = _h(f"{profile_user(directory)}\0{directory}\0{directory.stat().st_ino}")
        self.lock = locks.Lock()
        self.items: dict[str, dict] = {}
        self._saved = 0.0
        self._link: str | None = None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            now = time.time()
            if isinstance(raw, dict) and len(raw) == 1:
                self.items = {k: v for k, v in raw.items() if isinstance(v, dict)
                              and v.get("principal") == self.principal and type(v.get("expires")) in (float, int)
                              and now < v["expires"] <= now + SESSION_DAYS * 86400
                              and isinstance(v.get("key"), str) and isinstance(v.get("csrf"), str)}
        except (OSError, ValueError):
            self.items = {}

    def _save(self, force: bool = False) -> None:
        if not force and time.time() - self._saved < _SAVE_EVERY_S:
            return
        atomic_write(self.path, json.dumps(self.items).encode())
        self._saved = time.time()

    def issue_link(self, publish=lambda code: None) -> str:
        """A new one-use code, which ends the one before it. When publish(code) fails, the one before stays valid."""
        with self.lock:
            code = secrets.token_urlsafe(24)
            publish(code)
            self._link = code
            return code

    @contextmanager
    def active(self, sess: str):
        """Hold only around the local commit. Network waits must remain cancellable."""
        with self.lock:
            item = self.items.get(_h(sess))
            if not item or item["principal"] != self.principal or item["expires"] <= time.time():
                raise PermissionError("Studio sign-in changed")
            yield

    def create(self, code: str = "") -> tuple[str, str, str]:
        """New session: returns (cookie value, csrf token, origin key)."""
        sess, csrf, key = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self.lock:
            if self._link is not None or self.items:
                if not self._link or not code.isascii() or not hmac.compare_digest(code, self._link):
                    raise PermissionError("A fresh desktop link is required")
            self._link = ""
            # The fresh, one-use desktop sign-in replaces the previous session.
            self.items = {_h(sess): {"principal": self.principal, "csrf": csrf, "key": _h(key),
                                     "expires": time.time() + SESSION_DAYS * 86400}}
            self._save(force=True)
        return sess, csrf, key

    def get(self, sess: str | None, *, key: str | None = None) -> dict | None:
        if not sess:
            return None
        with self.lock:
            it = self.items.get(_h(sess))
            if not it or it["principal"] != self.principal or it["expires"] <= time.time():
                return None
            if key is not None and not self.key_ok(it, key):
                return None
            it["expires"] = time.time() + SESSION_DAYS * 86400  # sliding renewal
            self._save()
            return it

    def key_ok(self, it: dict, key: str) -> bool:
        return bool(key) and hmac.compare_digest(_h(key), it["key"])

    def revoke_all(self) -> None:
        with self.lock:
            self._link = ""
            self.items = {}
            try:
                self._save(force=True)
            except OSError:
                # A failed replacement must not restore yesterday's login on the next launch.
                self.path.unlink(missing_ok=True)
                raise
