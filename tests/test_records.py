"""Records: the best and worst whole days.

The expected days and figures are worked out by hand from the readings each
test stores, not taken from the code under test.
"""
import os
import sys
import unittest
from datetime import date, datetime, time, timedelta

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "tests"))

from flask import Flask  # noqa: E402

from app import api, records, store  # noqa: E402
from test_history import StoreCase  # noqa: E402

TODAY = date(2026, 12, 17)


def row(day, net, export_kwh=0.0, **flags):
    base = {"day": day, "net": net, "export_kwh": export_kwh, "no_data": False,
            "implausible": False, "estimated": False, "coverage": 1.0}
    base.update(flags)
    return base


def by_key(found):
    return {r["key"]: r for r in found if r}


class PickingTests(unittest.TestCase):
    def test_the_biggest_credit_the_highest_cost_and_the_most_exported(self):
        rows = [row("2026-12-01", -2.10, 30.0), row("2026-12-02", -4.55, 41.25),
                row("2026-12-03", 3.20, 5.0), row("2026-12-04", 1.10, 12.0)]
        got = by_key(records.build(rows, {}, TODAY))
        self.assertEqual(got["best_credit"], {"key": "best_credit", "day": "2026-12-02", "value": -4.55, "new": False})
        self.assertEqual(got["highest_cost"], {"key": "highest_cost", "day": "2026-12-03", "value": 3.2, "new": False})
        self.assertEqual(got["most_exported"], {"key": "most_exported", "day": "2026-12-02", "value": 41.2, "new": False})

    def test_only_whole_days_count(self):
        rows = [row("2026-12-10", -1.00, 10.0),
                row("2026-12-11", -9.00, 90.0, estimated=True),
                row("2026-12-12", -9.00, 90.0, implausible=True),
                row("2026-12-13", -9.00, 90.0, no_data=True),
                row("2026-12-14", -9.00, 90.0, coverage=0.6),     # the day recording began
                row(TODAY.isoformat(), -9.00, 90.0)]              # still going
        got = by_key(records.build(rows, {}, TODAY))
        self.assertEqual(got["best_credit"]["day"], "2026-12-10")
        self.assertEqual(got["most_exported"]["day"], "2026-12-10")

    def test_the_day_the_clocks_go_forward_is_a_whole_day(self):
        rows = [row("2026-09-27", -5.00, coverage=23 / 24), row("2026-09-28", -1.00)]
        self.assertEqual(by_key(records.build(rows, {}, TODAY))["best_credit"]["day"], "2026-09-27")

    def test_a_tie_stays_with_the_day_that_set_it_first(self):
        rows = [row("2026-12-05", -3.00), row("2026-12-02", -3.00), row("2026-12-09", -3.00)]
        self.assertEqual(by_key(records.build(rows, {}, TODAY))["best_credit"]["day"], "2026-12-02")

    def test_nothing_is_made_up_when_there_is_no_such_day(self):
        # Never in credit: no best credit. Never paying: no highest cost.
        self.assertNotIn("best_credit", by_key(records.build([row("2026-12-01", 2.0)], {}, TODAY)))
        self.assertNotIn("highest_cost", by_key(records.build([row("2026-12-01", -2.0)], {}, TODAY)))
        # A day that came to nothing is neither.
        self.assertEqual(by_key(records.build([row("2026-12-01", 0.0)], {}, TODAY)).keys(),
                         {"most_exported"})
        found = records.build([], {}, TODAY)
        self.assertEqual(len(found), 5)
        self.assertTrue(all(r is None for r in found))

    def test_most_and_least_solar(self):
        solar = {date(2026, 12, 1): 41.04, date(2026, 12, 2): 12.36, date(2026, 12, 3): 55.95}
        got = by_key(records.build([], solar, TODAY))
        self.assertEqual(got["most_solar"], {"key": "most_solar", "day": "2026-12-03", "value": 56.0, "new": False})
        self.assertEqual(got["least_solar"], {"key": "least_solar", "day": "2026-12-02", "value": 12.4, "new": False})

    def test_a_record_set_in_the_last_three_days_is_new(self):
        # TODAY is 17 Dec: 14, 15 and 16 Dec are the last three whole days.
        for day, new in (("2026-12-16", True), ("2026-12-14", True), ("2026-12-13", False)):
            rows = [row("2026-12-01", -1.0, 10.0), row(day, -5.0, 50.0)]
            got = by_key(records.build(rows, {}, TODAY))
            self.assertEqual(got["best_credit"]["new"], new, day)
            self.assertEqual(got["most_exported"]["new"], new, day)

    def test_the_only_day_on_record_has_broken_nothing(self):
        got = by_key(records.build([row("2026-12-16", -5.0, 50.0)], {}, TODAY))
        self.assertFalse(got["best_credit"]["new"])
        # One credit day after days in cost has nothing to beat either.
        got = by_key(records.build([row("2026-12-10", 2.0), row("2026-12-16", -5.0)], {}, TODAY))
        self.assertFalse(got["best_credit"]["new"])
        self.assertFalse(got["highest_cost"]["new"])

    def test_new_solar_records(self):
        solar = {date(2026, 12, 10): 30.0, date(2026, 12, 15): 61.0, date(2026, 12, 16): 9.0}
        got = by_key(records.build([], solar, TODAY))
        self.assertTrue(got["most_solar"]["new"])
        self.assertTrue(got["least_solar"]["new"])


def entry(kwh, seconds=86400.0, estimated=False, implausible=False):
    return {"peak": {"import_kwh": kwh * 0.25, "export_kwh": 0.0},
            "offpeak": {"import_kwh": kwh * 0.75, "export_kwh": 0.0},
            "estimated": estimated, "implausible": implausible, "covered_seconds": seconds}


class CounterDaysTests(unittest.TestCase):
    def test_whole_days_add_both_bands_and_the_rest_are_left_out(self):
        got = records.whole_counter_days({
            date(2026, 12, 10): entry(40.0),
            date(2026, 12, 11): entry(99.0, seconds=40000),     # recording began midday
            date(2026, 12, 12): entry(99.0, estimated=True),
            date(2026, 12, 13): entry(99.0, implausible=True),
            TODAY: entry(99.0),
        }, TODAY)
        self.assertEqual(got, {date(2026, 12, 10): 40.0})


class RecordsEndpointTests(StoreCase):
    """Real readings through /api/records: the solar counter split into days."""

    # kWh of solar each daylight hour (10:00 to 15:00), one figure a day.
    SOLAR_PER_HOUR = [3.0, 7.5, 1.25, 4.0]

    def setUp(self):
        super().setUp()
        app = Flask(__name__)
        app.register_blueprint(api.api, url_prefix="/api")
        self.client = app.test_client()
        api._solar_days.update(key=None, days={})
        self.addCleanup(api._solar_days.update, key=None, days={})
        today = date.today()
        # Grid readings start a day before the solar counter was set up, and the
        # solar counter starts at noon: neither partial day may hold a record.
        self.first = today - timedelta(days=len(self.SOLAR_PER_HOUR) + 2)
        solar_from = datetime.combine(self.first + timedelta(days=1), time(12))
        whole = [self.first + timedelta(days=2 + i) for i in range(len(self.SOLAR_PER_HOUR))]
        self.whole = whole
        made = 100.0
        moment = datetime.combine(self.first, time())
        while moment <= datetime.combine(today, time()):
            extras = None
            if moment >= solar_from:
                rate = 50.0  # the afternoon the counter started: a lot, on a part day
                if moment.date() in whole:
                    rate = self.SOLAR_PER_HOUR[whole.index(moment.date())]
                if moment.date() > solar_from.date() or moment.hour > 12:
                    if 10 < moment.hour <= 16:
                        made += rate
                extras = {"solar_kwh": made}
            hours = (moment - datetime.combine(self.first, time())).total_seconds() / 3600
            store.add_sample(moment, 1000 + 0.5 * hours, 5000 + 2.0 * hours, extras=extras)
            moment += timedelta(hours=1)

    def get(self):
        response = self.client.get("/api/records")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return by_key(response.get_json()["records"])

    def test_the_sunniest_and_dullest_whole_days(self):
        got = self.get()
        # Six daylight hours a day: 7.5 x 6 = 45 kWh, and 1.25 x 6 = 7.5 kWh.
        self.assertEqual(got["most_solar"]["day"], self.whole[1].isoformat())
        self.assertAlmostEqual(got["most_solar"]["value"], 45.0)
        self.assertEqual(got["least_solar"]["day"], self.whole[2].isoformat())
        self.assertAlmostEqual(got["least_solar"]["value"], 7.5)

    def test_a_steady_house_still_gets_its_money_records(self):
        got = self.get()
        # Every hour exports 2 kWh: 48 kWh on each whole day. Grid readings start
        # at midnight, so the first day is whole too, and it keeps the record.
        self.assertAlmostEqual(got["most_exported"]["value"], 48.0)
        self.assertEqual(got["most_exported"]["day"], self.first.isoformat())
        self.assertIn("best_credit", got)

    def test_without_a_solar_counter_there_are_no_solar_records(self):
        conn = store._connect()
        conn.execute("UPDATE samples SET solar_kwh = NULL")
        conn.commit()
        api._solar_days.update(key=None, days={})
        got = self.get()
        self.assertNotIn("most_solar", got)
        self.assertNotIn("least_solar", got)
        self.assertIn("most_exported", got)


if __name__ == "__main__":
    unittest.main()
