"""Tests for naming the grid import and export registers.

The important behaviour is the refusal: while the grid is idle every grid
counter sits still, and anything the code concluded from that would be a guess
dressed up as a finding. A wrong answer here bills every kWh backwards.
"""
import os
import sys
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import identify  # noqa: E402

START = datetime(2026, 10, 2, 18, 0)


def power(series, step_minutes=1):
    return [(START + timedelta(minutes=i * step_minutes), kw)
            for i, kw in enumerate(series)]


def counter(values, step_minutes=1):
    return [(START + timedelta(minutes=i * step_minutes), v)
            for i, v in enumerate(values)]


class IdleGridTests(unittest.TestCase):
    def test_it_refuses_to_decide_while_nothing_is_flowing(self):
        # A battery holding the house at zero: every counter flat.
        result = identify.verdict(power([0.0] * 10),
                                  {30200: counter([1000] * 10),
                                   30204: counter([900] * 10)})
        self.assertFalse(result["ready"])
        self.assertIsNone(result["import_address"])
        self.assertIsNone(result["export_address"])

    def test_it_says_why_it_cannot_decide(self):
        result = identify.verdict(power([0.0] * 10), {30200: counter([1000] * 10)})
        self.assertIn("idle", result["reason"])

    def test_importing_only_is_not_enough_to_name_the_export_register(self):
        # 6 kW for 10 minutes is a real import, but nothing went the other way.
        result = identify.verdict(power([6.0] * 11),
                                  {30200: counter(range(1000, 1011)),
                                   30204: counter([900] * 11)})
        self.assertFalse(result["ready"])
        self.assertIn("sent to the grid", result["reason"])

    def test_no_readings_at_all_is_reported_not_crashed(self):
        result = identify.verdict([], {})
        self.assertFalse(result["ready"])
        self.assertEqual(result["candidates"], [])


class RealFlowTests(unittest.TestCase):
    """Energy both ways, with counters that move by the matching amounts."""

    def setUp(self):
        """Import at 6 kW, pass through zero, then export at 6 kW.

        The expected totals are worked out by hand, not from the code being
        tested, so a bug in the integration cannot move the target with it:
          six 1-minute intervals at 6 kW      = 0.60 kWh
          one interval ramping 6 kW -> 0      = 0.05 kWh
                                      import total 0.65 kWh
        and the same the other way for export.
        """
        self.power = power([6.0] * 7 + [0.0] + [-6.0] * 7)
        self.kwh = 0.65
        units = 65                                   # 0.65 kWh at gain 100
        # climbs through the import phase (first 8 points), then holds
        self.imp = counter([1000 + round(units * min(i, 7) / 7) for i in range(8)]
                           + [1000 + units] * 7)
        # holds through the import phase, then climbs
        self.exp = counter([900] * 8
                           + [900 + round(units * (i + 1) / 7) for i in range(7)])

    def test_it_names_the_import_register(self):
        result = identify.verdict(self.power, {30200: self.imp, 30204: self.exp})
        self.assertEqual(result["import_address"], 30200)

    def test_it_names_the_export_register(self):
        result = identify.verdict(self.power, {30200: self.imp, 30204: self.exp})
        self.assertEqual(result["export_address"], 30204)

    def test_it_reports_ready(self):
        result = identify.verdict(self.power, {30200: self.imp, 30204: self.exp})
        self.assertTrue(result["ready"], result["reason"])

    def test_the_integrated_totals_are_reported(self):
        result = identify.verdict(self.power, {30200: self.imp, 30204: self.exp})
        self.assertAlmostEqual(result["imported_kwh"], self.kwh, places=2)
        self.assertAlmostEqual(result["exported_kwh"], self.kwh, places=2)

    def test_a_counter_that_never_moves_is_not_named(self):
        flat = counter([5000] * 13)
        result = identify.verdict(self.power,
                                  {30200: self.imp, 30204: self.exp, 30216: flat})
        self.assertNotIn(30216, (result["import_address"], result["export_address"]))

    def test_a_counter_that_moves_far_too_much_is_not_named(self):
        runaway = counter([i * 5000 for i in range(13)])
        result = identify.verdict(self.power,
                                  {30200: self.imp, 30204: self.exp, 30236: runaway})
        self.assertEqual(result["import_address"], 30200)

    def test_two_identical_counters_cannot_be_told_apart(self):
        result = identify.verdict(self.power,
                                  {30200: self.imp, 30201: self.imp, 30204: self.exp})
        self.assertIsNone(result["import_address"])
        self.assertFalse(result["ready"])
        self.assertIn("cannot be told apart", result["reason"])

    def test_nothing_matching_is_reported_as_the_wrong_block(self):
        unrelated = counter([7000] * 13)
        result = identify.verdict(self.power, {30900: unrelated})
        self.assertFalse(result["ready"])
        self.assertIn("does not hold the grid totals", result["reason"])

    def test_a_reset_during_the_import_stretch_is_not_a_huge_import(self):
        """The reset guard that matters: the one inside the directional check.

        An inverter zeroing its totals mid-afternoon must not be read as having
        imported its entire lifetime total in one interval.
        """
        # Climbs 10 units per interval, resets to 5 part way, climbs again.
        # Six real climbs of 10 units = 60 units = 0.60 kWh. Counting the drop
        # as movement instead gives a nonsensical -9.65 kWh.
        resetting = counter([1000, 1010, 1020, 1030, 5, 15, 25, 35] + [35] * 7)
        result = identify.verdict(self.power, {30200: resetting, 30204: self.exp})
        moved = next(c["moved_while_importing_kwh"] for c in result["candidates"]
                     if c["address"] == 30200)
        self.assertAlmostEqual(moved, 0.60, places=2,
                               msg="the reset was not ignored; see the value")

    def test_a_counter_reset_does_not_become_a_huge_movement(self):
        """The inverter zeroing its totals must not read as a vast import.

        Eleven real climbs of 10 units = 110 units = 1.10 kWh. Counting the
        1015-unit drop as movement as well gives -9.05 kWh, which is not merely
        wrong but the wrong sign - so the expected value is asserted exactly
        rather than as "less than something".
        """
        resetting = counter([1000, 1010, 1020, 5, 15, 25, 35, 45, 55, 65, 75, 85, 95])
        result = identify.verdict(self.power, {30200: resetting})
        moved = next(c["moved_kwh"] for c in result["candidates"] if c["address"] == 30200)
        self.assertAlmostEqual(moved, 1.10, places=2)

    def test_a_counter_that_climbs_both_ways_is_not_named(self):
        """A total-throughput counter climbs whichever way energy is going.

        Its total movement matches, so without checking that a candidate sits
        STILL in the other direction it would be mistaken for the real one.
        """
        units = 65
        rising_in = [round(units * min(i, 7) / 7) for i in range(8)] + [units] * 7
        rising_out = [0] * 8 + [round(units * (i + 1) / 7) for i in range(7)]
        throughput = counter([2000 + a + b for a, b in zip(rising_in, rising_out)])
        result = identify.verdict(
            self.power, {30200: self.imp, 30204: self.exp, 30208: throughput})
        self.assertEqual(result["import_address"], 30200)
        self.assertEqual(result["export_address"], 30204)


class ScaleTests(unittest.TestCase):
    def test_the_scale_is_applied_to_the_movement(self):
        readings = {30200: counter([0, 100])}
        at_100 = identify.verdict(power([0.0, 0.0]), readings, scale=0.01)
        at_1000 = identify.verdict(power([0.0, 0.0]), readings, scale=0.001)
        self.assertAlmostEqual(at_100["candidates"][0]["moved_kwh"], 1.0)
        self.assertAlmostEqual(at_1000["candidates"][0]["moved_kwh"], 0.1)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class ScalingTests(unittest.TestCase):
    """The verdict runs inside the sampler, on every reading.

    It was quadratic in the length of the log: a day took 0.8s, and a week
    would have taken the best part of a minute - stalling the thing that takes
    the readings. The bound here is ~20x the measured time, so it fails on a
    genuine return to quadratic and not on a slow machine.
    """

    def test_a_week_of_readings_is_judged_quickly(self):
        import time
        minutes = 7 * 24 * 60
        samples = power([6.0 if i % 400 < 200 else -6.0 for i in range(minutes)])
        counters = {a: counter([100000 + i for i in range(minutes)])
                    for a in range(30200, 30240, 4)}
        began = time.time()
        identify.verdict(samples, counters)
        took = time.time() - began
        self.assertLess(took, 2.5, "the verdict has gone quadratic again (%.2fs)" % took)
