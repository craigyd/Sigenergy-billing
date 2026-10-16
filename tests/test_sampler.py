"""Tests for the sampler, mainly the power-integration reading mode.

The inverter is not involved: meter.read_power is replaced with a canned value
so the accumulation itself can be checked, which is the part that can be wrong.
"""
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import config, meter, sampler as sampler_module, singleinstance, store  # noqa: E402


POWER_CONFIG = {
    "inverter": {
        "host": "10.0.0.1", "port": 502, "device_id": 1,
        "reading_mode": "power",
        "registers": {"grid_power_kw": {"address": 30005, "words": 2, "scale": 0.001,
                                        "signed": True, "function": "holding",
                                        "import_is_positive": True}},
    },
    "sampling": {"interval_seconds": 60, "max_kw": 30},
}


class PowerSamplerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self._old_dir, self._old_db = store.DATA_DIR, store.DB_PATH
        store.DATA_DIR = self.folder
        store.DB_PATH = os.path.join(self.folder, "samples.db")
        conn = getattr(store._thread, "conn", None)
        if conn is not None:
            conn.close()
            store._thread.conn = None
        store.init()

        self._old_load, self._old_read = config.load, meter.read_power
        config.load = lambda force=False: POWER_CONFIG
        self.power = 0.0
        meter.read_power = lambda cfg: self.power
        self.sampler = sampler_module.Sampler()

    def tearDown(self):
        config.load, meter.read_power = self._old_load, self._old_read
        conn = getattr(store._thread, "conn", None)
        if conn is not None:
            conn.close()
            store._thread.conn = None
        store.DATA_DIR, store.DB_PATH = self._old_dir, self._old_db
        shutil.rmtree(self.folder, ignore_errors=True)

    def take(self, kw, at):
        """Record a reading and return what was actually stored.

        The returned dict from _sample_power is rounded for display; the stored
        totals are not, and they are what every later calculation reads.
        """
        self.power = kw
        self.sampler._sample_power(POWER_CONFIG, at)
        return store.latest()

    def test_the_first_reading_records_no_energy(self):
        result = self.take(3.0, datetime(2026, 10, 1, 12, 0))
        self.assertAlmostEqual(result["import_total"], 0.0)
        self.assertAlmostEqual(result["export_total"], 0.0)

    def test_the_first_reading_still_stores_the_power(self):
        self.take(3.0, datetime(2026, 10, 1, 12, 0))
        self.assertAlmostEqual(store.latest()["power_kw"], 3.0)

    def test_a_steady_two_kw_adds_the_right_energy(self):
        # Five minutes at 2 kW is 2 x 5/60 kWh. Intervals have to stay inside
        # the long-gap limit (six sampling intervals) or nothing is added at all.
        start = datetime(2026, 10, 1, 12, 0)
        self.take(2.0, start)
        result = self.take(2.0, start + timedelta(minutes=5))
        self.assertAlmostEqual(result["import_total"], 2.0 * 5 / 60)
        self.assertAlmostEqual(result["export_total"], 0.0)

    def test_exporting_accumulates_on_the_export_side(self):
        start = datetime(2026, 10, 1, 12, 0)
        self.take(-2.0, start)
        result = self.take(-2.0, start + timedelta(minutes=5))
        self.assertAlmostEqual(result["export_total"], 2.0 * 5 / 60)
        self.assertAlmostEqual(result["import_total"], 0.0)

    def test_totals_keep_climbing_across_several_readings(self):
        start = datetime(2026, 10, 1, 12, 0)
        self.take(1.0, start)
        self.take(1.0, start + timedelta(minutes=5))
        result = self.take(1.0, start + timedelta(minutes=10))
        self.assertAlmostEqual(result["import_total"], 1.0 * 10 / 60)

    def test_nothing_is_added_across_a_long_gap(self):
        # The app was not running, so there is no record of what happened.
        # Assuming the last reading held for eight hours would invent 16 kWh.
        start = datetime(2026, 10, 1, 12, 0)
        self.take(2.0, start)
        result = self.take(2.0, start + timedelta(hours=8))
        self.assertAlmostEqual(result["import_total"], 0.0)

    def test_a_gap_just_inside_the_limit_still_counts(self):
        start = datetime(2026, 10, 1, 12, 0)
        self.take(2.0, start)
        result = self.take(2.0, start + timedelta(seconds=360))  # 6 x 60s
        self.assertAlmostEqual(result["import_total"], 2.0 * 360 / 3600)

    def test_accumulation_survives_a_restart(self):
        start = datetime(2026, 10, 1, 12, 0)
        self.take(2.0, start)
        self.take(2.0, start + timedelta(minutes=5))
        fresh = sampler_module.Sampler()          # as if the app were restarted
        self.power = 2.0
        fresh._sample_power(POWER_CONFIG, start + timedelta(minutes=10))
        self.assertAlmostEqual(store.latest()["import_total"], 2.0 * 10 / 60)

    def test_a_reading_going_backwards_in_time_adds_nothing(self):
        start = datetime(2026, 10, 1, 12, 0)
        self.take(2.0, start)
        result = self.take(2.0, start - timedelta(minutes=5))
        self.assertAlmostEqual(result["import_total"], 0.0)

    def test_the_stored_totals_only_ever_increase(self):
        start = datetime(2026, 10, 1, 12, 0)
        readings = [2.0, -1.0, 3.0, -4.0, 0.0, 1.5]
        last_in = last_out = 0.0
        for index, kw in enumerate(readings):
            result = self.take(kw, start + timedelta(minutes=index))
            self.assertGreaterEqual(result["import_total"], last_in)
            self.assertGreaterEqual(result["export_total"], last_out)
            last_in, last_out = result["import_total"], result["export_total"]

    def test_sample_once_uses_the_power_path_in_power_mode(self):
        self.power = 2.0
        self.sampler.sample_once()
        self.assertIsNotNone(store.latest()["power_kw"])


class CounterModeTests(PowerSamplerTests):
    def setUp(self):
        super().setUp()
        counters = {
            "inverter": {"host": "10.0.0.1", "port": 502, "device_id": 1,
                         "reading_mode": "counters", "registers": {}},
            "sampling": {"interval_seconds": 60, "max_kw": 30},
        }
        config.load = lambda force=False: counters
        self._old_totals = meter.read_totals
        meter.read_totals = lambda cfg: {"import_total": 100.0, "export_total": 50.0}

    def tearDown(self):
        meter.read_totals = self._old_totals
        super().tearDown()

    def test_counter_mode_stores_the_counters_and_no_power(self):
        self.sampler.sample_once()
        latest = store.latest()
        self.assertAlmostEqual(latest["import_total"], 100.0)
        self.assertIsNone(latest["power_kw"])

    # The power-mode cases do not apply here.
    def runTest(self):  # pragma: no cover
        pass


class CounterModeLivePowerTests(PowerSamplerTests):
    """Counter mode also reads grid power, for the live status line only.

    It is what shows the system is working when the vendor's cloud is down, and
    it must never cost the counter reading the bill is made from.
    """

    def setUp(self):
        super().setUp()
        self.counters = {
            "inverter": {"host": "10.0.0.1", "port": 502, "device_id": 1,
                         "reading_mode": "counters",
                         "registers": dict(POWER_CONFIG["inverter"]["registers"])},
            "sampling": {"interval_seconds": 60, "max_kw": 30},
        }
        config.load = lambda force=False: self.counters
        self._old_totals = meter.read_totals
        meter.read_totals = lambda cfg: {"import_total": 100.0, "export_total": 50.0}

    def tearDown(self):
        meter.read_totals = self._old_totals
        super().tearDown()

    def test_the_power_is_stored_with_the_counters(self):
        self.power = -3.2
        self.sampler.sample_once()
        latest = store.latest()
        self.assertAlmostEqual(latest["import_total"], 100.0)
        self.assertAlmostEqual(latest["power_kw"], -3.2)

    def test_a_failed_power_read_still_stores_the_counters(self):
        def refuse(cfg):
            raise meter.MeterError("Grid power: refused")
        meter.read_power = refuse
        self.sampler.sample_once()
        latest = store.latest()
        self.assertAlmostEqual(latest["export_total"], 50.0)
        self.assertIsNone(latest["power_kw"])
        self.assertIsNone(self.sampler.status()["last_error"],
                          "the bill's reading worked, so this is not a meter error")

    def test_no_power_register_means_no_power_read(self):
        del self.counters["inverter"]["registers"]["grid_power_kw"]
        calls = []
        meter.read_power = lambda cfg: calls.append(cfg) or 1.0
        self.sampler.sample_once()
        self.assertEqual(calls, [])
        self.assertIsNone(store.latest()["power_kw"])


def load_tests(loader, tests, pattern):
    """Only run the counter-mode classes' own checks, not the inherited power ones."""
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(PowerSamplerTests))
    suite.addTests(loader.loadTestsFromTestCase(PowerSignTests))
    suite.addTests(loader.loadTestsFromTestCase(SingleInstanceTests))
    for name in ["test_counter_mode_stores_the_counters_and_no_power"]:
        suite.addTest(CounterModeTests(name))
    for name in ["test_the_power_is_stored_with_the_counters",
                 "test_a_failed_power_read_still_stores_the_counters",
                 "test_no_power_register_means_no_power_read"]:
        suite.addTest(CounterModeLivePowerTests(name))
    return suite


if __name__ == "__main__":
    unittest.main(verbosity=2)


class PowerSignTests(unittest.TestCase):
    """read_power must normalise the direction before anything else sees it.

    Vendors disagree about which way round positive means. Get this wrong and
    every kWh is filed backwards - imports billed as exports and the other way
    about - with nothing on screen looking obviously amiss.
    """

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def connect(self):
            return True

        def close(self):
            pass

    def setUp(self):
        self._old_client, self._old_read = meter.ModbusTcpClient, meter._read_one
        meter.ModbusTcpClient = self.FakeClient
        self.raw = 0.0
        meter._read_one = lambda client, spec, device_id, label: self.raw

    def tearDown(self):
        meter.ModbusTcpClient, meter._read_one = self._old_client, self._old_read

    def config_for(self, import_is_positive):
        return {"inverter": {
            "host": "10.0.0.1", "port": 502, "device_id": 1,
            "registers": {"grid_power_kw": {
                "address": 30005, "words": 2, "scale": 0.001, "signed": True,
                "function": "holding", "import_is_positive": import_is_positive}}}}

    def test_import_positive_convention_passes_the_sign_through(self):
        self.raw = 2.5
        self.assertAlmostEqual(meter.read_power(self.config_for(True)), 2.5)

    def test_import_positive_convention_keeps_export_negative(self):
        self.raw = -2.5
        self.assertAlmostEqual(meter.read_power(self.config_for(True)), -2.5)

    def test_export_positive_convention_flips_the_sign(self):
        # Inverter says +2.5 meaning "sending to the grid"; downstream must see
        # -2.5, because everything else treats positive as drawing from it.
        self.raw = 2.5
        self.assertAlmostEqual(meter.read_power(self.config_for(False)), -2.5)

    def test_export_positive_convention_flips_import_too(self):
        self.raw = -2.5
        self.assertAlmostEqual(meter.read_power(self.config_for(False)), 2.5)

    def test_zero_is_zero_either_way(self):
        self.raw = 0.0
        self.assertAlmostEqual(meter.read_power(self.config_for(True)), 0.0)
        self.assertAlmostEqual(meter.read_power(self.config_for(False)), 0.0)


class SingleInstanceTests(unittest.TestCase):
    """Only one copy may sample into a database.

    Two copies in power-integration mode each add the energy since the last
    stored reading, so the same energy is counted twice and the bill climbs
    with nothing on screen looking wrong.
    """

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.path = os.path.join(self.folder, "dashboard.lock")
        self.held = []

    def tearDown(self):
        for lock in self.held:
            lock.release()
        shutil.rmtree(self.folder, ignore_errors=True)

    def take(self):
        lock = singleinstance.SingleInstance(self.path)
        lock.acquire()
        self.held.append(lock)
        return lock

    def test_the_first_copy_gets_the_lock(self):
        self.assertIsNotNone(self.take())

    def test_a_second_copy_is_refused(self):
        self.take()
        with self.assertRaises(singleinstance.AlreadyRunning):
            self.take()

    def test_the_lock_can_be_taken_again_after_it_is_released(self):
        first = self.take()
        first.release()
        self.held.remove(first)
        self.take()          # must not raise

    def test_releasing_twice_is_harmless(self):
        lock = self.take()
        lock.release()
        lock.release()
        self.held.remove(lock)

    def test_it_works_as_a_context_manager(self):
        with singleinstance.SingleInstance(self.path):
            with self.assertRaises(singleinstance.AlreadyRunning):
                singleinstance.SingleInstance(self.path).acquire()
        singleinstance.SingleInstance(self.path).acquire().release()

    def test_the_lock_file_names_the_process_that_held_it(self):
        """Readable once released - Windows denies reads of a locked range."""
        lock = self.take()
        lock.release()
        self.held.remove(lock)
        with open(self.path) as fh:
            self.assertEqual(fh.read(16).strip(), str(os.getpid()))
