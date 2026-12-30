"""Protection against a PC that goes down or damages data: a check of the database at every start, and a daily copy."""
from __future__ import annotations

import os
import re
import sqlite3
import time
from pathlib import Path

FOLDER, KEEP, EVERY = "auto-backups", 10, 20 * 3600  # seconds: below a day, so a daily start gets its copy


class DataDamagedError(RuntimeError):
    pass


def _problem(db: Path) -> str | None:
    """What SQLite finds wrong with the file, or None. Only reads."""
    if not db.stat().st_size:
        return "the file is empty"
    con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        found = con.execute("PRAGMA quick_check(1)").fetchone()[0]
        return None if found == "ok" else " ".join(str(found).split())[:200]
    except sqlite3.OperationalError:
        raise  # locked or unreadable says nothing about damage
    except sqlite3.DatabaseError as e:
        return str(e)[:200]
    finally:
        con.close()


def copies(data: Path) -> list[Path]:
    """The automatic copies, oldest first. Only names that daily_copy itself gives, so an owner's file is never one."""
    return sorted(p for p in (data / FOLDER).glob("aesop-*.db") if re.fullmatch(r"aesop-\d{8}-\d{6}\.db", p.name))


def check(data: Path) -> None:
    """Refuse to work on a damaged database: every further write could spread the damage. Nothing is changed."""
    db = data / "aesop.db"
    if not db.exists():
        return
    try:
        problem = _problem(db)
    except (OSError, sqlite3.OperationalError):
        return  # opening the store reports this in its own words
    if not problem:
        return
    good = copies(data)
    if good:
        advice = (f"The newest good copy is {good[-1]}. To go back to it, move aesop.db, aesop.db-wal and aesop.db-shm to "
                  "another folder, then copy it here as aesop.db")
    else:
        advice = "There is no automatic copy yet; look in the backups folder"
    raise DataDamagedError(f"the database {db} is damaged ({problem}). Studio changed nothing. {advice}")


def daily_copy(data: Path, now: float | None = None) -> Path | None:
    """Copy the live database when the newest copy is a day old. A copy counts only after it passed the same check.
    Only the oldest of these automatic copies are removed; backups the owner made are never touched."""
    now = time.time() if now is None else now
    if any(abs(now - p.stat().st_mtime) < EVERY for p in copies(data)):  # any: after a clock set back, the newest is ahead
        return None
    folder = data / FOLDER
    folder.mkdir(exist_ok=True)
    for left in folder.glob("aesop-*.partial"):  # from a PC that went down during a copy
        if re.fullmatch(r"aesop-\d{8}-\d{6}\.partial", left.name):
            left.unlink(missing_ok=True)
    out = folder / time.strftime("aesop-%Y%m%d-%H%M%S.db", time.localtime(now))
    tmp = out.with_suffix(".partial")
    try:
        src, dst = sqlite3.connect(data / "aesop.db", timeout=30), sqlite3.connect(tmp)
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")  # one file that needs no others
        finally:
            dst.close()
            src.close()
        problem = _problem(tmp)
        if problem:
            raise DataDamagedError(f"today's automatic copy of the database failed its check ({problem}); older copies are kept")
        with tmp.open("rb+") as f:
            os.fsync(f.fileno())
        os.utime(tmp, (now, now))
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    for old in [p for p in copies(data) if p != out][:-(KEEP - 1)]:
        old.unlink(missing_ok=True)
    return out
