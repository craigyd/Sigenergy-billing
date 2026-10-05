"""Tests for the sample store, especially the one destructive path it has."""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import store  # noqa: E402


class StoreTestCase(unittest.TestCase):
    """Each test gets its own database directory and its own connection."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self._old_dir, self._old_db = store.DATA_DIR, store.DB_PATH
        store.DATA_DIR = self.folder
        store.DB_PATH = os.path.join(self.folder, "samples.db")
        self._drop_connection()
        store.init()

    def tearDown(self):
        self._drop_connection()
        store.DATA_DIR, store.DB_PATH = self._old_dir, self._old_db
        shutil.rmtree(self.folder, ignore_errors=True)

    def _drop_connection(self):
        conn = getattr(store._thread, "conn", None)
        if conn is not None:
            conn.close()
            store._thread.conn = None

    def seed(self, count, start=None, step_minutes=1):
        start = start or datetime(2026, 10, 1, 0, 0, 0)
        for index in range(count):
            store.add_sample(start + timedelta(minutes=index * step_minutes),
                             100.0 + index, 50.0 + index)
        return start


class RoundTripTests(StoreTestCase):
    def test_a_sample_comes_back_out(self):
        self.seed(1)
        latest = store.latest()
        self.assertAlmostEqual(latest["import_total"], 100.0)
        self.assertAlmostEqual(latest["export_total"], 50.0)

    def test_latest_is_the_newest_not_the_last_written(self):
        self.seed(3)
        store.add_sample(datetime(2026, 9, 1), 1.0, 1.0)   # older, written later
        self.assertAlmostEqual(store.latest()["import_total"], 102.0)

    def test_two_readings_in_the_same_second_do_not_both_count(self):
        when = datetime(2026, 10, 1, 0, 0, 0)
        store.add_sample(when, 100.0, 50.0)
        store.add_sample(when, 111.0, 55.0)
        self.assertEqual(store.count(), 1)
        self.assertAlmostEqual(store.latest()["import_total"], 111.0)

    def test_samples_between_includes_the_reading_before_the_window(self):
        # Without it, the first interval of the first day has nothing to
        # subtract from and that day silently starts at zero.
        store.add_sample(datetime(2026, 9, 30, 23, 59), 100.0, 50.0)
        store.add_sample(datetime(2026, 10, 1, 0, 1), 101.0, 50.0)
        rows = store.samples_between(datetime(2026, 10, 1).date(),
                                     datetime(2026, 10, 1).date())
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0], datetime(2026, 9, 30, 23, 59))

    def test_samples_between_carries_the_epoch(self):
        self.seed(1)
        when, epoch, _imp, _exp = store.samples_between(
            datetime(2026, 10, 1).date(), datetime(2026, 10, 1).date())[0]
        self.assertEqual(epoch, int(when.timestamp()))

    def test_samples_between_includes_the_first_reading_after_the_window(self):
        # Otherwise the stretch from the last reading of the window to the next
        # one belongs to no window at all and that energy is never billed.
        store.add_sample(datetime(2026, 10, 1, 23, 50), 100.0, 50.0)
        store.add_sample(datetime(2026, 10, 2, 0, 10), 102.0, 50.0)
        rows = store.samples_between(datetime(2026, 10, 1).date(),
                                     datetime(2026, 10, 1).date())
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1][0], datetime(2026, 10, 2, 0, 10))

    def test_samples_between_stops_at_the_first_reading_after_the_window(self):
        self.seed(1, start=datetime(2026, 10, 1, 12, 0))
        self.seed(3, start=datetime(2026, 10, 3, 12, 0))
        rows = store.samples_between(datetime(2026, 10, 1).date(),
                                     datetime(2026, 10, 1).date())
        self.assertEqual(len(rows), 2, "should take one reading past the window, not all of them")


class ForgetTests(StoreTestCase):
    def test_clearing_deletes_the_readings(self):
        self.seed(5)
        deleted, backup = store.forget_samples()
        self.assertEqual(deleted, 5)
        self.assertEqual(store.count(), 0)
        self.assertIsNotNone(backup)

    def test_the_backup_really_holds_the_readings(self):
        self.seed(5)
        _deleted, backup = store.forget_samples()
        check = sqlite3.connect(backup)
        try:
            self.assertEqual(check.execute("SELECT COUNT(*) FROM samples").fetchone()[0], 5)
        finally:
            check.close()

    def test_clearing_an_empty_store_does_nothing_and_writes_no_backup(self):
        deleted, backup = store.forget_samples()
        self.assertEqual(deleted, 0)
        self.assertIsNone(backup)
        self.assertEqual([f for f in os.listdir(self.folder) if "backup" in f], [])

    def test_clearing_from_a_date_leaves_earlier_readings(self):
        self.seed(3, start=datetime(2026, 10, 1, 12, 0), step_minutes=1)
        self.seed(3, start=datetime(2026, 10, 5, 12, 0), step_minutes=1)
        deleted, _backup = store.forget_samples(since=datetime(2026, 10, 5))
        self.assertEqual(deleted, 3)
        self.assertEqual(store.count(), 3)

    def test_nothing_is_deleted_when_the_backup_does_not_check_out(self):
        self.seed(5)
        original = store.count

        def lying_count():
            return original() + 1          # claim there is one more than there is

        store.count = lying_count
        try:
            with self.assertRaises(RuntimeError):
                store.forget_samples()
        finally:
            store.count = original
        self.assertEqual(store.count(), 5, "readings were deleted despite a failed check")

    def test_a_second_clear_does_not_overwrite_the_first_backup(self):
        self.seed(2)
        _deleted, first = store.forget_samples()
        self.seed(2)
        _deleted, second = store.forget_samples()
        self.assertNotEqual(first, second)
        self.assertTrue(os.path.exists(first))
        self.assertTrue(os.path.exists(second))


if __name__ == "__main__":
    unittest.main(verbosity=2)
