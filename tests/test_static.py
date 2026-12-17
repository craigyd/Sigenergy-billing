"""Checks on the browser-side files.

Nothing else in this project parses the JavaScript, and a single bad character
in settings.js once took the whole Settings page out without any test noticing:
the page loads, the script throws at parse time, and every control on it does
nothing. These tests are cheap insurance against that happening again.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(HERE, "static")
SCRIPTS = ["dashboard.js", "settings.js", "earth.js"]
PAGES = ["index.html", "settings.html"]


def _node():
    return shutil.which("node")


def _closing(body, start, quote):
    """Index of the quote that closes the one at `start`, skipping escapes.

    Returns the end of the file if it is never closed, which the caller reports
    as the string running past the end of its line.
    """
    index = start + 1
    while index < len(body):
        if body[index] == "\\":
            index += 2
            continue
        if body[index] == quote:
            return index
        index += 1
    return len(body)


class ScriptParseTests(unittest.TestCase):
    @unittest.skipIf(_node() is None, "node is not installed")
    def test_every_script_parses(self):
        for name in SCRIPTS:
            path = os.path.join(STATIC, name)
            result = subprocess.run([_node(), "--check", path],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0,
                             "%s does not parse:\n%s" % (name, result.stderr))

    def test_no_raw_newline_inside_a_string(self):
        """Catches the exact defect, and works without node installed.

        Walks the file tracking which quote is open, so an apostrophe inside a
        double-quoted string is not mistaken for one. Backticks are skipped
        because a template literal is allowed to span lines; ' and " are not.
        """
        for name in SCRIPTS:
            with open(os.path.join(STATIC, name), encoding="utf-8") as fh:
                body = fh.read()
            line, index, length = 1, 0, len(body)
            while index < length:
                char = body[index]
                if char == "\n":
                    line += 1
                    index += 1
                elif body.startswith("//", index):
                    index = body.find("\n", index)
                    if index == -1:
                        break
                elif body.startswith("/*", index):
                    end = body.find("*/", index + 2)
                    end = length if end == -1 else end + 2
                    line += body.count("\n", index, end)
                    index = end
                elif char == "`":
                    end = _closing(body, index, "`")
                    line += body.count("\n", index, end)
                    index = end + 1
                elif char in "\"'":
                    end = _closing(body, index, char)
                    self.assertNotIn(
                        "\n", body[index:end],
                        "%s line %d: a %s string runs past the end of the line - "
                        "JavaScript will not parse this file"
                        % (name, line, char))
                    index = end + 1
                else:
                    index += 1


def _function_source(body, name):
    """The text of one top-level `function name(...) {...}` in a script."""
    start = body.index("function %s(" % name)
    return body[start:body.index("\n}\n", start) + 2]


def _run_script(body, functions, call, pre=()):
    """Run some of dashboard.js's own functions under node; returns the printed JSON."""
    months = body[body.index("const MONTHS"):body.index("];", body.index("const MONTHS")) + 2]
    script = "\n".join(['let currency = "$";', months] + list(pre)
                       + [_function_source(body, name) for name in functions]
                       + ["console.log(JSON.stringify(%s));" % call])
    result = subprocess.run([_node(), "-e", script], capture_output=True, encoding="utf-8")
    if result.returncode:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout)


def _dashboard():
    with open(os.path.join(STATIC, "dashboard.js"), encoding="utf-8") as fh:
        return fh.read()


@unittest.skipIf(_node() is None, "node is not installed")
class PeriodTotalTests(unittest.TestCase):
    """The total under the chart, which is read off against a real invoice."""

    def show(self, totals):
        return _run_script(
            _dashboard(), ["shortDate", "showPeriodTotal"],
            "(showPeriodTotal(%s), [shown['period-total'].textContent,"
            " shown['period-total-detail'].textContent])" % json.dumps(totals),
            pre=["const shown = {};",
                 "const $ = (id) => (shown[id] = shown[id] || {textContent: ''});"])

    @staticmethod
    def totals(net, first="2026-09-25", last="2026-09-30", days=6, implausible=0):
        return {"net": net, "import_kwh": 16.25, "export_kwh": 76.17, "days": days,
                "first_day": first, "last_day": last, "implausible_days": implausible}

    def test_a_credit_says_credit(self):
        line, detail = self.show(self.totals(-15.14, "2026-10-01", "2026-10-14"))
        self.assertEqual(line, "Total, 1 Oct to 14 Oct: $15.14 credit")
        self.assertEqual(detail, "16.3 kWh in, 76.2 kWh out")

    def test_owing_is_a_plain_amount(self):
        line, _ = self.show(self.totals(0.15))
        self.assertEqual(line, "Total, 25 Sep to 30 Sep: $0.15")

    def test_one_day_is_not_written_as_a_range(self):
        line, _ = self.show(self.totals(1.0, "2026-10-01", "2026-10-01", days=1))
        self.assertEqual(line, "Total, 1 Oct: $1.00")

    def test_nothing_is_shown_without_readings_or_with_impossible_ones(self):
        self.assertEqual(self.show(self.totals(0, None, None, days=0)), ["", ""])
        self.assertEqual(self.show(self.totals(5, implausible=1)), ["", ""])


@unittest.skipIf(_node() is None, "node is not installed")
class HistoryTextTests(unittest.TestCase):
    """The running total, the month names and the list of periods to pick from."""

    def call(self, functions, call):
        return _run_script(_dashboard(), functions, call)

    def since(self, all_time, this_year=2026):
        return self.call(["shortDate", "sinceText"],
                         "sinceText(%s, %d)" % (json.dumps(all_time), this_year))

    @staticmethod
    def all_time(net, first="2026-09-25", days=58, implausible=0):
        return {"net": net, "first_day": first, "days": days, "implausible_days": implausible}

    def test_the_running_total_in_credit(self):
        self.assertEqual(self.since(self.all_time(-58.93)), "Since 25 Sep: $58.93 credit")

    def test_the_running_total_owing(self):
        self.assertEqual(self.since(self.all_time(12.5)), "Since 25 Sep: $12.50")

    def test_a_start_in_an_earlier_year_says_which(self):
        self.assertEqual(self.since(self.all_time(-58.93), this_year=2027),
                         "Since 25 Sep 2026: $58.93 credit")

    def test_no_running_total_without_readings_or_with_impossible_ones(self):
        self.assertEqual(self.since(self.all_time(0, days=0)), "")
        self.assertEqual(self.since(self.all_time(-5, implausible=1)), "")
        self.assertEqual(self.since(None), "")

    def name(self, start, end):
        return self.call(["shortDate", "cycleName"],
                         "cycleName(%s, %s)" % (json.dumps(start), json.dumps(end)))

    def test_calendar_cycles_are_named_by_month(self):
        self.assertEqual(self.name("2026-11-01", "2026-11-30"), "Nov 2026")

    def test_other_cycles_are_named_by_their_dates(self):
        self.assertEqual(self.name("2026-09-25", "2026-10-24"), "25 Sep to 24 Oct")

    def options(self, cycles, start_day=1):
        history = {"cycles": cycles, "cycle_start_day": start_day}
        return self.call(["shortDate", "cycleName", "periodOptions"],
                         "periodOptions(%s)" % json.dumps(history))

    @staticmethod
    def cycle(month, days):
        last = {9: 30, 10: 31, 11: 30, 12: 31}[month]
        return {"start": "2026-%02d-01" % month, "end": "2026-%02d-%02d" % (month, last),
                "days": days}

    def test_every_month_newest_first_then_all_time(self):
        found = self.options([self.cycle(9, 6), self.cycle(10, 31), self.cycle(11, 21)])
        self.assertEqual(found, [
            {"value": "current", "text": "Nov 2026"},
            {"value": "2026-10-01", "text": "Oct 2026"},
            {"value": "2026-09-01", "text": "Sep 2026"},
            {"value": "all", "text": "All time"},
        ])

    def test_a_new_month_is_listed_before_its_first_reading(self):
        found = self.options([self.cycle(11, 30), self.cycle(12, 0)])
        self.assertEqual(found[0], {"value": "current", "text": "Dec 2026"})

    def test_an_older_month_with_no_readings_is_left_out(self):
        found = self.options([self.cycle(9, 6), self.cycle(10, 0), self.cycle(11, 21)])
        self.assertEqual([o["text"] for o in found], ["Nov 2026", "Sep 2026", "All time"])

    def test_calendar_months_are_offered_only_when_cycles_are_not_months(self):
        cycles = [{"start": "2026-10-25", "end": "2026-11-24", "days": 20}]
        self.assertIn("month", [o["value"] for o in self.options(cycles, start_day=25)])
        self.assertNotIn("month", [o["value"] for o in self.options([self.cycle(11, 21)])])

    def test_before_any_readings_there_is_still_something_to_pick(self):
        self.assertEqual(self.options([])[0], {"value": "current", "text": "This cycle"})


@unittest.skipIf(_node() is None, "node is not installed")
class TableTotalTests(unittest.TestCase):
    """The table's last row: what the period came to, export credit included."""

    def rows(self, rows, totals):
        dom = "\n".join([
            "function element() { return { children: [], textContent: '', className: '',",
            "  set innerHTML(v) { this.children = []; },",
            "  appendChild(c) { this.children.push(c); } }; }",
            "const document = { createElement: element };",
            "const parts = { tbody: element(), tfoot: element() };",
            "const $ = () => ({ querySelector: (name) => parts[name] });",
            "const text = (part) => part.children.map((r) => r.children.map((c) => c.textContent));",
            _function_source(_dashboard(), "money"),
        ])
        return _run_script(
            _dashboard(), ["tableCells", "tableRow", "buildTable"],
            "(buildTable(%s, %s), [text(parts.tbody), text(parts.tfoot)])"
            % (json.dumps(rows), json.dumps(totals)), pre=[dom])

    @staticmethod
    def figures(net, credit, days=1, **extra):
        return dict({"import_kwh": 10.0, "export_kwh": 100.0, "import_cost": 3.0,
                     "export_credit": credit, "fixed_charge": 1.78, "net": net,
                     "days": days}, **extra)

    def test_the_total_row_carries_the_credit_earned(self):
        body, foot = self.rows([self.figures(-5.0, 9.78, name="Mon 2026-10-05")],
                               self.figures(-58.93, 201.85, days=58))
        self.assertEqual(body, [["Mon 2026-10-05", "10.00", "100.00", "$3.00", "$9.78",
                                 "$1.78", "-$5.00"]])
        self.assertEqual(foot, [["Total", "10.00", "100.00", "$3.00", "$201.85",
                                 "$1.78", "-$58.93"]])

    def test_a_month_without_readings_has_no_row(self):
        body, _ = self.rows([self.figures(0, 0, days=0, name="Aug 2026", no_data=True),
                             self.figures(-5, 9, days=6, name="Sep 2026")],
                            self.figures(-5, 9, days=6))
        self.assertEqual([row[0] for row in body], ["Sep 2026"])

    def test_no_total_row_without_readings(self):
        _, foot = self.rows([], self.figures(0, 0, days=0))
        self.assertEqual(foot, [])


@unittest.skipIf(_node() is None, "node is not installed")
class LiveTextTests(unittest.TestCase):
    """The status beside the badge, which says whether the house is being read."""

    def text(self, status):
        with open(os.path.join(STATIC, "dashboard.js"), encoding="utf-8") as fh:
            body = fh.read()
        script = "\n".join([
            _function_source(body, "liveText"),
            "console.log(JSON.stringify(liveText(%s)));" % json.dumps(status),
        ])
        result = subprocess.run([_node(), "-e", script], capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        shown = json.loads(result.stdout)
        return shown["kind"], shown["text"]

    @staticmethod
    def ok(power_kw):
        return {"state": "ok", "age_seconds": 20, "power_kw": power_kw}

    def test_exporting(self):
        self.assertEqual(self.text(self.ok(-3.24)), ("ok", "Exporting 3.2 kW"))

    def test_importing(self):
        self.assertEqual(self.text(self.ok(0.46)), ("ok", "Importing 0.5 kW"))

    def test_a_battery_holding_the_grid_near_zero_is_idle(self):
        self.assertEqual(self.text(self.ok(0.03)), ("ok", "Grid idle"))
        self.assertEqual(self.text(self.ok(-0.04)), ("ok", "Grid idle"))

    def test_no_power_register_still_says_it_is_being_read(self):
        self.assertEqual(self.text(self.ok(None)), ("ok", "Online"))

    def test_offline_says_for_how_long(self):
        self.assertEqual(self.text({"state": "down", "age_seconds": 300, "power_kw": None}),
                         ("down", "Offline 5 min"))
        self.assertEqual(self.text({"state": "down", "age_seconds": 7200, "power_kw": None}),
                         ("down", "Offline 2 h"))

    def test_nothing_before_the_first_reading_or_when_the_server_is_gone(self):
        self.assertEqual(self.text({"state": "waiting"}), ("", ""))
        self.assertEqual(self.text(None), ("", ""))


@unittest.skipIf(_node() is None, "node is not installed")
class ChartNoDataTests(unittest.TestCase):
    """A day with no readings is drawn as nothing, not as a day that cost $0.

    With the cycle on the 1st, the first invoice's month had 24 such days, and
    the chart showed them as a flat line at zero.
    """

    def chart_data(self, mode):
        with open(os.path.join(STATIC, "dashboard.js"), encoding="utf-8") as fh:
            body = fh.read()
        day = {"weekday": "Fri", "import_cost": 1.0, "fixed_charge": 1.78, "export_credit": 4.0,
               "net": -1.22, "import_kwh": 2.0, "export_kwh": 20.0}
        days = [dict(day, day="2026-09-24", no_data=True), dict(day, day="2026-09-25", no_data=False)]
        script = "\n".join([
            'let currency = "$"; let chart = null; let lastDays = [];',
            "let drawn = null;",
            "class Chart { constructor(ctx, cfg) { drawn = cfg; } destroy() {} }",
            "const $ = () => ({ getContext: () => ({}) });",
            _function_source(body, "money"),
            _function_source(body, "buildChart"),
            "buildChart(%s, %s);" % (json.dumps(days), json.dumps(mode)),
            "console.log(JSON.stringify(drawn.data.datasets.map((d) => d.data)));",
        ])
        result = subprocess.run([_node(), "-e", script], capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_a_day_without_readings_is_left_empty_in_dollars(self):
        for series in self.chart_data("money"):
            self.assertIsNone(series[0])
            self.assertIsNotNone(series[1])

    def test_and_in_kwh(self):
        for series in self.chart_data("energy"):
            self.assertIsNone(series[0])
            self.assertIsNotNone(series[1])


@unittest.skipIf(_node() is None, "node is not installed")
class OutlookCardTests(unittest.TestCase):
    """What the Next 7 days card says and draws, for each state the server can be in."""

    def view(self, data):
        return _run_script(_dashboard(), ["amount", "gaugeScale", "gauge", "daylightText",
                                          "outlookView"],
                           "outlookView(%s)" % json.dumps(data))

    @staticmethod
    def day(iso, net, low, high, sky="Sunny", temp=16.4, rough=False, share=0.9, code=0):
        return {"day": iso, "weekday": "Sun", "sky": sky, "temp_c": temp, "net": net,
                "low": low, "high": high, "rough": rough, "sun_share": share, "code": code}

    def week(self, *days, net=-22.11):
        return {"state": "ok", "net": net, "typical_miss": 1.38, "days": list(days)}

    def test_a_week_of_credit_keeps_every_figure(self):
        view = self.view(self.week(self.day("2026-11-22", -3.85, -4.66, -3.33),
                                   self.day("2026-11-23", 0.4, -0.5, 1.0, sky="Cloudy",
                                            temp=15.6, share=0.3, code=61)))
        self.assertEqual((view["total"], view["kind"]), ("$22.11 credit", "credit"))
        first, second = view["tiles"]
        self.assertEqual((first["name"], first["sky"], first["temp"], first["amount"],
                          first["kind"]), ("Sun 22", "Sunny", "16°", "$3.85 credit", "credit"))
        self.assertEqual((second["sky"], second["amount"], second["kind"], second["code"]),
                         ("Cloudy", "$0.40", "payable", 61))
        self.assertEqual(first["range"], "Likely $3.33 credit to $4.66 credit")
        self.assertEqual(view["note"], "Usually within $1.38 a day.")

    def test_the_gauges_share_one_scale_with_cost_first_and_credit_last(self):
        # Week runs from +1.00 (the worst cost) to -4.66 (the best credit): 5.66 in all.
        view = self.view(self.week(self.day("2026-11-22", -3.85, -4.66, -3.33),
                                   self.day("2026-11-23", 0.4, -0.5, 1.0)))
        first, second = (tile["gauge"] for tile in view["tiles"])
        self.assertAlmostEqual(first["zero"], 100 * 1.0 / 5.66, places=1)
        self.assertEqual(second["hi"], 0.0)
        self.assertEqual(first["lo"], 100.0)
        self.assertGreater(first["dot"], first["zero"], "credit sits past zero")
        self.assertLess(second["dot"], second["zero"], "cost sits before zero")

    def test_daylight_and_the_longest_day_reach_the_tile(self):
        first = dict(self.day("2026-12-22", -3.0, -4.0, -2.0), daylight_s=54790.0,
                     marker="Longest day")
        second = self.day("2026-12-23", -3.0, -4.0, -2.0)        # stored before daylight
        tiles = self.view(self.week(first, second))["tiles"]
        self.assertEqual((tiles[0]["daylight"], tiles[0]["marker"]), ("15h 13m", "Longest day"))
        self.assertEqual((tiles[1]["daylight"], tiles[1]["marker"]), ("", ""))

    def test_daylight_is_hours_and_minutes_to_the_nearest_minute(self):
        texts = _run_script(_dashboard(), ["daylightText"],
                            "[54270.3, 36000, 34529, null].map(daylightText)")
        self.assertEqual(texts, ["15h 5m", "10h 0m", "9h 35m", ""])

    def test_a_range_that_crosses_zero_is_red_for_its_cost_part(self):
        # Could cost up to $1.00 or earn up to $0.50: two thirds of it is cost.
        view = self.view(self.week(self.day("2026-11-22", -3.85, -4.66, -3.33),
                                   self.day("2026-11-23", 0.4, -0.5, 1.0)))
        first, second = (tile["gauge"] for tile in view["tiles"])
        self.assertAlmostEqual(second["zeroIn"], 100 * 1.0 / 1.5, delta=0.2)
        self.assertEqual(first["zeroIn"], 0.0, "all credit: all green")

    def test_zero_is_on_the_scale_when_every_day_earns(self):
        view = self.view(self.week(self.day("2026-11-22", -3.0, -4.0, -2.0)))
        self.assertEqual(view["tiles"][0]["gauge"]["zero"], 0.0)

    def test_a_rough_day_is_marked_and_explained(self):
        view = self.view(self.week(self.day("2026-06-01", 2.5, 1.0, 4.0, rough=True), net=2.5))
        self.assertEqual(view["tiles"][0]["amount"], "~$2.50")
        self.assertTrue(view["tiles"][0]["rough"])
        self.assertIn("~ Weather unlike any day recorded yet.", view["note"])

    def test_each_state_without_an_outlook_says_why(self):
        cases = [
            ({"state": "no_location"}, "Set your location in Settings."),
            ({"state": "learning", "days": 5, "needed": 14}, "Needs 14 days with weather. 5 so far."),
            ({"state": "no_weather", "weather": {"last_error": "timed out"}}, "Weather unavailable."),
            ({"state": "no_weather", "weather": {"last_error": None}}, "Fetching weather."),
            (None, "Outlook unavailable."),
        ]
        for data, note in cases:
            view = self.view(data)
            self.assertEqual((view["total"], view["tiles"], view["note"]), ("", [], note), data)


@unittest.skipIf(_node() is None, "node is not installed")
class SkyIconTests(unittest.TestCase):
    """Each day's sky, drawn from its sunshine and its weather code."""

    def icon(self, share, code=0):
        return _run_script(_dashboard(), ["precipitation", "skyIcon"],
                           "skyIcon(%s, %s)" % (share, code))

    def test_a_clear_sunny_day_is_all_sun(self):
        svg = self.icon(0.95)
        self.assertEqual(svg.count('class="sun-ray"'), 8)
        self.assertNotIn('class="cloud"', svg)

    def test_the_sunnier_the_day_the_longer_the_rays(self):
        def ray_length(svg):
            # The first ray points straight right, so its length is x2 - x1. The
            # sun itself moves aside for a cloud, so where the ray ends proves nothing.
            ray = svg[svg.index('class="sun-ray"'):]
            def at(name):
                return float(ray.split(name + '="')[1].split('"')[0])
            return at("x2") - at("x1")
        self.assertGreater(ray_length(self.icon(0.95)), ray_length(self.icon(0.5)))

    def test_a_dull_day_has_a_dark_cloud_and_no_rays(self):
        svg = self.icon(0.3)
        self.assertNotIn('class="sun-ray"', svg)
        self.assertIn("#cloud-dark", svg)

    def test_a_sunny_day_with_a_shower_shows_both(self):
        # The code is the day's worst weather; it is drawn beside the sun, not instead.
        svg = self.icon(0.9, code=53)
        self.assertEqual(svg.count('class="sun-ray"'), 8)
        self.assertIn('class="drops"', svg)
        self.assertIn("#cloud-light", svg)

    def test_each_kind_of_weather_is_drawn(self):
        for code, mark in ((63, 'class="drops"'), (81, 'class="drops"'), (73, 'class="flakes"'),
                           (95, 'class="bolt"'), (45, 'class="fog"')):
            self.assertIn(mark, self.icon(0.5, code), code)

    def test_weather_codes(self):
        kinds = _run_script(_dashboard(), ["precipitation"],
                            "[0, 3, 45, 53, 63, 81, 73, 95].map(precipitation)")
        self.assertEqual(kinds, ["", "", "fog", "drizzle", "rain", "showers", "snow", "storm"])


@unittest.skipIf(_node() is None, "node is not installed")
class BillPanelTests(unittest.TestCase):
    """The line across the month and the costs-against-credit bars."""

    def run_js(self, functions, call):
        return _run_script(_dashboard(), functions, call)

    def model(self, days, projection=None, today="2026-11-03", fraction=0.5):
        return self.run_js(["dayIndex", "pathModel"], "pathModel(%s, %s, %s, %s, %s, %s)" % (
            json.dumps(days), json.dumps(projection), json.dumps("2026-11-01"),
            json.dumps("2026-11-30"), json.dumps(today), fraction))

    @staticmethod
    def days(*nets, first="2026-11-01", no_data=()):
        out = []
        for index, net in enumerate(nets):
            day = "2026-11-%02d" % (int(first[8:]) + index)
            out.append({"day": day, "net": net, "no_data": day in no_data})
        return out

    def test_the_running_total_ends_each_day_and_today_partway(self):
        model = self.model(self.days(-1.0, 2.0, -0.5), {"net": -6.0})
        self.assertEqual([(p["x"], p["v"]) for p in model["points"]],
                         [(0, 0), (1, -1.0), (2, 1.0), (2.5, 0.5)])
        self.assertEqual((model["now"]["x"], model["now"]["v"]), (2.5, 0.5))

    def test_it_heads_for_the_estimate_at_the_end_of_the_cycle(self):
        model = self.model(self.days(-1.0, 2.0, -0.5), {"net": -6.0})
        self.assertEqual((model["length"], model["ahead"]["x"], model["ahead"]["v"]),
                         (30, 30, -6.0))
        self.assertEqual((model["top"], model["bottom"]), (1.0, -6.0))

    def test_no_estimate_yet_means_no_line_ahead(self):
        self.assertIsNone(self.model(self.days(-1.0), None, today="2026-11-01")["ahead"])

    def test_it_starts_at_the_first_day_with_readings(self):
        days = self.days(0, 0, -2.0, -1.0, no_data=("2026-11-01", "2026-11-02"))
        model = self.model(days, today="2026-11-04")
        self.assertEqual(model["points"][0], {"x": 2, "v": 0})

    def test_no_readings_draws_nothing(self):
        self.assertIsNone(self.model(self.days(0, no_data=("2026-11-01",))))

    def test_zero_is_always_on_the_scale(self):
        model = self.model(self.days(-1.0, -2.0, -0.5), {"net": -9.0})
        self.assertEqual(model["top"], 0)

    def test_the_drawing_marks_today_and_the_estimate(self):
        html = self.run_js(["dayIndex", "pathModel", "shortDate", "amount", "monthPathHtml"],
                           "monthPathHtml(pathModel(%s, {net: -19.04}, '2026-11-01', '2026-11-30',"
                           " '2026-11-03', 0.5), '2026-11-01', '2026-11-30')"
                           % json.dumps(self.days(-1.0, -2.0, -0.5)))
        self.assertIn('class="mp-dot credit"', html)
        self.assertIn("$19.04 credit", html)
        self.assertIn(">1 Nov<", html)
        self.assertIn(">30 Nov<", html)

    def ledger(self, import_cost, fixed, credit):
        return self.run_js(["ledgerModel"], "ledgerModel(%s)" % json.dumps(
            {"import_cost": import_cost, "fixed_charge": fixed, "export_credit": credit}))

    def test_the_bars_share_one_scale_and_the_lead_is_the_net(self):
        # November so far: costs 12.51 + 37.43 = 49.94 against 60.89 of credit.
        model = self.ledger(12.51, 37.43, 60.89)
        self.assertEqual(model["costs"], 49.94)
        self.assertEqual((model["importPct"], model["dailyPct"], model["exportPct"]),
                         (20.55, 61.47, 100))
        self.assertEqual(model["surplus"], {"side": "credit", "from": 82.02, "to": 100})

    def test_when_costs_win_the_costs_bar_leads(self):
        model = self.ledger(30.0, 20.0, 40.0)
        self.assertEqual(model["surplus"], {"side": "costs", "from": 80, "to": 100})

    def test_even_has_no_lead(self):
        self.assertIsNone(self.ledger(10.0, 10.0, 20.0)["surplus"])

    def test_nothing_yet_does_not_divide_by_zero(self):
        model = self.ledger(0, 0, 0)
        self.assertEqual((model["importPct"], model["exportPct"], model["surplus"]), (0, 0, None))


@unittest.skipIf(_node() is None, "node is not installed")
class LiveGaugeTests(unittest.TestCase):
    """The slide-out dials: their scale, what each one shows, and the charge bar."""

    def run_js(self, functions, call):
        body = _dashboard()
        # The dial's sweep, taken from the page itself rather than repeated here.
        sweep = body[body.index("const SWEEP"):body.index(";", body.index("const SWEEP")) + 1]
        return _run_script(body, functions, call, pre=[sweep])

    def test_one_scale_from_the_inverter_rating(self):
        scales = self.run_js(["dialScale"], "[8.8, 5, 6, 20, null, 0].map(dialScale)")
        self.assertEqual([(s["max"], s["step"]) for s in scales],
                         [(10, 2), (5, 1), (6, 1), (20, 5), (10, 2), (10, 2)])

    def test_the_four_flows_from_the_signed_readings(self):
        # Exporting 2.5 kW while the battery supplies 1.2 kW and the panels make 3.
        got = self.run_js(["flows"], "flows({grid_kw: -2.5, battery_kw: -1.2, solar_kw: 3})")
        # The house gets what is left: 3 from the sun + 1.2 from the battery - 2.5 exported.
        self.assertAlmostEqual(got.pop("home"), 1.7)
        self.assertEqual(got, {"solar": 3, "toBattery": 0, "fromBattery": 1.2,
                               "toGrid": 2.5, "fromGrid": 0})
        drawing = self.run_js(["flows"], "flows({grid_kw: 0.4, battery_kw: 0.8, solar_kw: null})")
        self.assertEqual((drawing["fromGrid"], drawing["toGrid"], drawing["toBattery"],
                          drawing["solar"], drawing["home"]), (0.4, 0, 0.8, None, None))
        night = self.run_js(["flows"], "flows({grid_kw: 0.3, battery_kw: -0.5, solar_kw: 0})")
        self.assertAlmostEqual(night["home"], 0.8)

    def test_the_needle_sweeps_from_zero_to_full_scale_and_stays_on_the_dial(self):
        angles = self.run_js(["needleAngle"],
                             "[[0, 10], [5, 10], [10, 10], [14, 10], [-2, 10], [null, 10]]"
                             ".map(([v, m]) => needleAngle(v, m))")
        self.assertEqual(angles, [-120, 0, 120, 120, -120, -120])

    def test_the_charge_bar(self):
        views = self.run_js(["socView"], "[[15.1, 0.8], [55, -0.4], [30, 0.01], [null, 1]]"
                                         ".map(([p, b]) => socView(p, b))")
        self.assertEqual([(v["text"], v["level"], v["state"]) for v in views],
                         [("15%", "low", "Charging"), ("55%", "high", "Discharging"),
                          ("30%", "mid", "Idle"), ("--", "", "")])
        self.assertEqual(views[0]["width"], 15.1)


@unittest.skipIf(_node() is None, "node is not installed")
class ExpectedTodayTests(unittest.TestCase):
    """The Today tile's whole-day estimate."""

    def text(self, data, today="2026-12-12"):
        return _run_script(_dashboard(), ["amount", "expectedText"],
                           "expectedText(%s, %s)" % (json.dumps(data), json.dumps(today)))

    def test_todays_estimate(self):
        data = {"state": "ok", "today": {"day": "2026-12-12", "net": -3.85}}
        self.assertEqual(self.text(data), "Expected $3.85 credit")
        self.assertEqual(self.text(dict(data, today={"day": "2026-12-12", "net": 0.4})),
                         "Expected $0.40")

    def test_nothing_once_the_estimate_is_for_another_day(self):
        data = {"state": "ok", "today": {"day": "2026-12-11", "net": -3.85}}
        self.assertEqual(self.text(data), "")

    def test_nothing_without_an_outlook(self):
        self.assertEqual(self.text(None), "")
        self.assertEqual(self.text({"state": "learning"}), "")
        self.assertEqual(self.text({"state": "ok", "today": None}), "")


def _earth(functions, call):
    """Run some of earth.js's own functions under node; returns the printed JSON."""
    with open(os.path.join(STATIC, "earth.js"), encoding="utf-8") as fh:
        body = fh.read()
    # Its one-line constants come along, so functions that use them run as written.
    constants = re.findall(r"(?m)^const [A-Z_]+ = [^\n]*;$", body)
    script = "\n".join(constants + [_function_source(body, name) for name in functions]
                       + ["console.log(JSON.stringify(%s));" % call])
    result = subprocess.run([_node(), "-e", script], capture_output=True, encoding="utf-8")
    if result.returncode:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout)


@unittest.skipIf(_node() is None, "node is not installed")
class RecordsCardTests(unittest.TestCase):
    """What the Records card shows for each record the server sends."""


    def view(self, records, this_year=2026):
        body = _dashboard()
        pre = [body[body.index("const RECORD_LABELS"):body.index("};", body.index("const RECORD_LABELS")) + 2],
               body[body.index("const WEEKDAYS"):body.index(";", body.index("const WEEKDAYS")) + 1]]
        return _run_script(body, ["shortDate", "recordDate", "recordsView"],
                           "recordsView(%s, %d)" % (json.dumps(records), this_year), pre=pre)

    def test_each_record_reads_as_money_or_energy_with_its_day(self):
        tiles = self.view([
            {"key": "best_credit", "day": "2026-12-02", "value": -4.55},
            {"key": "highest_cost", "day": "2026-10-05", "value": 3.2},
            {"key": "most_solar", "day": "2026-11-30", "value": 56.0},
            {"key": "least_solar", "day": "2026-12-09", "value": 7.46},
            {"key": "most_exported", "day": "2026-12-02", "value": 41.2},
        ])
        self.assertEqual(tiles, [
            {"label": "Best credit", "value": "$4.55", "kind": "credit", "when": "Wed 2 Dec", "isNew": False},
            {"label": "Highest cost", "value": "$3.20", "kind": "payable", "when": "Mon 5 Oct", "isNew": False},
            {"label": "Most solar", "value": "56.0 kWh", "kind": "solar", "when": "Mon 30 Nov", "isNew": False},
            {"label": "Least solar", "value": "7.5 kWh", "kind": "solar", "when": "Wed 9 Dec", "isNew": False},
            {"label": "Most exported", "value": "41.2 kWh", "kind": "", "when": "Wed 2 Dec", "isNew": False},
        ])

    def test_a_new_record_is_marked(self):
        tiles = self.view([{"key": "most_solar", "day": "2026-12-16", "value": 61.0, "new": True},
                           {"key": "least_solar", "day": "2026-12-11", "value": 9.0, "new": False}])
        self.assertEqual([t["isNew"] for t in tiles], [True, False])
        body = _dashboard()
        self.assertIn("""${tile.isNew ? '<span class="record-mark">New</span>' : ""}""", body)

    def test_a_record_from_another_year_says_which(self):
        tiles = self.view([{"key": "most_solar", "day": "2026-12-31", "value": 50.0}], this_year=2027)
        self.assertEqual(tiles[0]["when"], "Thu 31 Dec 2026")

    def test_records_not_set_yet_are_left_out(self):
        self.assertEqual(self.view([None, {"key": "most_solar", "day": "2026-12-01", "value": 9.0}, None])
                         [0]["label"], "Most solar")
        self.assertEqual(self.view([None, None]), [])
        self.assertEqual(self.view(None), [])

    def test_the_card_sits_after_the_daily_breakdown_and_starts_hidden(self):
        with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as fh:
            page = fh.read()
        self.assertLess(page.index('id="chart-title"'), page.index('id="records-card"'))
        self.assertLess(page.index('id="records-card"'), page.index('id="daily-table"'))
        self.assertIn('<section class="card records" id="records-card" hidden>', page)


@unittest.skipIf(_node() is None, "node is not installed")
class PeakFlowArrowTests(unittest.TestCase):
    """The glowing arrow on Today while the grid flows at the peak rate."""

    def show(self, flow):
        body = _dashboard()
        pre = [body[body.index("const PEAK_FLOW"):body.index("};", body.index("const PEAK_FLOW")) + 2],
               "const arrow = {hidden: true, className: '', title: '', attrs: {},"
               " setAttribute(k, v) { this.attrs[k] = v; }};",
               "const $ = (id) => { if (id !== 'peak-flow') throw new Error(id); return arrow; };"]
        return _run_script(body, ["showPeakFlow"],
                           "(showPeakFlow(%s), arrow)" % json.dumps(flow), pre=pre)

    def test_selling_shows_the_export_arrow(self):
        arrow = self.show("export")
        self.assertEqual((arrow["hidden"], arrow["className"], arrow["title"], arrow["attrs"]),
                         (False, "peak-flow export", "Peak export", {"aria-label": "Peak export"}))

    def test_buying_shows_the_import_arrow(self):
        arrow = self.show("import")
        self.assertEqual((arrow["hidden"], arrow["className"], arrow["title"]),
                         (False, "peak-flow import", "Peak import"))

    def test_no_peak_flow_hides_it(self):
        self.assertTrue(self.show(None)["hidden"])
        self.assertTrue(self.show("sideways")["hidden"])

    def test_it_is_refreshed_with_the_live_figures(self):
        live = _function_source(_dashboard(), "refreshLive")
        self.assertIn("showPeakFlow(data.peak_flow);", live)
        # And cleared when the server does not answer, with the OFFLINE badge.
        failed = live[live.index("} catch (err) {"):]
        self.assertIn("showPeakFlow(null);", failed)

    def test_it_sits_in_the_today_tile_and_points_down_for_buying(self):
        with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as fh:
            page = fh.read()
        tile = page[page.index('<div class="today-tile">'):page.index('id="today-expected"')]
        self.assertIn('<span class="peak-flow" id="peak-flow" role="img" hidden>', tile)
        with open(os.path.join(STATIC, "styles.css"), encoding="utf-8") as fh:
            css = fh.read()
        self.assertIn(".peak-flow.import svg { transform: rotate(180deg); }", css)
        self.assertIn(".peak-flow[hidden] { display: none; }", css)


@unittest.skipIf(_node() is None, "node is not installed")
class EarthTests(unittest.TestCase):
    """The background globe: where the Sun is, and which way up the view is."""

    WELLINGTON = (-41.29, 174.78)

    def sun(self, when):
        return _earth(["rad", "sunPosition"], 'sunPosition(new Date("%s"))' % when)

    def is_lit(self, place, when):
        dot = _earth(["rad", "sunPosition", "toVector"],
                     '(() => { const s = sunPosition(new Date("%s")); const a = toVector(s.lat, s.lon);'
                     ' const b = toVector(%s, %s); return a[0]*b[0] + a[1]*b[1] + a[2]*b[2]; })()'
                     % (when, place[0], place[1]))
        return dot > 0

    def test_the_sun_is_over_the_tropic_of_capricorn_at_the_december_solstice(self):
        self.assertAlmostEqual(self.sun("2026-12-21T20:50:00Z")["lat"], -23.44, delta=0.05)
        self.assertAlmostEqual(self.sun("2027-06-21T14:10:00Z")["lat"], 23.44, delta=0.05)
        self.assertAlmostEqual(self.sun("2027-03-20T20:24:00Z")["lat"], 0, delta=0.05)

    def test_the_sun_crosses_greenwich_just_before_noon_utc_in_mid_december(self):
        """Sundials run about 5 minutes fast in mid-December, so at 12:00 UTC the
        Sun is already about 1.2 degrees west of Greenwich."""
        self.assertAlmostEqual(self.sun("2026-12-15T12:00:00Z")["lon"], -1.22, delta=0.25)

    def test_the_sun_moves_west_fifteen_degrees_an_hour(self):
        self.assertAlmostEqual(self.sun("2026-12-15T18:00:00Z")["lon"], -91.22, delta=0.3)
        self.assertAlmostEqual(self.sun("2026-12-15T00:00:00Z")["lon"], 178.8, delta=0.3)

    def test_home_is_lit_by_day_and_dark_at_night(self):
        self.assertTrue(self.is_lit(self.WELLINGTON, "2026-12-15T01:00:00Z"))    # 2 pm NZDT
        self.assertFalse(self.is_lit(self.WELLINGTON, "2026-12-15T12:00:00Z"))   # 1 am NZDT

    def test_dawn_reaches_home_at_sunrise(self):
        """Sunrise in Wellington on 15 December is about 5:43 am NZDT (16:43 UTC)."""
        self.assertFalse(self.is_lit(self.WELLINGTON, "2026-12-14T16:25:00Z"))
        self.assertTrue(self.is_lit(self.WELLINGTON, "2026-12-14T17:00:00Z"))

    def test_the_view_is_not_mirrored(self):
        """East to the right of north, looking down from above home: east x north
        must point out of the screen, or the whole map is drawn back to front."""
        b = _earth(["rad", "toVector", "viewBasis"], "viewBasis(%s, %s)" % self.WELLINGTON)
        e, n, o = b["east"], b["north"], b["out"]
        cross = [e[1] * n[2] - e[2] * n[1], e[2] * n[0] - e[0] * n[2], e[0] * n[1] - e[1] * n[0]]
        for got, want in zip(cross, o):
            self.assertAlmostEqual(got, want, places=9)
        for a, c in ((e, n), (e, o), (n, o)):
            self.assertAlmostEqual(sum(x * y for x, y in zip(a, c)), 0, places=9)

    def test_north_is_up_and_east_is_east(self):
        b = _earth(["rad", "toVector", "viewBasis"], "viewBasis(0, 0)")
        self.assertEqual([round(v, 9) for v in b["north"]], [0, 0, 1])
        self.assertEqual([round(v, 9) for v in b["east"]], [0, 1, 0])

    def test_home_comes_from_settings(self):
        got = _earth(["homeFrom"], "homeFrom({latitude: -41.29, longitude: 174.78}, -720)")
        self.assertEqual(got, {"lat": -41.29, "lon": 174.78})

    def test_without_a_location_the_time_zone_points_at_home(self):
        self.assertEqual(_earth(["homeFrom"], "homeFrom(null, -720)"), {"lat": 0, "lon": 180})
        self.assertEqual(_earth(["homeFrom"], "homeFrom({latitude: null, longitude: null}, 300)"),
                         {"lat": 0, "lon": -75})
        self.assertEqual(_earth(["homeFrom"], "homeFrom(null, -765)"), {"lat": 0, "lon": -168.75})

    def test_the_globe_just_overfills_the_short_side_and_is_centred(self):
        for width, height in ((780, 1688), (1920, 1080)):
            got = _earth(["globePlacement"], "globePlacement(%d, %d)" % (width, height))
            short = min(width, height)
            self.assertGreater(got["radius"] * 2, short)
            self.assertLess(got["radius"] * 2, short * 1.25)
            self.assertEqual((got["x"], got["y"]), (width / 2, height / 2))

    def test_zooming_scales_the_globe_about_the_centre(self):
        plain = _earth(["globePlacement"], "globePlacement(1000, 800)")
        closer = _earth(["globePlacement"], "globePlacement(1000, 800, 2)")
        self.assertEqual(closer["radius"], plain["radius"] * 2)
        self.assertEqual((closer["x"], closer["y"]), (plain["x"], plain["y"]))

    def test_zoom_stops_at_the_whole_globe_and_before_the_pictures_blur(self):
        self.assertAlmostEqual(_earth(["zoomBy"], "zoomBy(1, 1.5)"), 1.5)
        self.assertEqual(_earth(["zoomBy"], "zoomBy(3, 10)"), 4)
        self.assertEqual(_earth(["zoomBy"], "zoomBy(1, 0.01)"), 0.4)
        # At the far end the whole globe fits on the screen with space around it.
        smallest = _earth(["globePlacement"], "globePlacement(1000, 800, 0.4)")
        self.assertLess(smallest["radius"] * 2, 800)

    def test_scrolling_up_or_spreading_a_pinch_zooms_in(self):
        self.assertGreater(_earth(["wheelFactor"], "wheelFactor(-100, 0)"), 1)
        self.assertLess(_earth(["wheelFactor"], "wheelFactor(100, 0)"), 1)
        # Up then down by the same amount lands where it started.
        self.assertAlmostEqual(_earth(["wheelFactor"], "wheelFactor(-100, 0) * wheelFactor(100, 0)"), 1)
        # A wheel counted in lines zooms like the same distance in pixels.
        self.assertAlmostEqual(_earth(["wheelFactor"], "wheelFactor(3, 1)"),
                               _earth(["wheelFactor"], "wheelFactor(48, 0)"))

    def fingers(self, a0, b0, a1, b1):
        pts = lambda p: "{x: %s, y: %s}" % p
        return _earth(["twoFingers"], "twoFingers(%s, %s, %s, %s)"
                      % (pts(a0), pts(b0), pts(a1), pts(b1)))

    def test_two_fingers_spreading_zoom_in_and_moving_together_turn_it(self):
        spread = self.fingers((100, 100), (200, 100), (50, 100), (250, 100))
        self.assertAlmostEqual(spread["factor"], 2)
        self.assertEqual((spread["dx"], spread["dy"]), (0, 0))
        moved = self.fingers((100, 100), (200, 100), (130, 80), (230, 80))
        self.assertAlmostEqual(moved["factor"], 1)
        self.assertEqual((moved["dx"], moved["dy"]), (30, -20))
        # Fingers landing on the same spot do not divide by nothing.
        self.assertEqual(self.fingers((5, 5), (5, 5), (5, 5), (5, 5))["factor"], 1)

    def test_leaving_globe_only_puts_the_zoom_back(self):
        with open(os.path.join(STATIC, "earth.js"), encoding="utf-8") as fh:
            body = fh.read()
        self.assertIn('document.addEventListener("earth-home", () => { stop(); view = home; zoom = 1; draw(); });',
                      body)
        # Without passive: false the browser ignores preventDefault, and a
        # trackpad pinch zooms the whole page instead of the globe.
        self.assertIn("}, { passive: false });", body)

    def test_secret_hides_the_page_and_shows_it_again(self):
        script = (
            "(() => { const classes = new Set(); const attrs = {};"
            " const sent = [];"
            " global.document = {body: {classList: {toggle: (c, on) => on ? classes.add(c) : classes.delete(c),"
            " contains: (c) => classes.has(c)}},"
            " getElementById: () => ({setAttribute: (k, v) => (attrs[k] = v)}),"
            " dispatchEvent: (e) => sent.push(e.type)};"
            " setSecret(true); const on = [classes.has('secret'), attrs['aria-pressed'], sent.length];"
            " setSecret(false); return [on, [classes.has('secret'), attrs['aria-pressed'], sent]]; })()")
        # Leaving sends the globe back over home; going in leaves it where it is.
        self.assertEqual(_earth(["setSecret"], script),
                         [[True, "true", 0], [False, "false", ["earth-home"]]])

    def drag(self, view, dx, dy, radius=100):
        return _earth(["dragView"], "dragView(%s, %s, %s, %s)" % (json.dumps(view), dx, dy, radius))

    def test_dragging_turns_the_globe_with_the_pointer(self):
        start = {"lat": -41.29, "lon": 174.78}
        # Right brings the west into view; down brings the north.
        self.assertLess(self.drag(start, 50, 0)["lon"], 174.78)
        self.assertGreater(self.drag(start, 0, 50)["lat"], -41.29)
        # The point under the pointer follows it: a drag of one radius is one radian.
        got = self.drag({"lat": 0, "lon": 0}, -100, 0)
        self.assertAlmostEqual(got["lon"], 57.2958, places=3)
        self.assertEqual(got["lat"], 0)
        # Twice the radius on a bigger globe turns it the same amount.
        self.assertAlmostEqual(self.drag({"lat": 0, "lon": 0}, -200, 0, 200)["lon"], 57.2958, places=3)

    def test_dragging_wraps_round_and_stops_short_of_the_poles(self):
        self.assertAlmostEqual(self.drag({"lat": 0, "lon": 170}, -100, 0)["lon"], -132.7042, places=3)
        self.assertAlmostEqual(self.drag({"lat": 0, "lon": -170}, 100, 0)["lon"], 132.7042, places=3)
        self.assertEqual(self.drag({"lat": 60, "lon": 0}, 0, 500)["lat"], 85)
        self.assertEqual(self.drag({"lat": -60, "lon": 0}, 0, -500)["lat"], -85)

    def test_the_globe_can_be_turned_only_while_the_page_is_hidden(self):
        with open(os.path.join(STATIC, "styles.css"), encoding="utf-8") as fh:
            css = fh.read()
        self.assertIn("canvas.earth {\n  position: fixed; inset: 0; width: 100%; height: 100%;\n"
                      "  z-index: -1; pointer-events: none;", css.replace("\r\n", "\n"))
        # Raised above the page body, or the body takes every click (under the telescope at 40).
        self.assertIn("body.secret canvas.earth { z-index: 30; pointer-events: auto;", css)

    def test_secret_hides_everything_but_the_globe_and_its_button(self):
        with open(os.path.join(STATIC, "styles.css"), encoding="utf-8") as fh:
            css = fh.read()
        self.assertIn("body.secret > :not(canvas.earth):not(.secret-toggle) { opacity: 0; visibility: hidden; }", css)
        self.assertIn("body.secret { overflow: hidden; }", css)
        with open(os.path.join(STATIC, "earth.js"), encoding="utf-8") as fh:
            body = fh.read()
        self.assertIn('button.className = "secret-toggle";', body)
        self.assertIn('event.key === "Escape"', body)


class PageWiringTests(unittest.TestCase):
    """Every element the scripts reach for has to exist on the page.

    A renamed or forgotten id fails silently in the browser - the script throws
    on a null and stops, taking the rest of the page with it.
    """

    def ids_used_by(self, script):
        with open(os.path.join(STATIC, script), encoding="utf-8") as fh:
            body = fh.read()
        return set(re.findall(r'\$\("([a-z0-9-]+)"\)', body))

    def ids_defined_in(self, *pages):
        found = set()
        for page in pages:
            with open(os.path.join(STATIC, page), encoding="utf-8") as fh:
                found |= set(re.findall(r'id="([a-z0-9-]+)"', fh.read()))
        return found

    def test_dashboard_script_only_uses_ids_the_page_has(self):
        missing = self.ids_used_by("dashboard.js") - self.ids_defined_in("index.html")
        self.assertEqual(missing, set(), "index.html is missing: %s" % sorted(missing))

    def test_settings_script_only_uses_ids_the_page_has(self):
        used = self.ids_used_by("settings.js")
        # The register sub-forms are built by the script itself from REGISTERS.
        used = {name for name in used if not name.startswith("grid_")}
        missing = used - self.ids_defined_in("settings.html")
        self.assertEqual(missing, set(), "settings.html is missing: %s" % sorted(missing))

    def test_pages_load_their_scripts(self):
        for page, script in zip(PAGES, ["dashboard.js", "settings.js"]):
            with open(os.path.join(STATIC, page), encoding="utf-8") as fh:
                self.assertIn(script, fh.read(), "%s does not load %s" % (page, script))

    def test_both_pages_draw_the_earth_from_pictures_that_exist(self):
        for page in PAGES:
            with open(os.path.join(STATIC, page), encoding="utf-8") as fh:
                self.assertIn('<script src="/static/earth.js"></script>', fh.read(), page)
        with open(os.path.join(STATIC, "earth.js"), encoding="utf-8") as fh:
            pictures = re.findall(r'"/static/(earth/[a-z]+\.jpg)"', fh.read())
        self.assertEqual(sorted(pictures), ["earth/day.jpg", "earth/night.jpg"])
        for picture in pictures:
            path = os.path.join(STATIC, *picture.split("/"))
            self.assertTrue(os.path.isfile(path), picture)
            self.assertLess(os.path.getsize(path), 600 * 1024, "%s is too big to load quickly" % picture)

    def test_chart_library_is_vendored_not_fetched_from_the_internet(self):
        with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as fh:
            body = fh.read()
        self.assertIn("/static/vendor/chart.umd.min.js", body)
        self.assertNotIn("https://cdn", body)

    def test_nothing_calls_an_absolute_localhost_url(self):
        """Absolute localhost URLs are why the old page only worked on one machine."""
        for name in SCRIPTS:
            with open(os.path.join(STATIC, name), encoding="utf-8") as fh:
                body = fh.read()
            self.assertNotIn("localhost:", body, "%s hardcodes a host" % name)
            self.assertNotIn("http://127.", body, "%s hardcodes a host" % name)


class LauncherTests(unittest.TestCase):
    """The .bat must keep Windows line endings.

    cmd mis-parses a batch file saved with Unix line endings - multi-line
    blocks in particular - and the launcher silently stopped working once
    because it had been written from a tool that saves LF.
    """

    def batch_files(self):
        found = []
        for folder in (HERE, os.path.join(HERE, "legacy")):
            if not os.path.isdir(folder):
                continue
            found += [os.path.join(folder, name) for name in os.listdir(folder)
                      if name.lower().endswith(".bat")]
        return found

    def test_there_is_a_launcher(self):
        self.assertTrue(any(os.path.basename(p) == "Start_Dashboard.bat"
                            for p in self.batch_files()))

    def test_every_batch_file_uses_windows_line_endings(self):
        for path in self.batch_files():
            with open(path, "rb") as fh:
                body = fh.read()
            bare_lf = body.replace(b"\r\n", b"").count(b"\n")
            self.assertEqual(bare_lf, 0,
                             "%s has %d Unix line endings; cmd needs CRLF"
                             % (os.path.basename(path), bare_lf))

    def test_the_launcher_starts_the_server_from_the_local_environment(self):
        with open(os.path.join(HERE, "Start_Dashboard.bat"), "rb") as fh:
            body = fh.read().decode("ascii")
        self.assertIn(".venv\\Scripts\\python.exe", body)
        self.assertIn("server.py", body)
        # `timeout` fails outright when stdin is redirected, which it is
        # whenever the launcher is run from a shell rather than double-clicked.
        self.assertNotIn("timeout /t", body)


class MacLauncherTests(unittest.TestCase):
    """Start_Dashboard.command, the Mac twin of Start_Dashboard.bat.

    Finder runs it only if git checks it out executable and with Unix line
    endings: a CR after #!/bin/bash and it fails with "bad interpreter".
    """

    PATH = os.path.join(HERE, "Start_Dashboard.command")

    def body(self):
        with open(self.PATH, "rb") as fh:
            return fh.read()

    def test_it_uses_unix_line_endings(self):
        body = self.body()
        self.assertTrue(body.startswith(b"#!/bin/bash\n"))
        self.assertNotIn(b"\r", body)

    def test_git_checks_it_out_executable(self):
        git = shutil.which("git")
        if not git or not os.path.isdir(os.path.join(HERE, ".git")):
            self.skipTest("not a git checkout")
        listed = subprocess.run([git, "ls-files", "-s", "Start_Dashboard.command"],
                                cwd=HERE, capture_output=True, encoding="utf-8").stdout
        if not listed:
            self.skipTest("not committed yet")
        self.assertTrue(listed.startswith("100755"), listed)

    def test_git_keeps_its_line_endings(self):
        with open(os.path.join(HERE, ".gitattributes"), encoding="utf-8") as fh:
            self.assertRegex(fh.read(), r"(?m)^\*\.command\s+text eol=lf$")

    @unittest.skipIf(os.name == "nt" or not shutil.which("bash"),
                     "needs a Unix bash and venv layout (runs in the Docker build)")
    def test_first_run_builds_the_environment_then_starts_on_5050(self):
        import tempfile
        import time
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        shutil.copy(self.PATH, folder)
        # Nothing to download, so this runs offline.
        open(os.path.join(folder, "requirements.txt"), "w").close()
        with open(os.path.join(folder, "server.py"), "w") as fh:
            fh.write("import os, sys\n"
                     "open('ran', 'a').write(os.environ['PORT'] + ' ' + sys.prefix + '\\n')\n")
        # A stand-in for macOS's `open`, which would start the browser.
        bin_dir = os.path.join(folder, "fake-bin")
        os.mkdir(bin_dir)
        opener = os.path.join(bin_dir, "open")
        with open(opener, "w") as fh:
            fh.write('#!/bin/sh\necho "$1" >> "%s"\n' % os.path.join(folder, "opened"))
        os.chmod(opener, 0o755)
        env = dict(os.environ, PATH=bin_dir + os.pathsep + os.environ.get("PATH", ""))

        def run():
            return subprocess.run(["bash", os.path.join(folder, "Start_Dashboard.command")],
                                  cwd="/", env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, encoding="utf-8", timeout=180)

        first = run()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertIn("First run", first.stdout)
        self.assertTrue(os.path.isfile(os.path.join(folder, ".venv", "installed")))
        with open(os.path.join(folder, "ran")) as fh:
            port, prefix = fh.read().split()
        self.assertEqual(port, "5050")
        self.assertEqual(os.path.realpath(prefix),
                         os.path.realpath(os.path.join(folder, ".venv")),
                         "the server must run from the local environment")

        second = run()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertNotIn("First run", second.stdout, "the environment is built once")

        opened = os.path.join(folder, "opened")
        deadline = time.time() + 10
        while time.time() < deadline and not os.path.exists(opened):
            time.sleep(0.2)
        with open(opened) as fh:
            self.assertEqual(fh.readline().strip(), "http://localhost:5050/")


class ExampleConfigTests(unittest.TestCase):
    def test_the_example_lists_every_field_settings_writes(self):
        """Keeps config.example.json honest as the form grows."""
        with open(os.path.join(HERE, "config.example.json"), encoding="utf-8") as fh:
            example = json.load(fh)
        self.assertIn("max_kw", example["sampling"])
        self.assertIn("interval_seconds", example["sampling"])
        self.assertIn("peak_windows", example["tariff"])
        self.assertIn("cycle_start_day", example["billing"])


if __name__ == "__main__":
    unittest.main(verbosity=2)


class RegisterFinderTests(unittest.TestCase):
    """The scanner must cope with an inverter that only reads 32-bit pairs.

    Some devices hold 32-bit values and refuse to read half of one, answering
    "illegal data address" to every single-register read. A scanner that drops
    straight from a failed block read to single reads reports such a device as
    having nothing readable at all.
    """

    class WidthOnlyReader:
        """Refuses any read narrower than `width`, like the real gateway.

        The SigenStor holds 64-bit values and answers "illegal data address" to
        any read that does not cover a whole one - including every single-
        register read on the entire device.
        """

        def __init__(self, implemented, width):
            self.implemented = implemented
            self.width = width
            self.narrow_reads = 0

        def __call__(self, address=None, count=None, device_id=None):
            if count < self.width:
                self.narrow_reads += 1
                return _Error()
            if count % self.width or address % self.width:
                return _Error()
            if any(a not in self.implemented for a in range(address, address + count)):
                return _Error()
            return _Ok([self.implemented[a] for a in range(address, address + count)])

    def test_pairs_are_found_when_single_reads_are_refused(self):
        from app import explorer
        implemented = {30000: 1, 30001: 2, 30004: 3, 30005: 4}
        reader = self.WidthOnlyReader(implemented, 2)
        found = explorer._read_chunk(None, reader, 247, 30000, 8)
        self.assertEqual(found, implemented,
                         "a pair-only device must not come back empty")

    def test_64_bit_values_are_found_when_narrower_reads_are_refused(self):
        # This is the real SigenStor: nothing under four registers reads at all.
        from app import explorer
        implemented = {a: a - 30200 for a in range(30200, 30204)}
        implemented.update({a: a - 30200 for a in range(30208, 30212)})
        reader = self.WidthOnlyReader(implemented, 4)
        found = explorer._read_chunk(None, reader, 247, 30200, 16)
        self.assertEqual(found, implemented,
                         "a 64-bit-only device must not come back empty")

    def test_a_fully_readable_block_takes_one_request(self):
        from app import explorer
        implemented = {a: a for a in range(30000, 30008)}
        reader = self.WidthOnlyReader(implemented, 2)
        explorer._read_chunk(None, reader, 247, 30000, 8)
        self.assertEqual(reader.narrow_reads, 0, "no need to fall back at all")

    def test_unimplemented_addresses_are_simply_absent(self):
        from app import explorer
        reader = self.WidthOnlyReader({30002: 7, 30003: 8}, 2)
        found = explorer._read_chunk(None, reader, 247, 30000, 4)
        self.assertEqual(found, {30002: 7, 30003: 8})


class _Ok:
    def __init__(self, registers):
        self.registers = registers

    def isError(self):
        return False


class _Error:
    exception_code = 2

    def isError(self):
        return True
