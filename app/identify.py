"""Work out which logged counter is grid import and which is grid export.

The values alone cannot tell you: a lifetime total is just a large number, and
a solar house has several of them. What distinguishes them is WHEN they move.
Grid import only climbs while power is flowing from the grid, grid export only
while it is flowing the other way, and the amount each climbs must match what
the power readings integrate to over the same stretch.

This cannot be answered while the grid is idle. A battery holding the house at
zero import and zero export all day leaves every grid counter flat, and nothing
can be concluded from that - which is what `verdict` reports, rather than
guessing from whichever number happens to look plausible.
"""
from bisect import bisect_left, bisect_right

from . import billing

# How much energy has to have flowed each way before a claim is worth making.
MIN_KWH = 0.10
# How far a counter may be from the integrated figure and still be called a match.
TOLERANCE = 0.15
MIN_ABSOLUTE = 0.02


def _intervals(samples):
    """[(t0, t1, imported_kwh, exported_kwh), ...] between power readings."""
    out = []
    for (t0, p0), (t1, p1) in zip(samples, samples[1:]):
        hours = (t1 - t0).total_seconds() / 3600.0
        if hours <= 0:
            continue
        gained, sent = billing.integrate_power(p0, p1, hours)
        out.append((t0, t1, gained, sent))
    return out


def _integrate(samples):
    """(imported, exported) kWh from [(datetime, power_kw), ...]."""
    imported = exported = 0.0
    for _t0, _t1, gained, sent in _intervals(samples):
        imported += gained
        exported += sent
    return imported, exported


def _climb_index(readings):
    """(times, cumulative climb) so any window can be measured by subtraction.

    Built once per counter. Scanning the readings afresh for every interval is
    quadratic, and this runs inside the sampler on every reading - a day of
    logging took most of a second, a week would have taken most of a minute and
    stalled the thing that takes the readings.
    """
    times = [t for t, _v in readings]
    climbed = [0]
    for (_a, v0), (_b, v1) in zip(readings, readings[1:]):
        climbed.append(climbed[-1] + (v1 - v0 if v1 > v0 else 0))
    return times, climbed


def _moved_between(index, t0, t1):
    """How far a counter climbed between two instants, ignoring any reset."""
    times, climbed = index
    left = bisect_left(times, t0)
    right = bisect_right(times, t1) - 1
    if right <= left:
        return 0
    return climbed[right] - climbed[left]


def _directional(readings, intervals, scale):
    """How much a counter moved during import-only and export-only stretches.

    This is what actually separates the two registers. Totals alone cannot:
    on a day that imported as much as it exported, both counters move by the
    same amount and either one would look like either.
    """
    index = _climb_index(readings)
    during_import = during_export = 0.0
    import_energy = export_energy = 0.0
    for t0, t1, gained, sent in intervals:
        if gained > 0 and sent == 0:
            during_import += _moved_between(index, t0, t1) * scale
            import_energy += gained
        elif sent > 0 and gained == 0:
            during_export += _moved_between(index, t0, t1) * scale
            export_energy += sent
    return during_import, during_export, import_energy, export_energy


def _movement(readings):
    """How far a counter climbed, ignoring any drop (a reset, not a decrease)."""
    total = 0
    for (_t0, v0), (_t1, v1) in zip(readings, readings[1:]):
        if v1 > v0:
            total += v1 - v0
    return total


def _close(moved, target):
    return abs(moved - target) <= max(MIN_ABSOLUTE, target * TOLERANCE)


def verdict(power_samples, counter_readings, scale=0.01):
    """Name the grid import and export registers, or say why it cannot yet.

    `power_samples` is [(datetime, kw), ...] - positive meaning drawing from the
    grid. `counter_readings` is {address: [(datetime, raw), ...]}.
    """
    if len(power_samples) < 2 or not counter_readings:
        return {"ready": False,
                "reason": "Nothing recorded yet. Leave the dashboard running.",
                "imported_kwh": 0.0, "exported_kwh": 0.0, "candidates": []}

    imported, exported = _integrate(power_samples)
    intervals = _intervals(power_samples)

    candidates = []
    for address in sorted(counter_readings):
        readings = counter_readings[address]
        if len(readings) < 2:
            continue
        moved = _movement(readings) * scale
        in_import, in_export, import_energy, export_energy = _directional(
            readings, intervals, scale)
        # The import register climbs while energy comes FROM the grid and sits
        # still while it goes the other way, and vice versa.
        is_import = (import_energy >= MIN_KWH and _close(in_import, import_energy)
                     and in_export <= max(MIN_ABSOLUTE, export_energy * TOLERANCE))
        is_export = (export_energy >= MIN_KWH and _close(in_export, export_energy)
                     and in_import <= max(MIN_ABSOLUTE, import_energy * TOLERANCE))
        candidates.append({
            "address": address,
            "moved_kwh": round(moved, 4),
            "moved_while_importing_kwh": round(in_import, 4),
            "moved_while_exporting_kwh": round(in_export, 4),
            "latest": round(readings[-1][1] * scale, 2),
            "matches_import": bool(is_import),
            "matches_export": bool(is_export),
        })

    result = {
        "imported_kwh": round(imported, 4),
        "exported_kwh": round(exported, 4),
        "candidates": candidates,
        "import_address": None,
        "export_address": None,
    }

    missing = []
    if imported < MIN_KWH:
        missing.append("not enough has been drawn from the grid yet (%.3f kWh)" % imported)
    if exported < MIN_KWH:
        missing.append("not enough has been sent to the grid yet (%.3f kWh)" % exported)
    if missing:
        result["ready"] = False
        result["reason"] = (
            "Still watching: " + ", and ".join(missing) + ". Nothing can be told apart "
            "while the grid is idle - a battery holding the house at zero leaves every "
            "grid counter flat. This usually settles itself after dark, or whenever the "
            "battery runs low.")
        return result

    # No counter can answer to both directions: being the import register
    # requires moving while importing and sitting still while exporting, which
    # rules out the export test by construction. Only ambiguity WITHIN one
    # direction - two counters that moved alike - has to be guarded against.
    import_hits = [c["address"] for c in candidates if c["matches_import"]]
    export_hits = [c["address"] for c in candidates if c["matches_export"]]

    result["import_address"] = import_hits[0] if len(import_hits) == 1 else None
    result["export_address"] = export_hits[0] if len(export_hits) == 1 else None
    result["ready"] = bool(result["import_address"] and result["export_address"])

    if result["ready"]:
        result["reason"] = (
            "Register %d matched the %.3f kWh drawn from the grid, and register %d "
            "matched the %.3f kWh sent to it."
            % (result["import_address"], imported, result["export_address"], exported))
    elif not import_hits and not export_hits:
        result["reason"] = (
            "Energy flowed both ways, but no logged counter matched either amount. "
            "The block being recorded probably does not hold the grid totals.")
    else:
        result["reason"] = (
            "More than one counter moved by a similar amount, so they cannot be told "
            "apart yet. Leaving it running longer usually separates them.")
    return result
