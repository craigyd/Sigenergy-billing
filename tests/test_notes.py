"""What the app worked out about the registers is shown on Settings, not the dashboard.

It began as a long green banner across the top of the dashboard. It was
moved to Settings, where it explains the register boxes, and the dashboard
banner kept for real problems only.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from app import api, store  # noqa: E402

FOUND_AT = datetime(2026, 10, 3, 6, 32)
REAL_TEXT = ("Found your grid registers while you were away: 30216 counts what you draw "
             "from the grid, 30220 counts what you send to it. Switched to reading them "
             "directly, which is more accurate than adding up power. Worked out from "
             "0.69 kWh drawn and 21.75 kWh sent.")


def read(*parts):
    with open(os.path.join(HERE, *parts), encoding="utf-8") as fh:
        return fh.read()


class FoundCountersTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self._old = (store.DATA_DIR, store.DB_PATH)
        store.DATA_DIR = self.folder
        store.DB_PATH = os.path.join(self.folder, "samples.db")
        self._drop()
        store.init()

    def tearDown(self):
        self._drop()
        store.DATA_DIR, store.DB_PATH = self._old
        shutil.rmtree(self.folder, ignore_errors=True)

    def _drop(self):
        conn = getattr(store._thread, "conn", None)
        if conn is not None:
            conn.close()
            store._thread.conn = None

    def test_nothing_found_means_nothing_shown(self):
        self.assertIsNone(api._found_counters())

    def test_the_registers_are_read_back_out_of_the_note(self):
        store.set_note("counters_found", REAL_TEXT, FOUND_AT)
        found = api._found_counters()
        self.assertEqual(found["import_address"], 30216)
        self.assertEqual(found["export_address"], 30220)
        self.assertEqual(found["at"], "2026-10-03T06:32")

    def test_unrecognised_wording_shows_the_date_not_a_wrong_number(self):
        store.set_note("counters_found", "Registers found.", FOUND_AT)
        found = api._found_counters()
        self.assertIsNone(found["import_address"])
        self.assertEqual(found["at"], "2026-10-03T06:32")

    def test_it_does_not_expire_on_settings(self):
        """On the dashboard it went after three days; on Settings it explains the
        register boxes, so it stays."""
        store.set_note("counters_found", REAL_TEXT, datetime(2020, 1, 1))
        self.assertIsNotNone(api._found_counters())


class WhereItShowsTests(unittest.TestCase):
    def test_the_dashboard_no_longer_shows_it(self):
        self.assertNotIn("data.note", read("static", "dashboard.js"))
        live = read("app", "api.py").split('@api.get("/live")')[1]
        self.assertNotIn('"note"', live)

    def test_settings_shows_it(self):
        self.assertIn('id="found-counters"', read("static", "settings.html"))
        self.assertIn("body.found_counters", read("static", "settings.js"))
        config_route = read("app", "api.py").split('@api.get("/config")')[1].split("@api.")[0]
        self.assertIn('"found_counters": _found_counters()', config_route)


@unittest.skipIf(shutil.which("node") is None, "node is not installed")
class SettingsWordingTests(unittest.TestCase):
    """Runs the real formatting function from settings.js under node."""

    def say(self, found):
        script = read("static", "settings.js")
        months = script[script.index("const MONTHS"):script.index("];", script.index("const MONTHS")) + 2]
        start = script.index("function foundCountersText")
        body = script[start:script.index("\n}\n", start) + 3]
        js = months + "\n" + body + "\nprocess.stdout.write(foundCountersText(%s));" % found
        return subprocess.run(["node", "-e", js], capture_output=True, text=True).stdout

    def test_the_line_on_settings(self):
        self.assertEqual(
            self.say('{"at": "2026-10-03T06:32", "import_address": 30216, "export_address": 30220}'),
            "Found automatically on 3 Oct at 6:32am: 30216 is grid import, 30220 is grid export.")

    def test_afternoon_and_padded_minutes(self):
        self.assertIn("at 3:05pm",
                      self.say('{"at": "2026-10-03T15:05", "import_address": 1, "export_address": 2}'))

    def test_midnight_and_noon(self):
        self.assertIn("at 12:00am", self.say('{"at": "2026-10-03T00:00", "import_address": 1, "export_address": 2}'))
        self.assertIn("at 12:30pm", self.say('{"at": "2026-10-03T12:30", "import_address": 1, "export_address": 2}'))

    def test_without_addresses_only_the_date(self):
        self.assertEqual(
            self.say('{"at": "2026-10-03T06:32", "import_address": null, "export_address": null}'),
            "Found automatically on 3 Oct at 6:32am.")


class HeadingTests(unittest.TestCase):
    """It shows what was used; calling it an estimator undersold that."""

    def test_the_heading_says_usage(self):
        self.assertIn('data.retailer + " Usage"', read("static", "dashboard.js"))

    def test_estimator_is_gone_from_the_page(self):
        for name in ("index.html", "dashboard.js"):
            self.assertNotIn("estimator", read("static", name).lower(), name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
