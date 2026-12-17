"""The best and worst whole days on record.

Only whole days count. A day still going, a day the dashboard was off for part
of, or a day whose readings had to be estimated would set records it did not
earn: the day recording started looks like the least solar ever, and a day
with a gap can carry another day's energy.
"""

from datetime import timedelta

# A record is new for this many days after it is set: long enough to be seen by
# someone who does not look every day.
NEW_DAYS = 3

# Most of the day recorded. The day the clocks go forward has 23 hours, which is
# 96% of the 24 a day is measured against, and still a whole day.
WHOLE_DAY = 0.95


def whole_priced_days(rows, today):
    """Priced day rows (from the daily breakdown) that can hold a record."""
    return [row for row in rows
            if row["day"] < today.isoformat()
            and not row["no_data"] and not row["implausible"] and not row["estimated"]
            and row["coverage"] >= WHOLE_DAY]


def whole_counter_days(allocated, today):
    """{day: kWh} for whole days of an optional counter, from billing.allocate."""
    days = {}
    for day, entry in allocated.items():
        if day >= today or entry["estimated"] or entry["implausible"]:
            continue
        if entry["covered_seconds"] < WHOLE_DAY * 86400:
            continue
        days[day] = entry["peak"]["import_kwh"] + entry["offpeak"]["import_kwh"]
    return days


def _pick(items, better):
    """The (day, value) that beats every other; on a tie the earlier day keeps it."""
    best = None
    for day, value in sorted(items):
        if best is None or better(value, best[1]):
            best = (day, value)
    return best


def _record(key, found, digits, items, today):
    """The record as sent to the page. `new` when it was set in the last
    NEW_DAYS days and beat an earlier day - the first day on record holds every
    record without having broken any."""
    if found is None:
        return None
    day = str(found[0])
    recent = day >= (today - timedelta(days=NEW_DAYS)).isoformat()
    beat = any(str(other) < day for other, _value in items)
    return {"key": key, "day": day, "value": round(found[1], digits), "new": recent and beat}


def build(rows, solar, today):
    """The records, in the order they are shown; any that cannot be set yet is None.

    `rows` are the priced day rows of every cycle; `solar` is {day: kWh} from
    whole_counter_days, empty when there is no solar counter.
    """
    days = whole_priced_days(rows, today)
    nets = [(row["day"], row["net"]) for row in days]
    credits = [(day, net) for day, net in nets if net < 0]
    costs = [(day, net) for day, net in nets if net > 0]
    exported = [(row["day"], row["export_kwh"]) for row in days]
    made = list(solar.items())
    return [
        _record("best_credit", _pick(credits, lambda a, b: a < b), 2, credits, today),
        _record("highest_cost", _pick(costs, lambda a, b: a > b), 2, costs, today),
        _record("most_solar", _pick(made, lambda a, b: a > b), 1, made, today),
        _record("least_solar", _pick(made, lambda a, b: a < b), 1, made, today),
        _record("most_exported", _pick(exported, lambda a, b: a > b), 1, exported, today),
    ]
