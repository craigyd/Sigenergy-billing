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


# Weekday mornings and evenings, as on a real Ecotricity plan.
WINDOWS = [{"days": ["mon", "tue", "wed", "thu", "fri"], "from": 7 * 60, "to": 11 * 60},
           {"days": ["mon", "tue", "wed", "thu", "fri"], "from": 17 * 60, "to": 21 * 60}]
MONDAY_PEAK = datetime(2026, 12, 14, 8, 30)


class PeakFlowTests(unittest.TestCase):
    """The arrow on Today: energy crossing the meter at the peak rate."""

    def flow(self, newer, older="same", now=MONDAY_PEAK, state="ok", gap=60):
        """The two latest readings, `newer` taken 20 s before `now`."""
        older = newer if older == "same" else older
        recent = [{"at": now - timedelta(seconds=20), "power_kw": newer},
                  {"at": now - timedelta(seconds=20 + gap), "power_kw": older}]
        return api._peak_flow({"state": state, "age_seconds": 20, "power_kw": newer},
                              recent, WINDOWS, 60, now=now)

    def test_buying_and_selling_in_peak_time(self):
        self.assertEqual(self.flow(1.8), "import")
        self.assertEqual(self.flow(-3.4), "export")
        self.assertEqual(self.flow(1.8, 0.4), "import")

    def test_nothing_outside_peak_time(self):
        self.assertIsNone(self.flow(1.8, now=datetime(2026, 12, 14, 12, 0)))      # Monday midday
        self.assertIsNone(self.flow(-3.4, now=datetime(2026, 12, 19, 8, 30)))     # Saturday
        self.assertIsNone(self.flow(1.8, now=datetime(2026, 12, 14, 11, 0, 30)))  # just after it ends
        # Both readings from the last minute of peak, but peak is now over.
        self.assertIsNone(self.flow(1.8, now=datetime(2026, 12, 14, 11, 0, 5)))
        self.assertEqual(self.flow(1.8, now=datetime(2026, 12, 14, 17, 1, 30)), "import")

    def test_readings_from_before_peak_began_do_not_count(self):
        # A battery charging from the grid up to 17:00 is not buying at the peak rate.
        self.assertIsNone(self.flow(5.0, now=datetime(2026, 12, 14, 17, 0, 10)))
        self.assertIsNone(self.flow(5.0, now=datetime(2026, 12, 14, 17, 0, 50)))

    def test_nothing_while_the_battery_covers_the_house(self):
        # The grid then reads a few tens of watts either way, never a real flow.
        for kw in (0.0, 0.03, -0.04, 0.09, -0.09):
            self.assertIsNone(self.flow(kw), kw)
        self.assertEqual(self.flow(0.1), "import")
        self.assertEqual(self.flow(-0.1), "export")

    def test_a_lone_blip_or_a_change_of_way_is_not_a_flow(self):
        # The battery catching up after a kettle goes on: one reading, then nothing.
        self.assertIsNone(self.flow(0.25, 0.01))
        self.assertIsNone(self.flow(0.01, 0.25))
        # Swinging one way then the other from minute to minute.
        self.assertIsNone(self.flow(1.29, -0.79))
        self.assertIsNone(self.flow(-0.67, 0.58))
        self.assertIsNone(self.flow(1.8, None))

    def test_nothing_when_the_readings_are_not_current(self):
        self.assertIsNone(self.flow(2.0, state="down"))
        self.assertIsNone(self.flow(None))
        # The sampler stopped for a while between them.
        self.assertIsNone(self.flow(2.0, gap=600))
        self.assertEqual(self.flow(2.0, gap=180), "import")
        # Only one reading so far.
        self.assertIsNone(api._peak_flow({"state": "ok", "age_seconds": 20, "power_kw": 2.0},
                                         [{"at": MONDAY_PEAK, "power_kw": 2.0}], WINDOWS, 60,
                                         now=MONDAY_PEAK))


if __name__ == "__main__":
    unittest.main(verbosity=2)
