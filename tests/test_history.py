"""History: every billing cycle since the first reading, and the running total.

The expected figures are worked out by hand from the readings the test stores,
not taken from the code under test, so a wrong sum cannot move its own target.
"""
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, time, timedelta

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from flask import Flask  # noqa: E402

from app import api, config, store  # noqa: E402

# Flat rates and no peak windows, so every kWh is priced the same and the
# expected bill is plain arithmetic.
IMPORT_RATE, EXPORT_RATE, DAILY = 0.30, 0.10, 1.00
IMPORT_PER_HOUR, EXPORT_PER_HOUR = 0.5, 2.0


def make_config(cycle_start_day=1, import_rate=IMPORT_RATE):
    return {
        "retailer": {"name": "Power", "currency_symbol": "$"},
        "inverter": {"reading_mode": "counters"},
        "tariff": {"gst_included": True, "daily_fixed": DAILY, "peak_windows": [],
                   "rates": {"peak": {"import": import_rate, "export": EXPORT_RATE},
                             "offpeak": {"import": import_rate, "export": EXPORT_RATE}}},
        "billing": {"cycle_start_day": cycle_start_day},
        # Hourly readings: a 15-minute interval allows gaps of up to 90 minutes.
        "sampling": {"interval_seconds": 900, "max_kw": 30},
    }


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self._old_store = (store.DATA_DIR, store.DB_PATH)
        store.DATA_DIR = self.folder
        store.DB_PATH = os.path.join(self.folder, "samples.db")
        self._close()
        store.init()
        # Thousands of readings are stored one commit at a time; a throwaway
        # database has no need to wait for the disk on every one.
        store._connect().execute("PRAGMA synchronous=OFF")
        self.cfg = make_config()
        self._old_load = config.load
        config.load = lambda force=False: self.cfg
        api._finished_cycles.clear()

    def tearDown(self):
        config.load = self._old_load
        api._finished_cycles.clear()
        self._close()
        store.DATA_DIR, store.DB_PATH = self._old_store
        shutil.rmtree(self.folder, ignore_errors=True)

    @staticmethod
    def _close():
        conn = getattr(store._thread, "conn", None)
        if conn is not None:
            conn.close()
            store._thread.conn = None

    def record_hourly(self, first, last):
        """A steady reading every hour from `first` to `last`; returns how many hours."""
        hours = int((last - first).total_seconds() // 3600)
        for hour in range(hours + 1):
            store.add_sample(first + timedelta(hours=hour),
                             1000 + IMPORT_PER_HOUR * hour, 5000 + EXPORT_PER_HOUR * hour)
        return hours


class CyclesTests(unittest.TestCase):
    def test_calendar_months_from_the_first_reading_to_today(self):
        self.assertEqual(api._history_cycles(1, date(2026, 9, 25), today=date(2026, 11, 21)),
                         [(date(2026, 9, 1), date(2026, 9, 30)),
                          (date(2026, 10, 1), date(2026, 10, 31)),
                          (date(2026, 11, 1), date(2026, 11, 30))])

    def test_cycles_that_start_mid_month(self):
        self.assertEqual(api._history_cycles(25, date(2026, 9, 25), today=date(2026, 11, 21)),
                         [(date(2026, 9, 25), date(2026, 10, 24)),
                          (date(2026, 10, 25), date(2026, 11, 24))])

    def test_across_the_new_year(self):
        cycles = api._history_cycles(1, date(2026, 12, 10), today=date(2027, 1, 5))
        self.assertEqual([start for start, _ in cycles], [date(2026, 12, 1), date(2027, 1, 1)])

    def test_no_readings_means_no_cycles(self):
        self.assertEqual(api._history_cycles(1, None), [])


class SummaryTests(unittest.TestCase):
    @staticmethod
    def row(day, net, no_data=False, implausible=False):
        exact = {"import_cost": 0.0, "export_credit": 0.0, "fixed_charge": 0.0, "net": net,
                 "import_kwh": 0.0, "export_kwh": 0.0}
        return {"day": day, "no_data": no_data, "implausible": implausible, "exact": exact}

    def test_the_dates_are_the_days_with_readings_not_the_whole_cycle(self):
        rows = [self.row("2026-09-%02d" % n, 0.0, no_data=n < 25) for n in range(1, 31)]
        summary = api._summarise(rows)
        self.assertEqual((summary["first_day"], summary["last_day"]),
                         ("2026-09-25", "2026-09-30"))
        self.assertEqual((summary["days"], summary["days_without_data"]), (6, 24))

    def test_combining_adds_the_unrounded_figures_and_rounds_once(self):
        # Three periods of 0.004 each: rounded first they would come to $0.00.
        parts = [api._summarise([self.row("2026-1%d-01" % n, 0.004)]) for n in range(3)]
        self.assertEqual(api._rounded(api._combine(parts))["net"], 0.01)

    def test_combining_keeps_the_first_and_last_recorded_day(self):
        empty = api._summarise([self.row("2026-08-01", 0.0, no_data=True)])
        sep = api._summarise([self.row("2026-09-25", 0.0)])
        nov = api._summarise([self.row("2026-11-21", 0.0)])
        combined = api._combine([empty, sep, nov])
        self.assertEqual((combined["first_day"], combined["last_day"]),
                         ("2026-09-25", "2026-11-21"))


class HistoryEndpointTests(StoreCase):
    """The whole path the dashboard takes: readings in the store to /api/history."""

    def setUp(self):
        super().setUp()
        app = Flask(__name__)
        app.register_blueprint(api.api, url_prefix="/api")
        self.client = app.test_client()
        today = date.today()
        # Readings from the first of two months ago up to the last whole hour.
        two_back = date(today.year, today.month, 1) - timedelta(days=1)
        two_back = date(two_back.year, two_back.month, 1) - timedelta(days=1)
        self.first = datetime.combine(date(two_back.year, two_back.month, 15), time())
        last = datetime.now().replace(minute=0, second=0, microsecond=0)
        self.hours = self.record_hourly(self.first, last)
        # A reading at midnight closes the day before; it starts nothing today.
        self.days = (((last - timedelta(seconds=1)).date()) - self.first.date()).days + 1

    def get(self):
        response = self.client.get("/api/history")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return response.get_json()

    def test_the_running_total_is_everything_since_the_first_reading(self):
        everything = self.get()["all_time"]
        imported = IMPORT_PER_HOUR * self.hours
        exported = EXPORT_PER_HOUR * self.hours
        self.assertAlmostEqual(everything["import_kwh"], imported, places=3)
        self.assertAlmostEqual(everything["export_kwh"], exported, places=3)
        self.assertAlmostEqual(everything["export_credit"], round(exported * EXPORT_RATE, 2))
        self.assertEqual(everything["days"], self.days)
        expected_net = imported * IMPORT_RATE - exported * EXPORT_RATE + self.days * DAILY
        self.assertAlmostEqual(everything["net"], round(expected_net, 2), places=2)
        self.assertEqual(everything["first_day"], self.first.date().isoformat())

    def test_there_is_a_cycle_for_every_month_back_to_the_first_reading(self):
        cycles = self.get()["cycles"]
        self.assertEqual(len(cycles), 3)
        self.assertEqual(cycles[0]["first_day"], self.first.date().isoformat())
        self.assertEqual(cycles[0]["start"][8:], "01")
        self.assertGreaterEqual(cycles[-1]["end"], date.today().isoformat())

    def test_the_cycles_add_up_to_the_running_total(self):
        data = self.get()
        self.assertAlmostEqual(sum(c["export_kwh"] for c in data["cycles"]),
                               data["all_time"]["export_kwh"], places=2)
        self.assertEqual(sum(c["days"] for c in data["cycles"]), data["all_time"]["days"])

    def test_the_live_days_add_up_to_the_bill_so_far(self):
        # The line across the month is built from these; its end must meet the figure.
        live = self.client.get("/api/live").get_json()
        self.assertEqual([d["day"][:7] for d in live["days"]],
                         [date.today().isoformat()[:7]] * len(live["days"]))
        self.assertAlmostEqual(sum(d["net"] for d in live["days"]), live["totals"]["net"],
                               delta=0.01 * len(live["days"]))

    def test_the_live_figures_say_when_the_grid_flows_at_the_peak_rate(self):
        # Two fresh readings of 2 kW coming in, with peak time all day every day.
        now = datetime.now()
        store.add_sample(now - timedelta(seconds=80), 5000.0, 9000.0, power_kw=2.1)
        store.add_sample(now - timedelta(seconds=20), 5000.1, 9000.0, power_kw=2.0)
        self.assertEqual([r["power_kw"] for r in store.recent_power(2)], [2.0, 2.1])
        self.assertIsNone(self.client.get("/api/live").get_json()["peak_flow"])
        self.cfg["tariff"]["peak_windows"] = [
            {"days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], "from": 0, "to": 1440}]
        self.assertEqual(self.client.get("/api/live").get_json()["peak_flow"], "import")

    def test_a_rate_change_reprices_only_the_days_from_its_start(self):
        before = self.get()
        start = before["cycles"][-1]["start"]          # the first of this month
        self.cfg["tariff_changes"] = [{"from": start, "daily_fixed": DAILY, "rates": {
            "peak": {"import": IMPORT_RATE, "export": EXPORT_RATE * 2},
            "offpeak": {"import": IMPORT_RATE, "export": EXPORT_RATE * 2}}}]
        after = self.get()
        # Finished months - already priced and kept - are untouched.
        self.assertEqual(after["cycles"][:2], before["cycles"][:2])
        # This month's exports now earn double.
        now, was = after["cycles"][-1], before["cycles"][-1]
        self.assertAlmostEqual(now["export_credit"], was["export_credit"] * 2, delta=0.02)
        self.assertAlmostEqual(after["all_time"]["net"],
                               before["all_time"]["net"] - was["export_credit"], delta=0.02)

    def test_a_rate_change_reaches_a_finished_month_already_kept(self):
        before = self.get()["cycles"][1]
        self.cfg["tariff_changes"] = [{"from": before["start"], "daily_fixed": DAILY * 3, "rates": {
            "peak": {"import": IMPORT_RATE, "export": EXPORT_RATE},
            "offpeak": {"import": IMPORT_RATE, "export": EXPORT_RATE}}}]
        after = self.get()["cycles"][1]
        self.assertAlmostEqual(after["fixed_charge"], before["fixed_charge"] * 3, delta=0.02)

    def test_a_cycle_matches_what_the_daily_chart_says_for_it(self):
        cycles = self.get()["cycles"]
        daily = self.client.get("/api/daily?cycle=" + cycles[1]["start"]).get_json()["totals"]
        for key in ("net", "export_credit", "import_kwh", "days"):
            self.assertEqual(cycles[1][key], daily[key], key)


class FinishedCycleCacheTests(StoreCase):
    """A finished cycle is priced once - unless its rates or its readings change."""

    START, END, TODAY = date(2026, 9, 1), date(2026, 9, 30), date(2026, 11, 21)

    def setUp(self):
        super().setUp()
        self.hours = self.record_hourly(datetime(2026, 9, 25), datetime(2026, 9, 30, 23))
        self.builds = 0
        self._old_build = api._build_days

        def counting(*args):
            self.builds += 1
            return self._old_build(*args)
        api._build_days = counting

    def tearDown(self):
        api._build_days = self._old_build
        super().tearDown()

    def summary(self, end=None, today=None):
        return api._cycle_summary(self.cfg, self.START, end or self.END, today or self.TODAY)

    def test_a_finished_cycle_is_priced_once(self):
        first = self.summary()
        self.assertEqual(self.summary(), first)
        self.assertEqual(self.builds, 1)

    def test_new_rates_reprice_it(self):
        before = self.summary()["exact"]["import_cost"]
        self.cfg = make_config(import_rate=IMPORT_RATE * 2)
        after = self.summary()["exact"]["import_cost"]
        self.assertAlmostEqual(after, before * 2)

    def test_a_backfilled_reading_reprices_it(self):
        before = self.summary()["days"]
        store.add_sample(datetime(2026, 9, 24, 23),
                         1000 - IMPORT_PER_HOUR, 5000 - EXPORT_PER_HOUR)
        self.assertEqual(self.summary()["days"], before + 1)

    def test_a_reading_just_after_it_ends_reprices_it(self):
        # The last hour of a cycle runs to the first reading of the next one.
        before = self.summary()["exact"]["export_kwh"]
        self.assertAlmostEqual(before, EXPORT_PER_HOUR * self.hours)
        next_hour = self.hours + 1
        store.add_sample(datetime(2026, 10, 1), 1000 + IMPORT_PER_HOUR * next_hour,
                         5000 + EXPORT_PER_HOUR * next_hour)
        self.assertAlmostEqual(self.summary()["exact"]["export_kwh"],
                               EXPORT_PER_HOUR * next_hour)

    def test_the_cycle_running_now_is_never_kept(self):
        self.summary(today=self.END)
        self.summary(today=self.END)
        self.assertEqual(self.builds, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
