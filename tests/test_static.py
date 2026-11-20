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
SCRIPTS = ["dashboard.js", "settings.js"]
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
    result = subprocess.run([_node(), "-e", script], capture_output=True, text=True)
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
        result = subprocess.run([_node(), "-e", script], capture_output=True, text=True)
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
        result = subprocess.run([_node(), "-e", script], capture_output=True, text=True)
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
