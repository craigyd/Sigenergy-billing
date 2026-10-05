"""The estimated monthly bill: the average complete day, across the whole cycle.

Every expected figure here is worked out by hand in the test, not taken from
the code under test, so a wrong formula cannot move the target with it.
"""
import os
import sys
import unittest
from datetime import date

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from app import api  # noqa: E402

START, END = date(2026, 9, 25), date(2026, 10, 24)     # a 30-day cycle
TODAY = date(2026, 10, 5)


def row(day, net, no_data=False):
    return {"day": day, "no_data": no_data, "exact": {"net": net}}


class ProjectionTests(unittest.TestCase):
    def test_the_cycle_is_thirty_days(self):
        result = api._projection([row("2026-09-25", -1.0)], START, END, today=TODAY)
        self.assertEqual(result["days_in_cycle"], 30)

    def test_average_day_times_the_days_in_the_cycle(self):
        # Two days: $1.00 credit and $3.00 credit -> $2.00 credit a day,
        # times 30 days = $60.00 credit.
        rows = [row("2026-09-25", -1.0), row("2026-09-26", -3.0)]
        result = api._projection(rows, START, END, today=TODAY)
        self.assertAlmostEqual(result["daily_average"], -2.00)
        self.assertAlmostEqual(result["net"], -60.00)
        self.assertEqual(result["days_used"], 2)

    def test_owing_days_project_to_an_amount_owing(self):
        rows = [row("2026-09-25", 2.5), row("2026-09-26", 1.5)]   # $2.00 a day owing
        result = api._projection(rows, START, END, today=TODAY)
        self.assertAlmostEqual(result["net"], 60.00)

    def test_today_is_left_out_while_finished_days_exist(self):
        # Today at breakfast: the whole $1.78 charge, almost no sun yet. Counted,
        # it would swing the estimate; it must not be.
        rows = [row("2026-10-04", -2.0), row("2026-10-05", 1.78)]
        result = api._projection(rows, START, END, today=TODAY)
        self.assertEqual(result["days_used"], 1)
        self.assertAlmostEqual(result["net"], -60.00)

    def test_days_with_no_readings_are_not_counted_as_free_days(self):
        rows = [row("2026-09-25", 0.0, no_data=True), row("2026-09-26", -2.0)]
        result = api._projection(rows, START, END, today=TODAY)
        self.assertEqual(result["days_used"], 1)
        self.assertAlmostEqual(result["net"], -60.00)

    def test_the_first_day_of_a_cycle_has_no_estimate_yet(self):
        rows = [row("2026-09-25", 1.78)]
        self.assertIsNone(api._projection(rows, START, END, today=date(2026, 9, 25)))

    def test_a_short_february_cycle_projects_over_fewer_days(self):
        # 25 Jan to 24 Feb 2027 is 31 days; $1.00 credit a day -> $31.00.
        start, end = date(2027, 1, 25), date(2027, 2, 24)
        result = api._projection([row("2027-01-25", -1.0)], start, end, today=date(2027, 2, 1))
        self.assertEqual(result["days_in_cycle"], 31)
        self.assertAlmostEqual(result["net"], -31.00)


class ProjectionOnThePageTests(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(HERE, "static", name), encoding="utf-8") as fh:
            return fh.read()

    def test_the_so_far_figure_no_longer_calls_itself_an_estimate(self):
        """With a real estimate beside it, "Estimated credit for 25 Sep to 24 Oct"
        on the so-far figure read like a second, different estimate."""
        script = self.read("dashboard.js")
        self.assertIn('"Credit so far"', script)
        self.assertNotIn('"Estimated credit"', script)

    def test_the_estimate_is_plain_text_not_big_and_coloured(self):
        """The large red line was too much - same as the text around it, with
        the word "credit" saying which way it goes."""
        script = self.read("dashboard.js")
        body = script.split("function showProjection")[1].split("\n}\n")[0]
        self.assertNotIn("className", body, "no red/green classes on the estimate")
        self.assertIn('" credit"', body)
        with open(os.path.join(HERE, "static", "styles.css"), encoding="utf-8") as fh:
            css = fh.read()
        rule = css.split(".projection {")[1].split("}")[0]
        self.assertIn("var(--muted)", rule)
        self.assertNotIn("font-weight", rule)
        self.assertNotIn(".projection.payable", css)

    def test_the_estimate_is_withheld_when_the_readings_look_wrong(self):
        script = self.read("dashboard.js")
        self.assertIn("showProjection(trustworthy ? data.projection : undefined, trustworthy)", script)

    def test_the_live_endpoint_sends_it(self):
        with open(os.path.join(HERE, "app", "api.py"), encoding="utf-8") as fh:
            self.assertIn('"projection": _projection(rows, start, end)', fh.read())


if __name__ == "__main__":
    unittest.main(verbosity=2)
