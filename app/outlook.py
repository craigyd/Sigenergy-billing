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
from datetime import date, datetime, timedelta, timezone

from . import billing

J2000 = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)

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


# Meeus, Astronomical Algorithms, chapter 27, table 27.C: (A, B degrees, C degrees
# per Julian century). Lands within two minutes of the published solstice times.
_SOLSTICE_TERMS = [
    (485, 324.96, 1934.136), (203, 337.23, 32964.467), (199, 342.08, 20.186),
    (182, 27.85, 445267.112), (156, 73.14, 45036.886), (136, 171.52, 22518.443),
    (77, 222.54, 65928.934), (74, 296.72, 3034.906), (70, 243.58, 9037.513),
    (58, 119.81, 33718.147), (52, 297.17, 150.678), (50, 21.02, 2281.226),
    (45, 247.54, 29929.562), (44, 325.15, 31555.956), (29, 60.93, 4443.417),
    (18, 155.12, 67555.328), (17, 288.79, 4562.452), (16, 198.04, 62894.029),
    (14, 199.76, 31436.921), (12, 95.39, 14577.848), (12, 287.11, 31931.756),
    (12, 320.81, 34777.259), (9, 227.73, 1222.114), (8, 15.45, 16859.074),
]


def solstice(year, month):
    """The June (6) or December (12) solstice of `year`, as a UTC datetime."""
    y = (year - 2000) / 1000
    if month == 6:
        jde0 = 2451716.56767 + 365241.62603 * y + 0.00325 * y**2 + 0.00888 * y**3 - 0.00030 * y**4
    else:
        jde0 = 2451900.05952 + 365242.74049 * y - 0.06223 * y**2 - 0.00823 * y**3 + 0.00032 * y**4
    t = (jde0 - 2451545.0) / 36525
    w = math.radians(35999.373 * t - 2.47)
    spread = 1 + 0.0334 * math.cos(w) + 0.0007 * math.cos(2 * w)
    s = sum(a * math.cos(math.radians(b + c * t)) for a, b, c in _SOLSTICE_TERMS)
    jde = jde0 + 0.00001 * s / spread
    # Astronomical time runs about 69 seconds ahead of the clock (delta T).
    return J2000 + timedelta(days=jde - 2451545.0, seconds=-69)


def year_markers(year, latitude, tz=None):
    """{local date: "Longest day" / "Shortest day"} for `year` at `latitude`.

    The solstice dates in local time: south of the equator the longest day is in
    December, north of it in June.
    """
    june = solstice(year, 6).astimezone(tz).date()
    december = solstice(year, 12).astimezone(tz).date()
    if latitude < 0:
        return {december: "Longest day", june: "Shortest day"}
    return {june: "Longest day", december: "Shortest day"}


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
            "daylight_s": seen.get("daylight_s"),
            "marker": year_markers(day.year, cfg["location"]["latitude"]).get(day),
        })
    # Today as a whole day, for the Today tile: once a day starts it drops off
    # the week above, but its forecast is still the best guess at how it ends.
    seen = weather.get(today.isoformat())
    expected = None
    if seen and seen["radiation_mj"] is not None and seen["temp_c"] is not None:
        guess = model.predict(today, seen["radiation_mj"], seen["temp_c"])
        expected = {"day": today.isoformat(), "net": round(guess["net"], 2),
                    "low": round(guess["low"], 2), "high": round(guess["high"], 2)}
    return {
        "state": "ok",
        "days": out,
        "today": expected,
        "net": round(sum(d["net"] for d in out), 2),
        "typical_miss": round(miss, 2),
        "average_day_miss": round(guess_miss, 2),
        "learned_from": len(days),
    }
