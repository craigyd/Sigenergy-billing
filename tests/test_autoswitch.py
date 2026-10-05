"""The app must switch itself to the real counters, unattended.

This is the whole point of the feature: the registers can only be told apart at
the moment energy actually flows through the grid, which for a solar house with
a battery is the middle of the night. Nobody is going to be watching. If this
needs a button pressed, the answer is found and then sits there unused.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import config, meter, sampler as sampler_module, store  # noqa: E402

BLOCK = 30200
IMPORT_REG, EXPORT_REG = 30204, 30216


def base_config(folder):
    return {
        "retailer": {"name": "Test", "currency_symbol": "$"},
        "inverter": {
            "host": "10.0.0.1", "port": 502, "device_id": 247,
            "reading_mode": "power",
            "learn_counters": {"enabled": True, "address": BLOCK, "count": 40,
                               "words": 4, "scale": 0.01},
            "registers": {"grid_power_kw": {
                "address": 30005, "words": 2, "scale": 0.001, "signed": True,
                "function": "holding", "import_is_positive": True}},
        },
        "tariff": {"gst_included": True, "daily_fixed": 1.78,
                   "rates": {"peak": {"import": 0.45, "export": 0.21},
                             "offpeak": {"import": 0.29, "export": 0.16}},
                   "peak_windows": []},
        "billing": {"cycle_start_day": 25},
        "sampling": {"interval_seconds": 60, "max_kw": 30},
        "ui": {"poll_seconds": 5},
    }


class AutoSwitchTests(unittest.TestCase):
    """A simulated night: the house draws from the grid, then sends some back."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self._old = (store.DATA_DIR, store.DB_PATH, config.CONFIG_PATH,
                     config._cached, meter.read_power, meter.read_block)
        store.DATA_DIR = self.folder
        store.DB_PATH = os.path.join(self.folder, "samples.db")
        config.CONFIG_PATH = os.path.join(self.folder, "config.json")
        self._drop()
        store.init()

        config._cached = None
        config.save(base_config(self.folder))

        self.power = 0.0
        self.counters = {a: 100000 for a in range(BLOCK, BLOCK + 40, 4)}
        meter.read_power = lambda cfg: self.power
        meter.read_block = lambda cfg, a, c, w: dict(self.counters)
        self.sampler = sampler_module.Sampler()

    def tearDown(self):
        (store.DATA_DIR, store.DB_PATH, config.CONFIG_PATH,
         config._cached, meter.read_power, meter.read_block) = self._old
        self._drop()
        shutil.rmtree(self.folder, ignore_errors=True)

    def _drop(self):
        conn = getattr(store._thread, "conn", None)
        if conn is not None:
            conn.close()
            store._thread.conn = None

    def run_night(self, minutes_in=20, minutes_out=20, kw=6.0):
        """Draw from the grid for a while, then send some back.

        The import counter is advanced only while importing and the export
        counter only while exporting, exactly as the real registers behave.
        """
        start = datetime(2026, 10, 3, 1, 0)
        step = timedelta(minutes=1)
        at = start
        for minute in range(minutes_in + minutes_out + 1):
            importing = minute < minutes_in
            self.power = kw if importing else -kw
            cfg = config.load()
            self.sampler._sample_power(cfg, at)
            # advance the counter for the direction energy is flowing, in
            # hundredths of a kWh over one minute at `kw`
            units = int(round(kw / 60.0 * 100))
            if minute < minutes_in:
                self.counters[IMPORT_REG] += units
            elif minute > minutes_in:
                self.counters[EXPORT_REG] += units
            at += step

    def test_it_switches_itself_to_counter_mode(self):
        self.run_night()
        self.assertEqual(config.load(force=True)["inverter"]["reading_mode"], "counters")

    def test_it_picks_the_right_import_register(self):
        self.run_night()
        registers = config.load(force=True)["inverter"]["registers"]
        self.assertEqual(registers["grid_import_kwh"]["address"], IMPORT_REG)

    def test_it_picks_the_right_export_register(self):
        self.run_night()
        registers = config.load(force=True)["inverter"]["registers"]
        self.assertEqual(registers["grid_export_kwh"]["address"], EXPORT_REG)

    def test_it_stops_recording_counters_once_it_knows(self):
        self.run_night()
        self.assertFalse(
            config.load(force=True)["inverter"]["learn_counters"]["enabled"])

    def test_it_leaves_a_note_saying_what_it_did(self):
        self.run_night()
        note = store.get_note("counters_found")
        self.assertIsNotNone(note)
        self.assertIn(str(IMPORT_REG), note["text"])
        self.assertIn(str(EXPORT_REG), note["text"])

    def test_settings_can_read_the_registers_back_out_of_its_note(self):
        """The real note the sampler writes, read by what Settings shows - so a
        change to the wording cannot quietly break the Settings line."""
        from app import api
        self.run_night()
        found = api._found_counters()
        self.assertEqual(found["import_address"], IMPORT_REG)
        self.assertEqual(found["export_address"], EXPORT_REG)

    def test_the_previous_config_is_kept_as_a_backup(self):
        self.run_night()
        self.assertTrue(os.path.exists(config.CONFIG_PATH + ".bak"))

    def test_it_does_not_switch_while_the_grid_stays_idle(self):
        """A battery holding the house at zero all night proves nothing."""
        self.run_night(minutes_in=30, minutes_out=30, kw=0.0)
        self.assertEqual(config.load(force=True)["inverter"]["reading_mode"], "power")
        self.assertIsNone(store.get_note("counters_found"))

    def test_it_does_not_switch_on_import_alone(self):
        self.run_night(minutes_in=40, minutes_out=0)
        self.assertEqual(config.load(force=True)["inverter"]["reading_mode"], "power")

    def test_the_registers_it_writes_are_a_valid_config(self):
        self.run_night()
        with open(config.CONFIG_PATH, encoding="utf-8") as fh:
            on_disk = json.load(fh)
        config.validate(on_disk)          # must not raise

    def test_the_counter_registers_are_64_bit_like_the_block(self):
        self.run_night()
        registers = config.load(force=True)["inverter"]["registers"]
        self.assertEqual(registers["grid_import_kwh"]["words"], 4)
        self.assertAlmostEqual(registers["grid_import_kwh"]["scale"], 0.01)


if __name__ == "__main__":
    unittest.main(verbosity=2)
