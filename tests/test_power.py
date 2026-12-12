"""The live gauges: what is flowing right now, read from the inverter on demand.

The panel asks every five seconds while it is open, from every browser that has
it open. The inverter takes only a few connections, so the readings are shared
and kept off it while a register scan has it.
"""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from flask import Flask  # noqa: E402

from app import api, config, meter  # noqa: E402
from app.sampler import sampler  # noqa: E402

GRID = {"address": 30216, "words": 4, "scale": 0.01, "signed": False, "function": "holding"}
LIVE = {
    "grid_power_kw": {"address": 30005, "words": 2, "scale": 0.001, "signed": True,
                      "function": "holding", "import_is_positive": True},
    "solar_kw": {"address": 30035, "words": 2, "scale": 0.001, "signed": True, "function": "holding"},
    "battery_kw": {"address": 30037, "words": 2, "scale": 0.001, "signed": True,
                   "function": "holding", "charge_is_positive": True},
    "battery_soc_pct": {"address": 30014, "words": 1, "scale": 0.1, "signed": False, "function": "holding"},
    "rated_kw": {"address": 30010, "words": 2, "scale": 0.001, "signed": False, "function": "holding"},
}


def live_config(**changes):
    with open(os.path.join(HERE, "config.example.json"), encoding="utf-8") as fh:
        raw = json.load(fh)
    registers = dict({"grid_import_kwh": GRID, "grid_export_kwh": dict(GRID, address=30220)},
                     **{k: dict(v) for k, v in LIVE.items()})
    for name, spec in changes.items():
        if spec is None:
            registers.pop(name, None)
        else:
            registers[name] = dict(registers[name], **spec)
    raw["inverter"]["registers"] = registers
    return config.validate(raw)


class ConfigTests(unittest.TestCase):
    def test_the_live_registers_are_kept(self):
        registers = live_config()["inverter"]["registers"]
        self.assertEqual({k: registers[k]["address"] for k in config.LIVE_REGISTERS},
                         {"solar_kw": 30035, "battery_kw": 30037, "battery_soc_pct": 30014,
                          "rated_kw": 30010})

    def test_the_battery_direction_is_kept_either_way(self):
        self.assertTrue(live_config()["inverter"]["registers"]["battery_kw"]["charge_is_positive"])
        flipped = live_config(battery_kw={"charge_is_positive": False})
        self.assertFalse(flipped["inverter"]["registers"]["battery_kw"]["charge_is_positive"])

    def test_an_empty_one_is_not_read(self):
        self.assertNotIn("solar_kw",
                         live_config(solar_kw={"address": 0})["inverter"]["registers"])


class ReadLiveTests(unittest.TestCase):
    """One connection, each value the right way round, a bad register costing only itself."""

    RAW = {30005: 2.5, 30035: 3.2, 30037: -1.2, 30014: 15.1, 30010: 8.8}

    class FakeClient:
        connections = 0
        reachable = True

        def __init__(self, *args, **kwargs):
            pass

        def connect(self):
            ReadLiveTests.FakeClient.connections += 1
            return ReadLiveTests.FakeClient.reachable

        def close(self):
            pass

    def setUp(self):
        self._old = (meter.ModbusTcpClient, meter._read_one)
        meter.ModbusTcpClient = self.FakeClient
        self.FakeClient.connections = 0
        self.FakeClient.reachable = True
        self.refuse = set()

        def read(client, spec, device_id, label):
            if spec["address"] in self.refuse:
                raise meter.MeterError("refused")
            return self.RAW[spec["address"]]
        meter._read_one = read

    def tearDown(self):
        meter.ModbusTcpClient, meter._read_one = self._old

    def test_everything_in_one_connection(self):
        self.assertEqual(meter.read_live(live_config()), {
            "grid_kw": 2.5, "solar_kw": 3.2, "battery_kw": -1.2, "soc_pct": 15.1, "rated_kw": 8.8})
        self.assertEqual(self.FakeClient.connections, 1)

    def test_directions_are_normalised(self):
        cfg = live_config(grid_power_kw={"import_is_positive": False},
                          battery_kw={"charge_is_positive": False})
        found = meter.read_live(cfg)
        self.assertEqual((found["grid_kw"], found["battery_kw"]), (-2.5, 1.2))

    def test_a_refused_or_unset_register_is_none(self):
        self.refuse = {30014}
        found = meter.read_live(live_config(solar_kw=None))
        self.assertIsNone(found["soc_pct"])
        self.assertIsNone(found["solar_kw"])
        self.assertEqual(found["battery_kw"], -1.2)

    def test_an_unreachable_inverter_raises(self):
        self.FakeClient.reachable = False
        with self.assertRaises(meter.MeterError):
            meter.read_live(live_config())


class PowerEndpointTests(unittest.TestCase):
    def setUp(self):
        self.cfg = live_config()
        self._old = (config.load, meter.read_live, sampler._pause_depth)
        config.load = lambda force=False: self.cfg
        self.reads = 0
        self.fail = False

        def read(cfg):
            self.reads += 1
            if self.fail:
                raise meter.MeterError("Cannot reach the inverter at 10.0.0.1:502.")
            return {"grid_kw": -2.0, "solar_kw": 3.0, "battery_kw": 1.0, "soc_pct": 55.0,
                    "rated_kw": 8.8}
        meter.read_live = read
        api._live_last.update(at=0.0, reading=None, error=None)
        app = Flask(__name__)
        app.register_blueprint(api.api, url_prefix="/api")
        self.client = app.test_client()

    def tearDown(self):
        config.load, meter.read_live, sampler._pause_depth = self._old
        api._live_last.update(at=0.0, reading=None, error=None)

    def test_it_returns_the_reading(self):
        data = self.client.get("/api/power").get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["reading"]["solar_kw"], 3.0)

    def test_readings_are_shared_for_a_few_seconds(self):
        api._live_reading(self.cfg, now=1000.0)
        api._live_reading(self.cfg, now=1000.0 + api.LIVE_SECONDS - 0.1)
        self.assertEqual(self.reads, 1)
        api._live_reading(self.cfg, now=1000.0 + api.LIVE_SECONDS)
        self.assertEqual(self.reads, 2)

    def test_the_inverter_is_left_alone_while_a_scan_has_it(self):
        api._live_reading(self.cfg, now=1000.0)
        sampler._pause_depth = 1
        live = api._live_reading(self.cfg, now=2000.0)
        self.assertEqual(self.reads, 1)
        self.assertEqual(live["reading"]["solar_kw"], 3.0)

    def test_an_unreachable_inverter_is_reported(self):
        self.fail = True
        data = self.client.get("/api/power").get_json()
        self.assertFalse(data["ok"])
        self.assertIn("Cannot reach", data["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
