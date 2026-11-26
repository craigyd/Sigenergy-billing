"""Turn counter samples into days, bands and money.

The counters the inverter exposes are lifetime running totals, so every figure
here comes from the difference between two samples. A difference that spans
midnight, or a peak/off-peak boundary, is split across those buckets in
proportion to the time spent in each - so an interval is never charged at the
wrong rate just because of where its endpoint happened to land.
"""
from calendar import monthrange
from datetime import date, datetime, timedelta

DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def band_at(moment, windows):
    """'peak' if this instant falls inside a peak window, else 'offpeak'."""
    key = DAY_KEYS[moment.weekday()]
    minute = moment.hour * 60 + moment.minute
    for window in windows:
        if key in window["days"] and window["from"] <= minute < window["to"]:
            return "peak"
    return "offpeak"


def _boundaries(start, end, windows):
    """Every instant in (start, end) where the day or the band could change."""
    marks = set()
    day = start.date()
    while day <= end.date():
        midnight = datetime.combine(day, datetime.min.time())
        marks.add(midnight)
        key = DAY_KEYS[day.weekday()]
        for window in windows:
            if key in window["days"]:
                marks.add(midnight + timedelta(minutes=window["from"]))
                marks.add(midnight + timedelta(minutes=window["to"]))
        day += timedelta(days=1)
    return sorted(m for m in marks if start < m < end)


def split_interval(start, end, windows):
    """Break an interval into [(day, band, seconds), ...].

    Returns [] for a zero-length or backwards interval.
    """
    if end <= start:
        return []
    edges = [start] + _boundaries(start, end, windows) + [end]
    pieces = []
    for left, right in zip(edges, edges[1:]):
        seconds = (right - left).total_seconds()
        if seconds <= 0:
            continue
        pieces.append((left.date(), band_at(left, windows), seconds))
    return pieces


def allocate(samples, windows, max_gap_seconds, max_kw=None):
    """Spread the energy between consecutive samples over days and bands.

    `samples` is [(datetime_local, epoch_seconds, import_total, export_total), ...]
    in time order. Returns {day: {"peak": {...}, "offpeak": {...},
    "estimated": bool, "implausible": bool, "covered_seconds": float}}.

    Days and bands come from local time, because that is what a tariff is
    written in, but durations come from the epoch, because local time jumps an
    hour twice a year. On those two days the local clock disagrees with elapsed
    time; rather than spread energy over an hour that did not happen - or drop
    it entirely when the clock runs backwards - the whole interval is booked to
    where it started and the day is marked estimated.

    A counter that goes backwards means the inverter reset its totals, so that
    step contributes nothing rather than a large negative.

    `max_kw` guards against readings that cannot be energy. An interval implying
    more power than any house draws is left out - it contributes nothing - and
    its day is marked estimated. Two different things trip it, and they need
    different answers:

    - A stray interval: a reading taken in the wrong mode, the jump when the
      reading mode changes, one bad poll. Leaving it out and showing the rest
      is right. Blanking the whole dashboard over three bad minutes in a day
      throws away every good reading to protect against a handful of bad ones.
    - A register that is simply wrong: pointed at a clock, nearly every interval
      trips. Then the day is marked `implausible`, and nothing is billed for it,
      because a bill made of whatever survived would look right and not be.

    The line between them is whether most of the day's intervals tripped.
    """
    days = {}

    def bucket(day):
        if day not in days:
            days[day] = {
                "peak": {"import_kwh": 0.0, "export_kwh": 0.0},
                "offpeak": {"import_kwh": 0.0, "export_kwh": 0.0},
                "estimated": False,
                "implausible": False,
                "covered_seconds": 0.0,
                "intervals": 0,
                "implausible_intervals": 0,
            }
        return days[day]

    for (prev_ts, prev_epoch, prev_imp, prev_exp), (ts, epoch, imp, exp) in zip(samples, samples[1:]):
        elapsed = float(epoch - prev_epoch)
        if elapsed <= 0:
            continue
        pieces = split_interval(prev_ts, ts, windows)
        local_seconds = sum(p[2] for p in pieces)
        clock_jumped = not pieces or abs(local_seconds - elapsed) > 60
        if clock_jumped:
            pieces = [(prev_ts.date(), band_at(prev_ts, windows), elapsed)]
        total_seconds = sum(p[2] for p in pieces)
        import_delta = imp - prev_imp
        export_delta = exp - prev_exp
        # Each counter is judged on its own. Zeroing both when only one rolls
        # over would throw away the other one's genuine energy for that
        # interval - an import counter resetting should not cost you the export
        # credit you earned at the same time.
        reset = import_delta < 0 or export_delta < 0
        if import_delta < 0:
            import_delta = 0.0
        if export_delta < 0:
            export_delta = 0.0
        hours = elapsed / 3600.0
        implausible = bool(
            max_kw and hours > 0
            and max(import_delta, export_delta) / hours > max_kw)
        if implausible:
            import_delta = 0.0
            export_delta = 0.0
        long_gap = elapsed > max_gap_seconds
        for day, band, seconds in pieces:
            share = seconds / total_seconds
            entry = bucket(day)
            entry[band]["import_kwh"] += import_delta * share
            entry[band]["export_kwh"] += export_delta * share
            entry["covered_seconds"] += seconds
            entry["intervals"] += 1
            if long_gap or reset or clock_jumped or implausible:
                entry["estimated"] = True
            if implausible:
                entry["implausible_intervals"] += 1

    # A day with a sample but no following sample still exists, just empty.
    for ts, _epoch, _imp, _exp in samples:
        bucket(ts.date())

    for entry in days.values():
        entry["implausible"] = entry["implausible_intervals"] * 2 > entry["intervals"]
    return days


def tariff_on(cfg, day):
    """The tariff in force on `day`.

    The latest rate change starting on or before it, or the tariff's own rates
    before the first one. Peak windows and everything else come from the tariff.
    """
    found = None
    for change in cfg.get("tariff_changes") or []:
        if change["from"] <= day.isoformat():
            found = change
    if found is None:
        return cfg["tariff"]
    return dict(cfg["tariff"], daily_fixed=found["daily_fixed"], rates=found["rates"])


def price_day(day_energy, tariff, include_fixed=True):
    """Cost, credit, fixed charge and net for one day's energy.

    The unrounded figures ride along under `exact`, so a cycle total can be
    summed from those and rounded once. Summing rounded days instead drifts a
    cent or two over a month, and the four numbers are all on screen together -
    cost minus credit plus fixed has to come to net.
    """
    rates = tariff["rates"]
    cost = sum(day_energy[band]["import_kwh"] * rates[band]["import"]
               for band in ("peak", "offpeak"))
    credit = sum(day_energy[band]["export_kwh"] * rates[band]["export"]
                 for band in ("peak", "offpeak"))
    fixed = tariff["daily_fixed"] if include_fixed else 0.0
    imported = sum(day_energy[b]["import_kwh"] for b in ("peak", "offpeak"))
    exported = sum(day_energy[b]["export_kwh"] for b in ("peak", "offpeak"))
    return {
        "import_kwh": round(imported, 3),
        "export_kwh": round(exported, 3),
        "peak_import_kwh": round(day_energy["peak"]["import_kwh"], 3),
        "offpeak_import_kwh": round(day_energy["offpeak"]["import_kwh"], 3),
        "peak_export_kwh": round(day_energy["peak"]["export_kwh"], 3),
        "offpeak_export_kwh": round(day_energy["offpeak"]["export_kwh"], 3),
        "import_cost": round(cost, 2),
        "export_credit": round(credit, 2),
        "fixed_charge": round(fixed, 2),
        "net": round(cost - credit + fixed, 2),
        "exact": {
            "import_kwh": imported,
            "export_kwh": exported,
            "import_cost": cost,
            "export_credit": credit,
            "fixed_charge": fixed,
            "net": cost - credit + fixed,
        },
    }


def cycle_bounds(cycle_start_day, today=None):
    """First day of the billing cycle containing `today`, and the day it ends.

    `cycle_start_day` is capped at 28 by config validation, so every month has
    one - no clamping surprises in February.
    """
    today = today or date.today()
    if today.day >= cycle_start_day:
        start = date(today.year, today.month, cycle_start_day)
    else:
        previous = date(today.year, today.month, 1) - timedelta(days=1)
        start = date(previous.year, previous.month, cycle_start_day)
    if start.month == 12:
        next_start = date(start.year + 1, 1, cycle_start_day)
    else:
        last_day = monthrange(start.year, start.month + 1)[1]
        next_start = date(start.year, start.month + 1, min(cycle_start_day, last_day))
    return start, next_start - timedelta(days=1)


def integrate_power(previous_kw, current_kw, hours):
    """Energy between two power readings, as (imported_kwh, exported_kwh).

    Used when the inverter exposes grid power but no lifetime kWh counters. The
    average of the two readings is taken over the interval - the trapezoid rule -
    rather than assuming the latest reading held for the whole of it.

    Positive power means drawing from the grid, negative means sending to it.
    When the two readings straddle zero, the interval is split at the moment the
    flow reversed: a house that imported 2 kW and is now exporting 2 kW did not
    spend the interval at zero, it spent half importing and half exporting.
    """
    if hours <= 0:
        return 0.0, 0.0
    if previous_kw == 0 and current_kw == 0:
        return 0.0, 0.0

    if previous_kw * current_kw >= 0:
        energy = (previous_kw + current_kw) / 2.0 * hours
        return (energy, 0.0) if energy >= 0 else (0.0, -energy)

    # Opposite signs: find where the line between them crosses zero.
    share = abs(previous_kw) / (abs(previous_kw) + abs(current_kw))
    first = previous_kw / 2.0 * (hours * share)
    second = current_kw / 2.0 * (hours * (1.0 - share))
    imported = max(first, 0.0) + max(second, 0.0)
    exported = -min(first, 0.0) - min(second, 0.0)
    return imported, exported


def month_bounds(when):
    """First and last day of the calendar month containing `when`."""
    first = date(when.year, when.month, 1)
    return first, date(when.year, when.month, monthrange(when.year, when.month)[1])


def days_between(start, end):
    return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
