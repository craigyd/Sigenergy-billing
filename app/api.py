"""The JSON API behind the dashboard and the settings page."""
import os
import re
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta

from flask import Blueprint, jsonify, request

from . import billing, config, explorer, identify, meter, outlook, records, store
from .sampler import sampler
from .weather import updater as weather

api = Blueprint("api", __name__)


def _fail(message, status=400):
    return jsonify({"ok": False, "error": message}), status


@api.get("/config")
def get_config():
    if not config.exists():
        return jsonify({"configured": False, "config": config.example()})
    try:
        return jsonify({"configured": True, "config": config.to_wire(config.load()),
                        "found_counters": _found_counters()})
    except config.ConfigError as exc:
        return jsonify({"configured": False, "error": str(exc), "config": config.example()})


@api.post("/config")
def post_config():
    try:
        saved = config.save(request.get_json(force=True, silent=False))
    except config.ConfigError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail("Could not read the settings you sent: %s" % exc)
    sampler.start()
    sampler.poke()
    weather.start()
    weather.poke()
    return jsonify({"ok": True, "config": config.to_wire(saved)})


@api.post("/test-read")
def test_read():
    """Try one register with the values typed into Settings, without saving them."""
    body = request.get_json(force=True, silent=True) or {}
    try:
        with sampler.paused():
            result = meter.probe(
                host=str(body["host"]).strip(),
                port=int(body.get("port", 502)),
                device_id=int(body.get("device_id", 1)),
                address=int(body["address"]),
                words=int(body.get("words", 2)),
                function=body.get("function", "holding"),
                signed=bool(body.get("signed", False)),
                scale=float(body.get("scale", 0.01)),
            )
    except (KeyError, TypeError, ValueError) as exc:
        return _fail("Fill in the address and connection fields first (%s)." % exc)
    return jsonify(result)


def _cycle_for(spec, cycle_start_day):
    """Which run of days to report on.

    'current' / 'previous' follow the billing cycle; 'month' / 'last-month'
    follow the calendar, for when you want it lined up with a calendar month
    rather than with the bill.
    """
    if spec in (None, "", "current"):
        return billing.cycle_bounds(cycle_start_day)
    if spec == "previous":
        start, _end = billing.cycle_bounds(cycle_start_day)
        return billing.cycle_bounds(cycle_start_day, start - timedelta(days=1))
    if spec == "month":
        return billing.month_bounds(date.today())
    if spec == "last-month":
        first, _last = billing.month_bounds(date.today())
        return billing.month_bounds(first - timedelta(days=1))
    try:
        when = datetime.strptime(spec, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("cycle must be 'current', 'previous', 'month', 'last-month' "
                         "or a date like 2026-09-25.")
    return billing.cycle_bounds(cycle_start_day, when)


def _build_days(cfg, start, end):
    """Priced rows for every day in [start, end] that has started."""
    today = date.today()
    last = min(end, today)
    samples = store.samples_between(start, last)
    energy = billing.allocate(samples, cfg["tariff"]["peak_windows"],
                              max_gap_seconds=cfg["sampling"]["interval_seconds"] * 6,
                              max_kw=cfg["sampling"]["max_kw"])
    empty = {"peak": {"import_kwh": 0.0, "export_kwh": 0.0},
             "offpeak": {"import_kwh": 0.0, "export_kwh": 0.0},
             "estimated": False, "implausible": False, "covered_seconds": 0.0}

    rows = []
    for day in billing.days_between(start, last):
        found = energy.get(day, empty)
        expected = 86400.0
        if day == today:
            expected = max((datetime.now() - datetime.combine(day, datetime.min.time()))
                           .total_seconds(), 1.0)
        # A day we never recorded is a gap, not a day you used nothing. Pricing
        # it would bill the daily fixed charge for every day the dashboard was
        # off, and a cycle from before it was installed would show a plausible
        # bill made entirely of standing charges.
        no_data = found["covered_seconds"] <= 0
        priced = billing.price_day(found, billing.tariff_on(cfg, day), include_fixed=not no_data)
        priced.update({
            "no_data": no_data,
            "day": day.isoformat(),
            "weekday": day.strftime("%a"),
            "estimated": bool(found["estimated"]),
            "implausible": bool(found["implausible"]),
            "coverage": round(min(found["covered_seconds"] / expected, 1.0), 3),
        })
        rows.append(priced)
    return rows


def _without_exact(rows):
    """Strip the unrounded working from the rows sent to the browser."""
    return [{key: value for key, value in row.items() if key != "exact"} for row in rows]


def _projection(rows, start, end, today=None):
    """Where the billing month is heading.

    The average complete day so far, carried across every day of the cycle.
    Today is left out while anything else is available: it always carries the
    whole daily charge but only part of a day's sun, so before midday it looks
    like a bad day and would drag the estimate down. Days with no readings at
    all are left out of the average too - they are gaps, not cheap days.
    """
    today = today or date.today()
    complete = [row for row in rows
                if not row["no_data"] and row["day"] != today.isoformat()]
    if not complete:
        return None          # the first day of a cycle: nothing finished yet
    days_in_cycle = (end - start).days + 1
    average = sum(row["exact"]["net"] for row in complete) / len(complete)
    return {
        "net": round(average * days_in_cycle, 2),
        "daily_average": round(average, 2),
        "days_used": len(complete),
        "days_in_cycle": days_in_cycle,
        "cycle_end": end.isoformat(),
    }


def _totals(rows):
    # Summed from the unrounded daily figures and rounded once, so the cycle
    # total does not drift from the sum of what the table shows, and cost minus
    # credit plus fixed always equals net.
    return _rounded(_summarise(rows))


_SUMMED = ("import_cost", "export_credit", "fixed_charge", "net", "import_kwh", "export_kwh")


def _summarise(rows):
    """One period's figures, unrounded, so periods can be added together exactly."""
    recorded = [row for row in rows if not row["no_data"]]
    return {
        "exact": {key: sum(row["exact"][key] for row in rows) for key in _SUMMED},
        "days": len(recorded),
        "days_without_data": len(rows) - len(recorded),
        "implausible_days": sum(1 for row in rows if row["implausible"]),
        "first_day": recorded[0]["day"] if recorded else None,
        "last_day": recorded[-1]["day"] if recorded else None,
    }


def _combine(summaries):
    """Add period summaries together, in order, into one."""
    recorded = [s for s in summaries if s["days"]]
    return {
        "exact": {key: sum(s["exact"][key] for s in summaries) for key in _SUMMED},
        "days": sum(s["days"] for s in summaries),
        "days_without_data": sum(s["days_without_data"] for s in summaries),
        "implausible_days": sum(s["implausible_days"] for s in summaries),
        "first_day": recorded[0]["first_day"] if recorded else None,
        "last_day": recorded[-1]["last_day"] if recorded else None,
    }


def _rounded(summary):
    """A summary as the browser gets it: money to the cent, rounded once."""
    out = {key: round(summary["exact"][key], 2) for key in _SUMMED[:4]}
    out["import_kwh"] = round(summary["exact"]["import_kwh"], 3)
    out["export_kwh"] = round(summary["exact"]["export_kwh"], 3)
    for key in ("days", "days_without_data", "implausible_days", "first_day", "last_day"):
        out[key] = summary[key]
    out["status"] = "CREDIT" if out["net"] < 0 else "PAYABLE"
    return out


# Finished cycles priced once, not on every poll: pricing a whole year of
# minute readings takes several seconds. Keyed by the settings that change the
# price, and checked against the readings the cycle was priced from, so a new
# rate or a backfilled import reprices it.
_finished_cycles = {}


def _cycle(cfg, start, end, today=None):
    """(day rows, summary) for one billing cycle - kept once the cycle is over."""
    today = today or date.today()
    if end >= today:
        rows = _build_days(cfg, start, end)
        return rows, _summarise(rows)
    pricing = repr((cfg["tariff"], cfg.get("tariff_changes"), cfg["sampling"]))
    signature = store.samples_signature(start, end)
    cached = _finished_cycles.get(start)
    if cached and cached[0] == (pricing, end, signature):
        return cached[1]
    rows = _build_days(cfg, start, end)
    _finished_cycles[start] = ((pricing, end, signature), (rows, _summarise(rows)))
    return rows, _summarise(rows)


def _cycle_summary(cfg, start, end, today=None):
    return _cycle(cfg, start, end, today)[1]


def _history_cycles(cycle_start_day, first_day, today=None):
    """[(start, end)] for every billing cycle from the first reading to today."""
    today = today or date.today()
    if first_day is None:
        return []
    cycles = []
    start, end = billing.cycle_bounds(cycle_start_day, first_day)
    while start <= today:
        cycles.append((start, end))
        start, end = billing.cycle_bounds(cycle_start_day, end + timedelta(days=1))
    return cycles


@api.get("/history")
def history():
    """Every billing cycle since the first reading, and the total of them all."""
    try:
        cfg = config.load()
    except config.ConfigError as exc:
        return _fail(str(exc), 409)
    cycles = _history_cycles(cfg["billing"]["cycle_start_day"], store.first_sample_day())
    summaries = [_cycle_summary(cfg, start, end) for start, end in cycles]
    return jsonify({
        "ok": True,
        "currency_symbol": cfg["retailer"]["currency_symbol"],
        "cycle_start_day": cfg["billing"]["cycle_start_day"],
        "cycles": [dict(_rounded(summary), start=start.isoformat(), end=end.isoformat())
                   for (start, end), summary in zip(cycles, summaries)],
        "all_time": _rounded(_combine(summaries)),
    })


# The gauges' last reading, shared by every open panel. Inverters accept only a
# few connections at once, and the sampler needs one of them.
LIVE_SECONDS = 4
_live_lock = threading.Lock()
_live_last = {"at": 0.0, "reading": None, "error": None}


def _live_reading(cfg, now=None):
    """A reading at most LIVE_SECONDS old, or the last one while a scan has the inverter."""
    now = time.time() if now is None else now
    with _live_lock:
        fresh = now - _live_last["at"] < LIVE_SECONDS
        if not fresh and not sampler.status()["paused"]:
            try:
                _live_last["reading"] = meter.read_live(cfg)
                _live_last["error"] = None
            except Exception as exc:
                _live_last["error"] = str(exc)
            _live_last["at"] = now
        return dict(_live_last)


@api.get("/power")
def power():
    """What is flowing right now: solar, battery, grid, and the battery's charge."""
    try:
        cfg = config.load()
    except config.ConfigError as exc:
        return _fail(str(exc), 409)
    live = _live_reading(cfg)
    return jsonify({
        "ok": live["error"] is None and live["reading"] is not None,
        "reading": live["reading"],
        "error": live["error"],
        "at": datetime.fromtimestamp(live["at"]).isoformat(timespec="seconds") if live["at"] else None,
    })


@api.get("/outlook")
def outlook_week():
    """The next seven days' likely cost or credit, from the weather forecast."""
    try:
        cfg = config.load()
    except config.ConfigError as exc:
        return _fail(str(exc), 409)
    cycles = _history_cycles(cfg["billing"]["cycle_start_day"], store.first_sample_day())
    rows = [row for start, end in cycles for row in _cycle(cfg, start, end)[0]]
    result = outlook.build(cfg, rows, store.weather(), date.today())
    result.update(ok=True, currency_symbol=cfg["retailer"]["currency_symbol"],
                  weather=weather.status())
    return jsonify(result)


# Solar by day for every whole day so far. Worked out again only when a reading
# is added before today or the day changes - not on every refresh.
_solar_days = {"key": None, "days": {}}


def _solar_by_day(cfg, first_day, today):
    yesterday = today - timedelta(days=1)
    if first_day is None or first_day > yesterday:
        return {}
    key = (today, cfg["sampling"]["interval_seconds"], cfg["sampling"]["max_kw"],
           store.samples_signature(first_day, yesterday))
    if _solar_days["key"] != key:
        allocated = billing.allocate(store.extra_samples("solar_kwh", first_day, yesterday), [],
                                     max_gap_seconds=cfg["sampling"]["interval_seconds"] * 6,
                                     max_kw=cfg["sampling"]["max_kw"])
        _solar_days.update(key=key, days=records.whole_counter_days(allocated, today))
    return _solar_days["days"]


@api.get("/records")
def best_and_worst():
    """The best and worst whole days since the first reading."""
    try:
        cfg = config.load()
    except config.ConfigError as exc:
        return _fail(str(exc), 409)
    today = date.today()
    first_day = store.first_sample_day()
    cycles = _history_cycles(cfg["billing"]["cycle_start_day"], first_day)
    rows = [row for start, end in cycles for row in _cycle(cfg, start, end)[0]]
    return jsonify({
        "ok": True,
        "currency_symbol": cfg["retailer"]["currency_symbol"],
        "records": records.build(rows, _solar_by_day(cfg, first_day, today), today),
    })


@api.get("/daily")
def daily():
    try:
        cfg = config.load()
    except config.ConfigError as exc:
        return _fail(str(exc), 409)
    try:
        start, end = _cycle_for(request.args.get("cycle"), cfg["billing"]["cycle_start_day"])
    except ValueError as exc:
        return _fail(str(exc))

    rows = _build_days(cfg, start, end)
    return jsonify({
        "ok": True,
        "cycle": {"start": start.isoformat(), "end": end.isoformat()},
        "currency_symbol": cfg["retailer"]["currency_symbol"],
        "retailer": cfg["retailer"]["name"],
        "days": _without_exact(rows),
        "totals": _totals(rows),
    })


def _found_counters():
    """When the app identified the grid registers by itself, and which they were.

    Shown on Settings, beside the register boxes it explains - not on the
    dashboard, where a long green banner about it was just in the way.

    The addresses are read back out of the note the sampler wrote, so older
    notes still show; if the wording ever changes and they cannot be found,
    only the date is shown rather than a wrong number.
    """
    found = store.get_note("counters_found")
    if not found:
        return None
    match = re.search(r"(\d+) counts what you draw from the grid, (\d+) counts what you send",
                      found["text"])
    return {
        "at": found["at"].isoformat(timespec="minutes"),
        "import_address": int(match.group(1)) if match else None,
        "export_address": int(match.group(2)) if match else None,
    }


def _live_status(latest, interval_seconds, now=None):
    """Is the inverter being read right now, and what is flowing?

    Judged by the age of the last stored reading, not by whether the last
    attempt failed: one refused read is routine, and the question being
    answered is whether readings are still arriving. Three missed intervals -
    and never under three minutes, so a register scan holding the sampler off
    does not show as an outage - is when the answer becomes no.
    """
    if latest is None:
        return {"state": "waiting", "age_seconds": None, "power_kw": None}
    now = now or datetime.now()
    age = max(0, int((now - latest["at"]).total_seconds()))
    fresh = age <= max(3 * interval_seconds, 180)
    return {"state": "ok" if fresh else "down", "age_seconds": age,
            "power_kw": latest["power_kw"] if fresh else None}


# Below this the grid is only the battery's balancing jitter, not a real flow.
PEAK_FLOW_KW = 0.1


def _peak_flow(status, recent, windows, interval_seconds, now=None):
    """'import' or 'export' while energy is crossing the meter at the peak rate.

    `recent` is the last two readings, newest first. Both must be in peak time
    and flowing the same way: while the battery covers the house the grid
    reads near nothing, with a lone blip either way as it catches up after a
    load changes, and neither is a real flow. None too when the newest
    reading is stale.
    """
    if status.get("state") != "ok" or len(recent) < 2:
        return None
    newer, older = recent[0], recent[1]
    if (newer["at"] - older["at"]).total_seconds() > max(3 * interval_seconds, 180):
        return None
    ways = set()
    for reading in (newer, older):
        kw = reading["power_kw"]
        if kw is None or abs(kw) < PEAK_FLOW_KW:
            return None
        if billing.band_at(reading["at"], windows) != "peak":
            return None
        ways.add("import" if kw > 0 else "export")
    if len(ways) != 1 or billing.band_at(now or datetime.now(), windows) != "peak":
        return None
    return ways.pop()


@api.get("/live")
def live():
    try:
        cfg = config.load()
    except config.ConfigError as exc:
        return _fail(str(exc), 409)

    start, end = billing.cycle_bounds(cfg["billing"]["cycle_start_day"])
    rows = _build_days(cfg, start, end)
    latest = store.latest()
    today_row = rows[-1] if rows else None
    status = _live_status(latest, cfg["sampling"]["interval_seconds"])

    return jsonify({
        "ok": True,
        "retailer": cfg["retailer"]["name"],
        "currency_symbol": cfg["retailer"]["currency_symbol"],
        "cycle": {"start": start.isoformat(), "end": end.isoformat(),
                  "days_elapsed": len(rows)},
        "reading": {
            "at": latest["at"].isoformat(timespec="seconds") if latest else None,
            "import_total_kwh": latest["import_total"] if latest else None,
            "export_total_kwh": latest["export_total"] if latest else None,
            "power_kw": latest["power_kw"] if latest else None,
            "extras": latest["extras"] if latest else {},
            "reading_mode": cfg["inverter"]["reading_mode"],
            "samples_stored": store.count(),
        },
        "today": {k: v for k, v in today_row.items() if k != "exact"} if today_row else None,
        "totals": _totals(rows),
        # Each day's net so far, for the line across the month.
        "days": [{"day": row["day"], "net": round(row["exact"]["net"], 2),
                  "no_data": row["no_data"]} for row in rows],
        "projection": _projection(rows, start, end),
        "status": status,
        "peak_flow": _peak_flow(status, store.recent_power(2), cfg["tariff"]["peak_windows"],
                                cfg["sampling"]["interval_seconds"]),
        "sampler": sampler.status(),
    })


@api.post("/scan")
def scan_registers():
    """Settings: list what this inverter will actually let us read."""
    body = request.get_json(force=True, silent=True) or {}
    try:
        # Hold the sampler off the inverter while we talk to it ourselves.
        with sampler.paused():
            rows, reached, ran_out = explorer.scan(
                host=str(body["host"]).strip(),
                port=int(body.get("port", 502)),
                device_id=int(body.get("device_id", 1)),
                start=int(body["start"]),
                end=int(body["end"]),
                function=body.get("function", "holding"))
    except (KeyError, TypeError) as exc:
        return _fail("Fill in the connection and address range first (%s)." % exc)
    except (ValueError, ConnectionError) as exc:
        return _fail(str(exc))
    return jsonify({"ok": True, "registers": rows,
                    "reached": reached, "ran_out_of_time": ran_out})


@api.post("/watch")
def watch_registers():
    """Settings: see which of those registers count upwards."""
    body = request.get_json(force=True, silent=True) or {}
    try:
        with sampler.paused():
            result = explorer.watch(
                host=str(body["host"]).strip(),
                port=int(body.get("port", 502)),
                device_id=int(body.get("device_id", 1)),
                addresses=body.get("addresses") or [],
                seconds=int(body.get("seconds", 60)),
                function=body.get("function", "holding"))
    except (KeyError, TypeError) as exc:
        return _fail("Fill in the connection fields first (%s)." % exc)
    except (ValueError, ConnectionError) as exc:
        return _fail(str(exc))
    result["ok"] = True
    return jsonify(result)


@api.get("/identify-counters")
def identify_counters():
    """Which recorded counter is grid import, and which is export?

    Answered from what has actually been observed, not from guesswork: a counter
    is only named once energy has flowed that way and it climbed by the matching
    amount. While the grid is idle this reports that it cannot tell yet.
    """
    try:
        cfg = config.load()
    except config.ConfigError as exc:
        return _fail(str(exc), 409)

    learn = cfg["inverter"].get("learn_counters") or {}
    readings = store.counter_log()
    first, last, rows = store.counter_log_span()
    power = [(when, kw) for when, kw in store.power_history() if kw is not None]

    result = identify.verdict(power, readings, scale=learn.get("scale", 0.01))
    result["ok"] = True
    result["learning"] = bool(learn.get("enabled"))
    result["logged_rows"] = rows
    result["logged_from"] = first.isoformat(timespec="seconds") if first else None
    result["logged_to"] = last.isoformat(timespec="seconds") if last else None
    if not learn.get("enabled") and not rows:
        result["reason"] = ("Not recording any counters. Turn on \"Find my energy "
                            "counters\" in Settings and leave it running.")
    return jsonify(result)


@api.post("/forget-counter-log")
def forget_counter_log():
    store.clear_counter_log()
    return jsonify({"ok": True})


@api.post("/forget-samples")
def forget_samples():
    """Clear stored readings taken with the wrong register map.

    The browser asks for confirmation; this takes a verified backup regardless,
    so a mis-click is recoverable from data/.
    """
    body = request.get_json(force=True, silent=True) or {}
    since = None
    if body.get("since"):
        try:
            since = datetime.strptime(body["since"], "%Y-%m-%d")
        except ValueError:
            return _fail("'since' must be a date like 2026-09-25.")
    try:
        # Pausing closes the window where a reading lands between the backup and
        # the delete, which would lose it and make the row counts disagree.
        with sampler.paused():
            deleted, backup = store.forget_samples(since)
    except RuntimeError as exc:
        return _fail(str(exc), 500)
    except sqlite3.Error as exc:
        return _fail("Could not back the readings up, so nothing was deleted: %s" % exc, 500)
    return jsonify({"ok": True, "deleted": deleted,
                    "backup": os.path.basename(backup) if backup else None})
