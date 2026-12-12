"""The solar, house and battery counters, and the location for the outlook.

Neither is billed from, so the danger is not a wrong bill but quiet loss: a
Settings save that drops them, an older database that will not take them, or a
counter that will not read costing the grid reading the bill is made from.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from app import config, meter, sampler as sampler_module, store  # noqa: E402

GRID = {"address": 30216, "words": 4, "scale": 0.01, "signed": False, "function": "holding"}


def raw_config(**registers):
    with open(os.path.join(HERE, "config.example.json"), encoding="utf-8") as fh:
        raw = json.load(fh)
    raw["inverter"]["registers"] = dict(
        {"grid_import_kwh": GRID, "grid_export_kwh": dict(GRID, address=30220)}, **registers)
    return raw


class ConfigTests(unittest.TestCase):
    def test_a_set_counter_is_kept(self):
        cfg = config.validate(raw_config(solar_kwh=dict(GRID, address=30236)))
        self.assertEqual(cfg["inverter"]["registers"]["solar_kwh"]["address"], 30236)

    def test_an_empty_counter_is_left_out(self):
        cfg = config.validate(raw_config(solar_kwh=dict(GRID, address=0), house_kwh=None))
        self.assertNotIn("solar_kwh", cfg["inverter"]["registers"])
        self.assertNotIn("house_kwh", cfg["inverter"]["registers"])

    def test_a_broken_counter_is_refused_like_any_other_register(self):
        with self.assertRaises(config.ConfigError):
            config.validate(raw_config(solar_kwh=dict(GRID, address=30236, scale=0)))

    def test_the_location_is_rounded_to_about_a_kilometre(self):
        raw = raw_config()
        raw["location"] = {"latitude": -41.28734, "longitude": 174.77621}
        self.assertEqual(config.validate(raw)["location"],
                         {"latitude": -41.29, "longitude": 174.78})

    def test_no_location_is_fine(self):
        for empty in (None, {}, {"latitude": None, "longitude": None}):
            raw = raw_config()
            raw["location"] = empty
            self.assertIsNone(config.validate(raw)["location"], empty)

    def test_half_a_location_is_refused(self):
        raw = raw_config()
        raw["location"] = {"latitude": -41.29, "longitude": None}
        with self.assertRaises(config.ConfigError):
            config.validate(raw)

    def test_a_location_off_the_planet_is_refused(self):
        raw = raw_config()
        raw["location"] = {"latitude": -97.0, "longitude": 174.78}
        with self.assertRaises(config.ConfigError):
            config.validate(raw)


def change(starts, export=0.28, daily=1.7825):
    return {"from": starts, "daily_fixed": daily,
            "rates": {"peak": {"import": 0.4606, "export": export},
                      "offpeak": {"import": 0.3061, "export": 0.16}}}


class RateChangeTests(unittest.TestCase):
    def validate(self, changes):
        raw = raw_config()
        raw["tariff_changes"] = changes
        return config.validate(raw)["tariff_changes"]

    def test_none_is_fine(self):
        self.assertEqual(self.validate(None), [])
        self.assertEqual(self.validate([]), [])

    def test_they_are_kept_oldest_first(self):
        found = self.validate([change("2027-06-01"), change("2027-01-01")])
        self.assertEqual([c["from"] for c in found], ["2027-01-01", "2027-06-01"])

    def test_two_on_the_same_day_are_refused(self):
        with self.assertRaises(config.ConfigError):
            self.validate([change("2027-01-01"), change("2027-01-01", export=0.3)])

    def test_a_bad_date_is_refused(self):
        for bad in ("2027-13-01", "next year", ""):
            with self.assertRaises(config.ConfigError, msg=bad):
                self.validate([change(bad)])

    def test_a_change_needs_all_its_rates(self):
        broken = change("2027-01-01")
        del broken["rates"]["offpeak"]
        with self.assertRaises(config.ConfigError):
            self.validate([broken])


class TariffOnTests(unittest.TestCase):
    """Which rates a day is priced at."""

    CFG = {"tariff": {"daily_fixed": 1.78, "peak_windows": ["shared"],
                      "rates": {"peak": {"import": 0.46, "export": 0.322}}},
           "tariff_changes": [change("2027-01-01", export=0.28),
                              change("2027-04-01", export=0.25, daily=1.90)]}

    def rates_on(self, iso):
        from app import billing
        tariff = billing.tariff_on(self.CFG, date.fromisoformat(iso))
        return tariff["rates"]["peak"]["export"], tariff["daily_fixed"], tariff["peak_windows"]

    def test_before_the_first_change_the_tariff_s_own_rates(self):
        self.assertEqual(self.rates_on("2026-12-31"), (0.322, 1.78, ["shared"]))

    def test_from_the_day_a_change_starts(self):
        self.assertEqual(self.rates_on("2027-01-01"), (0.28, 1.7825, ["shared"]))

    def test_the_latest_change_that_has_started(self):
        self.assertEqual(self.rates_on("2027-03-31"), (0.28, 1.7825, ["shared"]))
        self.assertEqual(self.rates_on("2027-04-01"), (0.25, 1.90, ["shared"]))

    def test_no_changes_means_the_tariff(self):
        from app import billing
        cfg = {"tariff": self.CFG["tariff"]}
        self.assertIs(billing.tariff_on(cfg, date(2030, 1, 1)), cfg["tariff"])


class SaveRoundTripTests(unittest.TestCase):
    """Through the real file: saved, then read back by a fresh load."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self._old = (config.CONFIG_PATH, config._cached)
        config.CONFIG_PATH = os.path.join(self.folder, "config.json")
        config._cached = None

    def tearDown(self):
        config.CONFIG_PATH, config._cached = self._old
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_counters_and_location_survive_a_save(self):
        raw = raw_config(battery_out_kwh=dict(GRID, address=30204))
        raw["location"] = {"latitude": -41.29, "longitude": 174.78}
        config.save(raw)
        loaded = config.load(force=True)
        self.assertEqual(loaded["inverter"]["registers"]["battery_out_kwh"]["address"], 30204)
        self.assertEqual(loaded["location"], {"latitude": -41.29, "longitude": 174.78})
        # And saving what was loaded - what every later automatic save does.
        config.save(config.to_wire(loaded))
        self.assertEqual(config.load(force=True)["location"]["longitude"], 174.78)

    def test_rate_changes_survive_a_save(self):
        raw = raw_config()
        raw["tariff_changes"] = [change("2027-01-01")]
        config.save(raw)
        config.save(config.to_wire(config.load(force=True)))
        self.assertEqual(config.load(force=True)["tariff_changes"], [change("2027-01-01")])


def _node():
    return shutil.which("node")


@unittest.skipIf(_node() is None, "node is not installed")
class SettingsPageSaveTests(unittest.TestCase):
    """What the Settings page actually sends, checked by the server's own validation.

    The page builds the config from its form fields. A setting the page does not
    send is deleted by the next save, so this runs the page's own collectForm.
    """

    def collect(self, fields, changes=()):
        with open(os.path.join(HERE, "static", "settings.js"), encoding="utf-8") as fh:
            body = fh.read()
        start = body.index("const REGISTERS")
        registers = body[start:body.index("\n", body.index("const EXTRA_KEYS")) + 1]

        def function(name):
            begin = body.index("function %s(" % name)
            return body[begin:body.index("\n}\n", begin) + 2]
        script = "\n".join([
            registers,
            "const values = %s;" % json.dumps(fields),
            # Each rate change row answers querySelector('.name') with its value.
            "const rows = %s.map((row) => ({ querySelector: (sel) =>"
            " ({ value: String(row[sel.slice(1)]) }) }));" % json.dumps(list(changes)),
            "const $ = (id) => (id === 'windows' ? { querySelectorAll: () => [] }"
            " : id === 'changes' ? { querySelectorAll: () => rows }"
            " : (id in values ? { value: String(values[id]) } : null));",
        ] + [function(name) for name in ("connectionFields", "readRegisterForm", "readLearnForm",
                                         "readWindows", "readExtras", "readLocation",
                                         "readChange", "readChanges", "collectForm")]
          + ["console.log(JSON.stringify(collectForm()));"])
        result = subprocess.run([_node(), "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    @staticmethod
    def form(**extra):
        fields = {"retailer-name": "Power", "currency-symbol": "$", "cycle-start-day": 1,
                  "host": "10.0.0.1", "port": 502, "device-id": 247, "reading-mode": "counters",
                  "learn-enabled": "false", "learn-address": 30200, "learn-count": 40,
                  "learn-words": 4, "learn-scale": 0.01, "daily-fixed": 1.78,
                  "gst-included": "true", "peak-import": 0.46, "peak-export": 0.32,
                  "offpeak-import": 0.31, "offpeak-export": 0.18, "interval-seconds": 60,
                  "max-kw": 30, "poll-seconds": 5, "latitude": "", "longitude": ""}
        for key, address in (("grid_import_kwh", 30216), ("grid_export_kwh", 30220),
                             ("grid_power_kw", 30005), ("solar_kwh", ""), ("house_kwh", ""),
                             ("battery_in_kwh", ""), ("battery_out_kwh", ""),
                             ("solar_kw", ""), ("battery_kw", ""), ("battery_soc_pct", ""),
                             ("rated_kw", "")):
            fields.update({key + "-address": address, key + "-words": 4, key + "-scale": 0.01,
                           key + "-signed": "false", key + "-function": "holding"})
        fields["grid_power_kw-import-positive"] = "true"
        fields["battery_kw-charge-positive"] = "true"
        fields.update(extra)
        return fields

    def test_the_counters_and_location_the_page_sends_are_kept(self):
        sent = self.collect(self.form(**{"solar_kwh-address": 30236, "house_kwh-address": 30228,
                                         "latitude": "-41.29", "longitude": "174.78"}))
        saved = config.validate(sent)
        self.assertEqual(saved["inverter"]["registers"]["solar_kwh"]["address"], 30236)
        self.assertEqual(saved["inverter"]["registers"]["house_kwh"]["address"], 30228)
        self.assertNotIn("battery_in_kwh", saved["inverter"]["registers"])
        self.assertEqual(saved["location"], {"latitude": -41.29, "longitude": 174.78})

    def test_the_live_registers_and_battery_direction_the_page_sends_are_kept(self):
        sent = self.collect(self.form(**{
            "battery_kw-address": 30037, "battery_kw-words": 2, "battery_kw-scale": 0.001,
            "battery_kw-signed": "true", "battery_kw-charge-positive": "false",
            "battery_soc_pct-address": 30014, "battery_soc_pct-words": 1,
            "battery_soc_pct-scale": 0.1}))
        registers = config.validate(sent)["inverter"]["registers"]
        self.assertEqual(registers["battery_kw"]["address"], 30037)
        self.assertFalse(registers["battery_kw"]["charge_is_positive"])
        self.assertEqual((registers["battery_soc_pct"]["words"], registers["battery_soc_pct"]["scale"]),
                         (1, 0.1))
        self.assertTrue(registers["grid_power_kw"]["import_is_positive"])
        self.assertNotIn("solar_kw", registers)

    def test_empty_location_boxes_mean_no_location(self):
        self.assertIsNone(config.validate(self.collect(self.form()))["location"])

    def test_half_a_location_reaches_the_server_to_be_refused(self):
        sent = self.collect(self.form(latitude="-41.29"))
        with self.assertRaises(config.ConfigError):
            config.validate(sent)

    def test_the_rate_changes_the_page_sends_are_kept(self):
        row = {"change-from": "2027-01-01", "change-daily": 1.7825,
               "change-peak-import": 0.4606, "change-peak-export": 0.28,
               "change-offpeak-import": 0.3061, "change-offpeak-export": 0.16}
        saved = config.validate(self.collect(self.form(), changes=[row]))
        self.assertEqual(saved["tariff_changes"], [{
            "from": "2027-01-01", "daily_fixed": 1.7825,
            "rates": {"peak": {"import": 0.4606, "export": 0.28},
                      "offpeak": {"import": 0.3061, "export": 0.16}}}])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self._old = (store.DATA_DIR, store.DB_PATH)
        store.DATA_DIR = self.folder
        store.DB_PATH = os.path.join(self.folder, "samples.db")
        self._close()

    def tearDown(self):
        self._close()
        store.DATA_DIR, store.DB_PATH = self._old
        shutil.rmtree(self.folder, ignore_errors=True)

    @staticmethod
    def _close():
        conn = getattr(store._thread, "conn", None)
        if conn is not None:
            conn.close()
            store._thread.conn = None

    def test_the_counters_are_stored_with_the_reading(self):
        store.init()
        store.add_sample(datetime(2026, 11, 21, 12), 100.0, 50.0,
                         extras={"solar_kwh": 5261.16, "battery_in_kwh": 1490.92})
        extras = store.latest()["extras"]
        self.assertAlmostEqual(extras["solar_kwh"], 5261.16)
        self.assertAlmostEqual(extras["battery_in_kwh"], 1490.92)
        self.assertIsNone(extras["house_kwh"])

    def test_an_older_database_gains_the_columns_and_keeps_its_readings(self):
        conn = sqlite3.connect(store.DB_PATH)
        conn.execute("CREATE TABLE samples (ts INTEGER PRIMARY KEY, import_total REAL NOT NULL, "
                     "export_total REAL NOT NULL, power_kw REAL)")
        conn.execute("INSERT INTO samples VALUES (1790000000, 1.0, 2.0, NULL)")
        conn.commit()
        conn.close()
        store.init()
        self.assertEqual(store.count(), 1)
        store.add_sample(datetime(2026, 11, 21, 12), 3.0, 4.0, extras={"house_kwh": 7.5})
        self.assertAlmostEqual(store.latest()["extras"]["house_kwh"], 7.5)


class SamplerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self._old = (store.DATA_DIR, store.DB_PATH)
        store.DATA_DIR = self.folder
        store.DB_PATH = os.path.join(self.folder, "samples.db")
        StoreTests._close()
        store.init()
        self.cfg = config.validate(raw_config(solar_kwh=dict(GRID, address=30236)))
        self._saved = (config.load, meter.read_totals, meter.read_extras, meter.read_power)
        config.load = lambda force=False: self.cfg
        meter.read_totals = lambda cfg: {"import_total": 100.0, "export_total": 50.0}
        meter.read_power = lambda cfg: -1.0
        self.sampler = sampler_module.Sampler()

    def tearDown(self):
        config.load, meter.read_totals, meter.read_extras, meter.read_power = self._saved
        StoreTests._close()
        store.DATA_DIR, store.DB_PATH = self._old
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_the_counters_are_recorded_each_reading(self):
        meter.read_extras = lambda cfg, names: {"solar_kwh": 5261.16}
        self.sampler.sample_once()
        self.assertAlmostEqual(store.latest()["extras"]["solar_kwh"], 5261.16)

    def test_a_failed_read_still_stores_the_grid_reading(self):
        def refuse(cfg, names):
            raise meter.MeterError("Cannot reach the inverter")
        meter.read_extras = refuse
        self.sampler.sample_once()
        latest = store.latest()
        self.assertAlmostEqual(latest["import_total"], 100.0)
        self.assertIsNone(latest["extras"]["solar_kwh"])
        self.assertIsNone(self.sampler.status()["last_error"])


class ReadExtrasTests(unittest.TestCase):
    """One connection for all of them, and one bad register costs only itself."""

    class FakeClient:
        connections = 0

        def __init__(self, *args, **kwargs):
            pass

        def connect(self):
            ReadExtrasTests.FakeClient.connections += 1
            return True

        def close(self):
            pass

    def setUp(self):
        self._old = (meter.ModbusTcpClient, meter._read_one)
        meter.ModbusTcpClient = self.FakeClient
        self.FakeClient.connections = 0

        def read(client, spec, device_id, label):
            if spec["address"] == 30228:
                raise meter.MeterError("refused")
            return spec["address"] / 10.0
        meter._read_one = read

    def tearDown(self):
        meter.ModbusTcpClient, meter._read_one = self._old

    def test_each_set_counter_is_read_and_a_refused_one_is_none(self):
        cfg = config.validate(raw_config(solar_kwh=dict(GRID, address=30236),
                                         house_kwh=dict(GRID, address=30228)))
        found = meter.read_extras(cfg, config.EXTRA_COUNTERS)
        self.assertEqual(found, {"solar_kwh": 3023.6, "house_kwh": None})
        self.assertEqual(self.FakeClient.connections, 1)

    def test_none_set_means_no_connection_at_all(self):
        self.assertEqual(meter.read_extras(config.validate(raw_config()), config.EXTRA_COUNTERS),
                         {})
        self.assertEqual(self.FakeClient.connections, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
