"""The live status: is the inverter being read right now, and what is flowing.

It exists for the day the vendor's cloud is down and its app shows nothing -
the question then is whether the house is still talking to the grid, and a
wrong "online" sends someone to reboot a system that was fine, or not.
"""
import os
import sys
import unittest
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from app import api  # noqa: E402

NOW = datetime(2026, 10, 17, 12, 0, 0)


def reading(seconds_ago, power_kw=-3.2):
    return {"at": NOW - timedelta(seconds=seconds_ago), "power_kw": power_kw}


class LiveStatusTests(unittest.TestCase):
    def status(self, latest, interval=60):
        return api._live_status(latest, interval, now=NOW)

    def test_a_fresh_reading_is_ok_and_carries_the_flow(self):
        self.assertEqual(self.status(reading(45)),
                         {"state": "ok", "age_seconds": 45, "power_kw": -3.2})

    def test_three_missed_intervals_is_the_limit(self):
        self.assertEqual(self.status(reading(180))["state"], "ok")
        self.assertEqual(self.status(reading(181))["state"], "down")

    def test_a_long_interval_waits_three_of_them(self):
        self.assertEqual(self.status(reading(800), interval=300)["state"], "ok")
        self.assertEqual(self.status(reading(901), interval=300)["state"], "down")

    def test_a_short_interval_still_allows_three_minutes(self):
        # A register scan holds the sampler off for over a minute; that is not an outage.
        self.assertEqual(self.status(reading(170), interval=10)["state"], "ok")

    def test_an_old_reading_does_not_report_its_flow_as_current(self):
        down = self.status(reading(600))
        self.assertEqual(down["state"], "down")
        self.assertIsNone(down["power_kw"])
        self.assertEqual(down["age_seconds"], 600)

    def test_no_readings_yet_is_waiting(self):
        self.assertEqual(self.status(None)["state"], "waiting")

    def test_a_reading_without_power_is_still_ok(self):
        self.assertEqual(self.status(reading(30, power_kw=None)),
                         {"state": "ok", "age_seconds": 30, "power_kw": None})

    def test_a_clock_ahead_of_the_reading_is_not_a_negative_age(self):
        self.assertEqual(self.status(reading(-5))["age_seconds"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
