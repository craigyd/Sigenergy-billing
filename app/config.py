"""Load, validate and save config.json.

Every tunable the dashboard has lives in this file: inverter address, register
map, tariff rates, time-of-use windows, billing cycle day, sampling interval.
Nothing about the user's own setup is hardcoded anywhere else.
"""
import json
import os
import shutil
from datetime import date
from threading import RLock

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Overridable so a container can keep it in the data volume beside the database.
# Bind-mounting config.json on its own is a trap: if the file does not exist yet
# on the host, Docker creates a DIRECTORY of that name and the app cannot start.
CONFIG_PATH = os.environ.get("DASHBOARD_CONFIG") or os.path.join(HERE, "config.json")
EXAMPLE_PATH = os.path.join(HERE, "config.example.json")

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
FUNCTIONS = ["holding", "input"]
# "counters" differences the inverter's own lifetime kWh totals. "power" reads
# instantaneous grid power and adds up the energy itself, for inverters that
# report what is flowing right now but keep no running total.
READING_MODES = ["counters", "power"]
# Optional lifetime kWh counters recorded alongside the grid ones. Nothing is
# billed from them; they are kept for the solar outlook to learn from later.
EXTRA_COUNTERS = ["solar_kwh", "house_kwh", "battery_in_kwh", "battery_out_kwh"]
# Optional live readings for the gauges: solar and battery power in kW, the
# battery's charge in percent, and the inverter's rating for the gauges' scale.
LIVE_REGISTERS = ["solar_kw", "battery_kw", "battery_soc_pct", "rated_kw"]

_lock = RLock()
_cached = None


class ConfigError(Exception):
    """Raised with a message a non-technical user can act on."""


def exists():
    return os.path.isfile(CONFIG_PATH)


def load(force=False):
    """Return the validated config dict, or raise ConfigError."""
    global _cached
    with _lock:
        if _cached is not None and not force:
            return _cached
        if not exists():
            raise ConfigError("No config.json yet - open Settings to set one up.")
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except json.JSONDecodeError as exc:
            raise ConfigError("config.json is not valid JSON: %s" % exc)
        _cached = validate(raw)
        return _cached


def example():
    with open(EXAMPLE_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def save(raw):
    """Validate, then write config.json atomically, keeping a .bak of the old one."""
    global _cached
    clean = validate(raw)
    with _lock:
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            # Written in the same shape as config.example.json - times as
            # "07:00", not minutes past midnight - so the file stays readable
            # and editable by hand.
            json.dump(to_wire(clean), fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        if exists():
            shutil.copy2(CONFIG_PATH, CONFIG_PATH + ".bak")
        os.replace(tmp, CONFIG_PATH)
        _cached = clean
    return clean


# --- validation ------------------------------------------------------------

def _need(obj, key, where):
    if not isinstance(obj, dict) or key not in obj:
        raise ConfigError("%s is missing '%s'." % (where, key))
    return obj[key]


def _number(value, where, minimum=None, maximum=None, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError("%s must be a number." % where)
    if integer and int(value) != value:
        raise ConfigError("%s must be a whole number." % where)
    if minimum is not None and value < minimum:
        raise ConfigError("%s must be at least %s." % (where, minimum))
    if maximum is not None and value > maximum:
        raise ConfigError("%s must be at most %s." % (where, maximum))
    return int(value) if integer else float(value)


def _text(value, where, allow_empty=False):
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ConfigError("%s must be some text." % where)
    return value.strip()


def _minutes(value, where):
    """Turn '07:00' into 420. '24:00' is accepted as end-of-day.

    Already-normalised minutes are accepted too, so a config that has been
    through validate() once can be validated again - which is what happens
    every time the file is re-read on startup.
    """
    if isinstance(value, int) and not isinstance(value, bool):
        if not 0 <= value <= 1440:
            raise ConfigError("%s must be between 00:00 and 24:00." % where)
        return value
    text = _text(value, where)
    parts = text.split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        raise ConfigError("%s must look like 07:00." % where)
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 24 and 0 <= minute <= 59) or (hour == 24 and minute != 0):
        raise ConfigError("%s is not a real time of day." % where)
    return hour * 60 + minute


def _register(raw, where):
    address = _number(_need(raw, "address", where), where + ".address", 0, 65535, integer=True)
    words = _number(raw.get("words", 2), where + ".words", 1, 4, integer=True)
    scale = _number(raw.get("scale", 0.01), where + ".scale")
    if scale == 0:
        raise ConfigError("%s.scale cannot be zero." % where)
    function = raw.get("function", "holding")
    if function not in FUNCTIONS:
        raise ConfigError("%s.function must be 'holding' or 'input'." % where)
    if address + words > 65536:
        raise ConfigError("%s reads past the end of the register space." % where)
    return {
        "address": address,
        "words": words,
        "scale": scale,
        "signed": bool(raw.get("signed", False)),
        "function": function,
    }


def _learn(raw):
    """Optional block of registers to record while working out what they are.

    Switched on from Settings when the grid totals have not been identified yet.
    Off by default - it is a setup aid, not something to leave running.
    """
    if not raw or not raw.get("enabled"):
        return {"enabled": False, "address": 0, "count": 0, "words": 4, "scale": 0.01}
    address = _number(_need(raw, "address", "inverter.learn_counters"),
                      "inverter.learn_counters.address", 0, 65535, integer=True)
    count = _number(raw.get("count", 40), "inverter.learn_counters.count",
                    2, 120, integer=True)
    words = _number(raw.get("words", 4), "inverter.learn_counters.words", 1, 4, integer=True)
    if count % words:
        raise ConfigError(
            "inverter.learn_counters.count must be a multiple of %d, because each "
            "value is %d registers wide." % (words, words))
    if address + count > 65536:
        raise ConfigError("inverter.learn_counters reads past the end of the registers.")
    scale = _number(raw.get("scale", 0.01), "inverter.learn_counters.scale")
    if scale == 0:
        raise ConfigError("inverter.learn_counters.scale cannot be zero.")
    return {"enabled": True, "address": address, "count": count,
            "words": words, "scale": scale}


def _mode(value):
    if value not in READING_MODES:
        raise ConfigError("inverter.reading_mode must be %s."
                          % " or ".join("'%s'" % m for m in READING_MODES))
    return value


def validate(raw):
    """Return a normalised copy, or raise ConfigError naming the offending field."""
    if not isinstance(raw, dict):
        raise ConfigError("Config must be a JSON object.")

    retailer = raw.get("retailer") or {}
    inverter = _need(raw, "inverter", "Config")
    registers = _need(inverter, "registers", "inverter")
    tariff = _need(raw, "tariff", "Config")
    rates = _need(tariff, "rates", "tariff")
    billing = raw.get("billing") or {}
    sampling = raw.get("sampling") or {}
    ui = raw.get("ui") or {}

    out = {
        "retailer": {
            "name": _text(retailer.get("name", "Electricity"), "retailer.name"),
            "currency_symbol": _text(retailer.get("currency_symbol", "$"),
                                     "retailer.currency_symbol"),
        },
        "inverter": {
            "host": _text(_need(inverter, "host", "inverter"), "inverter.host"),
            "port": _number(inverter.get("port", 502), "inverter.port", 1, 65535, integer=True),
            "device_id": _number(inverter.get("device_id", 1), "inverter.device_id",
                                 0, 247, integer=True),
            "reading_mode": _mode(inverter.get("reading_mode", "counters")),
            "learn_counters": _learn(inverter.get("learn_counters")),
            "registers": {},
        },
        "tariff": {
            "gst_included": bool(tariff.get("gst_included", True)),
            "daily_fixed": _number(tariff.get("daily_fixed", 0.0), "tariff.daily_fixed", 0),
            "rates": {},
            "peak_windows": [],
        },
        "billing": {
            "cycle_start_day": _number(billing.get("cycle_start_day", 1),
                                       "billing.cycle_start_day", 1, 28, integer=True),
        },
        "sampling": {
            "interval_seconds": _number(sampling.get("interval_seconds", 60),
                                        "sampling.interval_seconds", 10, 3600, integer=True),
            "max_kw": _number(sampling.get("max_kw", 30), "sampling.max_kw", 0.1, 10000),
        },
        "ui": {
            "poll_seconds": _number(ui.get("poll_seconds", 5), "ui.poll_seconds",
                                    1, 600, integer=True),
        },
    }

    out["tariff"]["rates"] = _rates(rates, "tariff.rates")

    windows = tariff.get("peak_windows")
    if windows is None:
        windows = []
    if not isinstance(windows, list):
        raise ConfigError("tariff.peak_windows must be a list.")
    for index, window in enumerate(windows):
        where = "tariff.peak_windows[%d]" % index
        if not isinstance(window, dict):
            raise ConfigError("%s must be an object." % where)
        days = window.get("days") or DAYS
        if not isinstance(days, list) or not days:
            raise ConfigError("%s.days must list at least one day." % where)
        bad = [d for d in days if d not in DAYS]
        if bad:
            raise ConfigError("%s.days has an unknown day: %s (use %s)."
                              % (where, bad[0], ", ".join(DAYS)))
        start = _minutes(_need(window, "from", where), where + ".from")
        end = _minutes(_need(window, "to", where), where + ".to")
        if end <= start:
            raise ConfigError("%s must end after it starts - a window cannot cross "
                              "midnight, so use two windows." % where)
        out["tariff"]["peak_windows"].append({
            "days": [d for d in DAYS if d in days],
            "from": start,
            "to": end,
        })

    _reject_overlaps(out["tariff"]["peak_windows"])

    _validate_registers(out["inverter"], registers)
    out["location"] = _location(raw.get("location"))
    out["tariff_changes"] = _tariff_changes(raw.get("tariff_changes"))
    return out


def _rates(raw, where):
    rates = {}
    for band in ("peak", "offpeak"):
        band_rates = _need(raw, band, where)
        rates[band] = {
            "import": _number(_need(band_rates, "import", where + "." + band),
                              "%s.%s.import" % (where, band), 0),
            "export": _number(_need(band_rates, "export", where + "." + band),
                              "%s.%s.export" % (where, band), 0),
        }
    return rates


def _tariff_changes(raw):
    """Rates that start on a date, oldest first.

    Each is a full set - daily charge and all four rates - in force from its
    date until the next change. Days before the first change keep the tariff's
    own rates, so a new price never reprices the months already billed.
    The peak windows are shared by all of them.
    """
    if not raw:
        return []
    if not isinstance(raw, list):
        raise ConfigError("tariff_changes must be a list.")
    changes = []
    for index, change in enumerate(raw):
        where = "tariff_changes[%d]" % index
        if not isinstance(change, dict):
            raise ConfigError("%s must be an object." % where)
        starts = _need(change, "from", where)
        try:
            starts = date.fromisoformat(str(starts)).isoformat()
        except ValueError:
            raise ConfigError("%s.from must be a date like 2027-01-01." % where)
        changes.append({
            "from": starts,
            "daily_fixed": _number(_need(change, "daily_fixed", where), where + ".daily_fixed", 0),
            "rates": _rates(_need(change, "rates", where), where + ".rates"),
        })
    changes.sort(key=lambda change: change["from"])
    for earlier, later in zip(changes, changes[1:]):
        if earlier["from"] == later["from"]:
            raise ConfigError("Two rate changes start on %s - keep one." % later["from"])
    return changes


def _location(raw):
    """Where the weather outlook looks, or None for no outlook.

    Kept to two decimal places - about a kilometre - which is all a weather
    forecast needs, and no closer than that is sent to the weather service.
    """
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ConfigError("location must be an object with latitude and longitude.")
    latitude, longitude = raw.get("latitude"), raw.get("longitude")
    if latitude in (None, "") and longitude in (None, ""):
        return None
    if latitude in (None, "") or longitude in (None, ""):
        raise ConfigError("location needs both a latitude and a longitude.")
    return {
        "latitude": round(_number(latitude, "location.latitude", -90, 90), 2),
        "longitude": round(_number(longitude, "location.longitude", -180, 180), 2),
    }


def _validate_registers(inverter, raw_registers):
    """Check the registers this reading mode needs, and keep any others as they are.

    Both sets are kept whichever mode is selected, so switching back and forth in
    Settings does not throw away addresses you already worked out.
    """
    mode = inverter["reading_mode"]
    kept = {}

    for name in ("grid_import_kwh", "grid_export_kwh"):
        if mode == "counters":
            spec = _need(raw_registers, name, "inverter.registers")
        else:
            spec = raw_registers.get(name)
            if spec is None:
                continue
        kept[name] = _register(spec, "inverter.registers." + name)

    if mode == "power":
        spec = _need(raw_registers, "grid_power_kw", "inverter.registers")
    else:
        spec = raw_registers.get("grid_power_kw")
    if spec is not None:
        power = _register(spec, "inverter.registers.grid_power_kw")
        # Vendors disagree on which direction is positive, so it is a setting.
        power["import_is_positive"] = bool(spec.get("import_is_positive", True))
        kept["grid_power_kw"] = power

    # The extras are optional: left out, or left at address 0, they are not read.
    for name in EXTRA_COUNTERS + LIVE_REGISTERS:
        spec = raw_registers.get(name)
        if spec and spec.get("address"):
            kept[name] = _register(spec, "inverter.registers." + name)
    if "battery_kw" in kept:
        # Like grid power, vendors disagree on which way is positive.
        kept["battery_kw"]["charge_is_positive"] = bool(
            raw_registers["battery_kw"].get("charge_is_positive", True))

    if ("grid_import_kwh" in kept and "grid_export_kwh" in kept
            and kept["grid_import_kwh"]["address"] == kept["grid_export_kwh"]["address"]):
        raise ConfigError("The import and export registers cannot share an address.")

    if mode == "power" and not kept["grid_power_kw"]["signed"]:
        raise ConfigError(
            "inverter.registers.grid_power_kw must be signed - an unsigned register "
            "cannot tell importing from exporting.")

    inverter["registers"] = kept


def _reject_overlaps(windows):
    """Two peak windows covering the same minute would charge that energy twice."""
    for day in DAYS:
        spans = sorted((w["from"], w["to"]) for w in windows if day in w["days"])
        for (a_start, a_end), (b_start, b_end) in zip(spans, spans[1:]):
            if b_start < a_end:
                raise ConfigError(
                    "Two peak windows overlap on %s (%s-%s and %s-%s). Energy in the "
                    "overlap would be charged twice."
                    % (day, _hhmm(a_start), _hhmm(a_end), _hhmm(b_start), _hhmm(b_end)))


def _hhmm(minutes):
    return "%02d:%02d" % (minutes // 60, minutes % 60)


def to_wire(cfg):
    """Config in the shape the browser sends and receives (times as HH:MM)."""
    wire = json.loads(json.dumps(cfg))
    wire["tariff"]["peak_windows"] = [
        {"days": w["days"], "from": _hhmm(w["from"]), "to": _hhmm(w["to"])}
        for w in cfg["tariff"]["peak_windows"]
    ]
    return wire
