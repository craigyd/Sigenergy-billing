"""Fetching the weather: when, what for, and never for the wrong place.

Open-Meteo is replaced by a stand-in that records what it was asked and answers
in Open-Meteo's own shape, so nothing here touches the internet.
"""
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from app import config, store, weather  # noqa: E402

NOW = datetime(2026, 11, 21, 9, 0)
HERE_NZ = {"latitude": -41.29, "longitude": 174.78}


class FakeOpenMeteo:
    """Answers any date range with a day per date: 20 MJ of sun, 15 degrees."""

    def __init__(self, today=NOW.date()):
        self.calls = []
        self.today = today
        self.fail = False

    def __call__(self, url, params):
        self.calls.append((url, dict(params)))
        if self.fail:
            raise OSError("network unreachable")
        if url == weather.ARCHIVE_URL:
            first = date.fromisoformat(params["start_date"])
            last = date.fromisoformat(params["end_date"])
        else:
            first = self.today - timedelta(days=params["past_days"])
            last = self.today + timedelta(days=params["forecast_days"] - 1)
        days = [(first + timedelta(days=n)).isoformat() for n in range((last - first).days + 1)]
        return {"daily": {"time": days, "shortwave_radiation_sum": [20.0] * len(days),
                          "temperature_2m_mean": [15.0] * len(days),
                          "weather_code": [3] * len(days),
                          "daylight_duration": [50000.0] * len(days)}}


class WeatherTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self._old = (store.DATA_DIR, store.DB_PATH, config.load)
        store.DATA_DIR = self.folder
        store.DB_PATH = os.path.join(self.folder, "samples.db")
        self._close()
        store.init()
        self.location = dict(HERE_NZ)
        config.load = lambda force=False: {"location": self.location}
        self.api = FakeOpenMeteo()
        self.updater = weather.Updater(fetch=self.api)

    def tearDown(self):
        self._close()
        store.DATA_DIR, store.DB_PATH, config.load = self._old
        shutil.rmtree(self.folder, ignore_errors=True)

    @staticmethod
    def _close():
        conn = getattr(store._thread, "conn", None)
        if conn is not None:
            conn.close()
            store._thread.conn = None

    def test_parse_marks_today_and_after_as_forecast(self):
        rows = weather.parse({"daily": {"time": ["2026-11-20", "2026-11-21", "2026-11-22"],
                                        "shortwave_radiation_sum": [25.8, 28.5, None],
                                        "temperature_2m_mean": [15.3, 15.6, 15.9],
                                        "weather_code": [51, 3, 0]}}, date(2026, 11, 21))
        self.assertEqual([r["forecast"] for r in rows], [False, True, True])
        self.assertEqual(rows[0]["radiation_mj"], 25.8)
        self.assertIsNone(rows[2]["radiation_mj"])

    def test_parse_keeps_the_daylight_and_copes_without_it(self):
        payload = {"daily": {"time": ["2026-12-10"], "shortwave_radiation_sum": [29.0],
                             "temperature_2m_mean": [16.0], "weather_code": [0],
                             "daylight_duration": [54270.3]}}
        self.assertEqual(weather.parse(payload, date(2026, 12, 10))[0]["daylight_s"], 54270.3)
        del payload["daily"]["daylight_duration"]
        self.assertIsNone(weather.parse(payload, date(2026, 12, 10))[0]["daylight_s"])

    def test_the_daylight_is_stored_and_read_back(self):
        store.save_weather([{"day": "2026-12-22", "radiation_mj": 30.0, "temp_c": 17.0,
                             "code": 0, "daylight_s": 54790.0, "forecast": True}], NOW)
        self.assertEqual(store.weather()["2026-12-22"]["daylight_s"], 54790.0)

    def test_weather_stored_before_daylight_arrived_still_reads(self):
        self._close()
        os.remove(store.DB_PATH)
        import sqlite3
        conn = sqlite3.connect(store.DB_PATH)
        conn.execute("CREATE TABLE weather (day TEXT PRIMARY KEY, radiation_mj REAL, "
                     "temp_c REAL, code INTEGER, forecast INTEGER NOT NULL, "
                     "fetched_at INTEGER NOT NULL)")
        conn.execute("INSERT INTO weather VALUES ('2026-11-01', 20.0, 15.0, 3, 0, 1790000000)")
        conn.commit()
        conn.close()
        store.init()
        self.assertIsNone(store.weather()["2026-11-01"]["daylight_s"])
        self.assertEqual(store.weather()["2026-11-01"]["radiation_mj"], 20.0)

    def test_the_past_and_the_coming_week_are_stored(self):
        self.assertTrue(self.updater.refresh(NOW))
        stored = store.weather()
        self.assertFalse(stored["2026-11-20"]["forecast"])
        self.assertTrue(stored["2026-11-28"]["forecast"])
        self.assertIn((NOW.date() - timedelta(days=weather.PAST_DAYS)).isoformat(), stored)

    def test_only_the_rounded_location_is_sent(self):
        self.location = {"latitude": -41.29, "longitude": 174.78}
        self.updater.refresh(NOW)
        _, params = self.api.calls[0]
        self.assertEqual((params["latitude"], params["longitude"]), ("-41.29", "174.78"))

    def test_nothing_is_fetched_without_a_location(self):
        self.location = None
        self.assertFalse(self.updater.refresh(NOW))
        self.assertEqual(self.api.calls, [])

    def test_not_fetched_again_for_three_hours(self):
        self.updater.refresh(NOW)
        self.updater.refresh(NOW + timedelta(hours=2, minutes=59))
        self.assertEqual(len(self.api.calls), 1)
        self.updater.refresh(NOW + timedelta(hours=3))
        self.assertEqual(len(self.api.calls), 2)

    def test_a_failure_is_retried_after_a_quarter_hour_not_every_ten_minutes(self):
        self.api.fail = True
        self.assertFalse(self.updater.refresh(NOW))
        self.assertIn("network unreachable", self.updater.status()["last_error"])
        self.updater.refresh(NOW + timedelta(minutes=10))
        self.assertEqual(len(self.api.calls), 1)
        self.api.fail = False
        self.assertTrue(self.updater.refresh(NOW + timedelta(minutes=15)))
        self.assertIsNone(self.updater.status()["last_error"])

    def test_saving_settings_fetches_straight_away(self):
        self.updater.refresh(NOW)
        self.updater.poke()
        self.assertTrue(self.updater.refresh(NOW + timedelta(minutes=1)))

    def test_a_new_location_throws_away_the_old_one_s_weather(self):
        store.save_weather([{"day": "2026-01-01", "radiation_mj": 1.0, "temp_c": 1.0,
                             "code": 0, "forecast": False}], NOW)
        store.set_note("weather_location", "-36.85,174.76", NOW)
        self.updater.refresh(NOW)
        self.assertNotIn("2026-01-01", store.weather())

    def test_the_same_location_keeps_its_weather(self):
        store.set_note("weather_location", "-41.29,174.78", NOW)
        store.save_weather([{"day": "2026-01-01", "radiation_mj": 1.0, "temp_c": 1.0,
                             "code": 0, "forecast": False}], NOW)
        self.updater.refresh(NOW)
        self.assertIn("2026-01-01", store.weather())

    def test_recorded_days_too_old_for_the_forecast_come_from_the_archive_once(self):
        store.add_sample(datetime(2026, 5, 1, 12), 1.0, 1.0)
        self.updater.refresh(NOW)
        archive = [params for url, params in self.api.calls if url == weather.ARCHIVE_URL]
        reach = NOW.date() - timedelta(days=weather.PAST_DAYS)
        self.assertEqual(archive[0]["start_date"], "2026-05-01")
        self.assertEqual(archive[0]["end_date"], (reach - timedelta(days=1)).isoformat())
        self.assertIn("2026-05-01", store.weather())
        # Stored as it happened, so never asked for again.
        self.updater.refresh(NOW + timedelta(hours=3))
        archive = [params for url, params in self.api.calls if url == weather.ARCHIVE_URL]
        self.assertEqual(len(archive), 1)

    def test_recent_readings_need_no_archive(self):
        store.add_sample(datetime(2026, 9, 25, 12), 1.0, 1.0)
        self.updater.refresh(NOW)
        self.assertEqual([url for url, _ in self.api.calls], [weather.FORECAST_URL])


if __name__ == "__main__":
    unittest.main(verbosity=2)
