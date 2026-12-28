"""The database is checked at every start and copied daily, because a PC can go down or damage data at any time."""
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["AESOP_SIMULATED_ROUTE"] = "1"
os.environ["AESOP_PROBE_OFFLINE"] = "1"

from aesop_studio import safety  # noqa: E402
from aesop_studio.server import App, _lock_data_dir  # noqa: E402
from aesop_studio.store import Store  # noqa: E402
from aesop_studio.tasks import remove_tree  # noqa: E402

DAY = 86400


class TestSafety(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aesop-safe-"))
        store = Store(self.tmp)
        for i in range(400):
            store.x("INSERT INTO kv(k,v) VALUES(?,?)", (f"k{i}", "x" * 500))
        store.close()
        self.db = self.tmp / "aesop.db"
        con = sqlite3.connect(self.db)
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()

    def tearDown(self):
        remove_tree(self.tmp)

    def damage(self):
        raw = bytearray(self.db.read_bytes())
        for at in range(3 * 4096, len(raw) - 4096, 4096):
            raw[at:at + 64] = b"\xff" * 64
        self.db.write_bytes(raw)
        return bytes(raw)

    def test_a_good_database_passes(self):
        safety.check(self.tmp)
        safety.check(self.tmp / "nothing-here")

    def test_a_damaged_database_stops_the_start_and_stays_as_it_is(self):
        copy = safety.daily_copy(self.tmp)
        raw = self.damage()
        with self.assertRaisesRegex(safety.DataDamagedError, "is damaged .*Studio changed nothing") as told:
            App(str(self.tmp), 0)
        self.assertIn(str(copy), str(told.exception))
        self.assertEqual(self.db.read_bytes(), raw)
        _lock_data_dir(str(self.tmp)).close()  # the failed start holds nothing
        for name in ("aesop.db", "aesop.db-wal", "aesop.db-shm"):  # the advice works
            (self.tmp / name).unlink(missing_ok=True)
        shutil.copyfile(copy, self.db)
        store = Store(self.tmp)
        self.assertEqual(store.one("SELECT v FROM kv WHERE k='k399'")["v"], "x" * 500)
        store.close()

    def test_an_emptied_or_foreign_file_is_not_taken_for_a_new_database(self):
        for content in (b"", b"not a database " * 500):
            self.db.write_bytes(content)
            with self.subTest(content=content[:5]), self.assertRaisesRegex(safety.DataDamagedError, "no automatic copy yet"):
                safety.check(self.tmp)

    def test_one_copy_a_day_and_only_old_automatic_copies_go(self):
        mine = self.tmp / "auto-backups" / "mine.zip"
        mine.parent.mkdir()
        mine.write_text("owner's", encoding="utf-8")
        start = 1_800_000_000
        first = safety.daily_copy(self.tmp, start)
        self.assertIsNone(safety.daily_copy(self.tmp, start + 3600))
        for day in range(1, safety.KEEP + 2):
            self.assertIsNotNone(safety.daily_copy(self.tmp, start + day * DAY))
        self.assertEqual(len(safety.copies(self.tmp)), safety.KEEP)
        self.assertFalse(first.exists())
        self.assertTrue(mine.exists())
        self.assertEqual(len(list(mine.parent.iterdir())), safety.KEEP + 1)  # no half-made files

    def test_a_clock_set_back_gives_one_copy_a_day_and_pushes_out_no_good_ones(self):
        ahead = 1_800_000_000
        for day in range(safety.KEEP):
            safety.daily_copy(self.tmp, ahead + day * DAY)
        back = ahead - 100 * DAY
        made = safety.daily_copy(self.tmp, back)
        self.assertTrue(made.exists())  # the newest work is in it, although its name sorts first
        self.assertEqual([safety.daily_copy(self.tmp, back + h * 3600) for h in range(1, 20)], [None] * 19)
        self.assertEqual(len(safety.copies(self.tmp)), safety.KEEP)

    def test_a_cut_off_copy_is_cleared_and_owner_files_stay(self):
        folder = self.tmp / "auto-backups"
        folder.mkdir()
        left = folder / "aesop-20260101-000000.partial"
        mine = [folder / "aesop-before-update.db", folder / "aesop-mine.partial"]
        for p in (left, *mine):
            p.write_text("x", encoding="utf-8")
        for day in range(safety.KEEP + 2):
            safety.daily_copy(self.tmp, 1_800_000_000 + day * DAY)
        self.assertFalse(left.exists())
        self.assertTrue(all(p.exists() for p in mine))
        self.assertNotIn(mine[0], safety.copies(self.tmp))

    def test_a_copy_that_fails_its_check_replaces_nothing(self):
        good = safety.daily_copy(self.tmp, 1_800_000_000)
        with mock.patch.object(safety, "_problem", return_value="broken"), self.assertRaises(safety.DataDamagedError):
            safety.daily_copy(self.tmp, 1_800_000_000 + 2 * DAY)
        self.assertEqual(safety.copies(self.tmp), [good])
        self.assertEqual(list(good.parent.iterdir()), [good])


if __name__ == "__main__":
    unittest.main()
