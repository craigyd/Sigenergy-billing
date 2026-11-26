"""The next seven days: what each is likely to cost or earn, from its weather.

Rudimentary on purpose. For each coming day it finds the recorded days whose
sunshine and temperature were most like that day's forecast, and takes what
they imported and exported. Nothing is assumed about panels, battery or the
house - the recorded days already contain all of that - so it needs no setup
beyond a location, and it gets better simply by seeing more kinds of day.

How good it is gets measured, not claimed: each recorded day is predicted from
all the others and compared with what really happened, and the typical miss is
shown beside the outlook.
"""
import math
from datetime import date, timedelta

from . import billing

MIN_DAYS = 14          # recorded days with weather before there is any outlook
NEIGHBOURS = 7
OUTLOOK_DAYS = 7
MIN_COVERAGE = 0.95


def clear_sky_mj(day, latitude):
    """Sunshine a cloudless day would give here, in MJ per square metre.

    FAO-56 (equations 21-25 and 37, sea level): the sun above the atmosphere
    for this date and latitude, three quarters of which reaches the ground on a
    clear day. It changes with the season, so a winter day can be as sunny as
    it gets and still bring a quarter of a summer one.
    """
    turn = 2 * math.pi * day.timetuple().tm_yday / 365
    phi = math.radians(latitude)
    distance = 1 + 0.033 * math.cos(turn)
    declination = 0.409 * math.sin(turn - 1.39)
    sunset = math.acos(max(-1.0, min(1.0, -math.tan(phi) * math.tan(declination))))
    above = (24 * 60 / math.pi) * 0.0820 * distance * (
        sunset * math.sin(phi) * math.sin(declination)
        + math.cos(phi) * math.cos(declination) * math.sin(sunset))
    return 0.75 * above


def sky_word(radiation, clear):
    """How sunny a day is, against a cloudless one for the same date."""
    share = radiation / clear if clear > 0 else 0.0
    if share >= 0.75:
        return "Sunny"
    if share >= 0.45:
        return "Some sun"
    return "Cloudy"


def has_peak(day, windows):
    """Whether any peak window applies on this day of the week."""
    name = day.strftime("%a").lower()
    return any(name in window["days"] for window in windows)


def training_days(rows, weather, today):
    """Recorded days fit to learn from, each beside its weather.

    Left out: today (not finished), days with gaps estimated across, days with
    readings that cannot be real, and days without weather that happened.
    """
    found = []
    for row in rows:
        seen = weather.get(row["day"])
        if (row["day"] >= today.isoformat() or row["no_data"] or row["estimated"]
                or row["implausible"] or row["coverage"] < MIN_COVERAGE
                or not seen or seen["forecast"]
                or seen["radiation_mj"] is None or seen["temp_c"] is None):
            continue
        found.append({
            "day": row["day"],
            "radiation": seen["radiation_mj"],
            "temp": seen["temp_c"],
            "import_kwh": row["exact"]["import_kwh"],
            "export_kwh": row["exact"]["export_kwh"],
            "peak_import_kwh": row["peak_import_kwh"],
            "peak_export_kwh": row["peak_export_kwh"],
            "net": row["exact"]["net"],
        })
    return found


def _spread(values):
    mean = sum(values) / len(values)
    deviation = (sum((v - mean) ** 2 for v in values) / len(values)) ** 0.5
    return deviation if deviation > 1e-9 else 1.0


def _peak_shares(days, windows):
    """Share of import and of export that falls in peak time on a peak day.

    Taken from recorded days that had peak windows, so it reflects when this
    house actually draws and sends, not just how long the windows are.
    """
    peak_days = [d for d in days if has_peak(date.fromisoformat(d["day"]), windows)]
    imported = sum(d["import_kwh"] for d in peak_days)
    exported = sum(d["export_kwh"] for d in peak_days)
    return ((sum(d["peak_import_kwh"] for d in peak_days) / imported) if imported else 0.0,
            (sum(d["peak_export_kwh"] for d in peak_days) / exported) if exported else 0.0)


def _price(import_kwh, export_kwh, peak_day, shares, tariff):
    """Net for a day's energy at `tariff` - the rates in force on that day."""
    import_share, export_share = shares if peak_day else (0.0, 0.0)
    energy = {
        "peak": {"import_kwh": import_kwh * import_share,
                 "export_kwh": export_kwh * export_share},
        "offpeak": {"import_kwh": import_kwh * (1 - import_share),
                    "export_kwh": export_kwh * (1 - export_share)},
    }
    return billing.price_day(energy, tariff)["exact"]["net"]


class Model:
    def __init__(self, days, cfg):
        self.days = days
        self.cfg = cfg
        self.tariff = cfg["tariff"]
        self.radiation_scale = _spread([d["radiation"] for d in days])
        self.temp_scale = _spread([d["temp"] for d in days])
        self.shares = _peak_shares(days, self.tariff["peak_windows"])

    def neighbours(self, radiation, temp, leave_out=None):
        def distance(d):
            return (((d["radiation"] - radiation) / self.radiation_scale) ** 2
                    + ((d["temp"] - temp) / self.temp_scale) ** 2)
        pool = [d for d in self.days if d["day"] != leave_out]
        return sorted(pool, key=distance)[:NEIGHBOURS]

    def predict(self, day, radiation, temp, leave_out=None):
        near = self.neighbours(radiation, temp, leave_out)
        peak_day = has_peak(day, self.tariff["peak_windows"])
        # A coming day is priced at the rates in force on it, not today's.
        tariff = billing.tariff_on(self.cfg, day)
        import_kwh = sum(d["import_kwh"] for d in near) / len(near)
        export_kwh = sum(d["export_kwh"] for d in near) / len(near)
        each = [_price(d["import_kwh"], d["export_kwh"], peak_day, self.shares, tariff)
                for d in near]
        return {
            "net": _price(import_kwh, export_kwh, peak_day, self.shares, tariff),
            "low": min(each),
            "high": max(each),
            "import_kwh": import_kwh,
            "export_kwh": export_kwh,
        }

    def unlike_anything_recorded(self, radiation, temp):
        """A day well outside the sunshine or temperatures seen so far - winter,
        while only spring has been recorded. The nearest days are then not near."""
        for value, key in ((radiation, "radiation"), (temp, "temp")):
            seen = [d[key] for d in self.days]
            margin = max((max(seen) - min(seen)) * 0.1, 1.0)
            if value < min(seen) - margin or value > max(seen) + margin:
                return True
        return False

    def typical_miss(self):
        """Average miss in dollars when each recorded day is predicted from the
        others, and the same for just guessing the average day, to compare."""
        misses, guesses = [], []
        for d in self.days:
            guess = self.predict(date.fromisoformat(d["day"]), d["radiation"], d["temp"],
                                 leave_out=d["day"])
            misses.append(abs(guess["net"] - d["net"]))
            others = [o["net"] for o in self.days if o["day"] != d["day"]]
            guesses.append(abs(sum(others) / len(others) - d["net"]))
        return sum(misses) / len(misses), sum(guesses) / len(guesses)


def build(cfg, rows, weather, today):
    """The outlook as the dashboard shows it, or why there is none yet."""
    if not cfg.get("location"):
        return {"state": "no_location"}
    days = training_days(rows, weather, today)
    if len(days) < MIN_DAYS:
        return {"state": "learning", "days": len(days), "needed": MIN_DAYS}

    coming = []
    for offset in range(1, OUTLOOK_DAYS + 1):
        day = today + timedelta(days=offset)
        seen = weather.get(day.isoformat())
        if seen and seen["radiation_mj"] is not None and seen["temp_c"] is not None:
            coming.append((day, seen))
    if not coming:
        return {"state": "no_weather"}

    model = Model(days, cfg)
    miss, guess_miss = model.typical_miss()
    out = []
    for day, seen in coming:
        guess = model.predict(day, seen["radiation_mj"], seen["temp_c"])
        clear = clear_sky_mj(day, cfg["location"]["latitude"])
        out.append({
            "day": day.isoformat(),
            "weekday": day.strftime("%a"),
            "code": seen["code"],
            "sky": sky_word(seen["radiation_mj"], clear),
            "sun_share": round(min(seen["radiation_mj"] / clear, 1.0), 2) if clear > 0 else 0.0,
            "temp_c": round(seen["temp_c"], 1),
            "radiation_mj": round(seen["radiation_mj"], 1),
            "net": round(guess["net"], 2),
            "low": round(guess["low"], 2),
            "high": round(guess["high"], 2),
            "rough": model.unlike_anything_recorded(seen["radiation_mj"], seen["temp_c"]),
        })
    return {
        "state": "ok",
        "days": out,
        "net": round(sum(d["net"] for d in out), 2),
        "typical_miss": round(miss, 2),
        "average_day_miss": round(guess_miss, 2),
        "learned_from": len(days),
    }
