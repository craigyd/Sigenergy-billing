"""Tests for the day/band/money maths.

Each one is written so that it fails if the behaviour it names is broken - the
split tests check the actual proportions, not just that something came back.
"""
import os
import sys
import unittest
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import billing, config  # noqa: E402

WINDOWS = [
    {"days": ["mon", "tue", "wed", "thu", "fri"], "from": 7 * 60, "to": 11 * 60},
    {"days": ["mon", "tue", "wed", "thu", "fri"], "from": 17 * 60, "to": 21 * 60},
]
TARIFF = {
    "daily_fixed": 1.78,
    "rates": {"peak": {"import": 0.4502, "export": 0.2100},
              "offpeak": {"import": 0.2958, "export": 0.1600}},
    "peak_windows": WINDOWS,
}

# 2026-10-05 is a Monday.
MON = date(2026, 10, 5)
SAT = date(2026, 10, 10)


def dt(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute)


def sample(moment, imported, exported, epoch=None):
    """A stored reading: (local time, epoch seconds, import total, export total).

    `epoch` defaults to the local time read as if there were no daylight saving,
    which is what an ordinary interval looks like.
    """
    if epoch is None:
        epoch = (moment - datetime(2000, 1, 1)).total_seconds()
    return (moment, epoch, imported, exported)


class BandTests(unittest.TestCase):
    def test_weekday_morning_window_is_peak(self):
        self.assertEqual(billing.band_at(dt(MON, 8), WINDOWS), "peak")

    def test_minute_before_the_window_is_offpeak(self):
        self.assertEqual(billing.band_at(dt(MON, 6, 59), WINDOWS), "offpeak")

    def test_window_end_is_exclusive(self):
        self.assertEqual(billing.band_at(dt(MON, 11), WINDOWS), "offpeak")

    def test_weekend_has_no_peak(self):
        self.assertEqual(billing.band_at(dt(SAT, 8), WINDOWS), "offpeak")

    def test_no_windows_means_everything_is_offpeak(self):
        self.assertEqual(billing.band_at(dt(MON, 8), []), "offpeak")


class SplitTests(unittest.TestCase):
    def test_interval_inside_one_band_is_one_piece(self):
        pieces = billing.split_interval(dt(MON, 8), dt(MON, 9), WINDOWS)
        self.assertEqual(pieces, [(MON, "peak", 3600.0)])

    def test_interval_crossing_a_band_edge_splits_at_the_edge(self):
        pieces = billing.split_interval(dt(MON, 6, 30), dt(MON, 7, 30), WINDOWS)
        self.assertEqual(pieces, [(MON, "offpeak", 1800.0), (MON, "peak", 1800.0)])

    def test_interval_crossing_midnight_splits_across_days(self):
        pieces = billing.split_interval(dt(MON, 23, 30), dt(MON, 23, 30).replace(day=6, hour=0, minute=30),
                                        WINDOWS)
        self.assertEqual(pieces, [(MON, "offpeak", 1800.0), (date(2026, 10, 6), "offpeak", 1800.0)])

    def test_backwards_interval_is_empty(self):
        self.assertEqual(billing.split_interval(dt(MON, 9), dt(MON, 8), WINDOWS), [])

    def test_zero_length_interval_is_empty(self):
        self.assertEqual(billing.split_interval(dt(MON, 9), dt(MON, 9), WINDOWS), [])


class AllocateTests(unittest.TestCase):
    def test_energy_lands_in_the_band_it_was_used_in(self):
        samples = [sample(dt(MON, 8), 100.0, 50.0), sample(dt(MON, 9), 102.0, 50.0)]
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=600)
        self.assertAlmostEqual(days[MON]["peak"]["import_kwh"], 2.0)
        self.assertAlmostEqual(days[MON]["offpeak"]["import_kwh"], 0.0)

    def test_energy_across_an_edge_splits_in_proportion_to_time(self):
        # 06:30 to 07:30, 2 kWh: half an hour off-peak, half an hour peak.
        samples = [sample(dt(MON, 6, 30), 100.0, 0.0), sample(dt(MON, 7, 30), 102.0, 0.0)]
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=7200)
        self.assertAlmostEqual(days[MON]["offpeak"]["import_kwh"], 1.0)
        self.assertAlmostEqual(days[MON]["peak"]["import_kwh"], 1.0)

    def test_an_uneven_split_follows_the_time_in_each_band(self):
        # 06:45 to 07:45, 4 kWh: a quarter of an hour off-peak, three quarters
        # peak. An even split between the two pieces would also pass a 50/50
        # case, so the proportions are only really checked by an uneven one.
        samples = [sample(dt(MON, 6, 45), 100.0, 0.0), sample(dt(MON, 7, 45), 104.0, 0.0)]
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=7200)
        self.assertAlmostEqual(days[MON]["offpeak"]["import_kwh"], 1.0)
        self.assertAlmostEqual(days[MON]["peak"]["import_kwh"], 3.0)

    def test_energy_across_midnight_splits_between_the_two_days(self):
        samples = [sample(dt(MON, 23, 30), 100.0, 0.0), sample(datetime(2026, 10, 6, 0, 30), 104.0, 0.0)]
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=7200)
        self.assertAlmostEqual(days[MON]["offpeak"]["import_kwh"], 2.0)
        self.assertAlmostEqual(days[date(2026, 10, 6)]["offpeak"]["import_kwh"], 2.0)

    def test_counter_going_backwards_contributes_nothing(self):
        samples = [sample(dt(MON, 8), 100.0, 50.0), sample(dt(MON, 9), 3.0, 1.0)]
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=600)
        self.assertAlmostEqual(days[MON]["peak"]["import_kwh"], 0.0)
        self.assertTrue(days[MON]["estimated"])

    def test_one_counter_resetting_keeps_the_other_one(self):
        # Import counter rolls back to zero; the export credit earned over the
        # same interval is still real and must survive.
        samples = [sample(dt(MON, 8), 100.0, 50.0), sample(dt(MON, 9), 3.0, 52.0)]
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=7200)
        self.assertAlmostEqual(days[MON]["peak"]["import_kwh"], 0.0)
        self.assertAlmostEqual(days[MON]["peak"]["export_kwh"], 2.0)
        self.assertTrue(days[MON]["estimated"])

    def test_a_long_gap_marks_the_day_estimated(self):
        samples = [sample(dt(MON, 8), 100.0, 0.0), sample(dt(MON, 12), 110.0, 0.0)]
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=600)
        self.assertTrue(days[MON]["estimated"])
        self.assertAlmostEqual(
            days[MON]["peak"]["import_kwh"] + days[MON]["offpeak"]["import_kwh"], 10.0)

    def test_a_short_gap_does_not_mark_the_day_estimated(self):
        samples = [sample(dt(MON, 8), 100.0, 0.0), sample(dt(MON, 8, 1), 100.1, 0.0)]
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=600)
        self.assertFalse(days[MON]["estimated"])

    def test_an_impossible_power_level_is_flagged(self):
        # A wrong register - the system clock, say - still produces a number.
        samples = [sample(dt(MON, 8), 0.0, 0.0), sample(dt(MON, 8, 1), 600.0, 0.0)]  # 600 kWh in a minute
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=600, max_kw=30)
        self.assertTrue(days[MON]["implausible"])

    def test_a_normal_house_load_is_not_flagged(self):
        samples = [sample(dt(MON, 8), 0.0, 0.0), sample(dt(MON, 9), 3.0, 0.0)]  # 3 kW for an hour
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=7200, max_kw=30)
        self.assertFalse(days[MON]["implausible"])

    def test_a_big_export_burst_is_flagged_too(self):
        samples = [sample(dt(MON, 8), 0.0, 0.0), sample(dt(MON, 8, 1), 0.0, 600.0)]
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=600, max_kw=30)
        self.assertTrue(days[MON]["implausible"])

    def test_without_a_limit_nothing_is_flagged(self):
        samples = [sample(dt(MON, 8), 0.0, 0.0), sample(dt(MON, 8, 1), 600.0, 0.0)]
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=600, max_kw=None)
        self.assertFalse(days[MON]["implausible"])

    def test_a_spring_forward_does_not_invent_an_hour(self):
        """Local clock jumps 02:00 -> 03:00 but only 5 real minutes passed."""
        before = dt(MON, 1, 58)
        after = dt(MON, 3, 3)          # local clock, one hour ahead
        samples = [sample(before, 100.0, 0.0, epoch=1000.0),
                   sample(after, 100.5, 0.0, epoch=1300.0)]   # 300s elapsed
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=600, max_kw=None)
        total = days[MON]["peak"]["import_kwh"] + days[MON]["offpeak"]["import_kwh"]
        self.assertAlmostEqual(total, 0.5)
        self.assertAlmostEqual(days[MON]["covered_seconds"], 300.0)
        self.assertTrue(days[MON]["estimated"])

    def test_a_fall_back_does_not_lose_the_energy(self):
        """Local clock goes backwards 03:00 -> 02:00; the kWh are still real."""
        before = dt(MON, 2, 58)
        after = dt(MON, 2, 3)          # local clock, one hour back
        samples = [sample(before, 100.0, 0.0, epoch=1000.0),
                   sample(after, 100.5, 0.0, epoch=1300.0)]
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=600, max_kw=None)
        total = days[MON]["peak"]["import_kwh"] + days[MON]["offpeak"]["import_kwh"]
        self.assertAlmostEqual(total, 0.5)
        self.assertTrue(days[MON]["estimated"])

    def test_a_duplicate_timestamp_contributes_nothing(self):
        samples = [sample(dt(MON, 8), 100.0, 0.0, epoch=1000.0),
                   sample(dt(MON, 8), 105.0, 0.0, epoch=1000.0)]
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=600, max_kw=None)
        self.assertAlmostEqual(days[MON]["peak"]["import_kwh"], 0.0)

    def test_a_clock_jump_does_not_hide_an_impossible_rate(self):
        # 5 real minutes, but the local clock says an hour passed. 10 kWh in
        # five minutes is 120 kW and must still be flagged.
        samples = [sample(dt(MON, 1, 58), 0.0, 0.0, epoch=1000.0),
                   sample(dt(MON, 3, 3), 10.0, 0.0, epoch=1300.0)]
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=7200, max_kw=30)
        self.assertTrue(days[MON]["implausible"])

    def test_a_single_sample_produces_no_energy(self):
        days = billing.allocate([sample(dt(MON, 8), 100.0, 0.0)], WINDOWS, max_gap_seconds=600)
        self.assertAlmostEqual(days[MON]["peak"]["import_kwh"], 0.0)
        self.assertAlmostEqual(days[MON]["covered_seconds"], 0.0)


class PriceTests(unittest.TestCase):
    def energy(self, peak_in=0.0, offpeak_in=0.0, peak_out=0.0, offpeak_out=0.0):
        return {"peak": {"import_kwh": peak_in, "export_kwh": peak_out},
                "offpeak": {"import_kwh": offpeak_in, "export_kwh": offpeak_out},
                "estimated": False, "covered_seconds": 86400.0}

    def test_peak_import_uses_the_peak_rate(self):
        priced = billing.price_day(self.energy(peak_in=10.0), TARIFF)
        self.assertAlmostEqual(priced["import_cost"], round(10 * 0.4502, 2))

    def test_offpeak_import_uses_the_offpeak_rate(self):
        priced = billing.price_day(self.energy(offpeak_in=10.0), TARIFF)
        self.assertAlmostEqual(priced["import_cost"], round(10 * 0.2958, 2))

    def test_peak_export_uses_the_peak_export_rate(self):
        # The old dashboard credited every exported kWh at the off-peak rate.
        priced = billing.price_day(self.energy(peak_out=10.0), TARIFF)
        self.assertAlmostEqual(priced["export_credit"], round(10 * 0.2100, 2))
        self.assertNotAlmostEqual(priced["export_credit"], round(10 * 0.1600, 2))

    def test_net_is_cost_minus_credit_plus_fixed(self):
        priced = billing.price_day(self.energy(peak_in=10.0, peak_out=20.0), TARIFF)
        expected = round(10 * 0.4502 - 20 * 0.2100 + 1.78, 2)
        self.assertAlmostEqual(priced["net"], expected)

    def test_a_day_of_pure_export_is_a_credit_once_it_beats_the_fixed_charge(self):
        priced = billing.price_day(self.energy(offpeak_out=50.0), TARIFF)
        self.assertLess(priced["net"], 0)

    def test_fixed_charge_can_be_left_out(self):
        priced = billing.price_day(self.energy(), TARIFF, include_fixed=False)
        self.assertAlmostEqual(priced["net"], 0.0)


class CycleTests(unittest.TestCase):
    def test_on_the_start_day_the_cycle_starts_today(self):
        start, end = billing.cycle_bounds(25, date(2026, 10, 25))
        self.assertEqual(start, date(2026, 10, 25))
        self.assertEqual(end, date(2026, 11, 24))

    def test_before_the_start_day_the_cycle_began_last_month(self):
        start, end = billing.cycle_bounds(25, date(2026, 10, 2))
        self.assertEqual(start, date(2026, 9, 25))
        self.assertEqual(end, date(2026, 10, 24))

    def test_cycle_rolls_over_the_new_year(self):
        start, end = billing.cycle_bounds(25, date(2026, 12, 30))
        self.assertEqual(start, date(2026, 12, 25))
        self.assertEqual(end, date(2027, 1, 24))

    def test_january_before_the_start_day_goes_back_to_december(self):
        start, end = billing.cycle_bounds(25, date(2027, 1, 3))
        self.assertEqual(start, date(2026, 12, 25))
        self.assertEqual(end, date(2027, 1, 24))

    def test_february_cycle_has_the_right_length(self):
        start, end = billing.cycle_bounds(28, date(2027, 2, 28))
        self.assertEqual(start, date(2027, 2, 28))
        self.assertEqual(end, date(2027, 3, 27))

    def test_calendar_month_bounds(self):
        first, last = billing.month_bounds(date(2026, 10, 2))
        self.assertEqual(first, date(2026, 10, 1))
        self.assertEqual(last, date(2026, 10, 31))

    def test_calendar_month_bounds_handle_february(self):
        first, last = billing.month_bounds(date(2028, 2, 10))
        self.assertEqual(first, date(2028, 2, 1))
        self.assertEqual(last, date(2028, 2, 29))

    def test_days_between_includes_both_ends(self):
        days = billing.days_between(date(2026, 10, 1), date(2026, 10, 3))
        self.assertEqual(days, [date(2026, 10, 1), date(2026, 10, 2), date(2026, 10, 3)])


class ConfigValidationTests(unittest.TestCase):
    def base(self):
        return {
            "retailer": {"name": "Test", "currency_symbol": "$"},
            "inverter": {"host": "10.0.0.1", "port": 502, "device_id": 1,
                         "registers": {
                             "grid_import_kwh": {"address": 30000, "words": 2, "scale": 0.01},
                             "grid_export_kwh": {"address": 30002, "words": 2, "scale": 0.01}}},
            "tariff": {"daily_fixed": 1.78,
                       "rates": {"peak": {"import": 0.45, "export": 0.21},
                                 "offpeak": {"import": 0.29, "export": 0.16}},
                       "peak_windows": [{"days": ["mon"], "from": "07:00", "to": "11:00"}]},
            "billing": {"cycle_start_day": 25},
            "sampling": {"interval_seconds": 60},
            "ui": {"poll_seconds": 5},
        }

    def test_a_good_config_passes(self):
        clean = config.validate(self.base())
        self.assertEqual(clean["tariff"]["peak_windows"][0]["from"], 420)

    def test_missing_host_is_rejected(self):
        raw = self.base()
        del raw["inverter"]["host"]
        with self.assertRaises(config.ConfigError):
            config.validate(raw)

    def test_cycle_day_above_28_is_rejected(self):
        raw = self.base()
        raw["billing"]["cycle_start_day"] = 31
        with self.assertRaises(config.ConfigError):
            config.validate(raw)

    def test_overlapping_peak_windows_are_rejected(self):
        raw = self.base()
        raw["tariff"]["peak_windows"] = [
            {"days": ["mon"], "from": "07:00", "to": "11:00"},
            {"days": ["mon"], "from": "10:00", "to": "12:00"},
        ]
        with self.assertRaises(config.ConfigError) as caught:
            config.validate(raw)
        self.assertIn("overlap", str(caught.exception))

    def test_touching_windows_are_allowed(self):
        raw = self.base()
        raw["tariff"]["peak_windows"] = [
            {"days": ["mon"], "from": "07:00", "to": "11:00"},
            {"days": ["mon"], "from": "11:00", "to": "12:00"},
        ]
        config.validate(raw)

    def test_windows_on_different_days_do_not_count_as_overlapping(self):
        raw = self.base()
        raw["tariff"]["peak_windows"] = [
            {"days": ["mon"], "from": "07:00", "to": "11:00"},
            {"days": ["tue"], "from": "07:00", "to": "11:00"},
        ]
        config.validate(raw)

    def test_a_window_ending_before_it_starts_is_rejected(self):
        raw = self.base()
        raw["tariff"]["peak_windows"] = [{"days": ["mon"], "from": "21:00", "to": "07:00"}]
        with self.assertRaises(config.ConfigError):
            config.validate(raw)

    def test_import_and_export_cannot_share_an_address(self):
        raw = self.base()
        raw["inverter"]["registers"]["grid_export_kwh"]["address"] = 30000
        with self.assertRaises(config.ConfigError):
            config.validate(raw)

    def test_zero_scale_is_rejected(self):
        raw = self.base()
        raw["inverter"]["registers"]["grid_import_kwh"]["scale"] = 0
        with self.assertRaises(config.ConfigError):
            config.validate(raw)

    def test_a_negative_rate_is_rejected(self):
        raw = self.base()
        raw["tariff"]["rates"]["peak"]["import"] = -1
        with self.assertRaises(config.ConfigError):
            config.validate(raw)

    def test_no_peak_windows_is_allowed(self):
        raw = self.base()
        raw["tariff"]["peak_windows"] = []
        clean = config.validate(raw)
        self.assertEqual(clean["tariff"]["peak_windows"], [])

    def test_a_bad_time_format_is_rejected(self):
        raw = self.base()
        raw["tariff"]["peak_windows"] = [{"days": ["mon"], "from": "7am", "to": "11:00"}]
        with self.assertRaises(config.ConfigError):
            config.validate(raw)

    def test_an_unknown_day_name_is_rejected(self):
        raw = self.base()
        raw["tariff"]["peak_windows"] = [{"days": ["Monday"], "from": "07:00", "to": "11:00"}]
        with self.assertRaises(config.ConfigError):
            config.validate(raw)

    def test_the_shipped_example_config_is_valid(self):
        config.validate(config.example())

    def test_a_validated_config_survives_a_second_validation(self):
        # save() writes the file and load() validates it again on the next
        # start; if the two shapes disagree the app refuses its own config.
        once = config.validate(self.base())
        twice = config.validate(once)
        self.assertEqual(once, twice)

    def test_the_saved_file_shape_can_be_loaded_again(self):
        clean = config.validate(self.base())
        on_disk = config.to_wire(clean)
        self.assertEqual(on_disk["tariff"]["peak_windows"][0]["from"], "07:00")
        self.assertEqual(config.validate(on_disk), clean)

    def test_saving_then_loading_from_disk_works(self):
        """The real restart path: save() writes the file, load() reads it back.

        This is the one that catches save() and load() disagreeing about the
        shape of the file - the app refusing its own config after a restart.
        """
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            original_path, original_cache = config.CONFIG_PATH, config._cached
            config.CONFIG_PATH = os.path.join(folder, "config.json")
            try:
                saved = config.save(self.base())
                config._cached = None          # force a real read from disk
                loaded = config.load(force=True)
                self.assertEqual(loaded, saved)
                self.assertEqual(loaded["tariff"]["peak_windows"][0]["from"], 420)
                with open(config.CONFIG_PATH, encoding="utf-8") as fh:
                    import json as _json
                    self.assertEqual(
                        _json.load(fh)["tariff"]["peak_windows"][0]["from"], "07:00")
            finally:
                config.CONFIG_PATH, config._cached = original_path, original_cache


class DecodeTests(unittest.TestCase):
    def test_two_words_make_a_32_bit_value(self):
        from app.meter import _decode
        self.assertEqual(_decode([0x0001, 0x0000], False), 65536)

    def test_signed_values_go_negative(self):
        from app.meter import _decode
        self.assertEqual(_decode([0xFFFF, 0xFFFC], True), -4)

    def test_unsigned_values_stay_large(self):
        from app.meter import _decode
        self.assertEqual(_decode([0xFFFF, 0xFFFC], False), 4294967292)

    def test_four_words_make_a_64_bit_value(self):
        from app.meter import _decode
        self.assertEqual(_decode([0, 0, 0x0001, 0x0000], False), 65536)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class IntegratePowerTests(unittest.TestCase):
    """Energy from power readings, for inverters with no kWh counters."""

    def test_steady_import_for_an_hour(self):
        imported, exported = billing.integrate_power(2.0, 2.0, 1.0)
        self.assertAlmostEqual(imported, 2.0)
        self.assertAlmostEqual(exported, 0.0)

    def test_steady_export_for_an_hour(self):
        imported, exported = billing.integrate_power(-3.0, -3.0, 1.0)
        self.assertAlmostEqual(imported, 0.0)
        self.assertAlmostEqual(exported, 3.0)

    def test_it_averages_the_two_readings_rather_than_holding_the_last(self):
        # 0 kW rising to 4 kW over an hour is 2 kWh, not 4 kWh and not 0.
        imported, _exported = billing.integrate_power(0.0, 4.0, 1.0)
        self.assertAlmostEqual(imported, 2.0)

    def test_half_an_hour_is_half_the_energy(self):
        imported, _exported = billing.integrate_power(2.0, 2.0, 0.5)
        self.assertAlmostEqual(imported, 1.0)

    def test_crossing_from_import_to_export_splits_at_the_crossing(self):
        # +2 kW to -2 kW over an hour: half the hour importing, half exporting,
        # each averaging 1 kW, so 0.5 kWh each way - not 0 kWh both ways.
        imported, exported = billing.integrate_power(2.0, -2.0, 1.0)
        self.assertAlmostEqual(imported, 0.5)
        self.assertAlmostEqual(exported, 0.5)
        self.assertGreater(imported, 0, "a sign change must not cancel out to nothing")

    def test_an_uneven_crossing_favours_the_longer_side(self):
        # +3 kW to -1 kW: three quarters of the interval is spent importing.
        imported, exported = billing.integrate_power(3.0, -1.0, 1.0)
        self.assertAlmostEqual(imported, 3.0 / 2 * 0.75)
        self.assertAlmostEqual(exported, 1.0 / 2 * 0.25)

    def test_no_time_means_no_energy(self):
        self.assertEqual(billing.integrate_power(5.0, 5.0, 0.0), (0.0, 0.0))

    def test_negative_time_means_no_energy(self):
        self.assertEqual(billing.integrate_power(5.0, 5.0, -1.0), (0.0, 0.0))

    def test_idle_means_no_energy(self):
        self.assertEqual(billing.integrate_power(0.0, 0.0, 1.0), (0.0, 0.0))

    def test_energy_is_conserved_across_a_sign_change(self):
        imported, exported = billing.integrate_power(1.0, -1.0, 2.0)
        area = abs(1.0) / 2 * 1.0 + abs(-1.0) / 2 * 1.0
        self.assertAlmostEqual(imported + exported, area)


class ReadingModeConfigTests(ConfigValidationTests):
    """Config rules that only apply once a reading mode is in play."""

    def power_base(self):
        raw = self.base()
        raw["inverter"]["reading_mode"] = "power"
        raw["inverter"]["registers"]["grid_power_kw"] = {
            "address": 30005, "words": 2, "scale": 0.001, "signed": True}
        return raw

    def test_counters_is_the_default_mode(self):
        self.assertEqual(config.validate(self.base())["inverter"]["reading_mode"],
                         "counters")

    def test_an_unknown_mode_is_rejected(self):
        raw = self.base()
        raw["inverter"]["reading_mode"] = "guesswork"
        with self.assertRaises(config.ConfigError):
            config.validate(raw)

    def test_power_mode_needs_a_power_register(self):
        raw = self.base()
        raw["inverter"]["reading_mode"] = "power"
        with self.assertRaises(config.ConfigError):
            config.validate(raw)

    def test_counter_mode_needs_the_counter_registers(self):
        raw = self.power_base()
        raw["inverter"]["reading_mode"] = "counters"
        del raw["inverter"]["registers"]["grid_import_kwh"]
        with self.assertRaises(config.ConfigError):
            config.validate(raw)

    def test_power_mode_does_not_need_the_counter_registers(self):
        raw = self.power_base()
        del raw["inverter"]["registers"]["grid_import_kwh"]
        del raw["inverter"]["registers"]["grid_export_kwh"]
        clean = config.validate(raw)
        self.assertNotIn("grid_import_kwh", clean["inverter"]["registers"])

    def test_an_unsigned_power_register_is_rejected(self):
        # An unsigned register cannot tell importing from exporting, so the
        # whole mode would silently record everything as import.
        raw = self.power_base()
        raw["inverter"]["registers"]["grid_power_kw"]["signed"] = False
        with self.assertRaises(config.ConfigError) as caught:
            config.validate(raw)
        self.assertIn("signed", str(caught.exception))

    def test_the_direction_convention_defaults_to_import_positive(self):
        clean = config.validate(self.power_base())
        self.assertTrue(clean["inverter"]["registers"]["grid_power_kw"]["import_is_positive"])

    def test_the_direction_convention_is_kept(self):
        raw = self.power_base()
        raw["inverter"]["registers"]["grid_power_kw"]["import_is_positive"] = False
        clean = config.validate(raw)
        self.assertFalse(clean["inverter"]["registers"]["grid_power_kw"]["import_is_positive"])

    def test_switching_mode_keeps_the_other_mode_registers(self):
        # Addresses that were worked out once should survive a mode change.
        raw = self.power_base()
        clean = config.validate(raw)
        self.assertIn("grid_import_kwh", clean["inverter"]["registers"])
        self.assertIn("grid_power_kw", clean["inverter"]["registers"])

    def test_a_power_config_survives_a_second_validation(self):
        once = config.validate(self.power_base())
        self.assertEqual(config.validate(once), once)

    def test_the_example_config_carries_a_power_register(self):
        example = config.example()
        self.assertIn("grid_power_kw", example["inverter"]["registers"])
        config.validate(example)


class StrayVersusSystematicTests(unittest.TestCase):
    """A few bad intervals are left out; a wrong register blanks the day.

    The dashboard used to blank everything if a single interval looked
    impossible. On 2 October that meant 18 kWh of real, correctly measured
    export was hidden behind "the registers are almost certainly wrong",
    because a stale copy of the app had logged three minutes of the
    inverter's clock register before it was stopped.
    """

    def minutes(self, count, start_hour=10):
        return [dt(MON, start_hour) + timedelta(minutes=i) for i in range(count)]

    def test_the_real_case_three_bad_minutes_in_a_good_day(self):
        # 3 intervals reading the clock (36 kW), then 300 exporting at 4 kW.
        times = self.minutes(304)
        samples = []
        clock = 17909332.99
        for i in range(4):
            samples.append(sample(times[i], clock + 0.6 * i, 471859.20))
        exported = 471859.20
        for i in range(4, 304):
            exported += 4.0 / 60          # 4 kW for one minute
            samples.append(sample(times[i], clock + 1.8, exported))
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=600, max_kw=30)
        self.assertFalse(days[MON]["implausible"], "three bad minutes must not blank the day")
        self.assertTrue(days[MON]["estimated"], "but the day should say it was estimated")
        export = days[MON]["peak"]["export_kwh"] + days[MON]["offpeak"]["export_kwh"]
        self.assertAlmostEqual(export, 300 * 4.0 / 60, places=2)

    def test_the_bad_intervals_contribute_nothing(self):
        times = self.minutes(4)
        samples = [sample(times[0], 0.0, 0.0),
                   sample(times[1], 600.0, 0.0),     # 36,000 kW - not energy
                   sample(times[2], 600.05, 0.0),    # 3 kW - real
                   sample(times[3], 600.10, 0.0)]    # 3 kW - real
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=600, max_kw=30)
        imported = days[MON]["peak"]["import_kwh"] + days[MON]["offpeak"]["import_kwh"]
        self.assertAlmostEqual(imported, 0.10, places=4,
                               msg="the 600 kWh jump was counted as real energy")

    def test_a_register_that_is_wrong_all_day_still_blanks_it(self):
        # A clock read as energy: every interval implies tens of kW.
        times = self.minutes(60)
        samples = [sample(t, 17909332.99 + 0.6 * i, 471859.2) for i, t in enumerate(times)]
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=600, max_kw=30)
        self.assertTrue(days[MON]["implausible"])

    def test_exactly_half_bad_is_not_enough_to_blank(self):
        times = self.minutes(5)
        samples = [sample(times[0], 0.0, 0.0),
                   sample(times[1], 600.0, 0.0),      # bad
                   sample(times[2], 600.05, 0.0),     # good
                   sample(times[3], 1200.0, 0.0),     # bad
                   sample(times[4], 1200.05, 0.0)]    # good
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=600, max_kw=30)
        self.assertFalse(days[MON]["implausible"])

    def test_more_than_half_bad_blanks_it(self):
        times = self.minutes(4)
        samples = [sample(times[0], 0.0, 0.0),
                   sample(times[1], 600.0, 0.0),      # bad
                   sample(times[2], 1200.0, 0.0),     # bad
                   sample(times[3], 1200.05, 0.0)]    # good
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=600, max_kw=30)
        self.assertTrue(days[MON]["implausible"])

    def test_switching_from_power_mode_to_counters_is_a_stray_not_a_blank(self):
        """What the automatic switch will do tonight.

        In power mode the app's own totals start near zero. The inverter's
        real lifetime counter is around 1,000 kWh. The reading either side of
        the switch therefore looks like 1,000 kWh in a minute. That one
        interval must be dropped, not allowed to take the day out.
        """
        times = self.minutes(122)
        samples, total = [], 0.0
        for i in range(60):                         # power mode, own totals
            total += 2.0 / 60
            samples.append(sample(times[i], total, 0.0))
        counter = 998.88                            # switch: real counter
        for i in range(60, 122):
            counter += 2.0 / 60
            samples.append(sample(times[i], counter, 0.0))
        days = billing.allocate(samples, WINDOWS, max_gap_seconds=600, max_kw=30)
        self.assertFalse(days[MON]["implausible"])
        imported = days[MON]["peak"]["import_kwh"] + days[MON]["offpeak"]["import_kwh"]
        # 120 good one-minute intervals at 2 kW; the switch itself is dropped.
        self.assertAlmostEqual(imported, 120 * 2.0 / 60, places=2)
