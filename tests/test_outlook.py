"""The next seven days: predicted from the recorded days with the most similar weather.

Every expected dollar figure is worked out by hand from the rates below, not
taken from the code under test.
"""
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, time, timedelta, timezone

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from flask import Flask  # noqa: E402

from app import api, config, outlook, store  # noqa: E402

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]
TARIFF = {
    "gst_included": True, "daily_fixed": 1.00,
    "rates": {"peak": {"import": 0.40, "export": 0.30},
              "offpeak": {"import": 0.30, "export": 0.20}},
    "peak_windows": [{"days": WEEKDAYS, "from": 420, "to": 660}],
}
CFG = {"tariff": TARIFF, "location": {"latitude": -41.29, "longitude": 174.78}}
TODAY = date(2026, 11, 21)          # a Saturday


def row(day, import_kwh, export_kwh, peak_import=0.0, peak_export=0.0, **flags):
    rates = TARIFF["rates"]
    net = (peak_import * rates["peak"]["import"]
           + (import_kwh - peak_import) * rates["offpeak"]["import"]
           - peak_export * rates["peak"]["export"]
           - (export_kwh - peak_export) * rates["offpeak"]["export"] + TARIFF["daily_fixed"])
    out = {"day": day.isoformat(), "no_data": False, "estimated": False, "implausible": False,
           "coverage": 1.0, "peak_import_kwh": peak_import, "peak_export_kwh": peak_export,
           "exact": {"import_kwh": import_kwh, "export_kwh": export_kwh, "net": net}}
    out.update(flags)
    return out


def sky(radiation, temp=15.0, forecast=False, code=3):
    return {"radiation_mj": radiation, "temp_c": temp, "code": code, "forecast": forecast}


def steady_history(days=14, sun=20.0):
    """Identical days: 4 kWh in and 20 out, a quarter of each in peak on weekdays."""
    rows, weather = [], {}
    for offset in range(days, 0, -1):
        day = TODAY - timedelta(days=offset)
        weekday = day.weekday() < 5
        rows.append(row(day, 4.0, 20.0, 1.0 if weekday else 0.0, 5.0 if weekday else 0.0))
        weather[day.isoformat()] = sky(sun)
    for offset in range(1, 8):
        weather[(TODAY + timedelta(days=offset)).isoformat()] = sky(sun, forecast=True)
    return rows, weather


class PricingTests(unittest.TestCase):
    def test_a_weekday_is_priced_with_the_house_s_own_peak_share(self):
        # A quarter in peak: in 1 x 0.40 + 3 x 0.30 = 1.30; out 5 x 0.30 + 15 x 0.20 = 4.50.
        rows, weather = steady_history()
        result = outlook.build(CFG, rows, weather, TODAY)
        monday = next(d for d in result["days"] if d["weekday"] == "Mon")
        self.assertAlmostEqual(monday["net"], 1.30 - 4.50 + 1.00)

    def test_a_weekend_day_is_all_off_peak(self):
        # In 4 x 0.30 = 1.20; out 20 x 0.20 = 4.00.
        rows, weather = steady_history()
        result = outlook.build(CFG, rows, weather, TODAY)
        sunday = next(d for d in result["days"] if d["weekday"] == "Sun")
        self.assertAlmostEqual(sunday["net"], 1.20 - 4.00 + 1.00)

    def test_the_week_is_the_seven_days_after_today_and_adds_up(self):
        rows, weather = steady_history()
        result = outlook.build(CFG, rows, weather, TODAY)
        self.assertEqual([d["day"] for d in result["days"]],
                         [(TODAY + timedelta(days=n)).isoformat() for n in range(1, 8)])
        self.assertAlmostEqual(result["net"], 5 * -2.20 + 2 * -1.80)


class TodayTests(unittest.TestCase):
    """Today as a whole day, for the Today tile, once it has dropped off the week."""

    def test_today_is_estimated_from_its_forecast(self):
        # TODAY is a Saturday: all off-peak. In 4 x 0.30 = 1.20; out 20 x 0.20 = 4.00.
        rows, weather = steady_history()
        weather[TODAY.isoformat()] = sky(20.0, forecast=True)
        result = outlook.build(CFG, rows, weather, TODAY)
        self.assertEqual(result["today"]["day"], TODAY.isoformat())
        self.assertAlmostEqual(result["today"]["net"], 1.20 - 4.00 + 1.00)

    def test_no_forecast_for_today_means_no_estimate(self):
        rows, weather = steady_history()
        self.assertIsNone(outlook.build(CFG, rows, weather, TODAY)["today"])


class RateChangeTests(unittest.TestCase):
    """A coming day is priced at the rates in force on it."""

    def test_days_from_a_rate_change_use_its_rates(self):
        # From Tuesday 24th exports earn double: weekday out 5 x 0.60 + 15 x 0.40 = 9.00,
        # weekend out 20 x 0.40 = 8.00. Sunday and Monday keep the old rates.
        rates = {"peak": {"import": 0.40, "export": 0.60},
                 "offpeak": {"import": 0.30, "export": 0.40}}
        cfg = dict(CFG, tariff_changes=[{"from": "2026-11-24", "daily_fixed": 1.00, "rates": rates}])
        rows, weather = steady_history()
        nets = {d["weekday"]: d["net"] for d in outlook.build(cfg, rows, weather, TODAY)["days"]}
        self.assertAlmostEqual(nets["Sun"], 1.20 - 4.00 + 1.00)
        self.assertAlmostEqual(nets["Mon"], 1.30 - 4.50 + 1.00)
        self.assertAlmostEqual(nets["Tue"], 1.30 - 9.00 + 1.00)
        self.assertAlmostEqual(nets["Sat"], 1.20 - 8.00 + 1.00)


class WeatherMattersTests(unittest.TestCase):
    """Days where export follows the sun: the outlook must follow it too."""

    def setUp(self):
        self.rows, self.weather = [], {}
        for offset in range(1, 27):
            day = TODAY - timedelta(days=offset)
            sun = 5.0 + offset                       # 6 to 31 MJ
            self.rows.append(row(day, max(0.0, 10 - sun / 3), sun))
            self.weather[day.isoformat()] = sky(sun)
        self.model = outlook.Model(outlook.training_days(self.rows, self.weather, TODAY), {"tariff": TARIFF})

    def test_a_sunny_day_earns_and_a_dull_one_costs(self):
        sunday = TODAY + timedelta(days=1)
        sunny = self.model.predict(sunday, 30.0, 15.0)
        dull = self.model.predict(sunday, 6.0, 15.0)
        self.assertLess(sunny["net"], 0)
        self.assertGreater(dull["net"], 0)

    def test_it_uses_the_days_most_like_the_forecast(self):
        near = self.model.neighbours(30.0, 15.0)
        self.assertEqual(sorted(d["radiation"] for d in near), [25, 26, 27, 28, 29, 30, 31])

    def test_it_beats_guessing_an_average_day(self):
        miss, average_day_miss = self.model.typical_miss()
        self.assertLess(miss, average_day_miss / 2)

    def test_the_range_covers_the_similar_days(self):
        guess = self.model.predict(TODAY + timedelta(days=1), 30.0, 15.0)
        self.assertLessEqual(guess["low"], guess["net"])
        self.assertLessEqual(guess["net"], guess["high"])
        self.assertLess(guess["low"], guess["high"])

    def test_weather_unlike_anything_recorded_is_flagged(self):
        self.assertTrue(self.model.unlike_anything_recorded(1.0, 15.0))
        self.assertTrue(self.model.unlike_anything_recorded(20.0, 2.0))
        self.assertFalse(self.model.unlike_anything_recorded(20.0, 15.0))


class SolsticeTests(unittest.TestCase):
    """The year's longest and shortest days, checked against published times."""

    PUBLISHED = {  # UTC
        (2024, 6): datetime(2024, 6, 20, 20, 51), (2024, 12): datetime(2024, 12, 21, 9, 20),
        (2025, 6): datetime(2025, 6, 21, 2, 42), (2025, 12): datetime(2025, 12, 21, 15, 3),
        (2026, 6): datetime(2026, 6, 21, 8, 24), (2026, 12): datetime(2026, 12, 21, 20, 50),
        (2027, 6): datetime(2027, 6, 21, 14, 11), (2027, 12): datetime(2027, 12, 22, 2, 42),
    }

    def test_each_solstice_is_within_three_minutes_of_the_published_time(self):
        for (year, month), when in self.PUBLISHED.items():
            off = outlook.solstice(year, month) - when.replace(tzinfo=timezone.utc)
            self.assertLess(abs(off.total_seconds()), 180, (year, month, off))

    def test_south_of_the_equator_the_longest_day_is_in_december(self):
        nzdt = timezone(timedelta(hours=13))
        markers = outlook.year_markers(2026, -41.29, nzdt)
        # 20:50 UTC on 21 December is 9:50am on the 22nd in New Zealand.
        self.assertEqual(markers[date(2026, 12, 22)], "Longest day")
        self.assertEqual(markers[date(2026, 6, 21)], "Shortest day")

    def test_north_of_it_they_swap(self):
        markers = outlook.year_markers(2026, 51.5, timezone.utc)
        self.assertEqual(markers[date(2026, 6, 21)], "Longest day")
        self.assertEqual(markers[date(2026, 12, 21)], "Shortest day")

    def test_the_coming_week_marks_the_longest_day_and_carries_the_daylight(self):
        today = date(2026, 12, 18)
        rows, weather = [], {}
        for offset in range(14, 0, -1):
            day = today - timedelta(days=offset)
            rows.append(row(day, 4.0, 20.0))
            weather[day.isoformat()] = sky(25)
        for offset in range(1, 8):
            day = today + timedelta(days=offset)
            weather[day.isoformat()] = dict(sky(25, forecast=True), daylight_s=54000.0 + offset)
        days = outlook.build(CFG, rows, weather, today)["days"]
        # Expected from the published time, in this machine's own time zone, as the app does.
        longest = datetime(2026, 12, 21, 20, 50, tzinfo=timezone.utc).astimezone().date()
        marked = {d["day"]: d["marker"] for d in days if d["marker"]}
        self.assertEqual(marked, {longest.isoformat(): "Longest day"})
        self.assertEqual(days[0]["daylight_s"], 54001.0)


class SkyTests(unittest.TestCase):
    """The word beside each day: its sunshine against a cloudless day's."""

    def test_clear_sky_matches_the_fao_56_worked_example(self):
        # FAO-56, example 8: 20 degrees south on 3 September, 32.2 MJ above the
        # atmosphere, of which three quarters reaches the ground on a clear day.
        self.assertAlmostEqual(outlook.clear_sky_mj(date(2026, 9, 3), -20.0), 0.75 * 32.2,
                               delta=0.1)

    def test_a_cloudless_winter_day_brings_a_quarter_of_a_summer_one(self):
        summer = outlook.clear_sky_mj(date(2026, 12, 21), -41.29)
        winter = outlook.clear_sky_mj(date(2026, 6, 21), -41.29)
        self.assertAlmostEqual(winter / summer, 0.27, delta=0.02)

    def test_the_words(self):
        self.assertEqual(outlook.sky_word(28.7, 32.1), "Sunny")
        self.assertEqual(outlook.sky_word(18.0, 32.1), "Some sun")
        self.assertEqual(outlook.sky_word(8.4, 32.1), "Cloudy")

    def test_the_same_sun_is_sunny_in_winter_and_cloudy_in_summer(self):
        june = outlook.clear_sky_mj(date(2026, 6, 21), -41.29)
        december = outlook.clear_sky_mj(date(2026, 12, 21), -41.29)
        self.assertEqual(outlook.sky_word(9.0, june), "Sunny")
        self.assertEqual(outlook.sky_word(9.0, december), "Cloudy")

    def test_each_coming_day_carries_its_word(self):
        rows, weather = steady_history(sun=29.0)
        self.assertEqual({d["sky"] for d in outlook.build(CFG, rows, weather, TODAY)["days"]},
                         {"Sunny"})


class TypicalMissTests(unittest.TestCase):
    """The miss shown on the card is honest: no day helps predict itself."""

    def test_each_day_is_predicted_from_the_others_only(self):
        # Eight weekend days in identical weather, so the seven others are exactly the
        # neighbours. Nothing imported; day i exported i kWh, all off-peak at 0.20.
        weekends = [d for d in (TODAY - timedelta(days=n) for n in range(1, 30))
                    if d.weekday() >= 5][:8]
        rows = [row(day, 0.0, float(i)) for i, day in enumerate(weekends)]
        weather = {day.isoformat(): sky(20.0) for day in weekends}
        model = outlook.Model(outlook.training_days(rows, weather, TODAY), {"tariff": TARIFF})
        exported = list(range(8))
        by_hand = [0.20 * abs(sum(exported[:i] + exported[i + 1:]) / 7 - e)
                   for i, e in enumerate(exported)]
        miss, _ = model.typical_miss()
        self.assertAlmostEqual(miss, sum(by_hand) / 8)


class WhatItLearnsFromTests(unittest.TestCase):
    def test_only_whole_real_days_with_real_weather(self):
        day = lambda n: TODAY - timedelta(days=n)   # noqa: E731
        rows = [row(day(1), 1, 1), row(day(2), 1, 1, no_data=True),
                row(day(3), 1, 1, estimated=True), row(day(4), 1, 1, implausible=True),
                row(day(5), 1, 1, coverage=0.9), row(day(6), 1, 1), row(day(7), 1, 1),
                row(TODAY, 1, 1)]
        weather = {d.isoformat(): sky(20) for d in (day(n) for n in range(1, 8))}
        weather[TODAY.isoformat()] = sky(20)
        weather[day(6).isoformat()] = sky(20, forecast=True)    # never checked against reality
        del weather[day(7).isoformat()]
        found = [d["day"] for d in outlook.training_days(rows, weather, TODAY)]
        self.assertEqual(found, [day(1).isoformat()])


class StateTests(unittest.TestCase):
    def test_no_location_says_so(self):
        rows, weather = steady_history()
        self.assertEqual(outlook.build({"tariff": TARIFF, "location": None}, rows, weather,
                                       TODAY)["state"], "no_location")

    def test_too_few_days_says_how_many(self):
        rows, weather = steady_history(days=outlook.MIN_DAYS - 1)
        self.assertEqual(outlook.build(CFG, rows, weather, TODAY),
                         {"state": "learning", "days": outlook.MIN_DAYS - 1,
                          "needed": outlook.MIN_DAYS})

    def test_enough_days_gives_an_outlook(self):
        rows, weather = steady_history(days=outlook.MIN_DAYS)
        self.assertEqual(outlook.build(CFG, rows, weather, TODAY)["state"], "ok")

    def test_no_forecast_yet_says_so(self):
        rows, weather = steady_history()
        weather = {day: w for day, w in weather.items() if not w["forecast"]}
        self.assertEqual(outlook.build(CFG, rows, weather, TODAY)["state"], "no_weather")


class OutlookEndpointTests(unittest.TestCase):
    """Readings and weather in the store, through to /api/outlook."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self._old = (store.DATA_DIR, store.DB_PATH, config.load)
        store.DATA_DIR = self.folder
        store.DB_PATH = os.path.join(self.folder, "samples.db")
        self._close()
        store.init()
        store._connect().execute("PRAGMA synchronous=OFF")
        api._finished_cycles.clear()
        # Flat rates: every day is 12 kWh in at 0.30 and 48 out at 0.10, plus 1.00.
        self.cfg = {
            "retailer": {"name": "Power", "currency_symbol": "$"},
            "tariff": {"gst_included": True, "daily_fixed": 1.00, "peak_windows": [],
                       "rates": {"peak": {"import": 0.30, "export": 0.10},
                                 "offpeak": {"import": 0.30, "export": 0.10}}},
            "billing": {"cycle_start_day": 1},
            "sampling": {"interval_seconds": 900, "max_kw": 30},
            "location": {"latitude": -41.29, "longitude": 174.78},
        }
        config.load = lambda force=False: self.cfg
        first = datetime.combine(date.today() - timedelta(days=20), time())
        last = datetime.combine(date.today(), time())
        hours = int((last - first).total_seconds() // 3600)
        for hour in range(hours + 1):
            store.add_sample(first + timedelta(hours=hour), 1000 + 0.5 * hour, 5000 + 2.0 * hour)
        days = [date.today() + timedelta(days=n) for n in range(-21, 8)]
        store.save_weather([{"day": d.isoformat(), "radiation_mj": 20.0, "temp_c": 15.0,
                             "code": 0, "forecast": d >= date.today()} for d in days],
                           datetime.now())
        app = Flask(__name__)
        app.register_blueprint(api.api, url_prefix="/api")
        self.client = app.test_client()

    def tearDown(self):
        api._finished_cycles.clear()
        self._close()
        store.DATA_DIR, store.DB_PATH, config.load = self._old
        shutil.rmtree(self.folder, ignore_errors=True)

    @staticmethod
    def _close():
        conn = getattr(store._thread, "conn", None)
        if conn is not None:
            conn.close()
            store._thread.conn = None

    def test_each_coming_day_is_what_a_recorded_day_came_to(self):
        data = self.client.get("/api/outlook").get_json()
        self.assertEqual(data["state"], "ok", data)
        self.assertEqual(len(data["days"]), 7)
        for day in data["days"]:
            self.assertAlmostEqual(day["net"], 12 * 0.30 - 48 * 0.10 + 1.00, places=2)
        self.assertEqual(data["typical_miss"], 0.0)
        self.assertEqual(data["learned_from"], 20)

    def test_without_a_location_it_says_so(self):
        self.cfg["location"] = None
        self.assertEqual(self.client.get("/api/outlook").get_json()["state"], "no_location")


if __name__ == "__main__":
    unittest.main(verbosity=2)
